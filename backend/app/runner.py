"""Runs the debate graph in a background thread and stores every event for the browser stream."""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from datetime import datetime

from langgraph.types import Command

from .db import session_scope
from .models import Run, RunEvent, utcnow

log = logging.getLogger(__name__)


def _clean(obj):
    """Make payloads JSON-safe (numpy numbers, NaN, dates)."""
    return json.loads(json.dumps(obj, default=_default), parse_constant=lambda _c: None)


def _default(o):
    if hasattr(o, "item"):
        return o.item()
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return str(o)


class EventSink:
    """Buffers token events (flushes about four times a second) and writes everything else at once."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.tok_agent: str | None = None
        self.tok_text: list[str] = []
        self.last_flush = time.monotonic()

    def _write(self, etype: str, agent: str | None, payload: dict) -> None:
        with session_scope() as db:
            db.add(RunEvent(run_id=self.run_id, type=etype, agent=agent, payload=_clean(payload)))

    def flush_tokens(self) -> None:
        if self.tok_text:
            self._write("token", self.tok_agent, {"text": "".join(self.tok_text), "agent": self.tok_agent})
        self.tok_text, self.tok_agent = [], None
        self.last_flush = time.monotonic()

    def emit(self, event: dict) -> None:
        etype = event.get("type", "progress")
        if etype == "token":
            if self.tok_agent not in (None, event.get("agent")):
                self.flush_tokens()
            self.tok_agent = event.get("agent")
            self.tok_text.append(event.get("text", ""))
            if time.monotonic() - self.last_flush > 0.25 or sum(map(len, self.tok_text)) > 500:
                self.flush_tokens()
            return
        self.flush_tokens()
        self._write(etype, event.get("agent"), event)


class RunManager:
    def __init__(self, graph, on_done=None):
        self.graph = graph
        self.on_done = on_done  # called with (run_id, results, funnel) when a debate finishes
        self._locks: dict[str, threading.Lock] = {}

    def _lock(self, run_id: str) -> threading.Lock:
        return self._locks.setdefault(run_id, threading.Lock())

    def start(self, run_id: str, inputs: dict, user_id: str | None = None) -> None:
        state = {"run_id": run_id, "inputs": inputs, "user_id": user_id}
        threading.Thread(target=self._execute, args=(run_id, state), daemon=True, name=f"run-{run_id}").start()

    def resume(self, run_id: str, payload: dict) -> bool:
        if self._lock(run_id).locked():
            return False
        threading.Thread(target=self._execute, args=(run_id, Command(resume=payload)), daemon=True,
                         name=f"resume-{run_id}").start()
        return True

    def _set(self, run_id: str, **fields) -> None:
        with session_scope() as db:
            run = db.get(Run, run_id)
            if run:
                for k, v in fields.items():
                    setattr(run, k, v)
                run.updated_at = utcnow()

    def _execute(self, run_id: str, inp) -> None:
        lock = self._lock(run_id)
        if not lock.acquire(blocking=False):
            return
        sink = EventSink(run_id)
        config = {"configurable": {"thread_id": run_id}, "recursion_limit": 400}
        try:
            self._set(run_id, status="running", interrupt=None)
            if isinstance(inp, Command):
                sink.emit({"type": "resumed"})
            for mode, chunk in self.graph.stream(inp, config, stream_mode=["custom", "updates"]):
                if mode == "custom":
                    sink.emit(chunk)
                elif mode == "updates" and "__interrupt__" in chunk:
                    sink.flush_tokens()
            sink.flush_tokens()
            snap = self.graph.get_state(config)
            if snap.next:
                payload = {}
                for task in snap.tasks:
                    for it in task.interrupts:
                        payload = it.value
                sink.emit({"type": "paused", "payload": payload})
                self._set(run_id, status="paused", interrupt=_clean(payload))
            else:
                results = snap.values.get("results") or []
                funnel = snap.values.get("funnel") or {}
                sink.emit({"type": "done", "results": results, "funnel": funnel})
                self._set(run_id, status="completed", summary=_clean({"results": results, "funnel": funnel}))
                if self.on_done:
                    try:
                        self.on_done(run_id, _clean(results), _clean(funnel))
                    except Exception:  # a notification problem must never fail the run
                        log.exception("on_done for run %s failed", run_id)
        except Exception as exc:  # noqa: BLE001
            log.exception("run %s failed", run_id)
            sink.flush_tokens()
            sink.emit({"type": "error", "message": str(exc)[:500]})
            self._set(run_id, status="failed", error=str(exc)[:2000])
        finally:
            lock.release()

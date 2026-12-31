"""Gemini client with up to four API keys and a model fallback chain, plus an offline mode.

Order tried for every call: model 1 with key 1, key 2, key 3, key 4, then model 2 with each key.
A key that returns a quota error (429 / RESOURCE_EXHAUSTED) rests for a cooldown period; a key
that is rejected as invalid is skipped until the server restarts. If a call fails after tokens
were already streamed, a `token_reset` event tells the browser to clear that agent's lane before
the retry streams again.

Note: keys created in the same Google Cloud project share one quota, so extra keys only add
capacity when they come from different projects.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from ..config import Settings

log = logging.getLogger(__name__)
Emit = Callable[[dict], None]
JSON_RE = re.compile(r"<json>(.*?)</json>", re.DOTALL | re.IGNORECASE)


class LLMUnavailable(RuntimeError):
    pass


def mask(key: str) -> str:
    return f"...{key[-4:]}" if len(key) > 4 else "key"


def _chunk_text(chunk) -> str:
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, dict) and part.get("type") == "text":
                out.append(part.get("text", ""))
        return "".join(out)
    return ""


def _classify(exc: Exception) -> str:
    msg = f"{type(exc).__name__} {exc}".lower()
    if "429" in msg or "resource_exhausted" in msg or "quota" in msg or "rate" in msg:
        return "quota"
    if "api key" in msg or "api_key_invalid" in msg or "permission" in msg or "401" in msg or "403" in msg:
        return "invalid"
    if "not found" in msg or "404" in msg:
        return "model"
    return "other"


class JsonTailFilter:
    """Streams prose to the browser but hides everything from '<json>' onwards."""

    MARK = "<json>"

    def __init__(self, emit_text: Callable[[str], None]):
        self.emit_text = emit_text
        self.buf = ""
        self.hidden = False

    def feed(self, text: str) -> None:
        if self.hidden:
            return
        self.buf += text
        idx = self.buf.lower().find(self.MARK)
        if idx >= 0:
            if idx:
                self.emit_text(self.buf[:idx])
            self.hidden = True
            self.buf = ""
            return
        safe = len(self.buf) - (len(self.MARK) - 1)
        if safe > 0:
            self.emit_text(self.buf[:safe])
            self.buf = self.buf[safe:]

    def flush(self) -> None:
        if not self.hidden and self.buf:
            self.emit_text(self.buf)
        self.buf = ""


def parse_json_block(text: str, schema: type[BaseModel]) -> BaseModel | None:
    blocks = JSON_RE.findall(text)
    candidates = [blocks[-1]] if blocks else []
    if not candidates:
        start, end = text.rfind("{"), text.rfind("}")
        if start >= 0 and end > start:
            # widen to the outermost object that ends at the last brace
            depth, s_idx = 0, None
            for i in range(end, -1, -1):
                if text[i] == "}":
                    depth += 1
                elif text[i] == "{":
                    depth -= 1
                    if depth == 0:
                        s_idx = i
                        break
            if s_idx is not None:
                candidates.append(text[s_idx : end + 1])
    for raw in candidates:
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            return schema.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError) as exc:
            log.warning("could not parse agent JSON: %s", exc)
    return None


def prose_part(text: str) -> str:
    idx = text.lower().find("<json>")
    return (text[:idx] if idx >= 0 else text).strip()


class GeminiPool:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.keys = settings.gemini_keys
        self._cooldown: dict[str, float] = {}
        self._invalid: set[str] = set()
        self._lock = threading.Lock()
        self._models: dict[tuple[str, str], object] = {}
        self.last_used: dict | None = None

    def status(self) -> list[dict]:
        now = time.monotonic()
        out = []
        for i, k in enumerate(self.keys, 1):
            state = "invalid" if k in self._invalid else ("resting" if self._cooldown.get(k, 0) > now else "ready")
            out.append({"slot": i, "key": mask(k), "state": state})
        return out

    def _model(self, name: str, key: str):
        from langchain_google_genai import ChatGoogleGenerativeAI

        cache_key = (name, key)
        if cache_key not in self._models:
            self._models[cache_key] = ChatGoogleGenerativeAI(
                model=name, api_key=key, retries=0, request_timeout=self.settings.llm_timeout_seconds,
            )
        return self._models[cache_key]

    def _attempts(self, models: list[str]) -> list[tuple[str, str]]:
        now = time.monotonic()
        with self._lock:
            usable = [k for k in self.keys if k not in self._invalid and self._cooldown.get(k, 0) <= now]
        if not usable:  # every key resting: try the one that recovers first
            with self._lock:
                resting = sorted((k for k in self.keys if k not in self._invalid), key=lambda k: self._cooldown.get(k, 0))
            usable = resting[:1]
        return [(m, k) for m in models for k in usable]

    def _mark(self, key: str, kind: str) -> None:
        with self._lock:
            if kind == "quota":
                self._cooldown[key] = time.monotonic() + self.settings.gemini_key_cooldown_seconds
            elif kind == "invalid":
                self._invalid.add(key)

    def stream(self, system: str, user: str, agent: str, emit: Emit, models: list[str] | None = None) -> str:
        """Streams prose tokens as `token` events and returns the full text (including the JSON block)."""
        if not self.keys:
            raise LLMUnavailable("No Gemini API key configured (set GEMINI_API_KEYS or GEMINI_API_KEY_1..4)")
        messages = [("system", system), ("human", user)]
        errors = []
        for model_name, key in self._attempts(models or self.settings.gemini_model_list):
            streamed_any = False

            def send(txt: str, _agent=agent):
                nonlocal streamed_any
                if txt:
                    streamed_any = True
                    emit({"type": "token", "agent": _agent, "text": txt})

            filt = JsonTailFilter(send)
            parts: list[str] = []
            try:
                for chunk in self._model(model_name, key).stream(messages):
                    t = _chunk_text(chunk)
                    if t:
                        parts.append(t)
                        filt.feed(t)
                filt.flush()
                text = "".join(parts)
                if not text.strip():
                    raise LLMUnavailable("empty response")
                self.last_used = {"model": model_name, "key": mask(key)}
                emit({"type": "llm_used", "agent": agent, "model": model_name, "key": mask(key)})
                return text
            except Exception as exc:  # try the next key / model
                kind = _classify(exc)
                self._mark(key, kind)
                errors.append(f"{model_name} {mask(key)}: {kind}")
                log.warning("Gemini call failed (%s, %s): %s", model_name, mask(key), str(exc)[:200])
                emit({"type": "llm_fallback", "agent": agent, "model": model_name, "key": mask(key), "reason": kind})
                if streamed_any:
                    emit({"type": "token_reset", "agent": agent})
        raise LLMUnavailable("All Gemini keys/models failed: " + "; ".join(errors[-6:]))

    def structured(self, system: str, user: str, schema: type[BaseModel], models: list[str] | None = None) -> BaseModel | None:
        """Non-streamed structured call, used to repair an unparseable agent answer."""
        for model_name, key in self._attempts(models or self.settings.gemini_model_list):
            try:
                llm = self._model(model_name, key).with_structured_output(schema)
                return llm.invoke([("system", system), ("human", user)])
            except Exception as exc:
                self._mark(key, _classify(exc))
        return None


    def web_search(self, prompt: str, models: list[str] | None = None) -> dict | None:
        """One Gemini call with Google Search turned on, so the answer can draw on the whole web, not only news feeds.
        Returns {"text", "sources": [{"title", "url", "domain"}], "queries", "model"}, or None if every key/model failed."""
        if not self.keys:
            return None
        from google import genai
        from google.genai import types

        cfg = types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0.2)
        for model_name, key in self._attempts(models or self.settings.gemini_model_list):
            try:
                res = genai.Client(api_key=key).models.generate_content(model=model_name, contents=prompt, config=cfg)
                text = (res.text or "").strip()
                if not text:
                    raise LLMUnavailable("empty response")
                gm = res.candidates[0].grounding_metadata if res.candidates else None
                sources, seen = [], set()
                for ch in (gm.grounding_chunks or []) if gm else []:
                    w = ch.web
                    if w and w.uri and w.uri not in seen:
                        seen.add(w.uri)
                        sources.append({"title": w.title or w.domain or "source", "url": w.uri, "domain": w.domain or w.title or ""})
                self.last_used = {"model": model_name, "key": mask(key)}
                return {"text": text, "sources": sources[:8], "queries": list(gm.web_search_queries or [])[:5] if gm else [],
                        "model": model_name}
            except Exception as exc:
                self._mark(key, _classify(exc))
                log.warning("Gemini web search failed (%s, %s): %s", model_name, mask(key), str(exc)[:200])
        return None


def offline_stream(text: str, agent: str, emit: Emit, delay: float) -> str:
    """Offline mode: 'streams' pre-written text in small chunks so the UI behaves the same."""
    words = text.split(" ")
    for i in range(0, len(words), 4):
        emit({"type": "token", "agent": agent, "text": " ".join(words[i : i + 4]) + " "})
        if delay:
            time.sleep(delay)
    return text

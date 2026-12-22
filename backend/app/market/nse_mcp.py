"""NSE's official MCP servers: read-only NSE data with no login or key.

* bhavcopy (https://mcp.nseindia.in/bhavcopy/cm/mcp): end-of-day cash-market data for about 5 years, updated once
  a day after the close: history, market breadth, top movers, corporate actions (splits, bonuses, dividends).
* live (https://mcp.nseindia.in/cmmkt/mcp): a cash-market snapshot 1-3 minutes behind real time.

There are no futures, options or OI here, so Angel One stays the app's market data. NSE's terms say the data is
for information and education, not for real-time trading or commercial use, so this app uses it only for
information: corporate-action fixes to price history, NSE-wide breadth in the market wrap, and cross-checks.
Nothing that times or places a trade reads it.

The client speaks MCP's Streamable HTTP transport directly with httpx (JSON-RPC over POST; the reply is JSON or
a text/event-stream). NSE says tool names and input schemas may change, so arguments are matched to each tool's
published input schema at call time instead of being hard-coded. If the servers can't be reached (for example
from outside India), every caller gets None and carries on; the client then stays quiet for a while instead of
slowing the app down.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date
from typing import Any

import httpx

log = logging.getLogger(__name__)

SERVERS = {"bhavcopy": "https://mcp.nseindia.in/bhavcopy/cm/mcp", "live": "https://mcp.nseindia.in/cmmkt/mcp"}
PROTOCOL = "2025-06-18"
BACKOFF_SECONDS = 30 * 60  # after a failure, don't try that server again for this long

# our name for an argument -> the names a tool's input schema might use for it
ALIASES = {
    "symbol": ("symbol", "ticker", "scrip", "stock", "symbol_name"),
    "symbols": ("symbols", "tickers", "symbol_list", "stocks"),
    "date": ("date", "trade_date", "trading_date", "as_of", "for_date", "on_date", "dt"),
    "from_date": ("from_date", "start_date", "startDate", "fromDate", "start", "from"),
    "to_date": ("to_date", "end_date", "endDate", "toDate", "end", "to"),
    "n": ("n", "limit", "top_n", "count", "top", "num"),
    "side": ("type", "direction", "side", "kind", "mode", "order"),
    "index": ("index", "index_name", "indexName", "variation", "key"),
}


class NseMcpError(RuntimeError):
    pass


def _fmt_date(d: date, schema: dict) -> str:
    """NSE tools use DD-MM-YYYY in places and ISO in others: follow the schema's own hint, ISO otherwise."""
    hint = json.dumps(schema).lower()
    if "dd-mm-yyyy" in hint or "dd-mm-yy" in hint:
        return d.strftime("%d-%m-%Y")
    if "dd-mmm-yyyy" in hint or "dd-mon-yyyy" in hint:
        return d.strftime("%d-%b-%Y")
    return d.isoformat()


def build_args(schema: dict | None, wanted: dict[str, Any]) -> dict[str, Any]:
    """Map our argument names onto the tool's input schema. Raises if a required field can't be filled."""
    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    out: dict[str, Any] = {}
    for ours, value in wanted.items():
        if value is None:
            continue
        name = next((a for a in ALIASES.get(ours, (ours,)) if a in props), None)
        if name is None:
            continue
        spec = props[name]
        if isinstance(value, date):
            value = _fmt_date(value, spec)
        elif ours == "side" and spec.get("enum"):
            value = next((e for e in spec["enum"] if str(e).lower().startswith(str(value).lower()[:4])), value)
        if spec.get("type") == "array" and not isinstance(value, list):
            value = [value]
        if spec.get("type") == "string" and isinstance(value, list):
            value = ",".join(map(str, value))
        out[name] = value
    missing = required - set(out)
    if missing:
        raise NseMcpError(f"tool needs {sorted(missing)}, which this app does not know how to fill")
    return out


def _payload(result: dict) -> Any:
    """The useful part of a tools/call result: structured content if given, else the text (as JSON when it is JSON)."""
    if result.get("isError"):
        text = " ".join(c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict))
        raise NseMcpError(text[:300] or "the tool returned an error")
    if result.get("structuredContent") is not None:
        sc = result["structuredContent"]
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    texts = [c.get("text", "") for c in result.get("content") or [] if isinstance(c, dict) and c.get("type") == "text"]
    if not texts:
        return None
    if len(texts) > 1:  # some servers send one item per row
        rows = []
        for t in texts:
            try:
                rows.append(json.loads(t))
            except ValueError:
                rows.append(t)
        return rows
    try:
        return json.loads(texts[0])
    except ValueError:
        return texts[0]


class McpHttp:
    """A minimal MCP client over Streamable HTTP: initialize once, then tools/list and tools/call."""

    def __init__(self, url: str, timeout: float = 15.0, client: httpx.Client | None = None):
        self.url, self.timeout = url, timeout
        self.http = client or httpx.Client(timeout=timeout, follow_redirects=True,
                                           headers={"User-Agent": "the-bench/1.0 (+https://github.com/Chan-dev12/F-and-O-project)"})
        self.session_id: str | None = None
        self._id = 0
        self._tools: dict[str, dict] | None = None
        self._lock = threading.Lock()

    def _rpc(self, method: str, params: dict | None = None, notify: bool = False) -> Any:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": PROTOCOL}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        body: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if not notify:
            self._id += 1
            body["id"] = self._id
        r = self.http.post(self.url, json=body, headers=headers, timeout=self.timeout)
        if r.status_code == 404 and self.session_id:
            raise _SessionGone()
        if r.status_code >= 400:
            raise NseMcpError(f"HTTP {r.status_code}: {r.text[:200]}")
        sid = r.headers.get("mcp-session-id")
        if sid:
            self.session_id = sid
        if notify or r.status_code == 202 or not r.content:
            return None
        msg = self._read(r, body.get("id"))
        if msg is None:
            raise NseMcpError("no reply to the request")
        if msg.get("error"):
            raise NseMcpError(str(msg["error"].get("message") or msg["error"])[:300])
        return msg.get("result")

    @staticmethod
    def _read(r: httpx.Response, want_id) -> dict | None:
        ctype = r.headers.get("content-type", "")
        if "text/event-stream" in ctype:
            data: list[str] = []
            for line in r.text.splitlines() + [""]:
                if line.startswith("data:"):
                    data.append(line[5:].strip())
                elif not line.strip() and data:
                    try:
                        msg = json.loads("\n".join(data))
                    except ValueError:
                        msg = None
                    data = []
                    if isinstance(msg, dict) and msg.get("id") == want_id:
                        return msg
            return None
        msg = r.json()
        if isinstance(msg, list):
            return next((m for m in msg if m.get("id") == want_id), None)
        return msg

    def _ensure(self) -> None:
        if self.session_id is not None:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                 "clientInfo": {"name": "the-bench", "version": "1.0"}})
        self.session_id = self.session_id or ""  # some servers run without sessions
        self._rpc("notifications/initialized", notify=True)

    def _call(self, method: str, params: dict | None = None) -> Any:
        with self._lock:
            for attempt in (1, 2):
                try:
                    self._ensure()
                    return self._rpc(method, params)
                except _SessionGone:
                    self.session_id = None  # the server forgot us: start a new session once
                    if attempt == 2:
                        raise NseMcpError("the server keeps dropping the session")
        return None

    def tools(self, refresh: bool = False) -> dict[str, dict]:
        if self._tools is None or refresh:
            res = self._call("tools/list", {}) or {}
            self._tools = {t["name"]: t for t in res.get("tools") or []}
        return self._tools

    def call(self, tool: str, wanted: dict[str, Any]) -> Any:
        spec = self.tools().get(tool)
        if spec is None:
            raise NseMcpError(f"no tool named {tool}")
        args = build_args(spec.get("inputSchema"), wanted)
        return _payload(self._call("tools/call", {"name": tool, "arguments": args}) or {})


class _SessionGone(Exception):
    pass


class NseData:
    """The app's door to NSE's MCP servers: returns None (never raises) when NSE can't be reached."""

    def __init__(self, enabled: bool = True, servers: dict[str, str] | None = None, timeout: float = 15.0,
                 client_factory=McpHttp):
        self.enabled = enabled
        self.clients = {name: client_factory(url, timeout) for name, url in (servers or SERVERS).items()}
        self._down_until: dict[str, float] = {}
        self.last_error: dict[str, str] = {}

    def available(self, server: str) -> bool:
        return self.enabled and server in self.clients and time.monotonic() >= self._down_until.get(server, 0)

    def call(self, server: str, tool: str, **wanted) -> Any | None:
        """One tool call, or None if NSE is unreachable, the tool is missing or it returned an error."""
        if not self.available(server):
            return None
        try:
            return self.clients[server].call(tool, wanted)
        except (httpx.HTTPError, NseMcpError) as exc:
            self.last_error[server] = f"{tool}: {exc}"[:300]
            if isinstance(exc, httpx.HTTPError) or "HTTP " in str(exc):  # the server, not the call, is the problem
                self._down_until[server] = time.monotonic() + BACKOFF_SECONDS
            log.info("NSE MCP %s.%s failed: %s", server, tool, exc)
            return None

    def has_tool(self, server: str, tool: str) -> bool:
        if not self.available(server):
            return False
        try:
            return tool in self.clients[server].tools()
        except (httpx.HTTPError, NseMcpError) as exc:
            self.last_error[server] = str(exc)[:300]
            self._down_until[server] = time.monotonic() + BACKOFF_SECONDS
            return False

    def status(self) -> dict:
        """Can this server reach NSE? Lists every tool with its inputs, so schema changes are easy to spot."""
        out: dict = {"enabled": self.enabled, "servers": {}}
        for name, c in self.clients.items():
            started = time.monotonic()
            try:
                tools = c.tools(refresh=True)
                self._down_until.pop(name, None)
                out["servers"][name] = {
                    "url": c.url, "ok": True, "ms": round((time.monotonic() - started) * 1000),
                    "tools": [{"name": t["name"], "description": (t.get("description") or "")[:200],
                               "inputs": list(((t.get("inputSchema") or {}).get("properties") or {}).keys()),
                               "required": (t.get("inputSchema") or {}).get("required") or []} for t in tools.values()]}
            except (httpx.HTTPError, NseMcpError) as exc:
                out["servers"][name] = {"url": c.url, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        out["reachable"] = any(v["ok"] for v in out["servers"].values())
        if not out["reachable"] and self.enabled:
            out["hint"] = ("NSE's servers could not be reached from this server. NSE blocks some regions outside India; "
                           "Render has no India region, so try Render's Singapore region or host the backend in India.")
        return out

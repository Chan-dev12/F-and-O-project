"""NSE MCP client: the Streamable HTTP protocol, schema-matched arguments, results, and failing quietly."""

import json
from datetime import date

import httpx
import pytest

from app.market.nse_mcp import McpHttp, NseData, NseMcpError, _payload, build_args

TOOLS = [
    {"name": "get_corporate_actions", "description": "Dividends, splits, bonuses",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"},
                                                      "from_date": {"type": "string", "description": "DD-MM-YYYY"}},
                     "required": ["symbol"]}},
    {"name": "get_top_movers", "inputSchema": {"type": "object", "properties": {
        "date": {"type": "string"}, "limit": {"type": "integer"}, "type": {"type": "string", "enum": ["gainers", "losers"]}},
        "required": ["date"]}},
]


class FakeNse:
    """A Streamable HTTP MCP server: replies as an event stream (like NSE's) or as plain JSON."""

    def __init__(self, sse=True):
        self.sse, self.calls, self.sessions, self.forget = sse, [], 0, False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.calls.append((body["method"], req.headers.get("mcp-session-id"), body.get("params")))
        if body["method"] != "initialize" and req.headers.get("mcp-session-id") != f"s{self.sessions}":
            return httpx.Response(404 if self.forget else 400, text="unknown session")
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "initialize":
            self.sessions += 1
            self.forget = False
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "nse"}}
        elif body["method"] == "tools/list":
            result = {"tools": TOOLS}
        else:
            args = body["params"]["arguments"]
            result = {"content": [{"type": "text", "text": json.dumps({"echo": args})}]}
        msg = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        headers = {"mcp-session-id": f"s{self.sessions}"}
        if self.sse:
            return httpx.Response(200, headers={**headers, "content-type": "text/event-stream"},
                                  text=f"event: message\ndata: {json.dumps(msg)}\n\n")
        return httpx.Response(200, headers=headers, json=msg)


def _client(fake):
    return McpHttp("https://nse.test/mcp", client=httpx.Client(transport=httpx.MockTransport(fake)))


@pytest.mark.parametrize("sse", [True, False])
def test_protocol_handshake_and_call(sse):
    fake = FakeNse(sse)
    c = _client(fake)
    out = c.call("get_corporate_actions", {"symbol": "RELIANCE", "from_date": date(2026, 1, 5)})
    assert out == {"echo": {"symbol": "RELIANCE", "from_date": "05-01-2026"}}, "date follows the schema's DD-MM-YYYY hint"
    methods = [m for m, _, _ in fake.calls]
    assert methods == ["initialize", "notifications/initialized", "tools/list", "tools/call"]
    assert all(sid == "s1" for m, sid, _ in fake.calls if m != "initialize"), "the session id is sent back"


def test_lost_session_is_restarted_once():
    fake = FakeNse()
    c = _client(fake)
    c.tools()
    fake.sessions += 1
    fake.forget = True  # the server restarted and forgot our session
    assert c.call("get_top_movers", {"date": date(2026, 12, 22)})["echo"]["date"] == "2026-12-22"


def test_arguments_follow_the_schema():
    schema = TOOLS[1]["inputSchema"]
    assert build_args(schema, {"date": date(2026, 12, 22), "n": 5, "side": "losers", "symbol": "X"}) == \
        {"date": "2026-12-22", "limit": 5, "type": "losers"}, "unknown arguments are dropped"
    with pytest.raises(NseMcpError):
        build_args(schema, {"n": 5})  # the required date is missing


def test_payload_shapes():
    assert _payload({"structuredContent": {"result": [1, 2]}}) == [1, 2]
    assert _payload({"content": [{"type": "text", "text": '{"a": 1}'}]}) == {"a": 1}
    assert _payload({"content": [{"type": "text", "text": '{"a": 1}'}, {"type": "text", "text": '{"a": 2}'}]}) == [{"a": 1}, {"a": 2}]
    assert _payload({"content": [{"type": "text", "text": "plain words"}]}) == "plain words"
    with pytest.raises(NseMcpError):
        _payload({"isError": True, "content": [{"type": "text", "text": "bad symbol"}]})


def test_unreachable_nse_fails_quietly_and_backs_off():
    hits = []

    def blocked(req):
        hits.append(1)
        return httpx.Response(403, text="This site is not accessible in your region at the moment.")

    nse = NseData(servers={"bhavcopy": "https://nse.test/mcp"},
                  client_factory=lambda url, t: McpHttp(url, client=httpx.Client(transport=httpx.MockTransport(blocked))))
    assert nse.call("bhavcopy", "get_corporate_actions", symbol="RELIANCE") is None
    n = len(hits)
    assert nse.call("bhavcopy", "get_corporate_actions", symbol="TCS") is None
    assert len(hits) == n, "backs off instead of slowing every caller down"
    st = nse.status()
    assert not st["reachable"] and "region" in st["hint"] and "HTTP 403" in st["servers"]["bhavcopy"]["error"]


def test_switched_off():
    nse = NseData(enabled=False, servers={"bhavcopy": "https://nse.test/mcp"})
    assert nse.call("bhavcopy", "get_corporate_actions", symbol="X") is None

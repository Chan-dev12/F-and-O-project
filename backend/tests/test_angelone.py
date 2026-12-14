"""Angel One adapter against a fake SmartConnect (no network, no real account)."""

import json
from datetime import date, datetime, timedelta

import pytest

from app.config import Settings
from app.market.angelone import AngelError, AngelOneClient
from app.market.base import today_ist
from app.market.broker import OrderLeg

EXP = today_ist() + timedelta(days=10)
EXP_S = EXP.strftime("%d%b%Y").upper()


class FakeSmart:
    def __init__(self, api_key):
        self.api_key = api_key
        self.calls = []
        self.fail_once = None
        self.reject_second_order = False
        self.orders = 0

    def _log(self, name, *a):
        self.calls.append((name, a))
        if self.fail_once == name:
            self.fail_once = None
            return {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}
        return None

    def generateSession(self, client, mpin, totp):
        self.calls.append(("login", (client, mpin, len(totp))))
        return {"status": True, "data": {"jwtToken": "x"}}

    def getMarketData(self, mode, tokens):
        if (r := self._log("getMarketData", mode, tokens)) is not None:
            return r
        rows = []
        for exch, toks in tokens.items():
            for t in toks:
                ltp = {"99926000": 24500.0, "2885": 1400.0}.get(t, 100.0 + int(t) % 7)
                rows.append({"exchange": exch, "symbolToken": t, "ltp": ltp, "close": ltp - 1, "opnInterest": 50000 + int(t) % 1000,
                             "tradeVolume": 9000, "depth": {"buy": [{"price": ltp - 0.5}], "sell": [{"price": ltp + 0.5}]}})
        return {"status": True, "data": {"fetched": rows, "unfetched": []}}

    def getCandleData(self, p):
        self._log("getCandleData", p)
        start = datetime.strptime(p["fromdate"], "%Y-%m-%d %H:%M")
        return {"status": True, "data": [[(start + timedelta(days=i)).strftime("%Y-%m-%dT09:15:00+05:30"), 10, 11, 9, 10.5, 1000]
                                         for i in range(3)]}

    def optionGreek(self, p):
        self._log("optionGreek", p)
        return {"status": True, "data": [{"name": "NIFTY", "expiry": p["expirydate"], "strikePrice": "24500.000000",
                                          "optionType": "CE", "delta": "0.52", "gamma": "0.0004", "theta": "-12.5",
                                          "vega": "14.1", "impliedVolatility": "13.2", "tradeVolume": "1000"}]}

    def rmsLimit(self):
        return {"status": True, "data": {"availablecash": "150000.50", "net": "200000", "utiliseddebits": "50000",
                                         "m2mrealized": "-1200", "m2munrealized": "300"}}

    def position(self):
        return {"status": True, "data": [{"exchange": "NFO", "symboltoken": "58784", "tradingsymbol": f"NIFTY{EXP_S}24500CE",
                                          "producttype": "CARRYFORWARD", "netqty": "75", "netprice": "120.5", "ltp": "130",
                                          "realised": "0", "unrealised": "712.5", "lotsize": "75", "instrumenttype": "OPTIDX",
                                          "strikeprice": "24500", "optiontype": "CE", "expirydate": EXP_S, "symbolname": "NIFTY"}]}

    def holding(self):
        return {"status": True, "data": [{"tradingsymbol": "RELIANCE-EQ", "exchange": "NSE", "quantity": "10",
                                          "averageprice": "1300", "ltp": "1400", "profitandloss": "1000", "symboltoken": "2885"}]}

    def placeOrderFullResponse(self, p):
        self.calls.append(("order", p))
        self.orders += 1
        if self.reject_second_order and self.orders == 2:
            return {"status": False, "message": "RMS rejected", "errorcode": "AB4008"}
        return {"status": True, "data": {"orderid": f"O{self.orders}"}}

    def gttCreateRule(self, p):
        self.calls.append(("gtt", p))
        return 777

    def oIBuildup(self, p):
        if p["datatype"] == "Long Built Up":
            return {"status": True, "data": [{"tradingSymbol": "RELIANCE30DEC26FUT", "percentChange": "1.2"}]}
        if p["datatype"] == "Short Covering":
            return {"status": True, "data": [{"tradingSymbol": "M&M30DEC26FUT"}]}
        return {"status": True, "data": []}

    def estimateCharges(self, p):
        return {"status": True, "data": {"summary": {"total_charges": 42.5}}}

    def getMarginApi(self, p):
        return {"status": True, "data": {"totalMarginRequired": 9876}}


MASTER = [
    {"token": "99926000", "symbol": "Nifty 50", "name": "NIFTY", "expiry": "", "strike": "0", "lotsize": "1",
     "instrumenttype": "AMXIDX", "exch_seg": "NSE"},
    {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "expiry": "", "strike": "-1", "lotsize": "1",
     "instrumenttype": "", "exch_seg": "NSE"},
] + [
    {"token": str(58000 + i * 2 + j), "symbol": f"NIFTY{EXP_S[:5]}{EXP_S[-2:]}{24000 + i * 100}{t}", "name": "NIFTY",
     "expiry": EXP_S, "strike": f"{(24000 + i * 100) * 100}.000000", "lotsize": "75", "instrumenttype": "OPTIDX", "exch_seg": "NFO"}
    for i in range(11) for j, t in enumerate(("CE", "PE"))
] + [
    {"token": "60001", "symbol": "NIFTYFUT", "name": "NIFTY", "expiry": EXP_S, "strike": "-1", "lotsize": "75",
     "instrumenttype": "FUTIDX", "exch_seg": "NFO"},
]


@pytest.fixture()
def client(tmp_path):
    path = tmp_path / "master.json"
    path.write_text(json.dumps(MASTER))
    s = Settings(angel_api_key="k", angel_client_code="C123", angel_mpin="1234",
                 angel_totp_secret="JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", angel_requests_per_second=1000)
    fake = {}

    def factory(key):
        fake["sdk"] = FakeSmart(key)
        return fake["sdk"]

    c = AngelOneClient(s, sdk_factory=factory)
    c.load_master(["NIFTY", "RELIANCE"], path=str(path))
    c._fake = fake
    return c


def test_needs_credentials():
    with pytest.raises(AngelError):
        AngelOneClient(Settings())


def test_master_parsing(client):
    cons = client.contracts(["NIFTY", "RELIANCE"])
    opts = [c for c in cons["NIFTY"] if c.instrument_type in ("CE", "PE")]
    assert len(opts) == 22 and opts[0].strike == 24000.0 and opts[0].lot_size == 75 and opts[0].expiry == EXP
    assert opts[0].underlying_key == "NSE|99926000" and opts[0].is_index
    assert any(c.instrument_type == "FUT" for c in cons["NIFTY"])
    eq = cons["RELIANCE"][0]
    assert eq.instrument_type == "EQ" and eq.instrument_key == "NSE|2885"
    assert client.tradingsymbol("NSE|2885") == "RELIANCE-EQ"


def test_option_chain_uses_angel_greeks_and_fallback(client):
    chain = client.option_chain("NIFTY", "NSE|99926000", EXP)
    assert chain.spot == 24500.0 and len(chain.quotes) == 22
    atm = chain.quote(24500.0, "CE")
    assert atm.delta == 0.52 and atm.iv == 13.2 and atm.bid > 0 and atm.ask > atm.bid and atm.oi > 0
    other = chain.quote(24000.0, "PE")  # not in optionGreek -> computed locally
    assert other.iv is None or other.iv > 0


def test_relogin_on_expired_token(client):
    import app.market.angelone as A
    client.ltp(["NSE|2885"])
    A._QUOTES.clear()  # force a real call (quotes are cached for a few seconds)
    client._fake["sdk"].fail_once = "getMarketData"
    first = client._fake["sdk"]
    assert client.ltp(["NSE|2885"])["NSE|2885"] == 1400.0
    assert client._fake["sdk"] is not first  # a fresh session was created


def test_candles_and_account(client):
    df = client._candles("NSE|2885", "ONE_DAY", datetime(2024, 1, 1), datetime(2024, 1, 10), 5)
    assert len(df) > 0 and list(df.columns) == ["ts", "open", "high", "low", "close", "volume"]
    f = client.funds()
    assert f.available_cash == 150000.5 and f.m2m_realized == -1200
    p = client.positions()[0]
    assert p.net_qty == 75 and p.option_type == "CE" and p.instrument_key == "NFO|58784"
    assert client.holdings()[0].pnl == 1000
    assert client.charges("NSE|2885", 10, 1400, "BUY") == (42.5, False)


def test_place_legs_limit_only_and_partial_failure(client):
    client.ltp(["NSE|2885"])  # log in
    legs = [OrderLeg("NFO|58011", "NIFTYSELL", "NFO", "SELL", 75, 50.0, "CARRYFORWARD"),
            OrderLeg("NFO|58010", "NIFTYBUY", "NFO", "BUY", 75, 80.0, "CARRYFORWARD")]
    res = client.place_legs(legs)
    orders = [c[1] for c in client._fake["sdk"].calls if c[0] == "order"]
    assert res.ok and res.order_ids == ["O1", "O2"]
    assert orders[0]["transactiontype"] == "BUY" and all(o["ordertype"] == "LIMIT" for o in orders)
    client._fake["sdk"].reject_second_order = True
    client._fake["sdk"].orders = 0
    res2 = client.place_legs(legs)
    assert not res2.ok and "WERE placed" in res2.message
    assert client.create_stoploss_gtt(legs[1], 60.0, 59.0) == "777"


def test_oi_buildup_labels(client):
    labels = client.oi_buildup()
    assert labels["RELIANCE"] == "long build-up" and labels["M&M"] == "short covering"


def test_candles_retry_when_angel_throttles(client, monkeypatch):
    import app.market.angelone as A
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    sdk = client._sdk()
    real = sdk.getCandleData
    fails = {"n": 2}

    def flaky(p):
        if fails["n"]:
            fails["n"] -= 1
            raise Exception("Couldn't parse the JSON response received from the server: b''")
        return real(p)

    sdk.getCandleData = flaky
    A._CANDLES.clear()
    df = client.daily_candles("NSE|2885", 1, symbol="RELIANCE")
    assert len(df) > 0 and fails["n"] == 0


def test_candles_give_up_after_retries(client, monkeypatch):
    import app.market.angelone as A
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    sdk = client._sdk()

    def always(p):
        raise Exception("Couldn't parse the JSON response received from the server: b''")

    sdk.getCandleData = always
    A._CANDLES.clear()
    with pytest.raises(AngelError):
        client.daily_candles("NSE|1594", 1, symbol="INFY")


def test_quotes_are_cached_briefly(client):
    import app.market.angelone as A
    A._QUOTES.clear()
    calls = []
    sdk = client._sdk()
    real = sdk.getMarketData
    sdk.getMarketData = lambda *a: calls.append(a) or real(*a)
    client.quotes(["NSE|2885"], mode="FULL")
    client.quotes(["NSE|2885"], mode="FULL")
    client.ltp(["NSE|2885"])  # answered from the FULL row
    assert len(calls) == 1

"""The practice account stays usable: old trades end, refusals are said, nothing is sold twice."""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import date, datetime, timedelta, timezone

import pytest

from stocksage import paper, watcher

SESSIONS = [d.isoformat() for k in range(60) if (d := date(2026, 11, 20) + timedelta(days=k)).weekday() < 5
            and d.isoformat() not in ("2026-11-26", "2026-12-25", "2027-01-01")]


def at(day, minute=0):
    return datetime.fromisoformat(f"{day}T15:{minute:02d}:00+00:00")


class Alpaca:
    """A small paper engine: brackets, cancels, sales, positions."""

    def __init__(self, power="150000", number="PA1"):
        self.power, self.number = power, number
        self.orders, self.calls, self.refuse = [], [], ()

    def add(self, name, opened, sym="AAA", qty="10", **o):
        self.orders.insert(0, {"id": name, "client_order_id": f"ss-LOW-bounce-{sym}-{name}", "symbol": sym,
                               "status": "filled", "filled_avg_price": "100", "filled_qty": qty,
                               "filled_at": f"{opened}T15:00:00.123456789Z"[:26] + "Z",
                               "legs": [{"id": name + "-t", "status": "new", "limit_price": "120"},
                                        {"id": name + "-s", "status": "held", "stop_price": "90"}], **o})

    def held(self):
        out = {}
        for o in self.orders:
            sign = -1 if o["client_order_id"].startswith("tx-") else 1
            if not any(leg["status"] == "filled" for leg in o.get("legs") or []):
                out[o["symbol"]] = out.get(o["symbol"], 0) + sign * float(o["filled_qty"])
        return out

    def __call__(self, method, url, body):
        self.calls.append((method, url))
        if url.endswith("/v2/account"):
            return {"account_number": self.number, "equity": "100000", "buying_power": self.power}
        if "/v2/calendar" in url:
            start, end = url.split("start=")[1].split("&end=")
            return [{"date": d, "close": "16:00"} for d in SESSIONS if start <= d <= end]
        if "/v2/orders?" in url:
            return self.orders
        if url.endswith("/v2/positions"):
            return [{"symbol": s, "qty": str(q), "current_price": "105"} for s, q in self.held().items() if q > 0]
        if "/trades/latest" in url:
            return {"trade": {"p": 100.0}}
        if method == "DELETE":
            leg = url.rsplit("/", 1)[1]
            twin = next(o for o in self.orders if any(x["id"] == leg for x in o.get("legs") or []))
            if any(x["id"] == leg and x["status"] == "canceled" for x in twin["legs"]):
                raise paper.Refused(422, "order is already canceled")
            for x in twin["legs"]:
                x["status"] = "canceled"
            return {}
        if method == "POST":
            if body["symbol"] in self.refuse:
                raise paper.Refused(403, "insufficient buying power")
            assert body["client_order_id"] not in {o["client_order_id"] for o in self.orders}
            self.orders.insert(0, {"id": body["client_order_id"], "client_order_id": body["client_order_id"],
                                   "symbol": body["symbol"], "status": "filled", "filled_qty": body["qty"],
                                   "filled_avg_price": "105", "filled_at": "2026-12-31T15:10:00Z", "side": body["side"]})
            return {}
        raise AssertionError((method, url))

    def sales(self):
        return [o["symbol"] for o in reversed(self.orders) if o["client_order_id"].startswith("tx-")]


def test_a_trade_ends_after_ten_trading_days_and_is_graded_once():
    http, state = Alpaca(), {}
    http.add("old", "2026-12-16")
    http.add("young", "2026-12-17", sym="BBB")
    assert paper.expire(state, at("2026-12-30"), http) == [] and http.sales() == [], "nine trading days"
    paper.expire(state, at("2026-12-31"), http)
    assert http.sales() == [], "first the stop and target are cancelled: they hold the shares"
    assert "AAA" in paper.expire(state, at("2026-12-31", 5), http)[0] and http.sales() == ["AAA"]
    for m in (10, 15, 20):
        paper.expire(state, at("2026-12-31", m), http)
    assert http.sales() == ["AAA"] and http.held() == {"AAA": 0, "BBB": 10}
    (row,) = paper.trades(http.orders)
    assert row["r"] == 0.5 and row["closed"], "sold at 105, bought at 100, stop 90"
    assert [r["ticker"] for r in paper.open_trades(http.orders, http("GET", "/v2/positions", None))] == ["BBB"]


def test_the_day_is_finished_once_and_a_holiday_does_nothing():
    http, state = Alpaca(), {}
    http.add("young", "2026-12-24")
    paper.expire(state, at("2026-12-30"), http)
    n = len(http.calls)
    paper.expire(state, at("2026-12-30", 30), http)
    assert len(http.calls) == n, "nothing left to do today: no more questions to Alpaca"
    http.add("old", "2026-11-24", sym="OLD")
    paper.expire(state, at("2027-01-01"), http)
    assert not any(m != "GET" for m, _ in http.calls), "the exchange is closed"


def test_two_trades_in_one_stock_end_separately_and_exited_ones_are_left_alone():
    http, state = Alpaca(), {}
    http.add("one", "2026-12-01", qty="10")
    http.add("two", "2026-12-24", qty="7")
    http.add("done", "2026-12-01", sym="CCC", legs=[{"id": "x", "status": "filled", "stop_price": "90", "filled_avg_price": "90"}])
    http.add("arena", "2026-12-01", sym="DDD", client_order_id="ar-brain_ok-brain-DDD-1")
    http.add("fund", "2026-12-01", sym="TLT", client_order_id="bt-A-TLT-buy-20261201")
    for m in (0, 5, 10):
        paper.expire(state, at("2026-12-31", m), http)
    assert sorted(http.sales()) == ["AAA", "DDD"] and http.held()["AAA"] == 7
    assert paper.arena_trades(http.orders)[0]["r"] == 0.5


def test_a_long_queue_is_worked_off_oldest_first_and_a_refusal_does_not_block_it():
    http, state = Alpaca(), {}
    for i in range(12):
        http.add(f"o{i}", SESSIONS[1 + i // 2], sym=f"S{i}")
    http.refuse = ("S0",)
    said = [line for m in range(0, 40, 5) for line in paper.expire(state, at("2026-12-31", m), http)]
    assert len(http.sales()) == 11 and http.sales()[0] in {f"S{i}" for i in range(1, 8)}
    assert sum("NOT closed: S0" in line for line in said) == 1 and state["paper"]["clock"] == "2026-12-31"


def test_a_real_account_is_never_touched():
    http = Alpaca(number="5AB1")
    http.add("old", "2026-12-01")
    with pytest.raises(paper.NotPaper):
        paper.expire({}, at("2026-12-31"), http)
    assert not any(m != "GET" for m, _ in http.calls)


IDEA = {"ticker": "ABC", "level": "LOW", "setup": "bounce", "at": "2026-12-31T14:50:00+00:00", "price": 100.0,
        "stop": 95.0, "target": 110.0}
CAND = {"arena": "brain_ok", "ticker": "XYZ", "setup": "brain", "stop": 95.0, "target": 110.0}


def test_a_full_account_places_nothing_and_says_so_once():
    http, state = Alpaca(power=str(paper.RESERVE + 100)), {}
    for m in (0, 5):
        said = paper.mirror([IDEA], state, at("2026-12-31", m), http) + paper.mirror_arenas([CAND], state, at("2026-12-31", m), http)
        assert len(said) == (2 if m == 0 else 0), "logged once, not every five minutes"
        assert all("NOT placed" in s and "no room" in s for s in said)
    assert not http.orders
    assert paper.record(http)["full"] is True
    p = paper.record(http) | {"closed": 1}
    assert "NO ROOM" in "\n".join(paper.lines(p))
    roomy = Alpaca()
    assert "practice trade: ABC" in paper.mirror([IDEA], {}, at("2026-12-31"), roomy)[0] and "full" not in paper.record(roomy)


def test_alpacas_reason_reaches_the_log(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, "Forbidden", {}, io.BytesIO(
            json.dumps({"code": 40310000, "message": "insufficient buying power"}).encode()))
    monkeypatch.setattr(paper.urllib.request, "urlopen", urlopen)
    code = 403
    with pytest.raises(paper.Refused, match="insufficient buying power"):
        paper._call("POST", "/v2/orders", {})
    code = 503
    with pytest.raises(urllib.error.HTTPError):
        paper._call("POST", "/v2/orders", {})


def test_the_watcher_closes_old_trades_and_a_failure_there_does_not_stop_new_ones(monkeypatch):
    http, state = Alpaca(), {}
    http.add("old", "2026-12-01")
    watcher.practice(state, at("2026-12-31"), {}, http=http)
    assert "closed" in watcher.practice(state, at("2026-12-31", 6), {}, http=http)[0]

    def broken(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(paper, "expire", broken)
    assert "practice trade: ABC" in watcher.practice({}, at("2026-12-31"), {"ideas_recent": [IDEA]}, http=http)[0]


def test_dates_are_eastern():
    assert paper._et(datetime(2026, 12, 31, 3, tzinfo=timezone.utc)).date().isoformat() == "2026-12-30"

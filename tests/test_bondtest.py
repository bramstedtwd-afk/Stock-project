"""The bond-calendar paper test: right days, paper only, never twice, judged on cost."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from stocksage import bondtest as bt
from stocksage import paper, watcher

DAYS = [d.isoformat() for k in range(75) if (d := date(2026, 12, 1) + timedelta(days=k)).weekday() < 5
        and d.isoformat() not in ("2026-12-25", "2027-01-01", "2027-01-18")]
XML = """<AuctionCalendar><EndDate>2027-05-01</EndDate>
<AuctionCalendarDate><SecurityTermWeekYear>3-Year</SecurityTermWeekYear><AuctionDate>2027-01-05</AuctionDate></AuctionCalendarDate>
<AuctionCalendarDate><SecurityTermWeekYear>9-Year 10-Month</SecurityTermWeekYear><AuctionDate>2027-01-12</AuctionDate></AuctionCalendarDate>
<AuctionCalendarDate><SecurityTermWeekYear>30-Year</SecurityTermWeekYear><AuctionDate>2027-01-13</AuctionDate></AuctionCalendarDate>
</AuctionCalendar>"""
ANNOUNCED = json.dumps([{"securityTerm": "4-Week", "competitiveAuctionCloseDate": "2026-12-30T00:00:00"},
                        {"securityTerm": "20-Year", "competitiveAuctionCloseDate": "2027-01-20T00:00:00"}])


def fetch(url):
    return ANNOUNCED if "treasurydirect" in url else XML


def at(day, hour=15, minute=55):
    """`day` at an Eastern time (winter: UTC-5)."""
    return datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00+00:00") + timedelta(hours=5)


class Fake:
    def __init__(self, spy_ahead=True, number="PA1", early=()):
        self.spy_ahead, self.number, self.early = spy_ahead, number, early
        self.sent, self.orders, self.fail, self.power, self.refuse = [], {}, None, "200000", False

    def __call__(self, method, url, body):
        if "/v2/calendar" in url:
            return [{"date": d, "open": "09:30", "close": "13:00" if d in self.early else "16:00"} for d in DAYS]
        if url.endswith("/v2/account"):
            return {"account_number": self.number, "buying_power": self.power}
        if "/quotes/latest" in url:
            return {"quote": {"bp": 99.99, "ap": 100.01}}
        if "/bars?" in url:
            up = ("SPY" in url) == self.spy_ahead
            return {"bars": [{"t": d + "T05:00:00Z", "c": 100 + (0.5 * i if up else 0)} for i, d in enumerate(["2026-11-30", *DAYS[:40]])]}
        if "by_client_order_id" in url:
            if url.split("client_order_id=")[1] not in self.orders:
                raise paper.Refused(404, "order not found")          # what Alpaca really answers
            return self.orders[url.split("client_order_id=")[1]]
        if method == "POST":
            if self.fail == body["client_order_id"]:
                raise OSError("dropped")
            if self.refuse:
                raise paper.Refused(403, "insufficient buying power")
            self.sent.append(body)
            self.orders[body["client_order_id"]] = {"client_order_id": body["client_order_id"], "status": "filled",
                                                    "filled_qty": "100", "filled_avg_price": "100.01"}
            return {}
        raise AssertionError(url)


def moves(http):
    return [(o["client_order_id"].split("-")[1], o["side"], o["symbol"]) for o in http.sent]


def test_only_long_auctions_count_reopenings_included():
    got = bt.read_schedule(XML)
    assert got == {"auctions": ["2027-01-12", "2027-01-13"], "through": "2027-05-01"}
    assert bt.read_announced(ANNOUNCED) == ["2027-01-20"]
    with pytest.raises(ValueError):
        bt.read_schedule("<html>blocked</html>")


def test_rule_a_is_out_from_five_days_before_until_the_auction_day_close():
    sch = {"auctions": ["2027-01-12", "2027-01-13"], "through": "2027-05-01"}
    held = {d: bt.want_a(d, DAYS, sch) for d in DAYS if "2027-01-01" < d < "2027-01-16"}
    assert held["2027-01-04"] == "TLT" and held["2027-01-05"] == "CASH", "the 5th trading day before Jan 12"
    assert held["2027-01-12"] == "CASH", "the 30-year is the next day"
    assert held["2027-01-13"] == "TLT", "back in at the auction day's close"
    assert bt.want_a("2027-01-05", DAYS, dict(sch, through="2027-01-08")) is None, "unknown dates are not guessed"
    assert bt.want_a("2027-01-05", DAYS, None) is None


def test_rule_b_decides_once_with_four_days_left_and_ends_with_the_month():
    assert [bt.days_left(d, DAYS) for d in ("2026-12-24", "2026-12-28", "2026-12-31")] == [4, 3, 0]
    for ahead, want in ((True, "TLT"), (False, "SPY")):
        assert bt.want_b("2026-12-24", DAYS, "SPY", at("2026-12-24"), Fake(ahead)) == want
    assert bt.want_b("2026-12-28", DAYS, "TLT", at("2026-12-28"), None) == "TLT"
    assert bt.want_b("2026-12-28", DAYS, "CASH", at("2026-12-28"), None) == "SPY", "a late start does not decide"
    assert bt.want_b("2026-12-31", DAYS, "TLT", at("2026-12-31"), None) == "SPY"


def test_a_month_end_on_paper_from_start_to_finish():
    http, book = Fake(early=("2026-12-24",)), {}
    assert bt.step(book, at("2026-12-23", 14), http, fetch) == [] and not http.sent, "hours before the close"
    bt.step(book, at("2026-12-23"), http, fetch)
    assert moves(http) == [("A", "buy", "TLT"), ("B", "buy", "SPY")]
    bt.step(book, at("2026-12-23", 15, 56), http, fetch)
    assert len(http.sent) == 2, "once a day"
    bt.step(book, at("2026-12-24", 12, 55), http, fetch)
    assert moves(http)[2:] == [("B", "sell", "SPY"), ("B", "buy", "TLT")], "a half day closes at 1 PM"
    bt.step(book, at("2026-12-24"), http, fetch)
    for d in ("2026-12-28", "2026-12-29", "2026-12-30"):
        bt.step(book, at(d), http, fetch)
    assert len(http.sent) == 4
    bt.step(book, at("2026-12-31"), http, fetch)
    assert moves(http)[4:] == [("B", "sell", "TLT"), ("B", "buy", "SPY")]
    bt.step(book, at("2027-01-05"), http, fetch)
    assert moves(http)[6:] == [("A", "sell", "TLT")]
    assert all(o["client_order_id"].startswith("bt-") for o in http.sent)
    assert not any(paper.CLIENT_RE.match(o["client_order_id"]) or paper.ARENA_RE.match(o["client_order_id"])
                   for o in http.sent), "never graded as a practice idea"
    bt.step(book, at("2027-01-05", 16, 30), http, fetch)
    r = bt.report(book)
    assert r["A"]["fills"] == 2 and r["B"]["fills"] == 5 and r["A"]["hold"] == "CASH"
    assert "too early" in r["B"]["verdict"] and "cost" in " ".join(bt.lines(book, r))


def test_a_send_that_fails_between_the_two_halves_is_finished_not_repeated():
    http, book = Fake(), {}
    bt.step(book, at("2026-12-23"), http, fetch)
    http.fail = "bt-B-TLT-buy-20261224"
    said = bt.step(book, at("2026-12-24"), http, fetch)
    assert "not done yet (OSError: dropped)" in said[-1] and book["rules"]["B"]["hold"] == "CASH"
    http.fail = None
    bt.step(book, at("2026-12-24", 15, 56), http, fetch)
    assert moves(http)[2:] == [("B", "sell", "SPY"), ("B", "buy", "TLT")] and book["rules"]["B"]["hold"] == "TLT"


@pytest.mark.parametrize("power,refuse", [("0", False), ("200000", True)])
def test_a_full_practice_account_is_priced_from_the_quotes(power, refuse):
    """2026-12-30: no buying power, and the log said only '404 not found'."""
    http, book = Fake(), {}
    http.power, http.refuse = power, refuse
    said = bt.step(book, at("2026-12-23"), http, fetch)
    assert not http.sent and "at the live quote" in said[0] and ("insufficient" in said[0]) == refuse
    http.power, http.refuse = "200000", False
    bt.step(book, at("2026-12-24"), http, fetch)
    assert moves(http) == [("B", "buy", "TLT")], "the quoted SPY is sold at the quote: there are no shares to sell"
    bt.step(book, at("2026-12-24", 16, 30), http, fetch)
    r = bt.report(book)
    assert r["B"]["fills"] == 3 and r["B"]["quoted"] == 2 and "live quotes" in " ".join(bt.lines(book, r))
    assert [t["px"] for t in book["trades"]][:3] == [100.01, 100.01, 99.99]


def test_room_for_one_buy_is_not_spent_twice():
    http, book = Fake(), {}
    http.power = "15000"
    bt.step(book, at("2026-12-23"), http, fetch)
    assert moves(http) == [("A", "buy", "TLT")] and book["trades"][1]["quoted"]


def test_an_order_alpaca_has_is_not_sent_again_after_a_lost_answer():
    http = Fake()

    def lossy(method, url, body):
        got = http(method, url, body)
        if method == "POST":
            raise OSError("answer lost")
        return got
    book = {}
    bt.step(book, at("2026-12-23"), lossy, fetch)
    bt.step(book, at("2026-12-23", 15, 56), lossy, fetch)
    assert moves(http) == [("A", "buy", "TLT"), ("B", "buy", "SPY")]


def test_a_buy_that_never_filled_leaves_the_rule_in_cash():
    http, book = Fake(), {}
    bt.step(book, at("2026-12-23"), http, fetch)
    http.orders["bt-A-TLT-buy-20261223"] = {"status": "expired", "filled_qty": "0"}
    bt.step(book, at("2026-12-23", 17), http, fetch)
    assert book["rules"]["A"]["hold"] == "CASH"
    bt.step(book, at("2026-12-24"), http, fetch)
    assert ("A", "buy", "TLT") in moves(http)[2:]


def test_a_live_account_is_refused_and_the_watcher_survives(monkeypatch):
    http = Fake(number="123")
    with pytest.raises(paper.NotPaper):
        bt.step({}, at("2026-12-23"), http, fetch)
    assert not http.sent
    monkeypatch.setattr(watcher, "log", lambda *a, **k: None)
    assert watcher.bond_test(at("2026-12-23")) == [], "no keys, no test"
    assert watcher.bond_test(at("2026-12-23"), http=http, fetch=fetch) == []


def test_the_watcher_remembers_orders_and_never_starts_over_from_a_damaged_file(monkeypatch):
    monkeypatch.setattr(watcher, "log", lambda *a, **k: None)
    http = Fake()
    watcher.bond_test(at("2026-12-23"), http=http, fetch=fetch)
    assert bt.load()["rules"]["A"]["hold"] == "TLT"
    bt.path().write_text("{broken", encoding="utf-8")
    watcher.bond_test(at("2026-12-23", 15, 57), http=http, fetch=fetch)
    assert len(http.sent) == 2 and bt.path().read_text(encoding="utf-8") == "{broken"


def test_the_schedule_survives_a_failed_read():
    http, book = Fake(), {}
    bt.step(book, at("2026-12-23"), http, fetch)

    def down(url):
        raise OSError
    bt.step(book, at("2026-12-24"), http, down)
    assert book["schedule"]["auctions"] == ["2027-01-12", "2027-01-13", "2027-01-20"]


@pytest.mark.parametrize("ask,verdict", [(100.02, "low enough"), (100.06, "on the edge"), (100.2, "too costly")])
def test_the_verdict_is_on_cost_after_forty_fills(ask, verdict):
    q = {"bid": 100.0, "ask": ask}
    book = {"trades": [{"rule": "A", "day": "2026-12-23", "ticker": "TLT", "side": "buy", "cid": str(i), "q": q,
                        "px": (100 + ask) / 2, "qty": 1} for i in range(40)]}
    assert verdict in bt.report(book)["A"]["verdict"]

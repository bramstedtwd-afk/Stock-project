"""Offline tests for Claude's 2026-12-22 audit Phase A fixes (items 1, 4, 5, 6, 7, 8)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from stocksage import journal as jr, paper, runpack, watcher

NOW = datetime(2026, 12, 22, 16, 0, tzinfo=timezone.utc)


def test_item1_idea_template_includes_target_and_produces_ideas_recent():
    routine = (Path(__file__).resolve().parent.parent / "ROUTINE.md").read_text(encoding="utf-8")
    pack = runpack.build_run_pack({"as_of": NOW.isoformat()}, {"as_of": NOW.isoformat()})
    expected = "IDEA | time | BUY or SELL | TICKER | setup word | price now | [LEVEL] entry <price> stop <price> target <price>, why (taken or not)"
    assert expected in routine
    assert expected in pack

    # Filling the literal template directly produces an ideas_recent row
    filled = "IDEA | 2026-12-22T15:30Z | BUY | AMGN | pullback | 470.00 | [HIGH] entry 465.00 stop 440.00 target 515.00, pullback to 21d (taken)"
    rows = jr.ideas_recent(filled, now=NOW)
    assert len(rows) == 1
    assert rows[0]["ticker"] == "AMGN"
    assert rows[0]["entry"] == 465.0 and rows[0]["stop"] == 440.0 and rows[0]["target"] == 515.0

    # When target is omitted, derive 2:1 from entry (if waiting) or price now
    no_target_wait = "IDEA | 2026-12-22T15:30Z | BUY | AMT | pullback | 104.00 | [MEDIUM] entry 100.00 stop 95.00, wait for dip"
    no_target_now = "IDEA | 2026-12-22T15:30Z | BUY | DIS | pullback | 100.00 | [LOW] stop 95.00, buy now"
    derived = {r["ticker"]: r for r in jr.ideas_recent(no_target_wait + "\n" + no_target_now, now=NOW)}
    assert derived["AMT"]["target"] == 110.0 and derived["AMT"]["entry"] == 100.0
    assert derived["DIS"]["target"] == 110.0 and "entry" not in derived["DIS"]


def test_item4_and_item5_paper_open_mark_to_market_and_arena_lines_no_fallback():
    ordinary = {
        "closed": 31,
        "by_confidence": {"LOW": {"trades": 31, "avg_r": -0.65, "t": -2.0, "won": 0.25, "verdict": "no clear edge yet"}},
        "by_setup": {},
    }
    # Item 5: must NOT fall back to ordinary record when arenas key is absent
    assert paper.arena_lines(ordinary) == []

    orders = [
        {
            "client_order_id": "ss-LOW-bounce-AAA-1",
            "status": "filled",
            "symbol": "AAA",
            "filled_avg_price": "100",
            "filled_qty": "10",
            "filled_at": "2026-12-10T15:00:00Z",
            "legs": [
                {"stop_price": "95", "status": "canceled"},
                {"limit_price": "110", "status": "filled", "filled_avg_price": "95", "filled_at": "2026-12-12T15:00:00Z"},
            ],
        },
        {
            "client_order_id": "ss-LOW-bounce-BBB-2",
            "status": "filled",
            "symbol": "BBB",
            "filled_avg_price": "100",
            "filled_qty": "10",
            "filled_at": "2026-12-17T15:00:00Z",
            "legs": [
                {"stop_price": "95", "status": "held"},
                {"limit_price": "115", "status": "new"},
            ],
        },
        {
            "client_order_id": "ar-trend_macro-trend-GLD-3",
            "status": "filled",
            "symbol": "GLD",
            "filled_avg_price": "200",
            "filled_qty": "5",
            "filled_at": "2026-12-18T15:00:00Z",
            "legs": [
                {"stop_price": "190", "status": "held"},
                {"limit_price": "220", "status": "new"},
            ],
        },
    ]
    positions = [
        {"symbol": "BBB", "qty": "10", "current_price": "107.50", "unrealized_pl": "75.0"},
        {"symbol": "GLD", "qty": "5", "current_price": "210.00", "unrealized_pl": "50.0"},
    ]

    def fake_http(method, url, body):
        if url.endswith("/v2/account"):
            return {"account_number": "PA3TEST", "equity": "100000", "cash": "90000"}
        if "/v2/positions" in url:
            return positions
        if "/v2/orders" in url:
            return orders
        raise AssertionError(url)

    rec = paper.record(http=fake_http)
    assert rec["closed"] == 1
    assert rec["open"]["count"] == 1 and rec["open"]["up"] == 1 and rec["open"]["avg_r"] == 1.5
    assert rec["positions_open"] == {"count": 2, "up": 2, "unrealized_pl": 125.0}
    assert rec["arenas"]["closed"] == 0 and rec["arenas"]["open"]["count"] == 1

    rendered_p = "\n".join(paper.lines(rec))
    assert "1 closed, 1 open (1 up, avg +1.50R, +75 paper)" in rendered_p
    assert "all open paper positions (mark-to-market): 2 (2 up, +125 paper)" in rendered_p

    rendered_a = "\n".join(paper.arena_lines(rec))
    assert "PAPER ARENA" in rendered_a and "0 closed, 1 open (1 up, avg +1.00R, +50 paper)" in rendered_a
    assert "arena trend_macro" in rendered_a


def test_item6_and_item7_stop_and_forecast_rules():
    routine = (Path(__file__).resolve().parent.parent / "ROUTINE.md").read_text(encoding="utf-8")
    pack = runpack.build_run_pack({"as_of": NOW.isoformat()}, {"as_of": NOW.isoformat()})
    assert "ONLY when a stop or target changes" in routine
    assert "3:35 PM ET" in routine and "STOP" in routine
    assert "10:35 AM ET" in routine and "FORECAST" in routine
    assert "FORECAST` line" in pack and "10:30–11:30 ET" in pack


def test_item8_watcher_logs_network_cause_and_drive_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    logged: list[str] = []
    monkeypatch.setattr(watcher, "log", lambda msg: logged.append(msg))

    state: dict = {}

    def broken(name):
        raise OSError("DNS lookup failed?token=secret Bearer abc123")

    watcher.read_memory(state, NOW, reader=broken)
    assert "drive_down_since" in state and state["drive_err_count"] == 1
    assert "OSError" in logged[0] and "DNS lookup failed" in logged[0]
    assert "secret" not in logged[0] and "abc123" not in logged[0]

    watcher.read_memory(state, NOW + timedelta(minutes=17), reader=lambda name: '{"open": []}')
    assert "drive_down_since" not in state
    assert any("Drive connection recovered" in m and "17m" in m and "1 error(s)" in m for m in logged)

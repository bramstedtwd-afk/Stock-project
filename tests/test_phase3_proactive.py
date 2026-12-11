"""Offline tests for Phase 3: Post-Close Daily Auditor, Big-Account Wealth Guard, and Mobile Dashboard."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from stocksage import mobile, notify, postclose, today
from stocksage.db import Database


def test_postclose_audit_catches_missing_runs_watch_mismatch_restarts_and_stays_push_safe():
    tags = "\n".join([
        "RUN | 2026-12-10T12:35Z | 380.00 | 50.00 | v53: 7:35 AM ET",
        "RUN | 2026-12-10T13:35Z | 0 | 0 | v53: blind run",
        "WAKE | 2026-12-10T15:00Z | NEWS: AAPL opinion",
        "IDEA | 2026-12-10T15:35Z | BUY | DIS | brain | 132.00 | [MEDIUM] entry 130 stop 125",
    ])
    mem = {
        "open": [{"ticker": "AAPL", "entry": 345.0}],
        "idea_watch": [],
        "vs_market": {"edge": 0.012},
        "recent": [{"ticker": "CMCSA", "closed": "2026-12-10T16:51+00:00", "ret": 0.039, "exit": "profit"}],
        "ideas": {"by_setup_regime": {"brain|down": {"ideas": 49, "avg_5d": -0.009}}},
    }
    wlog = "2026-12-10 08:33:07 was not running (last sign of life 900 minutes ago)\n"
    ov = {"done": {"buy": "2026-12-09", "sell": "2026-12-09"}}

    rep = postclose.audit_day(tags, mem, watcher_log=wlog, overnight=ov, day=date(2026, 12, 10))
    joined = "\n".join(i["what"] for i in rep["issues"])
    assert "blind RUN" in joined
    assert "Missing scheduled" in joined
    assert "Entry-watch mismatch: DIS" in joined
    assert "NEWS wake-up" in joined
    assert "restarted" in joined
    assert "Overnight paper test" in joined
    assert "$" not in rep["summary_line"] and "380" not in rep["summary_line"]
    assert "v53" in rep["summary_line"] and "+1.2%" in rep["summary_line"]
    assert "STOCKSAGE POST-CLOSE AUDIT" in postclose.render_audit(rep)


def test_notify_daily_trader_summary_sends_once_after_close():
    db = Database(":memory:")
    sent = []

    def fake_post(url, data, headers):
        sent.append((headers["Title"], data.decode()))

    rep = {"day": "2026-12-10", "summary_line": "2026-12-10 (v53): 12 runs, 1 fills.", "issues": []}
    early = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)    # 2:00 PM ET
    after = datetime(2026, 12, 10, 21, 30, tzinfo=timezone.utc)   # 4:30 PM ET
    assert not notify.daily_trader_summary(db, rep, topic="t", post=fake_post, now=early)
    assert notify.daily_trader_summary(db, rep, topic="t", post=fake_post, now=after)
    assert not notify.daily_trader_summary(db, rep, topic="t", post=fake_post, now=after)
    assert len(sent) == 1 and sent[0][0] == "StockSage EOD (2026-12-10)"


def test_today_wealth_guard_tax_loss_wash_sale_and_stress():
    positions = [
        {"ticker": "LOSR", "shares": 10, "price": 80.0, "avg_cost": 100.0},
        {"ticker": "TINY", "shares": 1, "price": 90.0, "avg_cost": 100.0},
        {"ticker": "WINR", "shares": 10, "price": 120.0, "avg_cost": 100.0},
    ]
    tlh = today.tax_loss_candidates(positions)
    assert len(tlh) == 1 and "LOSR" in tlh[0] and "$200" in tlh[0]

    db = Database(":memory:")
    now = datetime(2026, 12, 10, 16, 0, tzinfo=timezone.utc)
    d_buy = (now - timedelta(days=20)).isoformat()
    d_sell = (now - timedelta(days=10)).isoformat()
    db.conn.execute("INSERT INTO rh_orders (order_id, ticker, side, quantity, price, executed_at) VALUES (?,?,?,?,?,?)",
                    ("o1", "WASH", "buy", 5, 100.0, d_buy))
    db.conn.execute("INSERT INTO rh_orders (order_id, ticker, side, quantity, price, executed_at) VALUES (?,?,?,?,?,?)",
                    ("o2", "WASH", "sell", 5, 90.0, d_sell))
    db.conn.commit()
    timers = today.wash_sale_timers(db, now=now)
    assert len(timers) == 1 and "WASH" in timers[0] and "20 day(s) left" in timers[0]

    stress = today.concentration_stress([
        {"positions": [{"ticker": "NVDA", "market_value": 6000.0}, {"ticker": "VTI", "market_value": 4000.0}]}
    ])
    assert len(stress) == 1 and "NVDA" in stress[0] and "60%" in stress[0] and "-12.0%" in stress[0]


def test_mobile_dashboard_shows_dossier_and_audit_safely(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    (tmp_path / "today.txt").write_text("STOCKSAGE TODAY\nAll clear", encoding="utf-8")
    (tmp_path / "dossier.md").write_text("# Dossier\n<script>alert(1)</script>NVDA", encoding="utf-8")
    (tmp_path / "last_audit.txt").write_text("AUDIT <b>test</b>", encoding="utf-8")
    (tmp_path / "watcher_state.json").write_text(
        '{"checked": "2026-12-10T20:00:00+00:00", "fires_today": 2}', encoding="utf-8"
    )
    (tmp_path / "watcher_memory.json").write_text(
        '{"regime_now": "down", "idea_watch": [{"ticker": "DIS"}], "paper": {"arenas": {"closed": 4}}}',
        encoding="utf-8",
    )
    page = mobile.render_page(path=tmp_path / "today.txt")
    assert "<b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "Proactive Scout Dossier" in page and "Post-Close Daily Audit" in page
    assert "Regime: down" in page and "Entry watches: 1" in page and "Paper Arena: 4 closed" in page

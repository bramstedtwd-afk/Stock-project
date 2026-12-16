"""Offline tests for cloud-trader outage protection, Shadow Co-Trader, and live-feed fixes."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

from stocksage import drive_api, live, mobile, postclose, scout, shadow, watcher


def _quotes(table):
    def q(t):
        price, change = table[t]
        return {"symbol": t, "price": price, "day_change": change}
    return q


def _pushes(monkeypatch):
    monkeypatch.setenv("STOCKSAGE_NTFY_TOPIC", "test-topic")
    got = []
    return got, lambda url, data, headers: got.append((headers["Title"], data.decode()))


def test_trader_offline_detection_and_minimal_fixture():
    # Tue 2026-11-03 16:55 UTC = 11:55 AM ET (20 min after 11:35 AM slot)
    now = datetime(2026, 11, 3, 16, 55, tzinfo=timezone.utc)
    assert watcher.trader_offline(now, {}) == (False, "")
    assert watcher.trader_offline(now, {"trader": {"last_run": "2026-11-03T16:37+00:00"}}) == (False, "")

    off, why = watcher.trader_offline(now, {"trader": {"last_run": "2026-11-03T15:37+00:00"}})
    assert off and "11:35 AM ET" in why

    off_wake, why_wake = watcher.trader_offline(
        datetime(2026, 11, 3, 16, 20, tzinfo=timezone.utc),
        {"trader": {"last_run": "2026-11-03T15:37+00:00"}},
        {"last_fire": "2026-11-03T16:00:00+00:00"},
    )
    assert off_wake and "unanswered" in why_wake

    off_manual, why_manual = watcher.trader_offline(
        datetime(2026, 11, 3, 2, 0, tzinfo=timezone.utc),
        {},
        {"outage_until": "2026-11-03T18:00:00+00:00"},
    )
    assert off_manual and "outage mode" in why_manual


def test_offline_stop_and_action_phone_alerts_are_immediate_and_privacy_safe(monkeypatch, tmp_path):
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    monkeypatch.setenv(watcher.URL_VAR, "https://api.anthropic.com/v1/claude_code/routines/trig_X/fire")
    monkeypatch.setenv(watcher.TOKEN_VAR, "tok")
    got, push = _pushes(monkeypatch)

    now = datetime(2026, 11, 3, 16, 55, tzinfo=timezone.utc)
    mem = {
        "open": [
            {"ticker": "SPG", "dollars_in": 75.0, "entry": 229.33, "stop": 218.49, "target": 251.0},
            {"ticker": "WMT", "dollars_in": 58.0, "entry": 125.64, "stop": 117.35, "target": 142.20},
        ],
        "trader": {"equity": 376.0, "last_run": "2026-11-03T15:37+00:00"},
    }
    state: dict = {}
    table = {"SPG": (218.0, -0.025), "WMT": (118.2, -0.015), "SPY": (690.0, -0.005)}

    watcher.tick(state, now, quote=_quotes(table), crypto_quote=lambda t: None, news=None,
                 memory=mem, post=lambda u, t, b: None, push=push)

    titles = [t for t, _ in got]
    assert "StockSage: STOP touched (trader offline)" in titles
    assert "StockSage: NEAR on WMT (trader offline)" in titles
    for _, body in got:
        assert not re.search(r"\$|\d{4,}", body)

    # Repeat tick 1 minute later must not spam NEAR on WMT again.
    got.clear()
    watcher.tick(state, now + timedelta(minutes=1), quote=_quotes(table), crypto_quote=lambda t: None, news=None,
                 memory=mem, post=lambda u, t, b: None, push=push)
    assert got == []


def test_shadow_report_render_and_privacy_safe_push(monkeypatch):
    got, push = _pushes(monkeypatch)
    now = datetime(2026, 12, 16, 14, 30, tzinfo=timezone.utc)
    mem = {
        "regime_now": "down",
        "trader": {"last_run": "2026-12-15T22:38+00:00"},
        "open": [
            {"ticker": "SPG", "dollars_in": 75.0, "entry": 229.33, "stop": 218.49, "target": 251.0},
            {"ticker": "PCG", "dollars_in": 43.5, "entry": 14.53, "stop": 13.40, "target": 16.60},
        ],
    }
    brief = {
        "market": {"regime": {"label": "down"}},
        "live": {"calendar": [{"impact": "High", "et": "Wed 08:30 AM ET", "title": "Retail Sales m/m", "forecast": "0.0%", "previous": "0.2%"}]},
        "focus": [],
        "candidates": [
            {"ticker": "DIS", "verdict": "BUY", "price": 132.21, "stop": 124.65, "target": 147.32, "earnings_blackout": False},
        ],
        "evidence": {"DIS": {"buy": {"edge": 0.012, "lower": 0.002, "backed": True, "n": 150, "dates": 40, "hit_rate": 0.65}}},
    }
    state = {"outage_until": "2026-12-16T19:15:00+00:00"}
    dossier = "## 3. Priority Catalysts\n- [`contract`] `GEO` ($49.7M)\n## 4. Next\n"
    table = {"SPG": (219.50, -0.005), "PCG": (14.80, 0.01), "SPY": (687.50, -0.002)}

    rep = shadow.build_shadow_report(mem, brief, state=state, dossier=dossier, quote=_quotes(table), now=now, use_gemini=False)
    assert rep["trader_offline"] is True
    assert rep["holdings"][0]["ticker"] == "SPG" and rep["holdings"][0]["status"] == "NEAR STOP"
    assert rep["candidates"][0]["ticker"] == "DIS"

    txt = shadow.render_shadow_brief(rep)
    assert "SHADOW CO-TRADER BRIEF" in txt
    assert "[NEAR STOP] SPG" in txt
    assert "Retail Sales m/m" in txt
    assert "StockSage never places trades" in txt

    assert shadow.push_summary(rep, push=push) is True
    assert len(got) == 1
    assert "SPG NEAR STOP" in got[0][1]
    assert not re.search(r"\$|\d{4,}", got[0][1])


def test_mobile_renders_shadow_card_and_offline_chip(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    (tmp_path / "today.txt").write_text("STOCKSAGE TODAY\nAll clear", encoding="utf-8")
    (tmp_path / "shadow_brief.txt").write_text("SHADOW <script>x</script>\n[NEAR STOP] SPG", encoding="utf-8")
    (tmp_path / "watcher_state.json").write_text(
        json.dumps({"checked": "2026-12-16T14:30:00+00:00", "outage_until": "2026-12-16T20:00:00+00:00"}),
        encoding="utf-8",
    )
    (tmp_path / "watcher_memory.json").write_text('{"regime_now": "down"}', encoding="utf-8")

    now_ts = datetime(2026, 12, 16, 14, 31, tzinfo=timezone.utc).timestamp()
    page = mobile.render_page(now=now_ts, path=tmp_path / "today.txt")
    assert "Shadow Co-Trader Brief" in page
    assert "&lt;script&gt;x&lt;/script&gt;" in page
    assert "Trader: OFFLINE" in page


def test_postclose_audit_gives_10_min_grace_before_flagging_scheduled_run():
    tags = "\n".join(
        f"RUN | 2026-12-15T{h:02d}:37Z | 380.00 | 50.00 | v53: run"
        for h in range(12, 23)
    )
    day = date(2026, 12, 15)
    # 6:32 PM ET (23:32 UTC): 6:35 PM ET slot hasn't arrived yet -> no missing 6:35PM issue.
    before = postclose.audit_day(tags, {}, day=day, now=datetime(2026, 12, 15, 23, 32, tzinfo=timezone.utc))
    assert not any("6:35PM" in i["what"] for i in before["issues"])

    # 6:50 PM ET (23:50 UTC): 6:35 PM ET slot is >15m overdue -> flags missing 6:35PM.
    after = postclose.audit_day(tags, {}, day=day, now=datetime(2026, 12, 15, 23, 50, tzinfo=timezone.utc))
    assert any("6:35PM" in i["what"] for i in after["issues"])


def test_drive_retry_recovers_transient_and_fails_fast_on_invalid_grant():
    class ServerNotFoundError(Exception):
        pass

    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ServerNotFoundError("dns blip")
        return "ok"

    assert drive_api._retry(flaky, attempts=3, delays=(0.0, 0.0)) == "ok"
    assert calls["n"] == 3

    bad_calls = {"n": 0}

    def dead():
        bad_calls["n"] += 1
        raise RuntimeError("invalid_grant: Token has been expired or revoked.")

    try:
        drive_api._retry(dead, attempts=3, delays=(0.0, 0.0))
        raise AssertionError("expected invalid_grant to raise immediately")
    except RuntimeError:
        assert bad_calls["n"] == 1


def test_live_odds_preserves_slug_and_scout_emits_pm_prefix():
    payload = [
        {
            "id": "e1",
            "title": "Fed Decision in January?",
            "slug": "fed-decision-in-january",
            "volume24hr": 50000,
            "endDate": "2027-01-28T00:00:00Z",
            "markets": [
                {"closed": False, "active": True, "groupItemTitle": "25 bps increase", "outcomePrices": '["0.80", "0.20"]'},
            ],
        }
    ]
    rows = live.odds(fetch=lambda u: json.dumps(payload))
    assert rows[0]["slug"] == "fed-decision-in-january"
    dossier = scout.build_dossier({"live": {"odds": rows}})
    assert "`pm:fed-decision-in-january`" in dossier

"""Offline tests for Phase 2 intelligence: vol/correlation, AI news triage, option protection, Paper Arena."""

from __future__ import annotations

from datetime import datetime, timezone

from stocksage import confidence, paper, vol, watcher

NOW = datetime(2026, 12, 10, 16, 5, tzinfo=timezone.utc)   # 11:05 AM ET, regular hours


def test_vol_rank_and_high_correlations():
    # Calm year followed by volatile tail -> expensive rank
    calm = [100.0 * (1.001 if i % 2 == 0 else 0.999) for i in range(250)]
    wild = calm + [calm[-1] * (1.04 if i % 2 == 0 else 0.96) for i in range(25)]
    vr = vol.vol_rank(wild)
    assert vr["regime"] == "expensive" and vr["hv_rank"] >= 70
    assert "credit spread" in vr["spread_hint"] and vr["expected_move_5d"] > 0

    vr_cheap = vol.vol_rank(wild, atm_iv=0.02)
    assert vr_cheap["regime"] == "cheap" and "debit spread" in vr_cheap["spread_hint"]

    # Highly correlated pair vs uncorrelated series
    a = [100.0 + (i % 5) + i * 0.2 for i in range(80)]
    b = [50.0 + ((i % 5) + i * 0.2) * 0.5 for i in range(80)]
    c = [100.0 - (i % 5) for i in range(80)]
    hits = vol.high_correlations("AAA", ["BBB", "CCC"], {"AAA": a, "BBB": b, "CCC": c})
    assert hits and hits[0][0] == "BBB" and hits[0][1] >= 0.75
    assert all(t != "CCC" for t, _ in hits)


def test_confidence_adds_correlation_note_on_buys_only():
    brief = {"correlations": {"NVDA": [["AAPL", 0.82]]}}
    buy = confidence.for_trade("NVDA", "brain", side="buy", brief=brief, memory={})
    sell = confidence.for_trade("NVDA", "stop", side="sell", brief=brief, memory={})
    assert any("CORRELATION NOTE" in r and "AAPL (0.82)" in r for r in buy["reasons"])
    assert not any("CORRELATION NOTE" in r for r in sell["reasons"])


def test_watcher_triage_headline_filters_noise_and_falls_back_safely(monkeypatch):
    assert watcher.triage_headline("Any headline", "AAPL") is True   # no Gemini key -> always True
    assert watcher.triage_headline("Dan Ives says buy AAPL", "AAPL", poster=lambda p: "NO") is False
    assert watcher.triage_headline("Apple reports record quarter", "AAPL", poster=lambda p: "YES") is True

    def broken(_prompt):
        raise RuntimeError("timeout")

    assert watcher.triage_headline("Apple reports record quarter", "AAPL", poster=broken) is True

    memory = {"open": [{"ticker": "AAPL", "dollars_in": 100.0, "entry": 340.0, "opened": "2026-12-01T15:00+00:00"}]}
    news_items = [{"id": "n1", "at": NOW.isoformat(), "title": "Apple cuts full-year guidance", "source": "Reuters"}]
    ev_no = watcher.check({"news_seen": []}, NOW, watcher.holdings(memory),
                          lambda t: {"symbol": t, "price": 340.0, "day_change": 0.0},
                          lambda t: None, lambda t: news_items, triage=lambda title, tk: False)
    ev_yes = watcher.check({"news_seen": []}, NOW, watcher.holdings(memory),
                           lambda t: {"symbol": t, "price": 340.0, "day_change": 0.0},
                           lambda t: None, lambda t: news_items, triage=lambda title, tk: True)
    assert ev_no == [] and len(ev_yes) == 1 and "NEWS: AAPL" in ev_yes[0]


def test_watcher_option_positions_and_underlying_protection():
    mem = {"open": [
        {"ticker": "AMD261219C500/520", "dollars_in": 35.0, "entry": 3.5},
        {"ticker": "NVDA261219P140", "dollars_in": 40.0, "entry": 4.0},
        {"ticker": "AAPL", "dollars_in": 70.0, "entry": 345.0},
    ]}
    opts = watcher.option_positions(mem)
    assert [o["contract"] for o in opts] == ["AMD261219C500/520", "NVDA261219P140"]
    assert opts[0]["short_strike"] == 520.0 and opts[1]["short_strike"] is None

    state = {}
    quotes = {
        "AMD": {"symbol": "AMD", "price": 522.0, "day_change": 0.03, "at": NOW},
        "NVDA": {"symbol": "NVDA", "price": 152.0, "day_change": 0.05, "at": NOW},
    }
    events = watcher.option_events(state, NOW, opts, lambda t: quotes[t], ranges={"NVDA": 0.02})
    assert len(events) == 2
    assert any("AMD261219C500/520" in e and "short strike 520" in e for e in events)
    assert any("NVDA261219P140" in e and "moved +5.0% against" in e for e in events)
    assert watcher.option_events(state, NOW, opts, lambda t: quotes[t], ranges={"NVDA": 0.02}) == []


class FakeArenaAlpaca:
    def __init__(self, number="PA3ARENA"):
        self.number, self.sent = number, []

    def __call__(self, method, url, body):
        if url.endswith("/v2/account"):
            return {"account_number": self.number, "equity": "100000", "cash": "100000"}
        if "/trades/latest" in url:
            return {"trade": {"p": 100.0}}
        self.sent.append((method, url, body))
        return dict(body or {}, status="accepted")


def test_paper_strategy_arena_selection_execution_and_grading():
    brief = {
        "market": {"regime": {"label": "mixed"}},
        "evidence": {"AAA": {"buy": {"backed": True, "edge": 0.01}}, "BBB": {"buy": {"backed": False, "edge": 0.002}}},
        "focus": [
            {"ticker": "AAA", "verdict": "BUY", "price": 100.0, "stop": 95.0, "target": 110.0, "earnings_blackout": False},
            {"ticker": "BBB", "verdict": "HOLD", "price": 100.0, "stop": 95.0, "target": 110.0, "change_1d": -0.05,
             "earnings_blackout": False},
        ],
        "candidates": [
            {"ticker": "CCC", "verdict": "HOLD", "price": 100.0, "stop": 95.0, "target": 110.0, "earnings_blackout": False},
        ],
        "trials": {"changes": [{"ticker": "CCC", "kind": "results"}]},
        "contracts": {"notable": []},
        "filings": {"filings": [], "insider_clusters": []},
    }
    cands = paper.arena_candidates(brief)
    assert {(c["arena"], c["ticker"]) for c in cands} == {("brain_ok", "AAA"), ("quality_drop", "BBB"), ("catalyst", "CCC")}

    http, state = FakeArenaAlpaca(), {}
    done = paper.mirror_arenas(cands, state, now=NOW, http=http)
    assert len(done) == 3 and len(http.sent) == 3
    assert all(b["client_order_id"].startswith("ar-") for _, _, b in http.sent)
    assert paper.mirror_arenas(cands, state, now=NOW, http=http) == []

    orders = [
        {"client_order_id": "ar-brain_ok-brain-AAA-1", "status": "filled", "symbol": "AAA",
         "filled_avg_price": "100", "filled_at": "2026-12-01T15:00:00Z",
         "legs": [{"stop_price": "95", "status": "canceled"}, {"status": "filled", "filled_avg_price": "110", "filled_at": "2026-12-03T15:00:00Z"}]},
        {"client_order_id": "ar-quality_drop-drop-BBB-2", "status": "filled", "symbol": "BBB",
         "filled_avg_price": "100", "filled_at": "2026-12-01T15:00:00Z",
         "legs": [{"stop_price": "95", "status": "filled", "filled_avg_price": "95", "filled_at": "2026-12-02T15:00:00Z"}]},
    ]
    closed = paper.arena_trades(orders)
    assert [(x["arena"], x["r"]) for x in closed] == [("brain_ok", 2.0), ("quality_drop", -1.0)]
    summary = paper.summarize_arenas(closed)
    assert summary["closed"] == 2 and summary["by_arena"]["brain_ok"]["avg_r"] == 2.0
    assert "PAPER ARENA" in "\n".join(paper.arena_lines(summary))


def test_watcher_triage_headline_sends_gemini_key_in_header_not_url(monkeypatch):
    import io
    import json as json_mod
    import urllib.request

    captured = {}

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=8):
        captured["req"] = req
        payload = json_mod.dumps({"candidates": [{"content": {"parts": [{"text": "NO"}]}}]}).encode()
        return FakeResp(payload)

    monkeypatch.setenv("STOCKSAGE_GEMINI_KEY", "test-secret-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert watcher.triage_headline("Top 5 stocks to buy right now", "NVDA") is False
    req = captured["req"]
    assert req.full_url == watcher.GEMINI_URL
    assert "key=" not in req.full_url and "test-secret-key" not in req.full_url
    assert req.get_header("X-goog-api-key") == "test-secret-key"

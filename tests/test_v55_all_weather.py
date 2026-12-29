"""Offline tests for Playbook v55 all-weather upgrades: trend_macro, catalyst unlock, calm/drop condition scoring."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from pathlib import Path

from stocksage import advisor, confidence, paper, runpack, scout
from stocksage.db import Database
from stocksage.engine import Engine
from tests.conftest import make_ohlcv
from tests.test_engine import FakeMarket


def test_macro_trend_leaders_computed_and_rendered_in_dossier():
    frames = {
        "SPY": make_ohlcv(days=260, start_price=500.0, daily_drift=-0.002, seed=10),
        "QQQ": make_ohlcv(days=260, start_price=420.0, daily_drift=-0.002, seed=11),
        "GLD": make_ohlcv(days=260, start_price=200.0, daily_drift=0.003, seed=12),
        "TLT": make_ohlcv(days=260, start_price=90.0, daily_drift=0.001, seed=13),
        "XLK": make_ohlcv(days=260, start_price=200.0, daily_drift=-0.001, seed=14),
    }
    eng = Engine(db=Database(":memory:"), market=FakeMarket(frames))
    mkt = advisor.build_market_snapshot(eng)

    assert "macro_trend" in mkt and "GLD" in mkt["macro_trend"]
    assert mkt["macro_trend"]["GLD"]["vs_200d"] is not None
    assert mkt["macro_trend"]["GLD"]["m3"] is not None
    leaders = mkt["trend_leaders"]
    assert any(r["ticker"] == "GLD" and r["non_equity"] is True for r in leaders)
    assert all(r["ticker"] != "SPY" for r in leaders)

    dossier = scout.build_dossier({"market": mkt, "focus": [], "candidates": []}, {})
    assert "Multi-asset trend leaders (above 50d & 200d):" in dossier
    assert "`GLD`" in dossier


def test_catalyst_arena_unlocked_without_by_ticker_and_trend_macro_arena_runs():
    brief = {
        "market": {
            "regime": {"label": "down"},
            "trend_leaders": [
                {"ticker": "SPY", "last": 600.0, "m1": 0.03, "m3": 0.05, "non_equity": False},
                {"ticker": "GLD", "last": 340.0, "m1": 0.04, "m3": 0.09, "non_equity": True},
                {"ticker": "IEF", "last": 96.0, "m1": 0.015, "m3": 0.03, "non_equity": True},
            ],
        },
        "focus": [],
        "candidates": [],
        "trials": {"changes": [{"ticker": "LLY", "kind": "results"}]},
        "contracts": {"notable": [{"ticker": "GEO"}]},
        "filings": {
            "insider_clusters": [],
            "filings": [
                {"ticker": "TTC", "items": ["2.02"]},
                {"ticker": "BADCO", "items": ["2.02", "4.02"]},
            ],
        },
        "ranges": {"LLY": 0.025, "GLD": 0.015},
    }
    cands = paper.arena_candidates(brief, {})
    cats = [c for c in cands if c["arena"] == "catalyst"]
    cat_tickers = {c["ticker"] for c in cats}
    assert {"LLY", "GEO", "TTC"}.issubset(cat_tickers)
    assert "BADCO" not in cat_tickers

    tms = [c for c in cands if c["arena"] == "trend_macro"]
    assert [c["ticker"] for c in tms] == ["GLD", "IEF"]
    assert all(c["stop"] < c["price"] < c["target"] for c in tms)

    # mirror_arenas handles lazy stop/target for catalyst tickers outside brief candidate prices
    sent = []

    def fake_http(method, url, body=None):
        if url.endswith("/v2/account"):
            return {"account_number": "PA123456", "status": "ACTIVE", "equity": "100000"}
        if "/trades/latest" in url:
            return {"trade": {"p": 850.0}}
        sent.append((method, url, body))
        return {"id": "ord-cat-1"}

    now = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)
    out = paper.mirror_arenas([cats[0]], {}, now=now, http=fake_http)
    assert len(out) == 1 and "arena catalyst: LLY" in out[0]
    assert sent[0][2]["order_class"] == "bracket"
    assert sent[0][2]["stop_loss"]["stop_price"] < 850.0 < sent[0][2]["take_profit"]["limit_price"]


def test_confidence_condition_points_calm_penalty_and_drop_credit():
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    mem_cond = {
        "ideas": {
            "by_condition": {
                "calm": {"ideas": 808, "avg_5d": -0.0078, "t": -4.37, "verdict": "losing money: do less of this"},
                "drop": {"ideas": 81, "avg_5d": 0.0212, "t": 2.35, "verdict": "no clear edge yet"},
            }
        }
    }
    calm_zero = confidence.score(
        setup="pullback", lookalike=backed, memory=mem_cond, regime="mixed",
        confirmations=0, jump=confidence.jump_from_percent(0.5), ticker="AAA",
    )
    calm_conf = confidence.score(
        setup="pullback", lookalike=backed, memory=mem_cond, regime="mixed",
        confirmations=1, jump=0.005, ticker="AAA",
    )
    assert calm_zero["score"] == calm_conf["score"] - 1
    assert any("CALM DAY" in r for r in calm_zero["reasons"])
    assert not any("CALM DAY" in r for r in calm_conf["reasons"])

    washout = confidence.score(
        setup="bounce", lookalike=backed, memory=mem_cond, regime="mixed",
        confirmations=0, jump=-0.06, ticker="AAA",
    )
    assert washout["score"] == calm_conf["score"] + 1
    assert any("DROP:" in r for r in washout["reasons"])

    # Empty/neutral memory behaves identically to before
    neutral = confidence.score(
        setup="pullback", lookalike=backed, memory={}, regime="mixed",
        confirmations=0, jump=0.005, ticker="AAA",
    )
    assert neutral["score"] == calm_conf["score"]


def test_playbook_v55_header_and_run_pack_surface():
    routine = Path(__file__).resolve().parent.parent / "ROUTINE.md"
    head = routine.read_text(encoding="utf-8").splitlines()[0]
    version = re.search(r"\(v(\d+),", head).group(1)
    assert int(version) >= 55

    txt = runpack.build_run_pack({"market": {"regime": {"label": "mixed"}}}, {})
    assert len(txt.encode("utf-8")) <= runpack.MAX_BYTES
    assert f"# StockSage Run Pack (v{version})" in txt
    assert f"v{version}:" in txt
    assert "Dossier catalysts" in txt

"""Offline tests for Claude's 2026-12-22 audit Phase B (items 2 and 3)."""

from __future__ import annotations

import pandas as pd

from stocksage import advisor, confidence as cf, journal as jr


def test_item2_deduplicates_hourly_repeats_and_drops_nan_closes():
    days = pd.bdate_range("2026-10-01", periods=30)
    closes = pd.Series([100.0 + i for i in range(30)], index=days, dtype=float)
    closes.iloc[15] = float("nan")
    spy = pd.Series([500.0] * 30, index=days, dtype=float)

    # 3 hourly repeats of the same ticker/side/setup/day must count as 1 idea
    text = "\n".join([
        "IDEA | 2026-10-02T14:00Z | BUY | AAA | pullback | 101 | [LOW] r1",
        "IDEA | 2026-10-02T15:00Z | BUY | AAA | pullback | 101 | [LOW] r2",
        "IDEA | 2026-10-02T16:00Z | BUY | AAA | pullback | 101 | [LOW] r3",
    ])
    g = jr.grade_ideas(jr.parse_ideas(text), lambda t: closes, spy=spy)
    assert g["graded"] == 1
    assert g["by_setup"]["pullback"]["ideas"] == 1
    assert g["by_setup"]["pullback"]["days"] == 1


def test_item2_day_clustering_widens_se_and_enforces_20_day_gate():
    # 40 correlated rows over only 8 days must NOT satisfy MIN_IDEA_DAYS = 20
    rows = []
    for d_idx in range(8):
        day = f"2026-11-{10 + d_idx:02d}"
        for _ in range(5):
            rows.append({"day": day, "d5": 0.02 + 0.001 * (d_idx % 2)})
    n_days, t_val = jr.clustered_tstat(rows)
    assert n_days == 8 and t_val is not None
    naive_t = jr.tstat([r["d5"] for r in rows])
    assert abs(t_val) < abs(naive_t)

    # confidence.py uses asymmetric day gates:
    # - 20+ separate days required to ADD points, lift size, or calibrate
    # - 10+ separate days sufficient to REFUSE (30+ ideas, t <= -2.0, avg <= -1%) or CAP (20+ ideas, avg <= -1%)
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    mem = {
        "regime_now": "mixed",
        "ideas": {
            "by_setup": {"brain": {"ideas": 60, "days": 14, "avg_5d": 0.02, "t": 4.0, "verdict": "working: keep doing it"}},
            "by_setup_regime": {
                "brain|mixed": {"ideas": 60, "days": 14, "avg_5d": 0.02, "t": 4.0, "verdict": "working: keep doing it"},
                "defensive|down": {"ideas": 76, "days": 13, "avg_5d": -0.028, "t": -2.63, "verdict": "too few days to judge"},
                "bounce|down": {"ideas": 40, "days": 8, "avg_5d": -0.03, "t": -3.5, "verdict": "too few days to judge"},
                "pullback|down": {"ideas": 25, "days": 12, "avg_5d": -0.015, "t": -1.6, "verdict": "too few days to judge"},
            },
            "by_condition": {
                "calm": {"ideas": 100, "days": 15, "avg_5d": -0.02, "t": -3.0, "verdict": "losing money: do less of this"},
            },
            "by_confidence": {
                "HIGH": {"ideas": 40, "days": 15, "avg_5d": 0.02, "t": 4.0},
                "LOW": {"ideas": 40, "days": 15, "avg_5d": -0.01, "t": -2.0},
            },
        },
    }
    # Winning group with 14 days adds nothing and cannot calibrate
    res_brain = cf.score(setup="brain", lookalike=backed, regime="mixed", confirmations=0, memory=mem, jump=0.0)
    assert not any("your 'brain' ideas" in r for r in res_brain["reasons"] if r.startswith(("+2", "-2")))
    assert not any("CALM DAY" in r for r in res_brain["reasons"])
    assert not cf.calibration(mem)["proven"]

    # Losing group with 10-19 days BLOCKS a buy (even with 3 confirmations)...
    res_def = cf.score(setup="defensive", lookalike=backed, regime="down", confirmations=3, memory=mem)
    assert res_def["level"] == "NO"
    assert any("proven loser" in r for r in res_def["reasons"])

    # ...while exits are NEVER gated
    res_exit = cf.score(setup="defensive", side="sell", lookalike=backed, regime="down", confirmations=0, memory=mem)
    assert res_exit["level"] != "NO"

    # Losing group under 10 days does NOT block
    res_bnc = cf.score(setup="bounce", lookalike=backed, regime="down", confirmations=3, memory=mem)
    assert res_bnc["level"] != "NO"

    # Losing group with 12 days / 25 ideas / avg -1.5% / t -1.6 caps at LOW and applies regime-lean -1
    res_pb = cf.score(setup="pullback", lookalike=backed, regime="down", confirmations=2, memory=mem)
    assert res_pb["level"] == "LOW"
    assert any(r.startswith("-1  your 'pullback' ideas in a down market") for r in res_pb["reasons"])

    # Legacy memories without a `days` key still work seamlessly
    legacy_mem = {
        "regime_now": "down",
        "ideas": {
            "by_setup_regime": {
                "defensive|down": {"ideas": 60, "avg_5d": -0.025, "t": -3.1, "verdict": "losing money: do less of this"},
            }
        },
    }
    res_legacy = cf.score(setup="defensive", lookalike=backed, regime="down", confirmations=3, memory=legacy_mem)
    assert res_legacy["level"] == "NO"


def test_item3_single_market_mood_definition():
    # advisor.market_regime must match journal.regime_of_closes even when VIX/sectors disagree
    closes_up = [100.0] * 50 + [102.0, 102.5, 103.0, 103.5, 104.0, 105.0]
    assert jr.regime_of_closes(closes_up) == "up"
    idx_up = {"SPY": {"vs_50d": 0.03, "d5": 0.02}, "^VIX": {"last": 25.0, "d5": 0.20}}
    sectors_bad = {str(i): {"d5": -0.02} for i in range(11)}
    assert advisor.market_regime(idx_up, sectors_bad)["label"] == "up"

    closes_mixed = [100.0] * 50 + [102.0, 102.0, 102.0, 102.0, 102.0, 102.1]
    assert jr.regime_of_closes(closes_mixed) == "mixed"
    idx_mixed = {"SPY": {"vs_50d": 0.02, "d5": 0.001}, "^VIX": {"last": 14.0, "d5": -0.10}}
    sectors_good = {str(i): {"d5": 0.02} for i in range(11)}
    assert advisor.market_regime(idx_mixed, sectors_good)["label"] == "mixed"

    # confidence.score must use ONE regime consistently (brief's `regime` wins over stale `memory["regime_now"]`)
    mem = {
        "regime_now": "mixed",
        "ideas": {
            "by_setup_regime": {
                "brain|mixed": {"ideas": 60, "days": 25, "avg_5d": 0.02, "t": 3.0, "verdict": "working: keep doing it"},
                "brain|up": {"ideas": 60, "days": 25, "avg_5d": 0.0, "t": 0.0, "verdict": "no clear edge yet"},
            }
        },
    }
    res = cf.score(setup="brain", regime="up", memory=mem)
    assert any("market regime up" in r for r in res["reasons"])
    assert not any("brain' ideas in a mixed market" in r for r in res["reasons"])

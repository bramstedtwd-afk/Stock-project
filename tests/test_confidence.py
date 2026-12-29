"""Confidence from similar situations: look-alikes, own record, regime, live confirmations. Offline."""

from __future__ import annotations

from stocksage import confidence as cf
from stocksage import journal as jr

BACKED = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
LOSES = {"n": 150, "dates": 60, "edge": -0.008, "lower": -0.012, "hit_rate": 0.41, "backed": False}
WORKING = {"trades": 14, "avg_return": 0.02, "verdict": "working: keep doing it"}
LOSING = {"trades": 12, "avg_return": -0.015, "verdict": "losing money: do less of this"}


def test_backed_history_plus_a_working_setup_is_high():
    r = cf.score(setup="pullback", lookalike=BACKED, memory={"by_setup": {"pullback": WORKING}},
                 regime="up", confirmations=2)
    assert r["level"] == "HIGH" and r["score"] == 6 and "no limit" in r["size"]


def test_history_that_loses_blocks_and_a_losing_setup_is_test_size_at_most():
    assert cf.score(setup="gap", lookalike=LOSES, regime="up", confirmations=3)["level"] == "NO"
    r = cf.score(setup="gap", lookalike=BACKED, memory={"by_setup": {"gap": LOSING}}, regime="down")
    assert r["level"] == "LOW" and any("losing" in x for x in r["reasons"])


def test_no_evidence_at_all_is_a_test_position_not_a_guess():
    r = cf.score(setup="news")
    assert r["level"] == "LOW" and "test position" in r["size"]


def test_small_groups_do_not_count_and_play_is_the_fallback():
    r = cf.score(setup="breakout", play="SAFE", lookalike=BACKED,
                 memory={"by_setup": {"breakout": {"trades": 3}}, "by_play": {"SAFE": WORKING}})
    assert r["score"] == 5 and r["level"] == "HIGH", "3-trade setup group ignored; the SAFE play's record counts"
    assert any("SAFE trades" in x for x in r["reasons"])


def test_the_mood_scores_no_setup_up_or_down():
    """v56: SPY's next 5 days were better after "down" than after "up"."""
    for setup in ("pullback", "defensive", "bounce"):
        assert len({cf.score(setup=setup, lookalike=BACKED, regime=r)["score"] for r in ("up", "mixed", "down")}) == 1


def test_crypto_uses_bitcoins_trend_and_its_own_record():
    up = cf.score(asset="crypto", setup="trend", crypto_flags={"btc_uptrend": True})
    down = cf.score(asset="crypto", setup="trend", crypto_flags={"btc_uptrend": False})
    fear = cf.score(asset="crypto", setup="fear", crypto_flags={"btc_uptrend": False, "extreme_fear": True})
    assert up["score"] == 1 and down["level"] == "NO" and fear["score"] == 1
    losing = cf.score(asset="crypto", setup="trend", crypto_flags={"btc_uptrend": True},
                      memory={"by_asset": {"crypto": LOSING}})
    assert losing["level"] == "NO"


def test_for_trade_reads_the_brief_and_memory():
    brief = {"evidence": {"AAA": {"buy": BACKED, "sell": LOSES}}, "market": {"regime": {"label": "up"}},
             "crypto": {"flags": {"btc_uptrend": True}}}
    r = cf.for_trade("aaa", "Pullback in an uptrend", play="safe", confirmations=2, brief=brief,
                     memory={"by_setup": {"pullback": WORKING}})
    assert r["ticker"] == "AAA" and r["level"] == "HIGH"
    assert cf.for_trade("BTC-USD", "trend", brief=brief)["score"] == 1
    assert "[HIGH]" in cf.render(r)


def test_the_scorecard_grades_confidence_and_says_when_it_is_not_calibrated():
    lines = []
    for i in range(10):
        d = f"2026-10-{10 + i:02d}"
        lines += [f"TAG | {d}T14:00Z | BUY | H{chr(65 + i)} | SAFE | pullback | 1 | 10 | [HIGH] strong",
                  f"TAG | {d}T15:00Z | SELL | H{chr(65 + i)} | SAFE | target | 1 | {9.9 - 0.01 * i:.2f} | x",
                  f"TAG | {d}T14:00Z | BUY | L{chr(65 + i)} | SAFE | pullback | 1 | 10 | [low] weak",
                  f"TAG | {d}T15:00Z | SELL | L{chr(65 + i)} | SAFE | target | 1 | {10.2 + 0.01 * i:.2f} | x"]
    tags = jr.parse_tags("\n".join(lines))
    assert tags[0]["confidence"] == "HIGH" and tags[2]["confidence"] == "LOW"
    s = jr.summarize(jr.fills_from_tags(tags), tags, account="555000111")
    assert s["by_confidence"]["HIGH"]["trades"] == 10 and s["by_confidence"]["LOW"]["trades"] == 10
    assert any("not calibrated" in x for x in s["lessons"])
    assert "GRADES BY CONFIDENCE" in jr.render_text(s)


def test_graded_ideas_count_when_there_is_no_trade_record_and_weigh_less():
    ideas = {"by_setup": {"gap": {"ideas": 25, "avg_5d": 0.012, "verdict": "working: keep doing it"}}}
    r = cf.score(setup="gap", memory={"ideas": ideas})
    assert r["score"] == 2 and any("ideas" in x for x in r["reasons"]), "working ideas count like working trades"
    bad = {"by_setup": {"gap": {"ideas": 25, "avg_5d": -0.01, "verdict": "losing money: do less of this"}}}
    assert cf.score(setup="gap", memory={"ideas": bad})["score"] == -2
    real = cf.score(setup="gap", memory={"ideas": bad, "by_setup": {"gap": WORKING}})
    assert real["score"] == 2, "a real 10-trade record outranks ideas"


def test_the_drawdown_brake_caps_new_buys_but_never_sells():
    strong = dict(setup="pullback", lookalike=BACKED, memory={"by_setup": {"pullback": WORKING}, "drawdown": -0.12},
                  regime="up", confirmations=2)
    r = cf.score(**strong)
    assert r["level"] == "LOW" and any("BRAKE" in x for x in r["reasons"])
    assert cf.score(**{**strong, "memory": {"by_setup": {"pullback": WORKING}, "drawdown": -0.05}})["level"] == "HIGH"
    assert "BRAKE" not in " ".join(cf.score(**{**strong, "side": "sell"})["reasons"])


def test_parking_cash_is_not_scored_and_a_wash_sale_is_noted():
    r = cf.score(setup="index", lookalike=LOSES, regime="down")
    assert r["level"] == "PARK" and "not a trade" in r["reasons"][0] and "PARKING" in cf.render(r)
    from datetime import datetime, timedelta, timezone

    sold = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    w = cf.for_trade("GOOGL", "bounce", memory={"recent": [{"ticker": "GOOGL", "pnl": -2.45, "closed": sold}]})
    assert any("wash sale" in x for x in w["reasons"])
    assert not any("wash sale" in x for x in cf.for_trade("MSFT", "bounce", memory={})["reasons"])


def test_a_buy_after_a_big_jump_is_a_chase_until_the_record_says_otherwise():
    """Nov 11: both HIGH buys (AMD, ORCL) came the day after a 9% jump and both lost."""
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    strong = dict(setup="momentum", lookalike=backed, regime="up", confirmations=2)
    assert cf.score(memory={}, **strong)["level"] == "HIGH"
    r = cf.score(memory={}, jump=9, **strong)
    assert r["level"] == "MEDIUM" and any("CHASE" in x for x in r["reasons"]), "unproven: MEDIUM at most"
    assert cf.score(memory={}, jump=0.03, **strong)["level"] == "HIGH", "a 3% day is not a chase"
    losing = {"ideas": {"by_condition": {"jump": {"ideas": 40, "avg_5d": -0.017, "verdict": "losing money: do less"}}}}
    assert cf.score(memory=losing, jump=9, **strong)["level"] == "LOW"
    trailing = {"ideas": {"by_condition": {"jump": {"ideas": 104, "avg_5d": -0.017, "verdict": "no clear edge yet"}}}}
    assert cf.score(memory=trailing, jump=9, **strong)["level"] == "LOW", "trailing by 1.7% over 104 is enough"
    working = {"ideas": {"by_condition": {"jump": {"ideas": 40, "avg_5d": 0.012, "verdict": "working: keep doing it"}}}}
    assert cf.score(memory=working, jump=9, **strong)["level"] == "HIGH"
    assert not any("CHASE" in x for x in cf.score(memory={}, jump=9, **dict(strong, setup="inverse"))["reasons"])
    assert not any("CHASE" in x for x in cf.score(memory={}, jump=9, side="sell", setup="stop")["reasons"])


def test_ideas_are_graded_by_what_the_stock_had_just_done():
    import pandas as pd

    from stocksage import journal as jr

    days = pd.bdate_range("2026-10-01", periods=30)
    closes = pd.Series([100.0] * 30, index=days)
    spy = pd.Series([500.0] * 30, index=days)
    text = "\n".join(f"IDEA | {days[i]:%Y-%m-%d}T15:00Z | BUY | ZZ{chr(65 + i)} | momentum | {p} | [LOW] x"
                     for i, p in [(1, 109), (2, 94), (3, 101)])
    g = jr.grade_ideas(jr.parse_ideas(text), lambda t: closes, spy=spy)
    assert set(g["by_condition"]) == {"jump", "drop", "calm"}
    assert g["by_condition"]["jump"]["avg_5d"] < 0, "bought 9% up, the stock went back to 100"


def test_a_setup_whose_record_trails_the_market_is_test_size_until_it_recovers():
    """2026-11-27 (playbook v48): momentum ideas lost 2.3% vs the market over 79 graded, yet a
    backed look-alike and an up regime could still score a momentum buy HIGH."""
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    strong = dict(setup="momentum", lookalike=backed, regime="up", confirmations=2)
    behind = {"ideas": {"by_setup": {"momentum": {"ideas": 79, "avg_5d": -0.023, "verdict": "losing money"}}}}
    r = cf.score(memory=behind, **strong)
    assert r["level"] == "LOW" and any("SETUP RECORD" in x for x in r["reasons"])
    in_regime = {"regime_now": "mixed", "ideas": {"by_setup_regime": {
        "momentum|mixed": {"ideas": 43, "avg_5d": -0.028, "verdict": "no clear edge yet"}}}}
    assert cf.score(memory=in_regime, **dict(strong, regime="mixed"))["level"] == "LOW", "behind in today's kind of market"
    flat = {"ideas": {"by_setup": {"momentum": {"ideas": 105, "avg_5d": -0.004, "verdict": "no clear edge yet"}}}}
    assert cf.score(memory=flat, **strong)["level"] == "HIGH", "a flat record is not a losing one"
    few = {"ideas": {"by_setup": {"momentum": {"ideas": 8, "avg_5d": -0.05, "verdict": "too few"}}}}
    assert cf.score(memory=few, **strong)["level"] == "HIGH"
    assert "SETUP RECORD" not in " ".join(cf.score(memory=behind, **dict(strong, side="sell"))["reasons"])


def test_the_command_lines_jump_is_always_percent():
    """2026-11-30: `--jump 0.9` (AMZN up 0.9%) was read as a 90% jump and scored as a chase."""
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    r = cf.score(setup="pullback", lookalike=backed, regime="up", confirmations=2, memory={},
                 jump=cf.jump_from_percent(0.9))
    assert not any("CHASE" in x for x in r["reasons"])
    assert cf.jump_from_percent(9) == 0.09 and cf.jump_from_percent(None) is None


def test_a_proven_losing_setup_is_not_opened_at_all():
    """2026-12-09 (playbook v50): 'defensive' ideas trailed the market 2.2% over 164 graded (t -7.2),
    yet the LOW cap still let the trader open them. 50+ ideas (or 10+ trades) with t at or below
    -3 means NO, whatever else scores; a weaker record keeps the LOW cap; exits are never gated."""
    backed = {"n": 150, "dates": 60, "edge": 0.006, "lower": 0.002, "hit_rate": 0.58, "backed": True}
    strong = dict(setup="defensive", lookalike=backed, regime="up", confirmations=2)
    proven = {"ideas": {"by_setup": {"defensive": {"ideas": 164, "avg_5d": -0.022, "t": -7.2,
                                                   "verdict": "losing money: do less of this"}}}}
    r = cf.score(memory=proven, **strong)
    assert r["level"] == "NO" and any("proven loser" in x for x in r["reasons"])
    weaker = {"ideas": {"by_setup": {"defensive": {"ideas": 164, "avg_5d": -0.022, "t": -1.5,
                                                   "verdict": "losing money: do less of this"}}}}
    assert cf.score(memory=weaker, **strong)["level"] == "LOW", "strong but not conclusive: test size"
    few = {"ideas": {"by_setup": {"defensive": {"ideas": 25, "avg_5d": -0.05, "t": -4.0, "verdict": "losing"}}}}
    assert cf.score(memory=few, **strong)["level"] == "LOW", "under 30 deduped ideas is still a test"
    regime = {"regime_now": "down", "ideas": {"by_setup_regime": {
        "defensive|down": {"ideas": 122, "avg_5d": -0.032, "t": -6.0, "verdict": "losing"}}}}
    assert cf.score(memory=regime, **dict(strong, regime="down"))["level"] == "NO", "proven losing in today's kind of market"
    trades = {"by_setup": {"defensive": {"trades": 12, "avg_adj": -0.03, "t": -3.4, "verdict": "losing"}}}
    assert cf.score(memory=trades, **strong)["level"] == "NO"
    assert cf.score(memory=proven, **dict(strong, side="sell"))["level"] != "NO", "exits are never gated"
    assert cf.score(memory=proven, **dict(strong, setup="index"))["level"] != "NO"


def test_a_setup_leaning_wrong_in_the_current_regime_never_inherits_an_overall_bonus():
    """2026-12-10 (playbook v51): brain ideas worked overall (+0.9%) and in mixed markets
    (+2.1%), but leaned wrong in down markets (-0.9% over 49, t -2.24). That must score -1
    in a down market rather than falling back to +2 overall."""
    mem = {
        "regime_now": "down",
        "ideas": {
            "by_setup": {"brain": {"ideas": 120, "avg_5d": 0.009, "t": 3.45, "verdict": "working: keep doing it"}},
            "by_setup_regime": {
                "brain|down": {"ideas": 49, "avg_5d": -0.009, "t": -2.24, "verdict": "no clear edge yet"},
                "brain|mixed": {"ideas": 71, "avg_5d": 0.021, "t": 9.03, "verdict": "working: keep doing it"},
            },
        },
    }
    lean_like = {"n": 150, "dates": 60, "edge": 0.001, "lower": -0.001, "hit_rate": 0.52, "backed": False}
    down = cf.score(setup="brain", lookalike=lean_like, memory=mem, regime="down")
    assert down["score"] == 0 and any(r.startswith("-1") and "leaning wrong" in r for r in down["reasons"])
    mixed_mem = dict(mem, regime_now="mixed")
    mixed = cf.score(setup="brain", lookalike=lean_like, memory=mixed_mem, regime="mixed")
    assert mixed["level"] == "MEDIUM" and mixed["score"] == 3

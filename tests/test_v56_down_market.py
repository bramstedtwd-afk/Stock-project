"""Playbook v56: the down-market rules follow the evidence, and the new idea grading reaches the record."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from stocksage import advisor, executor, runpack
from stocksage import confidence as cf
from stocksage import journal as jr

BACKED = {"n": 150, "dates": 80, "edge": 0.01, "lower": 0.002, "hit_rate": 0.6, "backed": True}
STRONG = dict(setup="pullback", lookalike=BACKED, confirmations=2)
NAN = float("nan")


def grades(n, version=None, avg=-0.01, due=None):
    out = {"graded": n, "by_setup": {"brain": {"ideas": n, "avg_5d": avg, "t": -1.0, "verdict": "no clear edge yet"}},
           "by_confidence": {}, "by_condition": {}, "by_setup_regime": {}, "day1": {"ideas": n, "avg": avg, "right": 0.5},
           "recent": [{"ticker": "AAA", "d1": avg}]}
    if version:
        out["version"], out["due"] = version, n if due is None else due
    return out


# ---- the grading reaches the live record

def test_the_new_smaller_count_replaces_a_record_counted_the_old_way():
    new = grades(829, jr.IDEA_GRADES_VERSION, due=867)
    assert jr.choose_idea_grades(new, grades(1239))["graded"] == 829


def test_a_record_holding_a_number_that_is_not_one_gives_way():
    new = grades(800, jr.IDEA_GRADES_VERSION, due=850)
    assert jr.choose_idea_grades(new, grades(840, jr.IDEA_GRADES_VERSION, avg=NAN))["graded"] == 800


@pytest.mark.parametrize("old", [grades(1239), grades(840, jr.IDEA_GRADES_VERSION), grades(1239, avg=NAN)])
def test_a_price_outage_never_wipes_the_record(old):
    kept = jr.choose_idea_grades(grades(40, jr.IDEA_GRADES_VERSION, due=850), old)
    assert kept["graded"] == old["graded"]
    assert all(math.isfinite(g["avg_5d"]) for g in kept["by_setup"].values()), "and what is kept is clean"


def test_grading_counts_the_ideas_that_were_due_even_without_a_price():
    idx = pd.bdate_range("2026-01-01", "2026-11-20")
    text = "\n".join(f"IDEA | 2026-11-0{d}T15:00Z | BUY | {t} | pullback | 100 | [LOW] why"
                     for d in (2, 3) for t in ("AAA", "GONE"))
    text += "\nIDEA | 2026-11-19T15:00Z | BUY | AAA | pullback | 100 | [LOW] why"
    flat = pd.Series(100.0, index=idx)
    g = jr.grade_ideas(jr.parse_ideas(text), lambda t: flat if t == "AAA" else None, spy=flat,
                       now=datetime(2026, 11, 20, 22, tzinfo=timezone.utc))
    assert (g["version"], g["due"], g["graded"]) == (jr.IDEA_GRADES_VERSION, 4, 3)


def test_the_published_memory_is_strict_json(tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    bad = []
    assert jr._json_safe({"a": [1.0, NAN], "b": {"c": float("inf")}, "d": "x"}, bad) == {
        "a": [1.0, None], "b": {"c": None}, "d": "x"}
    assert bad == ["/a/1", "/b/c"]
    monkeypatch.setattr(jr, "render_text", lambda s: "")
    jr._save_and_publish({"ideas": {}, "x": NAN}, upload=False)

    def refuse(token):
        raise AssertionError(token)
    json.loads((tmp_path / "trade_memory.json").read_text(encoding="utf-8"), parse_constant=refuse)


# ---- confidence

def test_the_mood_earns_no_points():
    assert {cf.score(regime=r, **STRONG)["score"] for r in ("up", "down", "mixed", None)} == {4}


def test_last_weeks_winner_is_refused_only_in_a_down_market():
    assert cf.score(regime="down", week=[0.08, 0.9], **STRONG)["level"] == "NO"
    assert "LAST WEEK'S WINNER" in " ".join(cf.score(regime="down", week=[0.08, 0.8], **STRONG)["reasons"])
    for mood in ("up", "mixed"):
        r = cf.score(regime=mood, week=[0.08, 0.9], **STRONG)
        assert r["level"] == "HIGH" and "week" not in " ".join(r["reasons"]).split("look-alikes")[0]
    assert cf.score(side="sell", regime="down", week=[0.08, 0.9], **STRONG)["level"] != "NO", "exits are never gated"


def test_last_weeks_laggard_earns_one_point_in_a_down_market():
    middle = cf.score(regime="down", week=[0.0, 0.5], **STRONG)["score"]
    assert cf.score(regime="down", week=[-0.08, 0.1], **STRONG)["score"] == middle + 1
    assert cf.score(regime="up", week=[-0.08, 0.1], **STRONG)["score"] == middle
    unknown = cf.score(regime="down", **STRONG)
    assert unknown["score"] == middle and any("not in the brief" in x for x in unknown["reasons"])


def test_a_laggard_point_never_lifts_a_proven_loser_or_the_brake():
    lose = {"ideas": {"by_setup_regime": {"pullback|down": {"ideas": 60, "days": 15, "avg_5d": -0.03, "t": -3.0,
                                                           "verdict": "too few days to judge"}}}}
    assert cf.score(regime="down", week=[-0.08, 0.1], memory=lose, **STRONG)["level"] == "NO"
    assert cf.score(regime="down", week=[-0.08, 0.1], memory={"trading_drawdown": -0.12}, **STRONG)["level"] == "LOW"


def test_a_big_drop_is_not_counted_twice():
    drop = {"ideas": {"by_condition": {"drop": {"ideas": 60, "days": 25, "avg_5d": 0.03, "t": 3.0,
                                                "verdict": "working: keep doing it"}}}}
    a = cf.score(regime="down", week=[-0.08, 0.1], memory=drop, jump=-0.07, **STRONG)
    b = cf.score(regime="down", week=[0.0, 0.5], memory=drop, jump=-0.07, **STRONG)
    assert a["score"] == b["score"] == 5


@pytest.mark.parametrize("mood", ["up", "down", "mixed"])
def test_no_inverse_fund_is_bought_with_real_money(mood):
    assert cf.score(setup="inverse", lookalike=BACKED, regime=mood, confirmations=3)["level"] == "NO"
    assert cf.score(setup="pullback", lookalike=BACKED, regime=mood, confirmations=3, ticker="sqqq")["level"] == "NO"
    assert cf.score(setup="index", regime=mood, ticker="SH")["level"] == "NO", "an inverse fund is not parking"
    assert cf.score(setup="inverse", side="sell", lookalike=BACKED, regime=mood)["level"] != "NO"


def test_parking_in_spy_is_allowed_in_every_mood():
    for mood in ("up", "down", "mixed"):
        r = cf.score(setup="index", ticker="SPY", regime=mood)
        assert r["level"] == "PARK" and r["size"] == cf.SIZE_GUIDE["PARK"]
        assert "NOT park" not in " ".join(r["reasons"]) and "200-day" not in " ".join(r["reasons"])


def test_the_brief_feeds_the_week_rule():
    brief = {"market": {"regime": {"label": "down"}}, "evidence": {"AAA": {"buy": BACKED}},
             "week_moves": {"AAA": [0.09, 0.97]}}
    assert cf.for_trade("AAA", "pullback", confirmations=2, brief=brief)["level"] == "NO"


# ---- the brief

class _Market:
    def __init__(self, n=30, stale=()):
        self.n, self.stale = n, stale

    def history(self, t):
        if t == "BROKEN":
            raise OSError
        end = "2026-12-24" if t in self.stale else "2026-12-28"
        k = 0 if not t.startswith("S0") else int(t[1:]) - 10
        idx = pd.bdate_range(end=end, periods=10)
        return pd.DataFrame({"Close": [100.0] * 9 + [100.0 + k]}, index=idx)


def _week(scanned, also=(), **kw):
    return advisor.week_moves(type("E", (), {"market": _Market(**kw)})(), scanned, also)


def test_week_moves_ranks_the_scanned_stocks_against_spy():
    names = [f"S0{i:02d}" for i in range(21)]
    got = _week(names + ["SPY", "SH", "XLK", "BROKEN"])
    assert set(got) == set(names)
    assert got["S000"] == [-0.1, 0.0] and got["S010"] == [0.0, 0.5] and got["S020"] == [0.1, 1.0]
    with_crowd = _week(names, also=["S060", "S061"])
    assert with_crowd["S020"] == [0.1, 1.0] and with_crowd["S060"][1] == 1.0, "extras do not shift the scale"
    assert "S005" not in _week(names, stale=("S005",))
    assert _week(names[:10]) == {}, "too few stocks to call a fifth"


# ---- the other places that carried the old rules

def test_the_executor_obeys_the_daily_limit_and_refuses_inverse_funds():
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    order = {"side": "buy", "ticker": "AAPL", "dollars": 20.0, "expected_price": 100.0, "stop": 95.0, "setup": "pullback"}

    def why(o, **disc):
        got = executor.validate_order(o, equity=400.0, env={}, state={}, memory={
            "regime_now": "down", "discipline": {"day": today, **disc}})
        return " ".join(got)
    assert "daily loss limit" in why(order, limit_hit=True) and "daily loss limit" not in why(order, limit_hit=False)
    assert "inverse" in why(dict(order, ticker="SH")) and "inverse" not in why(order)
    assert "park" not in why(dict(order, ticker="SPY", setup="index"))


def test_the_run_pack_shows_the_brake_and_the_week_rule():
    closed = datetime.now(timezone.utc)
    memory = {"regime_now": "down", "trading_drawdown": -0.0756,
              "vs_market": {"since": "2026-10-29T19:37+00:00", "account": -0.0392, "spy": -0.0369},
              "recent": [{"ticker": "SPG", "pnl": -1.0, "closed": (closed - timedelta(days=5)).isoformat()},
                         {"ticker": "OLD", "pnl": -1.0, "closed": (closed - timedelta(days=45)).isoformat()},
                         {"ticker": "WIN", "pnl": 2.0, "closed": closed.isoformat()}]}
    brief = {"candidates": [{"ticker": t, "price": 10.0} for t in ("TOP", "MID", "LAG")],
             "week_moves": {"TOP": [0.07, 0.95], "MID": [0.0, 0.5], "LAG": [-0.06, 0.05]}}
    text = runpack.build_run_pack(brief, memory)
    assert "trade drawdown -7.6% (brake off, comes on at -10%)" in text
    assert "account -3.9% vs SPY -3.7% since 2026-10-29" in text
    assert "wash_30d=SPG" in text and "OLD" not in text
    assert "week TOP fifth (+7.0% vs SPY)" in text and "week bottom fifth (-6.0% vs SPY)" in text
    assert "NEVER park" not in text and "v56" in text
    assert "brake ON" in runpack.build_run_pack(brief, dict(memory, trading_drawdown=-0.11))


def test_the_playbook_says_what_the_code_does():
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "ROUTINE.md").read_text(encoding="utf-8")
    assert "(v56," in text.splitlines()[0]
    for gone in ("NEVER\n  park idle cash in SPY", "Inverse funds** (`inverse`), only with confirmation", "long setups score -1"):
        assert gone not in text

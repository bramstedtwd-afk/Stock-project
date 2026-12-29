"""Routine-facing research API: the brain as a day-trading analyst's aide.

Built for an agentic trading routine that runs every ~90 minutes:

  brief     one research packet per run — market mood, verdicts on the
            tickers the routine cares about, ranked buy candidates under a
            price cap with ATR-based stop/target at 2:1, and for every name
            the brain's memory: the model's own graded record on it, recent
            shocks with tagged reasons, and event-proneness. `--json` emits
            a machine-readable packet for the agent to reason over.

  log-call  record the routine's decision (acted OR passed) into the brain.
            Logged calls are graded like any suggestion once the horizon
            elapses, so the routine's own judgment builds per-ticker
            reliability, trains the weights, and shows up in the profit
            ledger. This closes the loop: every run is smarter because
            previous runs were graded.

If market data is unreachable, entries degrade to brain-known context
(record, shocks) with data="unavailable" instead of failing — the routine
combines them with its own live quotes.
"""

from __future__ import annotations

import os
import logging
from bisect import bisect_left
from datetime import datetime, timezone

from .db import SOURCE_OWNER, SOURCE_ROUTINE
from .engine import Engine
from .indicators import compute_features
from .learning import weighted_score
from .profit import paper_trades, profit_stats

log = logging.getLogger(__name__)

BUYISH = ("BUY", "STRONG BUY")
SELLISH = ("SELL", "STRONG SELL")

STOP_ATR_MULT = 3.0     # stop distance: 3x daily ATR (was 2x until 2026-12-01: STRATEGY.md exits table)
REWARD_TO_RISK = 2.0    # target distance: 2x the stop distance

SIGNAL_GLOSS = {
    "trend_long": "long-term trend vs its ~200-day average",
    "trend_medium": "medium-term trend vs its 50-day average",
    "momentum_20d": "strength of the past month's move",
    "macd": "short-term momentum turning up or down",
    "rsi_reversion": "how stretched it is vs recent prices (snap-back potential)",
    "bollinger_reversion": "position within its recent trading band",
    "volume_confirmation": "whether volume is backing the latest move",
    "range_position": "where it sits in its 52-week range",
}


# Calls graded against the benchmark before the headline states a verdict.
# Below this an "edge" is a coin flip dressed up as evidence — and right
# after benchmark grading is switched on the covered count restarts near
# zero while graded_calls is already in the hundreds, which is exactly when
# a confident sentence would mislead most.
MIN_COVERED_FOR_VERDICT = 10


def market_edge(ledger: dict, buys: list) -> dict:
    """Per-call edge over simply holding SPY, expressed scale-free.

    Reported per call rather than in dollars for the same reason the rest of
    model_stats is: a fixed $1,000 paper stake means nothing next to a
    hundred-dollar account, but "beat the market by 0.8 points a call" holds
    at any size.
    """
    covered = ledger.get("covered_trades") or 0
    stake = buys[0].stake if buys else 0.0
    if not covered or not stake:
        return {"covered_trades": covered, "edge_vs_market_per_call": None,
                "benchmark_return_per_call": None}
    basis = covered * stake
    return {
        "covered_trades": covered,
        "edge_vs_market_per_call": round(ledger["edge_vs_market"] / basis, 4),
        "benchmark_return_per_call": round(ledger["benchmark_pnl"] / basis, 4),
        "own_return_per_call": round(ledger["covered_pnl"] / basis, 4),
    }


def scoreboard_headline(summary: dict, ledger: dict, buys: list) -> str:
    """The one sentence worth putting in front of the owner.

    Two traps this avoids. Beating the market while *losing* money is a real
    outcome — both fell, this fell less — and must never be phrased as a
    gain. And an edge from a handful of calls is noise, so below a minimum
    sample it reports the running figure without claiming a verdict.
    """
    graded = summary.get("evaluated") or 0
    if not graded:
        return ("No calls graded yet — nothing to judge this on. "
                "Check back after a week of daily runs.")
    edge = market_edge(ledger, buys)
    covered = edge["covered_trades"]
    per_call = edge["edge_vs_market_per_call"]
    if not covered or per_call is None:
        return (f"{graded} calls graded, but none measured against the market yet — "
                "no honest read on whether this beats an index fund.")
    if covered < MIN_COVERED_FOR_VERDICT:
        return (f"Too early to judge: {covered} of {graded} graded calls measured "
                f"against the market (running edge {per_call:+.2%} per call). "
                f"{MIN_COVERED_FOR_VERDICT} are needed before that means anything.")
    own, bench = edge["own_return_per_call"], edge["benchmark_return_per_call"]
    made = f"returned {own:+.2%} per call" if own >= 0 else f"lost {abs(own):.2%} per call"
    spy_did = f"returned {bench:+.2%}" if bench >= 0 else f"lost {abs(bench):.2%}"
    verdict = "beating the market by" if per_call >= 0 else "trailing the market by"
    return (f"Across {covered} graded calls these {made}, while SPY over the same "
            f"windows {spy_did} — {verdict} {abs(per_call):.2%} per call.")


def _congress_watch(summary: dict, top: int = 8) -> list[dict]:
    """Top tickers Congress is buying lately — brief-level context."""
    from .congress import notable_buys

    return [
        {
            "ticker": tk,
            "members": summary[tk]["members"],
            "net_buys": summary[tk]["net_buys"],
            "last_date": summary[tk]["last_date"],
        }
        for tk in notable_buys(summary, top=top)
    ]


def _congress_note(summary: dict, ticker: str) -> dict | None:
    info = summary.get(ticker)
    if not info or info.get("net_buys", 0) <= 0:
        return None
    return {
        "members": info["members"],
        "net_buys": info["net_buys"],
        "last_date": info["last_date"],
        "est_amount": info["est_amount"],
    }



def _owner_record(engine: Engine, ticker: str) -> dict:
    """How the OWNER's own trades in this name have graded out.

    Reported beside `model_record`, never merged into it: one answers "does
    the engine read this stock well", the other "do I trade this stock well".
    Blending them produces a number that answers neither.
    """
    from .db import SOURCE_OWNER

    calls, hit_rate, _ = engine.db.ticker_track_record(ticker, source=SOURCE_OWNER)
    return {
        "graded_calls": calls,
        "hit_rate": round(hit_rate, 3) if hit_rate is not None else None,
    }


def _entry_from_suggestion(
    s, engine: Engine, congress: dict | None = None, buying_power: float | None = None
) -> dict:
    price = s.price
    atr_pct = s.risk.get("atr_pct")
    stop = target = None
    if atr_pct and price and price > 0:
        stop_dist = STOP_ATR_MULT * atr_pct
        stop = round(price * (1 - stop_dist), 2)
        target = round(price * (1 + REWARD_TO_RISK * stop_dist), 2)
    # Dollar-based sizing: this is the number to actually act on. A $330
    # stock and a $9 stock are equally buyable at $12 — sizing by whole
    # shares is what makes expensive-but-good names look "unaffordable"
    # on a small account when they're not. Fractional/dollar entries are
    # the normal case here, not a fallback.
    size_hint_dollars = None
    est_shares = None
    if buying_power and buying_power > 0 and s.position_fraction > 0:
        size_hint_dollars = round(s.position_fraction * buying_power, 2)
        if price and price > 0:
            est_shares = round(size_hint_dollars / price, 4)
    ctx = engine._past_context(s.ticker)
    top_signals = sorted(s.signals.items(), key=lambda kv: -abs(kv[1]))[:3]
    earnings_blackout = s.earnings_days is not None and 0 <= s.earnings_days <= 3
    # One unambiguous flag: can the routine act on this name right now?
    if s.action in BUYISH:
        actionable = (
            s.position_fraction > 0
            and not earnings_blackout
            and engine.db.model_suggestions_enabled()
        )
    elif s.action in SELLISH:
        actionable = s.owned_shares > 0  # you can only sell what you hold
    else:
        actionable = False
    return {
        "ticker": s.ticker,
        "verdict": s.action,
        "actionable": actionable,
        "score": s.risk_adjusted_score,
        "price": round(price, 2) if price else None,
        "sector": s.sector,
        "stop": stop,
        "target": target,
        "reward_to_risk": f"{REWARD_TO_RISK:.0f}:1" if stop else None,
        "atr_pct": round(atr_pct, 4) if atr_pct else None,
        "annualized_vol": round(s.risk.get("annualized_vol", float("nan")), 3)
        if s.risk.get("annualized_vol") is not None
        else None,
        "model_record": {
            "graded_calls": ctx.graded_calls,
            "hit_rate": round(ctx.hit_rate, 3) if ctx.hit_rate is not None else None,
        },
        # The owner's own record on this name, kept strictly separate — it is
        # useful context, but it must never be read as the engine's accuracy.
        "owner_record": _owner_record(engine, s.ticker),
        "recent_shock": ctx.recent_event,
        "events_12mo": ctx.events_12mo,
        "earnings_days": s.earnings_days,
        "earnings_blackout": earnings_blackout,
        "congress_buying": _congress_note(congress or {}, s.ticker),
        "size_hint_pct": round(s.position_fraction * 100, 1),
        "size_hint_dollars": size_hint_dollars,
        "est_shares": est_shares,
        "top_signals": [
            {"name": n, "value": round(v, 3), "meaning": SIGNAL_GLOSS.get(n, n)}
            for n, v in top_signals
        ],
        "notes": s.notes,
    }


def _degraded_entry(ticker: str, engine: Engine) -> dict:
    ctx = engine._past_context(ticker)
    return {
        "ticker": ticker,
        "data": "unavailable",
        "verdict": None,
        "actionable": False,  # no live data -> routine must use its own quote
        "model_record": {
            "graded_calls": ctx.graded_calls,
            "hit_rate": round(ctx.hit_rate, 3) if ctx.hit_rate is not None else None,
        },
        # The owner's own record on this name, kept strictly separate — it is
        # useful context, but it must never be read as the engine's accuracy.
        "owner_record": _owner_record(engine, ticker),
        "recent_shock": ctx.recent_event,
        "events_12mo": ctx.events_12mo,
        "notes": ["Price data unreachable — brain context only; use live quotes."],
    }


def build_brief(
    engine: Engine,
    tickers: list[str] | None = None,
    max_price: float | None = None,
    top: int = 5,
    congress_summary: dict | None = None,
    holdings: list[str] | None = None,
    buying_power: float | None = None,
    positions: list[dict] | None = None,
) -> dict:
    """One research packet: verdicts on `tickers`, plus ranked candidates.

    `holdings` (tickers currently held) makes the per-name `actionable` flag
    correct for sells — a SELL on a name you hold is actionable; a sell
    signal on something you don't hold is only an avoid.

    `buying_power`, when known, turns each suggestion's abstract sizing
    fraction into an actual dollar amount (`size_hint_dollars`) and share
    count (`est_shares`) — the number to act on. Without it, only the
    percentage (`size_hint_pct`) is available and the routine has to do
    that math itself against its own account pull.
    """
    # Absorb any repo-carried brain snapshot first (idempotent; merges only
    # add), so a routine running in a fresh environment starts with the
    # accumulated knowledge before grading and scanning.
    from .brain import absorb_snapshot

    snapshot = None
    if str(engine.db.path) != ":memory:":
        try:
            snapshot = absorb_snapshot(db_path=engine.db.path)
        except Exception:  # a bad snapshot file must never block a trading run
            snapshot = {"error": "snapshot unreadable — continuing on local brain"}
    graded_now = engine.evaluate_pending()  # constant grading, every touchpoint

    # Congressional-buying context (light tilt, never a mechanical signal).
    if congress_summary is None:
        try:
            from .congress import CongressData

            congress_summary = CongressData().summary()
        except Exception:
            congress_summary = {}

    portfolio = None
    if holdings:
        from .robinhood import Holding, Portfolio

        portfolio = Portfolio(
            holdings=[Holding(t.upper(), 1.0, 0.0, 0.0, 0.0) for t in holdings],
            buying_power=0.0,
        )

    result = engine.scan(portfolio=portfolio, capture_context=False, record=False)
    by_ticker = {s.ticker: s for s in result.suggestions}
    scanned = list(by_ticker)

    requested = [t.strip().upper() for t in (tickers or []) if t.strip()]
    missing = [t for t in requested if t not in by_ticker]
    if missing:
        extra = engine.scan(
            tickers=missing, portfolio=portfolio, capture_context=False, record=False
        )
        by_ticker.update({s.ticker: s for s in extra.suggestions})

    focus = []
    for t in requested:
        s = by_ticker.get(t)
        focus.append(
            _entry_from_suggestion(s, engine, congress_summary, buying_power)
            if s
            else _degraded_entry(t, engine)
        )

    candidates = [
        s
        for s in result.suggestions
        if s.action in BUYISH
        and s.position_fraction > 0  # excludes earnings-blackout / zero-size names
        and (max_price is None or (s.price and s.price <= max_price))
    ]
    avoid = [s for s in result.suggestions if s.action in SELLISH][:top]

    summary = engine.db.performance_summary()
    buys, avoided = paper_trades(engine.db.evaluated_suggestions())
    ledger = profit_stats(buys, avoided)

    packet_actions = None
    if positions is not None and buying_power is not None:
        try:
            packet_actions = plan_for_account(
                engine, list(by_ticker.values()), positions, buying_power
            ).to_dict()
        except Exception as exc:  # a planning bug must never cost the whole brief
            log.warning("could not build today's actions: %s", exc)

    market_snapshot = None
    try:                 # the whole market at a glance: indexes, fear gauge, rates, oil, sectors, macro forces
        market_snapshot = build_market_snapshot(engine)
    except Exception as exc:
        log.warning("market snapshot skipped: %s", exc)

    news_packet = None
    try:                 # headlines for what the routine holds and might buy: context, never a call
        from . import news as news_mod
        from .journal import state_dir

        wanted = list(dict.fromkeys([f["ticker"] for f in focus] + [s.ticker for s in candidates[:top]]))[:12]
        news_packet = news_mod.brief_news(wanted, news_mod.company_names(wanted, state_dir() / "names.json"))
    except Exception as exc:
        log.warning("brief news skipped: %s", exc)

    social_packet = None
    try:                 # the crowd: what is trending and why, Reddit surges, mood, crypto fear/greed
        from . import social

        held = [f["ticker"] for f in focus] + [s.ticker for s in candidates[:top]]
        social_packet = social.pulse(held)
    except Exception as exc:
        log.warning("social pulse skipped: %s", exc)

    live_packet = None
    try:                 # what is happening now: calendar, earnings, wires, Fed, prediction-market odds
        from . import live

        live_packet = live.wire([f["ticker"] for f in focus] + [s.ticker for s in candidates[:top]])
    except Exception as exc:
        log.warning("live wire skipped: %s", exc)

    evidence = {}
    try:                 # look-alike history for every scanned name AND what the trader is likely to look at
        from .analogs import AnalogBook

        book = AnalogBook.load()
        if book is not None:
            extra = [t for t in _attention_tickers(social_packet, live_packet) if t not in by_ticker][:EXTRA_EVIDENCE]
            if extra:
                try:
                    more = engine.scan(tickers=extra, portfolio=portfolio, capture_context=False, record=False)
                    by_ticker.update({x.ticker: x for x in more.suggestions})
                except Exception as exc:
                    log.warning("extra evidence scan skipped: %s", exc)
            for t, sug in by_ticker.items():
                if sug.signals:
                    evidence[t] = {side: _evidence_dict(book.evidence(sug.signals, side)) for side in ("buy", "sell")}
    except Exception as exc:
        log.warning("look-alike evidence skipped: %s", exc)

    ranges = {}
    try:                 # each stock's normal daily range: sizes the watcher's MOVE and NEAR wake-ups
        ranges = daily_ranges(engine, by_ticker)
    except Exception as exc:
        log.warning("daily ranges skipped: %s", exc)

    weeks = {}
    try:                 # last week's move and its rank: a buy rule in down markets (playbook v56)
        weeks = week_moves(engine, scanned, by_ticker)
    except Exception as exc:
        log.warning("last week's moves skipped: %s", exc)

    contracts_packet = None
    try:                 # government money to listed companies, sized against each company (playbook 6b)
        from . import contracts
        from .journal import state_dir

        contracts_packet = contracts.packet(state_dir() / "contracts_state.json",
                                            caps_path=state_dir() / "market_caps.json")
    except Exception as exc:
        log.warning("contracts skipped: %s", exc)

    trials_packet = None
    try:                 # late-stage trial changes at the drug makers held or considered (playbook 6b)
        from . import news as news_mod
        from . import trials
        from .journal import state_dir

        drug = [t for t, sug in by_ticker.items() if "health" in (getattr(sug, "sector", "") or "").lower()]
        trials_packet = trials.packet(news_mod.company_names(drug, state_dir() / "names.json"),
                                      state_dir() / "trials_state.json")
    except Exception as exc:
        log.warning("trials skipped: %s", exc)

    crypto_packet = None
    try:                 # the crypto test's context: trend gate, fear/greed, funding, memes, measured lessons
        from . import crypto

        crypto_packet = crypto.packet()
    except Exception as exc:
        log.warning("crypto context skipped: %s", exc)

    screens_packet = None
    try:                 # local mirror of Playbook 6a four market screens over scanned histories
        from . import screens as screens_mod

        screen_frames = {}
        for t in by_ticker:
            try:
                df = engine.market.history(t)
                if df is not None and len(df):
                    screen_frames[t] = df
            except Exception:
                pass
        screens_packet = screens_mod.run_screens(screen_frames)
        screen_hits = screens_mod.hit_tickers(screens_packet)
    except Exception as exc:
        log.warning("local screens skipped: %s", exc)
        screen_hits = []

    filings_packet = None
    try:                 # live SEC 8-Ks and Form 4 insider clusters for held, candidate, and screen-hit stocks
        from . import filings
        from .journal import state_dir

        sec_tickers = list(dict.fromkeys([
            *(holdings or []),
            *(f["ticker"] for f in focus),
            *(s.ticker for s in candidates[:top]),
            *screen_hits,
            *list(by_ticker.keys()),
        ]))[:filings.MAX_TICKERS]
        filings_packet = filings.packet(sec_tickers, state_dir())
    except Exception as exc:
        log.warning("SEC filings skipped: %s", exc)

    vol_map, corr_map = {}, {}
    try:                 # HV/IV rank + expected 5d move for options/sizing, and 60d correlations vs holdings
        from . import vol as vol_mod

        cand_list = [f["ticker"] for f in focus] + [s.ticker for s in candidates[:top]]
        held_list = [str(h).upper() for h in (holdings or []) if h]
        histories: dict[str, list[float]] = {}
        for t in dict.fromkeys([*cand_list, *held_list]):
            try:
                df = engine.market.history(t)
                if df is not None and len(df):
                    histories[t] = [float(x) for x in df["Close"].dropna().tolist()]
            except Exception:
                pass
        live_mkt = type(engine.market).__name__ == "MarketData"
        for idx_i, t in enumerate(dict.fromkeys(cand_list)):
            closes = histories.get(t)
            if not closes:
                continue
            px = closes[-1]
            atm_iv = vol_mod.fetch_atm_iv(t, px) if (live_mkt and idx_i < 5) else None
            vr = vol_mod.vol_rank(closes, atm_iv=atm_iv)
            if vr:
                vol_map[t] = vr
            if held_list:
                pairs = vol_mod.high_correlations(t, held_list, histories)
                if pairs:
                    corr_map[t] = [[h, r] for h, r in pairs]
    except Exception as exc:
        log.warning("volatility/correlation context skipped: %s", exc)

    return {
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actions": packet_actions,
        "news": news_packet,
        "social": social_packet,
        "crypto": crypto_packet,
        "live": live_packet,
        "contracts": contracts_packet,
        "trials": trials_packet,
        "filings": filings_packet,
        "screens": screens_packet,
        "vol": vol_map,
        "correlations": corr_map,
        "evidence": evidence,
        "ranges": ranges,
        "week_moves": weeks,
        "market": market_snapshot,
        "snapshot_absorbed": snapshot,
        "graded_this_call": graded_now,
        "market_mood": engine.sector_trends(),
        "congress_watch": _congress_watch(congress_summary),
        "focus": focus,
        "candidates": [
            _entry_from_suggestion(s, engine, congress_summary, buying_power)
            for s in candidates[:top]
        ],
        "avoid": [
            {"ticker": s.ticker, "verdict": s.action, "score": s.risk_adjusted_score}
            for s in avoid
        ],
        "headline": scoreboard_headline(summary, ledger, buys),
        # When off, the engine still scans, grades and learns, but nothing it
        # picks is offered as actionable — the routine trades on its own live
        # analysis and treats these as research. Buy-side `actionable` is
        # forced false to match, so a single flag cannot disagree with the
        # cards beneath it.
        "model_suggestions_enabled": engine.db.model_suggestions_enabled(),
        "model_stats": {
            "graded_calls": summary["evaluated"],
            "hit_rate": round(summary["hit_rate"], 3)
            if summary["hit_rate"] is not None
            else None,
            "paper_profit_factor": round(ledger["profit_factor"], 2)
            if ledger["profit_factor"] is not None
            else None,
            # Scale-free: avg return per call, not a dollar figure (a fixed-
            # stake paper P&L would be meaningless next to a small account).
            "avg_return_per_call": round(ledger["return_per_trade"], 4)
            if ledger.get("return_per_trade") is not None
            else None,
            **market_edge(ledger, buys),
        },
        "scan_errors": len(result.errors),
    }


MARKET_SYMBOLS = {
    "SPY": "S&P 500", "QQQ": "Nasdaq 100", "DIA": "Dow 30", "IWM": "Small caps (Russell 2000)",
    "^VIX": "Fear gauge (VIX)", "^TNX": "10-year Treasury yield", "CL=F": "Crude oil", "GC=F": "Gold",
    "DX-Y.NYB": "US dollar index", "BTC-USD": "Bitcoin",
    "ES=F": "S&P 500 futures", "NQ=F": "Nasdaq 100 futures", "^VIX3M": "3-month fear gauge (VIX3M)",
}
SECTOR_SYMBOLS = {
    "XLK": "Technology", "XLF": "Financials", "XLV": "Healthcare", "XLE": "Energy", "XLI": "Industrials",
    "XLY": "Consumer Discretionary", "XLP": "Consumer Staples", "XLU": "Utilities", "XLRE": "Real Estate",
    "XLC": "Communication Services", "XLB": "Materials",
}
# What can still make money in a falling market from a cash account (no shorting,
# no margin): funds that rise when the index falls, and the usual places money hides.
HEDGE_SYMBOLS = {
    "SH": "S&P 500 inverse (1x)", "PSQ": "Nasdaq 100 inverse (1x)", "RWM": "Russell 2000 inverse (1x)",
    "SDS": "S&P 500 inverse (2x)", "QID": "Nasdaq 100 inverse (2x)",
    "TLT": "Long Treasury bonds", "GLD": "Gold fund", "SGOV": "T-bills (cash-like)",
}
# All-weather trend sleeve (STRATEGY.md: trend-following & dual momentum across asset classes).
MACRO_TREND_SYMBOLS = {
    "GLD": "Gold", "TLT": "Long Treasuries", "IEF": "Intermediate Treasuries",
    "DBC": "Commodities", "UUP": "US Dollar", "VEA": "Developed Intl",
    "EEM": "Emerging Markets", "SPY": "S&P 500", "QQQ": "Nasdaq 100",
}


def market_regime(indexes: dict, sectors: dict) -> dict:
    """Up, down or mixed, using the exact same SPY rule as `journal.regime_of_closes`:
    up (above its 50-day average and up 0.5%+ in 5 days), down (below it and down 1%+),
    else mixed. VIX and sector breadth remain listed as context in `reasons`."""
    spy, vix = indexes.get("SPY") or {}, indexes.get("^VIX") or {}
    if not spy:
        return {}
    vs50, d5 = spy.get("vs_50d"), spy.get("d5") or 0.0
    vix_last, vix_d5 = vix.get("last"), vix.get("d5") or 0.0
    up_sectors = sum(1 for m in sectors.values() if (m.get("d5") or 0) > 0)
    reasons = []
    if vs50 is not None:
        reasons.append(f"S&P 500 {abs(vs50):.1%} {'below' if vs50 < 0 else 'above'} its 50-day average")
    reasons.append(f"S&P 500 {d5:+.1%} over 5 days")
    if vix_last is not None:
        reasons.append(f"VIX {vix_last:.1f} ({vix_d5:+.0%} over 5 days)")
    if sectors:
        reasons.append(f"{up_sectors} of {len(sectors)} sectors up over 5 days")
    is_down = vs50 is not None and vs50 < 0 and d5 < -0.01
    is_up = vs50 is not None and vs50 > 0 and d5 > 0.005
    label = "down" if is_down else "up" if is_up else "mixed"
    return {"label": label, "reasons": reasons, "sectors_up_5d": up_sectors,
            "note": "the tape at the last close, not a forecast"}


EXTRA_EVIDENCE = 40


def daily_ranges(engine, by_ticker: dict) -> dict:
    """{ticker: normal daily range as a share of price (14-day ATR)} for every scanned
    name, plus what the trader holds (the local trade memory) and SPY, worked out from
    price history when the scan did not cover them. The watcher sizes its MOVE and NEAR
    wake-ups with it; a missing ticker simply gets the watcher's flat rule."""
    import json

    from .indicators import atr

    out: dict[str, float] = {}
    for t, sug in by_ticker.items():
        v = (getattr(sug, "risk", None) or {}).get("atr_pct")
        if v and v == v and v > 0:
            out[t] = round(float(v), 4)
    held = ["SPY"]
    try:
        from .journal import is_noted, state_dir

        mem = json.loads((state_dir() / "trade_memory.json").read_text(encoding="utf-8"))
        held += [str(o.get("ticker", "")).upper() for o in mem.get("open") or []
                 if o.get("ticker") and not is_noted(str(o["ticker"]))]
    except Exception:
        pass
    for t in dict.fromkeys(held):
        if t in out:
            continue
        try:
            hist = engine.market.history(t)
            if hist is None or len(hist) < 20:
                continue
            last, rng = float(hist["Close"].iloc[-1]), float(atr(hist).iloc[-1])
            if last > 0 and rng == rng and rng > 0:
                out[t] = round(rng / last, 4)
        except Exception:
            continue
    return out


MIN_WEEK_STOCKS = 20


def week_moves(engine, scanned, also=()) -> dict:
    """{ticker: [5-day return minus SPY's, rank 0 (worst) to 1 (best)]} for the scanned stocks
    at the last completed close. Funds are left out, and so is a stock whose prices stop on
    another day than SPY's. Names in `also` (what the crowd is on, big reporters) are placed on the
    same scale without shifting it. The confidence command uses it in a down market (playbook v56)."""
    from .confidence import INVERSE_FUNDS
    from .watcher import FUNDS

    def five(t):
        close = engine.market.history(t)["Close"].dropna()
        return (str(close.index[-1])[:10], float(close.iloc[-1] / close.iloc[-6] - 1)) if len(close) > 5 else None

    spy = five("SPY")
    if not spy:
        return {}
    gaps, base = {}, set(scanned)
    for t in dict.fromkeys([*scanned, *also]):
        if t in FUNDS or t in INVERSE_FUNDS or t.startswith("^") or "-USD" in t or "=" in t:
            continue
        try:
            got = five(t)
        except Exception:
            continue
        if got and got[0] == spy[0] and got[1] == got[1]:
            gaps[t] = got[1] - spy[1]
    scale = sorted(g for t, g in gaps.items() if t in base)
    if len(scale) < MIN_WEEK_STOCKS:                # too few to call anything the best or worst fifth
        return {}
    return {t: [round(g, 4), round(min(bisect_left(scale, g) / (len(scale) - 1), 1.0), 3)] for t, g in gaps.items()}


def _attention_tickers(social_packet: dict | None, live_packet: dict | None) -> list[str]:
    """Stocks the trader is likely to look at beyond the scan: what it traded or noted
    lately (the local trade memory), what the crowd is on, and today's big reporters."""
    import json
    import re

    out: list[str] = []
    try:
        from .journal import state_dir

        mem = json.loads((state_dir() / "trade_memory.json").read_text(encoding="utf-8"))
        out += [o.get("ticker", "") for o in mem.get("open") or []]
        out += [r.get("ticker", "") for r in mem.get("recent") or []]
        out += [r.get("ticker", "") for r in (mem.get("ideas") or {}).get("recent") or []]
    except Exception:
        pass
    sp = social_packet or {}
    out += [x.get("ticker", "") for x in sp.get("stocktwits_trending") or [] if x.get("kind", "Stock") in ("Stock", "ETF", "")]
    out += list(sp.get("reddit_surging") or [])
    lp = live_packet or {}
    out += [e.get("ticker", "") for e in (lp.get("earnings_today") or [])[:10] + (lp.get("earnings_next") or [])[:10]]
    clean = [t.upper() for t in out if t and re.fullmatch(r"[A-Za-z.]{1,6}", t)]
    return list(dict.fromkeys(clean))


def _evidence_dict(ev) -> dict:
    """A look-alike Evidence as plain numbers for the brief (confidence.py reads it)."""
    r = lambda v: None if v is None else round(float(v), 5)  # noqa: E731
    return {"n": ev.n, "dates": ev.dates, "edge": r(ev.edge), "lower": r(ev.lower),
            "hit_rate": r(ev.hit_rate), "backed": bool(ev.backed)}


def _moves(df) -> dict | None:
    """Last completed close and its 1-day, 5-day and 1-month change, plus where it
    sits against its 50-day average. None when there is not enough history."""
    if df is None or len(df) < 22:
        return None
    close = df["Close"].dropna()
    if len(close) < 22:
        return None
    last = float(close.iloc[-1])
    ch = lambda n: round(last / float(close.iloc[-1 - n]) - 1, 4) if len(close) > n else None  # noqa: E731
    ma50 = float(close.iloc[-50:].mean()) if len(close) >= 50 else None
    ma200 = float(close.iloc[-200:].mean()) if len(close) >= 200 else None
    return {
        "last": round(last, 2),
        "d1": ch(1),
        "d5": ch(5),
        "m1": ch(21),
        "m3": ch(63),
        "vs_50d": round(last / ma50 - 1, 4) if ma50 else None,
        "vs_200d": round(last / ma200 - 1, 4) if ma200 else None,
        "as_of": str(close.index[-1])[:10],
    }


def build_market_snapshot(engine) -> dict:
    """The market as of the last completed session, from the same cached price
    history the scan uses: major indexes, volatility, rates, oil, gold, the dollar,
    every sector ranked by its 5-day move, an up/down/mixed regime read, the funds that
    rise in a falling market, all-weather trend leaders, and unusual macro readings. Context only."""
    market = getattr(engine, "market", None)
    if market is None:
        return {}
    try:
        all_syms = list(dict.fromkeys(
            list(MARKET_SYMBOLS) + list(SECTOR_SYMBOLS) + list(HEDGE_SYMBOLS) + list(MACRO_TREND_SYMBOLS)
        ))
        market.prefetch(all_syms)
    except Exception:
        pass

    def read(symbols, cache=None):
        out = {}
        cache = cache or {}
        for sym, label in symbols.items():
            if sym in cache:
                m = dict(cache[sym])
                m["name"] = label
                out[sym] = m
                continue
            try:
                m = _moves(market.history(sym))
            except Exception:
                m = None
            if m:
                out[sym] = {"name": label, **m}
        return out

    sectors = read(SECTOR_SYMBOLS)
    ranked = sorted(sectors.items(), key=lambda kv: kv[1]["d5"], reverse=True)
    drivers = []
    try:
        from .today import _driver_lines

        drivers = _driver_lines()
    except Exception:
        drivers = []
    indexes = read(MARKET_SYMBOLS)
    hedges = read(HEDGE_SYMBOLS)
    macro_trend = read(MACRO_TREND_SYMBOLS, cache={**indexes, **hedges})
    trend_leaders = [
        {
            "ticker": sym,
            "name": m["name"],
            "last": m["last"],
            "m1": m.get("m1"),
            "m3": m.get("m3"),
            "vs_50d": m.get("vs_50d"),
            "vs_200d": m.get("vs_200d"),
            "non_equity": sym not in ("SPY", "QQQ"),
        }
        for sym, m in macro_trend.items()
        if (m.get("vs_50d") or 0) > 0 and (m.get("vs_200d") or 0) > 0 and (m.get("m1") or 0) > 0
    ]
    trend_leaders.sort(key=lambda r: -(r["m3"] if r.get("m3") is not None else (r.get("m1") or 0)))
    return {
        "indexes": indexes,
        "regime": market_regime(indexes, sectors),
        "hedges": hedges,
        "macro_trend": macro_trend,
        "trend_leaders": trend_leaders,
        "sectors": dict(ranked),
        "leaders_5d": [k for k, _ in ranked[:3]],
        "laggards_5d": [k for k, _ in ranked[-3:]],
        "macro": drivers,
    }


def ingest_fills(engine: Engine, orders: list[dict], horizon_days: int = 5) -> dict:
    """Turn actual executed orders into graded, weight-training brain calls.

    This is how the routine's real behavior compounds into memory: every
    filled buy/sell (from the Robinhood mirror) becomes a recorded call,
    backdated to when it actually executed, with the technical signals as
    they stood that day (no look-ahead). The normal grading loop then scores
    it against what price did next — so per-ticker reliability, the learned
    weights, and the profit ledger all learn from what you truly did, not
    from self-reported intentions. Idempotent: each order is ingested once.
    """
    import pandas as pd

    recorded = 0
    for o in orders:
        order_id = str(o.get("order_id") or "")
        if not order_id or engine.db.fill_ingested(order_id):
            continue
        side = (o.get("side") or "").lower()
        action = "BUY" if side == "buy" else "SELL" if side == "sell" else None
        price = float(o.get("price") or 0)
        ticker = (o.get("ticker") or "").upper()
        executed_at = str(o.get("executed_at") or "").replace("Z", "+00:00")
        if action is None or price <= 0 or not ticker or not executed_at:
            continue

        existing = engine.db.owner_call_for_fill(ticker, action, executed_at, price)
        if existing is not None:
            # Already a call — the ledger just never learned about it (see
            # brain.merge_brains). Record the link so this is settled for good,
            # but do not create a second call or count it as new.
            engine.db.mark_fill_ingested(order_id, existing)
            continue

        # Signals as they stood on the fill date (history sliced, no peeking).
        signals: dict[str, float] = {}
        df = engine.market.history(ticker)
        if df is not None and not df.empty:
            try:
                as_of = pd.Timestamp(executed_at).tz_localize(None).normalize()
                sliced = df.loc[:as_of]
                feats = compute_features(sliced) if len(sliced) else None
                if feats:
                    signals = feats
            except (ValueError, TypeError, KeyError):
                signals = {}

        direction = 1.0 if action == "BUY" else -1.0
        sid = engine.db.record_suggestion(
            ticker, action, round(direction * 0.35, 4), price, signals,
            horizon_days, created_at=executed_at, source=SOURCE_OWNER,
        )
        engine.db.mark_fill_ingested(order_id, sid)
        recorded += 1
    return {"fills_ingested": recorded}


def catch_up_from_drive(engine: Engine) -> dict | None:
    """Pull whatever the brain last learned anywhere — another device, an
    earlier stateless cloud run — from Drive and merge it in.

    Merging only ever adds, so this is safe and idempotent. Call it before
    grading or scanning so a machine with no local history at all (e.g. a
    fresh cloud session with a brand-new empty database) starts smart
    instead of from scratch. Returns merge stats, or None if Drive isn't
    configured or nothing has been published there yet. Never raises — a
    Drive hiccup must not block a run.
    """
    from .brain import STATE_DIR, import_brain
    from .drive_api import DriveAuthExpired, DriveNotConfigured, pull_brain_snapshot

    try:
        pulled = pull_brain_snapshot(STATE_DIR / "drive-pull.db")
    except DriveAuthExpired as exc:
        # Sync *was* working and has stopped. Silence here means the brain
        # quietly stops travelling between devices, so say it in full.
        log.warning("%s", exc)
        return None
    except DriveNotConfigured:
        return None  # never set up on this machine — normal, stay quiet
    except Exception as exc:
        log.warning("Drive catch-up failed: %s", exc)
        return None
    if pulled is None:
        return None
    return import_brain(pulled, db_path=engine.db.path)


AGENTIC_PLACEHOLDER = "{{AGENTIC_ACCOUNT}}"


def playbook_for_publishing() -> str:
    """The playbook with the owner's account number filled in.

    The repository copy carries a placeholder, not an account number: it is
    a public repo, and a brokerage account number is the owner's, not the
    project's. The real value lives in .env and is substituted only here, on
    the way to the owner's own private Drive folder.
    """
    from .brain import ROUTINE_PATH

    if not ROUTINE_PATH.exists():
        return ""
    text = ROUTINE_PATH.read_text(encoding="utf-8")
    account = (os.environ.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip()
    if account:
        text = text.replace(AGENTIC_PLACEHOLDER, account)
    return text


def _agentic_portfolio(client):
    """The portfolio of the account the routine actually trades.

    client.portfolio() returns Robinhood's DEFAULT account, which is not the
    one the routine acts on. That mismatch is not cosmetic: the brief's
    size_hint_dollars are a percentage of whatever buying power it is handed,
    so a personal account's balance produces dollar sizes many times what the
    agentic account can fund — on 2026-08-10 the brief suggested $110-$147
    entries against an account holding under a dollar.

    STOCKSAGE_AGENTIC_ACCOUNT names the right one. Falling back to the
    default when it is unset keeps single-account setups working, and the
    playbook independently tells the routine to size from its own live pull —
    but the brief should not be misleading in the first place.
    """
    account = (os.environ.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip()
    reachable = getattr(client, "has_account", None)
    if account and reachable is not None and reachable(account) is False:
        # Under another Robinhood login (2026-11-06 account move): unknown, not $0 and not
        # the default account's money. The routine sizes from its own live read.
        log.warning("account ••••%s is not under this computer's Robinhood login; the brief carries "
                    "no holdings or buying power for it", account[-4:])
        return None
    if account:
        try:
            scoped = client.portfolio_for(account)
        except Exception as exc:
            log.warning("could not read account %s: %s", account[-4:], exc)
            scoped = None
        if scoped is not None:
            return scoped
        log.warning(
            "STOCKSAGE_AGENTIC_ACCOUNT is set but that account returned "
            "nothing; falling back to the default account's portfolio"
        )
    return client.portfolio()



def plan_for_account(engine: Engine, suggestions: list, positions: list[dict],
                     cash: float, profile: str = "active", tax_note: str | None = None,
                     entries: str | None = None):
    """Today's ranked actions for the account the routine trades.

    One function used by the CLI, the dashboard and the published brief, so
    all three show the owner the same thing. Everything it needs comes from
    the brain: when each name was bought (the broker mirror), how much the
    model's edge can be believed, and the owner's on/off switch.
    """
    from .actions import build_plan, entry_dates_from_orders, model_trust

    # The daily scan covers the universe, the watchlist and the DEFAULT
    # account's holdings. A name held only in the account the routine trades
    # may be in none of those, and without a scan it has no ATR, so no stop,
    # so a stop breach would pass silently. Scan any held name that is missing.
    have = {s.ticker for s in suggestions}
    missing = [p["ticker"] for p in positions if p["ticker"] not in have]
    if missing:
        suggestions = list(suggestions) + engine.scan(
            tickers=missing, capture_context=False, record=False
        ).suggestions

    held = {p["ticker"] for p in positions}
    entered = entry_dates_from_orders(
        [dict(r) for r in engine.db.rh_orders()], held
    )
    reliability = {}
    for s in suggestions:
        graded, hit, _ = engine.db.ticker_track_record(s.ticker)
        reliability[s.ticker] = (graded, hit)
    graded = engine.db.evaluated_suggestions()
    return build_plan(
        positions, cash, suggestions, entered,
        # BUYING is gated on the buy side's record alone; the sell side is
        # reported beside it but cannot unlock a purchase.
        model_trust(graded, "buy"),
        sell_trust=model_trust(graded, "sell"),
        suggestions_enabled=engine.db.model_suggestions_enabled(),
        reliability=reliability,
        profile=profile,
        tax_note=tax_note,
        entries=entries or entries_policy(),
        backtest_level=engine.db.get_meta("backtest_level"),
    )


def entries_policy() -> str:
    """How model-driven BUYs appear: proven (default) | always | never."""
    chosen = (os.environ.get("STOCKSAGE_ENTRIES") or "").strip().lower()
    return chosen if chosen in ("proven", "always", "never") else "proven"


ROLE_LABELS = {"agentic": "Agentic", "personal": "Personal", "roth": "Roth IRA"}

# Which rules each kind of account gets. The owner's answers: the agentic
# account is day-traded (stops, targets, 10-day clock); the personal brokerage
# is run by hand with stop-loss exits and the size cap but no clock; the Roth
# is long-term.
# Override per role with STOCKSAGE_PROFILE_PERSONAL=core, etc.
PROFILE_DEFAULTS = {"agentic": "active", "personal": "stops", "roth": "core"}


def profile_for(role: str) -> str:
    chosen = (os.environ.get(f"STOCKSAGE_PROFILE_{role.upper()}") or "").strip().lower()
    return chosen if chosen in ("active", "stops", "core") else PROFILE_DEFAULTS[role]
CONCENTRATION_NOTE_AT = 0.15


def plans_for_accounts(engine: Engine, client, suggestions: list | None = None,
                       entries_override: str | None = None) -> dict:
    """A plan for every account under the login, each by its own rules.

    Each account gets the rules that fit how it is used (see PROFILE_DEFAULTS):
    "active" has stops, a 10-day exit and a tight size cap; "core" is a
    long-term account where those would be wrong, so only the concentration
    cap and the model's opinions apply. Tax context differs too
    (a Roth sale is tax-free; a taxable one realises a gain or loss).

    Also reports any single stock that is a large share of EVERYTHING owned,
    across accounts — the exposure no single account's plan can see.
    """
    from .actions import INDEX_FUNDS

    if suggestions is None:
        suggestions = engine.scan(capture_context=False, record=False).suggestions

    agentic = (os.environ.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip()
    try:
        accounts = list(client.accounts())
    except Exception as exc:
        log.warning("could not list accounts: %s", exc)
        accounts = []

    entries: list[tuple[str, str, object, str]] = []   # (role, label, portfolio, kind)
    warnings: list[str] = []      # an account that is silently missing is worse than a failed run
    if not accounts:
        pf = _agentic_portfolio(client)
        if pf is not None:
            entries.append(("agentic", "Account", pf, ""))
    else:
        default_number = None
        if not agentic:
            try:
                default = client.portfolio()
                default_number = default.account_number if default else None
            except Exception:
                default_number = None
        for acct in accounts:
            try:
                pf = client.portfolio_for(acct.number)
            except Exception as exc:
                log.warning("could not read account %s: %s", acct.number[-4:], exc)
                warnings.append(f"Could not read {acct.label} this run, so it is missing from this sheet.")
                continue
            if pf is None:
                warnings.append(f"Could not read {acct.label} this run, so it is missing from this sheet.")
                continue
            is_agentic = acct.number == (agentic or default_number)
            role = "agentic" if is_agentic else ("roth" if acct.is_roth else "personal")
            entries.append((role, acct.label, pf, acct.kind or ""))
        entries.sort(key=lambda e: (e[0] != "agentic", e[0]))
        if agentic and not any(a.number == agentic for a in accounts):
            # Robinhood's account list does not always include the routine's account
            # even though it can be read by number. Try that before giving up.
            direct = None
            owned = None
            try:
                reachable = getattr(client, "has_account", None)
                owned = reachable(agentic) if reachable is not None else None
                if owned is not False:
                    direct = client.portfolio_for(agentic)
            except Exception as exc:
                log.warning("could not read routine account directly: %s", exc)
            if direct is not None and (direct.holdings or direct.buying_power > 0
                                       or (direct.cash or 0) > 0):
                entries.append(("agentic", f"Agentic ••••{agentic[-4:]}", direct, "cash"))
                entries.sort(key=lambda e: (e[0] != "agentic", e[0]))
            elif direct is not None and owned is True:
                # The login confirmed the account by number and it reads as empty: it
                # really is empty (e.g. a new account not yet funded), not unseen.
                warnings.append(
                    f"Your routine's account (••••{agentic[-4:]}) is connected but empty "
                    "(no cash, nothing held), so there is nothing from it on this sheet yet."
                )
            else:
                warnings.append(
                    f"StockSage cannot see your routine's account (••••{agentic[-4:]}) with your login, "
                    "so it is not on this sheet. The routine reads that account itself; this sheet "
                    "covers the others."
                )

    # Scan every held name the daily scan missed ONCE, up front, so each
    # account's plan sees it and the caller gets one suggestion per ticker.
    have = {s.ticker for s in suggestions}
    held_all = {h.ticker for _, _, pf, _ in entries for h in pf.holdings}
    missing = sorted(held_all - have)
    if missing:
        suggestions = list(suggestions) + engine.scan(
            tickers=missing, capture_context=False, record=False
        ).suggestions

    out, combined, total = [], {}, 0.0
    for role, label, pf, kind in entries:
        positions = [
            {"ticker": h.ticker, "shares": h.shares, "avg_cost": h.avg_buy_price,
             "price": h.current_price, "equity": h.equity}
            for h in pf.holdings
        ]
        tax = ("Roth IRA: selling is tax-free." if role == "roth"
               else "Taxable account: selling realises a gain or loss.")
        # Sized from settled CASH, never buying power: on a margin account the
        # latter includes money that can be borrowed.
        plan = plan_for_account(
            engine, suggestions, positions, pf.sizing_cash,
            profile=profile_for(role), tax_note=tax, entries=entries_override,
        )
        if "margin" in kind.lower() and role != "roth":
            plan.notes.append(
                "Margin account: every amount here is sized from your cash only, "
                "never from margin."
            )
        out.append({"role": role, "title": ROLE_LABELS[role], "label": label,
                    "manual": role != "agentic", "plan": plan,
                    "positions": positions})
        total += pf.sizing_cash + sum(p["equity"] for p in positions)
        for p in positions:
            combined[p["ticker"]] = combined.get(p["ticker"], 0.0) + p["equity"]

    notes = []
    if total > 0:
        for ticker, value in sorted(combined.items(), key=lambda kv: -kv[1]):
            if ticker not in INDEX_FUNDS and value / total >= CONCENTRATION_NOTE_AT and len(notes) < 3:
                notes.append(
                    f"{ticker} is {value / total:.0%} of everything you own across all your accounts."
                )
    return {"accounts": out, "overall_notes": notes, "warnings": warnings,
            "suggestions": {s.ticker: s for s in suggestions}}


def desktop_sync_cycle(engine: Engine, client=None, broker: bool = True) -> dict:
    """The full desktop-side heartbeat that keeps the brain current.

    Pull the live Robinhood order/dividend history, turn any new fills into
    graded calls, then grade everything matured. Run this before every
    publish (and it's safe to run anytime) so the brain captures every real
    trade automatically — "grading every single run". Robinhood being absent
    degrades to just grading what's already recorded.

    broker=False skips the account entirely and only grades what is already
    recorded — for the extra scheduled publishes of the day, so the app opens
    one broker session instead of five (see stocksage/security.py).
    """
    from .robinhood import RobinhoodClient

    client = client or RobinhoodClient()
    stats = {
        "synced": None, "fills_ingested": 0, "graded": 0,
        "holdings": [], "buying_power": None,
    }
    if not broker:
        # Publishing several times a day means several broker sessions a day,
        # each a potential Robinhood sign-in alert. Letting the extra runs
        # publish without touching the account keeps the alert pattern
        # legible: one expected sign-in, and anything else is worth a look.
        stats["broker_skipped"] = True
        stats["graded"] = engine.evaluate_pending()
        return stats
    try:
        sync = client.sync_history(engine.db)
        if sync is not None:
            stats["synced"] = sync
            orders = [dict(r) for r in engine.db.rh_orders()]
            stats["fills_ingested"] = ingest_fills(engine, orders)["fills_ingested"]
        portfolio = _agentic_portfolio(client)
        if portfolio is not None:
            stats["holdings"] = [h.ticker for h in portfolio.holdings]
            stats["positions"] = [
                {"ticker": h.ticker, "shares": h.shares, "avg_cost": h.avg_buy_price,
                 "price": h.current_price, "equity": h.equity}
                for h in portfolio.holdings
            ]
            stats["buying_power"] = portfolio.sizing_cash
            stats["account_number"] = portfolio.account_number
    except Exception as exc:  # never let a broker hiccup block grading/publish
        stats["sync_error"] = str(exc)
    stats["graded"] = engine.evaluate_pending()
    return stats


def publish_brief(
    engine: Engine,
    folder: str,
    tickers: list[str] | None = None,
    max_price: float | None = None,
    top: int = 8,
    include_playbook: bool = True,
    include_snapshot: bool = True,
    holdings: list[str] | None = None,
    buying_power: float | None = None,
    positions: list[dict] | None = None,
) -> dict:
    """Write a fresh research packet into a folder for the routine to read.

    Point `folder` at a directory that Google Drive for Desktop (or any
    cloud client) syncs. The routine reads the freshest "StockSage Brief"
    file from Drive — no Python needed on its side. Idempotent per day: the
    dated filename means one file per day, overwritten on re-publish.
    """
    import json
    from datetime import date
    from pathlib import Path as _Path

    from .brain import ROUTINE_PATH, export_brain

    out_dir = _Path(folder).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    focus = tickers if tickers is not None else engine.db.watchlist()
    packet = build_brief(
        engine, tickers=focus, max_price=max_price, top=top, holdings=holdings,
        buying_power=buying_power, positions=positions,
    )

    brief_path = out_dir / f"StockSage Brief - {date.today().isoformat()}.json"
    brief_path.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    written = [str(brief_path)]
    _write_local_brief(packet)

    mem_snap = _load_trade_memory()
    dossier_text = None
    try:
        from . import scout

        dossier_text = scout.build_dossier(packet, mem_snap, packet.get("filings"))
        _write_local_dossier(dossier_text)
        dossier_path = out_dir / scout.DOSSIER_NAME
        dossier_path.write_text(dossier_text, encoding="utf-8")
        written.append(str(dossier_path))
    except Exception as exc:
        log.warning("dossier skipped: %s", exc)

    pb_text = playbook_for_publishing() if (include_playbook and ROUTINE_PATH.exists()) else None
    try:
        from . import runpack

        runpack_text = runpack.build_run_pack(packet, mem_snap, dossier_text=dossier_text, playbook_text=pb_text)
        _write_local_runpack(runpack_text)
        runpack_path = out_dir / runpack.RUNPACK_NAME
        runpack_path.write_text(runpack_text, encoding="utf-8")
        written.append(str(runpack_path))
    except Exception as exc:
        log.warning("run pack skipped: %s", exc)

    if pb_text is not None:
        dest = out_dir / "StockSage Routine Playbook.md"
        dest.write_text(pb_text, encoding="utf-8")
        written.append(str(dest))
    if include_snapshot:
        # Export straight to the Drive folder — NOT via write_snapshot(),
        # which targets the repo-tracked brain/brain-snapshot.db. That path
        # is for the deliberate, user-invoked `brain snapshot` git-sharing
        # command; writing there on every automated publish run would dirty
        # the repo constantly and permanently block `update`.
        dest = out_dir / "brain-snapshot.db"
        export_brain(dest, db_path=engine.db.path)
        written.append(str(dest))

    return {"folder": str(out_dir), "written": written, "candidates": len(packet["candidates"])}


PICK_KEYS = ("focus", "candidates", "avoid")
SCAN_BROKEN_AT = 50          # this many tickers without data: the data source blocked us, not a quiet market


def carry_forward_picks(packet: dict, previous: dict | None) -> dict:
    """A run whose price source was blocked (GitHub's servers get rate-limited by
    Yahoo) scans nothing and would publish an empty brief over a good one. Keep
    the last good brief's stock picks, say so, and keep everything fresh that
    did work (market, news, social, playbook). Look-alike evidence is built only
    on the always-on computer, so a run without it keeps the last one, dated."""
    if not previous:
        return packet
    out = packet
    if not packet.get("evidence") and previous.get("evidence"):
        out = dict(out)
        out["evidence"] = previous["evidence"]
        out["evidence_from"] = previous.get("evidence_from") or previous.get("as_of")
    if not packet.get("ranges") and previous.get("ranges"):
        out = dict(out)
        out["ranges"] = previous["ranges"]
    if packet.get("candidates") or (packet.get("scan_errors") or 0) < SCAN_BROKEN_AT or not previous.get("candidates"):
        return out
    out = dict(out)
    for k in PICK_KEYS:
        out[k] = previous.get(k, [])
    from_as_of = (previous.get("carried_over") or {}).get("from") or previous.get("as_of")
    out["carried_over"] = {
        "from": from_as_of,
        "why": (f"price data was blocked for this run ({packet.get('scan_errors')} tickers failed); "
                "focus, candidates and avoid are from the last good brief. Re-check prices live before acting."),
    }
    return out


def _load_trade_memory() -> dict:
    import json

    from .journal import state_dir

    candidates: list[dict] = []
    for name in ("trade_memory.json", "watcher_memory.json"):
        p = state_dir() / name
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    candidates.append(data)
            except (OSError, ValueError):
                pass
    if not candidates:
        return {}
    candidates.sort(key=lambda m: str(m.get("as_of") or ""), reverse=True)
    return candidates[0]


def _write_local_text(filename: str, text: str) -> None:
    from .journal import state_dir

    try:
        d = state_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / filename).write_text(text, encoding="utf-8")
    except OSError:
        pass


def _write_local_dossier(text: str) -> None:
    _write_local_text("dossier.md", text)


def _write_local_runpack(text: str) -> None:
    _write_local_text("run_pack.md", text)


def _write_local_brief(packet: dict) -> None:
    import json

    _write_local_text("brief.json", json.dumps(packet))


def publish_brief_via_api(
    engine: Engine,
    tickers: list[str] | None = None,
    max_price: float | None = None,
    top: int = 8,
    holdings: list[str] | None = None,
    buying_power: float | None = None,
    positions: list[dict] | None = None,
) -> dict:
    """Push research straight to Google Drive via the API — no desktop
    sync client, no admin rights, nothing installed on the machine beyond
    two Python packages already inside the virtual environment. Use this
    when Google Drive for Desktop can't be installed (locked-down/managed
    machine, no admin rights). See stocksage/drive_api.py for one-time
    setup. Files are updated in place under fixed names, so the routine
    never has to guess which of several dated files is current.
    """
    import json
    from pathlib import Path as _Path

    from .brain import STATE_DIR, export_brain
    from .drive_api import publish_via_api

    focus = tickers if tickers is not None else engine.db.watchlist()
    packet = build_brief(
        engine, tickers=focus, max_price=max_price, top=top, holdings=holdings,
        buying_power=buying_power, positions=positions,
    )
    if not packet.get("evidence") or (not packet.get("candidates") and (packet.get("scan_errors") or 0) >= SCAN_BROKEN_AT):
        try:
            from .drive_api import BRIEF_NAME, read_drive_text

            packet = carry_forward_picks(packet, json.loads(read_drive_text(BRIEF_NAME) or "null"))
        except Exception as exc:
            log.warning("could not read the last brief to keep its picks: %s", exc)
    playbook_text = playbook_for_publishing()
    # Same reasoning as publish_brief: export outside the repo tree so an
    # automated run never leaves the git working directory dirty.
    snap = export_brain(
        _Path(STATE_DIR) / "publish-snapshot.db", db_path=engine.db.path
    )
    _write_local_brief(packet)
    mem_snap = _load_trade_memory()
    dossier_text = None
    try:
        from . import scout

        dossier_text = scout.build_dossier(packet, mem_snap, packet.get("filings"))
        _write_local_dossier(dossier_text)
    except Exception as exc:
        log.warning("dossier skipped: %s", exc)
    runpack_text = None
    try:
        from . import runpack

        runpack_text = runpack.build_run_pack(
            packet, mem_snap, dossier_text=dossier_text, playbook_text=playbook_text
        )
        _write_local_runpack(runpack_text)
    except Exception as exc:
        log.warning("run pack skipped: %s", exc)
    result = publish_via_api(
        json.dumps(packet, indent=2),
        playbook_text,
        snap,
        dossier_text=dossier_text,
        runpack_text=runpack_text,
    )
    try:                     # the routine's tag file must be created by this app to be readable later
        from .drive_api import read_or_create_text
        from .journal import TAGS_HEADER, TAGS_NAME

        read_or_create_text(TAGS_NAME, TAGS_HEADER)
    except Exception as exc:
        log.debug("trade tags file not checked: %s", exc)
    result["candidates"] = len(packet["candidates"])
    result["actions"] = packet.get("actions")
    return result


def log_call(
    engine: Engine,
    ticker: str,
    action: str,
    price: float | None = None,
    note: str | None = None,
    horizon_days: int = 5,
) -> int:
    """Record a routine decision into the brain so it gets graded.

    Direction for grading comes from the action; signals (when data is
    reachable) let the weight-learning loop learn from this call too.
    Returns the suggestion id.
    """
    ticker = ticker.strip().upper()
    action = action.strip().upper()
    if action not in BUYISH + SELLISH:
        raise ValueError(f"action must be one of {BUYISH + SELLISH}, got {action!r}")

    df = engine.market.history(ticker)
    feats = compute_features(df) if df is not None else None
    if price is None:
        if df is None or df.empty:
            raise ValueError(
                f"no market data for {ticker} — pass the executed/quoted price explicitly"
            )
        price = float(df["Close"].iloc[-1])

    direction = 1.0 if action in BUYISH else -1.0
    magnitude = 0.5 if action.startswith("STRONG") else 0.3
    score = direction * magnitude
    if feats:
        model_view = weighted_score(feats, engine.weights_for(ticker, engine.scoring_weights()))
        # Keep the routine's direction; nudge magnitude by model agreement.
        score = direction * max(0.2, min(0.6, magnitude + 0.2 * direction * model_view))

    sid = engine.db.record_suggestion(
        ticker, action, round(score, 4), price, feats or {}, horizon_days,
        source=SOURCE_ROUTINE,
    )
    if note:
        engine.db.log_learning(sid, {"routine_note": note, "logged_at_price": price})
    return sid

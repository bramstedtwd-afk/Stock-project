"""Volatility / IV rank and portfolio correlation helpers.

Pure math over daily closes (no look-ahead, offline-testable), plus a
best-effort optional ATM implied-volatility lookup via yfinance.
"""

from __future__ import annotations

import math

HV_WINDOW = 20
RANK_LOOKBACK = 252
TRADING_DAYS = 252
DEFAULT_CORR_THRESHOLD = 0.75
DEFAULT_CORR_WINDOW = 60


def _daily_returns(closes) -> list[float]:
    vals = [float(x) for x in closes if x is not None and float(x) > 0]
    if len(vals) < 2:
        return []
    return [math.log(vals[i] / vals[i - 1]) for i in range(1, len(vals))]


def _std(xs: list[float]) -> float | None:
    if len(xs) < 2:
        return None
    mean = sum(xs) / len(xs)
    var = sum((x - mean) ** 2 for x in xs) / (len(xs) - 1)
    return math.sqrt(var)


def vol_rank(closes, atm_iv: float | None = None, window: int = HV_WINDOW) -> dict:
    """20-day annualized realized vol, 1-year percentile rank (0-100), expected 5d move, and spread hint."""
    rets = _daily_returns(closes)
    if len(rets) < window:
        return {}
    recent = rets[-RANK_LOOKBACK - window + 1:]
    rolling_hv: list[float] = []
    for i in range(window, len(recent) + 1):
        sd = _std(recent[i - window:i])
        if sd is not None:
            rolling_hv.append(sd * math.sqrt(TRADING_DAYS))
    if not rolling_hv:
        return {}
    hv20 = rolling_hv[-1]
    hv_rank = round(100.0 * sum(1 for v in rolling_hv[:-1] if v <= hv20) / max(len(rolling_hv) - 1, 1), 1)

    iv = float(atm_iv) if atm_iv is not None and atm_iv > 0 else None
    iv_rank = None
    if iv is not None:
        iv_rank = round(100.0 * sum(1 for v in rolling_hv if v <= iv) / len(rolling_hv), 1)

    active_rank = iv_rank if iv_rank is not None else hv_rank
    active_vol = iv if iv is not None else hv20
    if active_rank <= 30.0:
        regime, hint = "cheap", "debit spread / long option favored"
    elif active_rank >= 70.0:
        regime, hint = "expensive", "credit spread favored"
    else:
        regime, hint = "normal", "stock or balanced spread"

    return {
        "hv20": round(hv20, 4),
        "hv_rank": hv_rank,
        "iv": round(iv, 4) if iv is not None else None,
        "iv_rank": iv_rank,
        "expected_move_5d": round(active_vol * math.sqrt(5.0 / TRADING_DAYS), 4),
        "regime": regime,
        "spread_hint": hint,
    }


def fetch_atm_iv(ticker: str, price: float | None = None) -> float | None:
    """Best-effort ATM implied volatility from yfinance options chain; returns None on any error."""
    try:
        import yfinance as yf

        tk = yf.Ticker(ticker)
        exps = list(tk.options or [])
        if not exps:
            return None
        exp = exps[min(2, len(exps) - 1)]
        chain = tk.option_chain(exp)
        calls = getattr(chain, "calls", None)
        if calls is None or calls.empty:
            return None
        px = float(price) if price else float(calls["strike"].median())
        idx = (calls["strike"] - px).abs().idxmin()
        iv = float(calls.loc[idx, "impliedVolatility"])
        return iv if 0.01 <= iv <= 5.0 else None
    except Exception:
        return None


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < 15:
        return None
    xs, ys = xs[-n:], ys[-n:]
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx <= 0 or dy <= 0:
        return None
    return num / (dx * dy)


def high_correlations(
    ticker: str,
    held_tickers: list[str],
    histories: dict,
    threshold: float = DEFAULT_CORR_THRESHOLD,
    window: int = DEFAULT_CORR_WINDOW,
) -> list[tuple[str, float]]:
    """Return `(held_ticker, corr)` pairs where 60d daily-return correlation >= threshold."""
    t_up = str(ticker or "").upper()
    base = _daily_returns(histories.get(t_up) or [])[-window:]
    if len(base) < 15:
        return []
    hits = []
    for h in dict.fromkeys(str(x or "").upper() for x in held_tickers if x):
        if not h or h == t_up:
            continue
        other = _daily_returns(histories.get(h) or [])[-window:]
        r = _pearson(base, other)
        if r is not None and r >= threshold:
            hits.append((h, round(r, 2)))
    return sorted(hits, key=lambda pair: -pair[1])


def _round_strike(val: float, step: float) -> float:
    return round(round(val / step) * step, 2)


def options_budget(memory: dict | None, default: float = 35.0) -> float:
    """Per-spread max risk cap (10% of agentic equity, floored at $25; Playbook §9a)."""
    if not isinstance(memory, dict):
        return default
    equity = None
    trader = memory.get("trader")
    if isinstance(trader, dict) and trader.get("equity") is not None:
        equity = trader.get("equity")
    if equity is None:
        runs = memory.get("runs")
        if isinstance(runs, list) and runs and isinstance(runs[-1], dict):
            equity = runs[-1].get("equity")
    if equity is None:
        acct = memory.get("account")
        if isinstance(acct, dict):
            equity = acct.get("equity")
    try:
        eq = float(equity)
        if eq > 0:
            return max(25.0, round(eq * 0.10, 2))
    except (TypeError, ValueError):
        pass
    return default


def spread_plan(
    ticker: str,
    price: float,
    regime: str,
    vol_info: dict | None = None,
    budget: float = 35.0,
) -> dict | None:
    """Defined-risk $0.50-$5 vertical spread blueprint (Playbook v54 §9a, pure offline math)."""
    if not ticker or not price or price <= 0:
        return None
    vol_info = vol_info or {}
    vreg = str(vol_info.get("regime") or "normal").lower()
    mreg = str(regime or "mixed").lower()
    direction = "bearish" if mreg == "down" else "bullish"

    step = 5.0 if price >= 200 else (2.5 if price >= 100 else (1.0 if price >= 35 else 0.5))
    width = step
    if price < 35:
        width = 0.5
    elif price < 80:
        width = 1.0
    elif budget >= 200 and price >= 100:
        width = 2.5 if step == 2.5 else 5.0
    else:
        width = step

    atm = _round_strike(price, step)
    if vreg == "expensive":
        structure = "bear call credit spread" if direction == "bearish" else "bull put credit spread"
        if direction == "bearish":
            short_k = atm
            long_k = round(short_k + width, 2)
        else:
            short_k = atm
            long_k = round(max(step, short_k - width), 2)
        est_risk = round(width * 100 * 0.65, 2)
    else:
        structure = "bear put debit spread" if direction == "bearish" else "bull call debit spread"
        if direction == "bearish":
            long_k = atm
            short_k = round(max(step, long_k - width), 2)
        else:
            long_k = atm
            short_k = round(long_k + width, 2)
        est_risk = round(width * 100 * 0.45, 2)

    actual_width = round(abs(short_k - long_k), 2)
    if actual_width <= 0:
        return None
    fits = est_risk <= float(budget or 0)
    tag = f"~${est_risk:.0f} risk" + ("" if fits else f" (exceeds ${budget:.0f} cap)")
    summary = (
        f"{ticker.upper()} {structure} {long_k:g}/{short_k:g} "
        f"(21-60d, {tag}, vol {vreg})"
    )
    return {
        "ticker": ticker.upper(),
        "direction": direction,
        "structure": structure,
        "long_strike": long_k,
        "short_strike": short_k,
        "width": actual_width,
        "est_max_risk": est_risk,
        "dte_window": "21-60d",
        "fits_budget": fits,
        "summary": summary,
    }

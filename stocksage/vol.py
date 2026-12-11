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

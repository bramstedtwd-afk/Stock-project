"""Local mirror of StockSage's four Robinhood market screens (Playbook §6a).

Runs over already-fetched/cached daily OHLCV DataFrames (zero Robinhood
dependency, pure offline-testable math):
  1. pullbacks : Close > 50-day SMA and 14-day RSI in [35, 50] (`pullback`)
  2. movers    : |1-day move| >= 4% and 30-day avg volume >= 2,000,000 (`momentum`)
  3. oversold  : 14-day RSI < 30 (`bounce`)
  4. leaders   : 21-day (~1mo) move >= +10% and 14-day RSI in [55, 75] (`breakout`)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

PULLBACK_RSI = (35.0, 50.0)
MOVER_ABS_RET = 0.04
MOVER_MIN_AVG_VOL = 2_000_000
OVERSOLD_RSI = 30.0
LEADER_1M_RET = 0.10
LEADER_RSI = (55.0, 75.0)
MIN_BARS = 50


def _rsi14(closes: list[float]) -> float | None:
    """14-day Wilder RSI from daily closes; None when insufficient bars."""
    if len(closes) < 15:
        return None
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [max(d, 0.0) for d in deltas[:14]]
    losses = [max(-d, 0.0) for d in deltas[:14]]
    avg_g = sum(gains) / 14.0
    avg_l = sum(losses) / 14.0
    for d in deltas[14:]:
        avg_g = (avg_g * 13.0 + max(d, 0.0)) / 14.0
        avg_l = (avg_l * 13.0 + max(-d, 0.0)) / 14.0
    if avg_l <= 0:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def _extract_series(df: Any) -> tuple[list[float], list[float]]:
    if df is None:
        return [], []
    try:
        if len(df) == 0:
            return [], []
        closes = [float(x) for x in df["Close"].dropna().tolist()]
        vols = [float(x) for x in df["Volume"].dropna().tolist()] if "Volume" in df else []
        return closes, vols
    except Exception:
        return [], []


def run_screens(
    frames: dict[str, Any],
    limit_per_screen: int = 8,
    now: datetime | None = None,
) -> dict:
    """Evaluate all 4 Playbook §6a screens over `{ticker: OHLCV DataFrame}`."""
    now = now or datetime.now(timezone.utc)
    pullbacks: list[dict] = []
    movers: list[dict] = []
    oversold: list[dict] = []
    leaders: list[dict] = []
    scanned = 0

    for raw_t, df in (frames or {}).items():
        t = str(raw_t or "").upper().strip()
        if not t or t.endswith("-USD"):
            continue
        closes, vols = _extract_series(df)
        if len(closes) < 22:
            continue
        scanned += 1
        px = closes[-1]
        prev = closes[-2]
        base_1m = closes[-22]
        if px <= 0 or prev <= 0 or base_1m <= 0:
            continue
        chg_1d = round(px / prev - 1.0, 4)
        chg_1m = round(px / base_1m - 1.0, 4)
        rsi = _rsi14(closes)
        if rsi is None:
            continue
        sma50 = sum(closes[-50:]) / 50.0 if len(closes) >= MIN_BARS else None
        above_50d = bool(sma50 is not None and px > sma50)
        avg_vol = round(sum(vols[-30:]) / len(vols[-30:])) if len(vols) >= 20 else None

        base = {
            "ticker": t,
            "price": round(px, 2),
            "change_1d": chg_1d,
            "change_1m": chg_1m,
            "rsi14": rsi,
            "above_50d": above_50d,
            "avg_vol_30d": avg_vol,
        }

        if above_50d and PULLBACK_RSI[0] <= rsi <= PULLBACK_RSI[1]:
            pullbacks.append({**base, "setup": "pullback"})
        if abs(chg_1d) >= MOVER_ABS_RET and (avg_vol is None or avg_vol >= MOVER_MIN_AVG_VOL):
            movers.append({**base, "setup": "momentum"})
        if rsi < OVERSOLD_RSI:
            oversold.append({**base, "setup": "bounce"})
        if chg_1m >= LEADER_1M_RET and LEADER_RSI[0] <= rsi <= LEADER_RSI[1]:
            leaders.append({**base, "setup": "breakout"})

    pullbacks.sort(key=lambda r: (r["rsi14"], -r["change_1m"]))
    movers.sort(key=lambda r: -abs(r["change_1d"]))
    oversold.sort(key=lambda r: r["rsi14"])
    leaders.sort(key=lambda r: (-r["change_1m"], r["rsi14"]))

    return {
        "as_of": now.isoformat(timespec="minutes"),
        "scanned": scanned,
        "screens": {
            "pullbacks": pullbacks[:limit_per_screen],
            "movers": movers[:limit_per_screen],
            "oversold": oversold[:limit_per_screen],
            "leaders": leaders[:limit_per_screen],
        },
        "how": "Local mirror of Playbook §6a screens (pullbacks, 4%+ movers, RSI<30 oversold, +10%/mo leaders).",
    }


def hit_tickers(packet: dict | None) -> list[str]:
    """Deduplicated tickers surfaced across all 4 screens."""
    out: list[str] = []
    seen: set[str] = set()
    for rows in ((packet or {}).get("screens") or {}).values():
        for r in rows or []:
            t = str(r.get("ticker") or "").upper()
            if t and t not in seen:
                seen.add(t)
                out.append(t)
    return out


def render_screens(packet: dict | None) -> str:
    packet = packet or {}
    sc = packet.get("screens") or {}
    lines = [
        f"STOCKSAGE LOCAL 4-SCREEN MIRROR ({packet.get('as_of', '?')}, {packet.get('scanned', 0)} scanned)",
        "=" * 68,
    ]
    labels = (
        ("pullbacks", "1. Pullbacks in uptrends (above 50d SMA, RSI 35-50)"),
        ("movers", "2. Big movers (|1d| >= 4%, avg vol >= 2M)"),
        ("oversold", "3. Oversold quality (RSI < 30)"),
        ("leaders", "4. Momentum leaders (+10%+ 1m, RSI 55-75)"),
    )
    for key, title in labels:
        lines += ["", title]
        rows = sc.get(key) or []
        if not rows:
            lines.append("  (none matched)")
            continue
        for r in rows:
            lines.append(
                f"  {r['ticker']:<6} ${r['price']:>8.2f}  1d {r['change_1d']:+.1%}  "
                f"1m {r['change_1m']:+.1%}  RSI {r['rsi14']:>4.1f}  [{r['setup']}]"
            )
    return "\n".join(lines).strip() + "\n"

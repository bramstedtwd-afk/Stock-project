"""Shadow Co-Trader: local decision-ready brief when the cloud trader is offline.

Builds a Playbook-v53 brief using local state (`watcher_memory.json`,
`watcher_brief.json`, `watcher_state.json`, `dossier.md`), live quotes,
and `confidence.for_trade` scoring — with optional Gemini synthesis.

Strictly read-only (zero Claude usage, zero Robinhood order execution).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CT = ZoneInfo("America/Chicago")
NEAR_STOP_PCT = 0.015
BRIEF_NAME = "shadow_brief.txt"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-helium:generateContent"


def _num(val) -> float | None:
    try:
        v = float(val)
        return v if v == v else None
    except (TypeError, ValueError):
        return None


def _price_info(ticker: str, quote, last_prices: dict) -> tuple[float | None, float | None]:
    if quote is not None:
        try:
            q = quote(ticker)
            if isinstance(q, dict) and q.get("price") is not None:
                return _num(q.get("price")), _num(q.get("day_change"))
        except Exception:
            pass
    return _num(last_prices.get(ticker.upper())), None


def _holding_status(price: float | None, entry: float | None, stop: float | None, target: float | None) -> str:
    if price is None:
        return "UNKNOWN"
    if stop is not None and price <= stop:
        return "STOP TOUCHED"
    if target is not None and target != float("inf") and price >= target:
        return "TARGET REACHED"
    if stop is not None and price > 0 and (price - stop) / price <= NEAR_STOP_PCT:
        return "NEAR STOP"
    if entry is not None and target is not None and target > entry and target != float("inf"):
        if price >= entry + 0.5 * (target - entry):
            return "HALFWAY"
    return "HOLD"


def _extract_catalysts(dossier: str) -> list[str]:
    out = []
    in_cat = False
    for raw in (dossier or "").splitlines():
        line = raw.strip()
        if line.startswith("## 3."):
            in_cat = True
            continue
        if in_cat and line.startswith("## "):
            break
        if in_cat and line.startswith("- ") and not line.startswith("- *("):
            out.append(line[2:].strip())
    return out[:6]


def _gemini_summary(report: dict, poster=None) -> str:
    """Optional concise Gemini Helium co-trader synthesis. Uses x-goog-api-key header; never fatal."""
    from . import gemini

    key = gemini.api_key()
    if not key and poster is None:
        return ""
    compact = {
        "regime": report.get("regime"),
        "spy": report.get("spy"),
        "trader_offline": report.get("trader_offline"),
        "holdings": [
            {k: h.get(k) for k in ("ticker", "price", "stop", "pct_from_stop", "vs_spy", "status")}
            for h in report.get("holdings") or []
        ],
        "candidates": [
            {k: c.get(k) for k in ("ticker", "level", "score", "price", "stop", "target")}
            for c in (report.get("candidates") or [])[:4]
        ],
        "trend_leaders": (report.get("trend_leaders") or [])[:4],
        "calendar": (report.get("calendar") or [])[:3],
    }
    prompt = (
        "You are StockSage's backup co-trader while the cloud trader is offline. "
        "In 3-5 plain-English bullet points (max 90 words total), summarize what the owner "
        "should watch or manually act on in Robinhood today based strictly on this JSON. "
        "Do not invent prices or numbers not in the JSON. Never include dollar balances or account numbers.\n\n"
        + json.dumps(compact)
    )
    try:
        if poster is not None:
            return str(poster(prompt) or "").strip()
        url = gemini.endpoint() if os.environ.get(gemini.MODEL_VAR, "").strip() else GEMINI_URL
        return gemini.generate(
            prompt,
            max_tokens=300,
            temperature=0.2,
            thinking_budget=0,
            timeout=20,
            url=url,
            key=key,
        )
    except Exception:
        return ""


def build_shadow_report(
    memory: dict | None,
    brief: dict | None,
    state: dict | None = None,
    dossier: str = "",
    quote=None,
    now: datetime | None = None,
    use_gemini: bool = False,
    poster=None,
) -> dict:
    """Assemble holdings stop-watch, Playbook-v53 scored candidates, and catalysts."""
    from . import confidence, vol, watcher

    memory = memory or {}
    brief = brief or {}
    state = state or {}
    now = now or datetime.now(timezone.utc)
    last_prices = state.get("last_price") or {}

    is_offline, offline_why = watcher.trader_offline(now, memory, state)
    spy_price, spy_chg = _price_info("SPY", quote, last_prices)

    held = watcher.holdings(memory)
    held_rows = []
    for h in held:
        t = h["ticker"]
        price, day_chg = _price_info(t, quote, last_prices)
        entry = _num(h.get("entry"))
        stop = _num(h.get("stop"))
        target = _num(h.get("target"))
        if target == float("inf"):
            target = None
        pct_stop = round((price - stop) / price, 4) if (price and stop) else None
        pct_target = round((target - price) / price, 4) if (price and target) else None
        vs_spy = round(day_chg - spy_chg, 4) if (day_chg is not None and spy_chg is not None) else None
        status = _holding_status(price, entry, stop, target)
        shares_val = _num(h.get("shares")) or (round(_num(h.get("dollars")) / entry, 4) if (_num(h.get("dollars")) and entry) else 0.0)
        shares_mode = "whole" if shares_val >= 1.0 else "fractional"
        held_rows.append({
            "ticker": t,
            "price": price,
            "entry": entry,
            "stop": stop,
            "target": target,
            "pct_from_stop": pct_stop,
            "pct_from_target": pct_target,
            "day_change": day_chg,
            "vs_spy": vs_spy,
            "status": status,
            "shares_mode": shares_mode,
            "play": h.get("play"),
            "setup": h.get("setup"),
        })

    priority_rank = {"STOP TOUCHED": 0, "TARGET REACHED": 1, "NEAR STOP": 2, "HALFWAY": 3, "HOLD": 4, "UNKNOWN": 5}
    held_rows.sort(key=lambda r: (priority_rank.get(r["status"], 9), r["pct_from_stop"] if r["pct_from_stop"] is not None else 9.0))

    held_tickers = {r["ticker"].upper() for r in held_rows}
    seen_cands = set()
    cands = []
    level_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "NO": 3, "PARK": 4}
    for grp in ("focus", "candidates"):
        for item in brief.get(grp) or []:
            t = str(item.get("ticker") or "").upper()
            if not t or t in held_tickers or t in seen_cands or item.get("earnings_blackout"):
                continue
            verdict = str(item.get("verdict") or "").upper()
            if "BUY" not in verdict:
                continue
            seen_cands.add(t)
            scored = confidence.for_trade(t, "brain", side="buy", brief=brief, memory=memory, now=now)
            reasons = scored.get("reasons") or []
            cands.append({
                "ticker": t,
                "level": scored.get("level", "NO"),
                "score": scored.get("score", 0),
                "price": _num(item.get("price")),
                "stop": _num(item.get("stop")),
                "target": _num(item.get("target")),
                "reason": reasons[0].strip() if reasons else verdict,
            })
    cands.sort(key=lambda c: (level_rank.get(c["level"], 9), -(c["score"] or 0)))

    cal = [
        {
            "et": e.get("et") or "",
            "title": e.get("title") or "",
            "forecast": e.get("forecast") or "",
            "previous": e.get("previous") or "",
        }
        for e in ((brief.get("live") or {}).get("calendar") or [])
        if isinstance(e, dict) and str(e.get("impact") or "").lower() == "high"
    ]

    regime = (((brief.get("market") or {}).get("regime") or {}).get("label")
              or memory.get("regime_now") or "unknown")
    if str(regime).lower() == "down":
        cash_park = "Regime is DOWN: do NOT park idle cash in SPY — use SGOV (3+ days, >= $50) or hold settled cash."
    else:
        cash_park = f"Regime is {regime}: idle cash may park in SPY (up to 2/3 settled) or wait for HIGH/MEDIUM setups."

    vol_map = brief.get("vol") or {}
    raw_screens = (brief.get("screens") or {}).get("screens") or {}
    budget = vol.options_budget(memory)
    spread_pool: list[tuple[str, float]] = []
    seen_sp: set[str] = set()
    for cand in cands:
        t = str(cand.get("ticker") or "").upper()
        px = cand.get("price")
        if t and px and t not in seen_sp:
            seen_sp.add(t)
            spread_pool.append((t, float(px)))
    for rows in raw_screens.values():
        for r in rows or []:
            t = str(r.get("ticker") or "").upper()
            px = r.get("price")
            if t and px and t not in seen_sp:
                seen_sp.add(t)
                spread_pool.append((t, float(px)))
    spread_ideas = []
    for t, px in spread_pool:
        sp = vol.spread_plan(t, px, str(regime), vol_map.get(t), budget=budget)
        if sp:
            spread_ideas.append(sp)
    spread_ideas.sort(key=lambda sp: (not sp["fits_budget"], sp["est_max_risk"]))
    if not spread_ideas and spy_price:
        sp = vol.spread_plan("SPY", spy_price, str(regime), vol_map.get("SPY"), budget=budget)
        if sp:
            spread_ideas.append(sp)

    screens_summary = {
        k: [f"{r['ticker']} (RSI {r.get('rsi14', '?')})" for r in (rows or [])[:4]]
        for k, rows in raw_screens.items()
        if rows
    }

    market = brief.get("market") or {}
    raw_leaders = brief.get("trend_leaders")
    if not raw_leaders and isinstance(market, dict):
        raw_leaders = market.get("trend_leaders")
    trend_leaders: list[str] = []
    for item in raw_leaders or []:
        if isinstance(item, dict):
            sym = str(item.get("ticker") or "").upper()
            m3 = _num(item.get("m3"))
            if sym:
                trend_leaders.append(f"{sym} ({m3:+.1%})" if m3 is not None else sym)
        elif item:
            trend_leaders.append(str(item))
    if not trend_leaders:
        macro_trend = brief.get("macro_trend") or (market.get("macro_trend") if isinstance(market, dict) else None) or {}
        if isinstance(macro_trend, dict):
            scored_trends = []
            for sym, info in macro_trend.items():
                if not isinstance(info, dict):
                    continue
                m3 = _num(info.get("m3"))
                vs200 = _num(info.get("vs_200d"))
                above = bool(info.get("above_200d")) or (vs200 is not None and vs200 > 0)
                if above and m3 is not None and m3 > 0:
                    scored_trends.append((m3, sym))
            scored_trends.sort(reverse=True)
            trend_leaders = [f"{sym} ({m3:+.1%})" for m3, sym in scored_trends[:4]]

    report = {
        "as_of": now.isoformat(timespec="minutes"),
        "regime": regime,
        "cash_park_guidance": cash_park,
        "spy": {"price": spy_price, "day_change": spy_chg},
        "trader_offline": is_offline,
        "offline_why": offline_why,
        "holdings": held_rows,
        "candidates": cands[:6],
        "screens": screens_summary,
        "trend_leaders": trend_leaders[:4],
        "spread_ideas": spread_ideas[:3],
        "calendar": cal[:4],
        "catalysts": _extract_catalysts(dossier),
        "ai_note": "",
    }
    if use_gemini:
        report["ai_note"] = _gemini_summary(report, poster=poster)
    return report


def render_shadow_brief(report: dict) -> str:
    """Render a plain-English, phone-friendly shadow co-trader brief."""
    from . import watcher

    now = watcher._when(report.get("as_of")) or datetime.now(timezone.utc)
    et_s = now.astimezone(ET).strftime("%a %b %d, %I:%M %p ET")
    ct_s = now.astimezone(CT).strftime("%I:%M %p CT")
    spy = report.get("spy") or {}
    spy_p = f"{spy['price']:.2f}" if spy.get("price") is not None else "?"
    spy_c = f" ({spy['day_change']:+.1%})" if spy.get("day_change") is not None else ""
    trader_s = f"OFFLINE ({report['offline_why']})" if report.get("trader_offline") else "online"

    lines = [
        f"SHADOW CO-TRADER BRIEF — {et_s} ({ct_s})",
        "=" * 64,
        f"Regime: {report.get('regime', 'unknown')}  |  SPY: {spy_p}{spy_c}  |  Cloud trader: {trader_s}",
        f"Cash park (v55): {report.get('cash_park_guidance', '')}",
        "",
        "ACTION NOW / STOP WATCH",
    ]
    holdings = report.get("holdings") or []
    if not holdings:
        lines.append("  No open holdings in trade memory.")
    for h in holdings:
        p = f"{h['price']:.2f}" if h.get("price") is not None else "?"
        stop = f"{h['stop']:.2f}" if h.get("stop") is not None else "NONE"
        target = f"{h['target']:.2f}" if h.get("target") is not None else "none"
        s_dist = f" ({h['pct_from_stop']:+.1%} buffer)" if h.get("pct_from_stop") is not None else ""
        t_dist = f" ({h['pct_from_target']:+.1%} to target)" if h.get("pct_from_target") is not None else ""
        vs = f", vs SPY {h['vs_spy']:+.1%}" if h.get("vs_spy") is not None else ""
        mode_tag = "WHOLE — resting stop eligible" if h.get("shares_mode") == "whole" else "FRACTIONAL — watcher stop only"
        lines.append(
            f"  [{h['status']}] {h['ticker']}: now {p} | stop {stop}{s_dist} | target {target}{t_dist}{vs} [{mode_tag}]"
        )

    lines += ["", "TOP CANDIDATES (PLAYBOOK v55 CONFIDENCE)"]
    cands = report.get("candidates") or []
    if not cands:
        lines.append("  No clean BUY candidates passed blackout & confidence checks.")
    for c in cands:
        p = f"{c['price']:.2f}" if c.get("price") is not None else "?"
        st = f"{c['stop']:.2f}" if c.get("stop") is not None else "?"
        tg = f"{c['target']:.2f}" if c.get("target") is not None else "?"
        lines.append(
            f"  {c['ticker']} [{c['level']} {c['score']:+d}] @ {p} (stop {st}, target {tg}) — {c['reason'][:95]}"
        )

    screens_map = report.get("screens") or {}
    if screens_map:
        lines += ["", "LOCAL 4-SCREEN HITS"]
        for k, hits in screens_map.items():
            lines.append(f"  {k}: {', '.join(hits)}")

    spreads = report.get("spread_ideas") or []
    if spreads:
        lines += ["", "DEFINED-RISK SPREAD IDEAS (PLAYBOOK §9a)"]
        for sp in spreads:
            lines.append(f"  {sp['summary']}")

    lines += ["", "MACRO & CATALYSTS"]
    cal = report.get("calendar") or []
    cats = report.get("catalysts") or []
    if not cal and not cats:
        lines.append("  None queued in brief/dossier.")
    for e in cal:
        lines.append(f"  CALENDAR: {e['et']} {e['title']} (fcst {e['forecast'] or 'n/a'}, prev {e['previous'] or 'n/a'})")
    for cat in cats:
        lines.append(f"  CATALYST: {cat[:110]}")

    leaders = report.get("trend_leaders") or []
    if leaders:
        lines += ["", "MULTI-ASSET TREND LEADERS (v55)", "  " + ", ".join(str(x) for x in leaders)]

    if report.get("ai_note"):
        lines += ["", "GEMINI HELIUM CO-TRADER NOTE", "  " + report["ai_note"].replace("\n", "\n  ")]

    lines += [
        "",
        "Shadow brief only — StockSage never places trades. Place any action in Robinhood (agentic account).",
    ]
    return "\n".join(lines).strip() + "\n"


def push_summary(report: dict, push=None) -> bool:
    """Send a privacy-safe ntfy push summarizing urgent stops/targets (no dollars or account ids)."""
    from . import notify

    topic = notify.topic_from_env()
    if not topic:
        return False
    holdings = report.get("holdings") or []
    urgent = [h for h in holdings if h.get("status") in ("STOP TOUCHED", "NEAR STOP", "TARGET REACHED")]
    cands = [c for c in report.get("candidates") or [] if c.get("level") in ("HIGH", "MEDIUM")]
    if urgent:
        head = "; ".join(f"{h['ticker']} {h['status']}" for h in urgent[:4])
        title = "StockSage Shadow: action watch"
        body = f"Holdings needing eyes: {head}. Open StockSage phone page or Robinhood."
    elif report.get("trader_offline"):
        title = "StockSage Shadow: hourly check"
        c_s = ", ".join(f"{c['ticker']} [{c['level']}]" for c in cands[:3]) or "none above LOW"
        body = (f"Cloud trader offline; {len(holdings)} holding(s) clear of stops. "
                f"Top setups: {c_s}. Check phone page for levels.")
    else:
        return False
    try:
        (push or notify._post)(
            notify.NTFY_URL.format(topic=topic),
            body.encode("utf-8"),
            {"Title": title, "Priority": "high" if urgent else "default", "Tags": "warning" if urgent else "chart_with_upwards_trend"},
        )
        return True
    except Exception:
        return False


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run_shadow(notify_phone: bool = False, use_gemini: bool = True, as_json: bool = False) -> dict:
    """Load local state, build shadow brief, write `~/.stocksage/shadow_brief.txt`, and print."""
    from . import watcher
    from .journal import state_dir

    sdir = state_dir()
    memory = _load_json(sdir / "watcher_memory.json") or _load_json(sdir / "trade_memory.json")
    brief = _load_json(sdir / "watcher_brief.json")
    state = _load_json(sdir / "watcher_state.json")
    try:
        dossier = (sdir / "dossier.md").read_text(encoding="utf-8")
    except OSError:
        dossier = ""

    report = build_shadow_report(
        memory=memory,
        brief=brief,
        state=state,
        dossier=dossier,
        quote=watcher.yahoo_quote,
        use_gemini=use_gemini,
    )
    rendered = render_shadow_brief(report)
    try:
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / BRIEF_NAME).write_text(rendered, encoding="utf-8")
    except OSError:
        pass
    if notify_phone:
        push_summary(report)
    print(json.dumps(report, indent=2) if as_json else rendered)
    return report

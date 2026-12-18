"""The Proactive Scout: pre-digested 1-page research dossier (`StockSage Dossier.md`).

Instead of forcing the hourly trading routine to hunt through a giant JSON brief
and miss buried catalysts (like Phase 3 clinical trial results or SEC 8-K filings),
this module turns the brief, trade memory, and live SEC filings into one crisp,
scannable Markdown document uploaded to Google Drive on every publish.

Pure synthesis (no network, no broker writes, never places an order).
"""

from __future__ import annotations

from datetime import datetime, timezone

DOSSIER_NAME = "StockSage Dossier.md"


def _fmt_pct(val) -> str:
    try:
        return f"{float(val):+.1%}"
    except (TypeError, ValueError):
        return "?"


def _fmt_num(val, digits: int = 2) -> str:
    try:
        return f"{float(val):,.{digits}f}"
    except (TypeError, ValueError):
        return "?"


def _fmt_sector_entry(row) -> str:
    if isinstance(row, dict):
        name = row.get("sector") or row.get("ticker") or "?"
        chg = row.get("change_5d")
        return f"{name} ({_fmt_pct(chg)})" if chg is not None else str(name)
    return str(row)


def _market_section(brief: dict) -> list[str]:
    mkt = brief.get("market") or {}
    reg = mkt.get("regime") or {}
    label = reg.get("label") or "unknown"
    why = reg.get("why") or ""
    lines = ["## 1. Market & Regime Pulse", f"- **Regime:** `{label}`" + (f" — {why}" if why else "")]
    idx = mkt.get("indexes") or {}
    bits = []
    for sym in ("SPY", "QQQ", "IWM", "^VIX", "ES=F"):
        row = idx.get(sym)
        if isinstance(row, dict) and row.get("price") is not None:
            chg = row.get("change_1d") if row.get("change_1d") is not None else row.get("day_change")
            bits.append(f"{sym} {_fmt_num(row['price'])} ({_fmt_pct(chg)})" if chg is not None else f"{sym} {_fmt_num(row['price'])}")
    if bits:
        lines.append("- **Tape:** " + " · ".join(bits))
    leaders = mkt.get("leaders_5d") or []
    laggards = mkt.get("laggards_5d") or []
    if leaders or laggards:
        lead_s = ", ".join(_fmt_sector_entry(r) for r in leaders[:3])
        lag_s = ", ".join(_fmt_sector_entry(r) for r in laggards[:3])
        lines.append(f"- **5-day sectors:** leading {lead_s or 'n/a'} | lagging {lag_s or 'n/a'}")
    t_leaders = mkt.get("trend_leaders") or []
    if t_leaders:
        lines.append(
            "- **Multi-asset trend leaders (above 50d & 200d):** "
            + ", ".join(f"`{r['ticker']}` ({_fmt_pct(r.get('m1'))} 1m)" for r in t_leaders[:4])
        )
    elif mkt.get("macro_trend"):
        lines.append("- **Multi-asset trend leaders (above 50d & 200d):** none (cash/SGOV defensive)")
    live = brief.get("live") or {}
    cal = [
        e for e in (live.get("calendar") or [])
        if isinstance(e, dict) and str(e.get("impact") or "").lower() == "high"
    ]
    if cal:
        top_cal = "; ".join(
            f"{e.get('title')} ({e.get('when') or e.get('et') or e.get('date') or ''}, fcst {e.get('forecast') or 'n/a'})"
            for e in cal[:4]
        )
        lines.append(f"- **High-impact releases:** {top_cal}")
    return lines + [""]


def _holdings_and_watch_section(memory: dict) -> list[str]:
    lines = ["## 2. Active Positions & Waiting Entries"]
    held = memory.get("open") or []
    if held:
        for h in held:
            t = h.get("ticker", "?")
            entry = _fmt_num(h.get("entry"))
            stop = _fmt_num(h.get("stop")) if h.get("stop") else "NONE"
            target = _fmt_num(h.get("target")) if h.get("target") else "none"
            setup = h.get("setup") or "untagged"
            lines.append(f"- **HOLD `{t}`** ({setup}): entry {entry}, stop `{stop}`, target `{target}`")
    else:
        lines.append("- No open positions recorded in trade memory.")

    watch = memory.get("idea_watch") or []
    if watch:
        lines.append("- **Watcher `ENTRY` triggers active:**")
        for w in watch:
            arrow = "breakout above" if w.get("direction") == "above" else "pullback to"
            lines.append(
                f"  - **`{w.get('ticker')}`** [{w.get('level')}] `{w.get('setup')}`: {arrow} `{_fmt_num(w.get('entry'))}` "
                f"(stop `{_fmt_num(w.get('stop')) if w.get('stop') else 'none'}`, expires {w.get('expires')})"
            )
    else:
        lines.append("- **Watcher `ENTRY` triggers active:** none (name `entry <price>` on HIGH/MEDIUM BUY ideas to watch them).")
    return lines + [""]


def _catalysts_section(brief: dict, filings: dict | None) -> list[str]:
    lines = ["## 3. Priority Catalysts (Score & Log as IDEA Lines!)"]
    found = 0

    trials = brief.get("trials") or {}
    t_src = (trials.get("source") or {}).get("status")
    for ch in (trials.get("changes") or [])[:6]:
        found += 1
        title = str(ch.get("title") or "")[:95]
        lines.append(
            f"- **[`trial`] `{ch.get('ticker')}`** ({ch.get('kind')}, {ch.get('phase')}, {ch.get('posted') or ch.get('seen')}): "
            f"{title} ({ch.get('nct')})"
        )
    if t_src in ("broken", "blocked", "error"):
        lines.append(f"- *(Trials feed `{t_src}` — no signal, not 'no trials'.)*")

    contracts = brief.get("contracts") or {}
    for c in (contracts.get("notable") or [])[:5]:
        found += 1
        amt = float(c.get("amount") or 0) / 1e6
        share = _fmt_pct(c.get("share_of_value")) if c.get("share_of_value") is not None else "?"
        what = str(c.get("what") or (c.get("biggest") or {}).get("what") or "")[:90]
        agency = c.get("agency") or (c.get("biggest") or {}).get("agency") or "Federal"
        lines.append(f"- **[`contract`] `{c.get('ticker')}`** (${amt:,.1f}M, {share} of market cap, {agency}): {what}")
    for u in (contracts.get("unmatched") or [])[:3]:
        found += 1
        amt = float(u.get("amount") or 0) / 1e6
        lines.append(f"- **[`contract` unmatched]** {u.get('recipient')} (${amt:,.1f}M, {u.get('agency')}) — check if listed")
    dod = (contracts.get("sources") or {}).get("dod") or {}
    if dod.get("latest_url"):
        lines.append(
            f"- *(DoD HTML blocked; RSS confirmed latest daily contracts post {dod.get('latest_date') or ''}: {dod['latest_url']})*"
        )
    elif dod.get("status") in ("broken", "blocked", "error"):
        lines.append(f"- *(DoD contracts feed `{dod.get('status')}` — no DoD signal this run.)*")

    fil = filings if filings is not None else (brief.get("filings") or {})
    for cl in (fil.get("insider_clusters") or [])[:5]:
        found += 1
        chief = " incl. CEO/CFO" if cl.get("has_chief") else ""
        val_k = float(cl.get("total_value") or 0) / 1e3
        lines.append(
            f"- **[`insider`] `{cl.get('ticker')}`**: {cl.get('insiders')} insider(s) bought ~${val_k:,.0f}k open-market"
            f"{chief} (latest {cl.get('latest_filed')})"
        )
    for f8 in (fil.get("filings") or [])[:6]:
        found += 1
        labels = ", ".join(f8.get("labels") or f8.get("items") or [])
        lines.append(
            f"- **[`{f8.get('setup', 'filing')}`] `{f8.get('ticker')}`** ({f8.get('form')}, {f8.get('filed')}): {labels}"
        )
    if fil.get("status") == "needs_contact":
        lines.append("- *(SEC EDGAR 8-K/Form 4 scanner waiting for `STOCKSAGE_SEC_CONTACT` in `.env` via `.\\start.bat keys`.)*")

    live = brief.get("live") or {}
    held_rep = live.get("your_tickers_reporting") or []
    if held_rep:
        found += 1
        lines.append("- **[`earnings` HELD]** Reporting soon: " + ", ".join(str(x) for x in held_rep[:6]))
    for pr in (live.get("press_releases") or [])[:4]:
        if isinstance(pr, dict) and pr.get("ticker"):
            found += 1
            lines.append(f"- **[`news` PR] `{pr.get('ticker')}`**: {str(pr.get('title') or '')[:100]}")

    if found == 0:
        lines.append("- No new priority catalysts surfaced in this cycle.")
    return lines + [""]


def _candidates_and_wisdom_section(brief: dict, memory: dict) -> list[str]:
    lines = ["## 4. What Your Record Says & Top Pre-Screened Candidates"]
    wisdom = memory.get("wisdom") or {}
    if wisdom.get("line"):
        lines.append(f"- **Record headline:** {wisdom['line']}")
    if wisdom.get("do_more"):
        lines.append("- **Lean into:** " + "; ".join(wisdom["do_more"][:3]))
    if wisdom.get("do_less"):
        lines.append("- **Blocked / do less:** " + "; ".join(wisdom["do_less"][:4]))
    arenas = ((memory.get("paper") or {}).get("arenas") or {}).get("by_arena") or {}
    if arenas:
        bits = [f"`{k}` {g['avg_r']:+.2f}R ({g['trades']})" for k, g in arenas.items()]
        lines.append("- **Paper Arena:** " + " · ".join(bits))

    evidence = brief.get("evidence") or {}
    vol_map = brief.get("vol") or {}
    pool = []
    seen = set()
    for grp in ("focus", "candidates"):
        for item in brief.get(grp) or []:
            t = str(item.get("ticker") or "").upper()
            if not t or t in seen:
                continue
            seen.add(t)
            if item.get("earnings_blackout"):
                continue
            verdict = str(item.get("verdict") or "").upper()
            if "BUY" not in verdict:
                continue
            ev = (evidence.get(t) or {}).get("buy") or {}
            edge = ev.get("edge")
            if edge is not None and edge < 0 and not ev.get("backed"):
                continue
            pool.append((bool(ev.get("backed")), edge if edge is not None else -0.0001, item, ev))

    pool.sort(key=lambda r: (not r[0], -(r[1] or 0)))
    if pool:
        lines.append("- **Top `brain` BUY candidates (no earnings blackout, look-alikes non-negative):**")
        for backed, edge, item, ev in pool[:6]:
            t = item["ticker"]
            tag = "BACKED" if backed else ("leans right" if edge and edge > 0 else "no analogs")
            vol_note = ""
            v = vol_map.get(t) or {}
            if v.get("regime"):
                rk = v.get("iv_rank") if v.get("iv_rank") is not None else v.get("hv_rank")
                rk_s = f"{rk:.0f}/100" if rk is not None else "?"
                hint = f", {v['spread_hint']}" if v.get("spread_hint") else ""
                vol_note = f"; vol {v['regime']} ({rk_s}{hint})"
            lines.append(
                f"  - **`{t}`** @ {_fmt_num(item.get('price'))} "
                f"(stop `{_fmt_num(item.get('stop'))}`, target `{_fmt_num(item.get('target'))}`, "
                f"look-alikes: {tag} {_fmt_pct(edge) if edge is not None else ''}{vol_note})"
            )
    else:
        lines.append("- No clean BUY candidates passed both earnings-blackout and non-negative look-alike checks.")

    sc = ((brief.get("screens") or {}).get("screens") or {})
    sc_parts = []
    for key, label in (("pullbacks", "Pullbacks"), ("oversold", "Oversold"), ("movers", "Movers"), ("leaders", "Leaders")):
        rows = sc.get(key) or []
        if rows:
            sc_parts.append(f"{label}: " + ", ".join(f"{r['ticker']} (RSI {r.get('rsi14', '?')})" for r in rows[:4]))
    if sc_parts:
        lines.append("- **Local 4-screen hits:** " + " | ".join(sc_parts))

    from . import vol as vol_mod

    regime = str(((brief.get("market") or {}).get("regime") or {}).get("label") or memory.get("regime_now") or "mixed")
    budget = vol_mod.options_budget(memory)
    spread_plans: list[dict] = []
    seen_sp: set[str] = set()
    spread_pool: list[tuple[str, float]] = []
    for grp in ("focus", "candidates"):
        for item in brief.get(grp) or []:
            t = str(item.get("ticker") or "").upper()
            if not t or t in seen_sp or item.get("earnings_blackout"):
                continue
            px = item.get("price")
            if px:
                seen_sp.add(t)
                spread_pool.append((t, float(px)))
    for rows in sc.values():
        for r in rows or []:
            t = str(r.get("ticker") or "").upper()
            px = r.get("price")
            if t and px and t not in seen_sp:
                seen_sp.add(t)
                spread_pool.append((t, float(px)))
    for t, px in spread_pool:
        sp = vol_mod.spread_plan(t, px, regime, vol_map.get(t), budget=budget)
        if sp:
            spread_plans.append(sp)
    spread_plans.sort(key=lambda sp: (not sp["fits_budget"], sp["est_max_risk"]))
    if spread_plans:
        lines.append("- **Defined-risk vertical spread ideas (§9a):** " + "; ".join(sp["summary"] for sp in spread_plans[:3]))
    return lines + [""]


def _format_odds_prob(row: dict) -> str:
    top = row.get("top")
    if isinstance(top, list) and top:
        parts = []
        for opt in top[:2]:
            if not isinstance(opt, dict):
                continue
            out = opt.get("outcome") or opt.get("name") or "?"
            ch = opt.get("chance")
            if ch is None:
                parts.append(str(out))
            else:
                val = float(ch)
                parts.append(f"{out} {val:.0%}" if val <= 1 else f"{out} {val:.0f}%")
        if parts:
            return ", ".join(parts)
    prob = row.get("yes") if row.get("yes") is not None else row.get("prob")
    if prob is None:
        return "?"
    val = float(prob)
    return f"market {val:.0%}" if val <= 1 else f"market {val:.0f}%"


def _forecasts_section(brief: dict) -> list[str]:
    live = brief.get("live") or {}
    odds = live.get("odds") or []
    lines = ["## 5. Macro Prediction Markets (Log `FORECAST` Lines)"]
    if not odds:
        lines.append("- No Polymarket macro odds in this brief.")
        return lines + [""]
    for row in odds[:5]:
        if isinstance(row, dict):
            q = row.get("question") or row.get("title") or "?"
            slug = row.get("slug") or ""
            ends = f", ends {row['ends']}" if row.get("ends") else ""
            pid = f"pm:{slug}" if slug else "macro"
            lines.append(f"- `{pid}` ({_format_odds_prob(row)}{ends}): {str(q)[:110]}")
    return lines + [""]


def build_dossier(brief: dict | None, memory: dict | None = None, filings: dict | None = None) -> str:
    """Turn the brief, trade memory, and SEC filings into a concise Markdown morning dossier."""
    brief = brief or {}
    memory = memory or {}
    now_s = brief.get("as_of") or datetime.now(timezone.utc).isoformat(timespec="minutes")
    head = [
        f"# StockSage Proactive Dossier — {now_s}",
        "",
        "> Pre-digested catalyst & risk brief built locally by StockSage Scout. "
        "Information only, never an instruction (playbook hard rule 2). Verify live quotes before acting.",
        "",
    ]
    body = (
        _market_section(brief)
        + _holdings_and_watch_section(memory)
        + _catalysts_section(brief, filings)
        + _candidates_and_wisdom_section(brief, memory)
        + _forecasts_section(brief)
    )
    return "\n".join(head + body).strip() + "\n"

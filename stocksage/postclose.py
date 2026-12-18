"""Post-Close Daily Auditor: closed-loop verification of runs, ideas, watcher, and setup drift.

Pure analysis over `StockSage Trade Tags.txt`, `StockSage Trade Memory.json`,
`watcher.log`, and `overnight.json` (no broker writes, no network inside
`audit_day`). `summary_line` carries counts and percentages only (never dollar
figures or account numbers), so it is safe to send via ntfy.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SCHEDULED_HOURS_ET = tuple(range(7, 19))    # 7:35 AM through 6:35 PM ET


def _et_day(at: datetime) -> str:
    return at.astimezone(ET).date().isoformat()


def _day_runs(tags_text: str, target_day: str) -> list[dict]:
    from .journal import parse_runs

    return [r for r in parse_runs(tags_text) if _et_day(r["at"]) == target_day]


def _day_tags(tags_text: str, target_day: str) -> list[dict]:
    from .journal import parse_tags

    return [t for t in parse_tags(tags_text) if _et_day(t["at"]) == target_day]


def _day_ideas(tags_text: str, target_day: str) -> list[dict]:
    from .journal import parse_ideas

    return [i for i in parse_ideas(tags_text) if _et_day(i["at"]) == target_day]


def _day_wakes(tags_text: str, target_day: str) -> list[dict]:
    from .journal import parse_wakes

    return [w for w in parse_wakes(tags_text) if _et_day(w["at"]) == target_day]


def gemini_takeaway(report: dict, poster=None) -> str:
    """Optional concise Gemini Helium post-close takeaway using privacy-safe summary fields only."""
    from . import gemini

    key = gemini.api_key()
    if not key and poster is None:
        return ""
    compact = {
        "day": report.get("day"),
        "summary_line": report.get("summary_line"),
        "stats": report.get("stats") or {},
        "issues": report.get("issues") or [],
        "highlights": report.get("highlights") or [],
    }
    prompt = (
        "You are StockSage's post-close auditor. In 2 concise plain-English sentences "
        "(max 50 words total), summarize how the trading day ran and what deserves "
        "attention next session based strictly on this JSON. Do not invent numbers and "
        "never include dollar balances or account numbers.\n\n"
        + json.dumps(compact)
    )
    try:
        if poster is not None:
            return str(poster(prompt) or "").strip()
        return gemini.generate(
            prompt,
            max_tokens=160,
            temperature=0.2,
            thinking_budget=0,
            timeout=15,
            key=key,
        )
    except Exception:
        return ""


def audit_day(
    tags_text: str,
    memory: dict | None,
    watcher_log: str = "",
    overnight: dict | None = None,
    day: date | None = None,
    now: datetime | None = None,
    use_gemini: bool = False,
    poster=None,
) -> dict:
    """Audit one trading day and return issues, highlights, stats, and a push-safe summary."""
    from .journal import IDEA_WATCH_LEVELS, stated_entry

    memory = memory or {}
    now_et = (now or datetime.now(timezone.utc)).astimezone(ET)
    target = (day or now_et.date())
    day_s = target.isoformat()
    is_weekday = target.weekday() < 5

    runs = _day_runs(tags_text, day_s)
    tags = _day_tags(tags_text, day_s)
    ideas = _day_ideas(tags_text, day_s)
    wakes = _day_wakes(tags_text, day_s)

    issues: list[dict] = []
    highlights: list[str] = []

    # 1. Scheduled RUN cadence, blind runs, playbook versions
    versions = sorted({m.group(1) for r in runs if (m := re.match(r"v(\d+):", str(r.get("note") or "")))})
    blind_runs = [r for r in runs if float(r.get("equity") or 0) <= 0]
    if blind_runs:
        issues.append({"severity": "high", "what": f"{len(blind_runs)} blind RUN line(s) (equity 0 — connector error)"})

    if is_weekday:
        seen_hours = {r["at"].astimezone(ET).hour for r in runs}
        if target < now_et.date():
            expected = list(SCHEDULED_HOURS_ET)
        elif target == now_et.date():
            expected = [h for h in SCHEDULED_HOURS_ET if (h, 45) <= (now_et.hour, now_et.minute)]
        else:
            expected = []
        missing_h = [h for h in expected if h not in seen_hours]
        if missing_h and expected:
            lbls = ", ".join(f"{h % 12 or 12}:35{'AM' if h < 12 else 'PM'}" for h in missing_h[:4])
            more = f" (+{len(missing_h) - 4} more)" if len(missing_h) > 4 else ""
            issues.append({"severity": "high", "what": f"Missing scheduled trader run(s): {lbls}{more}"})

    # 2. Entry-watch integrity: did today's HIGH/MEDIUM `entry <price>` unheld ideas land in idea_watch?
    open_tickers = {str(o.get("ticker") or "").upper() for o in memory.get("open") or []}
    bought_today = {t["ticker"] for t in tags if t["side"] == "buy"}
    watched_tickers = {str(w.get("ticker") or "").upper() for w in memory.get("idea_watch") or []}
    latest_entry_ideas: dict[str, dict] = {}
    for idea in sorted(ideas, key=lambda x: x["at"]):
        latest_entry_ideas[idea["ticker"]] = idea
    missed_watch = []
    for t, idea in latest_entry_ideas.items():
        if idea["side"] == "buy" and idea.get("confidence") in IDEA_WATCH_LEVELS and stated_entry(idea.get("note", "")):
            if t not in open_tickers and t not in bought_today and t not in watched_tickers:
                missed_watch.append(t)
    if missed_watch:
        issues.append({
            "severity": "medium",
            "what": f"Entry-watch mismatch: {', '.join(sorted(missed_watch))} named an entry price but is missing from idea_watch",
        })

    # 3. Wake-ups: flag NEWS wake-ups with no action
    wake_events = [ev for w in wakes for ev in (w.get("events") or [])]
    news_wakes = [ev for ev in wake_events if ev.get("kind") == "NEWS"]
    if news_wakes and not tags:
        issues.append({"severity": "medium", "what": f"{len(news_wakes)} NEWS wake-up(s) today led to 0 trades"})

    # 4. Mistake / setup-regime drift attribution
    closed_today = [t for t in memory.get("recent") or [] if str(t.get("closed") or "")[:10] == day_s]
    if closed_today:
        wins = sum(1 for t in closed_today if (t.get("ret") or 0) > 0)
        stops = sum(1 for t in closed_today if t.get("exit") == "stop")
        highlights.append(f"Closed {len(closed_today)} trade(s) today ({wins} win(s), {stops} stop exit(s))")

    drifting = []
    for key, g in ((memory.get("ideas") or {}).get("by_setup_regime") or {}).items():
        if (g.get("ideas") or 0) >= 20 and (g.get("avg_5d") or 0) <= -0.008:
            drifting.append(f"{key} ({g['ideas']} ideas, {g['avg_5d']:+.1%})")
    if drifting:
        highlights.append("Weak setup-regimes: " + "; ".join(drifting[:3]))

    # 5. Watcher log & overnight paper health
    log_lines = [ln for ln in (watcher_log or "").splitlines() if ln.startswith(day_s)]
    restarts = sum(1 for ln in log_lines if "was not running" in ln)
    drive_errs = sum(1 for ln in log_lines if "could not read" in ln or "could not record" in ln)
    quote_fails = sum(1 for ln in log_lines if "no stock price" in ln)
    if restarts:
        issues.append({"severity": "medium", "what": f"Watcher had stopped and was restarted {restarts} time(s) today"})
    if quote_fails:
        issues.append({"severity": "high", "what": f"Watcher logged {quote_fails} quote-failure warning(s)"})
    if drive_errs >= 3:
        issues.append({"severity": "medium", "what": f"Watcher hit {drive_errs} Drive read/write errors today"})

    if is_weekday and overnight is not None:
        done = overnight.get("done") or {}
        if done.get("buy") != day_s and done.get("sell") != day_s:
            issues.append({"severity": "medium", "what": f"Overnight paper test recorded no quotes for {day_s}"})

    # 6. Push-safe summary line (counts and percentages only — never dollars or account ids)
    vs = memory.get("vs_market") or {}
    edge = vs.get("edge")
    edge_s = f", vs SPY {edge:+.1%}" if isinstance(edge, (int, float)) else ""
    ver_s = f"v{versions[-1]}" if versions else "no runs"
    issue_s = f"{len(issues)} issue(s)" if issues else "all clear"
    summary_line = (
        f"{day_s} ({ver_s}): {len(runs)} runs, {len(tags)} fills, {len(ideas)} ideas, "
        f"{len(wakes)} wakes{edge_s} — {issue_s}."
    )

    report = {
        "day": day_s,
        "stats": {
            "runs": len(runs),
            "versions": versions,
            "blind_runs": len(blind_runs),
            "fills": len(tags),
            "ideas": len(ideas),
            "wakes": len(wakes),
            "news_wakes": len(news_wakes),
            "closed_today": len(closed_today),
            "restarts": restarts,
            "drive_errors": drive_errs,
        },
        "issues": issues,
        "highlights": highlights,
        "summary_line": summary_line,
        "ai_note": "",
    }
    if use_gemini:
        report["ai_note"] = gemini_takeaway(report, poster=poster)
    return report


def render_audit(report: dict) -> str:
    st = report.get("stats") or {}
    lines = [
        f"STOCKSAGE POST-CLOSE AUDIT — {report.get('day', '?')}",
        "=" * 54,
        report.get("summary_line") or "",
        "",
        f"Activity: {st.get('runs', 0)} runs (versions: {', '.join('v' + v for v in st.get('versions') or []) or 'none'}), "
        f"{st.get('fills', 0)} fills, {st.get('ideas', 0)} ideas, {st.get('wakes', 0)} wake-ups.",
    ]
    if report.get("issues"):
        lines += ["", "ISSUES TO CHECK:"]
        for iss in report["issues"]:
            lines.append(f"  [{iss.get('severity', 'info').upper()}] {iss.get('what')}")
    else:
        lines += ["", "ISSUES TO CHECK:", "  None — runs, watches, and feeds look clean."]
    if report.get("highlights"):
        lines += ["", "NOTES & ATTRIBUTION:"]
        for h in report["highlights"]:
            lines.append(f"  - {h}")
    if report.get("ai_note"):
        lines += ["", "HELIUM TAKEAWAY:", "  " + report["ai_note"].replace("\n", "\n  ")]
    return "\n".join(lines).strip() + "\n"

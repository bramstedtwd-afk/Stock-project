"""Tell the owner when something needs doing — rarely, and without leaking.

Opt-in. Set STOCKSAGE_NTFY_TOPIC in .env, install the free ntfy app on the
phone and subscribe to that topic.

The owner's rule for interruptions: URGENT NOW, EVERYTHING ELSE ONCE A DAY.

  * Urgent means a stop has been breached. That is a risk that gets worse
    with time, so it buzzes as soon as a scheduled run sees it — once per
    change, not once per run (publishing runs five times a day).
  * Everything else (trims, exits on the clock, entries worth a look) is
    held back and sent as ONE digest, the first time a run happens after the
    digest hour (STOCKSAGE_DIGEST_HOUR, local time, default 9) on a day it
    has not been sent. A day with nothing to report sends nothing.
  * At most one push per run. If a stop breach and the digest fall due
    together they are one message.

Privacy: ntfy topics are not secret by design — anyone who learns the name can
read it. So messages carry a verb, a ticker and the account's ROLE (Agentic,
Personal, Roth IRA) — never an amount, a balance, or an account number.

Only actions that warrant a human are alertable: risk exits, a trim, and
entries the model rates at least medium confidence. Watch-list lines, ideas
and low-confidence buys belong on the dashboard, not on a lock screen.
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

from .actions import ROBINHOOD_STOCK_URL, URGENT, Plan

NTFY_URL = "https://ntfy.sh/{topic}"
ALERT_KINDS = ("EXIT_STOP", "EXIT_TARGET", "EXIT_TIME", "TRIM", "ENTER")
URGENT_SIGNATURE_KEY = "last_urgent_signature"
DIGEST_DATE_KEY = "last_digest_date"
DEFAULT_DIGEST_HOUR = 8     # so the 08:30 run delivers the morning message


def topic_from_env() -> str | None:
    topic = (os.environ.get("STOCKSAGE_NTFY_TOPIC") or "").strip()
    return topic or None


def digest_hour() -> int:
    raw = (os.environ.get("STOCKSAGE_DIGEST_HOUR") or "").strip()
    try:
        hour = int(raw)
    except ValueError:
        return DEFAULT_DIGEST_HOUR
    return hour if 0 <= hour <= 23 else DEFAULT_DIGEST_HOUR


def alertable(plan: Plan) -> list:
    out = []
    for a in plan.actions:
        if a.kind not in ALERT_KINDS:
            continue
        if a.kind == "ENTER" and a.confidence not in ("medium", "high"):
            continue
        out.append(a)
    return out


_VERB = {
    "EXIT_STOP": "SELL {t} - hit its stop",
    "EXIT_TARGET": "SELL {t} - reached its target",
    "EXIT_TIME": "SELL {t} - 10 days, not working",
    "TRIM": "TRIM {t} - over the size cap",
    "ENTER": "BUY idea: {t}",
}

_ADVICE = "Nothing was ordered. Agentic: confirm in your routine; the rest you place yourself."


def message_for(items: list, roles: list[str] | None = None, digest: bool = False) -> tuple[str, str]:
    """(title, body) — verbs, tickers and the account's role, nothing else."""
    n = len(items)
    noun = "action" if n == 1 else "actions"
    title = f"StockSage today: {n} {noun}" if digest else f"StockSage URGENT: {n} {noun}"
    roles = roles or [None] * n
    lines = [
        (f"{r}: " if r else "") + _VERB[a.kind].format(t=a.ticker)
        for a, r in zip(items, roles)
    ]
    return title, "\n".join(lines) + "\n" + _ADVICE


def _sig(pairs) -> str:
    key = "|".join(sorted(f"{r}:{a.kind}:{a.ticker}" for r, a in pairs))
    return hashlib.sha256(key.encode()).hexdigest()[:16] if key else ""


def signature(items: list) -> str:
    return _sig([("", a) for a in items])


def _post(url: str, data: bytes, headers: dict) -> None:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10):
        pass


SIGNIN_ALERT_KEY = "last_signin_alert_date"


def needs_signin(db, topic: str | None = None, post=None, now: datetime | None = None) -> bool:
    """Tell the phone the Robinhood sign-in has lapsed. Once a day, never raises.

    A scheduled run cannot approve a new sign-in for you, and the research
    brief still publishes without it, so nothing else would say the sheet has
    stopped until the watchdog noticed days later.
    """
    topic = topic or topic_from_env()
    if not topic:
        return False
    post = post or _post
    try:
        today = (now or datetime.now()).date().isoformat()
        if (db.get_meta(SIGNIN_ALERT_KEY) or "") == today:
            return False
        post(
            NTFY_URL.format(topic=topic),
            b"StockSage could not read your accounts, so your sheet has stopped updating. "
            b"At the always-on computer run  .\\start.bat portfolio  and approve the sign-in "
            b"on your phone.",
            {"Title": "StockSage needs you to sign in", "Priority": "high", "Tags": "key"},
        )
        db.set_meta(SIGNIN_ALERT_KEY, today)
        return True
    except Exception:
        return False


MONTHLY_KEY = "last_monthly_report"


def monthly_scorecard(db, topic: str | None = None, post=None, now: datetime | None = None) -> bool:
    """Send the monthly scorecard once per calendar month, after the morning hour.
    Never raises. Nothing to say (no calls logged yet) sends nothing."""
    topic = topic or topic_from_env()
    if not topic:
        return False
    post = post or _post
    try:
        from .scorekeeping import monthly_report

        now = now or datetime.now()
        month = now.strftime("%Y-%m")
        if now.hour < digest_hour() or (db.get_meta(MONTHLY_KEY) or "") == month:
            return False
        report = monthly_report(db)
        reminder = bool((os.environ.get("STOCKSAGE_MONTHLY_INVEST") or "").strip() not in ("", "0"))
        if report is None and not reminder:
            return False
        title, body = report or ("StockSage monthly", "")
        if reminder:   # no amount: ntfy topics are not private
            body = (body + "\n" if body else "") + "Reminder: your monthly index contribution is due (see the sheet)."
        post(NTFY_URL.format(topic=topic), body.encode("utf-8"),
             {"Title": title, "Priority": "default", "Tags": "bar_chart"})
        db.set_meta(MONTHLY_KEY, month)
        return True
    except Exception:
        return False


WATCHER_WEEK_KEY = "last_watcher_digest"


def _watcher_week(now: datetime) -> str:
    """The digest's week rolls over at Friday 4:15 PM Eastern (after the close)."""
    from zoneinfo import ZoneInfo

    et = now.astimezone(ZoneInfo("America/New_York"))
    year, week, _ = (et - timedelta(days=4, hours=16, minutes=15)).isocalendar()
    return f"{year}-W{week:02d}"


def weekly_watcher(db, wakes: dict, topic: str | None = None, post=None, now: datetime | None = None) -> bool:
    """What the watcher learned this week, once a week after Friday's close (or on the
    next run if the computer was off then). Counts and settings only: no tickers, no
    prices, no amounts, no account (ntfy topics are not private). Never raises; a week
    with nothing to say sends nothing and is not marked sent."""
    topic = topic or topic_from_env()
    if not topic:
        return False
    try:
        from zoneinfo import ZoneInfo

        from .journal import wake_digest

        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.astimezone()
        key, last = _watcher_week(now), db.get_meta(WATCHER_WEEK_KEY) or ""
        et = now.astimezone(ZoneInfo("America/New_York"))
        weekend = et.weekday() >= 5 or (et.weekday() == 4 and (et.hour, et.minute) >= (16, 15))
        if not last and not weekend:
            # The very first one waits for a Friday close. The week is written down now, so the
            # first run AFTER that close sends it: no run happens between Friday 4:15 PM and
            # Monday on a computer that only publishes on weekday mornings, and without this
            # the first digest never came (found 2026-11-16).
            db.set_meta(WATCHER_WEEK_KEY, key)
            return False
        if last == key:
            return False
        lines = wake_digest(wakes)
        if not lines:
            return False
        (post or _post)(NTFY_URL.format(topic=topic), "\n".join(lines)[:MAX_BODY].encode("utf-8"),
                        {"Title": "StockSage: the watcher's week", "Priority": "low", "Tags": "eyes"})
        db.set_meta(WATCHER_WEEK_KEY, key)
        return True
    except Exception:
        return False


DAILY_SUMMARY_KEY = "daily_trader_summary_day"


def daily_trader_summary(db, report: dict, topic: str | None = None, post=None, now: datetime | None = None) -> bool:
    """Send one low-priority end-of-day trader summary on weekdays after 4:15 PM ET (counts & % only)."""
    topic = topic or topic_from_env()
    if not topic or not report or not report.get("summary_line"):
        return False
    try:
        from zoneinfo import ZoneInfo

        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.astimezone()
        et = now.astimezone(ZoneInfo("America/New_York"))
        if et.weekday() >= 5 or (et.hour, et.minute) < (16, 15):
            return False
        day_s = str(report.get("day") or et.date().isoformat())
        if db.get_meta(DAILY_SUMMARY_KEY) == day_s:
            return False
        body = report["summary_line"]
        if report.get("issues"):
            body += " Issues: " + "; ".join(str(i.get("what") or "") for i in report["issues"][:2])
        (post or _post)(
            NTFY_URL.format(topic=topic),
            body[:MAX_BODY].encode("utf-8"),
            {"Title": f"StockSage EOD ({day_s})", "Priority": "low", "Tags": "bar_chart"},
        )
        db.set_meta(DAILY_SUMMARY_KEY, day_s)
        return True
    except Exception:
        return False


def alert_if_new(db, plan: Plan, topic: str | None = None, post=_post,
                 now: datetime | None = None) -> bool:
    """Single-account form of alert_accounts."""
    return alert_accounts(db, [("Agentic", plan)], topic, post, now)


NEWS_SEEN_KEY = "news_seen"
MAX_BODY = 3500                 # ntfy's limit is 4096 bytes


def news_enabled() -> bool:
    return (os.environ.get("STOCKSAGE_NEWS_IN_ALERTS") or "on").strip().lower() != "off"


def _news_block(db, news: dict | None, now: datetime, only: list[str] | None = None,
                header: str = "News on your holdings, last 24 hours:") -> tuple[str, set]:
    """Recent headlines for the push. Public headlines and tickers only: never an
    amount or an account. Returns the text and the headline ids it shows."""
    if not news or not news_enabled():
        return "", set()
    from datetime import timezone

    from .news import push_lines

    try:
        seen = set(json.loads(db.get_meta(NEWS_SEEN_KEY) or "[]"))
    except Exception:
        seen = set()
    now_utc = now.astimezone(timezone.utc) if now.tzinfo else now.astimezone().astimezone(timezone.utc)
    lines, shown = push_lines(news, now_utc, seen, only=only)
    if not lines:
        return ("\nNo fresh news on your holdings in the last 24 hours." if only is None else ""), set()
    return "\n" + header + "\n" + "\n".join(lines), shown


def _remember_news(db, shown: set) -> None:
    if not shown:
        return
    try:
        seen = json.loads(db.get_meta(NEWS_SEEN_KEY) or "[]")
    except Exception:
        seen = []
    seen = (seen + [h for h in shown if h not in seen])[-400:]
    db.set_meta(NEWS_SEEN_KEY, json.dumps(seen))


def alert_accounts(db, account_plans, topic: str | None = None, post=_post,
                   now: datetime | None = None, news: dict | None = None) -> bool:
    """Send at most one push for this run. True if one was sent.

    account_plans: [(role label, Plan)]. `news`: ticker -> recent headlines (see
    stocksage.news); the daily message lists the last day's headlines on every
    holding, and an urgent message carries the latest headline on the stocks it
    is about. Never raises: a flaky network must not break a publish. If sending
    fails nothing is recorded as sent, so the next run tries again.
    """
    topic = topic or topic_from_env()
    if not topic:
        return False
    try:
        now = now or datetime.now()
        today = now.date().isoformat()
        pairs = [(role, a) for role, plan in account_plans for a in alertable(plan)]
        pairs.sort(key=lambda ra: ra[1].urgency)
        urgent = [(r, a) for r, a in pairs if a.urgency == URGENT]

        # Urgent: announce a CHANGE; clear the memory when it is all clear so a
        # recurrence is heard again.
        urgent_sig = _sig(urgent)
        last_urgent = db.get_meta(URGENT_SIGNATURE_KEY) or ""
        urgent_new = bool(urgent) and urgent_sig != last_urgent
        if not urgent and last_urgent:
            db.set_meta(URGENT_SIGNATURE_KEY, "")

        # Digest: once a day, after the chosen hour, if there is anything to say.
        digest_due = (
            bool(pairs)
            and now.hour >= digest_hour()
            and (db.get_meta(DIGEST_DATE_KEY) or "") != today
        )
        # A quiet day still gets a message: "nothing to do" is the answer most days,
        # and a tool that only speaks when something is wrong cannot be told apart
        # from one that has stopped working.
        all_clear_due = (
            not pairs and bool(account_plans)
            and (os.environ.get("STOCKSAGE_ALL_CLEAR") or "on").strip().lower() != "off"
            and now.hour >= digest_hour()
            and (db.get_meta(DIGEST_DATE_KEY) or "") != today
        )
        if not urgent_new and not digest_due and not all_clear_due:
            return False
        if all_clear_due:
            extra, shown = _news_block(db, news, now)
            body = ("Nothing needs doing today. Every account was checked." + extra)[:MAX_BODY]
            post(
                NTFY_URL.format(topic=topic), body.encode("utf-8"),
                {"Title": "StockSage today: all clear", "Priority": "low", "Tags": "white_check_mark"},
            )
            db.set_meta(DIGEST_DATE_KEY, today)
            _remember_news(db, shown)
            return True

        # Loud only for a breach the owner has not been told about. A digest
        # that merely repeats a known one is a summary, and summaries do not shout.
        chosen = pairs if digest_due else urgent
        title, body = message_for(
            [a for _, a in chosen], [r for r, _ in chosen],
            digest=digest_due and not urgent_new,
        )
        if digest_due:
            extra, shown = _news_block(db, news, now)
        else:
            extra, shown = _news_block(db, news, now, only=sorted({a.ticker for _, a in chosen}),
                                       header="Latest news on these:")
        body = (body + extra)[:MAX_BODY]
        post(
            NTFY_URL.format(topic=topic), body.encode("utf-8"),
            {"Title": title, "Priority": "high" if urgent_new else "default",
             "Tags": "rotating_light" if urgent_new else "chart_with_upwards_trend",
             "Click": ROBINHOOD_STOCK_URL.format(t=chosen[0][1].ticker)},
        )
        if urgent_new:
            db.set_meta(URGENT_SIGNATURE_KEY, urgent_sig)
        if digest_due:
            db.set_meta(DIGEST_DATE_KEY, today)
        _remember_news(db, shown)
        return True
    except Exception:
        return False

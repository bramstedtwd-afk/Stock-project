"""The trader watcher: wake the trading routine the moment something happens.

The routine runs hourly. Between runs nobody watches, so this runs on the
always-on computer, checks every minute, and fires the routine's API trigger
when one of these happens to something the trader holds:

  * MOVE    a stock moves unusually far for THAT stock today, measured against
            the market: its day's change minus SPY's, in steps of 1.5x its normal
            daily range (the ATR the brief carries; never under 1.5% nor over 8%;
            a flat 3% when the range is unknown). Funds are measured as they are.
            Crypto: 5%+ from a check-point. A position bought today counts from
            its buy price, not yesterday's close (the rally it was bought into
            is not news)
  * NEAR    a holding is close to its stop without having touched it (within
            half its normal daily range, 0.75%-2.5%, and at least half the room
            between entry and stop used up): time to decide before the STOP.
            Once per stop level a day
  * HALFWAY a holding is halfway from its entry to its target while its stop
            still sits below the entry: time to raise the stop. Once per target
            and stop level (a new STOP line re-arms it)
  * DROP    a position sits 5%+ below what it was bought at (once a day each)
  * MARKET  SPY moves 1.5%+ today (once per direction per day)
  * NEWS    a new company headline on a holding (Finnhub, every 5 minutes;
            not for index or sector funds, which get market news all day).
            The headline must name the company AND an event that can move a
            price (results, guidance, a deal, a lawsuit, a rating change...);
            round-ups, comparisons and fund-flow items never wake the trader.
            News-only wake-ups are held to 3 a day: on 2026-11-05 headlines
            used the whole day's allowance and price wake-ups had to wait
  * STOP    a holding touches the stop the trader named (its buy's why, or a later
            STOP line). Fractional shares cannot carry a resting stop order, so
            this is the stop: urgent, once per stop level a day, past the
            cooldown and cap, kept through the quiet window
  * TARGET  a holding reaches the target the trader named (once a day)
  * LIMIT   the account is 4%+ down on the day (today's moves on what is held,
            plus trades bought and sold today, against the last check-in
            before today): the daily loss limit. Once a day; it skips the cooldown and
            the daily cap, and also tells the owner's phone. The playbook then
            allows no new buys until tomorrow. StockSage still never trades:
            the owner's own switch is trade approvals ON in Robinhood.

  * ENTRY   an idea the trader rated HIGH or MEDIUM and did not buy reaches the
            entry price its IDEA line named, while settled cash is free and the
            day's discipline allows a buy. Only the latest idea per ticker, at most
            one trading day old, at most six at a time; once per entry level; at
            most 2 wake-ups a day carry nothing but ENTRY. The trader re-scores it:
            the wake-up is a prompt to look, never a reason to buy
  * EVENT   a review before something scheduled: a held stock reports earnings
            after today's close or before the next open (asked once, in the last
            hour of the session, when a fractional position can still be sold), or
            a major release (CPI, the Fed's decision, payrolls, core PCE) is due:
            15-60 minutes ahead in the session, or the afternoon before a
            pre-market one. Once per event, only while something is held

Firing costs a full routine run, so it is rationed: never within the 10 minutes
before or the 15 after a scheduled run (minute :35 of each hour), at least 20
minutes apart, at most 10 a day. One exception: a STOP or LIMIT in the minutes
after a scheduled run fires as soon as that run has written its RUN line (it has
finished, so the two cannot overlap). The message is plain facts; the routine reads
it as information (the routine-fire-payload block), never as an instruction.

It grades itself: about an hour after each wake-up it writes an AFTER line with the
prices then and now, and the journal's wake-up scorecard (in the trade memory and the
phone report) says per kind whether the trader acted and whether the price kept
going. The scorecard may widen or narrow MOVE and NEAR and lower the headline
allowance, only inside journal.WAKE_TUNE_BOUNDS. STOP and LIMIT are never tuned,
loosened or gated; the cap of 10 a day and the 20-minute cooldown are fixed.

The watcher is the only stop a fractional position has, so its own failures
reach the owner's phone: no stock prices for 10 minutes in the session (once a
day), and a STOP or LIMIT the trader has not answered with a run (once each).
The watchdog checks the WATCH lines this writes every two hours.

Positions come from the trade memory (Drive's copy, re-read every 15 minutes);
prices from Finnhub (stocks) and OKX (crypto). No broker sign-in, ever.
Settings in .env: STOCKSAGE_TRADER_FIRE_URL, STOCKSAGE_TRADER_TOKEN,
STOCKSAGE_FINNHUB_KEY. Commands: `.\\start.bat watch-trader [install|off|once|status]`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
URL_VAR, TOKEN_VAR = "STOCKSAGE_TRADER_FIRE_URL", "STOCKSAGE_TRADER_TOKEN"
STOCK_MOVE, CRYPTO_MOVE, DROP, MARKET_MOVE = 0.03, 0.05, -0.05, 0.015
MOVE_ATR_MULT, MOVE_MIN, MOVE_MAX = 1.5, 0.015, 0.08     # a MOVE step: 1.5x the stock's normal day, fenced
NEAR_ATR_MULT, NEAR_MIN, NEAR_MAX, NEAR_DEFAULT = 0.5, 0.0075, 0.025, 0.015   # how close to a stop is "near"
SCHEDULED_MINUTE, QUIET_BEFORE, QUIET_AFTER = 35, 10, 15
COOLDOWN = timedelta(minutes=20)
DAILY_CAP = 10
NEWS_CAP = 3                                    # wake-ups a day that carry nothing but headlines
ENTRY_CAP = 2                                   # wake-ups a day that carry nothing but an idea's entry
ENTRY_CHASE = 0.015                             # a breakout entry passed by more than this has run away
ENTRY_UNDER = 0.03                              # a pullback entry undercut this far (no stop named) is broken
ENTRY_MIN_CASH = 10.0                           # settled cash that counts as "free" (the playbook's reserve)
GIVE_ATR_MULT = 2.0                             # GIVEBACK: a gain counts once it reaches two normal days...
GIVE_MIN, GIVE_MAX, GIVE_DEFAULT = 0.04, 0.15, 0.05    # ...fenced 4%-15% (5% when the range is unknown)
GIVE_CRYPTO = 0.10
GIVE_SHARE = 0.5                                # and fires once half of the best gain is gone
CASH_LIKE = {"SGOV", "BIL", "SHV"}              # parking, not positions: no giveback
SETUP_CAP = 2                                   # wake-ups a day that carry nothing but buy setups
SETUPS_MAX = 8                                  # brief names watched for a setup (each is a quote a minute)
SETUP_DIP = 1.0                                 # a dip: down this many normal days today...
# No STRENGTH setup (removed 2026-12-01): a name up 1+ normal day against the market (under 5%)
# trailed SPY over the next 1-10 days, t about -3 on 2009-2026 daily and 2024-2026 hourly data
# (STRATEGY.md "Indicators, entry timing and exits"). Only dips wake the trader to buy.
IDEA_LEVELS = ("HIGH", "MEDIUM")
IDEAS_MAX = 6                                   # ideas watched at once: each is a price lookup a minute
EVENTS_EVERY = timedelta(hours=2)               # how often the calendars are re-read
EVENT_AHEAD = (timedelta(minutes=15), timedelta(minutes=60))   # a release in the session: wake this far ahead
REVIEW_HOUR = 15                                # 3:00-3:59 PM ET: the last hour a fractional share can be sold
# The scheduled releases that move the whole market within seconds.
MAJOR = re.compile(r"\bCPI\b|Federal Funds Rate|FOMC Statement|Non-Farm Employment Change|Core PCE Price Index", re.I)
QUOTE_FAIL_TICKS = 10                           # minutes without one stock price before the phone is told
ANSWER_WITHIN = timedelta(minutes=20)           # a STOP/LIMIT wake-up should show a run by then
ANSWER_WITHIN_QUIET = timedelta(minutes=30)     # ...when it had to wait out a scheduled run first
URGENT_WAIT = timedelta(minutes=8)          # a STOP/LIMIT waits for a scheduled run until :35 + this
REASK_CAP = 3                                  # a STOP is asked again this often when the run that answered was blind
NEWS_EVERY = timedelta(minutes=5)
MEMORY_EVERY = timedelta(minutes=5)             # new positions and moved stops reach the watcher fast
BRIEF_EVERY = timedelta(minutes=30)             # each stock's normal daily range comes from the brief
FOLLOW_AFTER = timedelta(minutes=60)            # the price check that grades a wake-up
FOLLOW_GIVE_UP = timedelta(hours=3)
BETA = "experimental-cc-routine-2026-04-01"
HEARTBEAT = timedelta(hours=2)
REVIVE_AFTER = 300                     # seconds without a state write before the publish job restarts it
PULSE = timedelta(minutes=5)           # the "still alive" file in Drive; silent for 20 minutes is told
STARTUP_FILE = "StockSage Watcher.cmd"
# Brands people write instead of the listed name.
ALIASES = {"GOOGL": ["Google", "Alphabet", "YouTube"], "GOOG": ["Google", "Alphabet", "YouTube"],
           "META": ["Meta", "Facebook", "Instagram"], "BRK.B": ["Berkshire"], "JPM": ["JPMorgan"],
           "KO": ["Coca-Cola"], "PG": ["Procter"], "WMT": ["Walmart"], "UNH": ["UnitedHealth"]}
NAME_SKIP = {"the", "first", "american", "united", "general", "international", "global", "national", "inc", "corp",
             "group", "holdings", "company", "co"}
# Funds get general market news all day: a NEWS wake-up is for a company's own news only.
FUNDS = {"SPY", "VOO", "IVV", "VTI", "QQQ", "DIA", "IWM", "SGOV", "BIL", "SHV", "TLT", "IEF", "GLD", "SLV",
         "SH", "PSQ", "RWM", "SDS", "QID", "SPXU", "SQQQ", "TQQQ", "SSO", "QLD", "UPRO",
         "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLRE", "XLC", "XLB"}
# A headline is worth a run only if it reports something that can move the price...
MATERIAL = re.compile(
    r"\b(earnings|results|revenue|profit|guidance|forecast|outlook|beats?|miss(?:es|ed)?|rais(?:es|ed)|cuts?|"
    r"lowers?|slash(?:es|ed)|warn(?:s|ed|ing)?|fda|approv\w+|recall\w*|merger|merg(?:es|ing)|acqui\w+|buys?|"
    r"takeover|buyout|spin-?off|lawsuit|sues?|sued|settle\w*|fine[ds]?|probe|investigat\w+|antitrust|subpoena|"
    r"sec|doj|ftc|downgrad\w+|upgrad\w+|price target|ceo|cfo|resign\w*|steps down|ousted|fired|offering|buyback|"
    r"repurchase|dividend|split|layoffs?|job cuts|bankrupt\w*|halt\w*|delist\w*|breach|hack\w*|outage|contract|"
    r"deal|partnership|strike|plung\w+|soar\w*|surg\w+|tumbl\w+|jumps?|sinks?|slump\w*|crash\w*)\b", re.I)
# ...and is not a round-up, a comparison, an opinion piece or a fund-flow item. Every pattern
# here is a real headline that woke the trader for nothing in its first week.
NOISE = re.compile(
    r"\bvs\.?(?!\w)|\bversus\b|zacks|motley|analyst blog|prediction|\bform 8|\betfs?\b|\?|\bwhich\b|"
    r"\bshould you\b|\bbetter\b|\b\d+ (?:stocks|reasons|things)\b|\btop \d+\b|stocks to (?:buy|watch|sell)|"
    r"here'?s (?:why|what)|what to know|what (?:it|that) would mean|\bview says\b|calls it a\b|back up the truck|"
    r"with \d+ (?:[\w'-]+ )?shares\b|\"[^\"]*\bbuy\b[^\"]*\"|"
    r"-(?:backed|owned|linked|powered)\b|\bformer\b|\bshares of\b|"
    r"(?:sells|buys|acquires|trims|boosts|raises|cuts|lowers) (?:its )?(?:stake|position|holdings)", re.I)


def state_path() -> Path:
    from .journal import state_dir

    return state_dir() / "watcher_state.json"


def pid_path() -> Path:
    return state_path().with_name("watcher.pid")


def claim(path: Path | None = None, pid: int | None = None) -> None:
    """This watcher is now THE watcher: the newest start wins. On 2026-12-01
    `watch-trader install` started a second window while the one from 11-25 kept
    running, which would have sent every wake-up twice."""
    try:
        (path or pid_path()).write_text(str(pid or os.getpid()), encoding="utf-8")
    except OSError:
        pass


def superseded(path: Path | None = None, pid: int | None = None) -> bool:
    """True when a newer watcher has claimed the post (the pid file names another
    process). An unreadable or missing file is never a reason to stop watching."""
    try:
        holder = (path or pid_path()).read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(holder) and holder != str(pid or os.getpid())


def load_state() -> dict:
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        state_path().parent.mkdir(parents=True, exist_ok=True)
        state_path().write_text(json.dumps(state, indent=1), encoding="utf-8")
    except OSError:
        pass


def log(msg: str) -> None:
    line = f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        from .journal import state_dir

        with open(state_dir() / "watcher.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# --- when to watch and when firing is allowed -------------------------------------

def stock_hours(now: datetime) -> bool:
    """Weekdays 7:00 AM to 8:00 PM Eastern: pre-market, the session, after-hours."""
    et = now.astimezone(ET)
    return et.weekday() < 5 and 7 <= et.hour < 20


def regular_session(now: datetime) -> bool:
    """9:30 AM to 4:00 PM Eastern on weekdays: when a fractional position can be sold."""
    et = now.astimezone(ET)
    return et.weekday() < 5 and (et.hour, et.minute) >= (9, 30) and et.hour < 16


def near_scheduled_run(now: datetime) -> bool:
    """The trader runs at :35 past each hour from 12:35 to 23:35 UTC on weekdays."""
    utc = now.astimezone(timezone.utc)
    if utc.weekday() >= 5 or not 12 <= utc.hour <= 23:
        return False
    run = utc.replace(minute=SCHEDULED_MINUTE, second=0, microsecond=0)
    for r in (run - timedelta(hours=1), run, run + timedelta(hours=1)):
        if timedelta(0) <= r - utc <= timedelta(minutes=QUIET_BEFORE) or \
                timedelta(0) <= utc - r <= timedelta(minutes=QUIET_AFTER):
            return 12 <= r.hour <= 23
    return False


URGENT = ("LIMIT", "STOP")


def may_fire(state: dict, now: datetime, urgent: bool = False) -> tuple[bool, str]:
    if near_scheduled_run(now):
        return False, "a scheduled run is about to start or just ran"
    if urgent:
        return True, ""
    day = now.astimezone(ET).date().isoformat()
    if state.get("fires_day") == day and state.get("fires_today", 0) >= DAILY_CAP:
        return False, f"daily cap of {DAILY_CAP} wake-ups reached"
    last = state.get("last_fire")
    if last and now - datetime.fromisoformat(last) < COOLDOWN:
        return False, "the last wake-up was under 20 minutes ago"
    return True, ""


# --- what is held -----------------------------------------------------------------

def holdings(memory: dict) -> list[dict]:
    """Open positions from the trade memory, one per ticker, with the average entry."""
    from .journal import is_option

    by: dict[str, dict] = {}
    for lot in memory.get("open") or []:
        t = str(lot.get("ticker", "")).upper()
        if not t or is_option(t):         # an option's most it can lose is its premium; the hourly run manages it
            continue
        cur = by.setdefault(t, {"ticker": t, "dollars": 0.0, "shares": 0.0, "lots": []})
        dollars, entry = float(lot.get("dollars_in") or 0), float(lot.get("entry") or 0)
        cur["dollars"] += dollars
        cur["shares"] += dollars / entry if entry else 0.0
        if entry:
            cur["lots"].append({"shares": dollars / entry, "entry": entry, "opened": lot.get("opened")})
        if lot.get("stop"):
            cur["stop"] = max(cur.get("stop") or 0.0, float(lot["stop"]))      # the most protective one
        if lot.get("target"):
            cur["target"] = min(cur.get("target") or float("inf"), float(lot["target"]))
    out = []
    for h in by.values():
        h["entry"] = round(h["dollars"] / h["shares"], 4) if h["shares"] else None
        out.append(h)
    return out


def _err_brief(exc: Exception) -> str:
    """Short, secret-free error description naming the network cause when present."""
    detail = getattr(exc, "reason", None) or exc.__cause__ or ""
    text = f"{type(exc).__name__}: {detail}" if detail else f"{type(exc).__name__}: {exc}"
    text = text.splitlines()[0].strip()
    text = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", text, flags=re.I)
    text = re.sub(r"\?\S+", "", text)
    return text[:90]


def _drive_fail(state: dict | None, now: datetime | None, what: str, exc: Exception, suffix: str = "") -> None:
    brief = _err_brief(exc)
    log(f"could not {what} ({brief}){suffix}")
    if state is None:
        return
    ts = (now or datetime.now(timezone.utc)).isoformat()
    state.setdefault("drive_down_since", ts)
    state["drive_err_count"] = int(state.get("drive_err_count") or 0) + 1
    state["drive_last_err"] = brief


def _drive_ok(state: dict | None, now: datetime | None, what: str) -> None:
    if not state or "drive_down_since" not in state:
        return
    started = _when(state.get("drive_down_since"))
    cur = now or datetime.now(timezone.utc)
    mins = max(0, int((cur - started).total_seconds() // 60)) if started else 0
    cnt = int(state.get("drive_err_count") or 1)
    log(f"Drive connection recovered ({what} ok after {mins}m, {cnt} error(s))")
    state.pop("drive_down_since", None)
    state.pop("drive_err_count", None)
    state.pop("drive_last_err", None)


def read_memory(state: dict, now: datetime, reader=None) -> dict:
    """The trade memory, from Drive at most every 15 minutes, else the local copy."""
    from .journal import MEMORY_NAME, state_dir

    last = state.get("memory_read")
    if reader is not None or not last or now - datetime.fromisoformat(last) >= MEMORY_EVERY:
        try:
            if reader is None:
                from .drive_api import read_drive_text

                reader = read_drive_text
            raw = reader(MEMORY_NAME)
            if raw:
                (state_dir() / "watcher_memory.json").write_text(raw, encoding="utf-8")
                state["memory_read"] = now.isoformat()
                _drive_ok(state, now, "trade memory read")
        except Exception as exc:
            _drive_fail(state, now, "read the trade memory from Drive", exc, "; using the local copy")
    for name in ("watcher_memory.json", "trade_memory.json"):
        try:
            return json.loads((state_dir() / name).read_text(encoding="utf-8"))
        except Exception:
            continue
    return {}


def ranges_from_brief(brief: dict) -> dict:
    """Each stock's normal daily range (ATR as a share of its price) from the brief:
    its `ranges` map, and the cards under focus and candidates. Odd values are dropped."""
    out: dict[str, float] = {}
    pairs = list(((brief or {}).get("ranges") or {}).items())
    for key in ("focus", "candidates"):
        pairs += [(c.get("ticker"), c.get("atr_pct")) for c in (brief or {}).get(key) or [] if isinstance(c, dict)]
    for t, v in pairs:
        try:
            if t and 0.003 <= float(v) <= 0.25:
                out[str(t).upper()] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def read_ranges(state: dict, now: datetime, reader=None) -> dict:
    """The ranges, from the brief in Drive at most every 30 minutes; kept in the state
    file, so a failed read leaves the last known ones (and no ranges at all means the
    flat 3% rule)."""
    last = state.get("ranges_read")
    if reader is not None or not last or now - datetime.fromisoformat(last) >= BRIEF_EVERY:
        state["ranges_read"] = now.isoformat()
        try:
            if reader is None:
                from .drive_api import BRIEF_NAME, read_drive_text

                raw = read_drive_text(BRIEF_NAME)
            else:
                raw = reader()
            brief = json.loads(raw or "null") or {}
            got = ranges_from_brief(brief)
            if got:
                state["ranges"] = got
            if brief.get("candidates") or brief.get("focus"):
                state["setups"] = setups_from_brief(brief)
            try:
                from .journal import state_dir

                (state_dir() / "watcher_brief.json").write_text(raw, encoding="utf-8")
            except Exception:
                pass
            _drive_ok(state, now, "brief ranges read")
        except Exception as exc:
            _drive_fail(state, now, "read the brief's daily ranges", exc, "; keeping the last ones")
    return state.get("ranges") or {}


def tuning(memory: dict) -> dict:
    """The wake-up scorecard's settings from the trade memory, fenced a second time
    here: whatever the file says, nothing leaves journal.WAKE_TUNE_BOUNDS, and there
    is no setting at all for STOP or LIMIT."""
    from .journal import WAKE_TUNE_BOUNDS

    said = ((memory or {}).get("wakes") or {}).get("tuning") or {}
    out = {}
    for key, (lo, hi, default) in WAKE_TUNE_BOUNDS.items():
        try:
            out[key] = min(hi, max(lo, float(said.get(key, default))))
        except (TypeError, ValueError):
            out[key] = default
    return out


def move_step(ticker: str, ranges: dict | None = None, factor: float = 1.0) -> float:
    """How far a stock must move (against the market) for one MOVE step."""
    atr = (ranges or {}).get(ticker)
    base = MOVE_ATR_MULT * atr if atr else STOCK_MOVE
    return min(MOVE_MAX, max(MOVE_MIN, base * factor))


def near_band(ticker: str, stop: float, entry: float | None, ranges: dict | None = None,
              factor: float = 1.0) -> float:
    """How far above its stop a price still counts as near it: half a normal day,
    fenced, and never more than half the room the trade was given (a stop set 2%
    under the buy price is not "near" from the first minute)."""
    atr = (ranges or {}).get(ticker)
    band = min(NEAR_MAX, max(NEAR_MIN, (NEAR_ATR_MULT * atr if atr else NEAR_DEFAULT) * factor))
    if entry and entry > stop:
        band = min(band, 0.5 * (entry / stop - 1))
    return band


def account_view(memory: dict, now: datetime) -> dict | None:
    """What the daily limit is measured against: the last check-in before today and
    today's realized result, from the trade memory (only if worked out today)."""
    from .confidence import todays_discipline

    d = todays_discipline(memory, now)
    start = d.get("day_start_equity") or (memory.get("trader") or {}).get("equity")
    # Older positions sold today are left out: their loss from entry is not today's loss.
    return {"start": float(start), "realized": float(d.get("realized_today_new") or 0)} if start else None


def _opened_today(lot: dict, now: datetime) -> bool:
    try:
        return datetime.fromisoformat(str(lot.get("opened"))).astimezone(ET).date() == now.astimezone(ET).date()
    except (TypeError, ValueError):
        return False


def crypto_price(pair: str, fetch=None) -> float | None:
    from .crypto import _json

    sym = pair.upper().replace("-USD", "")
    rows = _json(f"https://www.okx.com/api/v5/market/ticker?instId={sym}-USDT", fetch).get("data") or []
    return float(rows[0]["last"]) if rows else None


# --- events -----------------------------------------------------------------------

def _p(x: float) -> str:
    """A price as people write it: 65,000 / 125.40 / 0.000012."""
    return f"{x:,.0f}" if x >= 1000 else f"{x:,.2f}" if x >= 1 else f"{x:.6g}"


def _fresh(q: dict | None, now: datetime) -> dict | None:
    """A quote only counts if it was traded today (Eastern). Before the open the free
    quote still carries yesterday's close and yesterday's change: at 7:00 AM on
    2026-11-05 that woke the trader with 'MSFT +6.7% today' from the day before."""
    if not q or not q.get("at"):
        return q
    try:
        at = datetime.fromisoformat(str(q["at"]))
    except ValueError:
        return q
    return q if at.astimezone(ET).date() == now.astimezone(ET).date() else None


def check(state: dict, now: datetime, held: list[dict], quote, crypto_quote, news,
          account: dict | None = None, names=None, ranges: dict | None = None,
          tuned: dict | None = None, triage=None) -> list[str]:
    """Plain-language events since the last check. Updates `state` so each fires once."""
    from .journal import DAILY_LOSS_LIMIT, is_crypto

    day = now.astimezone(ET).date().isoformat()
    if state.get("day") != day:
        state.update(day=day, moved={}, dropped=[], market=[], crypto_open={}, limit=False, stopped=[], targeted=[],
                     neared=[], stop_reasks={})
    events: list[str] = []
    in_hours = stock_hours(now)
    tuned = tuned or {}
    seen_at = state.setdefault("last_price", {})      # what a wake-up's later price check starts from
    live = state.setdefault("live", {})               # what the phone page shows: last price and day's change
    owned = {h["ticker"] for h in held}
    live["rows"] = {t: r for t, r in (live.get("rows") or {}).items() if t in owned}
    spy = None
    if in_hours:
        try:
            spy = _fresh(quote("SPY"), now)
            if spy:
                seen_at["SPY"] = spy["price"]
                live["spy"] = {"change": spy["day_change"], "at": now.isoformat()}
        except Exception:
            spy = None
    day_pnl = 0.0
    asked = answered = 0                        # stock quotes this minute: asked for, and came back
    for h in held:
        t, crypto = h["ticker"], is_crypto(h["ticker"])
        if not crypto and not in_hours:
            continue
        change = None
        asked += not crypto
        try:
            if crypto:
                price = crypto_quote(t)
                base = state.setdefault("crypto_base", {}).get(t)
                if price is not None and (base is None or abs(price / base - 1) >= CRYPTO_MOVE):
                    state["crypto_base"][t] = price
                    if base is not None:
                        events.append(f"MOVE: {t} {price / base - 1:+.1%} since the last check-point, now {_p(price)}"
                                      + (f" (bought at {_p(h['entry'])})" if h.get("entry") else ""))
            else:
                raw = quote(t)
                answered += raw is not None     # yesterday's price (a holiday) is still an answer
                q = _fresh(raw, now)
                price = q["price"] if q else None
                change = q["day_change"] if q else None
                bought_today = bool(h.get("lots")) and all(_opened_today(lot, now) for lot in h["lots"])
                move, since, versus = change, "today", None
                if bought_today and price and h.get("entry"):
                    move, since = price / h["entry"] - 1, "since it was bought today"
                elif change is not None and spy and t not in FUNDS:
                    versus = change - spy["day_change"]        # the stock's own move, the market's taken out
                measure = move if versus is None else versus
                if measure is not None:
                    step = move_step(t, ranges, tuned.get("MOVE", 1.0))
                    level = int((abs(measure) + 1e-9) // step) * (1 if measure > 0 else -1)
                    done = state["moved"].get(t, 0)
                    if level and (abs(level) > abs(done) or level * done < 0):
                        state["moved"][t] = level
                        normal = (ranges or {}).get(t)
                        events.append(f"MOVE: {t} {move:+.1%} {since}, now {_p(price)}"
                                      + (f" (bought at {_p(h['entry'])})" if h.get("entry") else "")
                                      + (f"; {versus:+.1%} against the market (SPY {spy['day_change']:+.1%})"
                                         if versus is not None else "")
                                      + (f"; its normal day is about {normal:.1%}" if normal else ""))
        except Exception:
            continue
        if price is None:
            continue
        seen_at[t] = price
        if crypto:
            day_open = state.setdefault("crypto_open", {}).setdefault(t, price)
        else:
            day_open = price / (1 + change) if change is not None and change > -1 else None
        live["rows"][t] = {"price": price, "at": now.isoformat(),
                           "change": price / day_open - 1 if crypto and day_open else change}
        for lot in h.get("lots") or []:
            basis = lot["entry"] if _opened_today(lot, now) else day_open
            if basis:
                day_pnl += lot["shares"] * (price - basis)
        stop, target = h.get("stop"), h.get("target")
        if not crypto and not regular_session(now) and (h.get("shares") or 0) < 1:
            stop = target = None                # fractional: cannot be sold outside 9:30-4:00, tell the run that can
        if stop and price <= stop and f"{t}@{stop:g}" not in state.setdefault("stopped", []):
            state["stopped"].append(f"{t}@{stop:g}")
            events.insert(0, f"STOP: {t} at {_p(price)} has touched its stop {_p(stop)}"
                             + (f" (bought at {_p(h['entry'])})" if h.get("entry") else "")
                             + ": sell, or say in the RUN line why not")
        if target and price >= target and t not in state.setdefault("targeted", []):
            state["targeted"].append(t)
            events.append(f"TARGET: {t} at {_p(price)} has reached its target {_p(target)}: take the profit "
                          "or raise the stop (STOP line)")
        entry = h.get("entry")
        if stop and price > stop and f"{t}@{stop:g}" not in state.setdefault("neared", []) and \
                price <= stop * (1 + near_band(t, stop, entry, ranges, tuned.get("NEAR", 1.0))):
            state["neared"].append(f"{t}@{stop:g}")
            events.append(f"NEAR: {t} at {_p(price)} is {price / stop - 1:.1%} above its stop {_p(stop)}"
                          + (f" (bought at {_p(entry)})" if entry else "")
                          + ": decide now whether the reason to hold still stands; a STOP wake-up follows if it "
                            "is touched")
        if target and entry and target > entry and price < target and not (stop and stop >= entry):
            key = f"{t}@{target:g}@{stop or 0:g}"
            if price >= entry + 0.5 * (target - entry) and key not in state.setdefault("halfway", []):
                state["halfway"] = (state["halfway"] + [key])[-60:]
                events.append(f"HALFWAY: {t} at {_p(price)} is halfway from its entry {_p(entry)} to its target "
                              f"{_p(target)}; " + (f"its stop is still {_p(stop)}" if stop else "it has no stop on record")
                              + ": raise the stop (STOP line) so a winner cannot turn into a loss")
        if entry and t not in CASH_LIKE:
            give = giveback(state, t, entry, price, stop, crypto, ranges)
            if give:
                events.append(give)
        if h.get("entry") and t not in state["dropped"] and price / h["entry"] - 1 <= DROP:
            state["dropped"].append(t)
            events.append(f"DROP: {t} is {price / h['entry'] - 1:+.1%} below its entry {_p(h['entry'])} "
                          f"(now {_p(price)}): check its stop")
    if regular_session(now) and asked:
        # No price at all for the stocks held: nothing is watching their stops this minute.
        state["quote_fail"] = 0 if answered else state.get("quote_fail", 0) + 1
    elif not asked:
        state["quote_fail"] = 0
    if spy:
        direction = "up" if spy["day_change"] > 0 else "down"
        if abs(spy["day_change"]) >= MARKET_MOVE and direction not in state["market"]:
            state["market"].append(direction)
            events.append(f"MARKET: SPY {spy['day_change']:+.1%} today")
    if account and account.get("start") and not state.get("limit"):
        total = day_pnl + account.get("realized", 0.0)
        if total / account["start"] <= DAILY_LOSS_LIMIT:
            state["limit"] = True
            events.insert(0, f"LIMIT: the account is about {total / account['start']:+.1%} today "
                             f"({total:+.2f}: holdings {day_pnl:+.2f}, sold {account.get('realized', 0.0):+.2f}); "
                             f"the daily loss limit is {DAILY_LOSS_LIMIT:.0%}. Playbook: no new buys until "
                             "tomorrow; manage exits and stops")
    last_news = state.get("news_checked")
    if in_hours and news is not None and (not last_news or now - datetime.fromisoformat(last_news) >= NEWS_EVERY):
        state["news_checked"] = now.isoformat()
        first_look = "news_seen" not in state      # the first check only learns what is already out
        seen = set(state.get("news_seen", []))
        for h in held:
            if is_crypto(h["ticker"]) or h["ticker"] in FUNDS:
                continue
            try:
                items = news(h["ticker"])
            except Exception:
                continue
            words = name_words(h["ticker"], names(h["ticker"]) if names else "")
            for item in items[:8]:
                fresh = now - datetime.fromisoformat(item["at"]) <= timedelta(hours=2)
                if item["id"] not in seen:
                    seen.add(item["id"])
                    known = len(words) > 1             # no name known: do not filter on it (better a spare wake-up)
                    if fresh and not first_look and material(item["title"]) and \
                            (not known or about_company(item["title"], words)):
                        judge = triage or triage_headline
                        if judge(item["title"], h["ticker"]):
                            events.append(f"NEWS: {h['ticker']}: {item['title']} ({item['source']})")
                        else:
                            log(f"AI triage skipped noise headline for {h['ticker']}: {item['title'][:80]}")
        state["news_seen"] = list(seen)[-500:]
    return events


def give_min(ticker: str, crypto: bool, ranges: dict | None = None) -> float:
    """The gain a position must have reached before giving half of it back is worth a wake-up."""
    if crypto:
        return GIVE_CRYPTO
    atr = (ranges or {}).get(ticker)
    return min(GIVE_MAX, max(GIVE_MIN, GIVE_ATR_MULT * atr)) if atr else GIVE_DEFAULT


def giveback(state: dict, t: str, entry: float, price: float, stop: float | None, crypto: bool,
             ranges: dict | None = None) -> str | None:
    """GIVEBACK: the position's best price since the watcher has known it (kept across days, per
    ticker and entry) gained at least `give_min`, and the price has since fallen back to half of
    that gain or less while still above the entry (below it, DROP and the stop speak). Once per
    position and best price; quiet when the stop already locks in half the best gain."""
    key = f"{t}@{entry:g}"
    peaks = state.setdefault("peaks", {})
    peaks[key] = best = max(float(peaks.get(key) or 0), price)
    if len(peaks) > 60:
        state["peaks"] = dict(list(peaks.items())[-60:])
    best_gain, now_gain = best / entry - 1, price / entry - 1
    if best_gain < give_min(t, crypto, ranges) or not 0 < now_gain <= GIVE_SHARE * best_gain:
        return None
    if stop and stop >= entry * (1 + GIVE_SHARE * best_gain):
        return None                                   # the trader already locked half of it in
    said = state.setdefault("gave_back", {})
    if said.get(key) == round(best, 6):
        return None
    said[key] = round(best, 6)
    if len(said) > 60:
        state["gave_back"] = dict(list(said.items())[-60:])
    return (f"GIVEBACK: {t} at {_p(price)} was up {best_gain:+.1%} (best {_p(best)}, bought at {_p(entry)}) and is "
            f"now {now_gain:+.1%}: half the gain is gone; "
            + (f"its stop is {_p(stop)}" if stop else "it has no stop on record")
            + ". Take the rest, or raise the stop above the entry (STOP line), or say in the RUN line why not")


# --- buy setups in the brief's best-rated names ------------------------------------------

def setups_from_brief(brief: dict) -> list[dict]:
    """The brief's buy-rated cards (focus first, then candidates) the watcher may wake the trader
    for: a BUY verdict, actionable, no earnings within 5 days, a stop below the price, and
    look-alike history that does not say buys of it lose (`evidence` buy edge below zero)."""
    out, seen = [], set()
    evidence = (brief or {}).get("evidence") or {}
    for key in ("focus", "candidates"):
        for c in (brief or {}).get(key) or []:
            try:
                t = str(c["ticker"]).upper()
                if t in seen or "BUY" not in str(c.get("verdict", "")).upper() or not c.get("actionable"):
                    continue
                if c.get("earnings_blackout") or (c.get("earnings_days") is not None and c["earnings_days"] <= 5):
                    continue
                price, stop, atr = float(c["price"]), float(c.get("stop") or 0), float(c.get("atr_pct") or 0)
                edge = ((evidence.get(t) or {}).get("buy") or {}).get("edge")
                if not (0 < stop < price) or not 0.003 <= atr <= 0.25 or (edge is not None and edge < 0):
                    continue
                seen.add(t)
                out.append({"ticker": t, "verdict": c.get("verdict"), "stop": stop, "target": c.get("target"),
                            "atr": atr, "edge": edge, "from": key})
            except (KeyError, TypeError, ValueError):
                continue
    return out[:SETUPS_MAX]


def setup_events(state: dict, now: datetime, memory: dict, held: list[dict], quote,
                 dividend=None) -> list[str]:
    """SETUP: a brief name (not held, not already an idea with an entry) does something a buyer
    would want to know in the regular session: a DIP (down a normal day or more today, still
    above the brief's stop). Strength is never a setup: buying a moderate up day lost (see
    SETUP_DIP's note). Once per name a day, only with settled cash free and no daily limit, at most
    SETUP_CAP setup-only wake-ups a day. It is a prompt to re-score, never an order."""
    from .confidence import todays_discipline
    from .journal import is_crypto

    setups = state.get("setups") or []
    if not setups or not regular_session(now):
        return []
    day = now.astimezone(ET).date().isoformat()
    if state.get("setup_day") != day:
        state.update(setup_day=day, setup_said=[])
    if state.get("setup_fires_day") == day and state.get("setup_fires", 0) >= SETUP_CAP:
        return []
    free, _why = cash_free(state, memory, now)
    if not free:
        return []
    skip = {h["ticker"] for h in held} | {i["ticker"] for i in watched_ideas(memory, now, held)}
    skip |= set(todays_discipline(memory, now).get("stopped_today") or [])
    seen_at = state.setdefault("last_price", {})
    events = []
    for s in setups:
        t = s["ticker"]
        if t in skip or is_crypto(t) or t in state["setup_said"]:
            continue
        try:
            q = _fresh(quote(t), now)
        except Exception:
            q = None
        if not q or q.get("day_change") is None or not q.get("price"):
            continue
        price, change, atr = q["price"], q["day_change"], s["atr"]
        seen_at[t] = price
        if change <= -SETUP_DIP * atr and dividend is not None:
            try:                                # an ex-dividend drop is not a dip
                change = (1 + change) / dividend(t, now) - 1
            except Exception:
                pass
        rated = f"the brief rates it {s.get('verdict') or 'a buy'} (stop {_p(s['stop'])})"
        tail = ": re-score it with the confidence command and buy only if it still qualifies"
        if change <= -SETUP_DIP * atr and price > s["stop"]:
            state["setup_said"].append(t)
            events.append(f"SETUP: {t} at {_p(price)} has dipped {change:+.1%} today (about {abs(change) / atr:.1f} "
                          f"of its normal days) and {rated}" + tail)
    return events


# --- ideas waiting for their entry price ---------------------------------------------

def watched_ideas(memory: dict, now: datetime, held: list[dict]) -> list[dict]:
    """The memory's `idea_watch` list (journal.idea_watch), fenced a second time here:
    HIGH and MEDIUM only, not held, not expired, never more than six."""
    today = now.astimezone(ET).date().isoformat()
    owned = {h["ticker"] for h in held}
    out = []
    for i in (memory or {}).get("idea_watch") or []:
        try:
            t, entry = str(i["ticker"]).upper(), float(i["entry"])
            if t in owned or entry <= 0 or i.get("level") not in IDEA_LEVELS or str(i.get("expires") or "") < today:
                continue
            stop = float(i["stop"]) if i.get("stop") else None
            out.append(dict(i, ticker=t, entry=entry, stop=stop if stop and stop < entry else None,
                            direction="above" if i.get("direction") == "above" else "below"))
        except (KeyError, TypeError, ValueError):
            continue
    return out[:IDEAS_MAX]


def cash_free(state: dict, memory: dict, now: datetime) -> tuple[bool, str]:
    """May the trader open something right now? Settled cash from its last RUN line, and
    not on a day the daily loss limit has stopped new buys."""
    from .confidence import todays_discipline

    if state.get("limit") or todays_discipline(memory, now).get("limit_hit"):
        return False, "the daily loss limit allows no new buys today"
    try:
        cash = float((memory.get("trader") or {}).get("cash"))
    except (TypeError, ValueError):
        return False, "settled cash is not known"
    return (True, "") if cash >= ENTRY_MIN_CASH else (False, "no settled cash is free")


def _idea_when(iso) -> str:
    at = _when(iso)
    return at.astimezone(ET).strftime("%a %I:%M %p ET") if at else "earlier"


def entry_events(state: dict, now: datetime, memory: dict, held: list[dict], quote, crypto_quote) -> list[str]:
    """ENTRY: a watched idea has reached the entry price it named. A breakout entry (above
    the price the idea was written at) counts from the entry to 1.5% past it; further and
    it has run away (the playbook does not chase). A pullback entry (below) counts from
    the entry down to the idea's stop (3% under the entry when it named none); lower and
    the idea is broken. Once per entry level, kept across days."""
    from .confidence import todays_discipline
    from .journal import is_crypto

    ideas = watched_ideas(memory, now, held)
    rows: dict = {}
    state["idea_rows"] = rows                         # for the phone page
    if not ideas:
        return []
    day = now.astimezone(ET).date().isoformat()
    free, why_not = cash_free(state, memory, now)
    if free and state.get("entry_fires_day") == day and state.get("entry_fires", 0) >= ENTRY_CAP:
        free, why_not = False, f"today's {ENTRY_CAP} entry wake-ups are used"
    sold_at_a_loss = set(todays_discipline(memory, now).get("stopped_today") or [])
    done = state.setdefault("entered", [])
    seen_at = state.setdefault("last_price", {})
    events = []
    for i in ideas:
        t, entry, crypto = i["ticker"], i["entry"], is_crypto(i["ticker"])
        row = {"entry": entry, "direction": i["direction"], "level": i["level"], "setup": i.get("setup"),
               "expires": i.get("expires"), "waiting": why_not}
        rows[t] = row
        extended = not crypto and not regular_session(now)
        if extended and not stock_hours(now):
            continue                                  # 8 PM-7 AM: no stock prices are watched
        try:
            price = crypto_quote(t) if crypto else (_fresh(quote(t), now) or {}).get("price")
        except Exception:
            price = None
        if not price:
            continue
        row.update(price=price, at=now.isoformat())
        if extended and free and float((memory.get("trader") or {}).get("cash") or 0) < price:
            # Outside 9:30-4:00 only whole shares trade: an idea one share of which the free cash
            # cannot buy waits for the open, where a fractional buy is possible.
            row["waiting"] = "outside 9:30-4:00 only whole shares trade, and one share costs more than the free cash"
            continue
        seen_at[t] = price
        key = f"{t}@{entry:g}"
        if key in done:
            row["waiting"] = "the trader has been told"
            continue
        if t in sold_at_a_loss:
            row["waiting"] = "sold at a loss today: not bought back today"
            continue
        if not free:
            continue
        if i["direction"] == "above":
            reached = entry <= price <= entry * (1 + ENTRY_CHASE)
        else:
            reached = (i["stop"] or entry * (1 - ENTRY_UNDER)) < price <= entry
        if reached:
            state["entered"] = done = (done + [key])[-60:]
            row["waiting"] = "the trader has been told"
            events.append(f"ENTRY: {t} at {_p(price)} has reached the entry {_p(entry)} of your [{i['level']}] "
                          f"{i.get('setup') or 'buy'} idea from {_idea_when(i.get('at'))}"
                          + (f" (its stop was {_p(i['stop'])})" if i["stop"] else "")
                          + ", and settled cash is free: re-score it with the confidence command and buy only if "
                            "it still qualifies"
                          + (" (outside 9:30-4:00: whole shares, limit order, extended hours)" if extended else ""))
    return events


# --- reviews before scheduled events ---------------------------------------------------

def _next_session(day):
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _reporting(day) -> list[dict]:
    """Who reports on `day`: Finnhub's calendar with the key the watcher already has (the
    Nasdaq one answered "Access Denied" from the always-on PC on 2026-11-11), else the
    live wire's."""
    from . import finnhub
    from . import live as wire

    if finnhub.key():
        try:
            return [r for r in finnhub.earnings_calendar(day, day) if r["day"] == day.isoformat()]
        except Exception:
            pass
    return wire.earnings(day, limit=None)


def read_events(state: dict, now: datetime, calendar=None, earnings=None) -> dict:
    """The week's major releases (the live wire's calendar) and who reports today and
    next session (`_reporting`), re-read every two hours in stock hours and kept in the state file
    (a failed read keeps the last answer; entries are looked up by date, so an old
    answer can only be silent, never wrong)."""
    last = state.get("events_read")
    injected = calendar is not None or earnings is not None
    if injected or (stock_hours(now) and (not last or now - datetime.fromisoformat(last) >= EVENTS_EVERY)):
        from . import live as wire

        state["events_read"] = now.isoformat()
        got = dict(state.get("events") or {})
        try:
            rows = calendar() if calendar else wire.calendar(now=now, first=0, last=6, impacts=("High",))
            got["releases"] = [{"at": r["at"], "title": r["title"], "forecast": r.get("forecast"),
                                "previous": r.get("previous")} for r in rows if MAJOR.search(r.get("title") or "")]
        except Exception as exc:
            log(f"could not read the economic calendar ({type(exc).__name__}); keeping the last one")
        today = now.astimezone(ET).date()
        by_day = dict(got.get("earnings") or {})
        for day in (today, _next_session(today)):
            try:
                rows = earnings(day) if earnings else _reporting(day)
                by_day[day.isoformat()] = {str(r["ticker"]).upper(): {"when": r.get("when"), "eps": r.get("eps_forecast")}
                                           for r in rows if r.get("ticker")}
            except Exception as exc:
                log(f"could not read the earnings calendar for {day} ({type(exc).__name__}); keeping the last one")
        got["earnings"] = {d: v for d, v in by_day.items() if d >= today.isoformat()}
        state["events"] = got
    return state.get("events") or {}


def upcoming(now: datetime, held: list[dict], events: dict) -> list[dict]:
    """What is scheduled for what is held: each row has a `key` (once per event), a plain
    `text`, and `review` = the wake-up is due now. Also what the phone page lists."""
    from .journal import is_crypto

    if not events or not held:
        return []
    et = now.astimezone(ET)
    today, nxt = et.date(), _next_session(et.date())
    last_hour = regular_session(now) and et.hour == REVIEW_HOUR
    out = []
    for h in held:
        t = h["ticker"]
        if is_crypto(t) or t in FUNDS:
            continue
        for day in (today, nxt):
            e = ((events.get("earnings") or {}).get(day.isoformat()) or {}).get(t)
            when = (e or {}).get("when") or "time not given"
            # Already out (before today's open), or tomorrow afternoon's question (after tomorrow's close).
            if not e or (day == today and when == "before the open") or (day == nxt and when == "after the close"):
                continue
            on = "today" if day == today else "on " + day.strftime("%a %d %b")
            out.append({"key": f"earn:{t}:{day.isoformat()}", "review": last_hour,
                        "text": f"{t} reports earnings {when if when != 'time not given' else '(time not given)'} {on}"
                                + (f" (EPS expected {e['eps']})" if e.get("eps") else "")
                                + ": decide before the close whether to hold through it or sell, and say which in "
                                  "the RUN line"})
    open_next = datetime(nxt.year, nxt.month, nxt.day, 9, 30, tzinfo=ET)
    by_time: dict = {}
    for r in events.get("releases") or []:
        at = _when(r.get("at"))
        if at and at > now:
            by_time.setdefault(at, []).append(r)
    for at in sorted(by_time):
        rows = by_time[at]
        in_session = at.astimezone(ET).date() == today and regular_session(at)
        if in_session:
            review = regular_session(now) and EVENT_AHEAD[0] <= at - now <= EVENT_AHEAD[1]
        elif at <= open_next:
            review = last_hour                       # out before the next open: the review is this afternoon
        else:
            review = False
        first = rows[0]
        names = ", ".join(dict.fromkeys(r["title"] for r in rows))[:80]
        out.append({"key": f"macro:{at.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M')}", "review": review,
                    "market": True,
                    "text": f"market: {names} is due {at.astimezone(ET).strftime('%a %I:%M %p ET')}"
                            + (f" (forecast {first['forecast']}, previous {first.get('previous') or '-'})"
                               if first.get("forecast") else "")
                            + ": check every stop and how much is at risk before it; no new positions in the 15 "
                              "minutes before a release"})
    return out


def pre_events(state: dict, now: datetime, held: list[dict], events: dict) -> list[str]:
    """EVENT: one review before each scheduled event, while something is held."""
    out = []
    for row in upcoming(now, held, events):
        if row["review"] and row["key"] not in state.setdefault("evented", []):
            state["evented"] = (state["evented"] + [row["key"]])[-60:]
            out.append("EVENT: " + row["text"])
    return out


# --- firing -----------------------------------------------------------------------

def phone(title: str, text: str, push=None) -> None:
    """A push to the owner's phone (ntfy), if alerts are set up. Role and verb only:
    ntfy topics are not private, so no amounts or account numbers."""
    from . import notify

    topic = notify.topic_from_env()
    if not topic:
        return
    try:
        (push or notify._post)(notify.NTFY_URL.format(topic=topic), text.encode("utf-8"),
                               {"Title": title, "Priority": "high", "Tags": "warning"})
    except Exception as exc:
        log(f"could not alert the phone ({type(exc).__name__})")


def name_words(ticker: str, name: str = "") -> list[str]:
    """Words that mark a headline as about THIS company: the ticker, the first real word
    of its name, and known brands. Finnhub tags market-wide stories ("Dow jumps 1,500
    points") with every big ticker; three such wake-ups were wasted on 2026-11-04."""
    words = [ticker.upper()] + ALIASES.get(ticker.upper(), [])
    for w in re.findall(r"[A-Za-z][A-Za-z&'.-]+", name or ""):
        if w.lower().strip(".") not in NAME_SKIP and len(w) >= 3:
            words.append(w.strip("."))
            break
    return words


def about_company(title: str, words: list[str]) -> bool:
    for w in words:
        flags = 0 if w.isupper() and len(w) <= 5 else re.I     # a ticker must match in capitals
        if re.search(rf"(?<![A-Za-z]){re.escape(w)}(?![A-Za-z])", title or "", flags):
            return True
    return False


def _clean_headline(title: str) -> str:
    return (title or "").replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-helium:generateContent"


def triage_headline(title: str, ticker: str, poster=None) -> bool:
    """Optional Gemini Helium gatekeeper for NEWS wake-ups. Returns True when unconfigured
    or on any error/timeout; suppresses ONLY on an explicit 'NO' answer."""
    from . import gemini

    key = gemini.api_key()
    if not key and poster is None:
        return True
    prompt = (
        f"Ticker: {ticker}\nHeadline: {_clean_headline(title)}\n"
        f"Is this a genuine corporate/market-moving event ABOUT THIS COMPANY ITSELF ({ticker}) — "
        f"such as its own earnings, guidance, merger/deal, FDA/trial, SEC filing, major contract, "
        f"executive change, or an analyst upgrade/downgrade ON {ticker} — rather than an analyst "
        "note/price target issued BY this bank/brokerage about ANOTHER company, market-wide "
        "commentary, opinion, clickbait, listicle, or noise? Reply ONLY YES or NO."
    )
    try:
        if poster is not None:
            reply = str(poster(prompt) or "")
        else:
            url = gemini.endpoint() if os.environ.get(gemini.MODEL_VAR, "").strip() else GEMINI_URL
            reply = gemini.generate(
                prompt,
                max_tokens=16,
                temperature=0.0,
                thinking_budget=0,
                timeout=8,
                url=url,
                key=key,
            )
        word = reply.strip().upper().split()[0] if reply.strip() else ""
        return word != "NO"
    except Exception:
        return True


OPTION_CONTRACT_RE = re.compile(r"^([A-Z]{1,6})(\d{6})([CP])(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?$")


def option_positions(memory: dict) -> list[dict]:
    """Parse open option/spread contracts from trade memory so underlying moves can be guarded."""
    out = []
    seen = set()
    for lot in (memory or {}).get("open") or []:
        contract = str(lot.get("ticker") or "").upper().strip()
        if not contract or contract in seen:
            continue
        m = OPTION_CONTRACT_RE.match(contract)
        if not m:
            continue
        seen.add(contract)
        out.append({
            "contract": contract,
            "underlying": m.group(1),
            "expiry": m.group(2),
            "kind": m.group(3),
            "long_strike": float(m.group(4)),
            "short_strike": float(m.group(5)) if m.group(5) else None,
        })
    return out


def option_events(state: dict, now: datetime, options: list[dict], quote,
                  ranges: dict | None = None) -> list[str]:
    """Minute-by-minute underlying price protection for open options and vertical spreads."""
    if not options or not regular_session(now):
        return []
    day = now.astimezone(ET).date().isoformat()
    if state.get("option_day") != day:
        state["option_day"] = day
        state["optioned"] = []
    done = set(state.get("optioned") or [])
    events: list[str] = []
    cache: dict[str, dict | None] = {}
    for opt in options:
        c = opt["contract"]
        if c in done:
            continue
        u = opt["underlying"]
        if u not in cache:
            try:
                cache[u] = _fresh(quote(u), now)
            except Exception:
                cache[u] = None
        q = cache[u]
        if not q:
            continue
        px, chg = q["price"], q.get("day_change")
        short_k = opt["short_strike"]
        if short_k is not None:
            breached = (opt["kind"] == "C" and px >= short_k) or (opt["kind"] == "P" and px <= short_k)
            if breached:
                done.add(c)
                events.append(f"OPTION: {c}: {u} at {px:.2f} reached short strike {short_k:g} — review spread/assignment risk")
                continue
        if chg is not None:
            atr = float((ranges or {}).get(u) or 0.02)
            bar = max(0.04, 2.0 * atr)
            against = (opt["kind"] == "C" and chg <= -bar) or (opt["kind"] == "P" and chg >= bar)
            if against:
                done.add(c)
                events.append(f"OPTION: {c}: {u} moved {chg:+.1%} against your {opt['kind']} position — review premium stop")
    state["optioned"] = sorted(done)[-40:]
    return events


def material(title: str) -> bool:
    """Does the headline report something that can move the price? Of the first 28
    wake-ups about 20 were headlines, most of them comparisons ("Oracle vs. Alphabet:
    which is the better stock"), blog round-ups and fund-flow notes. The hourly run
    reads the news anyway; only an event is worth a run of its own."""
    clean = _clean_headline(title)
    return bool(MATERIAL.search(clean)) and not NOISE.search(clean)


def message(events: list[str], now: datetime) -> str:
    head = f"StockSage watcher, {now.astimezone(ET).strftime('%a %I:%M %p ET')}. Wake-up reason(s):"
    return "\n".join([head, *("- " + e for e in events),
                      "Check these positions first (live quotes and news), then run as usual."])


def _utc(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def note(line: str, post=None, state: dict | None = None, now: datetime | None = None) -> bool:
    """Put the watcher's activity in the trade notes file, where the owner's
    dashboard and phone report read it. Skipped in tests (post injected) and
    never fatal: the watcher keeps watching if Drive is unreachable."""
    if post is not None:
        return True
    try:
        from .journal import append_note

        append_note(line[:600])
        _drive_ok(state, now, "note write")
        return True
    except Exception as exc:
        _drive_fail(state, now, "record the note in Drive", exc)
        return False


def heartbeat(state: dict, now: datetime, memory: dict, force: bool = False) -> None:
    """A WATCH line when the watcher starts and every two hours while it watches."""
    last = state.get("last_heartbeat")
    if not force and last and now - datetime.fromisoformat(last) < HEARTBEAT:
        return
    if not force and not stock_hours(now):
        return
    held = ", ".join(h["ticker"] for h in holdings(memory)) or "nothing held"
    day = now.astimezone(ET).date().isoformat()
    fires = state.get("fires_today", 0) if state.get("fires_day") == day else 0
    ok = note(f"WATCH | {_utc(now)} | {'started, ' if force else ''}watching {held} | {fires} wake-up(s) today",
              state=state, now=now)
    # The watchdog reads these lines to know the watcher is alive: one that did not reach
    # Drive is tried again in ten minutes, not in two hours.
    state["last_heartbeat"] = (now if ok else now - HEARTBEAT + timedelta(minutes=10)).isoformat()


def pulse(state: dict, now: datetime, publish=None) -> bool:
    """Overwrite the small pulse file in Drive every `PULSE` while stocks can trade, so the
    trader's hourly run (and the watchdog) can tell within 20 minutes that this computer
    has gone dark. Never fatal; a failed write is tried again in two minutes."""
    last = state.get("last_pulse")
    if not stock_hours(now) or (last and now - datetime.fromisoformat(last) < PULSE):
        return False
    try:
        if publish is None:
            from .drive_api import publish_text as publish
        from .journal import PULSE_NAME

        publish(PULSE_NAME, _utc(now))
        state["last_pulse"] = now.isoformat()
        _drive_ok(state, now, "pulse write")
        return True
    except Exception as exc:
        _drive_fail(state, now, "write the pulse to Drive", exc)
        state["last_pulse"] = (now - PULSE + timedelta(minutes=2)).isoformat()
        return False


def _post(url: str, token: str, body: dict) -> dict:
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Authorization": f"Bearer {token}", "anthropic-beta": BETA, "anthropic-version": "2023-06-01",
        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def fire(text: str, post=None) -> dict:
    url, token = os.environ.get(URL_VAR, "").strip(), os.environ.get(TOKEN_VAR, "").strip()
    if not url or not token:
        raise RuntimeError("the trader's API trigger is not set up (run .\\start.bat keys)")
    if not url.startswith("https://api.anthropic.com/") or not url.rstrip("/").endswith("/fire"):
        raise RuntimeError("the saved fire URL does not look like the routine's /fire endpoint")
    return (post or _post)(url, token, {"text": text[:4000]})


def _tradable_now(held: list[dict]) -> set[str]:
    """What can be sold outside 9:30-4:00: crypto, and stock positions of a whole share or
    more (extended hours take whole shares only)."""
    from .journal import is_crypto

    return {h["ticker"] for h in held if is_crypto(h["ticker"]) or (h.get("shares") or 0) >= 1}


def _can_trade_now(held: list[dict]) -> bool:
    return bool(_tradable_now(held))


def _event_ticker(event: str) -> str | None:
    m = re.match(r"(?:MOVE|DROP|TARGET|NEWS|STOP|NEAR|HALFWAY|ENTRY|EVENT|GIVEBACK|SETUP): ([A-Z][A-Z0-9.\-]*)"
                 r"(?![a-z])", event)
    return m.group(1) if m else None


def _when(value) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def quiet_run(now: datetime) -> datetime | None:
    """The scheduled :35 run whose quiet window `now` is in, or None."""
    utc = now.astimezone(timezone.utc)
    if utc.weekday() >= 5:
        return None
    run = utc.replace(minute=SCHEDULED_MINUTE, second=0, microsecond=0)
    for r in (run - timedelta(hours=1), run, run + timedelta(hours=1)):
        if 12 <= r.hour <= 23 and (timedelta(0) <= r - utc <= timedelta(minutes=QUIET_BEFORE)
                                   or timedelta(0) <= utc - r <= timedelta(minutes=QUIET_AFTER)):
            return r
    return None


def scheduled_run_late(now: datetime, memory: dict) -> bool:
    """A STOP or LIMIT waits for the scheduled run only until `URGENT_WAIT` past :35. Runs
    write their RUN line 2-7 minutes after :35 (measured 2026-11-23 over ~190 runs); one
    that has not by then started late or not at all (AMD's stop waited 13 minutes for a
    run that started 12 minutes late on 2026-11-13), so the stop is not held any longer."""
    r = quiet_run(now)
    if r is None or now.astimezone(timezone.utc) - r < URGENT_WAIT:
        return False
    ran = _when((memory.get("trader") or {}).get("last_run"))
    return not (ran and ran >= r)


def scheduled_run_done(now: datetime, memory: dict) -> bool:
    """In the quiet minutes AFTER a scheduled run: has that run already written its RUN
    line? Then it is over, a wake-up cannot overlap it, and a stop touched since has
    nobody looking at it until the quiet window ends."""
    utc = now.astimezone(timezone.utc)
    run = utc.replace(minute=SCHEDULED_MINUTE, second=0, microsecond=0)
    if run > utc:
        run -= timedelta(hours=1)
    if run.weekday() >= 5 or not 12 <= run.hour <= 23 or utc - run > timedelta(minutes=QUIET_AFTER):
        return False
    ran = _when((memory.get("trader") or {}).get("last_run"))
    return bool(ran and ran >= run)


OFFLINE_GRACE = timedelta(minutes=15)
OFFLINE_ALERT_KINDS = ("NEAR", "TARGET", "GIVEBACK", "HALFWAY")


def trader_offline(now: datetime, memory: dict, state: dict | None = None) -> tuple[bool, str]:
    """True when the cloud trader appears offline (manual outage window, missed scheduled
    :35 run by 15+ minutes during trader hours, or unanswered wake-up 15+ minutes old).
    Returns False when no baseline `last_run` exists so minimal fixtures keep normal flow."""
    state = state or {}
    until = _when(state.get("outage_until"))
    if until is not None and now < until:
        return True, f"outage mode until {until.astimezone(ET).strftime('%a %I:%M %p ET')}"
    last_run = _when((memory.get("trader") or {}).get("last_run"))
    if last_run is None:
        return False, ""
    utc = now.astimezone(timezone.utc)
    slot = utc.replace(minute=SCHEDULED_MINUTE, second=0, microsecond=0)
    if slot > utc:
        slot -= timedelta(hours=1)
    if slot.weekday() < 5 and 12 <= slot.hour <= 23 and utc - slot >= OFFLINE_GRACE and last_run < slot:
        return True, f"missed {slot.astimezone(ET).strftime('%I:%M %p ET').lstrip('0')} scheduled run"
    fired = _when(state.get("last_fire"))
    if fired is not None and OFFLINE_GRACE <= now - fired <= timedelta(hours=6) and last_run < fired:
        return True, "last wake-up unanswered"
    return False, ""


def _self_checks(state: dict, now: datetime, memory: dict, push=None) -> None:
    """The watcher's own failures go to the owner's phone, because a fractional position
    has no other stop: (1) no stock price for ten minutes in the session, once a day;
    (2) a STOP or LIMIT that no trader run has followed (the wake-up did not go out, the
    routine is out of usage, its connector is signed out...), once per event."""
    day = now.astimezone(ET).date().isoformat()
    if state.get("quote_fail", 0) >= QUOTE_FAIL_TICKS and state.get("quote_alert_day") != day:
        state["quote_alert_day"] = day
        log(f"no stock price for {state['quote_fail']} minutes: stops are not being watched")
        phone("StockSage: the watcher cannot get prices", "The watcher has had no stock prices for "
              f"{state['quote_fail']} minutes, so it cannot see a stop being touched. The hourly trader still "
              "checks stops on each run. If this repeats, the price key may have expired.", push)
    waiting = state.get("urgent")
    if waiting:
        seen, due = _when(waiting.get("at")), _when(waiting.get("due"))
        ran = _when((memory.get("trader") or {}).get("last_run"))
        if not seen or not due or (ran and ran > seen):
            state.pop("urgent", None)
        elif now >= due:
            state.pop("urgent", None)
            minutes = int((now - seen).total_seconds() // 60)
            log(f"a stop or the daily limit was hit {minutes} minutes ago and no trader run has followed")
            phone("StockSage: the trader did not answer", "A stop or the daily loss limit was hit in the agentic "
                  f"account {minutes} minutes ago and the trader has not run since. Open Robinhood and look at "
                  "that account yourself.", push)


def follow_up(state: dict, now: datetime, quote, crypto_quote, post=None) -> list[str]:
    """Grade the watcher's own wake-ups: about an hour after each one, write an AFTER
    line with every named ticker's price then and now. The journal's scorecard reads
    it. Never fatal, never a wake-up; a check that cannot get a price is dropped after
    three hours."""
    from .journal import is_crypto

    written, waiting = [], []
    for f in state.get("followups") or []:
        at = _when(f.get("iso"))
        if at is None or not f.get("prices"):
            continue
        if now - at < FOLLOW_AFTER:
            waiting.append(f)
            continue
        pairs = []
        for t, then in f["prices"].items():
            try:
                if is_crypto(t):
                    price = crypto_quote(t)
                else:
                    price = (quote(t) or {}).get("price")
            except Exception:
                price = None
            if price and then:
                pairs.append(f"{t} {then:.6g} {price:.6g}")
        gave_up = now - at >= FOLLOW_GIVE_UP
        if len(pairs) < len(f["prices"]) and not gave_up:
            waiting.append(f)
            continue
        if pairs:
            line = f"AFTER | {f['at']} | {int((now - at).total_seconds() // 60)} | " + "; ".join(pairs)
            if note(line, post=post) or gave_up:
                written.append(line)
            else:
                waiting.append(f)
    state["followups"] = waiting[-20:]
    return written


def reask_stops(state: dict, now: datetime, memory: dict, push=None) -> list[str]:
    """A STOP that was answered by a run which could not see the account is not answered.
    On 2026-11-13 a Claude outage took the trader's broker connection away: the run woken
    for a touched stop wrote a RUN line with no account value and ended, and because a
    stop speaks once per level a day nothing asked again until the next hourly run. When
    the latest run is blind (memory `trader.blind`) and came after the last wake-up, each
    stop said today is un-said once the cooldown has passed, so `check` asks again while
    the price is still at or under it. At most REASK_CAP times per stop level a day."""
    trader = memory.get("trader") or {}
    said = state.get("stopped") or []
    ran, fired = _when(trader.get("last_run")), _when(state.get("last_fire"))
    if not trader.get("blind") or not said or not ran or not fired:
        return []
    # RUN lines carry minutes only: a run written in the minute of the wake-up came after it
    if ran < fired.replace(second=0, microsecond=0) or now - fired < COOLDOWN:
        return []
    asked = state.setdefault("stop_reasks", {})
    again = [k for k in said if asked.get(k, 0) < REASK_CAP]
    if not again:
        return []
    for key in again:
        asked[key] = asked.get(key, 0) + 1
    state["stopped"] = [k for k in said if k not in again]
    names = ", ".join(k.split("@")[0] for k in again)
    log(f"the run that answered could not see the account: asking again about {names}")
    if any(asked[k] == 1 for k in again):
        phone("StockSage: the trader could not act", "A stop was touched in the agentic account and the run "
              "that answered could not reach the broker. The trader is being asked again. Open Robinhood "
              "and look at that account yourself.", push)
    return again


def tick(state: dict, now: datetime, *, quote, crypto_quote, news, memory: dict, post=None,
         push=None, names=None, ranges: dict | None = None, events: dict | None = None,
         kinds=None, dividend=None, triage=None) -> str | None:
    """One check. Returns the message that was sent, or None. `events` is the calendar
    packet from read_events (None: no pre-event reviews). `kinds` is only for the
    scenario lab, which replays older trigger sets on the same prices: the wake-up kinds
    allowed to speak. STOP and LIMIT cannot be switched off this way or any other."""
    from .journal import is_crypto

    held = holdings(memory)
    tuned = tuning(memory)
    scheduled = events
    reask_stops(state, now, memory, push)
    events = check(state, now, held, quote, crypto_quote, news, account=account_view(memory, now), names=names,
                   ranges=ranges, tuned=tuned, triage=triage)
    state["checked"] = now.isoformat()
    try:                                        # the wider view must never cost a STOP its wake-up
        events += entry_events(state, now, memory, held, quote, crypto_quote)
        events += pre_events(state, now, held, scheduled or {})
        events += setup_events(state, now, memory, held, quote, dividend)
        events += option_events(state, now, option_positions(memory), quote, ranges=ranges)
    except Exception as exc:
        log(f"idea and calendar checks failed ({type(exc).__name__}: {exc})")
    if kinds is not None:
        events = [e for e in events if e.startswith(URGENT) or e.split(":", 1)[0] in kinds]
    if not near_scheduled_run(now):
        state.pop("held_said", None)
    _self_checks(state, now, memory, push)
    try:
        follow_up(state, now, quote, crypto_quote, post=post)
    except Exception as exc:                    # grading must never cost a wake-up
        log(f"wake-up price check failed ({type(exc).__name__})")
    if events and not regular_session(now):
        # Outside 9:30-4:00 a fractional stock position cannot be sold: a wake-up about it
        # can only look, so it is left to the next scheduled run. Decided per position
        # (one whole-share holding used to let every other position's headlines through).
        can = _tradable_now(held) | {t for t in map(_event_ticker, events) if t and is_crypto(t)}
        later = [e for e in events if not e.startswith(URGENT)
                 and (_event_ticker(e) not in can if _event_ticker(e) else not can)]
        if later:
            log("outside 9:30-4:00 and these cannot be traded now (fractional shares): left to the next "
                "scheduled run: " + "; ".join(later))
            events = [e for e in events if e not in later]
    day = now.astimezone(ET).date().isoformat()
    is_offline, offline_why = trader_offline(now, memory, state)
    if any(e.startswith("STOP") for e in events):
        if is_offline:
            tickers = [t for t in (_event_ticker(e) for e in events if e.startswith("STOP")) if t]
            who = ", ".join(dict.fromkeys(tickers)) or "a holding"
            phone("StockSage: STOP touched (trader offline)",
                  f"STOP touched on {who} and the cloud trader is offline ({offline_why}). "
                  "Open Robinhood to handle the agentic account yourself.", push)
        else:
            phone("StockSage: a stop was touched", "A position in the agentic account touched the stop the trader "
                  "set. The trader is being woken to act on it.", push)
    if any(e.startswith("LIMIT") for e in events):
        log(events[0])
        if is_offline:
            phone("StockSage: daily loss limit (trader offline)",
                  f"Daily loss limit hit while the cloud trader is offline ({offline_why}). "
                  "Open Robinhood and check the agentic account yourself.", push)
        else:
            phone("StockSage: daily loss limit", "The agentic account hit its daily loss limit. The trader is being "
                  "told: no new buys today, exits and stops only. Your switch: Robinhood trade approvals ON.", push)
    if is_offline and events:
        if state.get("offline_day") != day:
            state["offline_day"] = day
            state["offline_notified"] = []
        notified = state.setdefault("offline_notified", [])
        for ev in events:
            kind = ev.split(":", 1)[0]
            t = _event_ticker(ev)
            if kind not in OFFLINE_ALERT_KINDS or not t:
                continue
            key = f"{t}:{kind}"
            if key in notified:
                continue
            notified.append(key)
            state["offline_notified"] = notified[-50:]
            phone(f"StockSage: {kind} on {t} (trader offline)",
                  f"{t} triggered {kind} while the cloud trader is offline ({offline_why}). "
                  "Check your StockSage phone page or Robinhood.", push)
    if any(e.startswith(URGENT) for e in events) and not state.get("urgent"):
        wait = ANSWER_WITHIN_QUIET if near_scheduled_run(now) else ANSWER_WITHIN
        state["urgent"] = {"at": now.isoformat(), "due": (now + wait).isoformat()}
    pending = state.get("pending", []) + events
    owned = {h["ticker"] for h in held}
    sold = [e for e in pending if e.startswith("STOP") and _event_ticker(e) not in owned]
    if sold:                                    # a held-back stop the trader has since sold: nothing to wake for
        pending = [e for e in pending if e not in sold]
        log("no longer held, so no wake-up: " + "; ".join(sold))
        if not any(e.startswith(URGENT) for e in pending):
            state.pop("urgent", None)
        state["pending"] = pending
    if not pending:
        return None
    news_only = all(e.startswith("NEWS") for e in pending)
    news_fires = state.get("news_fires", 0) if state.get("news_fires_day") == day else 0
    news_cap = min(NEWS_CAP, int(tuned.get("NEWS_CAP", NEWS_CAP)))    # the scorecard can only lower it
    if news_only and news_fires >= news_cap:
        # Headlines may not use up the day's wake-ups: the hourly run reads the news anyway.
        # Said once per headline a day: the 5-minute news look finds the same headline again
        # (2026-12-08: one Comcast headline was logged 16 times).
        if state.get("capped_day") != day:
            state.update(capped_day=day, capped_said=[])
        fresh = [e for e in events if e[:120] not in state["capped_said"]]
        if fresh:
            state["capped_said"] = (state["capped_said"] + [e[:120] for e in fresh])[-60:]
            log(f"headline allowance of {news_cap} wake-ups used today: left to the next scheduled run: "
                + "; ".join(fresh))
        state["pending"] = []
        return None
    urgent = any(e.startswith(URGENT) for e in pending)
    ok, why = may_fire(state, now, urgent=urgent)
    if not ok and urgent and scheduled_run_done(now, memory):
        # The scheduled run has written its RUN line, so it is over: a stop or the daily
        # limit does not wait out the rest of the quiet window (it used to, up to 15 minutes).
        ok = True
        log("the scheduled run has finished: not waiting out the quiet window")
    elif not ok and urgent and near_scheduled_run(now) and scheduled_run_late(now, memory):
        ok = True
        log(f"the scheduled run has not answered {int(URGENT_WAIT.total_seconds() // 60)} minutes after :35: "
            "not holding the stop for it any longer")
    if not ok:
        if near_scheduled_run(now):
            # Said once per quiet window: a HALFWAY or ENTRY that is asked again after the run
            # comes back every minute until then (the lab counted 25 log lines for one event).
            said = state.setdefault("held_said", [])
            fresh = [e for e in events if e.split(" at ")[0][:40] not in said]
            if fresh:
                state["held_said"] = (said + [e.split(" at ")[0][:40] for e in fresh])[-40:]
                log(f"held back (scheduled run covers it): {'; '.join(fresh)}")
            # the scheduled run sees the same prices; a LIMIT is still sent once it has run
            state["pending"] = [e for e in pending if e.startswith(URGENT)][-5:]
            # HALFWAY is said once per level, not once a day: one dropped here was never
            # said, so it is asked again after the run unless the run raised the stop.
            unsaid = {_event_ticker(e) for e in pending if e.startswith("HALFWAY")}
            if unsaid:
                state["halfway"] = [k for k in state.get("halfway") or [] if k.split("@")[0] not in unsaid]
            # The same for an idea's entry: the scheduled run does not know it was reached.
            unasked = {_event_ticker(e) for e in pending if e.startswith("ENTRY")}
            if unasked:
                state["entered"] = [k for k in state.get("entered") or [] if k.split("@")[0] not in unasked]
            # A setup and a giveback likewise: asked again after the run if they still hold.
            unset = {_event_ticker(e) for e in pending if e.startswith("SETUP")}
            if unset:
                state["setup_said"] = [t for t in state.get("setup_said") or [] if t not in unset]
            ungiven = {_event_ticker(e) for e in pending if e.startswith("GIVEBACK")}
            if ungiven:
                state["gave_back"] = {k: v for k, v in (state.get("gave_back") or {}).items()
                                      if k.split("@")[0] not in ungiven}
        else:
            state["pending"] = pending[-10:]
            log(f"waiting to wake the trader ({why}): {'; '.join(events) or 'earlier events'}")
        return None
    text = message(pending, now)
    try:
        fire(text, post=post)
    except Exception as exc:
        state["pending"] = pending[-10:]
        log(f"could not wake the trader: {exc}")
        return None
    state["fires_today"] = state.get("fires_today", 0) + 1 if state.get("fires_day") == day else 1
    state.update(fires_day=day, last_fire=now.isoformat(), pending=[])
    if news_only:
        state.update(news_fires_day=day, news_fires=news_fires + 1)
    if all(e.startswith("SETUP") for e in pending):
        state.update(setup_fires_day=day,
                     setup_fires=(state.get("setup_fires", 0) if state.get("setup_fires_day") == day else 0) + 1)
    if all(e.startswith("ENTRY") for e in pending):
        state.update(entry_fires_day=day,
                     entry_fires=(state.get("entry_fires", 0) if state.get("entry_fires_day") == day else 0) + 1)
    if urgent:                                 # the clock for an answer runs from the wake-up that went out
        state["urgent"] = {"at": now.isoformat(), "due": (now + ANSWER_WITHIN).isoformat()}
    log(f"woke the trader: {'; '.join(pending)}")
    note(f"WAKE | {_utc(now)} | " + "; ".join(pending), post=post)
    seen_at = state.get("last_price") or {}
    named = {_event_ticker(e) or "SPY" for e in pending}
    then = {t: seen_at[t] for t in sorted(named) if seen_at.get(t)}
    if then:                                    # the price check that will grade this wake-up
        state["followups"] = (state.get("followups") or []) + [{"at": _utc(now), "iso": now.isoformat(),
                                                                "prices": then}]
    return text


def yahoo_quote(symbol: str, fetch=None) -> dict | None:
    """The latest trade INCLUDING pre-market and after-hours, from Yahoo's chart (no key, no
    account). The free Finnhub quote stops at the 4:00 PM close: on 2026-11-16 it read TSN
    63.95 at 4:51 and at 5:51 PM while the stock traded 63.80. Same shape as finnhub.quote;
    `day_change` is against the previous regular close, as during the day. None when unknown."""
    import urllib.request

    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol.upper()}"
           "?interval=1m&range=1d&includePrePost=true")
    try:
        if fetch is None:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
        else:
            data = fetch(url)
        res = data["chart"]["result"][0]
        meta = res.get("meta") or {}
        stamps = res.get("timestamp") or []
        closes = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
        last = [(s, c) for s, c in zip(stamps, closes) if c]
        if not last:
            return None
        at, price = last[-1]
        prev = float(meta.get("previousClose") or meta.get("chartPreviousClose") or 0) or None
        day = datetime.fromtimestamp(int(at), tz=timezone.utc).astimezone(ET).date().isoformat()
        before = [c for d, c, _adj in yahoo_daily(symbol, fetch) if d < day]
        if before:                              # before 9:30 the chart's previousClose is two sessions old
            prev = before[-1]
        return {"symbol": symbol.upper(), "price": round(float(price), 4), "prev_close": prev,
                "day_change": round(float(price) / prev - 1, 4) if prev else 0.0,
                "at": datetime.fromtimestamp(int(at), tz=timezone.utc).isoformat(), "source": "yahoo"}
    except Exception:
        return None


_DAILY: dict = {}
DAILY_KEEP = 30 * 60                            # seconds a symbol's daily closes are kept


def yahoo_daily(symbol: str, fetch=None) -> list[tuple[str, float, float]]:
    """(ET date, close, dividend-adjusted close) for the last sessions from Yahoo's daily
    chart, oldest first; [] when unknown. Two jobs: the true previous close before 9:30 AM
    (on 2026-11-24 and 11-25 the 1-minute chart's previousClose was two sessions old, so
    the watcher woke the trader for "SPY +4.0%" while SPY was down 0.7%), and the dividend
    taken off a stock on its ex-date (dividend_factor). Kept DAILY_KEEP when live."""
    import time
    import urllib.request

    sym = symbol.upper()
    hit = _DAILY.get(sym)
    if fetch is None and hit and time.monotonic() - hit[0] < DAILY_KEEP:
        return hit[1]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=10d"
    try:
        if fetch is None:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
        else:
            data = fetch(url)
        res = data["chart"]["result"][0]
        ind = res.get("indicators") or {}
        closes = (ind.get("quote") or [{}])[0].get("close") or []
        adj = (ind.get("adjclose") or [{}])[0].get("adjclose") or closes
        rows = [(datetime.fromtimestamp(int(s), tz=timezone.utc).astimezone(ET).date().isoformat(),
                 float(c), float(a or c))
                for s, c, a in zip(res.get("timestamp") or [], closes, adj) if c]
    except Exception:
        return []
    if fetch is None and rows:
        _DAILY[sym] = (time.monotonic(), rows)
    return rows


def dividend_factor(symbol: str, now: datetime, fetch=None) -> float:
    """1.0, or below it on a stock's ex-dividend day: the previous close as adjusted for the
    dividend over the raw one. On 2026-11-24 Costco's dividend came off its price and a
    SETUP called it a 1.7% dip while the stock was up 1.1% on the adjusted close."""
    day = now.astimezone(ET).date().isoformat()
    before = [(c, a) for d, c, a in yahoo_daily(symbol, fetch) if d < day]
    if not before or not before[-1][0]:
        return 1.0
    close, adj = before[-1]
    factor = adj / close
    return factor if 0.5 < factor < 0.999 else 1.0


def session_quote(t: str, now: datetime, finnhub_quote, yahoo=None) -> dict | None:
    """Finnhub in the regular session; outside it Yahoo first (it carries pre-market and
    after-hours trades), Finnhub when Yahoo has nothing."""
    if not regular_session(now):
        q = (yahoo or yahoo_quote)(t)
        if q:
            return q
    return finnhub_quote(t)


def _sources():
    from . import finnhub

    def quote(t):
        return session_quote(t, datetime.now(timezone.utc), finnhub.quote)

    def news(t):
        return finnhub.company_news(t, days=1)

    return quote, crypto_price, news


def _names(state: dict):
    """Company names from Finnhub, looked up once per ticker and kept in the state file."""
    from . import finnhub

    cache = state.setdefault("names", {})

    def name(t):
        if t not in cache:
            try:
                cache[t] = finnhub.company_name(t)
            except Exception:
                return ""                       # try again next time
        return cache[t]

    return name


ROLE_VAR = "STOCKSAGE_WATCHER_ROLE"
STANDBY_AFTER = timedelta(minutes=10)     # the main watcher's pulse this old: the standby speaks
STANDBY_READ = timedelta(minutes=2)       # how often the standby reads the main watcher's pulse


def is_standby() -> bool:
    """A second watcher on another computer (owner's choice 2026-11-23: a second computer,
    e.g. a spare laptop). It never has a broker login and stays silent while the main watcher's pulse
    in Drive is fresh, so the trader is never woken twice for the same thing."""
    return os.environ.get(ROLE_VAR, "").strip().lower() == "standby"


def primary_silent(state: dict, now: datetime, reader=None) -> bool:
    """Is the main watcher silent, so the standby should watch? Only in stock hours, judged
    from the pulse file (written every 5 minutes) and never before 7:10 AM ET, so the
    morning's first pulse has time to land. A pulse that cannot be read keeps the last
    answer: an unreadable Drive is no proof that the main computer is dark."""
    if not stock_hours(now):
        return False
    last_read = state.get("primary_read")
    if reader is not None or not last_read or now - datetime.fromisoformat(last_read) >= STANDBY_READ:
        try:
            if reader is None:
                from .drive_api import read_drive_text as reader
            from .journal import PULSE_NAME

            state["primary_pulse"] = (reader(PULSE_NAME) or "").strip()
            state["primary_read"] = now.isoformat()
            _drive_ok(state, now, "standby pulse read")
        except Exception as exc:
            _drive_fail(state, now, "standby: read the main watcher's pulse", exc)
            return bool(state.get("standing_in"))
    from .journal import _ts

    pulse_at = _ts(state.get("primary_pulse")) if state.get("primary_pulse") else None
    opened = now.astimezone(ET).replace(hour=7, minute=0, second=0, microsecond=0)
    ref = max(pulse_at, opened) if pulse_at else opened
    return now - ref > STANDBY_AFTER


def standby_gate(state: dict, now: datetime, reader=None, push=None) -> bool:
    """True when this standby watcher should check this minute; says each change once."""
    silent = primary_silent(state, now, reader=reader)
    was = bool(state.get("standing_in"))
    if silent and not was:
        state["standing_in"] = now.isoformat()
        state.pop("memory_read", None)          # read the trade memory fresh before the first check
        log("standby: the main watcher has been silent for 10 minutes: watching in its place")
        day = now.astimezone(ET).date().isoformat()
        if state.get("standby_told") != day:
            state["standby_told"] = day
            phone("StockSage: the standby watcher took over",
                  "The main computer's watcher has gone quiet; the standby is watching the trader's positions.",
                  push=push)
    elif not silent and was:
        state.pop("standing_in", None)
        log("standby: the main watcher is back: standing by")
    return silent


def run_once(memory_reader=None) -> str | None:
    from .envfile import load_env

    load_env()
    state = load_state()
    now = datetime.now(timezone.utc)
    if is_standby() and not standby_gate(state, now):
        save_state(state)
        return None
    quote, cq, news = _sources()
    if state.get("urgent"):
        state.pop("memory_read", None)          # waiting for the trader's answer: look for its run every minute
    memory = read_memory(state, now, reader=memory_reader)
    try:
        scheduled = read_events(state, now)
    except Exception as exc:                    # a calendar must never stop a check
        log(f"calendars not read ({type(exc).__name__})")
        scheduled = state.get("events") or {}
    sent = tick(state, now, quote=quote, crypto_quote=cq, news=news, memory=memory, names=_names(state),
                ranges=read_ranges(state, now), events=scheduled, dividend=dividend_factor)
    heartbeat(state, now, memory, force=state.pop("starting", False))
    if not is_standby():                        # the pulse says the MAIN computer is alive; one practice mirror
        pulse(state, now)
        practice(state, now, memory)
        overnight_test(now)
        bond_test(now)
    save_state(state)
    return sent


def bond_test(now: datetime, http=None, book: dict | None = None, fetch=None) -> list[str]:
    """The two bond-calendar rules (bondtest.step) on the Alpaca PAPER account, where its keys
    are saved. Never fatal. The book is saved even after a failure: an order that was sent
    must be remembered."""
    from . import bondtest, paper

    if not paper.configured() and http is None:
        return []
    own, done = book is None, []
    try:
        book = bondtest.load() if own else book
        before = json.dumps(book, sort_keys=True)
        try:
            done = bondtest.step(book, now, http=http, fetch=fetch)
        finally:
            if own and json.dumps(book, sort_keys=True) != before:
                bondtest.save(book)
    except paper.NotPaper as exc:
        log(f"bond test stopped: {exc}")
    except Exception as exc:
        log(f"bond test skipped ({type(exc).__name__})")
    for line in done:
        log(line)
    return done


def overnight_test(now: datetime, http=None, book: dict | None = None) -> list[str]:
    """The overnight edge's forward test (overnight.step) on the Alpaca PAPER account, where its
    keys are saved. Never fatal: it must never cost a STOP its wake-up."""
    from . import overnight, paper

    if not paper.configured() and http is None:
        return []
    own = book is None
    book = overnight.load() if own else book
    try:
        done = overnight.step(book, now, http=http)
    except paper.NotPaper as exc:
        log(f"overnight test stopped: {exc}")
        return []
    except Exception as exc:
        log(f"overnight test skipped ({type(exc).__name__})")
        return []
    if own:
        overnight.save(book)
    for line in done:
        log(line)
    return done


PRACTICE_EVERY = timedelta(minutes=5)


def practice(state: dict, now: datetime, memory: dict, http=None) -> list[str]:
    """Mirror the trader's fresh scored ideas as practice trades in the owner's Alpaca PAPER
    account (paper.mirror), every 5 minutes, only where its keys are saved. Never fatal: a
    practice trade must never cost a STOP its wake-up."""
    from . import paper

    if not paper.configured() and http is None:
        return []
    last = state.get("practice_at")
    if last and now - datetime.fromisoformat(last) < PRACTICE_EVERY:
        return []
    state["practice_at"] = now.isoformat()
    done = []
    try:
        try:
            done += paper.expire(state, now, http=http)
        except paper.NotPaper:
            raise
        except Exception as exc:
            log(f"old practice trades not closed yet ({type(exc).__name__}: {str(exc)[:80]})")
        done += paper.mirror(memory.get("ideas_recent") or [], state, now, http=http)
        try:
            from .journal import state_dir

            bpath = state_dir() / "watcher_brief.json"
            if bpath.exists():
                brief = json.loads(bpath.read_text(encoding="utf-8"))
                cands = paper.arena_candidates(brief, memory)
                done += paper.mirror_arenas(cands, state, now, http=http)
        except paper.NotPaper:
            raise
        except Exception as exc:
            log(f"paper arena skipped ({type(exc).__name__})")
    except paper.NotPaper as exc:
        log(f"practice trades stopped: {exc}")
        return []
    except Exception as exc:
        log(f"practice trades skipped ({type(exc).__name__})")
        return []
    for line in done:
        log(line)
    return done


def serve() -> int:
    from . import finnhub
    from .envfile import load_env

    load_env()
    missing = [v for v in (URL_VAR, TOKEN_VAR, finnhub.KEY_VAR) if not os.environ.get(v, "").strip()]
    if missing:
        log("not watching: missing " + ", ".join(missing) + ". Run .\\start.bat keys to add them.")
        return 1
    log("watching the trader's positions every minute (close this window to stop)")
    claim()
    state = load_state()
    state["starting"] = True
    save_state(state)
    while True:
        if superseded():
            log("a newer watcher has started: this one stops (one watcher, one set of wake-ups)")
            return 0
        try:
            run_once()
        except Exception as exc:          # one bad minute must never stop the watcher
            log(f"check failed: {type(exc).__name__}: {exc}")
        time.sleep(60)


def status() -> int:
    from . import finnhub
    from .envfile import load_env

    load_env()
    s = load_state()
    print("Trader watcher" + (" (STANDBY: speaks only when the main watcher is silent)" if is_standby() else ""))
    for var in (URL_VAR, TOKEN_VAR, finnhub.KEY_VAR):
        print(f"  {var}: {'set' if os.environ.get(var, '').strip() else 'MISSING'}")
    today = datetime.now(timezone.utc).astimezone(ET).date().isoformat()
    fires = s.get("fires_today", 0) if s.get("fires_day") == today else 0
    headlines = s.get("news_fires", 0) if s.get("news_fires_day") == today else 0
    print(f"  wake-ups today: {fires} of {DAILY_CAP} ({headlines} of {NEWS_CAP} for headlines alone); "
          f"last: {s.get('last_fire') or 'never'}")
    if s.get("quote_fail", 0) >= QUOTE_FAIL_TICKS:
        print(f"  PRICES: none for {s['quote_fail']} minutes. Stops are not being watched. Run .\\start.bat keys "
              "to check the price key.")
    try:
        from .journal import is_crypto, state_dir

        memory = json.loads((state_dir() / "watcher_memory.json").read_text(encoding="utf-8"))
        now = datetime.now(timezone.utc)
        off_flag, off_why = trader_offline(now, memory, s)
        if off_flag:
            print(f"  cloud trader: OFFLINE ({off_why}) — direct phone alerts active")
        else:
            last_r = (memory.get("trader") or {}).get("last_run") or "unknown"
            print(f"  cloud trader: online (last run {last_r})")
        tuned, ranges = tuning(memory), s.get("ranges") or {}
        stocks = [h["ticker"] for h in holdings(memory) if not is_crypto(h["ticker"])]
        if stocks:
            print("  MOVE wakes at (against the market; from each stock's normal day, 3% when unknown): "
                  + ", ".join(f"{t} {move_step(t, ranges, tuned['MOVE']):.1%}" for t in stocks))
        print(f"  learned settings: MOVE x{tuned['MOVE']:.2f}, NEAR x{tuned['NEAR']:.2f}, headline wake-ups "
              f"{min(NEWS_CAP, int(tuned['NEWS_CAP']))} a day (STOP and LIMIT are never tuned)")
        ideas = watched_ideas(memory, now, holdings(memory))
        print("  ideas watched for their entry price: "
              + (", ".join(f"{i['ticker']} [{i['level']}] {i['direction']} {_p(i['entry'])}" for i in ideas)
                 or "none (an IDEA line needs a HIGH or MEDIUM level and 'entry <price>', and lasts one trading day)"))
        print("  brief names watched for a buy setup (dip or strength): "
              + (", ".join(x["ticker"] for x in s.get("setups") or []) or "none yet (read from the brief every 30 min)"))
        peaks = s.get("peaks") or {}
        if peaks:
            print("  best price seen per position (for GIVEBACK): "
                  + ", ".join(f"{k.split('@')[0]} {_p(v)}" for k, v in peaks.items()))
        coming = upcoming(now, holdings(memory), s.get("events") or {})
        print("  coming up for what is held: " + ("; ".join(r["text"].split(":")[0] if not r.get("market")
                                                             else r["text"].split(": check")[0] for r in coming)
                                                  or "nothing on the calendars"))
    except Exception:
        pass
    print(f"  starts at sign-in: {'yes' if (startup_dir() / STARTUP_FILE).exists() else 'no'}"
          if sys.platform.startswith("win") else "")
    try:
        from .journal import state_dir

        tail = (state_dir() / "watcher.log").read_text(encoding="utf-8").splitlines()[-8:]
        print("  recent activity:" if tail else "  recent activity: none yet")
        for line in tail:
            print("    " + line)
    except OSError:
        print("  recent activity: none yet (is the watcher window open?)")
    return 0


def test() -> int:
    """Fire one wake-up to prove the URL and token work. It starts one real trading run."""
    from .envfile import load_env

    load_env()
    now = datetime.now(timezone.utc)
    text = (f"StockSage watcher TEST, {now.astimezone(ET).strftime('%a %I:%M %p ET')}: the owner is checking that "
            "wake-ups reach you. No position event. Run as usual and mention 'wake-up test received' in the RUN line.")
    try:
        res = fire(text)
    except Exception as exc:
        msg = str(exc)
        if "401" in msg or "403" in msg:
            msg += " (the token is wrong or was regenerated: run .\\start.bat keys and paste the newest one)"
        print(f"Wake-up FAILED: {msg}")
        log(f"test wake-up failed: {msg}")
        return 1
    print("Wake-up sent. The trader is starting a run now.")
    if res.get("claude_code_session_url"):
        print(f"Watch it here: {res['claude_code_session_url']}")
    log("test wake-up sent")
    return 0


def startup_dir() -> Path:
    from .mobile import startup_dir as sd

    return sd()


def startup_script() -> str:
    from .mobile import PROJECT_ROOT

    bat = PROJECT_ROOT / "start.bat"
    return ("@echo off\r\n"
            "rem Starts the StockSage trader watcher at sign-in. Remove with: .\\start.bat watch-trader off\r\n"
            f'start "StockSage watcher" /min "{bat}" watch-trader serve\r\n')


def install() -> int:
    if not sys.platform.startswith("win"):
        print("Automatic start is set up for Windows. Elsewhere, keep `./start.sh watch-trader serve` running.")
        return 1
    try:
        startup_dir().mkdir(parents=True, exist_ok=True)
        (startup_dir() / STARTUP_FILE).write_bytes(startup_script().encode("utf-8"))
    except OSError as exc:
        print(f"Could not set it to start automatically: {exc}")
        return 1
    _start_window()
    print("The trader watcher now starts by itself when you sign in, and is starting now in a small window.")
    return 0


def _start_window() -> bool:
    import subprocess

    from .mobile import PROJECT_ROOT

    try:
        subprocess.Popen(["cmd", "/c", "start", "StockSage watcher", "/min", str(PROJECT_ROOT / "start.bat"),
                          "watch-trader", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def revive(now: float | None = None, start=None) -> bool:
    """Start the watcher again when it should be running and is not. Called by the
    scheduled publish job on the always-on computer: on 2026-11-15 its window (and the
    phone page's) stopped with no restart and no sign-out, and nothing noticed for 19
    hours. "Should be running" = the owner installed it (the Startup file is there; `off`
    removes it) and the keys are saved. "Is not" = the state file, written every minute,
    is older than `REVIVE_AFTER`. Never raises; True when it was started."""
    from . import finnhub

    try:
        if not sys.platform.startswith("win") or not (startup_dir() / STARTUP_FILE).exists():
            return False
        if any(not os.environ.get(v, "").strip() for v in (URL_VAR, TOKEN_VAR, finnhub.KEY_VAR)):
            return False
        path = state_path()
        quiet = (time.time() if now is None else now) - (path.stat().st_mtime if path.exists() else 0)
        if quiet <= REVIVE_AFTER:
            return False
        if not (start or _start_window)():
            return False
        log(f"was not running (last sign of life {quiet / 60:.0f} minutes ago): started again by the publish job")
        return True
    except Exception:
        return False


def off() -> int:
    (startup_dir() / STARTUP_FILE).unlink(missing_ok=True)
    print("The watcher will no longer start by itself. (Close its window to stop the one running now.)")
    return 0


def cron_line(folder: Path) -> str:
    return f"@reboot cd {folder} && ./start.sh watch-trader serve >> ~/.stocksage/watcher.out 2>&1"


def make_standby(run=None) -> int:
    """Turn THIS computer into the standby watcher: saved in .env, started at boot and now.
    For a second computer only; never on the one that holds the broker login."""
    import subprocess

    from . import finnhub
    from .envfile import load_env, save_env

    load_env()
    if os.environ.get("ROBINHOOD_USERNAME", "").strip():
        print("This computer holds the Robinhood login, so it is the MAIN watcher. "
              "The standby goes on a second computer.")
        return 1
    missing = [v for v in (URL_VAR, TOKEN_VAR, finnhub.KEY_VAR) if not os.environ.get(v, "").strip()]
    if missing:
        print("Add the keys first (" + ", ".join(missing) + "): run the keys command, then this again.")
        return 1
    save_env({ROLE_VAR: "standby"})
    os.environ[ROLE_VAR] = "standby"
    if sys.platform.startswith("win"):
        return install()
    run = run or subprocess.run
    folder = Path(__file__).resolve().parent.parent
    line = cron_line(folder)
    have = run(["crontab", "-l"], capture_output=True, text=True)
    current = have.stdout if have.returncode == 0 else ""
    if line not in current:
        run(["crontab", "-"], input=current.rstrip("\n") + ("\n" if current.strip() else "") + line + "\n",
            text=True, check=True)
    Path.home().joinpath(".stocksage").mkdir(parents=True, exist_ok=True)
    run(["bash", "-c", f"cd {folder} && nohup ./start.sh watch-trader serve >> ~/.stocksage/watcher.out 2>&1 &"])
    print("This computer is now the STANDBY watcher. It starts at every boot, stays silent while the "
          "main computer's watcher is alive, and watches in its place when that one has been quiet for "
          "10 minutes in stock hours. It never has a broker login.")
    return 0


def outage_cmd(arg: str | None = None) -> int:
    """Turn manual cloud-trader outage mode on (hours, default 12) or off."""
    from .envfile import load_env

    load_env()
    s = load_state()
    val = (arg or "12").strip().lower()
    if val in ("off", "clear", "0"):
        s.pop("outage_until", None)
        save_state(s)
        print("Cloud trader outage mode cleared (automatic missed-run detection still active).")
        return 0
    try:
        hours = float(val)
    except ValueError:
        print(f"Expected hours (e.g. 18) or 'off', got: {arg}")
        return 1
    if hours <= 0 or hours > 168:
        print("Hours must be between 0 and 168.")
        return 1
    until = datetime.now(timezone.utc) + timedelta(hours=hours)
    s["outage_until"] = until.isoformat()
    save_state(s)
    print(f"Cloud trader outage mode ON until {until.astimezone(ET).strftime('%a %I:%M %p ET')} — "
          "direct phone alerts active.")
    return 0


def main(argv: list[str] | None = None) -> int:
    action = (argv if argv is not None else sys.argv[1:]) or ["status"]
    if action[0] == "once":
        sent = run_once()
        print(sent or "Nothing worth waking the trader for right now.")
        return 0
    if action[0] == "outage":
        return outage_cmd(action[1] if len(action) > 1 else None)
    return {"serve": serve, "install": install, "off": off, "status": status, "test": test,
            "standby": make_standby}.get(action[0], status)()


if __name__ == "__main__":
    raise SystemExit(main())

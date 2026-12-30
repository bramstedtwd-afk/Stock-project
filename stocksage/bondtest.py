"""Two bond-calendar rules, tested forward without risking a cent.

The 2026-12-23 search (STRATEGY.md, "Odd edges") tried 65 ideas. One passed with every idea
counted, one leaned; both live on small, regular moves in long Treasuries (the fund TLT):

  * Rule A, auctions: hold TLT, except from the close 5 trading days before each 10-, 20- or
    30-year Treasury auction (reopenings and inflation-protected ones included, as tested)
    until the close on auction day. Benchmark: TLT held all the time.
  * Rule B, month-end: hold SPY; at the close with 4 trading days left in the month, if SPY's
    month so far (through the previous close) beat TLT's, hold TLT until the month's last
    close. Benchmark: SPY held all the time.

Rule A stops working at about 0.10% a side and B sooner, so the question is the real cost.
Every trading day in the last minutes before the close this records both funds' bid and ask,
and moves $10,000 per rule in the Alpaca PAPER account when a rule says so. When that account
has no room or refuses the purchase, the move is priced from the live quotes instead (bought at
the ask, sold at the bid) and marked `quoted`. The verdict is on COST after MIN_FILLS fills; a
few months of returns prove nothing either way.

Everything goes through `paper` (pinned to Alpaca's paper host; refuses any account whose
number does not start with PA). Client ids `bt-...` are never graded as practice ideas.
Auction days come from the Treasury's published schedule plus its announced auctions; past
the schedule's end the date is unknown, so rule A stays as it is and says so. Standard library
only; state in state_dir/bondtest.json. It changes nothing the trader does.
"""

from __future__ import annotations

import json
import re
import statistics
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import paper
from .overnight import FEE_BP, half_spread_bp

FUNDS = ("TLT", "SPY")
RULES = {"A": "auctions", "B": "month-end"}
BENCHMARK = {"A": "TLT", "B": "SPY"}
STAKE = 10_000                        # paper dollars per rule
WINDOW = (7, 1)                       # act from 7 to 1 minutes before the close (half days too)
BEFORE_AUCTION = 5                    # trading days out of TLT before a long auction
MONTH_END = 4                         # trading days left when rule B decides
PASS_BP, FAIL_BP = 2.0, 5.0           # cost per side: 0.02% passes, 0.05% fails
MIN_FILLS = 40                        # per rule
KEEP = 1500
SCHEDULE_URL = "https://home.treasury.gov/system/files/221/Tentative-Auction-Schedule.xml"
ANNOUNCED_URL = "https://www.treasurydirect.gov/TA_WS/securities/upcoming?format=json"


def path() -> Path:
    from .journal import state_dir

    return state_dir() / "bondtest.json"


def load() -> dict:
    """The saved test. A damaged file raises: starting over would buy both rules' funds twice."""
    p = path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save(book: dict) -> None:
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, indent=1), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- dates


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "replace")


def _long(term: str) -> bool:
    """10-, 20- and 30-year auctions; a reopening is called '9-Year 10-Month' and counts."""
    m = re.match(r"\s*(\d+)-Year", term or "")
    return bool(m) and int(m.group(1)) >= 9


def read_schedule(xml: str) -> dict:
    """{"auctions": [days], "through": last day the schedule covers} from the Treasury's XML."""
    days = set()
    for block in re.findall(r"<AuctionCalendarDate>(.*?)</AuctionCalendarDate>", xml or "", re.S):
        term = re.search(r"<SecurityTermWeekYear>([^<]*)<", block)
        day = re.search(r"<AuctionDate>\s*(\d{4}-\d\d-\d\d)", block)
        if term and day and _long(term.group(1)):
            days.add(day.group(1))
    end = re.search(r"<EndDate>\s*(\d{4}-\d\d-\d\d)", xml or "")
    if not days or not end:
        raise ValueError("the Treasury's auction schedule could not be read")
    return {"auctions": sorted(days), "through": end.group(1)}


def read_announced(text: str) -> list[str]:
    return sorted({str(r["competitiveAuctionCloseDate"])[:10] for r in json.loads(text)
                   if _long(str(r.get("securityTerm") or "")) and r.get("competitiveAuctionCloseDate")})


def refresh_dates(book: dict, today: date, http=None, fetch=None) -> list[str]:
    """Once a day (every 10 minutes while something fails): the exchange calendar from Alpaca
    and the auction days. A failed read keeps what the book already has."""
    out, fetch = [], fetch or _fetch
    if book.get("calendar_day") != today.isoformat():
        got = paper._call("GET", f"/v2/calendar?start={(today - timedelta(days=10)).isoformat()}"
                                 f"&end={(today + timedelta(days=45)).isoformat()}", http=http)
        book["calendar"] = {str(d["date"]): str(d["close"]) for d in got}
        book["calendar_day"] = today.isoformat()
    if book.get("auctions_day") != today.isoformat():
        try:
            got = read_schedule(fetch(SCHEDULE_URL))
            try:
                got["auctions"] = sorted(set(got["auctions"]) | set(read_announced(fetch(ANNOUNCED_URL))))
            except Exception as exc:
                out.append(f"bond test: announced auctions not read ({type(exc).__name__}); using the schedule")
            book["schedule"], book["auctions_day"] = got, today.isoformat()
        except Exception as exc:
            out.append(f"bond test: auction schedule not read ({type(exc).__name__}); keeping the last one")
    return out


# ---------------------------------------------------------------- the rules


def want_a(day: str, days: list[str], schedule: dict | None) -> str | None:
    """What rule A holds after `day`'s close: TLT, CASH, or None when the dates are unknown."""
    i = days.index(day)
    ahead = days[i + 1:i + 1 + BEFORE_AUCTION]
    if not schedule or len(ahead) < BEFORE_AUCTION or ahead[-1] > schedule["through"]:
        return None
    return "CASH" if any(d in schedule["auctions"] for d in ahead) else "TLT"


def days_left(day: str, days: list[str]) -> int:
    """Trading days left in the month after `day`."""
    return sum(d > day and d[:7] == day[:7] for d in days)


def month_so_far(closes: list[tuple[str, float]], day: str) -> float | None:
    """This month's return through the last close before `day`."""
    before = [c for d, c in closes if d[:7] < day[:7]]
    month = [c for d, c in closes if d[:7] == day[:7] and d < day]
    return month[-1] / before[-1] - 1 if before and month else None


def _closes(ticker: str, now: datetime, http=None) -> list[tuple[str, float]]:
    start = (now - timedelta(days=50)).date().isoformat()
    got = paper._call("GET", f"/v2/stocks/{ticker}/bars?timeframe=1Day&start={start}&limit=60&feed=iex"
                             "&adjustment=all", host=paper.DATA_HOST, http=http)
    return [(str(b["t"])[:10], float(b["c"])) for b in got.get("bars") or []]


def want_b(day: str, days: list[str], held: str, now: datetime, http=None) -> str:
    left = days_left(day, days)
    if left == 0 or left > MONTH_END:
        return "SPY"
    if left < MONTH_END:                      # decided once, with 4 days left; not again on a late start
        return held if held in FUNDS else "SPY"
    spy, tlt = (month_so_far(_closes(t, now, http), day) for t in ("SPY", "TLT"))
    if spy is None or tlt is None:
        raise ValueError("this month's returns could not be read")
    return "TLT" if spy > tlt else "SPY"


# ---------------------------------------------------------------- orders


def quote(ticker: str, http=None) -> dict:
    q = paper._call("GET", f"/v2/stocks/{ticker}/quotes/latest?feed=iex", host=paper.DATA_HOST,
                    http=http).get("quote") or {}
    return {"bid": float(q.get("bp") or 0), "ask": float(q.get("ap") or 0)}


def _order(cid: str, http=None) -> dict:
    return paper._call("GET", f"/v2/orders:by_client_order_id?client_order_id={cid}", http=http)


def _send(body: dict, http=None) -> None:
    """Send once. The id names the rule, fund, side and day, so when a send fails without an
    answer the order is looked up: if Alpaca has it, it was sent."""
    try:
        paper._call("POST", "/v2/orders", {"type": "market", "time_in_force": "day", **body}, http=http)
    except Exception as exc:
        try:
            known = _order(body["client_order_id"], http).get("client_order_id")
        except paper.Refused as missing:
            if missing.code != 404:
                raise
            known = None
        if not known:
            raise exc                                     # why the send failed, not that the lookup found nothing


def _at_quote(trade: dict, qty: float | None = None) -> None:
    """Price a move from the live quote: no order was sent."""
    px = trade["q"]["ask" if trade["side"] == "buy" else "bid"]
    trade["px"], trade["qty"], trade["quoted"] = px, qty or STAKE / px, True


def _fill_in(book: dict, http=None) -> None:
    for t in (book.get("trades") or [])[-20:]:
        if not t.get("px") and not t.get("dead"):
            try:
                o = _order(t["cid"], http)
                if o.get("filled_avg_price"):
                    t["px"], t["qty"] = float(o["filled_avg_price"]), float(o["filled_qty"])
                elif o.get("status") in ("canceled", "expired", "rejected"):
                    t["dead"] = True                      # a buy that never happened: the rule holds nothing
                    st = (book.get("rules") or {}).get(t["rule"]) or {}
                    if st.get("buy") == t["cid"]:
                        st["hold"], st["buy"] = "CASH", None
            except Exception:
                pass


def _switch(book: dict, rule: str, want: str, day: str, quotes: dict, power: float, http=None) -> str:
    """Sell what the rule holds, buy what it wants. Each half is written into the book as it is
    sent, so a failure between the two is finished on the next look and never repeated."""
    st = book.setdefault("rules", {}).setdefault(rule, {"hold": "CASH", "buy": None})
    trades, was, stamp, how = book.setdefault("trades", []), st["hold"], day.replace("-", ""), "on paper"
    if was in FUNDS:
        bought = next(t for t in trades if t["cid"] == st["buy"])
        if not bought.get("qty"):
            raise ValueError("the last buy has not been filled")
        cid = f"bt-{rule}-{was}-sell-{stamp}"
        trade = {"rule": rule, "day": day, "ticker": was, "side": "sell", "cid": cid, "q": quotes[was]}
        if bought.get("quoted"):
            _at_quote(trade, bought["qty"])
        else:
            _send({"symbol": was, "qty": str(bought["qty"]), "side": "sell", "client_order_id": cid}, http)
        trades.append(trade)
        st["hold"], st["buy"] = "CASH", None
    if want in FUNDS:
        cid = f"bt-{rule}-{want}-buy-{stamp}"
        trade, why = {"rule": rule, "day": day, "ticker": want, "side": "buy", "cid": cid, "q": quotes[want]}, "no room"
        if power >= STAKE:
            try:
                _send({"symbol": want, "notional": str(STAKE), "side": "buy", "client_order_id": cid}, http)
                why = ""
            except paper.Refused as exc:
                why = str(exc)
        if why:
            _at_quote(trade)
            how = f"at the live quote (the practice account: {why})"
        trades.append(trade)
        st["hold"], st["buy"] = want, cid
    return f"bond test: rule {rule} ({RULES[rule]}) moved from {was} to {want} {how}"


def step(book: dict, now: datetime | None = None, http=None, fetch=None) -> list[str]:
    """One look, every minute from the watcher. Each rule acts once per trading day, in the
    minutes before the close; a rule that fails is tried again until the window ends."""
    now = now or datetime.now(timezone.utc)
    et = paper._et(now)
    day = et.date().isoformat()
    _fill_in(book, http)
    if et.weekday() > 4 or et.hour < 12:                  # the earliest close is 1:00 PM
        return []
    out = []
    if not (book.get("calendar_day") == book.get("auctions_day") == day):
        tried = book.get("tried")
        if not tried or now - datetime.fromisoformat(tried) >= timedelta(minutes=10):
            book["tried"] = now.isoformat(timespec="seconds")
            out += refresh_dates(book, et.date(), http, fetch)
    if book.get("calendar_day") != day or day not in book["calendar"]:
        return out
    h, m = map(int, book["calendar"][day].split(":"))
    left = (et.replace(hour=h, minute=m, second=0, microsecond=0) - et).total_seconds() / 60
    if not WINDOW[1] <= left <= WINDOW[0]:
        return out
    done = book.setdefault("done", {})
    if all(done.get(r) == day for r in RULES):
        return out
    days = sorted(book["calendar"])
    acct = paper.account(http)                            # refuses anything but a paper account before any order
    power = float(acct["buying_power"]) if acct.get("buying_power") is not None else float("inf")
    quotes = {f: quote(f, http) for f in FUNDS}
    if any(half_spread_bp(q) is None for q in quotes.values()):
        return out + ["bond test: a quote was one-sided, looking again"]
    for rule in RULES:
        if done.get(rule) == day:
            continue
        held = (book.get("rules") or {}).get(rule, {}).get("hold", "CASH")
        try:
            want = want_a(day, days, book.get("schedule")) if rule == "A" else want_b(day, days, held, now, http)
            if want is None:
                out.append("bond test: the next long auction's date is not published, rule A stays as it is")
            elif want != held:
                sent = len(book.get("trades") or [])
                out.append(_switch(book, rule, want, day, quotes, power, http))
                power -= sum(STAKE for t in book["trades"][sent:] if t["side"] == "buy" and not t.get("quoted"))
            done[rule] = day
        except paper.NotPaper:
            raise
        except Exception as exc:
            out.append(f"bond test: rule {rule} not done yet ({type(exc).__name__}: {exc})"[:160])
    mark = {"day": day, **{f: round((q["bid"] + q["ask"]) / 2, 4) for f, q in quotes.items()},
            **{f"{f}_half_bp": round(half_spread_bp(q), 3) for f, q in quotes.items()},
            **{r: (book.get("rules") or {}).get(r, {}).get("hold", "CASH") for r in RULES}}
    book["marks"] = [k for k in book.get("marks") or [] if k["day"] != day][-KEEP:] + [mark]
    return out


# ---------------------------------------------------------------- the report


def _slip_bp(t: dict) -> float | None:
    mid = (t["q"]["bid"] + t["q"]["ask"]) / 2
    if not t.get("px") or mid <= 0:
        return None
    return (t["px"] - mid if t["side"] == "buy" else mid - t["px"]) / mid * 1e4


def report(book: dict, official: dict | None = None) -> dict:
    """Per rule: fills, cost per side, verdict, and the paper return against its benchmark.
    `official` = {fund: {day: close}} (from the CLI) adds the fill against the real close."""
    marks, out = book.get("marks") or [], {}
    for rule in RULES:
        fills = [t for t in book.get("trades") or [] if t["rule"] == rule and t.get("px")]
        costs = [max(half_spread_bp(t["q"]) or 0, _slip_bp(t) or 0) + FEE_BP / 2 for t in fills]
        cost = statistics.fmean(costs) if costs else None
        off = []
        for t in fills:
            c = ((official or {}).get(t["ticker"]) or {}).get(t["day"])
            if c:
                off.append((t["px"] - c if t["side"] == "buy" else c - t["px"]) / c * 1e4)
        mine = bench = 1.0
        for a, b in zip(marks, marks[1:]):
            if a[rule] in FUNDS:
                mine *= b[a[rule]] / a[a[rule]]
            bench *= b[BENCHMARK[rule]] / a[BENCHMARK[rule]]
        for c in costs:
            mine *= 1 - c / 1e4
        if len(fills) < MIN_FILLS:
            verdict = f"too early to judge ({len(fills)} of {MIN_FILLS} fills)"
        elif cost <= PASS_BP:
            verdict = "costs are low enough for the rule to survive them"
        elif cost >= FAIL_BP:
            verdict = "too costly: trading costs eat the rule's edge"
        else:
            verdict = "on the edge: costs sit between the pass and fail lines"
        out[rule] = {"fills": len(fills), "quoted": sum(bool(t.get("quoted")) for t in fills), "cost_bp": cost, "vs_close_bp": statistics.fmean(off) if off else None,
                     "days": len(marks), "return": mine - 1, "benchmark": bench - 1, "verdict": verdict,
                     "hold": (book.get("rules") or {}).get(rule, {}).get("hold", "nothing yet")}
    return out


def lines(book: dict, r: dict) -> list[str]:
    def bp(x):
        return "n/a" if x is None else f"{x / 100:.3f}%"

    out = ["BOND TEST (paper money, $10,000 a rule, minutes before the close)"]
    for rule, x in r.items():
        out += [f"  Rule {rule}, {RULES[rule]}: holds {x['hold']}   fills {x['fills']}   cost per side {bp(x['cost_bp'])}   "
                f"fill against the official close {bp(x['vs_close_bp'])}",
                f"    paper {x['return']:+.2%} after costs against {x['benchmark']:+.2%} for {BENCHMARK[rule]} held, "
                f"{x['days']} days recorded (dividends left out of both)",
                f"    verdict: {x['verdict']}"]
        if x["quoted"]:
            out.append(f"    {x['quoted']} of the {x['fills']} fills were priced from the live quotes: "
                       "the practice account had no room")
    out.append(f"  The verdict is on cost: {PASS_BP / 100:.2f}% a side passes, {FAIL_BP / 100:.2f}% fails. "
               "A few months of returns prove nothing either way.")
    through = (book.get("schedule") or {}).get("through")
    if through:
        out.append(f"  auction dates known through {through}")
    return out

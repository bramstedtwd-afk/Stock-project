"""Practice trades in an Alpaca PAPER account: evidence without risking a cent.

Confidence earns the right to change size only by proof (`confidence.calibration`):
HIGH must beat LOW over 30+ graded examples at each level. Real trades arrive a few a
week, so the trader also places each scored idea as a practice trade here: a bracket
order (entry, the idea's stop and target) that Alpaca's paper engine fills and exits by
itself, every one risking the same 0.15% of the paper account, so levels and setups are
compared fairly in R (multiples of the planned risk). A trade still open after HOLD_DAYS
trading days is sold (`expire`), as the trader's own 10-day exit would: on 2026-12-30 the
account held 31 of them on borrowed money, had no buying power left, and had refused every
new practice trade for a week.

Safety, by construction:
  * The address is PINNED to Alpaca's paper host. There is no setting that points this
    module at a live account, and `tests/test_paper.py` fails the build if the live host
    ever appears in the code.
  * Before any order it reads the account and refuses unless the account number starts
    with "PA" (Alpaca's paper accounts).
  * Keys come only from the environment: ALPACA_PAPER_KEY_ID and ALPACA_PAPER_SECRET, saved
    in the owner's .env with `.\\start.bat keys` (the trader's cloud key store cannot hold
    Alpaca's two-part key), never a file in the repository. The owner's watcher mirrors the
    trader's fresh scored ideas (`mirror`, memory `ideas_recent`) every 5 minutes. StockSage's
    own code never places an order in a real account.

`python -m stocksage.paper account | buy TICKER --level L --setup S --stop X --target Y |
close TICKER | status` (standard library only, for the trader's environment).
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

PAPER_HOST = "https://paper-api.alpaca.markets"     # pinned: the only trading host this file knows
DATA_HOST = "https://data.alpaca.markets"
KEY_VAR, SECRET_VAR = "ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET"
RISK = 0.0015          # every practice trade risks 0.15% of the paper account: R does not depend on the size
MAX_POSITION = 0.05    # and never puts more than a twentieth of it in one name
HOLD_DAYS = 10         # trading days until an open practice trade is sold (the trader's own exit clock)
EXPIRE_BATCH = 8       # at most this many per look: the watcher has stops to check
RESERVE = 60_000       # buying power left alone for the overnight and bond tests ($10,000 a holding)
MIN_TO_JUDGE = 10
LEVELS = ("HIGH", "MEDIUM", "LOW")
CLIENT_RE = re.compile(r"^ss-(HIGH|MEDIUM|LOW)-([a-z]+)-")
ARENA_RE = re.compile(r"^ar-([a-z0-9_]+)-([a-z]+)-")
EXIT_RE = re.compile(r"^tx-(.+)-\d{8}$")       # a timed exit names the order it closes
ARENA_DAILY_CAP = 6
ARENA_PROMOTE_N = 40


class NotPaper(RuntimeError):
    """The keys do not open a paper account: nothing is sent."""


class Refused(RuntimeError):
    """Alpaca answered no (a 4xx): the order or request will not go through as it is."""

    def __init__(self, code: int, why: str):
        super().__init__(f"refused ({code}): {why}")
        self.code = code


class NoRoom(ValueError):
    """The paper account has no buying power to spare for another practice trade."""


def configured() -> bool:
    return bool(os.environ.get(KEY_VAR, "").strip() and os.environ.get(SECRET_VAR, "").strip())


def _call(method: str, path: str, body: dict | None = None, host: str = PAPER_HOST, http=None):
    if host not in (PAPER_HOST, DATA_HOST):
        raise NotPaper("only Alpaca's paper and market-data hosts are allowed")
    if http is not None:
        return http(method, host + path, body)
    req = urllib.request.Request(host + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"APCA-API-KEY-ID": os.environ.get(KEY_VAR, "").strip(),
                                          "APCA-API-SECRET-KEY": os.environ.get(SECRET_VAR, "").strip(),
                                          "Content-Type": "application/json", "User-Agent": "StockSage paper"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if not 400 <= exc.code < 500 or exc.code in (408, 429):
            raise
        try:
            why = str(json.loads(exc.read().decode("utf-8", "replace"))["message"])[:120]
        except Exception:
            why = str(exc.reason)
        raise Refused(exc.code, why) from exc
    return json.loads(raw) if raw.strip() else {}


def account(http=None) -> dict:
    """The paper account, or NotPaper if these keys open anything else."""
    acct = _call("GET", "/v2/account", http=http)
    if not str(acct.get("account_number", "")).startswith("PA"):
        raise NotPaper("these keys do not open an Alpaca PAPER account (its number must start with PA); "
                       "nothing was sent")
    return acct


def room(acct: dict) -> float:
    """Buying power a new practice trade may use, after what the two fund tests need."""
    power = acct.get("buying_power")
    return math.inf if power is None else float(power) - RESERVE


def last_price(ticker: str, http=None) -> float:
    got = _call("GET", f"/v2/stocks/{ticker.upper()}/trades/latest", host=DATA_HOST, http=http)
    return float((got.get("trade") or {}).get("p") or 0)


def bracket(ticker: str, level: str, setup: str, stop: float, target: float, http=None,
            now: datetime | None = None) -> dict:
    """One practice trade: buy at market with the stop and target attached (whole shares;
    Alpaca brackets need them), sized so the stop costs RISK of the paper account."""
    level, setup = level.upper(), re.sub(r"[^a-z]", "", setup.lower()) or "other"
    if level not in LEVELS:
        raise ValueError("level must be HIGH, MEDIUM or LOW (a NO idea is not traded, even on paper)")
    acct = account(http)
    equity = float(acct.get("equity") or 0)
    price = last_price(ticker, http)
    if not price or not (stop < price < target):
        raise ValueError(f"need stop < price < target (stop {stop}, price {price}, target {target})")
    qty = math.floor(min(equity * RISK / (price - stop), equity * MAX_POSITION / price))
    if qty < 1:
        raise ValueError("the stop is too far for a whole share within the risk guide")
    if qty * price > room(acct):
        raise NoRoom("the practice account has no room left")
    now = now or datetime.now(timezone.utc)
    body = {"symbol": ticker.upper(), "qty": str(qty), "side": "buy", "type": "market", "time_in_force": "gtc",
            "order_class": "bracket", "take_profit": {"limit_price": round(target, 2)},
            "stop_loss": {"stop_price": round(stop, 2)},
            "client_order_id": f"ss-{level}-{setup}-{ticker.upper()}-{now:%Y%m%d%H%M%S}"}
    return _call("POST", "/v2/orders", body, http=http)


MIRROR_FRESH_MIN = 120     # an idea older than this is not mirrored: the moment has passed
MIRROR_DRIFT = 0.015       # nor one whose price has moved more than 1.5% since it was written
MIRROR_CAP = 15            # practice trades a day at most
ENTRY_CHASE = 0.015        # a breakout entry passed by more than this has run away (as watcher.ENTRY_CHASE)


def _et(now: datetime) -> datetime:
    from zoneinfo import ZoneInfo

    return now.astimezone(ZoneInfo("America/New_York"))


def _regular_session(now: datetime) -> bool:
    et = _et(now)
    return et.weekday() < 5 and (9, 30) <= (et.hour, et.minute) < (16, 0)


def entry_reached(idea: dict, price: float) -> bool:
    """Is the price where the trader said it would buy? Below the written price the entry
    is a pullback (at or under it, still above the stop); above it, a breakout (at most
    ENTRY_CHASE past it). The same zones the watcher's ENTRY wake-up uses."""
    entry = idea["entry"]
    if entry < idea["price"]:
        return idea["stop"] < price <= entry
    return entry <= price <= entry * (1 + ENTRY_CHASE)


def mirror(ideas: list[dict], state: dict, now: datetime | None = None, http=None) -> list[str]:
    """Each fresh scored idea (memory `ideas_recent`) becomes one practice bracket, once.
    Market orders in the regular session only; `state["paper"]` remembers what was done.
    An idea that names an entry price waits for it (checked each time this runs) until it
    expires, and repeated lines with the same entry count once; at most one practice
    trade per ticker a day."""
    now = now or datetime.now(timezone.utc)
    if not ideas or not _regular_session(now):
        return []
    book = state.setdefault("paper", {})
    done = book.setdefault("done", {})
    today = now.date().isoformat()
    sent_today = sum(1 for v in done.values() if v.get("day") == today and v.get("sent"))
    out = []
    for idea in ideas:
        waits = bool(idea.get("entry"))
        key = f"{idea['ticker']}|entry {idea['entry']:g}" if waits else f"{idea['ticker']}|{idea['at']}"
        if key in done:
            continue
        if any(v.get("sent") and v.get("day") == today and k.split("|")[0] == idea["ticker"] for k, v in done.items()):
            continue
        if waits:
            if _et(now).date().isoformat() > idea.get("expires", ""):
                done[key] = {"day": today, "sent": False, "why": "entry never reached"}
                continue
        else:
            age = (now - datetime.fromisoformat(idea["at"])).total_seconds() / 60
            if age > MIRROR_FRESH_MIN:
                done[key] = {"day": today, "sent": False, "why": "too old"}
                continue
        if sent_today >= MIRROR_CAP:
            break
        try:
            price = last_price(idea["ticker"], http)
            if waits:
                if not price or not entry_reached(idea, price):
                    continue                     # not there yet: asked again on the next check
            elif not price or abs(price / idea["price"] - 1) > MIRROR_DRIFT or not idea["stop"] < price < idea["target"]:
                done[key] = {"day": today, "sent": False, "why": f"price {price} moved from {idea['price']}"}
                continue
            bracket(idea["ticker"], idea["level"], idea["setup"], idea["stop"], idea["target"], http=http, now=now)
            done[key] = {"day": today, "sent": True}
            sent_today += 1
            out.append(f"practice trade: {idea['ticker']} [{idea['level']}] {idea['setup']}, stop {idea['stop']:g}, "
                       f"target {idea['target']:g}")
        except NotPaper:
            raise
        except Exception as exc:
            done[key] = {"day": today, "sent": False, "why": f"{type(exc).__name__}: {str(exc)[:80]}"}
            out.append(f"practice trade NOT placed: {idea['ticker']} [{idea['level']}] {idea['setup']}: {str(exc)[:120]}")
    cut = (now.date().toordinal() - 7)
    book["done"] = {k: v for k, v in done.items() if datetime.fromisoformat(v["day"]).toordinal() >= cut}
    return out


def _orders(http=None) -> list[dict]:
    got = _call("GET", "/v2/orders?status=all&limit=500&nested=true&direction=desc", http=http)
    return got if isinstance(got, list) else []


def expire(state: dict, now: datetime | None = None, http=None) -> list[str]:
    """Sell practice trades still open after HOLD_DAYS trading days, so the account keeps room
    for new ones and a trade that goes nowhere is graded too. In two looks: the first cancels
    the stop and target (they hold the shares), the next sells. The sale's id names the trade
    and the day, so nothing is sold twice. Done for the day once nothing is left to do."""
    now = now or datetime.now(timezone.utc)
    if not _regular_session(now):
        return []
    book, day = state.setdefault("paper", {}), _et(now).date()
    today = day.isoformat()
    if book.get("clock") == today:
        return []
    account(http)
    sessions = [str(d["date"]) for d in _call(
        "GET", f"/v2/calendar?start={(day - timedelta(days=40)).isoformat()}&end={today}", http=http)]
    if today not in sessions:
        book["clock"] = today
        return []
    orders, gone = _orders(http), ("canceled", "expired", "rejected", "replaced")
    sold = {m.group(1) for o in orders if (m := EXIT_RE.match(str(o.get("client_order_id") or "")))
            and o.get("status") not in gone}
    due, refused = [], book.setdefault("clock_refused", {})
    for o in orders:
        cid = str(o.get("client_order_id") or "")
        if not (CLIENT_RE.match(cid) or ARENA_RE.match(cid)) or o.get("status") != "filled" or not o.get("filled_at") \
                or o["id"] in sold or any(leg.get("status") == "filled" for leg in o.get("legs") or []):
            continue
        opened = _et(datetime.fromisoformat(str(o["filled_at"]).replace("Z", "+00:00"))).date().isoformat()
        if sum(opened < d for d in sessions) >= HOLD_DAYS and refused.get(o["id"]) != today:
            due.append(o)
    shares = {str(p.get("symbol")): float(p.get("qty") or 0)
              for p in (_call("GET", "/v2/positions", http=http) if due else [])}
    due = [o for o in due if shares.get(str(o.get("symbol")), 0) > 0]      # closed by hand: nothing to sell
    out, waiting = [], len(due) > EXPIRE_BATCH
    for o in due[-EXPIRE_BATCH:]:                          # newest first from Alpaca: the oldest go first
        live = [leg for leg in o.get("legs") or [] if leg.get("status") not in gone]
        sym, qty = str(o.get("symbol")), float(o.get("filled_qty") or 0)
        try:
            if live:
                waiting = True
                for leg in live:
                    try:
                        _call("DELETE", f"/v2/orders/{leg['id']}", http=http)
                    except Refused:
                        pass                              # its twin is already being cancelled with it
            elif 0 < qty <= shares[sym]:
                _call("POST", "/v2/orders", {"symbol": sym, "qty": str(o["filled_qty"]), "side": "sell",
                                             "type": "market", "time_in_force": "day",
                                             "client_order_id": f"tx-{o['id']}-{today.replace('-', '')}"}, http=http)
                shares[sym] -= qty
                out.append(f"practice trade closed: {sym}, still open after {HOLD_DAYS} trading days")
        except Refused as exc:
            refused[o["id"]] = today
            out.append(f"practice trade NOT closed: {sym}: {str(exc)[:120]}")
    if not waiting:
        book["clock"], book["clock_refused"] = today, {}
    return out


def _timed_exits(orders: list[dict]) -> dict:
    """{order id: the filled sale `expire` made for it}."""
    return {m.group(1): o for o in orders or [] if (m := EXIT_RE.match(str(o.get("client_order_id") or "")))
            and o.get("status") == "filled" and o.get("filled_avg_price")}


def close(ticker: str, http=None) -> dict:
    account(http)
    return _call("DELETE", f"/v2/positions/{ticker.upper()}", http=http)


def trades(orders: list[dict]) -> list[dict]:
    """Closed practice trades from Alpaca's nested order list: entry, exit, R, level, setup."""
    out, timed = [], _timed_exits(orders)
    for o in orders or []:
        m = CLIENT_RE.match(str(o.get("client_order_id") or ""))
        if not m or o.get("status") != "filled" or not o.get("filled_avg_price"):
            continue
        entry = float(o["filled_avg_price"])
        stop = None
        exit_fill = exit_at = None
        for leg in o.get("legs") or []:
            if leg.get("stop_price"):
                stop = float(leg["stop_price"])
            if leg.get("status") == "filled" and leg.get("filled_avg_price"):
                exit_fill, exit_at = float(leg["filled_avg_price"]), leg.get("filled_at")
        if exit_fill is None and o.get("id") in timed:
            sale = timed[o["id"]]
            exit_fill, exit_at = float(sale["filled_avg_price"]), sale.get("filled_at")
        if exit_fill is None or not stop or stop >= entry:
            continue
        out.append({"ticker": o.get("symbol"), "level": m.group(1), "setup": m.group(2), "entry": entry,
                    "exit": exit_fill, "r": round((exit_fill - entry) / (entry - stop), 2),
                    "opened": o.get("filled_at"), "closed": exit_at})
    return out


def _group(rows: list[dict]) -> dict:
    from .journal import VERDICT_T

    rs = [r["r"] for r in rows]
    n = len(rs)
    avg = sum(rs) / n
    t = None
    if n >= 2:
        sd = (sum((x - avg) ** 2 for x in rs) / (n - 1)) ** 0.5
        t = round(avg / (sd / math.sqrt(n)), 2) if sd > 0 else None
    if n < MIN_TO_JUDGE:
        verdict = f"too few to judge ({n} of {MIN_TO_JUDGE} trades)"
    elif t is not None and t >= VERDICT_T:
        verdict = "working: keep doing it"
    elif t is not None and t <= -VERDICT_T:
        verdict = "losing money: do less of this"
    else:
        verdict = "no clear edge yet"
    return {"trades": n, "avg_r": round(avg, 2), "t": t, "won": round(sum(x > 0 for x in rs) / n, 2),
            "verdict": verdict}


def open_trades(orders: list[dict], positions: list[dict], pattern=CLIENT_RE) -> list[dict]:
    """Filled bracket orders whose child exit legs have not yet filled, marked to market
    against Alpaca's open positions."""
    by_sym = {
        str(p.get("symbol") or "").upper(): p
        for p in (positions or [])
        if isinstance(p, dict) and p.get("symbol")
    }
    out, timed = [], _timed_exits(orders)
    for o in orders or []:
        m = pattern.match(str(o.get("client_order_id") or ""))
        if not m or o.get("status") != "filled" or not o.get("filled_avg_price"):
            continue
        legs = o.get("legs") or []
        if any(leg.get("status") == "filled" for leg in legs) or o.get("id") in timed:
            continue
        sym = str(o.get("symbol") or "").upper()
        pos = by_sym.get(sym)
        if not pos:
            continue
        try:
            entry = float(o["filled_avg_price"])
            current = float(pos.get("current_price") or 0)
            qty = float(o.get("filled_qty") or pos.get("qty") or 0)
        except (TypeError, ValueError):
            continue
        if entry <= 0 or current <= 0:
            continue
        stop = None
        for leg in legs:
            if leg.get("stop_price"):
                try:
                    stop = float(leg["stop_price"])
                except (TypeError, ValueError):
                    pass
        r_val = round((current - entry) / (entry - stop), 2) if (stop and stop < entry) else None
        try:
            pnl = round((current - entry) * qty, 2) if qty > 0 else round(float(pos.get("unrealized_pl") or 0), 2)
        except (TypeError, ValueError):
            pnl = 0.0
        row = {"ticker": sym, "setup": m.group(2), "entry": entry, "current": current,
               "stop": stop, "r": r_val, "pnl": pnl, "opened": o.get("filled_at")}
        if pattern is ARENA_RE:
            row["arena"] = m.group(1)
        else:
            row["level"] = m.group(1)
        out.append(row)
    return out


def summarize_open(rows: list[dict], by_keys: tuple[str, ...] = ("level", "setup")) -> dict:
    """Aggregate mark-to-market stats for open paper brackets."""
    rs = [r["r"] for r in rows if r.get("r") is not None]
    out: dict = {
        "count": len(rows),
        "up": sum((r.get("pnl") or 0) > 0 for r in rows),
        "unrealized_pl": round(sum(float(r.get("pnl") or 0) for r in rows), 2),
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
    }
    for key in by_keys:
        bucket_name = "by_confidence" if key == "level" else f"by_{key}"
        grouped = {}
        for val in sorted({str(r.get(key) or "") for r in rows if r.get(key)}):
            sub = [r for r in rows if r.get(key) == val]
            sub_rs = [r["r"] for r in sub if r.get("r") is not None]
            grouped[val] = {
                "count": len(sub),
                "up": sum((r.get("pnl") or 0) > 0 for r in sub),
                "unrealized_pl": round(sum(float(r.get("pnl") or 0) for r in sub), 2),
                "avg_r": round(sum(sub_rs) / len(sub_rs), 2) if sub_rs else None,
            }
        if grouped:
            out[bucket_name] = grouped
    return out


def summarize(closed: list[dict]) -> dict:
    by_level = {lvl: _group([r for r in closed if r["level"] == lvl]) for lvl in LEVELS
                if any(r["level"] == lvl for r in closed)}
    by_setup = {s: _group([r for r in closed if r["setup"] == s]) for s in sorted({r["setup"] for r in closed})}
    return {"closed": len(closed), "by_confidence": by_level, "by_setup": by_setup,
            "as_of": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "recent": sorted(closed, key=lambda r: str(r.get("closed")), reverse=True)[:8]}


def record(http=None) -> dict:
    """The paper record for the trade memory (journal calls this where the keys exist)."""
    acct = account(http)
    raw = _orders(http)
    try:
        positions = _call("GET", "/v2/positions", http=http)
    except Exception:
        positions = []
    pos_list = positions if isinstance(positions, list) else []
    out = summarize(trades(raw))
    ss_open = open_trades(raw, pos_list, CLIENT_RE)
    if ss_open:
        out["open"] = summarize_open(ss_open, by_keys=("level", "setup"))
    if pos_list:
        def _pl(p):
            try:
                return float(p.get("unrealized_pl") or 0)
            except (TypeError, ValueError):
                return 0.0
        pls = [_pl(p) for p in pos_list if isinstance(p, dict)]
        out["positions_open"] = {
            "count": len(pls),
            "up": sum(v > 0 for v in pls),
            "unrealized_pl": round(sum(pls), 2),
        }
    arenas = summarize_arenas(arena_trades(raw))
    ar_open = open_trades(raw, pos_list, ARENA_RE)
    if ar_open:
        arenas["open"] = summarize_open(ar_open, by_keys=("arena",))
    if arenas.get("closed") or (arenas.get("open") or {}).get("count"):
        out["arenas"] = arenas
    if room(acct) < 0.02 * float(acct.get("equity") or 0):         # an ordinary practice trade no longer fits
        out["full"] = True
    return out


# --- Strategy Arena: competing automated paper hypotheses (PA... only) ---------

def _valid_bracket_levels(item: dict) -> tuple[float, float, float] | None:
    try:
        px = float(item.get("price") or 0)
        stop = float(item.get("stop") or 0)
        target = float(item.get("target") or 0)
    except (TypeError, ValueError):
        return None
    if px > 0 and stop > 0 and target > 0 and stop < px < target:
        return px, stop, target
    return None


def arena_candidates(brief: dict | None, memory: dict | None = None) -> list[dict]:
    """Select competing Strategy Arena candidates from the live brief and memory."""
    brief = brief or {}
    evidence = brief.get("evidence") or {}
    regime = str(((brief.get("market") or {}).get("regime") or {}).get("label") or "").lower()
    filings = (brief.get("filings") or {}).get("filings") or []
    bad_8k = {
        str(f.get("ticker") or "").upper()
        for f in filings
        if any(code in (f.get("items") or []) for code in ("1.02", "2.05", "4.02"))
    }
    by_ticker: dict[str, dict] = {}
    for grp in ("focus", "candidates"):
        for item in brief.get(grp) or []:
            t = str(item.get("ticker") or "").upper()
            if t and t not in by_ticker:
                by_ticker[t] = item

    out: list[dict] = []
    ranges = brief.get("ranges") or {}
    # 1. brain_ok: BUY picks in up/mixed regimes with non-negative look-alikes
    if regime in ("up", "mixed"):
        for t, item in by_ticker.items():
            if item.get("earnings_blackout") or "BUY" not in str(item.get("verdict") or "").upper():
                continue
            ev = (evidence.get(t) or {}).get("buy") or {}
            if ev.get("edge") is not None and ev["edge"] < 0 and not ev.get("backed"):
                continue
            lv = _valid_bracket_levels(item)
            if lv:
                px, stop, target = lv
                out.append({"arena": "brain_ok", "ticker": t, "setup": "brain", "price": px, "stop": stop, "target": target})

    # 2. quality_drop: quality BUY/HOLD stocks down 4%+ today with no negative 8-K
    for t, item in by_ticker.items():
        if item.get("earnings_blackout") or t in bad_8k:
            continue
        verdict = str(item.get("verdict") or "").upper()
        if "BUY" not in verdict and "HOLD" not in verdict:
            continue
        chg = item.get("change_1d") if item.get("change_1d") is not None else item.get("day_change")
        try:
            if chg is None or float(chg) > -0.04:
                continue
        except (TypeError, ValueError):
            continue
        lv = _valid_bracket_levels(item)
        if lv:
            px, stop, target = lv
            out.append({"arena": "quality_drop", "ticker": t, "setup": "drop", "price": px, "stop": stop, "target": target})

    # 3. catalyst: trials, notable contracts, insider clusters, and 2.02 guidance 8-Ks
    cat_tickers: list[tuple[str, str]] = []
    for ch in (brief.get("trials") or {}).get("changes") or []:
        if ch.get("kind") in ("results", "completed") and ch.get("ticker"):
            cat_tickers.append((str(ch["ticker"]).upper(), "trial"))
    for c in (brief.get("contracts") or {}).get("notable") or []:
        if c.get("ticker"):
            cat_tickers.append((str(c["ticker"]).upper(), "contract"))
    for cl in (brief.get("filings") or {}).get("insider_clusters") or []:
        if cl.get("ticker"):
            cat_tickers.append((str(cl["ticker"]).upper(), "insider"))
    for f8 in filings:
        ft = str(f8.get("ticker") or "").upper()
        if ft and ft not in bad_8k and "2.02" in (f8.get("items") or []):
            cat_tickers.append((ft, "guidance"))
    seen_cat = set()
    cat_added = 0
    for t, setup in cat_tickers:
        if cat_added >= 3:
            break
        if t in seen_cat or t in bad_8k:
            continue
        seen_cat.add(t)
        lv = _valid_bracket_levels(by_ticker[t]) if t in by_ticker else None
        if lv:
            px, stop, target = lv
            out.append({"arena": "catalyst", "ticker": t, "setup": setup, "price": px, "stop": stop, "target": target})
        else:
            out.append({
                "arena": "catalyst",
                "ticker": t,
                "setup": setup,
                "price": None,
                "stop": None,
                "target": None,
                "atr_pct": float(ranges.get(t) or 0.025),
            })
        cat_added += 1

    # 4. screen_bounce: local 4-screen oversold & pullback hits with valid levels
    sc = (brief.get("screens") or {}).get("screens") or {}
    seen_sc: set[str] = set()
    for grp_name, setup_lbl in (("oversold", "bounce"), ("pullbacks", "pullback")):
        for row in (sc.get(grp_name) or [])[:4]:
            t = str(row.get("ticker") or "").upper()
            if not t or t in seen_sc or t in bad_8k:
                continue
            seen_sc.add(t)
            item = by_ticker.get(t)
            if item and item.get("earnings_blackout"):
                continue
            lv = _valid_bracket_levels(item) if item else None
            if lv is None:
                try:
                    px = float(row.get("price") or 0)
                    atr_pct = float(ranges.get(t) or 0.025)
                    if px > 0 and atr_pct > 0:
                        risk = px * max(0.015, min(0.12, 3.0 * atr_pct))
                        lv = (px, round(px - risk, 2), round(px + 2.0 * risk, 2))
                except (TypeError, ValueError):
                    lv = None
            if lv:
                px, stop, target = lv
                out.append({
                    "arena": "screen_bounce",
                    "ticker": t,
                    "setup": setup_lbl,
                    "price": px,
                    "stop": stop,
                    "target": target,
                })

    # 5. trend_macro: multi-asset ETFs above 50d & 200d MAs (non-equity only in down regime)
    t_leaders = (brief.get("market") or {}).get("trend_leaders") or []
    tm_added = 0
    for row in t_leaders:
        if tm_added >= 2:
            break
        t = str(row.get("ticker") or "").upper()
        if not t:
            continue
        is_non_eq = bool(row.get("non_equity")) if "non_equity" in row else (t not in ("SPY", "QQQ"))
        if regime == "down" and not is_non_eq:
            continue
        try:
            px = float(row.get("last") or 0)
            atr_pct = float(ranges.get(t) or 0.015)
            if px <= 0 or atr_pct <= 0:
                continue
            risk = px * max(0.015, min(0.10, 3.0 * atr_pct))
            out.append({
                "arena": "trend_macro",
                "ticker": t,
                "setup": "trend",
                "price": px,
                "stop": round(px - risk, 2),
                "target": round(px + 2.0 * risk, 2),
            })
            tm_added += 1
        except (TypeError, ValueError):
            continue
    return out


def mirror_arenas(candidates: list[dict], state: dict, now: datetime | None = None, http=None) -> list[str]:
    """Place competing Strategy Arena bracket trades on Alpaca PAPER only (0.15% risk each)."""
    now = now or datetime.now(timezone.utc)
    if not candidates or not _regular_session(now):
        return []
    book = state.setdefault("arena", {})
    done = book.setdefault("done", {})
    today = now.date().isoformat()
    sent_today = sum(1 for v in done.values() if v.get("day") == today and v.get("sent"))
    out: list[str] = []
    for cand in candidates:
        if sent_today >= ARENA_DAILY_CAP:
            break
        arena = re.sub(r"[^a-z0-9_]", "", str(cand.get("arena") or "").lower()) or "other"
        setup = re.sub(r"[^a-z]", "", str(cand.get("setup") or "").lower()) or "other"
        ticker = str(cand.get("ticker") or "").upper()
        key = f"{arena}|{ticker}"
        if not ticker or key in done:
            continue
        try:
            acct = account(http)
            equity = float(acct.get("equity") or 0)
            price = last_price(ticker, http)
            if price and (cand.get("stop") is None or cand.get("target") is None):
                atr_pct = float(cand.get("atr_pct") or 0.025)
                risk = price * max(0.015, min(0.12, 3.0 * atr_pct))
                stop, target = round(price - risk, 2), round(price + 2.0 * risk, 2)
            elif cand.get("stop") is None or cand.get("target") is None:
                done[key] = {"day": today, "sent": False, "why": f"price {price} outside stop/target"}
                continue
            else:
                stop, target = float(cand["stop"]), float(cand["target"])
            if not price or not (stop < price < target):
                done[key] = {"day": today, "sent": False, "why": f"price {price} outside stop/target"}
                continue
            qty = math.floor(min(equity * RISK / (price - stop), equity * MAX_POSITION / price))
            if qty < 1:
                done[key] = {"day": today, "sent": False, "why": "stop too wide for whole share"}
                continue
            if qty * price > room(acct):
                raise NoRoom("the practice account has no room left")
            body = {
                "symbol": ticker,
                "qty": str(qty),
                "side": "buy",
                "type": "market",
                "time_in_force": "gtc",
                "order_class": "bracket",
                "take_profit": {"limit_price": round(target, 2)},
                "stop_loss": {"stop_price": round(stop, 2)},
                "client_order_id": f"ar-{arena}-{setup}-{ticker}-{now:%Y%m%d%H%M%S}",
            }
            _call("POST", "/v2/orders", body, http=http)
            done[key] = {"day": today, "sent": True}
            sent_today += 1
            out.append(f"arena {arena}: {ticker} ({setup}), stop {stop:g}, target {target:g}")
        except NotPaper:
            raise
        except Exception as exc:
            done[key] = {"day": today, "sent": False, "why": f"{type(exc).__name__}: {str(exc)[:80]}"}
            out.append(f"arena {arena}: {ticker} ({setup}) NOT placed: {str(exc)[:120]}")
    cut = now.date().toordinal() - 7
    book["done"] = {k: v for k, v in done.items() if datetime.fromisoformat(v["day"]).toordinal() >= cut}
    return out


def arena_trades(orders: list[dict]) -> list[dict]:
    """Closed Strategy Arena bracket orders -> entry, exit, R, arena, setup."""
    out, timed = [], _timed_exits(orders)
    for o in orders or []:
        m = ARENA_RE.match(str(o.get("client_order_id") or ""))
        if not m or o.get("status") != "filled" or not o.get("filled_avg_price"):
            continue
        entry = float(o["filled_avg_price"])
        stop = exit_fill = exit_at = None
        for leg in o.get("legs") or []:
            if leg.get("stop_price"):
                stop = float(leg["stop_price"])
            if leg.get("status") == "filled" and leg.get("filled_avg_price"):
                exit_fill, exit_at = float(leg["filled_avg_price"]), leg.get("filled_at")
        if exit_fill is None and o.get("id") in timed:
            sale = timed[o["id"]]
            exit_fill, exit_at = float(sale["filled_avg_price"]), sale.get("filled_at")
        if exit_fill is None or not stop or stop >= entry:
            continue
        out.append({
            "ticker": o.get("symbol"),
            "arena": m.group(1),
            "setup": m.group(2),
            "entry": entry,
            "exit": exit_fill,
            "r": round((exit_fill - entry) / (entry - stop), 2),
            "opened": o.get("filled_at"),
            "closed": exit_at,
        })
    return out


def summarize_arenas(closed: list[dict]) -> dict:
    by_arena = {}
    for a in sorted({r["arena"] for r in closed}):
        g = _group([r for r in closed if r["arena"] == a])
        g["promote_ready"] = bool(g["trades"] >= ARENA_PROMOTE_N and (g.get("t") or 0) >= 2.5 and g["avg_r"] > 0)
        by_arena[a] = g
    return {
        "closed": len(closed),
        "by_arena": by_arena,
        "as_of": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "recent": sorted(closed, key=lambda r: str(r.get("closed")), reverse=True)[:8],
    }


def _fmt_open_bit(o: dict | None) -> str:
    if not o or not o.get("count"):
        return ""
    r_s = f", avg {o['avg_r']:+.2f}R" if o.get("avg_r") is not None else ""
    pl = o.get("unrealized_pl")
    pl_s = f", {pl:+,.0f} paper" if isinstance(pl, (int, float)) else ""
    return f"{o['count']} open ({o.get('up', 0)} up{r_s}{pl_s})"


def arena_lines(p: dict | None) -> list[str]:
    if not isinstance(p, dict):
        return []
    if "by_arena" in p:
        arenas = p
    elif isinstance(p.get("arenas"), dict):
        arenas = p["arenas"]
    else:
        return []
    closed = arenas.get("closed") or 0
    open_s = arenas.get("open") or {}
    if not closed and not open_s.get("count"):
        return []
    open_hdr = f", {_fmt_open_bit(open_s)}" if open_s.get("count") else ""
    out = ["", f"PAPER ARENA (competing strategies on Alpaca paper, the same small risk each): {closed} closed{open_hdr}"]
    by_ar = arenas.get("by_arena") or {}
    open_by_ar = open_s.get("by_arena") or {}
    for name in sorted(set(by_ar) | set(open_by_ar)):
        g = by_ar.get(name)
        og = open_by_ar.get(name)
        o_txt = ""
        if og and og.get("count"):
            r_s = f", avg {og['avg_r']:+.2f}R" if og.get("avg_r") is not None else ""
            o_txt = f" | open {og['count']} ({og.get('up', 0)} up{r_s})"
        if g:
            tag = "  [PROMOTE CANDIDATE]" if g.get("promote_ready") else ""
            out.append(f"  arena {name:<14}{g['trades']:>4} trades, won {g['won'] * 100:.0f}%, avg {g['avg_r']:+.2f}R: {g['verdict']}{o_txt}{tag}")
        elif o_txt:
            out.append(f"  arena {name:<14}   0 closed{o_txt}")
    return out


def lines(p: dict | None) -> list[str]:
    if not isinstance(p, dict):
        return []
    closed = p.get("closed") or 0
    open_s = p.get("open") or {}
    pos_open = p.get("positions_open") or {}
    if not closed and not open_s.get("count") and not pos_open.get("count"):
        return []
    open_hdr = f", {_fmt_open_bit(open_s)}" if open_s.get("count") else ""
    out = ["", f"PRACTICE TRADES (Alpaca paper account, each risking the same small share; results in R): {closed} closed{open_hdr}"]
    if pos_open.get("count"):
        pl = pos_open.get("unrealized_pl")
        pl_s = f", {pl:+,.0f} paper" if isinstance(pl, (int, float)) else ""
        out.append(f"  all open paper positions (mark-to-market): {pos_open['count']} ({pos_open.get('up', 0)} up{pl_s})")
    if p.get("full"):
        out.append("  NO ROOM: the practice account is full, so new practice trades are not being placed")
    for name, c_key, o_key in (("by level", "by_confidence", "by_confidence"), ("by setup", "by_setup", "by_setup")):
        groups = p.get(c_key) or {}
        ogroups = open_s.get(o_key) or {}
        for k in sorted(set(groups) | set(ogroups)):
            g = groups.get(k)
            og = ogroups.get(k)
            o_txt = ""
            if og and og.get("count"):
                r_s = f", avg {og['avg_r']:+.2f}R" if og.get("avg_r") is not None else ""
                o_txt = f" | open {og['count']} ({og.get('up', 0)} up{r_s})"
            if g:
                out.append(f"  {name} {k:<10}{g['trades']:>4} trades, won {g['won'] * 100:.0f}%, avg {g['avg_r']:+.2f}R: "
                           f"{g['verdict']}{o_txt}")
            elif o_txt:
                out.append(f"  {name} {k:<10}   0 closed{o_txt}")
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    p = argparse.ArgumentParser(prog="python -m stocksage.paper")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("account")
    b = sub.add_parser("buy")
    b.add_argument("ticker")
    b.add_argument("--level", required=True)
    b.add_argument("--setup", required=True)
    b.add_argument("--stop", type=float, required=True)
    b.add_argument("--target", type=float, required=True)
    c = sub.add_parser("close")
    c.add_argument("ticker")
    sub.add_parser("status")
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    if not configured():
        print(f"Paper trading is not set up here: {KEY_VAR} and {SECRET_VAR} are missing from this environment.")
        return 1
    try:
        if a.cmd == "account":
            acct = account()
            print(f"Paper account ••••{str(acct['account_number'])[-4:]}: equity {float(acct['equity']):,.2f}, "
                  f"cash {float(acct['cash']):,.2f}")
        elif a.cmd == "buy":
            o = bracket(a.ticker, a.level, a.setup, a.stop, a.target)
            print(f"Paper bracket sent: {o.get('symbol')} x{o.get('qty')} ({o.get('status')}), "
                  f"stop {a.stop}, target {a.target}, id {o.get('client_order_id')}")
        elif a.cmd == "close":
            close(a.ticker)
            print(f"Paper position in {a.ticker.upper()} closed.")
        else:
            print("\n".join(lines(record())[1:]) or "No closed practice trades yet.")
    except NotPaper as exc:
        print(f"REFUSED: {exc}")
        return 2
    except Exception as exc:
        print(f"Paper call failed: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

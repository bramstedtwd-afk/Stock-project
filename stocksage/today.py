"""StockSage Today: one blunt sheet, every account, kept current.

This is the page you read. It starts with the BOTTOM LINE per account in plain
imperatives (SELL ALL X, TRIM Y, BUY Z, or nothing), then the evidence under
each line: why, the news and trend context a trader would check, and how
look-alike setups did in the past.

How a call earns the word it gets:

  SELL / TRIM  risk rules (stop, 10-day clock, size cap) are stated as orders
               because they need no belief in the model. A model SELL on a
               holding is stated plainly too, with its look-alikes beside it.
  BUY          stated plainly ONLY when look-alike history backs it
               (analogs.Evidence.backed). Otherwise it is listed as an idea
               with the reason, never as an instruction. If the look-alike
               book has not been built, nothing is backed, so nothing is a BUY.

Context (news, sector mood, earnings, volatility) is shown but does NOT change
a call: none of it has been tested as a predictor here, so letting it veto or
promote a trade would be claiming more than has been shown. It is there so you
can overrule the sheet with your eyes open.

Nothing here places an order. Pure assembly: the network calls it makes (news,
history) are injected via the engine so tests run offline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import analogs as analog_mod
from .actions import Action, Plan

HEADLINE_CHARS = 90
MAX_CONTEXT_TICKERS = 14
LAB_FILTER_NAME = "model buys confirmed by look-alikes"
DRIVE_NAME = "StockSage Today.txt"      # the phone-readable copy in Drive


@dataclass
class Directive:
    verb: str                    # SELL | TRIM | BUY
    ticker: str
    text: str
    basis: str                   # "risk rule" | "model call"
    urgency: int = 3
    evidence: str | None = None
    context: list[str] = field(default_factory=list)
    dollars: float = 0.0
    gain: float | None = None    # estimated realised gain of a taxable sale, from average cost

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class AccountSheet:
    role: str
    title: str
    label: str
    manual: bool
    directives: list[Directive] = field(default_factory=list)
    ideas: list[str] = field(default_factory=list)       # buys history does not back
    watch: list[str] = field(default_factory=list)
    quiet: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reinvest: str | None = None                           # where sale proceeds default to
    plan: Plan | None = None                              # evidence-filtered, for alerts

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("plan", "directives")}
        d["directives"] = [x.to_dict() for x in self.directives]
        return d


@dataclass
class Sheet:
    generated_at: str
    market: list[str] = field(default_factory=list)
    trend: list[str] = field(default_factory=list)
    drivers: list[str] = field(default_factory=list)
    news_lines: list[str] = field(default_factory=list)
    news: dict = field(default_factory=dict)          # ticker -> headlines (for alerts; not saved)
    warnings: list[str] = field(default_factory=list)
    tax_notes: list[str] = field(default_factory=list)
    invest: str | None = None
    accounts: list[AccountSheet] = field(default_factory=list)
    overall_notes: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"generated_at": self.generated_at, "market": self.market, "trend": self.trend, "drivers": self.drivers, "news_lines": self.news_lines, "warnings": self.warnings, "tax_notes": self.tax_notes, "invest": self.invest,
                "accounts": [a.to_dict() for a in self.accounts],
                "overall_notes": self.overall_notes, "notes": self.notes}


# --- the look-alike gate on buying -------------------------------------------


def apply_evidence(plan: Plan, evidence_for) -> Plan:
    """A copy of the plan where only look-alike-BACKED buys stay buys.

    evidence_for(ticker, side) -> analogs.Evidence | None. A buy that history
    does not back becomes an unnumbered IDEA carrying the reason, so it can
    neither be mistaken for an instruction nor trigger an alert.
    """
    out = Plan(quiet=list(plan.quiet), notes=list(plan.notes),
               trust=dict(plan.trust), sell_trust=dict(plan.sell_trust))
    for a in plan.actions:
        if a.kind != "ENTER":
            out.actions.append(a)
            continue
        ev = evidence_for(a.ticker, "buy")
        if ev is not None and ev.backed:
            out.actions.append(a)
            continue
        why = ev.sentence() if ev is not None else (
            "Look-alike history has not been built yet (run .\\start.bat analogs)."
        )
        out.actions.append(Action(
            "IDEA", a.ticker, "WATCH", 4,
            f"Idea: {a.ticker} — the model likes it, but history does not back it",
            why, stop=a.stop, target=a.target, confidence="low",
        ))
    return out


# --- context ------------------------------------------------------------------


def _market_lines(engine) -> list[str]:
    lines = []
    try:
        spy = engine.market.history("SPY")
        if spy is not None and len(spy) > 200:
            close = spy["Close"]
            above = float(close.iloc[-1]) > float(close.iloc[-200:].mean())
            month = float(close.iloc[-1] / close.iloc[-22] - 1.0) * 100
            lines.append(
                f"SPY is {'above' if above else 'BELOW'} its 200-day average "
                f"({'uptrend' if above else 'downtrend'}), {month:+.1f}% over the past month."
            )
    except Exception:
        pass
    try:
        trends = engine.sector_trends()
        if len(trends) >= 4:
            ranked = sorted(trends.items(), key=lambda kv: kv[1], reverse=True)
            lines.append(
                f"Strongest sector: {ranked[0][0]} ({ranked[0][1]:+.2f}); "
                f"weakest: {ranked[-1][0]} ({ranked[-1][1]:+.2f})."
            )
    except Exception:
        pass
    return lines


CORE_CLASSES = [("SPY", "US stocks"), ("EFA", "foreign stocks"), ("AGG", "bonds"),
                ("GLD", "gold"), ("VNQ", "real estate")]
CORE_TREND_DAYS = 150


def _trend_sets(histories: dict) -> tuple[list[str], list[str]]:
    above, below = [], []
    for ticker, label in CORE_CLASSES:
        df = histories.get(ticker)
        if df is None or len(df) < CORE_TREND_DAYS + 1:
            continue
        close = df["Close"]
        (above if float(close.iloc[-1]) > float(close.iloc[-CORE_TREND_DAYS:].mean()) else below).append(label)
    return above, below


def core_trend_lines(histories: dict, previous: dict | None = None) -> list[str]:
    """Which broad asset classes are in an uptrend. A risk dial, not an order.

    `previous` is {"above": [...], "since": "YYYY-MM-DD"} from the last time the
    set changed; a difference is announced first, because a change of state is
    the only moment this line matters.

    Research (`research` command) found rules of this kind cut the worst drops
    sharply over 20 years but trailed plain SPY in strong bull runs and showed no
    alpha in the holdout years alone, and the owner chose growth over smoothness,
    so it is stated as context.
    """
    above, below = _trend_sets(histories)
    if not above and not below:
        return []
    out = []
    if previous and set(previous.get("above", [])) != set(above):
        went_down = sorted(set(previous["above"]) - set(above))
        went_up = sorted(set(above) - set(previous["above"]))
        moves = [f"{x} moved UP into an uptrend" for x in went_up] + \
                [f"{x} moved DOWN below its trend" for x in went_down]
        out.append(f"TREND CHANGED since {previous.get('since', 'last check')}: " + "; ".join(moves) + ".")
    total = len(above) + len(below)
    out.append(f"TREND  {len(above)} of {total} broad asset classes are above their "
               f"{CORE_TREND_DAYS}-day average"
               + (f" (up: {', '.join(above)}" if above else " (")
               + (f"{'; ' if above else ''}down: {', '.join(below)}" if below else "")
               + ").")
    out.append("TREND  Tests: this cut big drops but trailed buy-and-hold in strong years.")
    out.append("TREND  A risk dial, not an order.")
    return out


def _core_trend(engine, track: bool = False, today: datetime | None = None) -> list[str]:
    hist = {}
    for ticker, _ in CORE_CLASSES:
        try:
            hist[ticker] = engine.market.history(ticker)
        except Exception:
            hist[ticker] = None
    previous = None
    try:
        raw = engine.db.get_meta("trend_state")
        previous = json.loads(raw) if raw else None
    except Exception:
        previous = None
    lines = core_trend_lines(hist, previous)
    if track:
        try:
            above, _ = _trend_sets(hist)
            if above and (previous is None or set(previous.get("above", [])) != set(above)):
                since = (today or datetime.now()).strftime("%Y-%m-%d")
                engine.db.set_meta("trend_state", json.dumps({"above": above, "since": since}))
        except Exception:
            pass
    return lines


MAX_DRIVER_LINES = 6


def _driver_lines() -> list[str]:
    """The forces behind the market, as of the last refresh. Reads the cache only
    (the scheduled run refreshes it), so building the sheet never waits on FRED.
    Shows what is unusual; normal readings are counted, not listed."""
    try:
        from . import drivers

        path = state_dir() / "fred.parquet"
        if not path.exists():
            return []
        lines = drivers.context_lines(pd_read_parquet(path))
    except Exception:
        return []
    unusual = [ln for ln in lines if "normal)" not in ln]
    rest = len(lines) - len(unusual)
    out = unusual[:MAX_DRIVER_LINES]
    if rest:
        out.append(f"DRIVER  {rest} other forces are in their normal range. Context only: none of these "
                   "changes a call (`drivers` command for the evidence).")
    return out


def pd_read_parquet(path):
    import pandas as pd

    return pd.read_parquet(path)


MAX_NEWS_TICKERS = 30


def gather_news(engine, tickers: list[str], now_utc, fetch=None, lookup=None) -> dict[str, list[dict]]:
    """Last-7-days headlines for each ticker (Google News by company name, plus
    yfinance when it answers). Never raises; a failed source is just empty."""
    from . import news as news_mod

    try:
        names = news_mod.company_names(tickers, state_dir() / "names.json", lookup)
    except Exception:
        names = {}
    out = {}
    for t in tickers[:MAX_NEWS_TICKERS]:
        try:
            out[t] = news_mod.holding_news(t, names.get(t), engine.market, now_utc, fetch)
        except Exception:
            out[t] = []
    return out


def last_moves(engine, tickers: list[str]) -> dict[str, float]:
    moves = {}
    for t in tickers:
        try:
            df = engine.market.history(t)
            if df is not None and len(df) >= 2:
                moves[t] = float(df["Close"].iloc[-1] / df["Close"].iloc[-2] - 1.0)
        except Exception:
            pass
    return moves


def _news_context(items: list[dict] | None, now_utc) -> str:
    from . import news as news_mod

    if not items:
        return "News: nothing in the last 7 days."
    it = items[0]
    tag = "today" if now_utc - it["published"] <= news_mod.DAY else "this week"
    src = f" ({it['publisher']})" if it.get("publisher") else ""
    more = f" (+{len(items) - 1} more this week)" if len(items) > 1 else ""
    return f"News {tag}, {news_mod.age(it['published'], now_utc)}: \"{news_mod.short(it['title'])}\"{src}{more}"


def _trend_lines(sug, sector_trends: dict[str, float]) -> list[str]:
    out = []
    if sug is None:
        return out
    if getattr(sug, "why", ""):
        why = sug.why
        prefix = f"Buying case for {sug.ticker}: "
        out.append("The model's read: " + (why[len(prefix):] if why.startswith(prefix) else why))
    if sug.earnings_days is not None and sug.earnings_days <= 14:
        out.append(f"Earnings in {sug.earnings_days} days: a big move either way is possible.")
    vol = (getattr(sug, "risk", None) or {}).get("annualized_vol")
    if vol:
        out.append(f"Volatility: about {vol * 100:.0f}% a year.")
    if sug.sector and sug.sector in sector_trends:
        out.append(f"Sector ({sug.sector}) trend score {sector_trends[sug.sector]:+.2f}.")
    return out


# --- building -----------------------------------------------------------------

_RISK_KINDS = {"EXIT_STOP", "EXIT_TARGET", "EXIT_TIME", "TRIM"}


def _money(x: float | None) -> str:
    return f"${x:,.0f}" if x is not None else ""


def _directive(a: Action) -> Directive | None:
    d = _directive_text(a)
    if d is not None:
        d.dollars = float(a.dollars or 0.0)
    return d


def _directive_text(a: Action) -> Directive | None:
    if a.kind == "EXIT_STOP":
        return Directive("SELL", a.ticker, f"SELL ALL {a.ticker} (~{_money(a.dollars)}) — hit its stop",
                         "risk rule", 1)
    if a.kind == "EXIT_TARGET":
        return Directive("SELL", a.ticker, f"SELL ALL {a.ticker} (~{_money(a.dollars)}) — reached its target",
                         "risk rule", 2)
    if a.kind == "EXIT_TIME":
        return Directive("SELL", a.ticker, f"SELL ALL {a.ticker} (~{_money(a.dollars)}) — held its 10 days, not working",
                         "risk rule", 2)
    if a.kind == "TRIM":
        return Directive("TRIM", a.ticker, f"TRIM {a.ticker} by about {_money(a.dollars)} — over the size cap",
                         "risk rule", 3)
    if a.kind == "EXIT_SIGNAL":
        return Directive("SELL", a.ticker, f"SELL ALL {a.ticker} (~{_money(a.dollars)}) — the model rates it SELL",
                         "model call", 4)
    if a.kind == "ENTER":
        return Directive("BUY", a.ticker,
                         f"BUY about {_money(a.dollars)} of {a.ticker}"
                         + (" (after the sale settles)" if a.needs_sale_first else ""),
                         "model call", 3)
    return None


BROAD_INDEX = ("VTI", "VOO", "SPY", "IVV", "VT")


def _reinvest(acct: AccountSheet) -> str | None:
    """Where money from sells and trims defaults to: a broad index fund.

    Five years of testing found no stock-picking idea that beat the index, so
    the default home for proceeds is the index, not another stock. Skipped for the
    routine's account (its own playbook decides), when a plain BUY already wants
    the cash, and for proceeds that came from an index fund itself.
    """
    from .actions import ENTRY_FLOOR, INDEX_FUNDS

    if not acct.manual or any(d.verb == "BUY" for d in acct.directives):
        return None
    sold = [d for d in acct.directives if d.verb in ("SELL", "TRIM") and d.ticker not in INDEX_FUNDS]
    proceeds = sum(d.dollars for d in sold)
    if proceeds < ENTRY_FLOOR:
        return None
    sold_names = {d.ticker for d in acct.directives if d.verb in ("SELL", "TRIM")}
    held = set(acct.plan.quiet) if acct.plan else set()
    options = [t for t in BROAD_INDEX if t not in sold_names]
    dest = next((t for t in options if t in held), options[0] if options else None)
    if dest is None:
        return None
    return (f"THEN  Put the ~${proceeds:,.0f} from those sales into {dest}. "
            "Nothing tested here has beaten a broad index, so that is the default home for it.")


def tax_line(d: Directive, position: dict | None, role: str) -> str | None:
    """What selling this slice means for tax, estimated from the average cost.

    An estimate on purpose: the holding period (short or long term) needs the
    actual tax lots, which this account link does not have per account.
    """
    if d.verb not in ("SELL", "TRIM") or not d.dollars:
        return None
    if role == "roth":
        return "Tax: none. Sales inside a Roth IRA are tax-free."
    if not position:
        return None
    price, avg = float(position.get("price") or 0), float(position.get("avg_cost") or 0)
    if price <= 0 or avg <= 0:
        return None
    d.gain = round(d.dollars * (1.0 - avg / price), 2)
    if d.gain >= 0:
        return (f"Tax: realises roughly +${d.gain:,.0f} of gain (from your average cost of "
                f"${avg:,.2f}). Short or long term depends on when you bought.")
    return (f"Tax: realises a loss of about ${-d.gain:,.0f}, which can offset gains elsewhere "
            "(watch the 30-day wash-sale rule if you buy it back).")


def roth_first_notes(accounts: list[AccountSheet]) -> list[str]:
    """Same name trimmed in the Roth and in a taxable account: lean on the Roth."""
    roth = {d.ticker for a in accounts if a.role == "roth" for d in a.directives if d.verb == "TRIM"}
    out = []
    for a in accounts:
        if a.role == "roth":
            continue
        for d in a.directives:
            if d.verb == "TRIM" and d.ticker in roth and d.gain and d.gain > 0:
                out.append(f"{d.ticker} is trimmed in your Roth and in {a.label}. Doing more of the "
                           f"trim in the Roth (tax-free) avoids tax on up to about ${d.gain:,.0f} of gain.")
    return out


def tax_loss_candidates(positions: list[dict], min_loss_dollars: float = 50.0,
                        min_loss_pct: float = -0.05) -> list[str]:
    """Flag taxable positions with material unrealized losses for year-end tax-loss harvesting."""
    out = []
    for p in positions or []:
        t = str(p.get("ticker") or "").upper()
        shares = float(p.get("shares") or p.get("quantity") or 0)
        price = float(p.get("price") or 0)
        avg = float(p.get("avg_cost") or 0)
        if not t or shares <= 0 or price <= 0 or avg <= 0 or price >= avg:
            continue
        pct = price / avg - 1.0
        loss = (price - avg) * shares
        if pct <= min_loss_pct and loss <= -abs(min_loss_dollars):
            out.append(
                f"Tax-loss candidate {t}: down {pct:.1%} (~${-loss:,.0f} unrealized loss from "
                f"${avg:,.2f} avg cost) — selling before year-end can offset gains (wait 30 days before rebuying)."
            )
    return out


def wash_sale_timers(db, now: datetime | None = None) -> list[str]:
    """Check recent taxable-window sells (last 30 days) and report days left until wash-sale window clears."""
    if db is None:
        return []
    now = now or datetime.now()
    cutoff = (now.date() - timedelta(days=30)).isoformat() if hasattr(now, "date") else ""
    try:
        rows = db.conn.execute(
            "SELECT ticker, side, quantity, price, executed_at FROM rh_orders "
            "WHERE executed_at >= ? ORDER BY executed_at ASC",
            (cutoff,),
        ).fetchall()
    except Exception:
        return []
    avg_buy: dict[str, list[tuple[float, float]]] = {}
    recent_losses: dict[str, str] = {}
    for r in rows:
        t = str(r["ticker"] or "").upper()
        side = str(r["side"] or "").lower()
        qty, px = float(r["quantity"] or 0), float(r["price"] or 0)
        at = str(r["executed_at"] or "")[:10]
        if side == "buy" and qty > 0 and px > 0:
            avg_buy.setdefault(t, []).append((qty, px))
        elif side == "sell" and qty > 0 and px > 0 and t in avg_buy:
            tot_q = sum(q for q, _ in avg_buy[t])
            if tot_q > 0:
                avg_p = sum(q * p for q, p in avg_buy[t]) / tot_q
                if px < avg_p:
                    recent_losses[t] = at
    out = []
    today_d = now.date()
    for t, sold_day in sorted(recent_losses.items()):
        try:
            sold_d = datetime.fromisoformat(sold_day).date()
        except ValueError:
            continue
        days_since = (today_d - sold_d).days
        if 0 <= days_since < 30:
            left = 30 - days_since
            out.append(f"Wash-sale timer {t}: sold at a loss {sold_day} ({left} day(s) left before 30-day window clears).")
    return out


def concentration_stress(accounts: list[dict], shock: float = -0.20) -> list[str]:
    """Portfolio-wide stress note for any single non-index stock above 20% of combined holdings."""
    from .actions import INDEX_FUNDS

    by_ticker: dict[str, float] = {}
    total = 0.0
    for entry in accounts or []:
        for p in entry.get("positions") or []:
            t = str(p.get("ticker") or "").upper()
            val = float(p.get("market_value") or p.get("equity") or (float(p.get("shares") or p.get("quantity") or 0) * float(p.get("price") or 0)))
            if t and val > 0:
                by_ticker[t] = by_ticker.get(t, 0.0) + val
                total += val
    if total <= 0:
        return []
    out = []
    for t, val in sorted(by_ticker.items(), key=lambda kv: -kv[1]):
        if t in INDEX_FUNDS:
            continue
        share = val / total
        if share > 0.20:
            hit_pct = share * shock
            hit_dollars = val * abs(shock)
            out.append(
                f"Stress test: {t} is {share:.0%} of your total holdings — a {abs(shock):.0%} drop in {t} "
                f"alone cuts your combined portfolio by {hit_pct:.1%} (~${hit_dollars:,.0f})."
            )
    return out


ACCOUNT_WORDS = {"roth": "Roth IRA", "personal": "personal account", "agentic": "agentic account"}


def invest_plan() -> dict | None:
    """The owner's monthly index contribution, from .env (`invest` command)."""
    import os

    try:
        amount = float(os.environ.get("STOCKSAGE_MONTHLY_INVEST") or 0)
    except ValueError:
        return None
    if amount <= 0:
        return None
    return {"amount": amount,
            "fund": (os.environ.get("STOCKSAGE_MONTHLY_INVEST_FUND") or "VTI").strip().upper(),
            "account": (os.environ.get("STOCKSAGE_MONTHLY_INVEST_ACCOUNT") or "roth").strip().lower()}


def bought_this_month(db, fund: str, now: datetime) -> float:
    """Dollars of `fund` bought since the 1st, from the order mirror."""
    start = now.strftime("%Y-%m-01")
    try:
        rows = db.conn.execute(
            "SELECT quantity, price FROM rh_orders WHERE ticker = ? AND side = 'buy' AND executed_at >= ?",
            (fund, start)).fetchall()
    except Exception:
        return 0.0
    return float(sum(r["quantity"] * r["price"] for r in rows))


def invest_line(db, now: datetime, plan: dict | None = None) -> str | None:
    plan = plan if plan is not None else invest_plan()
    if not plan:
        return None
    where = ACCOUNT_WORDS.get(plan["account"], plan["account"])
    done = bought_this_month(db, plan["fund"], now)
    if done >= 0.9 * plan["amount"]:
        return f"MONTHLY  Done: about ${done:,.0f} of {plan['fund']} bought this month."
    left = plan["amount"] - done
    return (f"MONTHLY  Put ${left:,.0f} into {plan['fund']} in your {where} this month"
            + (f" (${done:,.0f} already in)." if done > 0 else "."))


def lab_status(db) -> str:
    """Has the look-alike filter itself passed an out-of-sample test?"""
    when = db.get_meta("lab_at")
    if not when:
        return ("The look-alike filter has not been tested out of sample yet "
                "(run .\\start.bat lab), so treat a BUY as a lead, not a verdict.")
    passed = LAB_FILTER_NAME in (db.get_meta("lab_winners") or "")
    when = when[:10]
    if passed:
        return f"The look-alike filter passed an out-of-sample test on {when}."
    return (f"The look-alike filter did NOT pass its out-of-sample test on {when}: "
            f"history agreeing with a call has not been shown to improve results, so treat a BUY as a lead.")


def build_sheet(engine, client, suggestions=None, book="auto", news: bool = True,
                now: datetime | None = None, plans: dict | None = None,
                track: bool = False, news_fetch=None, name_lookup=None) -> Sheet:
    """Assemble the sheet for every account under the login."""
    from .advisor import plans_for_accounts

    now = now or datetime.now()
    result = plans or plans_for_accounts(engine, client, suggestions, entries_override="always")
    by_ticker = result.get("suggestions", {})
    if book == "auto":
        book = analog_mod.AnalogBook.load()

    ev_cache: dict[tuple[str, str], analog_mod.Evidence | None] = {}

    def evidence_for(ticker: str, side: str):
        key = (ticker, side)
        if key not in ev_cache:
            sug = by_ticker.get(ticker)
            ev_cache[key] = (
                book.evidence(sug.signals, side) if (book is not None and sug is not None and sug.signals)
                else None
            )
        return ev_cache[key]

    try:
        sector_trends = engine.sector_trends()
    except Exception:
        sector_trends = {}

    sheet = Sheet(generated_at=now.strftime("%a %d %b %Y, %H:%M"),
                  market=_market_lines(engine), trend=_core_trend(engine, track, now), drivers=_driver_lines(), warnings=list(result.get("warnings", [])),
                  overall_notes=list(result.get("overall_notes", [])))
    if book is None:
        sheet.notes.append(
            "Look-alike history is not built yet, so no BUY can be stated plainly. "
            "Build it once with .\\start.bat analogs (a few minutes).")
    elif book.stale:
        sheet.notes.append(
            f"Look-alike history is {book.age_days:.0f} days old; refresh it with .\\start.bat analogs.")

    from datetime import timezone

    from . import news as news_mod

    now_utc = (now.astimezone(timezone.utc) if now.tzinfo else now.astimezone().astimezone(timezone.utc))
    held = sorted({p["ticker"] for e in result["accounts"] for p in e.get("positions", [])})
    if news:
        sheet.news = gather_news(engine, held, now_utc, news_fetch, name_lookup)
        sheet.news_lines = news_mod.sheet_lines(sheet.news, last_moves(engine, held), now_utc)
    for entry in result["accounts"]:
        positions_by = {p["ticker"]: p for p in entry.get("positions", [])}
        filtered = apply_evidence(entry["plan"], evidence_for)
        acct = AccountSheet(role=entry["role"], title=entry["title"], label=entry["label"],
                            manual=entry["manual"], quiet=list(filtered.quiet),
                            notes=[n for n in filtered.notes], plan=filtered)
        for a in filtered.actions:
            d = _directive(a)
            if d is None:
                if a.kind == "IDEA":
                    acct.ideas.append(a.ticker)
                elif a.kind in ("HEADS_UP", "WATCH", "HOLD_PAST_TIME"):
                    acct.watch.append(a.headline)
                continue
            side = "buy" if d.verb == "BUY" else "sell"
            sug = by_ticker.get(d.ticker)
            ev = evidence_for(d.ticker, side) if d.basis == "model call" else None
            if ev is None and d.basis == "model call":
                d.evidence = ("Look-alikes: history has not been built yet.")
            elif ev is not None:
                d.evidence = ev.sentence()
            d.context.append(a.why)
            tax = tax_line(d, positions_by.get(d.ticker), entry["role"])
            if tax:
                d.context.append(tax)
            if d.verb == "TRIM":
                d.context.append("This is about size, not a verdict on the stock.")
            d.context += _trend_lines(sug, sector_trends)
            if news:
                if d.ticker not in sheet.news and len(sheet.news) < MAX_NEWS_TICKERS:
                    sheet.news.update(gather_news(engine, [d.ticker], now_utc, news_fetch, name_lookup))
                d.context.append(_news_context(sheet.news.get(d.ticker), now_utc))
            acct.directives.append(d)
        acct.directives.sort(key=lambda d: d.urgency)
        acct.reinvest = _reinvest(acct)
        sheet.accounts.append(acct)
    sheet.tax_notes = roth_first_notes(sheet.accounts)
    for entry in result["accounts"]:
        if entry.get("manual") and entry.get("role") != "roth":
            sheet.tax_notes += tax_loss_candidates(entry.get("positions") or [])
    sheet.tax_notes += wash_sale_timers(engine.db, now)
    sheet.warnings += concentration_stress(result["accounts"])
    sheet.invest = invest_line(engine.db, now)
    if any(d.verb == "BUY" for a in sheet.accounts for d in a.directives):
        sheet.notes.append(lab_status(engine.db))
    from . import scorekeeping

    sheet.notes += (scorekeeping.update(engine, sheet, now.date() if now else None)
                    if track else scorekeeping.lines(engine.db))
    return sheet


# --- rendering ----------------------------------------------------------------


def _heading(a: AccountSheet) -> str:
    """'PERSONAL  Margin ••••2885', without saying 'Roth IRA' twice."""
    if a.label.lower().startswith(a.title.lower()):
        return a.label.upper()
    return f"{a.title.upper()}  {a.label}".rstrip()


def _tag(d: Directive) -> str:
    if d.basis == "risk rule":
        return "RULE"
    if d.evidence and "does NOT back" in d.evidence:
        return "MODEL, look-alikes do not back it"
    return "MODEL"


def _bottom_line(a: AccountSheet) -> list[str]:
    how = "you reply 'confirm' in the routine" if not a.manual else "you place these yourself"
    # The label (e.g. "Margin ••••1234") tells two accounts of the same role apart.
    out = [f"{_heading(a)}  ({how})"]
    sells = [d for d in a.directives if d.verb in ("SELL", "TRIM")]
    buys = [d for d in a.directives if d.verb == "BUY"]
    for d in sells + buys:
        out.append(f"  {d.text}   [{_tag(d)}]")
    if not buys:
        if a.ideas:
            out.append(f"  BUY: nothing. Ideas history does not back: {', '.join(a.ideas)}.")
        else:
            out.append("  BUY: nothing.")
    if not sells:
        out.append("  SELL: nothing.")
    if a.reinvest:
        out.append(f"  {a.reinvest}")
    return out


def render_text(sheet: Sheet) -> str:
    from .actions import order_ticket  # noqa: F401  (kept for parity with the CLI)

    lines = [f"STOCKSAGE TODAY  —  {sheet.generated_at}", "=" * 66]
    for m in sheet.market:
        lines.append(f"MARKET  {m}")
    lines += sheet.trend
    lines += sheet.drivers
    lines.append("ACCOUNTS READ  " + (", ".join(a.label for a in sheet.accounts) or "none"))
    for w in sheet.warnings:
        lines.append(f"HEADS UP  {w}")
    lines += ["", "BOTTOM LINE", "-" * 66]
    # Concentration across every account is the largest risk that needs no model
    # to see, so it leads.
    for n in sheet.overall_notes:
        lines.append(f"BIGGEST RISK  {n}")
    for n in sheet.tax_notes:
        lines.append(f"TAX  {n}")
    if sheet.invest:
        lines.append(sheet.invest)
    if sheet.overall_notes or sheet.tax_notes or sheet.invest:
        lines.append("")
    for a in sheet.accounts:
        lines += _bottom_line(a) + [""]
    if sheet.news_lines:
        lines += ["NEWS ON WHAT YOU OWN  (last 24 hours marked TODAY, then the past week)", "-" * 66]
        lines += sheet.news_lines + [""]
    # The model's track record is the same for every account: say it once.
    record = []
    for a in sheet.accounts:
        for n in a.notes:
            if n.startswith(("Model's BUY calls", "Model's SELL calls")) and n not in record:
                record.append(n)
    lines += ["", "DETAIL", "-" * 66]
    for a in sheet.accounts:
        lines.append(_heading(a))
        if not a.directives and not a.watch:
            lines.append("  Nothing to do.")
        for d in a.directives:
            lines.append(f"  {d.text}   [{d.basis}]")
            for c in d.context:
                lines.append(f"      · {c}")
            if d.evidence:
                lines.append(f"      · {d.evidence}")
            if a.manual and d.verb in ("SELL", "TRIM", "BUY"):
                lines.append(f"      DO IT: https://robinhood.com/us/en/stocks/{d.ticker}/")
        for w in a.watch:
            lines.append(f"  watch: {w}")
        if a.quiet:
            lines.append(f"  No action needed: {', '.join(a.quiet)}")
        for n in a.notes:
            if n not in record:
                lines.append(f"  {n}")
        lines.append("")
    if record:
        lines.append("MODEL RECORD (all accounts)")
        lines += [f"  {n}" for n in record] + [""]
    for n in sheet.notes:
        lines.append(n)
    lines += ["", "StockSage never places orders. Context (news, sector) is shown for you to weigh; "
              "it does not change a call."]
    return "\n".join(lines)


# --- saving -------------------------------------------------------------------


def state_dir() -> Path:
    import os

    override = os.environ.get("STOCKSAGE_STATE")
    return Path(override).expanduser() if override else Path("~/.stocksage").expanduser()


def save_local(sheet: Sheet, text: str | None = None) -> Path:
    base = state_dir()
    base.mkdir(parents=True, exist_ok=True)
    (base / "today.json").write_text(json.dumps(sheet.to_dict(), indent=2), encoding="utf-8")
    path = base / "today.txt"
    path.write_text(text or render_text(sheet), encoding="utf-8")
    return path

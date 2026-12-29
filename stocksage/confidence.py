"""Confidence: how did situations like this one actually turn out?

The trader's freedom scales with confidence, so confidence must mean something
measurable, not a feeling. It is built from evidence about SIMILAR situations,
each counted only when there is enough of it:

  1. Look-alikes (the strongest): the 150 most similar past setups by signal
     fingerprint (trend, momentum, RSI, volume, relative strength...) from
     StockSage's walk-forward history, averaged per date, measured against the
     market after costs over the next week (analogs.py). BACKED = the 95% lower
     bound clears zero.
  2. The trader's own record on this kind of trade: same setup, same play,
     same asset class, once a group has 10+ closed trades (journal.py).
  3. The market agrees: bitcoin's trend for crypto. For stocks the mood (up, down, mixed)
     earns no points since v56: SPY's next 5 days were better after "down" than after "up".
     In a down market last week's move counts instead (`_week_move`).
  4. Live confirmations the trader sees right now (each one an independent
     reason): a fresh catalyst, strength vs its sector/market today, volume
     well above average.
  5. The trader's graded IDEAS (trades considered, taken or not, checked 5
     days later): cheaper evidence, used only while the setup has no 10-trade
     record, and weighted lower.

Brake: once the trades' own results have given back 10% of the account from
their best point, new trades are LOW size whatever the score, until they win
it back. Market moves of parked cash do not count: they say nothing about the
trader's decisions (in the scenario lab the two versions earned about the
same; a brake costs ~2% a year in chop and saves ~2% of drawdown when no setup
has an edge). Selling is never braked.

Discipline (the trade memory's `discipline`, rebuilt at every note; it resets
each trading day, so a bad day never turns into a timid week):
  DAILY LIMIT  account 4%+ down on the day: NO new buys until tomorrow.
  NO REVENGE   a name sold at a loss today: NO buying it back today.
  COOL-OFF     2 losing sales in a row, the latest today: the next buy is LOW,
               until a winning sale or tomorrow.

Score -> level -> what the trader may do (defaults, the owner set no hard caps):
  HIGH   (>= 4) : no size limit beyond settled cash; may add to a winner.
  MEDIUM (2-3)  : up to a quarter of the account.
  LOW    (0-1)  : a test position, about 5-8% of the account.
  NO     (< 0)  : do not open. Exits are never gated by confidence.

Confidence is graded too: every buy's TAG carries its level ("[HIGH] why..."),
and the scorecard groups trades by it. It is reported, not enforced: the
scenario lab found capping HIGH whenever HIGH trailed LOW cost 2-3% a year
with no drawdown benefit (10 trades of each is mostly luck).

Standard library only: `python -m stocksage.confidence TICKER --setup pullback`.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

LEVELS = (("HIGH", 4), ("MEDIUM", 2), ("LOW", 0))
SIZE_GUIDE = {"HIGH": "no limit beyond settled cash; may add to a winner",
              "MEDIUM": "up to 25% of the account", "LOW": "a test position, 5-8% of the account",
              "NO": "do not open (exits are never gated)",
              "PARK": "park idle cash by the playbook's rule (section 4): up to two thirds of settled cash"}
INVERSE_FUNDS = {"SH", "PSQ", "RWM", "DOG", "SDS", "QID", "TWM", "DXD", "SPXU", "SPXS", "SQQQ", "TZA", "SDOW"}
WEEK_EDGE = 0.20          # the top and bottom fifth of last week's movers (v56, down markets only)
MIN_GROUP = 10
MIN_IDEAS = 20
MIN_IDEA_DAYS = 20        # separate days required to ADD points, lift size, or calibrate
MIN_LOSER_DAYS = 10       # separate days required to REFUSE/CAP losing idea groups (asymmetric safety)
CHASE_EXEMPT = {"inverse", "defensive", "bounce", "fear", "index"}
BRAKE_AT = -0.10          # account this far below its peak: new trades at LOW size until it recovers


def _idea_days(group: dict | None) -> int:
    g = group or {}
    if g.get("days") is not None:
        return int(g["days"])
    return int(g.get("ideas") or 0)


def _effective_regime(regime: str | None, memory: dict | None) -> str | None:
    raw = regime if (regime or "").strip() else (memory or {}).get("regime_now")
    val = str(raw or "").strip().lower()
    return val or None


def _adj(group: dict) -> float:
    v = group.get("avg_adj")
    return (group.get("avg_return") or 0.0) if v is None else v


def _lookalike_points(ev: dict | None) -> tuple[int, str]:
    if not ev or ev.get("edge") is None:
        return 0, "no look-alike history for this ticker"
    edge, lower = ev["edge"], ev.get("lower")
    upper = edge + (edge - lower) if lower is not None else None
    where = (f"{ev.get('n', '?')} look-alikes over {ev.get('dates', '?')} dates: {edge:+.2%} a week vs the market "
             f"after costs ({(ev.get('hit_rate') or 0):.0%} went this way)")
    if ev.get("backed"):
        return 3, where + " - history BACKS it"
    if upper is not None and upper < 0:
        return -3, where + " - history says it LOSES"
    return (1, where + " - leans right, not proven") if edge > 0 else (-1, where + " - leans wrong")


def _record_points(group: dict | None, label: str) -> tuple[int, str]:
    if not group or group.get("trades", 0) < MIN_GROUP:
        n = (group or {}).get("trades", 0)
        return 0, f"your {label}: {n} closed trades, too few to count"
    v = group.get("verdict", "")
    avg = group.get("avg_adj")
    avg = (group.get("avg_return") or 0.0) if avg is None else avg
    desc = f"your {label}: {group['trades']} trades, avg {avg:+.1%} vs the market, {v}"
    if v.startswith("working"):
        return 2, desc
    if v.startswith("losing"):
        return -3, desc
    return (1 if avg > 0 else -1), desc


def _idea_points(group: dict | None, setup: str) -> tuple[int, str]:
    """Graded ideas (trades considered, taken or not) are cheaper evidence than real
    trades: they count only when the setup has no 10-trade record. A setup whose ideas
    have WORKED (a decided verdict across MIN_IDEA_DAYS separate days) earns as much as
    a working trade record."""
    if not group or group.get("ideas", 0) < MIN_IDEAS:
        return 0, f"your '{setup}' ideas: {(group or {}).get('ideas', 0)} graded, too few to count"
    if _idea_days(group) < MIN_IDEA_DAYS:
        return 0, (f"your '{setup}' ideas: {group.get('ideas', 0)} graded over {_idea_days(group)} day(s), "
                   f"need {MIN_IDEA_DAYS} separate days to count")
    v = group.get("verdict", "")
    desc = f"your '{setup}' ideas: {group['ideas']} graded, avg {group.get('avg_5d', 0):+.1%} over 5 days, {v}"
    if v.startswith("working"):
        return 2, desc
    if v.startswith("losing"):
        return -2, desc
    return 0, desc


LOSING_AVG = -0.01        # graded ideas this far behind the market on average (20+ of them) = a losing record


def _clearly_behind(group: dict | None, n_key: str, avg_key: str, need: int, *, min_days: int = 0) -> bool:
    g = group or {}
    if min_days and _idea_days(g) < min_days:
        return False
    if str(g.get("verdict", "")).startswith("losing"):
        return g.get(n_key, 0) >= need
    avg = g.get(avg_key)
    return g.get(n_key, 0) >= need and avg is not None and avg <= LOSING_AVG \
        and not str(g.get("verdict", "")).startswith("working")


def _losing_setup(memory: dict, setup: str, *, regime: str | None = None) -> str:
    """Why this setup's own record caps a buy at LOW ("" when it does not). Playbook v48:
    momentum ideas lost 2.3% vs the market over 79 graded; a high score from other
    evidence must not put full size behind a setup the record says loses. The cap lifts
    by itself once the record recovers."""
    if not setup or setup == "index":
        return ""
    trades = (memory.get("by_setup") or {}).get(setup)
    if _clearly_behind(trades, "trades", "avg_adj", MIN_GROUP):
        return f"your '{setup}' trades: {trades['trades']} closed, avg {_adj(trades):+.1%} vs the market"
    ideas = memory.get("ideas") or {}
    reg = _effective_regime(regime, memory)
    looks = [((ideas.get("by_setup") or {}).get(setup), "")]
    if reg:
        looks.append(((ideas.get("by_setup_regime") or {}).get(f"{setup}|{reg}"), f" in a {reg} market"))
    for g, label in looks:
        if _clearly_behind(g, "ideas", "avg_5d", MIN_IDEAS, min_days=MIN_LOSER_DAYS):
            return f"your '{setup}' ideas{label}: {g['ideas']} graded, avg {g.get('avg_5d', 0):+.1%} over 5 days"
    return ""


PROVEN_IDEAS = 30         # deduped graded ideas before a losing setup is blocked (10+ separate days)
PROVEN_T = -3.0           # real trades t threshold for blocking a proven loser
PROVEN_IDEA_T = -2.0      # clustered t threshold for blocking a proven-loser idea group


def _proven_loser(memory: dict, setup: str, *, regime: str | None = None) -> str:
    """Why this setup must not be opened at all ("" when it may). Real trades keep 10+ trades
    and t <= -3.0. Deduplicated graded ideas require 30+ ideas over 10+ separate days with
    clustered t <= -2.0 and avg <= -1% (lower bar to refuse risk than to add it). Ideas keep
    being written and graded, so the block lifts by itself when the record recovers."""
    if not setup or setup == "index":
        return ""
    trades = (memory.get("by_setup") or {}).get(setup) or {}
    if (trades.get("trades") or 0) >= MIN_GROUP and (trades.get("t") or 0) <= PROVEN_T and _adj(trades) < 0:
        return f"your '{setup}' trades: {trades['trades']} closed, avg {_adj(trades):+.1%} vs the market (t {trades['t']:.1f})"
    ideas = memory.get("ideas") or {}
    reg = _effective_regime(regime, memory)
    looks = [((ideas.get("by_setup") or {}).get(setup), "")]
    if reg:
        looks.append(((ideas.get("by_setup_regime") or {}).get(f"{setup}|{reg}"), f" in a {reg} market"))
    for g, label in looks:
        g = g or {}
        if ((g.get("ideas") or 0) >= PROVEN_IDEAS and _idea_days(g) >= MIN_LOSER_DAYS
                and (g.get("t") or 0) <= PROVEN_IDEA_T and (g.get("avg_5d") or 0) <= LOSING_AVG):
            return (f"your '{setup}' ideas{label}: {g['ideas']} graded, avg {g['avg_5d']:+.1%} over 5 days "
                    f"(t {g['t']:.1f})")
    return ""


def todays_discipline(memory: dict | None, now: datetime | None = None) -> dict:
    """The memory's discipline state, only if it was worked out for today (Eastern)."""
    from zoneinfo import ZoneInfo

    d = (memory or {}).get("discipline") or {}
    today = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York")).date().isoformat()
    return d if d.get("day") == today else {}


def _discipline(level: str, reasons: list[str], d: dict, ticker: str) -> str:
    if d.get("limit_hit"):
        reasons.append(f"DAILY LIMIT: the account is {d.get('day_change', 0):+.1%} today (limit "
                       f"{d.get('limit', -0.04):.0%}): no new buys until tomorrow, exits and stops only")
        return "NO"
    if ticker and ticker.upper() in (d.get("stopped_today") or []):
        reasons.append(f"NO REVENGE: you sold {ticker.upper()} at a loss today; it can be bought again tomorrow")
        return "NO"
    if d.get("cool_off") and level in ("HIGH", "MEDIUM"):
        reasons.append(f"COOL-OFF: {d.get('losses_in_a_row')} losing sales in a row, the latest today: this buy is "
                       "test size; full size again after a winning sale or tomorrow")
        return "LOW"
    return level


def jump_from_percent(pct: float | None) -> float | None:
    """The command line's --jump is ALWAYS percent. Passing it on raw let the old
    guess (above 1 = percent, else a fraction) read --jump 0.9 (AMZN, 2026-11-30) as 90%."""
    return None if pct is None else pct / 100


def _chase(memory: dict, jump: float | None, setup: str) -> tuple[int, str, str | None]:
    """A buy right after a big one-day jump (points, reason, the highest level allowed).

    The trader's two HIGH buys after the switch (AMD, ORCL, Nov 11) were both bought the
    day after a 9% jump and both lost; its momentum ideas were losing too. So until the
    record of buy-after-a-jump ideas is decided, such a buy costs a point and can be MEDIUM
    at most. Once decided, the record rules: working lifts the limit, losing costs 2 and
    caps it at LOW."""
    from .journal import JUMP_AT

    if jump is None or setup in CHASE_EXEMPT:
        return 0, "", None
    jump = jump / 100 if abs(jump) > 1 else jump
    if jump < JUMP_AT:
        return 0, "", None
    g = ((memory.get("ideas") or {}).get("by_condition") or {}).get("jump") or {}
    enough_days_add = _idea_days(g) >= MIN_IDEA_DAYS
    enough_days_lose = _idea_days(g) >= MIN_LOSER_DAYS
    if enough_days_add and str(g.get("verdict", "")).startswith("working"):
        return 0, (f"CHASE: up {jump:.0%} on the day, but your buy-after-a-jump ideas work ({g['ideas']} graded, "
                   f"avg {g.get('avg_5d', 0):+.1%} over 5 days): no penalty"), None
    if enough_days_lose and str(g.get("verdict", "")).startswith("losing"):
        return -2, (f"CHASE: up {jump:.0%} on the day, and your buy-after-a-jump ideas lose ({g['ideas']} graded, "
                    f"avg {g.get('avg_5d', 0):+.1%} over 5 days): test size at most"), "LOW"
    n = g.get("ideas", 0)
    if _clearly_behind(g, "ideas", "avg_5d", MIN_IDEAS, min_days=MIN_LOSER_DAYS):
        return -1, (f"CHASE: up {jump:.0%} on the day, and your buy-after-a-jump ideas trail the market ({n} graded, "
                    f"avg {g.get('avg_5d', 0):+.1%} over 5 days): test size at most until that record turns"), "LOW"
    return -1, (f"CHASE: up {jump:.0%} on the day; buys right after a big jump are not proven yet "
                f"({n} graded ideas, need {MIN_IDEAS} and a verdict): MEDIUM at most"), "MEDIUM"


def _week_move(week, regime: str | None) -> tuple[int, str, bool]:
    """Last week's move, in a DOWN market only (points, reason, refuse?). On the S&P 500 as it
    really was, 2006-2026, bought at the next close and held 5 days while the mood was down:
    last week's worst fifth beat the average stock by 0.40% (t 2.8) and its best fifth trailed
    by 0.29% (t -2.7), the same sign in every 5-year block. In other moods it was about zero.
    `week` = [5-day return minus SPY's, rank 0 (worst) to 1 (best) among the scanned stocks]."""
    if regime != "down":
        return 0, "", False
    if not week or len(week) < 2 or week[0] is None or week[1] is None:
        return 0, "last week's move against the scanned stocks: not in the brief", False
    gap, rank = float(week[0]), float(week[1])
    if rank >= 1 - WEEK_EDGE:
        return 0, f"LAST WEEK'S WINNER: {gap:+.1%} against SPY over 5 days, top fifth of the scanned stocks", True
    if rank <= WEEK_EDGE:
        return 1, (f"last week's laggard: {gap:+.1%} against SPY over 5 days, bottom fifth of the scanned stocks; "
                   "in a down market these beat the average stock over the next week"), False
    return 0, f"last week's move {gap:+.1%} against SPY: middle of the scanned stocks", False


def _condition_points(memory: dict, jump: float | None, setup: str, confirmations: int) -> tuple[int, str]:
    """Self-correcting points from graded market conditions (`drop` -5%+ vs `calm` flat-day buys)."""
    from .journal import JUMP_AT

    if jump is None or setup in ("inverse", "index"):
        return 0, ""
    j = jump / 100 if abs(jump) > 1 else jump
    conds = (memory.get("ideas") or {}).get("by_condition") or {}
    if j <= -JUMP_AT:
        g = conds.get("drop") or {}
        n = g.get("ideas") or 0
        avg = g.get("avg_5d") or 0
        t_val = g.get("t") or 0
        if n >= MIN_IDEAS and _idea_days(g) >= MIN_IDEA_DAYS and (
            str(g.get("verdict", "")).startswith("working") or (avg >= 0.015 and t_val >= 2.0)
        ):
            return 1, (f"DROP: down {-j:.0%} today, and your buy-after-a-5%-drop ideas lean right "
                       f"({n} graded, avg {avg:+.1%} over 5 days)")
    elif abs(j) < JUMP_AT and confirmations == 0:
        g = conds.get("calm") or {}
        n = g.get("ideas") or 0
        if str(g.get("verdict", "")).startswith("losing") and n >= MIN_IDEAS and _idea_days(g) >= MIN_IDEA_DAYS:
            return -1, (f"CALM DAY: flat day with 0 live confirmations, and your calm-day buy ideas lose "
                        f"({n} graded, avg {g.get('avg_5d', 0):+.1%} over 5 days): wait for a catalyst or dip")
    return 0, ""


CALIBRATE_N = 30          # graded ideas (or trades) needed at each of HIGH and LOW before sizes may widen
CALIBRATE_T = 2.0         # how clearly HIGH must beat LOW (t of the gap)
RISK_MULT = {"HIGH": 2.0, "MEDIUM": 1.0, "LOW": 0.5}   # x the risk guide, only once calibrated


def _stats(g: dict | None, n_key: str, avg_key: str) -> tuple[int, float | None, float | None]:
    """(n, average, standard error) of a graded group; the SE is backed out of its t."""
    g = g or {}
    n, avg, t = g.get(n_key, 0), g.get(avg_key), g.get("t")
    if not n or avg is None:
        return 0, None, None
    se = abs(avg / t) if t else None
    return n, avg, se


def calibration(memory: dict | None) -> dict:
    """Has confidence earned the right to change size? HIGH must beat LOW, clearly, over enough
    examples of ONE kind: graded ideas, closed trades, or practice trades in the paper account
    (each compared only with itself). Until then every level risks the plain guide (section 3a):
    leaning on an unproven label only amplifies luck (the scenario lab: risking 2x on HIGH from
    day one lost up to 6% in fast markets; doing it only once proven never cost anything). Once
    proven, HIGH risks twice the guide and LOW half. This widens RISK, never caps HIGH: a cap on
    HIGH cost 2-3% a year in the same lab."""
    memory = memory or {}
    sources = (("ideas", (memory.get("ideas") or {}).get("by_confidence") or {}, "ideas", "avg_5d", "{:+.1%}"),
               ("trades", memory.get("by_confidence") or {}, "trades", "avg_adj", "{:+.1%}"),
               ("practice trades", (memory.get("paper") or {}).get("by_confidence") or {}, "trades", "avg_r",
                "{:+.2f}R"))
    out = {"proven": False, "risk_mult": {k: 1.0 for k in RISK_MULT}, "gap_t": None, "sources": {}}
    best = None
    for kind, groups, n_key, avg_key, fmt in sources:
        nh, ah, sh = _stats(groups.get("HIGH"), n_key, avg_key)
        nl, al, sl = _stats(groups.get("LOW"), n_key, avg_key)
        gap_t = round((ah - al) / (sh ** 2 + sl ** 2) ** 0.5, 2) if nh and nl and sh and sl else None
        row = {"high": nh, "low": nl, "gap_t": gap_t, "said": f"{fmt.format(ah)} vs {fmt.format(al)}"
               if ah is not None and al is not None else ""}
        out["sources"][kind] = row
        days_ok = True if kind != "ideas" else (
            _idea_days(groups.get("HIGH")) >= MIN_IDEA_DAYS and _idea_days(groups.get("LOW")) >= MIN_IDEA_DAYS
        )
        if nh >= CALIBRATE_N and nl >= CALIBRATE_N and days_ok and gap_t is not None and gap_t >= CALIBRATE_T and ah > 0:
            if best is None or gap_t > best[1]["gap_t"]:
                best = (kind, row)
    if best:
        kind, row = best
        out.update(proven=True, risk_mult=dict(RISK_MULT), gap_t=row["gap_t"])
        out["line"] = (f"CALIBRATED: HIGH has beaten LOW in your {kind} ({row['said']}, gap t {row['gap_t']:+.1f}, "
                       f"{row['high']} and {row['low']} graded): HIGH risks 2x the guide, MEDIUM 1x, LOW half")
        return out
    most = max(out["sources"].items(), key=lambda kv: min(kv[1]["high"], kv[1]["low"]))
    kind, row = most
    out["gap_t"] = row["gap_t"]
    out["line"] = (f"NOT CALIBRATED: every level risks the plain guide (section 3a) until HIGH clearly beats LOW "
                   f"over {CALIBRATE_N}+ graded at each (best so far: {kind}, {row['high']} HIGH and {row['low']} LOW"
                   + (f", gap t {row['gap_t']:+.1f}" if row["gap_t"] is not None else "")
                   + "); the level still sets the most you may put in")
    return out


def _decided(group: dict | None) -> bool:
    return str((group or {}).get("verdict", "")).startswith(("working", "losing"))


REGIME_LEAN_T = -1.5      # in this market regime, 20+ ideas or 10+ trades this far behind cannot inherit an overall working bonus


def _context_points(memory: dict, setup: str, *, regime: str | None = None) -> tuple[int | None, str]:
    """This setup in THIS kind of market (the single effective regime): the trades'
    verdict first, then the graded ideas', each once decided across MIN_IDEA_DAYS separate
    days — or clearly leaning wrong (`REGIME_LEAN_T`), so a setup like `brain` that works
    overall never gets a +2 tailwind in a down market where it is losing."""
    reg = _effective_regime(regime, memory)
    if not reg:
        return None, ""
    key = f"{setup}|{reg}"
    group = (memory.get("by_setup_regime") or {}).get(key)
    if _decided(group) and group.get("trades", 0) >= MIN_GROUP:
        return _record_points(group, f"'{setup}' trades in a {reg} market")
    if group and group.get("trades", 0) >= MIN_GROUP and (group.get("t") or 0) <= REGIME_LEAN_T and _adj(group) < 0:
        return -1, (f"your '{setup}' trades in a {reg} market: {group['trades']} closed, "
                    f"avg {_adj(group):+.1%} vs the market, leaning wrong (t {group['t']:.1f})")
    ideas = ((memory.get("ideas") or {}).get("by_setup_regime") or {}).get(key)
    if _decided(ideas) and _idea_days(ideas) >= MIN_IDEA_DAYS:
        return _idea_points(ideas, f"{setup}' in a {reg} market, '{setup}")[0], \
            f"your '{setup}' ideas in a {reg} market: {ideas['ideas']} graded, avg {ideas.get('avg_5d', 0):+.1%} " \
            f"over 5 days, {ideas['verdict']}"
    if ideas and ideas.get("ideas", 0) >= MIN_IDEAS and _idea_days(ideas) >= MIN_LOSER_DAYS \
            and (ideas.get("t") or 0) <= REGIME_LEAN_T and (ideas.get("avg_5d") or 0) < 0:
        return -1, (f"your '{setup}' ideas in a {reg} market: {ideas['ideas']} graded, "
                    f"avg {ideas.get('avg_5d', 0):+.1%} over 5 days, leaning wrong (t {ideas['t']:.1f})")
    return None, ""


def score(*, side: str = "buy", setup: str = "", asset: str = "stocks", play: str = "",
          lookalike: dict | None = None, memory: dict | None = None, regime: str | None = None,
          crypto_flags: dict | None = None, confirmations: int = 0, ticker: str = "",
          now: datetime | None = None, jump: float | None = None, week=None) -> dict:
    """Points from each kind of evidence, the level, and the reasons in plain words."""
    if setup == "index" and ticker.upper() not in INVERSE_FUNDS:
        reasons = ["PARKING idle cash in SPY is not a trade: it is not scored, look-alikes do not apply, and it "
                   "needs no IDEA line (playbook section 4). The market's mood does not change this (v56)"]
        return {"level": "PARK", "score": 0, "size": SIZE_GUIDE["PARK"], "reasons": reasons}
    parts: list[tuple[int, str]] = []
    if asset == "stocks":
        parts.append(_lookalike_points(lookalike))
    memory = memory or {}
    eff_regime = _effective_regime(regime, memory)
    setup_group = (memory.get("by_setup") or {}).get(setup)
    pts, why = _context_points(memory, setup, regime=eff_regime)
    if pts is None:
        pts, why = _record_points(setup_group, f"'{setup}' trades")
    if pts == 0 and (setup_group or {}).get("trades", 0) < MIN_GROUP:
        ipts, iwhy = _idea_points(((memory.get("ideas") or {}).get("by_setup") or {}).get(setup), setup)
        if ipts:
            pts, why = ipts, iwhy
    if pts == 0 and play:
        pts, why = _record_points((memory.get("by_play") or {}).get(play), f"{play} trades")
    parts.append((pts, why))
    if asset == "crypto":
        parts.append(_record_points((memory.get("by_asset") or {}).get("crypto"), "crypto trades"))
    if side == "buy":
        if asset == "crypto":
            f = crypto_flags or {}
            if setup == "fear":
                parts.append((1, "extreme fear") if f.get("extreme_fear") else (-1, "not extreme fear"))
            elif setup != "bounce":
                up = f.get("btc_uptrend")
                parts.append((1, "bitcoin in an uptrend") if up else (-2, "bitcoin below its 50-day average")
                             if up is False else (0, "bitcoin trend unknown"))
        else:
            parts.append((0, f"market regime {eff_regime or 'unknown'}: context only, no points (v56)"))
    c = max(0, min(int(confirmations or 0), 3))
    parts.append((1 if c >= 2 else 0, f"{c} live confirmation(s) (catalyst / relative strength / volume)"))
    cap, winner = None, ""
    if side == "buy" and asset == "stocks":
        cpts, cwhy, cap = _chase(memory, jump, setup)
        if cwhy:
            parts.append((cpts, cwhy))
        kpts, kwhy = _condition_points(memory, jump, setup, c)
        if kwhy:
            parts.append((kpts, kwhy))
        wpts, wwhy, refuse = _week_move(week, eff_regime)
        if refuse:
            winner = wwhy
        elif wwhy:
            parts.append((0 if kpts > 0 else wpts, wwhy))       # a drop already scored is not counted twice
    total = sum(p for p, _ in parts)
    level = next((name for name, floor in LEVELS if total >= floor), "NO")
    order = ["NO", "LOW", "MEDIUM", "HIGH"]
    if cap and order.index(level) > order.index(cap):
        level = cap
    reasons = [f"{p:+d}  {w}" for p, w in parts]
    proven = _proven_loser(memory, setup, regime=eff_regime) if side == "buy" else ""
    behind = "" if proven else (_losing_setup(memory, setup, regime=eff_regime) if side == "buy" else "")
    if proven:
        level = "NO"
        reasons.append(f"SETUP RECORD: {proven}: a proven loser, do not open; write the IDEA so it keeps being "
                       "graded, and the block lifts when the record recovers")
    if side == "buy" and (setup == "inverse" or ticker.upper() in INVERSE_FUNDS):
        level = "NO"
        reasons.append("INVERSE (v56): no real-money buys. Bought in a down market these funds lost over the next 5 "
                       "days in 2006-12, 2013-19 and 2020-26 alike; write the IDEA so it keeps being graded")
    if winner:
        level = "NO"
        reasons.append(f"{winner}: in a down market these trail over the next week, so no real-money buy (v56); "
                       "write the IDEA instead")
    if behind and level in ("HIGH", "MEDIUM"):
        level = "LOW"
        reasons.append(f"SETUP RECORD: {behind}: test size at most until that record turns positive")
    dd = memory["trading_drawdown"] if "trading_drawdown" in memory else memory.get("drawdown")
    if side == "buy" and dd is not None and dd <= BRAKE_AT and level in ("HIGH", "MEDIUM"):
        level = "LOW"
        reasons.append(f"BRAKE: your trades have given back {-dd:.1%} of the account from their best point, so new "
                       "trades are LOW size until they win it back")
    if side == "buy":
        level = _discipline(level, reasons, todays_discipline(memory, now), ticker)
    out = {"level": level, "score": total, "size": SIZE_GUIDE[level], "reasons": reasons}
    if side == "buy" and level in RISK_MULT:
        cal = calibration(memory)
        out["risk_mult"] = cal["risk_mult"][level]
        out["calibration"] = cal["line"]
    return out


def evidence_for(brief: dict, ticker: str, side: str = "buy") -> dict | None:
    return ((brief.get("evidence") or {}).get(ticker.upper()) or {}).get(side)


def for_trade(ticker: str, setup: str, *, side: str = "buy", play: str = "", confirmations: int = 0,
              brief: dict | None = None, memory: dict | None = None, now: datetime | None = None,
              jump: float | None = None) -> dict:
    """Score a trade from the brief (look-alikes, regime, crypto flags) and the trade memory."""
    brief, memory = brief or {}, memory or {}
    from .journal import asset_of, setup_word

    asset = asset_of(ticker)
    out = score(side=side, setup=setup_word(setup), asset=asset, play=play.upper(),
                lookalike=evidence_for(brief, ticker, side), memory=memory,
                regime=((brief.get("market") or {}).get("regime") or {}).get("label"),
                crypto_flags=(brief.get("crypto") or {}).get("flags"), confirmations=confirmations,
                ticker=ticker, now=now, jump=jump, week=(brief.get("week_moves") or {}).get(ticker.upper()))
    out["ticker"] = ticker.upper()
    wash = _wash_sale(memory, ticker, side)
    if wash:
        out["reasons"].append(wash)
    corr = _correlation_note(brief, ticker, side)
    if corr:
        out["reasons"].append(corr)
    return out


def _correlation_note(brief: dict, ticker: str, side: str) -> str:
    if side != "buy":
        return ""
    pairs = (brief.get("correlations") or {}).get(ticker.upper()) or []
    if not pairs:
        return ""
    desc = ", ".join(f"{h} ({r:.2f})" for h, r in pairs[:3])
    return f"CORRELATION NOTE: {ticker.upper()} moves closely with open holding(s) {desc}: avoid doubling the same bet"


def _wash_sale(memory: dict, ticker: str, side: str) -> str:
    """A buy within 30 days of selling the same stock at a loss defers that loss for tax
    (a note only: it never changes the level; tiny at this account's size)."""
    if side != "buy":
        return ""
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    for t in memory.get("recent") or []:
        try:
            closed = datetime.fromisoformat(str(t.get("closed")))
        except ValueError:
            continue
        if closed.tzinfo is None:
            closed = closed.replace(tzinfo=timezone.utc)
        if t.get("ticker") == ticker.upper() and (t.get("pnl") or 0) < 0 and now - closed <= timedelta(days=30):
            return (f"TAX NOTE: {ticker.upper()} was sold at a {t['pnl']:+.2f} loss on {str(t['closed'])[:10]}; buying it "
                    "again within 30 days makes that a wash sale (the loss is deferred, not lost). Fine to do; "
                    "say so in the why")
    return ""


def render(r: dict) -> str:
    if r["level"] == "PARK":
        return "\n".join([f"PARKING {r.get('ticker', '')}: {r['size']}", *("  " + x for x in r["reasons"])])
    sizing = ([f"  RISK: {r['risk_mult']:g}x the guide in section 3a. {r['calibration']}"]
              if r.get("calibration") else [])
    return "\n".join([f"CONFIDENCE {r.get('ticker', '')}: {r['level']} (score {r['score']:+d}) -> {r['size']}",
                      *("  " + x for x in r["reasons"]), *sizing,
                      f"  Start the buy's why with [{r['level']}] and name its stop ('stop 118.40'): the level and the "
                      "risk both get graded. Pass --jump (today's move in percent) on every buy: a chase is scored."])


def _drive_json(name: str) -> dict:
    try:
        from .drive_api import read_drive_text

        return json.loads(read_drive_text(name) or "{}")
    except Exception:
        return {}


def build_parser():
    import argparse

    p = argparse.ArgumentParser(prog="python -m stocksage.confidence")
    p.add_argument("ticker")
    p.add_argument("--setup", default="")
    p.add_argument("--play", default="")
    p.add_argument("--confirm", type=int, default=0, help="live confirmations you see: catalyst, strength, volume (0-3)")
    p.add_argument("--sell", action="store_true")
    p.add_argument("--jump", type=float, default=None,
                   help="the stock's move today in percent (9 = up 9%%); buys after a 5%%+ jump are scored as chases")
    return p


def main(argv: list[str] | None = None) -> int:
    """`python -m stocksage.confidence TICKER --setup pullback [--play SAFE] [--confirm 2] [--sell]`."""
    import sys

    p = build_parser()
    a = p.parse_args(sys.argv[1:] if argv is None else argv)
    from .drive_api import BRIEF_NAME
    from .journal import MEMORY_NAME

    r = for_trade(a.ticker, a.setup, side="sell" if a.sell else "buy", play=a.play, confirmations=a.confirm,
                  brief=_drive_json(BRIEF_NAME), memory=_drive_json(MEMORY_NAME), jump=jump_from_percent(a.jump))
    print(render(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Double-locked opt-in live execution engine (Alpaca Live & Robinhood agentic).

Safety architecture:
  * Dry-run is ALWAYS the default. Sending a real order requires BOTH:
      1) `STOCKSAGE_LIVE_EXECUTION=on` in `.env`, AND
      2) `--live` on the CLI (or `live=True` explicitly).
  * Instant kill switch: `~/.stocksage/KILL_SWITCH` file OR `STOCKSAGE_KILL_SWITCH=on`
    blocks every buy and sell immediately.
  * Account isolation:
      - Robinhood adapter requires `STOCKSAGE_AGENTIC_ACCOUNT` and refuses any
        mismatch so Personal/Roth accounts can never be touched.
      - Alpaca Live adapter refuses any `PA...` paper account number.
  * Mandatory guardrails (`validate_order`): order dollar cap, position size cap,
    daily order cap (exits exempt), daily loss discipline (exits exempt), down-regime
    SPY park block (SGOV/cash only), mandatory stop-loss on stock buys, and 3%
    live-quote drift guard.
  * Sanitized audit trail in `~/.stocksage/executor.log` (never secrets or 9-digit
    account numbers).
"""

from __future__ import annotations

import json
import math
import os
import re
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CT = ZoneInfo("America/Chicago")

LIVE_FLAG_VAR = "STOCKSAGE_LIVE_EXECUTION"
LIVE_UNTIL_VAR = "STOCKSAGE_LIVE_UNTIL"
KILL_SWITCH_VAR = "STOCKSAGE_KILL_SWITCH"
KILL_SWITCH_FILE = "KILL_SWITCH"

ALPACA_LIVE_HOST = "https://api.alpaca.markets"
ALPACA_DATA_HOST = "https://data.alpaca.markets"
ALPACA_LIVE_KEY_VAR = "ALPACA_LIVE_KEY_ID"
ALPACA_LIVE_SECRET_VAR = "ALPACA_LIVE_SECRET"

DEFAULT_MAX_ORDER_DOLLARS = 100.0
DEFAULT_MAX_POS_PCT = 0.25
DEFAULT_DAILY_ORDER_CAP = 6
MAX_QUOTE_DRIFT = 0.03
CLOUD_TRADER_ACTIVE_MINUTES = 70
CASH_LIKE = {"SGOV", "BIL", "SHV"}
STATE_FILE = "executor_state.json"
LOG_FILE = "executor.log"


class ExecutionBlocked(RuntimeError):
    """Raised when any double-lock, kill-switch, or risk guardrail blocks an order."""


def _env_map(env=None) -> dict:
    return os.environ if env is None else env


def _float_env(name: str, default: float, env=None) -> float:
    raw = str(_env_map(env).get(name) or "").strip()
    try:
        v = float(raw)
        return v if v > 0 else default
    except ValueError:
        return default


def _int_env(name: str, default: int, env=None) -> int:
    raw = str(_env_map(env).get(name) or "").strip()
    try:
        v = int(raw)
        return v if v > 0 else default
    except ValueError:
        return default


def _parse_iso(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def cloud_trader_active(
    memory: dict | None = None,
    tags_text: str | None = None,
    *,
    now: datetime | None = None,
    active_minutes: int = CLOUD_TRADER_ACTIVE_MINUTES,
) -> tuple[bool, str]:
    """Return (True, reason) when the cloud trader logged a RUN line within `active_minutes`."""
    now = now or datetime.now(timezone.utc)
    stamps: list[datetime] = []
    if tags_text:
        try:
            from . import journal

            for run in journal.parse_runs(tags_text):
                dt = run.get("at")
                if isinstance(dt, datetime):
                    stamps.append(dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))
        except Exception:
            pass
    if isinstance(memory, dict):
        last_run = _parse_iso((memory.get("trader") or {}).get("last_run"))
        if last_run:
            stamps.append(last_run)
        runs = memory.get("runs")
        if isinstance(runs, list) and runs and isinstance(runs[-1], dict):
            dt = _parse_iso(runs[-1].get("at"))
            if dt:
                stamps.append(dt)
    recent = [dt for dt in stamps if -300 <= (now - dt).total_seconds() <= active_minutes * 60]
    if not recent:
        return False, ""
    latest = max(recent)
    mins = max(0, int((now - latest).total_seconds() // 60))
    return True, f"cloud trader ran {mins}m ago (within {active_minutes}m guard)"


def live_window_status(env=None, now: datetime | None = None) -> tuple[bool, str]:
    """Return `(is_live_allowed, human_status)` honoring both flag and optional hard cutoff."""
    em = _env_map(env)
    val = str(em.get(LIVE_FLAG_VAR) or "").strip().lower()
    if val not in ("on", "true", "1", "yes"):
        return False, "OFF (dry-run only)"
    raw_until = str(em.get(LIVE_UNTIL_VAR) or "").strip()
    if not raw_until:
        return True, "ON (no auto-expiry)"
    cutoff = _parse_iso(raw_until)
    if cutoff is None:
        return False, f"OFF (invalid {LIVE_UNTIL_VAR})"
    cur = now or datetime.now(timezone.utc)
    if cur >= cutoff:
        return False, f"OFF (live window expired at {cutoff.astimezone(CT).strftime('%a %I:%M %p CT')})"
    return True, f"ON (auto-off {cutoff.astimezone(CT).strftime('%a %I:%M %p CT')} / {cutoff.astimezone(ET).strftime('%I:%M %p ET')})"


def live_enabled(env=None, now: datetime | None = None) -> bool:
    ok, _ = live_window_status(env=env, now=now)
    return ok


def _state_root(state_path: Path | None = None) -> Path:
    if state_path is not None:
        return Path(state_path)
    from .journal import state_dir

    return state_dir()


def kill_switch_active(state_path: Path | None = None, env=None) -> tuple[bool, str]:
    em = _env_map(env)
    if str(em.get(KILL_SWITCH_VAR) or "").strip().lower() in ("on", "true", "1", "yes"):
        return True, f"{KILL_SWITCH_VAR} is ON"
    kf = _state_root(state_path) / KILL_SWITCH_FILE
    if kf.exists():
        return True, f"{kf.name} file is active"
    return False, ""


def _mask_acct(acct: str | None) -> str:
    s = str(acct or "").strip()
    return f"••••{s[-4:]}" if len(s) >= 4 else (s or "unset")


def _sanitize_text(text: str) -> str:
    return re.sub(r"\b\d{9,}\b", "••••REDACTED", str(text or ""))


def _load_state(sdir: Path) -> dict:
    p = sdir / STATE_FILE
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(sdir: Path, state: dict) -> None:
    try:
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / STATE_FILE).write_text(json.dumps(state, indent=2), encoding="utf-8")
    except OSError:
        pass


def _audit_log(log_path: Path, line: str) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(_sanitize_text(line).rstrip() + "\n")
    except OSError:
        pass


def validate_order(
    order: dict,
    *,
    memory: dict | None = None,
    equity: float | None = None,
    live_price: float | None = None,
    state: dict | None = None,
    broker: str = "robinhood",
    account_number: str = "",
    live: bool = False,
    check_cloud_trader: bool = False,
    tags_text: str | None = None,
    env=None,
    state_path: Path | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Validate an order against kill switch, account lock, and Playbook v54 risk rules."""
    from . import confidence

    em = _env_map(env)
    now = now or datetime.now(timezone.utc)
    memory = memory or {}
    state = state or {}
    reasons: list[str] = []

    ks_on, ks_why = kill_switch_active(state_path=state_path, env=em)
    if ks_on:
        reasons.append(f"kill switch active ({ks_why})")

    side = str(order.get("side") or "").lower().strip()
    ticker = str(order.get("ticker") or "").upper().strip()
    setup = str(order.get("setup") or "").lower().strip()
    if side not in ("buy", "sell"):
        reasons.append(f"invalid side '{side}' (must be buy or sell)")
    if not ticker or not re.fullmatch(r"[A-Z0-9.\-]{1,12}", ticker):
        reasons.append(f"invalid ticker '{ticker}'")

    dollars = order.get("dollars")
    qty = order.get("qty")
    close_all = bool(order.get("close_all"))
    if not (close_all and side == "sell"):
        d_val = float(dollars) if dollars is not None else 0.0
        q_val = float(qty) if qty is not None else 0.0
        if d_val <= 0 and q_val <= 0:
            reasons.append("order must specify positive dollars or qty")

    br = str(broker or "robinhood").lower().strip()
    if br == "robinhood":
        expected_acct = str(em.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip()
        if not expected_acct:
            reasons.append("STOCKSAGE_AGENTIC_ACCOUNT is not set")
        elif account_number and str(account_number).strip() != expected_acct:
            reasons.append(
                f"account lock mismatch: requested {_mask_acct(account_number)} != agentic {_mask_acct(expected_acct)}"
            )
    elif br == "alpaca":
        if account_number and str(account_number).strip().upper().startswith("PA"):
            reasons.append("refusing Alpaca PAPER account (PA...) inside live executor")
    else:
        reasons.append(f"unknown broker '{br}'")

    day = now.astimezone(ET).date().isoformat()
    same_day = state.get("orders_day") == day
    orders_today = int(state.get("orders_today") or 0) if same_day else 0
    closed_today = set(state.get("closed_today") or []) if same_day else set()
    bought_today = set(state.get("bought_today") or []) if same_day else set()
    if side == "sell" and close_all and ticker in closed_today:
        reasons.append(f"already closed {ticker} today (duplicate-sell guard)")
    if side == "buy" and ticker in bought_today:
        reasons.append(f"already bought {ticker} today (duplicate-buy guard)")
    cap_orders = _int_env("STOCKSAGE_DAILY_ORDER_CAP", DEFAULT_DAILY_ORDER_CAP, em)
    if side == "buy" and orders_today >= cap_orders:
        reasons.append(f"daily buy order cap reached ({orders_today}/{cap_orders})")

    ref_price = live_price or order.get("expected_price") or order.get("price")
    ref_price = float(ref_price) if ref_price else None
    est_dollars = float(dollars) if dollars is not None else (
        float(qty) * ref_price if (qty is not None and ref_price) else 0.0
    )

    if side == "buy":
        disc = confidence.todays_discipline(memory, now)
        if disc.get("daily_limit"):
            reasons.append("daily loss limit active: buys blocked today (exits allowed)")
        reg = str(memory.get("regime_now") or "").lower()
        if ticker == "SPY" and setup == "index" and reg == "down":
            reasons.append("Playbook v54: do NOT park cash in SPY during a down regime (use SGOV or hold cash)")

        max_order = _float_env("STOCKSAGE_MAX_ORDER_DOLLARS", DEFAULT_MAX_ORDER_DOLLARS, em)
        if est_dollars > max_order:
            reasons.append(f"order ${est_dollars:.2f} exceeds STOCKSAGE_MAX_ORDER_DOLLARS (${max_order:.2f})")

        max_pct = _float_env("STOCKSAGE_MAX_POS_PCT", DEFAULT_MAX_POS_PCT, em)
        if ticker in CASH_LIKE:
            max_pct = max(max_pct, 0.67)
        if equity and equity > 0 and est_dollars > equity * max_pct:
            reasons.append(f"order ${est_dollars:.2f} exceeds {max_pct:.0%} position cap (${equity * max_pct:.2f})")

        if ticker not in CASH_LIKE:
            stop = order.get("stop")
            if stop is None or float(stop) <= 0:
                reasons.append("stock buy requires a positive stop price")
            elif ref_price and float(stop) >= ref_price:
                reasons.append(f"stop {stop} must be below reference price {ref_price}")
            target = order.get("target")
            if target is not None and ref_price and float(target) <= ref_price:
                reasons.append(f"target {target} must be above reference price {ref_price}")

    exp_px = order.get("expected_price")
    if exp_px and live_price and float(exp_px) > 0:
        drift = abs(float(live_price) - float(exp_px)) / float(exp_px)
        if drift > MAX_QUOTE_DRIFT:
            reasons.append(f"live price {live_price:.2f} drifted {drift:.1%} from expected {float(exp_px):.2f}")

    if live:
        ok_live, why_live = live_window_status(em, now=now)
        if not ok_live:
            if "expired" in why_live:
                reasons.append(f"double-lock: {why_live}")
            else:
                reasons.append(f"double-lock: set {LIVE_FLAG_VAR}=on in .env to enable live execution")
        if check_cloud_trader:
            active, why_active = cloud_trader_active(memory, tags_text, now=now)
            if active:
                reasons.append(f"cloud trader active: {why_active}; refusing live auto-trade to prevent duplicate execution")

    return reasons


class AlpacaLiveBroker:
    """Alpaca Live Trading REST adapter (requires ALPACA_LIVE_KEY_ID/SECRET; refuses PA accounts)."""

    def __init__(self, key_id: str | None = None, secret: str | None = None, http=None, env=None):
        em = _env_map(env)
        self.key_id = (key_id or em.get(ALPACA_LIVE_KEY_VAR) or "").strip()
        self.secret = (secret or em.get(ALPACA_LIVE_SECRET_VAR) or "").strip()
        self.http = http

    def configured(self) -> bool:
        return bool(self.key_id and self.secret)

    def _call(self, method: str, path: str, body: dict | None = None, host: str = ALPACA_LIVE_HOST):
        if host not in (ALPACA_LIVE_HOST, ALPACA_DATA_HOST):
            raise ExecutionBlocked("disallowed Alpaca host")
        if self.http is not None:
            return self.http(method, host + path, body)
        if not self.configured():
            raise ExecutionBlocked(f"{ALPACA_LIVE_KEY_VAR} and {ALPACA_LIVE_SECRET_VAR} are not set")
        req = urllib.request.Request(
            host + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "APCA-API-KEY-ID": self.key_id,
                "APCA-API-SECRET-KEY": self.secret,
                "Content-Type": "application/json",
                "User-Agent": "StockSage executor",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else {}

    def account(self) -> dict:
        acct = self._call("GET", "/v2/account")
        num = str(acct.get("account_number") or "")
        if num.upper().startswith("PA"):
            raise ExecutionBlocked("Alpaca Live adapter received a PA... paper account")
        if acct.get("trading_blocked"):
            raise ExecutionBlocked("Alpaca account has trading_blocked=True")
        return acct

    def quote(self, ticker: str) -> float | None:
        got = self._call("GET", f"/v2/stocks/{ticker.upper()}/trades/latest", host=ALPACA_DATA_HOST)
        px = (got.get("trade") or {}).get("p")
        return float(px) if px else None

    def submit(self, order: dict) -> dict:
        acct = self.account()
        ticker = str(order["ticker"]).upper()
        side = str(order["side"]).lower()
        if side == "sell" and order.get("close_all"):
            return self._call("DELETE", f"/v2/positions/{ticker}")
        stop = order.get("stop")
        target = order.get("target")
        qty = order.get("qty")
        dollars = order.get("dollars")
        if side == "buy" and qty and float(qty) >= 1 and float(qty).is_integer() and stop and target:
            body = {
                "symbol": ticker,
                "qty": str(int(qty)),
                "side": "buy",
                "type": "market",
                "time_in_force": "gtc",
                "order_class": "bracket",
                "take_profit": {"limit_price": round(float(target), 2)},
                "stop_loss": {"stop_price": round(float(stop), 2)},
            }
        elif qty:
            body = {"symbol": ticker, "qty": str(qty), "side": side, "type": "market", "time_in_force": "day"}
        else:
            body = {"symbol": ticker, "notional": str(round(float(dollars), 2)), "side": side, "type": "market", "time_in_force": "day"}
        resp = self._call("POST", "/v2/orders", body)
        resp.setdefault("account_mask", _mask_acct(acct.get("account_number")))
        return resp


class RobinhoodBroker:
    """Opt-in Robinhood execution adapter locked strictly to STOCKSAGE_AGENTIC_ACCOUNT."""

    def __init__(self, account_number: str | None = None, rh_orders=None, env=None):
        em = _env_map(env)
        self.account_number = (account_number or em.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip()
        self.rh_orders = rh_orders

    def _orders_api(self):
        if self.rh_orders is not None:
            return self.rh_orders
        from . import robinhood as rh_mod
        import robin_stocks.robinhood.orders as rh_orders

        client = rh_mod.RobinhoodClient()
        if not client.login(trigger="trade"):
            raise ExecutionBlocked("Robinhood login unavailable or in backoff")
        return rh_orders

    def submit(self, order: dict) -> dict:
        if not self.account_number:
            raise ExecutionBlocked("STOCKSAGE_AGENTIC_ACCOUNT is not set")
        api = self._orders_api()
        ticker = str(order["ticker"]).upper()
        side = str(order["side"]).lower()
        qty = order.get("qty")
        dollars = order.get("dollars")
        stop = order.get("stop")

        if side == "buy":
            if qty and float(qty) >= 1 and float(qty).is_integer():
                res = api.order_buy_market(ticker, int(qty), account_number=self.account_number, timeInForce="gfd")
                if stop:
                    stop_res = api.order_sell_stop_loss(
                        ticker,
                        int(qty),
                        round(float(stop), 2),
                        account_number=self.account_number,
                        timeInForce="gtc",
                    )
                    return {"order": res, "resting_stop": stop_res, "account_mask": _mask_acct(self.account_number)}
                return {"order": res, "account_mask": _mask_acct(self.account_number)}
            res = api.order_buy_fractional_by_price(
                ticker, round(float(dollars), 2), account_number=self.account_number, timeInForce="gfd"
            )
            return {"order": res, "account_mask": _mask_acct(self.account_number)}

        if order.get("close_all") or qty:
            if not qty:
                raise ExecutionBlocked("Robinhood sell requires share qty (use portfolio/memory shares)")
            if float(qty) >= 1 and float(qty).is_integer():
                res = api.order_sell_market(ticker, int(qty), account_number=self.account_number, timeInForce="gfd")
            else:
                res = api.order_sell_fractional_by_quantity(
                    ticker, float(qty), account_number=self.account_number, timeInForce="gfd"
                )
            return {"order": res, "account_mask": _mask_acct(self.account_number)}
        res = api.order_sell_fractional_by_price(
            ticker, round(float(dollars), 2), account_number=self.account_number, timeInForce="gfd"
        )
        return {"order": res, "account_mask": _mask_acct(self.account_number)}


def execute_order(
    order: dict,
    *,
    broker: str = "robinhood",
    live: bool = False,
    check_cloud_trader: bool = False,
    tags_text: str | None = None,
    memory: dict | None = None,
    equity: float | None = None,
    live_price: float | None = None,
    state: dict | None = None,
    broker_client=None,
    account_number: str = "",
    log_path: Path | None = None,
    env=None,
    state_path: Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Validate an order; return dry-run preview by default or submit when double-locked."""
    now = now or datetime.now(timezone.utc)
    em = _env_map(env)
    sdir = _state_root(state_path)
    st = _load_state(sdir) if state is None else state
    lp = log_path or (sdir / LOG_FILE)
    acct = account_number or (
        str(em.get("STOCKSAGE_AGENTIC_ACCOUNT") or "").strip() if broker == "robinhood" else ""
    )
    if equity is None and memory:
        equity = (memory.get("trader") or {}).get("equity")

    violations = validate_order(
        order,
        memory=memory,
        equity=float(equity) if equity is not None else None,
        live_price=live_price,
        state=st,
        broker=broker,
        account_number=acct,
        live=live,
        check_cloud_trader=check_cloud_trader,
        tags_text=tags_text,
        env=em,
        state_path=sdir,
        now=now,
    )
    if violations:
        msg = "; ".join(violations)
        _audit_log(lp, f"{now.isoformat(timespec='seconds')} | BLOCKED | {broker} | {order.get('side')} {order.get('ticker')} | {msg}")
        raise ExecutionBlocked(msg)

    if not live:
        _audit_log(lp, f"{now.isoformat(timespec='seconds')} | DRY_RUN | {broker} | {order.get('side')} {order.get('ticker')} | acct {_mask_acct(acct)}")
        return {"mode": "dry_run", "status": "validated", "broker": broker, "order": dict(order)}

    if broker_client is None:
        broker_client = AlpacaLiveBroker(env=em) if broker == "alpaca" else RobinhoodBroker(account_number=acct, env=em)
    resp = broker_client.submit(order)

    day = now.astimezone(ET).date().isoformat()
    if st.get("orders_day") != day:
        st["orders_day"] = day
        st["orders_today"] = 0
        st["closed_today"] = []
        st["bought_today"] = []
    side_l = str(order.get("side") or "").lower()
    t_up = str(order.get("ticker") or "").upper()
    if side_l == "buy":
        st["orders_today"] = int(st.get("orders_today") or 0) + 1
        bought = list(st.get("bought_today") or [])
        if t_up and t_up not in bought:
            bought.append(t_up)
        st["bought_today"] = bought
    elif side_l == "sell" and order.get("close_all"):
        closed = list(st.get("closed_today") or [])
        if t_up and t_up not in closed:
            closed.append(t_up)
        st["closed_today"] = closed
    st["last_live_at"] = now.isoformat(timespec="seconds")
    if state is None:
        _save_state(sdir, st)

    _audit_log(lp, f"{now.isoformat(timespec='seconds')} | LIVE | {broker} | {order.get('side')} {order.get('ticker')} | acct {_mask_acct(acct)}")
    return {"mode": "live", "status": "submitted", "broker": broker, "order": dict(order), "response": resp}


def notify_live_fill(order: dict, broker: str, push=None) -> bool:
    """Send a privacy-safe ntfy push on live order submission (never dollars or account ids)."""
    from . import notify

    topic = notify.topic_from_env()
    if not topic:
        return False
    side = str(order.get("side") or "").upper()
    ticker = str(order.get("ticker") or "").upper()
    title = f"StockSage LIVE: {side} {ticker}"
    body = f"{side} {ticker} submitted on {broker} (agentic account). Open Robinhood or StockSage to verify."
    try:
        (push or notify._post)(
            notify.NTFY_URL.format(topic=topic),
            body.encode("utf-8"),
            {"Title": title, "Priority": "high", "Tags": "white_check_mark"},
        )
        return True
    except Exception:
        return False


def plan_auto_orders(
    report: dict,
    memory: dict | None = None,
    brief: dict | None = None,
    *,
    max_order_dollars: float = DEFAULT_MAX_ORDER_DOLLARS,
    cash: float | None = None,
    state: dict | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Playbook v54 exit-first planner over a Shadow Co-Trader report (pure, never submits)."""
    memory = memory or {}
    brief = brief or {}
    state = state or {}
    now = now or datetime.now(timezone.utc)
    day = now.astimezone(ET).date().isoformat()
    same_day = state.get("orders_day") == day
    closed_today = set(state.get("closed_today") or []) if same_day else set()
    bought_today = set(state.get("bought_today") or []) if same_day else set()

    orders: list[dict] = []
    holdings = report.get("holdings") or []
    open_lots = {str(o.get("ticker") or "").upper(): o for o in memory.get("open") or []}

    for h in holdings:
        t = str(h.get("ticker") or "").upper()
        st = h.get("status")
        if st in ("STOP TOUCHED", "TARGET REACHED") and t not in closed_today:
            lot = open_lots.get(t) or {}
            entry = float(lot.get("entry") or h.get("entry") or 0)
            din = float(lot.get("dollars_in") or 0)
            shares = round(din / entry, 6) if (din > 0 and entry > 0) else None
            orders.append({
                "side": "sell",
                "ticker": t,
                "qty": math.floor(shares) if (shares and shares >= 1.0) else shares,
                "close_all": True,
                "expected_price": h.get("price"),
                "exit": "stop" if st == "STOP TOUCHED" else "profit",
                "reason": f"{st} at {h.get('price')} (stop {h.get('stop')}, target {h.get('target')})",
            })

    avail_cash = float(cash if cash is not None else ((memory.get("trader") or {}).get("cash") or 0.0))
    if len(holdings) < 5 and avail_cash >= 15.0:
        for c in report.get("candidates") or []:
            t_cand = str(c.get("ticker") or "").upper()
            if not t_cand or t_cand in bought_today or c.get("level") not in ("HIGH", "MEDIUM"):
                continue
            px = float(c.get("price") or 0)
            stop = c.get("stop")
            target = c.get("target")
            if px <= 0 or not stop or float(stop) >= px:
                continue
            budget = min(float(max_order_dollars), round(avail_cash * 0.5, 2))
            if budget < 15.0:
                break
            whole = math.floor(budget / px)
            order = {
                "side": "buy",
                "ticker": str(c["ticker"]).upper(),
                "setup": "brain",
                "stop": float(stop),
                "target": float(target) if target else None,
                "expected_price": px,
                "reason": f"{c['level']} ({c.get('score', 0):+d}): {c.get('reason', '')[:80]}",
            }
            if whole >= 1 and (whole * px) >= budget * 0.8:
                order["qty"] = whole
                order["dollars"] = round(whole * px, 2)
            else:
                order["dollars"] = round(budget, 2)
            orders.append(order)
            break

    return orders


def kill_switch_cmd(action: str = "status", state_path: Path | None = None) -> int:
    sdir = _state_root(state_path)
    kf = sdir / KILL_SWITCH_FILE
    act = (action or "status").lower().strip()
    if act == "on":
        sdir.mkdir(parents=True, exist_ok=True)
        kf.write_text(datetime.now(timezone.utc).isoformat() + "\n", encoding="utf-8")
        print(f"KILL SWITCH ON ({kf}). All live and dry-run executor orders are blocked.")
        return 0
    if act == "off":
        kf.unlink(missing_ok=True)
        print("Kill switch cleared.")
        return 0
    on, why = kill_switch_active(state_path=sdir)
    print(f"Kill switch: {'ON (' + why + ')' if on else 'off'}")
    return 0

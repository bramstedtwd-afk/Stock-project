"""Robinhood connection — READ-ONLY by deliberate design.

v1 pulls your holdings and buying power so suggestions are portfolio-aware
(sell signals on names you own are flagged actionable; position sizing knows
your cash). It never places, modifies, or cancels orders. Auto-trading should
only be considered after the learning engine has a measured live track
record — and even then behind an explicit, separate opt-in.

Credentials come from the environment (see .env.example):
    ROBINHOOD_USERNAME, ROBINHOOD_PASSWORD, ROBINHOOD_MFA_SECRET (optional TOTP)
They are read at call time and never written to disk by this module.
Requires: pip install robin_stocks pyotp
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Ask for a longer-lived session token. Every time the cached token expires
# the next run signs in from scratch, which is both a Robinhood alert and a
# brand-new device fingerprint; a longer token means fewer of those.
# 30 days: the owner chose fewer phone approvals over a shorter-lived token (the
# token file is permission-hardened, and a lapse sends a "sign in" push).
SESSION_SECONDS = 30 * 24 * 60 * 60

# robin_stocks says this in the response when it reused the cached session
# instead of authenticating. Version-tolerant substring, not an exact match.
REUSE_MARKER = "logged in using authentication"
# Commands the owner runs at the computer (they can approve a sign-in on the phone). Anything
# else (the scheduled publish and daily runs) does not try again for a while after a failure.
OWNER_TRIGGERS = {"portfolio", "doctor", "switch-login", "setup", "app", "web", "phone", "cli", "dashboard"}
LOGIN_BACKOFF_HOURS = 3


APPROVAL_WAIT, APPROVAL_POLL = 240, 15
TIMEOUT = (10, 45)            # seconds to connect and to wait for an answer: robin_stocks sets none
SESSION_TRIES = 3             # looks at the saved session before this run goes on without the broker


class NoAnswer(BaseException):
    """Robinhood did not answer while the saved session was checked. A BaseException on purpose:
    robin_stocks catches every Exception there and answers with a fresh sign-in, which sends the
    owner an approval request for what is only a network problem."""


def _limit_waiting(rh) -> None:
    """Give every robin_stocks request a time limit: it sets none for reads, so one silent
    connection would hold a scheduled job for good, and Windows skips the next run meanwhile."""
    session = getattr(getattr(rh, "globals", None), "SESSION", None)
    if session is None or getattr(session, "stocksage_timeout", False):
        return
    send = session.request

    def request(method, url, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = TIMEOUT
        return send(method, url, **kwargs)

    session.request, session.stocksage_timeout = request, True


def patient_get(real_get, sleep=None, clock=None, wait: float = APPROVAL_WAIT, every: float = APPROVAL_POLL):
    """robin_stocks asks every 5 s whether the owner approved the sign-in on the phone and
    crashes on the first empty answer, which is what a 429 "Too Many Requests" gives it
    (2026-11-17: three sign-ins in a row ended that way before anyone could approve). This
    asks again every `every` seconds for up to `wait` seconds instead. Other requests pass.
    "Not approved yet" counts too: robin_stocks asks again forever, and on 2026-12-30 the evening
    job sat there for an hour after the saved session had run out."""
    import time

    sleep, clock = sleep or time.sleep, clock or time.time

    def saved_session(url, *args, **kwargs):
        import requests

        for left in reversed(range(SESSION_TRIES)):
            try:
                return real_get(url, *args, **kwargs)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                if not left:
                    raise NoAnswer(type(exc).__name__) from exc
                sleep(every)

    def get(url, *args, **kwargs):
        if kwargs.get("jsonify_data") is False:          # only the check of the saved session asks this way
            return saved_session(url, *args, **kwargs)
        if "get_prompts_status" not in str(url):
            return real_get(url, *args, **kwargs)
        deadline = clock() + wait
        while True:
            answer = real_get(url, *args, **kwargs)
            if isinstance(answer, dict) and answer.get("challenge_status") == "validated":
                return answer
            if clock() >= deadline:
                raise TimeoutError("the sign-in was not approved in the Robinhood app in time")
            sleep(every)

    return get


def _patient_approval():
    """Install `patient_get` in robin_stocks for one login; returns (module, original)."""
    try:
        import robin_stocks.robinhood.authentication as auth
    except Exception:
        return None, None
    real = getattr(auth, "request_get", None)
    if real is None:
        return None, None
    auth.request_get = patient_get(real)
    return auth, real


def _failure_path():
    from .journal import state_dir

    return state_dir() / "robinhood_login_failed.txt"


def _recent_failure(now=None):
    """When the last sign-in failed, if within LOGIN_BACKOFF_HOURS; else None."""
    from datetime import datetime, timedelta, timezone

    try:
        at = datetime.fromisoformat(_failure_path().read_text(encoding="utf-8").strip())
    except Exception:
        return None
    now = now or datetime.now(timezone.utc)
    return at if now - at < timedelta(hours=LOGIN_BACKOFF_HOURS) else None


def _note_failure() -> None:
    from datetime import datetime, timezone

    try:
        _failure_path().write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    except Exception:
        pass


def _clear_failure() -> None:
    try:
        _failure_path().unlink(missing_ok=True)
    except Exception:
        pass


@dataclass
class Holding:
    ticker: str
    shares: float
    avg_buy_price: float
    current_price: float
    equity: float


@dataclass
class Account:
    """One brokerage account under the login (individual, Roth IRA, ...)."""

    number: str
    kind: str            # e.g. "individual", "roth", as Robinhood labels it
    buying_power: float
    portfolio_cash: float
    # Robinhood's brokerage_account_type ("individual", "ira_roth", ...). `kind` is
    # how the account trades ("margin", "cash", "limited_margin"): a Roth can be
    # "limited_margin", so the two must be read separately.
    account_type: str = ""

    @property
    def is_roth(self) -> bool:
        return "roth" in f"{self.kind} {self.account_type}".lower()

    @property
    def label(self) -> str:
        """Human-facing name: 'Roth IRA ••••6789'."""
        if self.is_roth:
            pretty = "Roth IRA"
        elif "ira" in (self.account_type or "").lower():
            pretty = "Traditional IRA"
        else:
            pretty = {
                "individual": "Individual",
                "roth": "Roth IRA",
                "traditional": "Traditional IRA",
                "joint": "Joint",
                "limited_margin": "Margin",
            }.get((self.kind or "").lower(), (self.kind or "Account").title())
        tail = self.number[-4:] if self.number else "????"
        return f"{pretty} ••••{tail}"


@dataclass
class Portfolio:
    holdings: list[Holding]
    buying_power: float
    account_number: str | None = None
    # Settled cash, when the broker reports it separately. On a MARGIN account
    # buying_power includes money that can be borrowed, so sizing a purchase
    # from it can quietly use margin. None means "not reported" (a plain cash
    # account, where the two are the same thing).
    cash: float | None = None

    @property
    def sizing_cash(self) -> float:
        """The most that may be spent: never more than the cash itself.

        Takes the smaller of buying power and reported cash, floored at zero
        (a margin account that has borrowed reports negative cash). Every
        entry size in the app comes from this, never from buying_power.
        """
        if self.cash is None:
            return max(0.0, self.buying_power)
        return max(0.0, min(self.buying_power, self.cash))

    def shares_of(self, ticker: str) -> float:
        for h in self.holdings:
            if h.ticker == ticker:
                return h.shares
        return 0.0

    @property
    def total_equity(self) -> float:
        return sum(h.equity for h in self.holdings)


def _cash_from_profile(profile: dict) -> float | None:
    """Settled cash from an account profile, or None if it reports none.

    Several fields can hold it; the SMALLEST present, non-empty one is used so
    a figure that includes margin or pending money can never win.
    """
    values = []
    for key in ("cash", "portfolio_cash"):
        raw = profile.get(key)
        if raw in (None, ""):
            continue
        try:
            values.append(float(raw))
        except (TypeError, ValueError):
            continue
    return min(values) if values else None


def extract_watchlist_symbols(payload) -> list[str]:
    """Pull ticker symbols out of a robin_stocks watchlist response.

    The shape has changed across robin_stocks versions (list of entries,
    or {"results": [...]}); anything without a recognizable symbol is
    skipped — a schema surprise must never break the daily scan.
    """
    if isinstance(payload, dict):
        entries = payload.get("results", [])
    elif isinstance(payload, list):
        entries = payload
    else:
        return []
    symbols = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        symbol = entry.get("symbol") or entry.get("object_symbol")
        if isinstance(symbol, str) and symbol.strip():
            symbols.append(symbol.strip().upper())
    return symbols


class RobinhoodClient:
    """Thin, defensive wrapper around robin_stocks."""

    def __init__(self):
        self._logged_in = False

    @staticmethod
    def credentials_available() -> bool:
        return bool(os.environ.get("ROBINHOOD_USERNAME") and os.environ.get("ROBINHOOD_PASSWORD"))

    def login(self, trigger: str | None = None) -> bool:
        """Open a broker session. Read-only scope; never places orders.

        `trigger` names what asked for the session (a CLI command, the
        dashboard). It goes into the local access log so a Robinhood
        sign-in alert can be matched against something concrete instead of
        guessed at — see stocksage/security.py.
        """
        from . import security

        if self._logged_in:
            return True
        if not self.credentials_available():
            log.info("Robinhood credentials not set; running without portfolio link.")
            return False
        try:
            import robin_stocks.robinhood as rh
        except ImportError:
            log.warning("robin_stocks not installed — run: pip install robin_stocks pyotp")
            return False
        trigger = trigger or os.environ.get("STOCKSAGE_TRIGGER") or "unknown"
        if trigger not in OWNER_TRIGGERS and _recent_failure() is not None:
            # A scheduled run cannot approve a sign-in. On 2026-11-17 five of them in a row each
            # sent a fresh sign-in with an approval request, and Robinhood answered the owner's own
            # attempt with "429 Too Many Requests". Scheduled runs now wait it out.
            log.warning("Robinhood sign-in skipped: one failed in the last %d hours; run .\\start.bat portfolio "
                        "and approve the sign-in on your phone", LOGIN_BACKOFF_HOURS)
            return False
        mfa_code = None
        secret = os.environ.get("ROBINHOOD_MFA_SECRET")
        if secret:
            try:
                import pyotp

                mfa_code = pyotp.TOTP(secret).now()
            except ImportError:
                log.warning("pyotp not installed; attempting login without TOTP code")
        _limit_waiting(rh)
        auth, real_get = _patient_approval()
        try:
            result = rh.login(
                os.environ["ROBINHOOD_USERNAME"],
                os.environ["ROBINHOOD_PASSWORD"],
                mfa_code=mfa_code,
                expiresIn=SESSION_SECONDS,
                store_session=True,
            )
            if not (result or {}).get("access_token") and REUSE_MARKER not in str((result or {}).get("detail", "")):
                # robin_stocks prints "Login failed" and returns nothing instead of raising when
                # the device approval does not come through: that is a failure, not a session.
                raise RuntimeError("Robinhood did not complete the sign-in (approval not received)")
            self._logged_in = True
            _clear_failure()
            # A reused token is silent at Robinhood's end; a fresh sign-in is
            # what sends the owner an alert and can raise a new-device
            # challenge. Logging which one happened is the whole point.
            reused = REUSE_MARKER in str((result or {}).get("detail", ""))
            security.record_access(
                security.SESSION_REUSED if reused else security.FRESH_LOGIN, trigger
            )
            # The cached token is a bearer credential: whoever can read the
            # file is logged in as the owner. robin_stocks writes it with
            # default permissions, so tighten it every time it is refreshed.
            security.harden_file(security.token_pickle_path())
            return True
        except NoAnswer as exc:
            # Not a failed sign-in: the next scheduled run may try again at once.
            log.error("Robinhood did not answer (%s): going on without the broker this time", exc)
            security.record_access(security.LOGIN_FAILED, trigger, f"no answer ({exc})")
            return False
        except Exception as exc:
            log.error("Robinhood login failed: %s", exc)
            _note_failure()
            security.record_access(
                security.LOGIN_FAILED, trigger, type(exc).__name__
            )
            return False
        finally:
            if auth is not None:
                auth.request_get = real_get

    def portfolio(self) -> Portfolio | None:
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = rh.build_holdings() or {}
            profile = rh.profiles.load_account_profile() or {}
        except Exception as exc:
            log.error("failed to fetch Robinhood holdings: %s", exc)
            return None

        holdings = []
        for ticker, info in raw.items():
            try:
                holdings.append(
                    Holding(
                        ticker=ticker,
                        shares=float(info.get("quantity", 0) or 0),
                        avg_buy_price=float(info.get("average_buy_price", 0) or 0),
                        current_price=float(info.get("price", 0) or 0),
                        equity=float(info.get("equity", 0) or 0),
                    )
                )
            except (TypeError, ValueError):
                log.warning("skipping malformed holding entry for %s", ticker)
        try:
            buying_power = float(profile.get("buying_power", 0) or 0)
        except (TypeError, ValueError):
            buying_power = 0.0
        # Record WHICH account this described. build_holdings() reports the
        # default account without saying so, which is how the brief came to
        # carry a personal account's buying power while the routine traded
        # the agentic one.
        return Portfolio(
            holdings=holdings,
            buying_power=buying_power,
            account_number=str(profile.get("account_number") or "") or None,
            cash=_cash_from_profile(profile),
        )

    # --- accounts (read-only) ---

    def accounts(self) -> list[Account]:
        """Every brokerage account under this login.

        `build_holdings()` — what the single-account path uses — takes no
        account argument and silently reports only the default one. That is
        how the published brief ended up describing a personal account while
        the routine traded the agentic one. Enumerating them makes which is
        which explicit instead of implied.
        """
        if not self.login():
            return []
        import robin_stocks.robinhood as rh

        try:
            raw = rh.profiles.load_account_profile(dataType="results") or []
        except Exception as exc:
            log.error("failed to list Robinhood accounts: %s", exc)
            return []
        if isinstance(raw, dict):  # single-account logins may return one dict
            raw = [raw]
        out = []
        for a in raw:
            if not isinstance(a, dict):
                continue
            try:
                out.append(
                    Account(
                        number=str(a.get("account_number") or ""),
                        kind=str(a.get("type") or a.get("brokerage_account_type") or ""),
                        account_type=str(a.get("brokerage_account_type") or ""),
                        buying_power=float(a.get("buying_power") or 0),
                        portfolio_cash=float(a.get("portfolio_cash") or 0),
                    )
                )
            except (TypeError, ValueError):
                log.warning("skipping malformed account entry")
        return [a for a in out if a.number]

    def has_account(self, account_number: str) -> bool | None:
        """Is this account under this computer's Robinhood login? None when it cannot tell.

        After the owner moved the trading routine to an account under ANOTHER login,
        asking this login for that account's orders returns an empty list, which looks
        exactly like an account that has not traded yet. The account list (or, since
        Robinhood's list can leave an account out, its profile read by number) says
        which it is."""
        number = "".join(ch for ch in str(account_number) if ch.isdigit())
        known = self.__dict__.setdefault("_has_account", {})
        if number in known:                  # asked once per run: each miss prints a 404 on screen
            return known[number]
        if not self.login():
            return None
        if any(a.number == number for a in self.accounts()):
            known[number] = True
            return True
        import robin_stocks.robinhood as rh

        try:
            profile = rh.profiles.load_account_profile(account_number=number)
        except Exception as exc:
            log.warning("could not look up account %s: %s", number[-4:], exc)
            return None
        known[number] = isinstance(profile, dict) and str(profile.get("account_number") or "") == number
        return known[number]

    def portfolio_for(self, account_number: str) -> Portfolio | None:
        """Holdings and buying power for ONE named account.

        Built from get_open_stock_positions (which is account-scoped) rather
        than build_holdings (which is not), then priced from live quotes.
        """
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = rh.account.get_open_stock_positions(account_number=account_number) or []
            profile = rh.profiles.load_account_profile(
                account_number=account_number
            ) or {}
        except Exception as exc:
            log.error("failed to fetch account %s: %s", account_number, exc)
            return None

        rows = []
        for p in raw:
            if not isinstance(p, dict):
                continue
            try:
                shares = float(p.get("quantity") or 0)
                if shares <= 0:
                    continue  # closed position still listed
                ticker = self._symbol_for_instrument(p.get("instrument", ""))
                if not ticker:
                    continue
                rows.append((ticker, shares, float(p.get("average_buy_price") or 0)))
            except (TypeError, ValueError):
                log.warning("skipping malformed position in %s", account_number)

        prices = self._latest_prices([t for t, _, _ in rows])
        holdings = [
            Holding(
                ticker=t,
                shares=sh,
                avg_buy_price=avg,
                current_price=prices.get(t, 0.0),
                equity=sh * prices.get(t, 0.0),
            )
            for t, sh, avg in rows
        ]
        try:
            buying_power = float(profile.get("buying_power") or 0)
        except (TypeError, ValueError):
            buying_power = 0.0
        return Portfolio(
            holdings=holdings, buying_power=buying_power, account_number=account_number,
            cash=_cash_from_profile(profile),
        )

    def _latest_prices(self, tickers: list[str]) -> dict[str, float]:
        """Live prices for a batch of symbols; missing ones simply absent."""
        if not tickers:
            return {}
        import robin_stocks.robinhood as rh

        try:
            quoted = rh.stocks.get_latest_price(tickers) or []
        except Exception as exc:
            log.warning("price lookup failed: %s", exc)
            return {}
        out = {}
        for ticker, price in zip(tickers, quoted):
            try:
                if price is not None:
                    out[ticker] = float(price)
            except (TypeError, ValueError):
                continue
        return out

    # --- watchlists (read-only) ---

    def watchlist_tickers(self) -> list[str] | None:
        """Every symbol across the account's Robinhood watchlists.

        Read-only: names you star in the Robinhood app get scanned daily
        without retyping them here. None when not linked or the fetch fails.
        """
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = rh.account.get_all_watchlists() or {}
        except Exception as exc:
            log.warning("failed to fetch Robinhood watchlists: %s", exc)
            return None
        names = [
            w.get("display_name") or w.get("name")
            for w in (raw.get("results") if isinstance(raw, dict) else raw) or []
            if isinstance(w, dict)
        ]
        symbols: list[str] = []
        for name in filter(None, names):
            try:
                items = rh.account.get_watchlist_by_name(name) or {}
            except Exception as exc:
                log.warning("failed to fetch watchlist %r: %s", name, exc)
                continue
            symbols.extend(extract_watchlist_symbols(items))
        return sorted(set(symbols))

    # --- full account history (orders + dividends) ---

    def _symbol_for_instrument(self, url: str) -> str | None:
        """Resolve an instrument URL to a ticker, cached per client."""
        if not url:
            return None
        if not hasattr(self, "_symbol_cache"):
            self._symbol_cache: dict[str, str | None] = {}
        if url not in self._symbol_cache:
            try:
                import robin_stocks.robinhood as rh

                self._symbol_cache[url] = rh.stocks.get_symbol_by_url(url) or None
            except Exception as exc:
                log.warning("symbol lookup failed for %s: %s", url, exc)
                self._symbol_cache[url] = None
        return self._symbol_cache[url]

    def order_history(self, account_number: str | None = None) -> list[dict] | None:
        """Every filled stock order, normalized for the brain's mirror.
        `account_number` limits it to one account (the agentic one, for the
        trade memory); by default it is whatever Robinhood returns unscoped."""
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = (rh.orders.get_all_stock_orders(account_number=account_number) if account_number
                   else rh.orders.get_all_stock_orders()) or []
        except Exception as exc:
            log.error("failed to fetch Robinhood order history: %s", exc)
            return None
        orders = []
        for o in raw:
            try:
                if o.get("state") != "filled":
                    continue
                ticker = self._symbol_for_instrument(o.get("instrument", ""))
                if not ticker:
                    continue
                orders.append(
                    {
                        "order_id": o["id"],
                        "ticker": ticker,
                        "side": o.get("side", ""),
                        "quantity": float(o.get("cumulative_quantity") or 0),
                        "price": float(o.get("average_price") or 0),
                        "executed_at": o.get("last_transaction_at") or o.get("updated_at") or "",
                    }
                )
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("skipping malformed order: %s", exc)
        return orders

    def crypto_order_history(self) -> list[dict] | None:
        """Every filled crypto order under the login (all crypto accounts), with its
        pair (BTC-USD) and the crypto account id it belongs to. Read-only."""
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = rh.orders.get_all_crypto_orders() or []
            pairs = {p.get("id"): p.get("symbol", "") for p in (rh.crypto.get_crypto_currency_pairs() or [])}
        except Exception as exc:
            log.error("failed to fetch Robinhood crypto orders: %s", exc)
            return None
        out = []
        for o in raw:
            try:
                if o.get("state") != "filled":
                    continue
                symbol = (pairs.get(o.get("currency_pair_id")) or "").upper()
                if not symbol:
                    continue
                out.append({"order_id": "c-" + str(o["id"]), "ticker": symbol if symbol.endswith("-USD") else symbol + "-USD",
                            "side": o.get("side", ""),
                            "quantity": float(o.get("cumulative_quantity") or o.get("quantity") or 0),
                            "price": float(o.get("average_price") or o.get("price") or 0),
                            "executed_at": o.get("last_transaction_at") or o.get("updated_at") or "",
                            "crypto_account": o.get("account_id", "")})
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("skipping malformed crypto order: %s", exc)
        return out

    def dividend_history(self) -> list[dict] | None:
        """Every dividend payment, normalized for the brain's mirror."""
        if not self.login():
            return None
        import robin_stocks.robinhood as rh

        try:
            raw = rh.account.get_dividends() or []
        except Exception as exc:
            log.error("failed to fetch Robinhood dividends: %s", exc)
            return None
        dividends = []
        for d in raw:
            try:
                if d.get("state") not in ("paid", "reinvested"):
                    continue
                ticker = self._symbol_for_instrument(d.get("instrument", ""))
                if not ticker:
                    continue
                dividends.append(
                    {
                        "dividend_id": d["id"],
                        "ticker": ticker,
                        "amount": float(d.get("amount") or 0),
                        "paid_at": d.get("paid_at") or d.get("payable_date") or "",
                    }
                )
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("skipping malformed dividend: %s", exc)
        return dividends

    def sync_history(self, db) -> dict | None:
        """Mirror the full account history into the brain. Idempotent —
        run it as often as you like; only new activity is added."""
        orders = self.order_history()
        dividends = self.dividend_history()
        if orders is None and dividends is None:
            return None
        from datetime import datetime, timezone

        stats = {
            "orders_added": db.upsert_rh_orders(orders or []),
            "orders_total": len(db.rh_orders()),
            "dividends_added": db.upsert_rh_dividends(dividends or []),
        }
        db.set_meta(
            "last_rh_sync", datetime.now(timezone.utc).isoformat(timespec="seconds")
        )
        return stats

    def logout(self) -> None:
        if not self._logged_in:
            return
        try:
            import robin_stocks.robinhood as rh

            rh.logout()
        except Exception:
            pass
        self._logged_in = False

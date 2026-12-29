"""Offline tests for Playbook v54, local 4-screen mirror, spread blueprints, and double-locked executor."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from stocksage import confidence, executor, filings, paper, scout, screens, shadow, trials, vol
from stocksage.advisor import build_brief
from stocksage.db import Database
from tests.conftest import make_ohlcv
from tests.test_engine import FakeMarket


def _df_from_closes(closes: list[float], vol_val: float = 3_000_000.0) -> pd.DataFrame:
    dates = pd.date_range("2026-06-01", periods=len(closes), freq="B")
    return pd.DataFrame(
        {
            "Open": closes,
            "High": [c * 1.01 for c in closes],
            "Low": [c * 0.99 for c in closes],
            "Close": closes,
            "Volume": [vol_val] * len(closes),
        },
        index=dates,
    )


def test_local_four_screens_match_all_recipes():
    # Pullback: uptrend then gentle dip so Close > SMA50 and RSI in [35, 50]
    pull_closes = [100.0 + i * 0.8 for i in range(55)] + [142.0, 140.0, 138.0, 136.5, 135.0, 134.0]
    # Mover: steady then +6% jump on last day with 3M avg vol
    mover_closes = [50.0] * 59 + [53.0]
    # Oversold: steady drop -> RSI < 30
    over_closes = [100.0 - i * 0.7 for i in range(60)]
    # Leader: +10%+ over last 21 bars, realistic up/down cadence so RSI stays in [55, 75]
    lead_closes = [100.0] * 30
    px = 100.0
    for i in range(30):
        px *= 1.012 if i % 3 != 2 else 0.992
        lead_closes.append(round(px, 2))

    frames = {
        "PULL": _df_from_closes(pull_closes),
        "MOVE": _df_from_closes(mover_closes),
        "OVER": _df_from_closes(over_closes),
        "LEAD": _df_from_closes(lead_closes),
    }
    pkt = screens.run_screens(frames)
    sc = pkt["screens"]
    assert pkt["scanned"] == 4
    assert any(r["ticker"] == "PULL" for r in sc["pullbacks"])
    assert any(r["ticker"] == "MOVE" for r in sc["movers"])
    assert any(r["ticker"] == "OVER" for r in sc["oversold"])
    assert any(r["ticker"] == "LEAD" for r in sc["leaders"])
    rendered = screens.render_screens(pkt)
    assert "LOCAL 4-SCREEN MIRROR" in rendered and "MOVE" in rendered


def test_widened_scanners_advisor_screens_and_dossier_spreads():
    assert filings.MAX_TICKERS == 50
    assert trials.MAX_COMPANIES == 40

    frames = {
        "AAA": make_ohlcv(days=260, start_price=40.0, daily_drift=0.002, seed=1),
        "BBB": make_ohlcv(days=260, start_price=80.0, daily_drift=-0.003, seed=2),
    }
    eng = Database(":memory:")
    from stocksage.engine import Engine
    from stocksage import universe

    old_all = universe.all_tickers
    try:
        universe.all_tickers = lambda: ["AAA", "BBB"]
        engine = Engine(db=eng, market=FakeMarket(frames))
        brief = build_brief(engine, tickers=["AAA", "BBB"], max_price=200.0)
    finally:
        universe.all_tickers = old_all

    assert "screens" in brief and brief["screens"]["scanned"] >= 2
    dossier = scout.build_dossier(brief, {"regime_now": "down"})
    assert "Defined-risk vertical spread ideas" in dossier


def test_parking_and_spread_plan():
    import re

    routine = Path(__file__).resolve().parent.parent / "ROUTINE.md"
    head = routine.read_text(encoding="utf-8").splitlines()[0]
    m = re.search(r"\(v(\d+),", head)
    assert m is not None and int(m.group(1)) >= 54

    park_down = confidence.score(side="buy", setup="index", ticker="SPY", regime="down")
    assert park_down["level"] == "PARK"
    assert "not a trade" in park_down["reasons"][0]
    assert not any("NOT park" in r for r in park_down["reasons"]), "v56: SPY parking is allowed in every mood"

    sp_bear_debit = vol.spread_plan("DIS", 130.0, "down", {"regime": "cheap"}, budget=150.0)
    assert sp_bear_debit and sp_bear_debit["structure"] == "bear put debit spread"
    sp_bear_credit = vol.spread_plan("SPY", 680.0, "down", {"regime": "expensive"}, budget=400.0)
    assert sp_bear_credit and sp_bear_credit["structure"] == "bear call credit spread"
    sp_bull_debit = vol.spread_plan("PCG", 15.0, "up", {"regime": "cheap"}, budget=60.0)
    assert sp_bull_debit and sp_bull_debit["structure"] == "bull call debit spread" and sp_bull_debit["fits_budget"]

    sp_small = vol.spread_plan("PCG", 15.0, "down", {"regime": "normal"}, budget=35.0)
    assert sp_small and sp_small["width"] == 0.5 and sp_small["est_max_risk"] == 22.5 and sp_small["fits_budget"] is True
    assert vol.options_budget({"trader": {"equity": 375.25}}) == 37.52
    assert vol.options_budget({"trader": {"equity": 200.0}}) == 25.0

    dossier = scout.build_dossier(
        {
            "market": {"regime": {"label": "down"}},
            "focus": [{"ticker": "MA", "price": 640.0, "verdict": "BUY"}],
            "screens": {"screens": {"leaders": [{"ticker": "PCG", "price": 15.0, "rsi14": 62.0}]}},
        },
        {"regime_now": "down", "runs": [{"equity": 350.0}]},
    )
    spread_line = [ln for ln in dossier.splitlines() if "Defined-risk vertical spread ideas" in ln][0]
    assert spread_line.split("Defined-risk vertical spread ideas (§9a):** ")[1].startswith("PCG ")


def test_shadow_v54_shares_mode_and_paper_screen_bounce():
    mem = {
        "regime_now": "down",
        "open": [
            {"ticker": "SPG", "dollars_in": 75.0, "entry": 229.33, "stop": 218.49, "target": 251.0},
            {"ticker": "PCG", "dollars_in": 43.59, "entry": 14.53, "stop": 13.40, "target": 16.60},
        ],
    }
    brief = {
        "market": {"regime": {"label": "down"}},
        "screens": {"screens": {"oversold": [{"ticker": "JPM", "price": 290.0, "rsi14": 25.0}]}},
        "ranges": {"JPM": 0.025},
        "vol": {"SPY": {"regime": "normal"}},
    }
    rep = shadow.build_shadow_report(
        mem,
        brief,
        quote=lambda t: {"symbol": t, "price": {"SPG": 220.0, "PCG": 14.8, "SPY": 688.0}[t], "day_change": -0.01},
        now=datetime(2026, 12, 16, 14, 35, tzinfo=timezone.utc),
    )
    by_t = {h["ticker"]: h for h in rep["holdings"]}
    assert by_t["SPG"]["shares_mode"] == "fractional"
    assert by_t["PCG"]["shares_mode"] == "whole"
    txt = shadow.render_shadow_brief(rep)
    assert "idle cash may park in SPY" in txt
    assert "FRACTIONAL — watcher stop only" in txt
    assert "WHOLE — resting stop eligible" in txt

    cands = paper.arena_candidates(brief, mem)
    assert any(c["arena"] == "screen_bounce" and c["ticker"] == "JPM" for c in cands)


def test_executor_guardrails_dry_run_kill_switch_and_account_locks(tmp_path):
    env_off = {"STOCKSAGE_AGENTIC_ACCOUNT": "555000111"}
    env_on = {"STOCKSAGE_AGENTIC_ACCOUNT": "555000111", "STOCKSAGE_LIVE_EXECUTION": "on"}
    mem = {"regime_now": "down", "trader": {"equity": 376.0, "cash": 80.0}}
    good_buy = {"side": "buy", "ticker": "PCG", "dollars": 45.0, "qty": 3, "stop": 13.4, "target": 16.6, "expected_price": 14.8}

    class FakeBroker:
        def __init__(self):
            self.submitted = []

        def submit(self, order):
            self.submitted.append(order)
            return {"id": "ord-1"}

    broker = FakeBroker()
    # 1. Dry-run never submits
    dry = executor.execute_order(good_buy, broker="robinhood", live=False, memory=mem, live_price=14.8,
                                 broker_client=broker, env=env_on, state_path=tmp_path)
    assert dry["mode"] == "dry_run" and broker.submitted == []

    # 2. Double-lock: --live without STOCKSAGE_LIVE_EXECUTION=on fails
    with pytest.raises(executor.ExecutionBlocked, match="double-lock"):
        executor.execute_order(good_buy, broker="robinhood", live=True, memory=mem, live_price=14.8,
                               broker_client=broker, env=env_off, state_path=tmp_path)

    # 3. Account mismatch refused (never touches Personal/Roth)
    with pytest.raises(executor.ExecutionBlocked, match="account lock mismatch"):
        executor.execute_order(good_buy, broker="robinhood", live=True, memory=mem, live_price=14.8,
                               account_number="111111111", broker_client=broker, env=env_on, state_path=tmp_path)

    # 4. Alpaca refuses PA... paper account
    with pytest.raises(executor.ExecutionBlocked, match="PAPER account"):
        executor.execute_order(good_buy, broker="alpaca", live=True, memory=mem, live_price=14.8,
                               account_number="PA12345", broker_client=broker, env=env_on, state_path=tmp_path)

    # 5. Down-regime SPY park refused, missing stop refused, quote drift refused
    with pytest.raises(executor.ExecutionBlocked, match="inverse funds"):
        executor.execute_order({"side": "buy", "ticker": "SH", "dollars": 50.0, "setup": "inverse"},
                               broker="robinhood", live=False, memory=mem, live_price=688.0, env=env_on, state_path=tmp_path)
    with pytest.raises(executor.ExecutionBlocked, match="stop"):
        executor.execute_order({"side": "buy", "ticker": "PCG", "dollars": 30.0},
                               broker="robinhood", live=False, memory=mem, live_price=14.8, env=env_on, state_path=tmp_path)
    with pytest.raises(executor.ExecutionBlocked, match="drifted"):
        executor.execute_order(good_buy, broker="robinhood", live=False, memory=mem, live_price=16.0,
                               env=env_on, state_path=tmp_path)

    # 6. Kill switch blocks even sells
    executor.kill_switch_cmd("on", state_path=tmp_path)
    with pytest.raises(executor.ExecutionBlocked, match="kill switch"):
        executor.execute_order({"side": "sell", "ticker": "SPG", "close_all": True},
                               broker="robinhood", live=True, memory=mem, broker_client=broker, env=env_on, state_path=tmp_path)
    executor.kill_switch_cmd("off", state_path=tmp_path)

    # 7. Valid live execution submits and writes sanitized log
    live_res = executor.execute_order(good_buy, broker="robinhood", live=True, memory=mem, live_price=14.8,
                                      broker_client=broker, env=env_on, state_path=tmp_path)
    assert live_res["mode"] == "live" and len(broker.submitted) == 1
    log_txt = (tmp_path / executor.LOG_FILE).read_text(encoding="utf-8")
    assert "555000111" not in log_txt and "0111" in log_txt


def test_robinhood_and_alpaca_adapters_and_auto_planner(monkeypatch):
    # Robinhood adapter places whole-share market buy + GTC resting stop
    calls = []

    class FakeRhOrders:
        def order_buy_market(self, sym, qty, account_number=None, timeInForce=None):
            calls.append(("buy_mkt", sym, qty, account_number))
            return {"id": "rh-1"}

        def order_sell_stop_loss(self, sym, qty, stopPrice, account_number=None, timeInForce=None):
            calls.append(("stop_gtc", sym, qty, stopPrice, account_number))
            return {"id": "rh-stop"}

    rh = executor.RobinhoodBroker(account_number="555000111", rh_orders=FakeRhOrders())
    res = rh.submit({"side": "buy", "ticker": "PCG", "qty": 3, "stop": 13.4})
    assert res["resting_stop"]["id"] == "rh-stop"
    assert calls[0] == ("buy_mkt", "PCG", 3, "555000111")
    assert calls[1] == ("stop_gtc", "PCG", 3, 13.4, "555000111")

    # Alpaca Live adapter places native bracket order
    alp_calls = []

    def fake_http(method, url, body):
        alp_calls.append((method, url, body))
        if url.endswith("/v2/account"):
            return {"account_number": "LA999888", "trading_blocked": False}
        return {"id": "alp-1"}

    alp = executor.AlpacaLiveBroker(key_id="k", secret="s", http=fake_http)
    alp.submit({"side": "buy", "ticker": "PCG", "qty": 3, "stop": 13.4, "target": 16.6})
    assert alp_calls[-1][2]["order_class"] == "bracket"

    # Auto planner: exit STOP TOUCHED first, buy MEDIUM candidate with whole share when affordable
    rep = {
        "holdings": [{"ticker": "SPG", "status": "STOP TOUCHED", "price": 218.0, "stop": 218.49, "target": 251.0}],
        "candidates": [{"ticker": "PCG", "level": "MEDIUM", "score": 2, "price": 14.8, "stop": 13.4, "target": 16.6, "reason": "ok"}],
    }
    mem = {"open": [{"ticker": "SPG", "dollars_in": 75.0, "entry": 229.33}], "trader": {"cash": 100.0}}
    planned = executor.plan_auto_orders(rep, mem, {}, max_order_dollars=60.0)
    assert planned[0]["side"] == "sell" and planned[0]["ticker"] == "SPG"
    assert planned[1]["side"] == "buy" and planned[1]["ticker"] == "PCG" and planned[1]["qty"] == 3


def test_executor_live_until_auto_expiry_duplicate_guard_and_notify(monkeypatch, tmp_path):
    now = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)
    env_valid = {
        "STOCKSAGE_AGENTIC_ACCOUNT": "555000111",
        "STOCKSAGE_LIVE_EXECUTION": "on",
        "STOCKSAGE_LIVE_UNTIL": "2026-12-16T18:55:00+00:00",
    }
    assert executor.live_enabled(env_valid, now=now) is True
    assert executor.live_enabled(env_valid, now=datetime(2026, 12, 16, 18, 55, tzinfo=timezone.utc)) is False

    class FakeBroker:
        def __init__(self):
            self.submitted = []

        def submit(self, order):
            self.submitted.append(order)
            return {"id": "ord-x"}

    broker = FakeBroker()
    sell_spg = {"side": "sell", "ticker": "SPG", "qty": 0.3, "close_all": True, "expected_price": 218.0}
    # Expired cutoff blocks live submit
    with pytest.raises(executor.ExecutionBlocked, match="expired"):
        executor.execute_order(
            sell_spg,
            broker="robinhood",
            live=True,
            broker_client=broker,
            env=env_valid,
            state_path=tmp_path,
            now=datetime(2026, 12, 16, 19, 0, tzinfo=timezone.utc),
        )

    # First sell succeeds, second close_all sell same ET day is blocked by duplicate-sell guard
    res = executor.execute_order(
        sell_spg,
        broker="robinhood",
        live=True,
        broker_client=broker,
        env=env_valid,
        state_path=tmp_path,
        now=now,
    )
    assert res["mode"] == "live"
    with pytest.raises(executor.ExecutionBlocked, match="duplicate-sell guard"):
        executor.execute_order(
            sell_spg,
            broker="robinhood",
            live=True,
            broker_client=broker,
            env=env_valid,
            state_path=tmp_path,
            now=now,
        )

    # plan_auto_orders respects closed_today in persisted state
    st = executor._load_state(tmp_path)
    rep = {"holdings": [{"ticker": "SPG", "status": "STOP TOUCHED", "price": 218.0, "stop": 218.49}], "candidates": []}
    assert executor.plan_auto_orders(rep, {}, {}, state=st, now=now) == []

    # Privacy-safe live fill push
    monkeypatch.setenv("STOCKSAGE_NTFY_TOPIC", "test-topic")
    pushed = []
    assert executor.notify_live_fill(
        sell_spg,
        "robinhood",
        push=lambda url, data, headers: pushed.append((headers["Title"], data.decode())),
    ) is True
    assert pushed[0][0] == "StockSage LIVE: SELL SPG"
    assert "$" not in pushed[0][1] and "555000111" not in pushed[0][1]


def test_executor_blocks_live_auto_when_cloud_trader_active_within_70_minutes(tmp_path):
    now = datetime(2026, 12, 16, 17, 0, tzinfo=timezone.utc)
    env_valid = {
        "STOCKSAGE_AGENTIC_ACCOUNT": "555000111",
        "STOCKSAGE_LIVE_EXECUTION": "on",
    }
    active_tags = "RUN | 2026-12-16T16:40Z | 375.00 | 80.00 | v54: alive 20m ago\n"
    stale_tags = "RUN | 2026-12-16T15:45Z | 375.00 | 80.00 | v54: 75m ago\n"

    is_active, why = executor.cloud_trader_active(tags_text=active_tags, now=now)
    assert is_active is True and "20m ago" in why
    assert executor.cloud_trader_active(tags_text=stale_tags, now=now) == (False, "")

    class FakeBroker:
        def __init__(self):
            self.submitted = []

        def submit(self, order):
            self.submitted.append(order)
            return {"id": "ord-guard"}

    broker = FakeBroker()
    sell_spg = {"side": "sell", "ticker": "SPG", "qty": 0.3, "close_all": True, "expected_price": 218.0}
    with pytest.raises(executor.ExecutionBlocked, match="cloud trader active"):
        executor.execute_order(
            sell_spg,
            broker="robinhood",
            live=True,
            check_cloud_trader=True,
            tags_text=active_tags,
            broker_client=broker,
            env=env_valid,
            state_path=tmp_path,
            now=now,
        )
    assert broker.submitted == []

    ok = executor.execute_order(
        sell_spg,
        broker="robinhood",
        live=True,
        check_cloud_trader=True,
        tags_text=stale_tags,
        broker_client=broker,
        env=env_valid,
        state_path=tmp_path,
        now=now,
    )
    assert ok["mode"] == "live" and len(broker.submitted) == 1


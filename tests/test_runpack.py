"""Offline tests for the slim <15 KB StockSage Run Pack builder & Drive/journal hooks."""

from __future__ import annotations

from datetime import datetime, timezone

import json
import sys

from stocksage import drive_api, journal as jr, runpack


def _sample_brief_and_memory():
    brief = {
        "as_of": "2026-12-16T20:30:00+00:00",
        "market": {
            "regime": {"label": "down", "why": "SPY below 200d"},
            "indexes": {"SPY": {"price": 697.0, "change_1d": 0.011}},
            "leaders_5d": ["XLRE", "XLY"],
            "laggards_5d": ["XLF", "XLE"],
        },
        "focus": [
            {
                "ticker": "DIS",
                "verdict": "BUY",
                "price": 126.24,
                "stop": 117.46,
                "target": 143.80,
                "sector": "XLC",
            }
        ],
        "candidates": [
            {
                "ticker": "AMT",
                "verdict": "BUY",
                "price": 195.61,
                "stop": 182.43,
                "target": 221.98,
                "sector": "XLRE",
            },
            {
                "ticker": "Z_UNRELATED_LONG",
                "verdict": "HOLD",
                "price": 99.0,
            },
        ],
        "avoid": [
            {"ticker": "NOPE_ONLY", "verdict": "AVOID", "price": 40.0},
        ],
        "evidence": {
            "DIS": {"buy": {"n": 150, "dates": 88, "edge": 0.0023, "hit_rate": 0.526, "backed": False}},
            "AMT": {"buy": {"n": 150, "dates": 80, "edge": 0.004, "hit_rate": 0.54, "backed": False}},
            "NOPE_ONLY": {"buy": {"n": 150, "edge": -0.02, "hit_rate": 0.30, "backed": False}},
        },
        "ranges": {"DIS": 0.0225, "AMT": 0.021, "PCG": 0.031, "NOPE_ONLY": 0.05},
        "vol": {"DIS": {"regime": "expensive", "iv_rank": 83}},
        "correlations": {"AMT": [["WMT", 0.78]]},
        "screens": {"screens": {"leaders": [{"ticker": "PCG", "price": 14.58, "rsi14": 62.4}]}},
        "live": {"odds": [], "calendar": []},
        "trials": {},
        "contracts": {},
        "filings": {},
    }
    memory = {
        "as_of": "2026-12-16T23:41+00:00",
        "regime_now": "down",
        "trader": {
            "equity": 375.25,
            "cash": 78.27,
            "last_run": "2026-12-16T23:41+00:00",
            "minutes_since": 0,
            "runs_today": 5,
            "playbook": 54,
        },
        "confidence": {"earned": False},
        "vs_market": {"since": "2026-10-29T19:37+00:00", "account": 0.027, "spy": 0.01, "ahead": 0.017},
        "trading_drawdown": -0.032,             # a plain number, as journal writes it
        "discipline": {
            "limit_hit": False,
            "cool_off": True,
            "losses_in_a_row": 4,
            "stopped_today": ["SPG"],
            "line": "COOL-OFF: 4 losing sales in a row.",
        },
        "recent": [{"ticker": "PG", "pnl": -1.2, "closed": datetime.now(timezone.utc).isoformat()}],
        "open": [
            {
                "ticker": "PCG",
                "dollars_in": 43.59,
                "entry": 14.53,
                "stop": 13.40,
                "target": 16.60,
                "setup": "brain",
                "play": "SAFE",
                "hours_held": 347.4,
            }
        ],
    }
    return brief, memory


def test_run_pack_content_filtering_and_rules():
    brief, memory = _sample_brief_and_memory()
    text = runpack.build_run_pack(brief, memory, playbook_text="# Routine (v54, 2026-12-15)\n")

    assert len(text.encode("utf-8")) <= runpack.MAX_BYTES
    assert "# StockSage Run Pack (v54)" in text
    assert "open `stocksage routine playbook.md`" in text.lower()
    assert "Off-hours runs (7:35, 8:35, 4:35–6:35 PM ET):" in text
    assert "3:35 PM ET check:" in text
    assert "No real-money inverse funds" in text and "NEVER park" not in text
    assert "`PCG` [WHOLE 3sh]" in text
    assert "no_revenge=SPG" in text
    assert "wash_30d=PG" in text
    assert "**`PCG`**" in text and "**`DIS`**" in text and "**`AMT`**" in text
    # Avoid-only ticker should not waste focused research tokens
    assert "**`NOPE_ONLY`**" not in text
    assert "v54:" in text


def test_run_pack_enforces_15kb_limit_on_huge_brief():
    brief, memory = _sample_brief_and_memory()
    brief["candidates"] = [
        {
            "ticker": f"T{i:03d}",
            "verdict": "BUY",
            "price": 50.0 + i,
            "stop": 45.0,
            "target": 60.0,
            "sector": "XLK",
        }
        for i in range(140)
    ]
    for c in brief["candidates"]:
        t = c["ticker"]
        brief["ranges"][t] = 0.025
        brief["evidence"][t] = {"buy": {"n": 150, "edge": 0.005, "hit_rate": 0.55, "backed": True}}

    text = runpack.build_run_pack(brief, memory)
    assert len(text.encode("utf-8")) <= runpack.MAX_BYTES
    assert "`PCG` [WHOLE 3sh]" in text
    assert "StockSage Brief.json" in text


def test_runpack_module_is_light_path_stdlib_only():
    for pkg in ("pandas", "numpy", "yfinance"):
        # Verify runpack itself defines no top-level heavy dependency imports
        src = (runpack._ROUTINE_PATH.parent / "stocksage" / "runpack.py").read_text(encoding="utf-8")
        assert f"import {pkg}" not in src
    assert "stocksage.runpack" in sys.modules


def test_publish_via_api_and_journal_refresh_run_pack(tmp_path, monkeypatch):
    from tests.test_drive_api import FakeDriveService

    svc = FakeDriveService()
    monkeypatch.setattr(drive_api, "get_service", lambda: svc)
    snap = tmp_path / "brain-snapshot.db"
    snap.write_bytes(b"sqlite")

    res = drive_api.publish_via_api(
        '{"as_of": "2026-12-16T20:00Z"}',
        "# Playbook (v54)",
        snap,
        dossier_text="# Dossier\n",
        runpack_text="# StockSage Run Pack (v54)\n",
    )
    assert drive_api.RUNPACK_NAME in res["files"]
    rp_id = res["files"][drive_api.RUNPACK_NAME]
    content = svc.db[rp_id]["content"]
    raw = content.decode("utf-8") if isinstance(content, bytes) else content
    assert raw.startswith("# StockSage Run Pack (v54)")

    # journal._save_and_publish refreshes Run Pack locally & to Drive, and never crashes if upload fails
    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    brief, memory = _sample_brief_and_memory()
    summary = jr.summarize([], [])
    summary["open"] = memory["open"]
    summary["regime_now"] = "down"
    (tmp_path / "brief.json").write_text(json.dumps(brief), encoding="utf-8")
    uploaded: list[tuple[str, str]] = []
    monkeypatch.setattr(drive_api, "publish_text", lambda name, body: uploaded.append((name, body)) or "id")

    jr._save_and_publish(summary, upload=True)
    assert (tmp_path / "run_pack.md").exists()
    assert any(name == runpack.RUNPACK_NAME for name, _ in uploaded)

    def broken_publish(name, body):
        raise RuntimeError("network down")

    monkeypatch.setattr(drive_api, "publish_text", broken_publish)
    jr._save_and_publish(summary, upload=True)   # must never raise


def test_advisor_load_trade_memory_prefers_newer_as_of(tmp_path, monkeypatch):
    from stocksage import advisor

    monkeypatch.setenv("STOCKSAGE_STATE", str(tmp_path))
    (tmp_path / "trade_memory.json").write_text(json.dumps({"as_of": "2026-12-16T19:39+00:00", "tag": "older"}), encoding="utf-8")
    (tmp_path / "watcher_memory.json").write_text(json.dumps({"as_of": "2026-12-16T23:41+00:00", "tag": "newer"}), encoding="utf-8")
    assert advisor._load_trade_memory()["tag"] == "newer"


def test_run_card_confidence_command_parses_with_real_parser_and_has_required_rules():
    import re
    from stocksage import confidence

    brief, memory = _sample_brief_and_memory()
    text = runpack.build_run_pack(brief, memory, playbook_text="# Routine (v54, 2026-12-15)\n")

    m = re.search(r"`(python -m stocksage\.confidence [^`]+)`", text)
    assert m is not None
    assert m.group(1) == "python -m stocksage.confidence TICKER --setup S [--play P] --confirm N [--jump PCT] [--sell]"

    parser = confidence.build_parser()
    buy_ns = parser.parse_args(["PG", "--setup", "pullback", "--play", "SAFE", "--confirm", "2", "--jump", "1.5"])
    assert buy_ns.ticker == "PG" and buy_ns.setup == "pullback" and buy_ns.play == "SAFE"
    assert buy_ns.confirm == 2 and buy_ns.jump == 1.5 and buy_ns.sell is False

    sell_ns = parser.parse_args(["WMT", "--setup", "pullback", "--confirm", "0", "--sell"])
    assert sell_ns.ticker == "WMT" and sell_ns.sell is True

    assert "routine-fire-payload" in text
    assert "STOP` line ONLY when" in text
    assert "3:35 PM ET" in text
    assert "FORECAST` line" in text
    assert "entry <price> stop <price> target <price>, why (taken or not)" in text
    assert "DEPOSIT | time | amount (negative for a withdrawal)" in text
    assert "python -m stocksage.journal dispatch cloud-research" in text
    assert "python -m stocksage.journal dispatch watchdog" in text
    assert "why (taken or not)" in text

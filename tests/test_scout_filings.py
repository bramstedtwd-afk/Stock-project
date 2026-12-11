"""Offline tests for Phase 1 Proactive Scout (`filings.py`, `scout.py`, DoD RSS meta, Drive dossier)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from stocksage import contracts, drive_api, filings, scout

SAMPLE_FORM4 = """<?xml version="1.0"?>
<ownershipDocument>
  <issuer><issuerTradingSymbol>ACME</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
      <officerTitle>{title}</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>{shares}</value></transactionShares>
        <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
        <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


def test_filings_needs_contact_returns_cleanly_without_network(tmp_path):
    got = filings.packet(["AAPL", "MSFT"], tmp_path)
    assert got["status"] == "needs_contact"
    assert got["filings"] == [] and got["insider_clusters"] == []


def test_parse_submissions_and_form4_clusters(tmp_path):
    today = date(2026, 12, 10)
    payload = {
        "filings": {
            "recent": {
                "form": ["8-K", "8-K", "4", "4", "10-Q"],
                "filingDate": ["2026-12-09", "2026-11-01", "2026-12-08", "2026-12-05", "2026-12-09"],
                "accessionNumber": ["0001-26-000001", "0001-26-000002", "0001-26-000003", "0001-26-000004", "0001-26-000005"],
                "primaryDocument": ["k8.htm", "old.htm", "xslF345X05/f4a.xml", "f4b.xml", "q.htm"],
                "items": [["2.02", "9.01"], ["1.01"], [], [], []],
            }
        }
    }
    k8s, refs = filings.parse_submissions("ACME", "0000012345", payload, today=today)
    assert len(k8s) == 1 and k8s[0]["setup"] == "guidance" and "earnings / guidance results" in k8s[0]["labels"]
    assert len(refs) == 2 and refs[0]["url"].endswith("/12345/000126000003/f4a.xml")

    f4_buy_a = SAMPLE_FORM4.format(owner="Jane CEO", title="Chief Executive Officer", code="P", shares="2000", price="50")
    f4_buy_b = SAMPLE_FORM4.format(owner="Bob Director", title="", code="P", shares="500", price="51")
    f4_grant = SAMPLE_FORM4.format(owner="Pat Grant", title="VP", code="A", shares="9999", price="50")

    routes = {
        filings.TICKERS_URL: json.dumps({"0": {"ticker": "ACME", "cik_str": 12345}}).encode(),
        filings.SUBMISSIONS_URL.format(cik="0000012345"): json.dumps(payload).encode(),
        refs[0]["url"]: f4_buy_a.encode(),
        refs[1]["url"]: f4_buy_b.encode(),
    }
    assert filings.parse_form4_xml(f4_grant, "ACME") == []
    pkt = filings.packet(["ACME"], tmp_path, get=lambda u: routes[u], today=today, pause=0)
    assert pkt["status"] == "ok" and pkt["watched"] == 1
    assert len(pkt["filings"]) == 1 and pkt["filings"][0]["ticker"] == "ACME"
    assert len(pkt["insider_clusters"]) == 1
    assert pkt["insider_clusters"][0]["insiders"] == 2 and pkt["insider_clusters"][0]["has_chief"] is True


def test_scout_build_dossier_surfaces_all_priority_catalysts_and_fallbacks():
    brief = {
        "as_of": "2026-12-10T12:00:00+00:00",
        "market": {
            "regime": {"label": "mixed", "why": "above 200d"},
            "indexes": {"SPY": {"price": 705.0, "change_1d": 0.004}},
            "leaders_5d": [{"sector": "Technology", "change_5d": 0.02}],
            "laggards_5d": [{"sector": "Utilities", "change_5d": -0.01}],
        },
        "live": {
            "calendar": [{"title": "CPI m/m", "impact": "High", "when": "Dec 11", "forecast": "0.2%"}],
            "your_tickers_reporting": ["AAPL"],
            "odds": [{"slug": "fed-jan", "question": "Fed hikes in Jan?", "yes": 0.64}],
        },
        "trials": {
            "source": {"status": "ok"},
            "changes": [{"ticker": "LLY", "kind": "results", "phase": "PHASE3", "posted": "2026-12-09",
                         "title": "Retatrutide Phase 3 Study", "nct": "NCT05931367"}],
        },
        "contracts": {
            "sources": {"dod": {"status": "blocked", "latest_url": "https://www.war.gov/News/Contracts/1/", "latest_date": "2026-12-10"}},
            "notable": [{"ticker": "KTOS", "amount": 50_000_000, "share_of_value": 0.012, "agency": "Air Force", "what": "Drone contract"}],
            "unmatched": [],
        },
        "evidence": {"NVDA": {"buy": {"backed": True, "edge": 0.012}}},
        "focus": [{"ticker": "NVDA", "verdict": "BUY", "price": 150.0, "stop": 138.0, "target": 174.0, "earnings_blackout": False}],
        "candidates": [],
        "filings": {"status": "ok", "filings": [{"ticker": "CRM", "form": "8-K", "filed": "2026-12-10", "setup": "filing", "labels": ["buyback"]}],
                    "insider_clusters": []},
    }
    mem = {
        "open": [{"ticker": "AAPL", "setup": "brain", "entry": 345.0, "stop": 330.0, "target": 389.0}],
        "idea_watch": [{"ticker": "DIS", "level": "MEDIUM", "setup": "brain", "direction": "below",
                        "entry": 130.0, "stop": 124.99, "expires": "2026-12-11"}],
        "wisdom": {"line": "Lean into brain.", "do_more": ["brain (+2.1%)"], "do_less": ["defensive (-2.2%)"]},
    }
    md = scout.build_dossier(brief, mem)
    for needle in ("`LLY`", "`KTOS`", "`CRM`", "`DIS`", "`NVDA`", "pm:fed-jan", "war.gov/News/Contracts/1"):
        assert needle in md
    empty_md = scout.build_dossier({}, {})
    assert "# StockSage Proactive Dossier" in empty_md


def test_contracts_preserves_dod_rss_link_when_article_is_blocked(tmp_path):
    rss = "<rss><channel><item><link>https://www.war.gov/News/Contracts/Contract/Article/999/</link><pubDate>Thu, 10 Dec 2026 22:00:00 GMT</pubDate></item></channel></rss>"

    def fake_get(url: str) -> str:
        if "RSS.ashx" in url:
            return rss
        raise RuntimeError("HTTP Error 403: Forbidden")

    pkt = contracts.packet(
        tmp_path / "c.json",
        now=datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc),
        post=lambda u, b: {"results": [], "page_metadata": {"hasNext": False}},
        get=fake_get,
    )
    dod = pkt["sources"]["dod"]
    assert dod["status"] == "blocked"
    assert dod["latest_url"] == "https://www.war.gov/News/Contracts/Contract/Article/999/"
    assert dod["latest_date"] == "2026-12-10"


def test_publish_via_api_uploads_dossier_when_present(tmp_path, monkeypatch):
    uploaded = []

    class FakeFiles:
        def list(self, **kw):
            return type("C", (), {"execute": lambda self: {"files": []}})()

        def create(self, body=None, media_body=None, fields=None):
            uploaded.append((body.get("name"), body.get("mimeType")))
            return type("C", (), {"execute": lambda self: {"id": f"id-{body.get('name')}"}})()

    class FakeService:
        def files(self):
            return FakeFiles()

    monkeypatch.setattr(drive_api, "get_service", lambda: FakeService())
    monkeypatch.setattr(drive_api, "ensure_folder", lambda s: "folder1")
    monkeypatch.setattr(drive_api, "would_downgrade_playbook", lambda s, f, p: (False, None, 52))
    snap = tmp_path / "missing.db"
    res = drive_api.publish_via_api('{"ok": true}', "# Playbook (v52)", snap, dossier_text="# Dossier")
    assert drive_api.DOSSIER_NAME in res["files"]
    assert any(name == drive_api.DOSSIER_NAME for name, _ in uploaded)


def test_scout_build_dossier_handles_live_brief_string_sectors_and_top_odds():
    brief = {
        "as_of": "2026-12-10T21:00:00+00:00",
        "market": {
            "regime": {"label": "bullish", "why": "above 200d"},
            "leaders_5d": ["XLC", "XLRE", "XLV"],
            "laggards_5d": ["XLY", "XLI"],
        },
        "live": {
            "calendar": [{"et": "Thu 08:30 AM ET", "title": "Core CPI m/m", "impact": "High", "forecast": "0.2%"}],
            "press_releases": [{"ticker": "GAMG", "title": "Distributed-Energy Portfolio"}],
            "your_tickers_reporting": ["MSFT"],
            "odds": [
                {
                    "question": "Fed Decision in January?",
                    "ends": "2027-01-28",
                    "top": [{"outcome": "25 bps increase", "chance": 0.665}, {"outcome": "No change", "chance": 0.315}],
                },
                {"question": "Unknown odds without prob"},
            ],
        },
    }
    md = scout.build_dossier(brief, {})
    assert "leading XLC, XLRE, XLV | lagging XLY, XLI" in md
    assert "Core CPI m/m (Thu 08:30 AM ET, fcst 0.2%)" in md
    assert "25 bps increase 66%, No change 32%, ends 2027-01-28" in md or "25 bps increase 67%" in md
    assert "None%" not in md

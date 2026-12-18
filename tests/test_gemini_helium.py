"""Offline tests for Gemini Helium integration across watcher, shadow, and postclose."""

from __future__ import annotations

import io
import json
import urllib.request
from datetime import date, datetime, timezone

from stocksage import gemini, postclose, shadow, watcher


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_gemini_model_name_defaults_to_helium_and_honors_env(monkeypatch):
    monkeypatch.delenv(gemini.MODEL_VAR, raising=False)
    assert gemini.model_name() == "gemini-4-helium"
    assert gemini.endpoint().endswith("/models/gemini-4-helium:generateContent")

    monkeypatch.setenv(gemini.MODEL_VAR, "gemini-helium")
    assert gemini.model_name() == "gemini-helium"
    assert gemini.endpoint().endswith("/models/gemini-helium:generateContent")


def test_gemini_extract_text_skips_thought_parts():
    payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"thought": True, "text": "internal chain of thought"},
                        {"text": "NO"},
                    ]
                }
            }
        ]
    }
    assert gemini.extract_text(payload) == "NO"


def test_gemini_generate_uses_header_and_minimal_thinking(monkeypatch):
    captured: dict = {}

    def fake_urlopen(req, timeout=12):
        captured["req"] = req
        captured["body"] = json.loads(req.data.decode("utf-8"))
        payload = {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]}
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setenv("STOCKSAGE_GEMINI_KEY", "unit-test-key")
    monkeypatch.delenv(gemini.MODEL_VAR, raising=False)
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    out = gemini.generate("Reply OK", max_tokens=16, temperature=0.0)
    assert out == "OK"
    req = captured["req"]
    assert req.full_url == "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-helium:generateContent"
    assert "unit-test-key" not in req.full_url and "key=" not in req.full_url
    assert req.get_header("X-goog-api-key") == "unit-test-key"
    gen_cfg = captured["body"]["generationConfig"]
    assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}


def test_watcher_triage_uses_helium_and_rejects_bank_analyst_noise(monkeypatch):
    captured: dict = {}

    def fake_urlopen(req, timeout=8):
        captured["req"] = req
        captured["body"] = json.loads(req.data.decode("utf-8"))
        payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "about Stellantis, not JPM"},
                            {"text": "NO"},
                        ]
                    }
                }
            ]
        }
        return _FakeResp(json.dumps(payload).encode("utf-8"))

    monkeypatch.setenv("STOCKSAGE_GEMINI_KEY", "unit-test-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    res = watcher.triage_headline(
        "Stellantis falls 5% as JPMorgan slashes target amid factory cuts, inventory glut",
        "JPM",
    )
    assert res is False
    assert captured["req"].full_url == watcher.GEMINI_URL
    assert captured["req"].full_url.endswith("/gemini-4-helium:generateContent")
    assert captured["req"].get_header("X-goog-api-key") == "unit-test-key"
    gen_cfg = captured["body"]["generationConfig"]
    assert gen_cfg["thinkingConfig"] == {"thinkingBudget": 0}
    prompt_text = captured["body"]["contents"][0]["parts"][0]["text"]
    assert "ANOTHER company" in prompt_text
    assert "bank/brokerage" in prompt_text

    def broken(_req, timeout=8):
        raise RuntimeError("network blip")

    monkeypatch.setattr(urllib.request, "urlopen", broken)
    assert watcher.triage_headline("JPM beats earnings", "JPM") is True


def test_shadow_renders_helium_note_and_v55_trend_leaders():
    now = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
    brief = {
        "market": {"regime": {"label": "mixed"}},
        "macro_trend": {
            "GLD": {"above_200d": True, "m3": 0.112},
            "QQQ": {"above_200d": True, "m3": 0.045},
            "TLT": {"above_200d": False, "m3": 0.02},
        },
        "focus": [],
        "candidates": [],
    }
    captured: list[str] = []

    def poster(prompt: str) -> str:
        captured.append(prompt)
        return "- Holdings are calm above stops.\n- Watch GLD as top trend leader."

    rep = shadow.build_shadow_report(
        memory={"regime_now": "mixed", "open": []},
        brief=brief,
        now=now,
        use_gemini=True,
        poster=poster,
    )
    assert rep["trend_leaders"] == ["GLD (+11.2%)", "QQQ (+4.5%)"]
    assert "Holdings are calm above stops." in rep["ai_note"]
    assert captured and "GLD (+11.2%)" in captured[0]

    rendered = shadow.render_shadow_brief(rep)
    assert "MULTI-ASSET TREND LEADERS (v55)" in rendered
    assert "GLD (+11.2%), QQQ (+4.5%)" in rendered
    assert "GEMINI HELIUM CO-TRADER NOTE" in rendered
    assert "PLAYBOOK v55" in rendered


def test_shadow_reads_market_trend_leaders_dict_shape():
    now = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
    brief = {
        "market": {
            "regime": {"label": "up"},
            "trend_leaders": [{"ticker": "UUP", "m3": 0.0706, "vs_200d": 0.0744}],
        },
        "focus": [],
        "candidates": [],
    }
    rep = shadow.build_shadow_report(memory={"open": []}, brief=brief, now=now, use_gemini=False)
    assert rep["trend_leaders"] == ["UUP (+7.1%)"]
    assert "UUP (+7.1%)" in shadow.render_shadow_brief(rep)


def test_postclose_audit_helium_takeaway_is_opt_in_and_preserves_summary():
    tags = "RUN | 2026-12-18T12:37Z | 380.00 | 50.00 | v55: ok\n"
    day = date(2026, 12, 18)
    now = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)

    base = postclose.audit_day(tags, {}, day=day, now=now, use_gemini=False)
    assert base["ai_note"] == ""
    assert "HELIUM TAKEAWAY:" not in postclose.render_audit(base)

    seen_prompts: list[str] = []

    def poster(prompt: str) -> str:
        seen_prompts.append(prompt)
        return "Runs stayed on schedule with v55 active. Review any open issues before Monday."

    with_ai = postclose.audit_day(tags, {}, day=day, now=now, use_gemini=True, poster=poster)
    assert with_ai["summary_line"] == base["summary_line"]
    assert len(seen_prompts) == 1
    assert "Never" in seen_prompts[0] or "never" in seen_prompts[0]
    rendered = postclose.render_audit(with_ai)
    assert "HELIUM TAKEAWAY:" in rendered
    assert "Runs stayed on schedule with v55 active." in rendered

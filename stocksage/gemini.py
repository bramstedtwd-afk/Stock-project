"""Lightweight stdlib client for Google Gemini Helium (generateContent).

Optional and non-fatal across StockSage: callers check for a configured API key
(`STOCKSAGE_GEMINI_KEY` or `GEMINI_API_KEY`) and fall back cleanly when absent
or unreachable. The API key is always sent in the `x-goog-api-key` header,
never in the URL.
"""

from __future__ import annotations

import json
import os
import urllib.request

DEFAULT_MODEL = "gemini-4-helium"
MODEL_VAR = "STOCKSAGE_GEMINI_MODEL"
KEY_VARS = ("STOCKSAGE_GEMINI_KEY", "GEMINI_API_KEY")
API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def api_key() -> str:
    for var in KEY_VARS:
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return ""


def model_name(model: str | None = None) -> str:
    return (model or os.environ.get(MODEL_VAR) or DEFAULT_MODEL).strip() or DEFAULT_MODEL


def endpoint(model: str | None = None) -> str:
    return f"{API_BASE}/{model_name(model)}:generateContent"


def extract_text(data: dict) -> str:
    cands = data.get("candidates") or []
    parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
    chunks = [
        str(p.get("text") or "")
        for p in parts
        if isinstance(p, dict) and not p.get("thought") and p.get("text")
    ]
    return "".join(chunks).strip()


def generate(
    prompt: str,
    *,
    max_tokens: int = 220,
    temperature: float = 0.0,
    thinking_budget: int | None = 0,
    timeout: int = 15,
    url: str | None = None,
    model: str | None = None,
    key: str | None = None,
) -> str:
    k = (key if key is not None else api_key()).strip()
    if not k:
        return ""
    target_url = url or endpoint(model)
    gen_cfg: dict = {
        "maxOutputTokens": max_tokens,
        "temperature": temperature,
    }
    if thinking_budget is not None:
        gen_cfg["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }).encode("utf-8")
    req = urllib.request.Request(
        target_url,
        data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": k},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    return extract_text(data)

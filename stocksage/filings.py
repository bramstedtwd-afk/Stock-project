"""Live SEC EDGAR scout: material 8-K filings and Form 4 insider buying clusters.

Official, free, real-time SEC EDGAR JSON/XML endpoints (`data.sec.gov` and
`www.sec.gov/files/company_tickers.json`). The SEC requires a contact email in
every User-Agent header; it comes ONLY from `STOCKSAGE_SEC_CONTACT` in `.env`
(never hard-coded). When unset, `packet()` reports `needs_contact` cleanly and
never raises.

What it looks for (context for IDEA lines with setup words `filing`, `guidance`,
and `insider`; never an order):
  * Material 8-K filings from the last 5 business days (Items 1.01, 1.02, 2.01,
    2.02, 2.05, 4.02, 5.02, 7.01, 8.01) with human-readable item labels and a
    direct SEC EDGAR link.
  * Form 4 open-market purchases (`transactionCode == "P"`, acquired `"A"`) in
    the last 30 days, highlighting clusters (2+ distinct insiders buying) and
    CEO/CFO open-market purchases.

Network lives in `_fetch_bytes` / `cik_map` / `packet`; all parsing and cluster
detection are pure and tested offline.
"""

from __future__ import annotations

import json
import logging
import os
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)

CONTACT_VAR = "STOCKSAGE_SEC_CONTACT"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"

CIK_CACHE_DAYS = 7
SUB_CACHE_HOURS = 2
MAX_TICKERS = 25
LOOKBACK_8K_DAYS = 7          # ~5 business days
LOOKBACK_FORM4_DAYS = 30
MIN_CLUSTER_INSIDERS = 2
MAX_FORM4_FETCHES = 20

MATERIAL_8K_ITEMS = {
    "1.01": "material agreement / contract",
    "1.02": "termination of material agreement",
    "2.01": "acquisition or disposition",
    "2.02": "earnings / guidance results",
    "2.05": "restructuring / exit costs",
    "4.02": "financial restatement / non-reliance",
    "5.02": "CEO/CFO/director change",
    "7.01": "Regulation FD disclosure",
    "8.01": "other material event",
}
CHIEFS = ("CEO", "CFO", "CHIEF EXECUTIVE", "CHIEF FINANCIAL", "PRESIDENT")


def sec_contact() -> str:
    return (os.environ.get(CONTACT_VAR) or "").strip()


def _sec_agent(contact: str) -> str:
    return f"StockSage personal research ({contact})"


def _fetch_bytes(url: str, contact: str) -> bytes:
    import urllib.request

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": _sec_agent(contact),
            "Accept": "application/json, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def cik_map(cache_path: Path | None = None, get=None, max_age_days: int = CIK_CACHE_DAYS) -> dict[str, str]:
    """Ticker -> 10-digit zero-padded CIK map from SEC's official ticker table (cached weekly)."""
    now = datetime.now(timezone.utc)
    if cache_path is not None and Path(cache_path).exists():
        try:
            cached = json.loads(Path(cache_path).read_text(encoding="utf-8"))
            at = datetime.fromisoformat(cached.get("at", ""))
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            if (now - at).days <= max_age_days and isinstance(cached.get("map"), dict):
                return cached["map"]
        except (OSError, ValueError):
            pass
    if get is None:
        contact = sec_contact()
        if "@" not in contact:
            return {}
        raw = _fetch_bytes(TICKERS_URL, contact)
    else:
        raw = get(TICKERS_URL)
    data = json.loads(raw.decode("utf-8", "replace")) if isinstance(raw, (bytes, bytearray)) else raw
    mapping: dict[str, str] = {}
    values = data.values() if isinstance(data, dict) else data
    for row in values:
        t = str((row or {}).get("ticker") or "").upper().strip().replace(".", "-")
        cik = (row or {}).get("cik_str")
        if t and cik is not None:
            try:
                mapping[t] = f"{int(cik):010d}"
            except (TypeError, ValueError):
                continue
    if cache_path is not None and mapping:
        try:
            Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
            Path(cache_path).write_text(
                json.dumps({"at": now.isoformat(timespec="minutes"), "map": mapping}),
                encoding="utf-8",
            )
        except OSError:
            pass
    return mapping


def _as_date(text: str) -> date | None:
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def parse_submissions(
    ticker: str,
    cik: str,
    payload: dict,
    today: date | None = None,
) -> tuple[list[dict], list[dict]]:
    """Pure parser for `data.sec.gov/submissions/CIK{cik}.json`.

    Returns `(material_8ks, recent_form4_refs)`:
      * `material_8ks`: 8-K / 8-K/A filings within `LOOKBACK_8K_DAYS` carrying
        at least one item code in `MATERIAL_8K_ITEMS`.
      * `recent_form4_refs`: Form 4 filings within `LOOKBACK_FORM4_DAYS` with
        accession number and primary document name (for open-market verification).
    """
    today = today or datetime.now(timezone.utc).date()
    cut_8k = today - timedelta(days=LOOKBACK_8K_DAYS)
    cut_f4 = today - timedelta(days=LOOKBACK_FORM4_DAYS)
    recent = ((payload or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    accs = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    items_col = recent.get("items") or []

    cik_int = str(int(cik)) if str(cik).isdigit() else str(cik).lstrip("0")
    out_8k: list[dict] = []
    out_f4: list[dict] = []

    for i, form in enumerate(forms):
        f = str(form or "").upper().strip()
        filed = _as_date(dates[i] if i < len(dates) else "")
        if filed is None:
            continue
        acc = str(accs[i] if i < len(accs) else "").strip()
        doc = str(docs[i] if i < len(docs) else "").strip()
        acc_nodash = acc.replace("-", "")
        raw_doc = doc.split("/")[-1] if "/" in doc else doc

        if f in ("8-K", "8-K/A") and filed >= cut_8k:
            raw_items = items_col[i] if i < len(items_col) else []
            if isinstance(raw_items, str):
                raw_items = [x.strip() for x in raw_items.split(",") if x.strip()]
            matched = [code for code in raw_items if code in MATERIAL_8K_ITEMS]
            if not matched:
                continue
            labels = [MATERIAL_8K_ITEMS[c] for c in matched]
            setup = "guidance" if "2.02" in matched else "filing"
            url = ARCHIVE_URL.format(cik_int=cik_int, acc_nodash=acc_nodash, doc=raw_doc) if acc_nodash and raw_doc else ""
            out_8k.append({
                "ticker": ticker.upper(),
                "form": f,
                "filed": filed.isoformat(),
                "items": matched,
                "labels": labels,
                "setup": setup,
                "url": url,
                "accession": acc,
            })
        elif f in ("4", "4/A") and filed >= cut_f4 and acc_nodash and raw_doc.lower().endswith(".xml"):
            out_f4.append({
                "ticker": ticker.upper(),
                "filed": filed.isoformat(),
                "accession": acc,
                "url": ARCHIVE_URL.format(cik_int=cik_int, acc_nodash=acc_nodash, doc=raw_doc),
            })

    return out_8k, out_f4


def parse_form4_xml(xml_text: str, ticker: str = "", filed: str = "") -> list[dict]:
    """Pure parser for a Form 4 XML document -> open-market purchases (`code == 'P'`, acquired `'A'`)."""
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    def txt(node, path: str) -> str:
        el = node.find(path)
        return (el.text or "").strip() if el is not None and el.text else ""

    owner = txt(root, ".//reportingOwner/reportingOwnerId/rptOwnerName")
    title = txt(root, ".//reportingOwner/reportingOwnerRelationship/officerTitle").upper()
    is_dir = txt(root, ".//reportingOwner/reportingOwnerRelationship/isDirector").lower() in ("1", "true")
    sym = (txt(root, ".//issuer/issuerTradingSymbol") or ticker).upper().strip().replace(".", "-")

    buys = []
    for tx in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        code = txt(tx, ".//transactionCoding/transactionCode").upper()
        acq = txt(tx, ".//transactionAmounts/transactionAcquiredDisposedCode/value").upper() or "A"
        if code != "P" or acq != "A":
            continue
        try:
            shares = float(txt(tx, ".//transactionAmounts/transactionShares/value") or 0)
            price = float(txt(tx, ".//transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        if shares <= 0 or price <= 0:
            continue
        buys.append({
            "ticker": sym,
            "filed": filed or txt(tx, ".//transactionDate/value"),
            "owner": owner or "unknown",
            "title": title or ("DIRECTOR" if is_dir else "INSIDER"),
            "chief": any(c in title for c in CHIEFS),
            "shares": shares,
            "price": price,
            "value": round(shares * price, 2),
        })
    return buys


def detect_insider_clusters(purchases: list[dict], min_insiders: int = MIN_CLUSTER_INSIDERS) -> list[dict]:
    """Group verified open-market purchases by ticker -> clusters (2+ distinct insiders) or notable CEO/CFO buys."""
    by_ticker: dict[str, list[dict]] = {}
    for p in purchases or []:
        t = str(p.get("ticker") or "").upper()
        if t:
            by_ticker.setdefault(t, []).append(p)
    out = []
    for t, rows in by_ticker.items():
        owners = sorted({str(r.get("owner") or "").strip() for r in rows if r.get("owner")})
        total = round(sum(float(r.get("value") or 0) for r in rows), 2)
        has_chief = any(bool(r.get("chief")) for r in rows)
        if len(owners) >= min_insiders or (has_chief and total >= 50_000):
            latest = max(str(r.get("filed") or "") for r in rows)
            out.append({
                "ticker": t,
                "insiders": len(owners),
                "owners": owners[:5],
                "total_value": total,
                "has_chief": has_chief,
                "latest_filed": latest,
                "cluster": len(owners) >= min_insiders,
                "setup": "insider",
            })
    return sorted(out, key=lambda r: (not r["cluster"], -r["insiders"], -r["total_value"]))


def packet(
    tickers: list[str],
    state_dir: Path | None = None,
    *,
    contact: str | None = None,
    get=None,
    today: date | None = None,
    pause: float = 0.15,
) -> dict:
    """Build the `filings` packet for `StockSage Brief.json` and `StockSage Dossier.md`.

    When `STOCKSAGE_SEC_CONTACT` is unset (and no test `get` is injected), returns
    `status: "needs_contact"` cleanly without making any network request.
    """
    today = today or datetime.now(timezone.utc).date()
    as_of = datetime.now(timezone.utc).isoformat(timespec="minutes")
    who = (contact if contact is not None else sec_contact()).strip()
    if get is None and "@" not in who:
        return {
            "as_of": as_of,
            "status": "needs_contact",
            "filings": [],
            "insider_clusters": [],
            "watched": 0,
            "how": ("SEC EDGAR requires a contact email in STOCKSAGE_SEC_CONTACT (.env). "
                    "Set it with `.\\start.bat keys` to unlock live 8-K and Form 4 insider cluster scans."),
        }

    fetcher = get or (lambda url: _fetch_bytes(url, who))
    cache_root = Path(state_dir) / "sec_cache" if state_dir is not None else None
    ciks_path = Path(state_dir) / "sec_ciks.json" if state_dir is not None else None
    ciks = cik_map(ciks_path, get=fetcher)
    if not ciks:
        return {
            "as_of": as_of,
            "status": "error",
            "filings": [],
            "insider_clusters": [],
            "watched": 0,
            "how": "Could not load SEC company_tickers.json; no filing signal this run.",
        }

    unique = list(dict.fromkeys(str(t).upper().strip() for t in tickers if t))[:MAX_TICKERS]
    all_8ks: list[dict] = []
    f4_refs: list[dict] = []
    checked, errors = 0, 0
    now = datetime.now(timezone.utc)

    for t in unique:
        cik = ciks.get(t)
        if not cik:
            continue
        payload = None
        sub_cache = cache_root / f"{cik}.json" if cache_root is not None else None
        if sub_cache is not None and sub_cache.exists():
            try:
                age = (now - datetime.fromtimestamp(sub_cache.stat().st_mtime, timezone.utc)).total_seconds()
                if age < SUB_CACHE_HOURS * 3600:
                    payload = json.loads(sub_cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = None
        if payload is None:
            try:
                raw = fetcher(SUBMISSIONS_URL.format(cik=cik))
                payload = json.loads(raw.decode("utf-8", "replace")) if isinstance(raw, (bytes, bytearray)) else raw
                if sub_cache is not None:
                    try:
                        sub_cache.parent.mkdir(parents=True, exist_ok=True)
                        sub_cache.write_text(json.dumps(payload), encoding="utf-8")
                    except OSError:
                        pass
                if pause > 0 and get is None:
                    time.sleep(pause)
            except Exception as exc:
                errors += 1
                log.debug("EDGAR submissions failed for %s: %s", t, exc)
                continue
        checked += 1
        k8s, refs = parse_submissions(t, cik, payload, today=today)
        all_8ks.extend(k8s)
        if len(refs) >= 2:
            f4_refs.extend(refs[:6])

    purchases: list[dict] = []
    for ref in f4_refs[:MAX_FORM4_FETCHES]:
        try:
            raw = fetcher(ref["url"])
            text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            purchases.extend(parse_form4_xml(text, ticker=ref["ticker"], filed=ref["filed"]))
            if pause > 0 and get is None:
                time.sleep(pause)
        except Exception as exc:
            log.debug("Form 4 XML failed for %s: %s", ref.get("ticker"), exc)

    clusters = detect_insider_clusters(purchases)
    all_8ks.sort(key=lambda r: (r["filed"], r["ticker"]), reverse=True)
    status = "error" if checked == 0 and errors > 0 else "ok"
    return {
        "as_of": as_of,
        "status": status,
        "watched": checked,
        "errors": errors,
        "filings": all_8ks[:20],
        "insider_clusters": clusters[:10],
        "how": ("Material SEC 8-K filings (last 5 business days) and verified Form 4 open-market purchase clusters "
                "(last 30 days) for held and candidate stocks. Context for `filing`, `guidance`, and `insider` IDEA lines."),
    }

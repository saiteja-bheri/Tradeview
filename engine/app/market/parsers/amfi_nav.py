"""AMFI India NAVAll.txt, NAV portal HTML parser, and 90-day chunked historical parser.

Mapped directly from AMFI's NAV Download page (`https://www.amfiindia.com/net-asset-value/nav-download`):
  * Latest NAV text endpoints:
      - Complete NAV Report:      https://portal.amfiindia.com/spages/NAVAll.txt
      - Open Ended NAV Report:    https://portal.amfiindia.com/spages/NAVOpen.txt
      - Close Ended NAV Report:   https://portal.amfiindia.com/spages/NAVClose.txt
      - Interval Fund NAV Report: https://portal.amfiindia.com/spages/NAVInterval.txt
  * Historical NAV report endpoint (max 90 days per request):
      https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx?mf=<mfId>&tp=<type>&frmdt=<DD-Mon-YYYY>&todt=<DD-Mon-YYYY>
  * Embedded Next.js RSC AMC catalog (84 fund houses with `mfId` and `mfName`).
"""
from __future__ import annotations

import json
import re
import urllib.parse
from datetime import date, datetime, timedelta
from typing import Any

AMFI_PAGE_URL = "https://www.amfiindia.com/net-asset-value/nav-download"
AMFI_HISTORY_URL = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx"
AMFI_MAX_WINDOW_DAYS = 90

AMFI_NAV_URLS: dict[str, str] = {
    "navall": "https://portal.amfiindia.com/spages/NAVAll.txt",
    "navopen": "https://portal.amfiindia.com/spages/NAVOpen.txt",
    "navclose": "https://portal.amfiindia.com/spages/NAVClose.txt",
    "navinterval": "https://portal.amfiindia.com/spages/NAVInterval.txt",
}

# Scheme type filter codes accepted by DownloadNAVHistoryReport_Po.aspx (`tp`)
AMFI_SCHEME_TYPES: dict[str, str] = {
    "1": "Open Ended Schemes",
    "2": "Close Ended Schemes",
    "3": "Interval Fund Schemes",
}

AMFI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.amfiindia.com/",
    "Accept": "text/plain,text/html,*/*",
}

# Complete 84-AMC registry extracted from AMFI's nav-download HTML Next.js payload.
AMFI_DEFAULT_AMCS: list[dict[str, str]] = [
    {"mfId": "62", "mfName": "360 ONE Mutual Fund"},
    {"mfId": "85", "mfName": "Abakkus Mutual Fund"},
    {"mfId": "39", "mfName": "ABN  AMRO Mutual Fund"},
    {"mfId": "3", "mfName": "Aditya Birla Sun Life Mutual Fund"},
    {"mfId": "50", "mfName": "AEGON Mutual Fund"},
    {"mfId": "1", "mfName": "Alliance Capital Mutual Fund"},
    {"mfId": "86", "mfName": "AlphaGrep Mutual Fund"},
    {"mfId": "80", "mfName": "Angel One Mutual Fund"},
    {"mfId": "87", "mfName": "ASK MUTUAL FUND"},
    {"mfId": "53", "mfName": "Axis Mutual Fund"},
    {"mfId": "75", "mfName": "Bajaj Finserv Mutual Fund"},
    {"mfId": "48", "mfName": "Bandhan Mutual Fund"},
    {"mfId": "46", "mfName": "Bank of India Mutual Fund"},
    {"mfId": "4", "mfName": "Baroda BNP Paribas Mutual Fund"},
    {"mfId": "36", "mfName": "Benchmark Mutual Fund"},
    {"mfId": "59", "mfName": "BNP Paribas Mutual Fund"},
    {"mfId": "32", "mfName": "Canara Robeco Mutual Fund"},
    {"mfId": "81", "mfName": "Capitalmind Mutual Fund"},
    {"mfId": "91", "mfName": "Carnelian Mutual Fund"},
    {"mfId": "84", "mfName": "Choice Mutual Fund"},
    {"mfId": "60", "mfName": "Daiwa Mutual Fund"},
    {"mfId": "31", "mfName": "DBS Chola Mutual Fund"},
    {"mfId": "38", "mfName": "Deutsche Mutual Fund"},
    {"mfId": "6", "mfName": "DSP Mutual Fund"},
    {"mfId": "47", "mfName": "Edelweiss Mutual Fund"},
    {"mfId": "40", "mfName": "Fidelity Mutual Fund"},
    {"mfId": "51", "mfName": "Fortis Mutual Fund"},
    {"mfId": "27", "mfName": "Franklin Templeton Mutual Fund"},
    {"mfId": "8", "mfName": "GIC Mutual Fund"},
    {"mfId": "49", "mfName": "Goldman Sachs Mutual Fund"},
    {"mfId": "63", "mfName": "Groww Mutual Fund"},
    {"mfId": "9", "mfName": "HDFC Mutual Fund"},
    {"mfId": "76", "mfName": "Helios Mutual Fund"},
    {"mfId": "37", "mfName": "HSBC Mutual Fund"},
    {"mfId": "20", "mfName": "ICICI Prudential Mutual Fund"},
    {"mfId": "57", "mfName": "IDBI Mutual Fund"},
    {"mfId": "11", "mfName": "IL&F S Mutual Fund"},
    {"mfId": "65", "mfName": "IL&FS Mutual Fund (IDF)"},
    {"mfId": "14", "mfName": "ING Mutual Fund"},
    {"mfId": "42", "mfName": "Invesco Mutual Fund"},
    {"mfId": "70", "mfName": "ITI Mutual Fund"},
    {"mfId": "82", "mfName": "Jio BlackRock Mutual Fund"},
    {"mfId": "16", "mfName": "JM Financial Mutual Fund"},
    {"mfId": "43", "mfName": "JPMorgan Mutual Fund"},
    {"mfId": "17", "mfName": "Kotak Mahindra Mutual Fund"},
    {"mfId": "56", "mfName": "L&T Mutual Fund"},
    {"mfId": "88", "mfName": "Lakshya Mutual Fund"},
    {"mfId": "18", "mfName": "LIC Mutual Fund"},
    {"mfId": "69", "mfName": "Mahindra Manulife Mutual Fund"},
    {"mfId": "92", "mfName": "Marcellus Mutual Fund"},
    {"mfId": "45", "mfName": "Mirae Asset Mutual Fund"},
    {"mfId": "89", "mfName": "Monarch Mutual Fund"},
    {"mfId": "19", "mfName": "Morgan Stanley Mutual Fund"},
    {"mfId": "55", "mfName": "Motilal Oswal Mutual Fund"},
    {"mfId": "54", "mfName": "Navi Mutual Fund"},
    {"mfId": "93", "mfName": "NEO MUTUAL FUND"},
    {"mfId": "21", "mfName": "Nippon India Mutual Fund"},
    {"mfId": "73", "mfName": "NJ Mutual Fund"},
    {"mfId": "90", "mfName": "Nuvama Mutual Fund"},
    {"mfId": "78", "mfName": "Old Bridge Mutual Fund"},
    {"mfId": "58", "mfName": "PGIM India Mutual Fund"},
    {"mfId": "44", "mfName": "PineBridge Mutual Fund"},
    {"mfId": "34", "mfName": "PNB Mutual Fund"},
    {"mfId": "64", "mfName": "PPFAS Mutual Fund"},
    {"mfId": "10", "mfName": "Principal Mutual Fund"},
    {"mfId": "13", "mfName": "quant Mutual Fund"},
    {"mfId": "41", "mfName": "Quantum Mutual Fund"},
    {"mfId": "74", "mfName": "Samco Mutual Fund"},
    {"mfId": "22", "mfName": "SBI Mutual Fund"},
    {"mfId": "52", "mfName": "Shinsei Mutual Fund"},
    {"mfId": "67", "mfName": "Shriram Mutual Fund"},
    {"mfId": "2", "mfName": "Standard Chartered Mutual Fund"},
    {"mfId": "24", "mfName": "SUN F&C Mutual Fund"},
    {"mfId": "33", "mfName": "Sundaram Mutual Fund"},
    {"mfId": "25", "mfName": "Tata Mutual Fund"},
    {"mfId": "26", "mfName": "Taurus Mutual Fund"},
    {"mfId": "72", "mfName": "Trust Mutual Fund"},
    {"mfId": "79", "mfName": "Unifi Mutual Fund"},
    {"mfId": "61", "mfName": "Union Mutual Fund"},
    {"mfId": "28", "mfName": "UTI Mutual Fund"},
    {"mfId": "83", "mfName": "The Wealth Company Mutual Fund"},
    {"mfId": "71", "mfName": "WhiteOak Capital Mutual Fund"},
    {"mfId": "77", "mfName": "Zerodha CASE Mutual Fund"},
    {"mfId": "29", "mfName": "Zurich India Mutual Fund"},
]


# ---------------------------------------------------------------- HTML parser

_AMFI_TXT_LINK_RE = re.compile(
    r'href="(https?://(?:portal|www)\.amfiindia\.com/spages/(NAV[A-Za-z0-9_]+\.txt))"',
    re.I,
)
_AMFI_MF_PAIR_RE = re.compile(
    r'\\?"mfId\\?"\s*:\s*\\?"(\d+)\\?"\s*,\s*\\?"mfName\\?"\s*:\s*\\?"([^"\\]+(?:\\u[0-9a-fA-F]{4}[^"\\]*)*)\\?"'
)
_AMFI_MAX_DAYS_RE = re.compile(r"maximum period of\s+(\d+)\s+days", re.I)


def parse_amfi_html(html: str) -> dict[str, Any]:
    """Parses AMFI's Next.js `/net-asset-value/nav-download` HTML page.

    Extracts:
      * `report_links`: map of report key (`navall`, `navopen`, `navclose`, `navinterval`) -> URL
      * `amcs`: list of `{"mfId": str, "mfName": str}` extracted from `self.__next_f` payload
      * `max_window_days`: max historical range per request (default 90)
    """
    report_links: dict[str, str] = {}
    for url, filename in _AMFI_TXT_LINK_RE.findall(html or ""):
        key = filename.lower().removesuffix(".txt")
        report_links[key] = url

    amcs: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for mf_id, raw_name in _AMFI_MF_PAIR_RE.findall(html or ""):
        if mf_id in seen_ids:
            continue
        seen_ids.add(mf_id)
        try:
            name = json.loads(f'"{raw_name}"')
        except ValueError:
            name = raw_name.replace(r"\u0026", "&")
        amcs.append({"mfId": mf_id, "mfName": name.strip()})

    max_days = AMFI_MAX_WINDOW_DAYS
    m_days = _AMFI_MAX_DAYS_RE.search(html or "")
    if m_days:
        try:
            max_days = int(m_days.group(1))
        except ValueError:
            pass

    return {
        "report_links": report_links or dict(AMFI_NAV_URLS),
        "amcs": amcs or list(AMFI_DEFAULT_AMCS),
        "max_window_days": max_days,
    }


def split_date_windows(
    start_date: date,
    end_date: date,
    max_days: int = AMFI_MAX_WINDOW_DAYS,
) -> list[tuple[date, date]]:
    """Splits `[start_date, end_date]` into inclusive windows of at most `max_days`
    (respecting AMFI's 90-day cap per historical request), newest window first."""
    if start_date > end_date:
        return []
    step = max(1, min(max_days, AMFI_MAX_WINDOW_DAYS) - 1)
    windows: list[tuple[date, date]] = []
    cur_end = end_date
    while cur_end >= start_date:
        cur_start = max(start_date, cur_end - timedelta(days=step))
        windows.append((cur_start, cur_end))
        cur_end = cur_start - timedelta(days=1)
    return windows


def build_history_url(
    mf_id: str,
    start_date: date,
    end_date: date,
    scheme_type: str | None = None,
) -> str:
    """Builds AMFI's `DownloadNAVHistoryReport_Po.aspx` URL for one AMC & window."""
    params: dict[str, str] = {
        "mf": str(mf_id).strip(),
        "frmdt": start_date.strftime("%d-%b-%Y"),
        "todt": end_date.strftime("%d-%b-%Y"),
    }
    if scheme_type:
        params["tp"] = str(scheme_type).strip()
    return f"{AMFI_HISTORY_URL}?{urllib.parse.urlencode(params)}"


# ---------------------------------------------------------------- NAV text parser

_SCHEME_HEADER_RE = re.compile(r"^(Open Ended Schemes|Close Ended Schemes|Interval Fund Schemes)\s*\((.+)\)\s*$", re.I)


def _clean_isin(raw: str) -> str:
    s = (raw or "").strip().upper()
    if not s or s in ("-", "N.A.", "NA", "N/A", "NULL"):
        return ""
    return s


def _parse_float(raw: str) -> float | None:
    s = (raw or "").strip().replace(",", "")
    if not s or s in ("-", "N.A.", "NA", "N/A", "NULL"):
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return v if v > 0 else None


def _parse_nav_date(raw: str) -> date | None:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _detect_columns(header_parts: list[str]) -> dict[str, int]:
    """Maps semicolon header labels to column indexes for both 6-col NAVAll.txt
    and 8-col DownloadNAVHistoryReport_Po.aspx exports."""
    idx: dict[str, int] = {}
    for i, raw in enumerate(header_parts):
        k = re.sub(r"[^a-z0-9]+", "", raw.lower())
        if "schemecode" in k:
            idx["scheme_code"] = i
        elif "schemename" in k:
            idx["scheme_name"] = i
        elif "reinvestment" in k:
            idx["isin_reinv"] = i
        elif "isin" in k:
            idx.setdefault("isin_growth", i)
        elif "netassetvalue" in k or k == "nav":
            idx["nav"] = i
        elif "repurchase" in k:
            idx["repurchase_price"] = i
        elif "saleprice" in k:
            idx["sale_price"] = i
        elif "date" in k:
            idx["date"] = i
    return idx


def parse_nav_text(
    raw_text: str | bytes,
    *,
    source: str = "navall",
    mf_id: str = "",
) -> dict[str, Any]:
    """Parses AMFI semicolon-delimited NAV text (`NAVAll.txt` or historical export)
    into normalized JSON records matching `AmfiNavRow` + `AmfiScheme`.

    Returns:
      {
        "source": str,
        "rows_parsed": int,
        "rows_skipped": int,
        "schemes_seen": int,
        "min_date": "YYYY-MM-DD" | None,
        "max_date": "YYYY-MM-DD" | None,
        "records": [ { ... } ],
      }
    """
    text = raw_text.decode("utf-8-sig", errors="replace") if isinstance(raw_text, bytes) else raw_text
    head = text[:512].lstrip().lower()
    if head.startswith(("<!doctype html", "<html")):
        raise ValueError("Received an HTML page instead of an AMFI NAV text report")

    col_idx: dict[str, int] = {}
    current_type = ""
    current_category = ""
    current_fund_house = ""

    records: list[dict[str, Any]] = []
    schemes_seen: set[str] = set()
    skipped = 0
    min_d: date | None = None
    max_d: date | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        if ";" not in line:
            # Section header: either scheme type/category or AMC (Fund House) name
            m = _SCHEME_HEADER_RE.match(line)
            if m:
                current_type = m.group(1).strip()
                current_category = m.group(2).strip()
            elif "(" in line and line.endswith(")") and "scheme" in line.lower():
                head_part, _, rest = line.partition("(")
                current_type = head_part.strip()
                current_category = rest.rstrip(")").strip()
            else:
                current_fund_house = line
            continue

        parts = [p.strip() for p in line.split(";")]
        # Detect header line
        if parts[0].lower().replace(" ", "") == "schemecode":
            col_idx = _detect_columns(parts)
            continue

        if not parts[0].isdigit():
            skipped += 1
            continue

        # Fallback column layout if header line wasn't present
        if not col_idx:
            if len(parts) >= 8:
                col_idx = {
                    "scheme_code": 0, "scheme_name": 1, "isin_growth": 2, "isin_reinv": 3,
                    "nav": 4, "repurchase_price": 5, "sale_price": 6, "date": 7,
                }
            else:
                col_idx = {
                    "scheme_code": 0, "isin_growth": 1, "isin_reinv": 2,
                    "scheme_name": 3, "nav": 4, "date": 5,
                }

        def _col(name: str) -> str:
            pos = col_idx.get(name)
            return parts[pos] if pos is not None and pos < len(parts) else ""

        code = _col("scheme_code")
        nav = _parse_float(_col("nav"))
        nav_dt = _parse_nav_date(_col("date"))
        if not code or nav is None or nav_dt is None:
            skipped += 1
            continue

        schemes_seen.add(code)
        if min_d is None or nav_dt < min_d:
            min_d = nav_dt
        if max_d is None or nav_dt > max_d:
            max_d = nav_dt

        records.append({
            "scheme_code": code,
            "scheme_name": _col("scheme_name"),
            "isin_growth": _clean_isin(_col("isin_growth")),
            "isin_reinv": _clean_isin(_col("isin_reinv")),
            "nav": nav,
            "repurchase_price": _parse_float(_col("repurchase_price")),
            "sale_price": _parse_float(_col("sale_price")),
            "nav_date": nav_dt,
            "fund_house": current_fund_house,
            "mf_id": mf_id,
            "scheme_type": current_type,
            "scheme_category": current_category,
            "source": source,
        })

    return {
        "source": source,
        "rows_parsed": len(records),
        "rows_skipped": skipped,
        "schemes_seen": len(schemes_seen),
        "min_date": min_d.isoformat() if min_d else None,
        "max_date": max_d.isoformat() if max_d else None,
        "records": records,
    }

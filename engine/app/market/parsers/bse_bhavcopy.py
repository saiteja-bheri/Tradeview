"""BSE Bhavcopy URL resolver, HTML link extractor, and multi-format CSV/ZIP parser.

Covers all 10 BSE Bhavcopy segments:
  1. equity                 (Equity — UDiFF CM + legacy EQ_ISINCODE / EQ CSV ZIP)
  2. derivatives            (Derivatives — UDiFF FO + legacy F&O ZIP)
  3. debt_clean_price       (Debt Clean Price)
  4. currency_derivatives   (Currency Derivatives / IRD — UDiFF CD + legacy BFX)
  5. debt                   (Debt — DEBTBHAVCOPY + UDiFF Debt)
  6. slb                    (SLB — Securities Lending & Borrowing)
  7. slb_new                (SLB NEW — UDiFF / New SLB format)
  8. commodity_derivatives  (Commodity Derivatives — UDiFF CO + legacy BCX)
  9. egr                    (EGR — Electronic Gold Receipts)
 10. index_summary          (Index Summary File)

Every row is normalized into a uniform JSON-serializable schema matching
`BseBhavcopyRow`, with all unmapped segment-specific fields retained in `extra`.
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date, datetime
from typing import Any

BSE_BASE = "https://www.bseindia.com/download/BhavCopy"
BSE_DATA_BASE = "https://www.bseindia.com/bsedata"
UDIFF_CUTOFF = date(2024, 7, 8)

BSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.bseindia.com/",
    "Accept": "text/csv,application/zip,application/octet-stream,*/*",
}

BSE_SEGMENTS: dict[str, dict[str, str]] = {
    "equity": {"label": "Equity", "udiff_code": "CM", "folder": "Equity"},
    "derivatives": {"label": "Derivatives", "udiff_code": "FO", "folder": "Derivatives"},
    "debt_clean_price": {"label": "Debt Clean Price", "udiff_code": "DEBT_CLEAN", "folder": "Debt"},
    "currency_derivatives": {"label": "Currency Derivatives/IRD", "udiff_code": "CD", "folder": "Currency"},
    "debt": {"label": "Debt", "udiff_code": "DEBT", "folder": "Debt"},
    "slb": {"label": "SLB", "udiff_code": "SLB", "folder": "SLB"},
    "slb_new": {"label": "SLB NEW", "udiff_code": "SLB_NEW", "folder": "SLB"},
    "commodity_derivatives": {"label": "Commodity Derivatives", "udiff_code": "CO", "folder": "Commodity"},
    "egr": {"label": "EGR", "udiff_code": "EGR", "folder": "EGR"},
    "index_summary": {"label": "Index Summary File", "udiff_code": "INDEX", "folder": "Index"},
}

BSE_SEGMENT_IDS: tuple[str, ...] = tuple(BSE_SEGMENTS.keys())


def candidate_urls(segment: str, trade_date: date) -> list[str]:
    """Ordered candidate BSE Bhavcopy download URLs for `(segment, trade_date)`.

    Returns UDiFF URLs first for dates >= 2024-07-08 and legacy URLs first for
    earlier dates, while keeping fallback URLs so historical transitions never miss.
    """
    if segment not in BSE_SEGMENTS:
        raise ValueError(f"Unknown BSE segment: {segment}")

    ymd = trade_date.strftime("%Y%m%d")
    dmy2 = trade_date.strftime("%d%m%y")
    dmy4 = trade_date.strftime("%d%m%Y")
    dd_mm_yy = trade_date.strftime("%d-%m-%y")
    is_udiff = trade_date >= UDIFF_CUTOFF

    if segment == "equity":
        udiff = [
            f"{BSE_BASE}/Equity/BhavCopy_BSE_CM_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/Equity/BhavCopy_BSE_CM_0_0_0_{ymd}_F_0000.CSV.ZIP",
        ]
        legacy = [
            f"{BSE_BASE}/Equity/EQ_ISINCODE_{dmy2}.zip",
            f"{BSE_BASE}/Equity/EQ{dmy2}_CSV.ZIP",
            f"{BSE_BASE}/Equity/EQ{dmy2}.ZIP",
        ]
        return udiff + legacy if is_udiff else legacy + udiff

    if segment == "derivatives":
        udiff = [
            f"{BSE_BASE}/Derivative/BhavCopy_BSE_FO_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/Derivative/MS_{ymd}-01.csv",
            f"{BSE_BASE}/Derivative/BhavCopy_BSE_FO_0_0_0_{ymd}_F_0000.CSV.ZIP",
            f"{BSE_BASE}/Derivatives/BhavCopy_BSE_FO_0_0_0_{ymd}_F_0000.CSV",
        ]
        legacy = [
            f"{BSE_BASE}/Derivative/bhavcopy{dd_mm_yy}.zip",
            f"{BSE_BASE}/Derivatives/bhavcopy{dd_mm_yy}.zip",
        ]
        return udiff + legacy if is_udiff else legacy + udiff

    if segment == "debt_clean_price":
        return [
            f"{BSE_BASE}/DebtClean/DB{dmy2}_C_CSV_CSV.zip",
            f"{BSE_BASE}/DebtClean/DB{dmy2}_C_CSV.zip",
            f"{BSE_BASE}/Debt/DEBT_CLEAN_PRICE_{dmy4}.zip",
            f"{BSE_BASE}/Debt/DebtCleanPrice_{dmy2}.zip",
        ]

    if segment == "currency_derivatives":
        udiff = [
            f"{BSE_DATA_BASE}/CIML_bhavcopy/BhavCopy_BSE_CD_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_DATA_BASE}/CIML_bhavcopy/BFX_MS2_{ymd}.csv",
            f"{BSE_BASE}/Currency/BhavCopy_BSE_CD_0_0_0_{ymd}_F_0000.CSV",
        ]
        legacy = [
            f"{BSE_DATA_BASE}/CIML_bhavcopy/BFX_MS2_{ymd}.csv",
            f"{BSE_BASE}/Currency/BFX_DP{dmy2}.zip",
            f"{BSE_BASE}/Currency/BFX_DP{dmy2}.ZIP",
        ]
        return udiff + legacy if is_udiff else legacy + udiff

    if segment == "debt":
        return [
            f"{BSE_BASE}/Debt/DEBTBHAVCOPY{dmy4}.zip",
            f"{BSE_BASE}/Debt/DEBTBHAVCOPY{dmy2}.zip",
            f"{BSE_BASE}/Debt/BhavCopy_BSE_DEBT_0_0_0_{ymd}_F_0000.CSV",
        ]

    if segment == "slb":
        return [
            f"{BSE_BASE}/SLB/SQ{dmy2}_CSV.ZIP",
            f"{BSE_BASE}/SLB/SQ{dmy2}_CSV.zip",
            f"{BSE_BASE}/SLB/BSESLB_{dmy2}.zip",
            f"{BSE_BASE}/SLB/SLB_{dmy2}.zip",
        ]

    if segment == "slb_new":
        return [
            f"{BSE_DATA_BASE}/SLBNEWBhavCopy/BSESLB_BhavCopy_{ymd}.csv",
            f"{BSE_BASE}/SLB/BhavCopy_BSE_SLB_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/SLB/SLBNEW_{dmy2}.zip",
            f"{BSE_BASE}/SLB/SLB_NEW_{dmy2}.zip",
        ]

    if segment == "commodity_derivatives":
        udiff = [
            f"{BSE_BASE}/Commodity/Csv/BhavCopy_BSE_CO_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/Commodity/Csv/BhavCopy_BSE_CO_0_0_0_{ymd}_F_0000.CSV.ZIP",
            f"{BSE_BASE}/Commodity/BhavCopy_BSE_CO_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_DATA_BASE}/CIML_bhavcopy/BhavCopy_BSE_CO_0_0_0_{ymd}_F_0000.CSV",
        ]
        legacy = [
            f"{BSE_BASE}/Commodity/Csv/BhavCopy_BSE_CO_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/Commodity/BCX_DP{dmy2}.zip",
            f"{BSE_BASE}/Commodity/BCX_DP{dmy2}.ZIP",
        ]
        return udiff + legacy if is_udiff else legacy + udiff

    if segment == "egr":
        return [
            f"{BSE_BASE}/EGR/BhavCopy_BSE_EG_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/EGR/BhavCopy_BSE_EG_0_0_0_{ymd}_F_0000.CSV.ZIP",
            f"{BSE_BASE}/EGR/BhavCopy_BSE_EGR_0_0_0_{ymd}_F_0000.CSV",
            f"{BSE_BASE}/EGR/EGR_{dmy2}.zip",
        ]

    # index_summary
    return [
        f"{BSE_DATA_BASE}/Index_Bhavcopy/INDEXSummary_{dmy4}.csv",
        f"{BSE_BASE}/Index/INDEXSummary_{dmy4}.csv",
        f"{BSE_BASE}/Index/INDEX_SUMMARY_{dmy2}.CSV",
        f"{BSE_BASE}/Index/INDEX_SUMMARY_{dmy4}.zip",
    ]


# ---------------------------------------------------------------- HTML link discovery

_HREF_RE = re.compile(r'href\s*=\s*["\']([^"\']+)["\']', re.I)
_YMD_RE = re.compile(r"(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")
_DMY4_RE = re.compile(r"(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(20\d{2})")
_DMY2_RE = re.compile(r"(0[1-9]|[12]\d|3[01])(0[1-9]|1[0-2])(\d{2})")


def _guess_segment_from_url(url: str) -> str:
    low = url.lower()
    if "clean" in low and "debt" in low:
        return "debt_clean_price"
    if "debt" in low or "wdm" in low:
        return "debt"
    if "slb" in low and ("new" in low or "bhavcopy_bse_slb" in low):
        return "slb_new"
    if "slb" in low:
        return "slb"
    if "egr" in low:
        return "egr"
    if "index" in low:
        return "index_summary"
    if "commodity" in low or "bse_co" in low or "bcx" in low:
        return "commodity_derivatives"
    if "currency" in low or "bse_cd" in low or "bfx" in low or "ird" in low:
        return "currency_derivatives"
    if "derivative" in low or "bse_fo" in low:
        return "derivatives"
    return "equity"


def _extract_date_from_text(text: str) -> date | None:
    m = _YMD_RE.search(text)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    m = _DMY4_RE.search(text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    m = _DMY2_RE.search(text)
    if m:
        yr = int(m.group(3))
        yr = 2000 + yr if yr < 80 else 1900 + yr
        try:
            return date(yr, int(m.group(2)), int(m.group(1)))
        except ValueError:
            pass
    return None


def parse_bse_html(html: str) -> dict[str, Any]:
    """Inspects BSE portal HTML (static or rendered) and extracts any Bhavcopy
    download links plus SPA API host hints."""
    links: list[dict[str, Any]] = []
    seen: set[str] = set()
    for href in _HREF_RE.findall(html or ""):
        clean = href.strip()
        low = clean.lower()
        if not any(tok in low for tok in ("bhavcopy", "debtbhavcopy", "eq_isincode", "index_summary", "bseslb")):
            if not (low.endswith((".csv", ".zip")) and "download" in low):
                continue
        if clean.startswith("/"):
            clean = f"https://www.bseindia.com{clean}"
        if clean in seen:
            continue
        seen.add(clean)
        dt = _extract_date_from_text(clean)
        links.append({
            "url": clean,
            "segment": _guess_segment_from_url(clean),
            "trade_date": dt.isoformat() if dt else None,
        })
    is_spa_shell = "<app-root>" in (html or "").lower() and not links
    return {
        "links": links,
        "segments": list(BSE_SEGMENT_IDS),
        "is_spa_shell": is_spa_shell,
        "api_host": "https://api.bseindia.com",
    }


# Mapping from BSE JSON API segment response (`flag=1&segment=...&date=YYYYMMDD`)
# filetypes/datasets to full download URL prefixes.
_BSE_API_PREFIX: dict[str, str] = {
    "EQ": f"{BSE_BASE}/Equity/",
    "EQD": f"{BSE_BASE}/Derivative/",
    "CUR": f"{BSE_DATA_BASE}/CIML_bhavcopy/",
    "COM": f"{BSE_BASE}/Commodity/Csv/",
    "EGR": f"{BSE_BASE}/EGR/",
}
_BSE_SEG_PREFIX: dict[str, str] = {
    "equity": f"{BSE_BASE}/Equity/",
    "derivatives": f"{BSE_BASE}/Derivative/",
    "currency_derivatives": f"{BSE_DATA_BASE}/CIML_bhavcopy/",
    "debt": f"{BSE_BASE}/Debt/",
    "debt_clean_price": f"{BSE_BASE}/DebtClean/",
    "slb": f"{BSE_BASE}/SLB/",
    "slb_new": f"{BSE_DATA_BASE}/SLBNEWBhavCopy/",
    "commodity_derivatives": f"{BSE_BASE}/Commodity/Csv/",
    "egr": f"{BSE_BASE}/EGR/",
    "index_summary": f"{BSE_DATA_BASE}/Index_Bhavcopy/",
}
_BSE_SEG_FILETYPE: dict[str, str] = {
    "equity": "EQ",
    "derivatives": "EQD",
    "currency_derivatives": "CUR",
    "commodity_derivatives": "COM",
    "egr": "EGR",
}


def parse_bse_api_response(segment: str, payload: dict[str, Any]) -> list[str]:
    """Resolves download URLs from BSE's Bhavcopy JSON API response (`dsedcudiff`,
    `dssearch`, `dssearch1`, `dsIndexSum`)."""
    urls: list[str] = []
    want_ft = _BSE_SEG_FILETYPE.get(segment)
    for row in payload.get("dsedcudiff") or []:
        ft = str(row.get("Filetype") or "").upper()
        fname = str(row.get("filename") or "").strip()
        if fname and (not want_ft or ft == want_ft):
            prefix = _BSE_API_PREFIX.get(ft, _BSE_SEG_PREFIX.get(segment, f"{BSE_BASE}/"))
            urls.append(f"{prefix}{fname}")
    for key, col in (("dssearch", "FilePath"), ("dssearch1", "BhavCopyFileName"), ("dsIndexSum", "filename")):
        for row in payload.get(key) or []:
            fname = str(row.get(col) or "").strip()
            if fname:
                prefix = _BSE_SEG_PREFIX.get(segment, f"{BSE_BASE}/")
                url = fname if fname.startswith("http") else f"{prefix}{fname}"
                if url not in urls:
                    urls.append(url)
    return urls


# ---------------------------------------------------------------- CSV / ZIP parsing & JSON mapping

def _norm_key(col: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (col or "").strip().lower())


def _parse_float(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "NA", "N.A.", "N/A", "null", "None"):
        return None
    try:
        out = float(s)
    except ValueError:
        return None
    return out


def _parse_int(val: Any) -> int | None:
    f = _parse_float(val)
    return int(round(f)) if f is not None else None


def _parse_date(val: Any) -> date | None:
    s = str(val or "").strip()
    if not s:
        return None
    first_tok = s.split()[0]
    for candidate in (s, first_tok):
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%Y%m%d", "%d %b %Y"):
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


# Normalized header aliases -> canonical JSON field name
_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "trade_date": ("traddt", "bizdt", "tradingdate", "date", "tradedate", "tdate", "dt", "dttm", "busdt", "pricedate"),
    "scrip_code": (
        "fininstrmid", "sccode", "scripcode", "securitycode", "seccode", "indexcode",
        "indxcd", "slbcode", "contractcode", "instrmid", "scripid",
    ),
    "symbol": (
        "tckrsymb", "symbol", "ticker", "scname", "scripname", "underlying", "undrlygsymb",
        "indexname", "indxnm", "index", "indices", "securityid", "secid", "contract",
    ),
    "isin": ("isin", "isincode", "isincd"),
    "name": (
        "fininstrmnm", "scname", "scripname", "securityname", "issuername", "indexname",
        "indxnm", "contractdesc", "seriesdesc", "companyname",
    ),
    "series": ("sctysrs", "scgroup", "group", "series", "seriescode", "sctype", "sgmt"),
    "instrument_type": ("fininstrmtp", "instrument", "insttype", "sctype", "producttype"),
    "open": ("opnpric", "open", "openprice", "indexopen", "openrate"),
    "high": ("hghpric", "high", "highprice", "indexhigh", "highrate"),
    "low": ("lwpric", "low", "lowprice", "indexlow", "lowrate"),
    "close": (
        "clspric", "close", "closeprice", "indexclose", "cleanprice", "closingprice",
        "closerate", "ltp", "clse",
    ),
    "last": ("lastpric", "last", "lastprice", "lastrate", "weightedavgprice", "wap"),
    "prev_close": ("prvsclsgpric", "prevclose", "previousclose", "prevclosingprice", "previndexclose", "prvclose"),
    "settlement_price": ("sttlmpri", "sttlmpric", "settlementprice", "settleprice", "dirtyprice"),
    "volume": (
        "ttltradgvol", "noofshrs", "volume", "tradedqty", "qty", "totaltradedqty",
        "contracts", "noofcontracts", "sharestraded",
    ),
    "turnover": (
        "ttltrfval", "netturnov", "turnover", "totaltradedvalue", "value", "turnoverinlacs",
        "turnoverrs", "valinlakh",
    ),
    "num_trades": ("ttlnboftxsexctd", "notrades", "numtrades", "totaltrades", "trades"),
    "open_interest": ("opnintrst", "openint", "openinterest", "oi"),
    "expiry_date": ("xprydt", "expirydt", "expirydate", "maturitydate", "expiry"),
    "strike_price": ("strkpric", "strikepr", "strikeprice", "strike"),
    "option_type": ("optntp", "optiontyp", "optiontype", "opttype"),
}


def _extract_csv_texts(raw: bytes) -> list[tuple[str, str]]:
    """Returns `[(member_name, text), ...]` from raw CSV bytes or a ZIP archive."""
    if not raw:
        return []
    if raw[:4] == b"PK\x03\x04":
        out: list[tuple[str, str]] = []
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for name in zf.namelist():
                low = name.lower()
                if low.endswith((".csv", ".txt")) and not name.startswith("__MACOSX"):
                    data = zf.read(name)
                    out.append((name, data.decode("utf-8-sig", errors="replace")))
        return out
    return [("", raw.decode("utf-8-sig", errors="replace"))]


def _build_record_key(segment: str, row: dict[str, Any], index: int) -> str:
    scrip = row.get("scrip_code") or ""
    sym = row.get("symbol") or ""
    isin = row.get("isin") or ""
    exp = row.get("expiry_date") or ""
    strike = row.get("strike_price")
    opt = row.get("option_type") or ""
    series = row.get("series") or ""

    if segment in ("derivatives", "currency_derivatives", "commodity_derivatives"):
        base = scrip or sym or f"ROW{index}"
        if exp or strike is not None or opt:
            strike_s = f"{strike:g}" if strike is not None else ""
            return f"{base}|{exp}|{strike_s}|{opt}".strip("|")
        return base

    if segment == "index_summary":
        return (scrip or sym or row.get("name") or f"IDX{index}").upper()

    if segment in ("debt", "debt_clean_price"):
        return scrip or isin or sym or f"DEBT{index}"

    if segment in ("slb", "slb_new"):
        base = scrip or sym or isin or f"SLB{index}"
        return f"{base}|{series}" if series else base

    return scrip or isin or sym or f"REC{index}"


def parse_bhavcopy_bytes(
    segment: str,
    raw: bytes,
    default_date: date,
    source_file: str = "",
) -> dict[str, Any]:
    """Parses a BSE Bhavcopy CSV or ZIP payload into normalized JSON records.

    Returns:
      {
        "segment": str,
        "trade_date": "YYYY-MM-DD",
        "source_file": str,
        "columns": [...],
        "rows_parsed": int,
        "rows_skipped": int,
        "records": [ { ... matching BseBhavcopyRow ... } ],
      }
    """
    if segment not in BSE_SEGMENTS:
        raise ValueError(f"Unknown BSE segment: {segment}")

    # Refuse HTML error pages masquerading as HTTP 200
    head = raw[:512].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<head")):
        raise ValueError("Received an HTML page instead of a BSE Bhavcopy CSV/ZIP")

    members = _extract_csv_texts(raw)
    if not members:
        raise ValueError("Archive contained no CSV/TXT data")

    records: list[dict[str, Any]] = []
    skipped = 0
    seen_columns: list[str] = []

    for member_name, text in members:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if not lines:
            continue
        # Detect delimiter (comma vs pipe vs semicolon)
        first_line = lines[0]
        delimiter = ","
        if first_line.count("|") > first_line.count(","):
            delimiter = "|"
        elif first_line.count(";") > first_line.count(","):
            delimiter = ";"

        reader = csv.DictReader(lines, delimiter=delimiter)
        if not reader.fieldnames:
            continue

        orig_cols = [c.strip() for c in reader.fieldnames if c is not None]
        if not seen_columns:
            seen_columns = orig_cols
        norm_to_orig: dict[str, str] = {_norm_key(c): c for c in reader.fieldnames if c is not None}

        # Map canonical fields to actual column names present in this file
        col_map: dict[str, str] = {}
        mapped_orig_cols: set[str] = set()
        for canonical, aliases in _FIELD_ALIASES.items():
            for alias in aliases:
                if alias in norm_to_orig:
                    orig = norm_to_orig[alias]
                    col_map[canonical] = orig
                    mapped_orig_cols.add(orig)
                    break

        src_label = f"{source_file}#{member_name}" if (source_file and member_name) else (source_file or member_name)

        for idx, raw_row in enumerate(reader, start=1):
            if not raw_row:
                skipped += 1
                continue

            def _get(field: str) -> str:
                col = col_map.get(field)
                return str(raw_row.get(col) or "").strip() if col else ""

            row_date = _parse_date(_get("trade_date")) or default_date
            scrip_code = _get("scrip_code")
            symbol = _get("symbol").upper()
            isin = _get("isin").upper()
            name = _get("name") or symbol
            series = _get("series").upper()
            inst_type = _get("instrument_type").upper()

            if not (scrip_code or symbol or isin or name):
                skipped += 1
                continue

            open_p = _parse_float(_get("open"))
            high_p = _parse_float(_get("high"))
            low_p = _parse_float(_get("low"))
            close_p = _parse_float(_get("close"))
            last_p = _parse_float(_get("last"))
            prev_p = _parse_float(_get("prev_close"))
            settle_p = _parse_float(_get("settlement_price"))
            vol = _parse_float(_get("volume"))
            turn = _parse_float(_get("turnover"))
            trades = _parse_int(_get("num_trades"))
            oi = _parse_float(_get("open_interest"))
            exp = _get("expiry_date")
            strike = _parse_float(_get("strike_price"))
            opt = _get("option_type").upper()

            # Preserve every extra segment-specific column verbatim
            extra: dict[str, Any] = {}
            for k, v in raw_row.items():
                if k is None or k in mapped_orig_cols:
                    continue
                sv = str(v or "").strip()
                if sv != "":
                    extra[k.strip()] = sv

            rec: dict[str, Any] = {
                "segment": segment,
                "trade_date": row_date,
                "scrip_code": scrip_code,
                "symbol": symbol,
                "isin": isin,
                "name": name,
                "series": series,
                "instrument_type": inst_type,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p if close_p is not None else last_p,
                "last": last_p,
                "prev_close": prev_p,
                "settlement_price": settle_p,
                "volume": vol,
                "turnover": turn,
                "num_trades": trades,
                "open_interest": oi,
                "expiry_date": exp,
                "strike_price": strike,
                "option_type": opt,
                "source_file": src_label,
                "extra": extra,
            }
            rec["record_key"] = _build_record_key(segment, rec, idx)
            records.append(rec)

    return {
        "segment": segment,
        "trade_date": default_date.isoformat(),
        "source_file": source_file,
        "columns": seen_columns,
        "rows_parsed": len(records),
        "rows_skipped": skipped,
        "records": records,
    }

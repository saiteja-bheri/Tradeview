"""Indian mutual funds by AMFI scheme code (symbol MF:<code>).

NAVs are AMFI's official daily NAVs, served with full history by the free
mfapi.in service (https://api.mfapi.in/mf/<code>). NAV is the price: a fund
unit has no separate adjusted close, and growth plans pay no dividends, so
returns come straight from the NAV series. IDCW (dividend) plans should have
their payouts entered as corporate actions."""
from __future__ import annotations

import json
import urllib.parse
from datetime import date, datetime

import pandas as pd

from app.brokers import http

API = "https://api.mfapi.in/mf"


def code_of(symbol: str) -> str:
    return symbol.partition(":")[2]


def _get(url: str) -> object:
    return json.loads(http.get_bytes(url, {"Accept": "application/json"}, timeout=30))


def scheme(code: str) -> dict:
    """{meta, data:[{date: 'dd-mm-yyyy', nav: '12.3400'}, ...]} newest first."""
    body = _get(f"{API}/{code}")
    if not isinstance(body, dict) or not body.get("data"):
        raise ValueError(f"No NAV history for scheme {code}")
    return body


def fetch(symbol: str, start: date) -> pd.DataFrame:
    """Same shape as the Yahoo fetcher: close, adj_close, dividend, split.
    Uses mfapi.in first and stitches/falls back to the local AMFI SQL archive
    for any missing dates or when mfapi.in is offline/unavailable."""
    from app.market import archive_reader

    code = code_of(symbol)
    primary = pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])
    primary_exc: Exception | None = None
    try:
        body = scheme(code)
        rows = []
        for point in body["data"]:
            try:
                d = datetime.strptime(point["date"], "%d-%m-%Y").date()
                nav = float(point["nav"])
            except (KeyError, ValueError, TypeError):
                continue
            if d >= start and nav > 0:
                rows.append((d, nav))
        if rows:
            primary = pd.DataFrame(rows, columns=["date", "close"]).drop_duplicates("date").set_index("date").sort_index()
            primary["adj_close"] = primary["close"]
            primary["dividend"] = 0.0
            primary["split"] = 0.0
            primary.attrs["source"] = "mfapi"
    except Exception as exc:
        primary_exc = exc

    sm = archive_reader.get_default_archive_sessionmaker()
    if sm is not None:
        with sm() as arch:
            backup = archive_reader.amfi_nav_frame(arch, code, start=start)
        if not backup.empty:
            if primary.empty:
                return backup
            missing = backup.index.difference(primary.index)
            if not missing.empty:
                merged = pd.concat([primary, backup.loc[missing]]).sort_index()
                merged.attrs["source"] = "mfapi+amfi_archive"
                return merged

    if not primary.empty:
        return primary
    if primary_exc is not None:
        raise primary_exc
    return primary


def info(symbol: str) -> dict:
    code = code_of(symbol)
    try:
        meta = scheme(code).get("meta") or {}
        return {"name": meta.get("scheme_name") or "", "isin": meta.get("isin_growth") or "",
                "category": meta.get("scheme_category") or "", "house": meta.get("fund_house") or ""}
    except Exception:
        from app.market import archive_reader

        sm = archive_reader.get_default_archive_sessionmaker()
        if sm is not None:
            with sm() as arch:
                found = archive_reader.amfi_scheme_info(arch, code)
            if found:
                return {"name": found["name"], "isin": found["isin"],
                        "category": found["category"], "house": found["fund_house"]}
        raise


def search(query: str, limit: int = 8) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    try:
        rows = _get(f"{API}/search?{urllib.parse.urlencode({'q': query})}")
        for row in rows if isinstance(rows, list) else []:
            code = str(row.get("schemeCode") or "")
            if code.isdigit():
                sym = f"MF:{code}"
                seen.add(sym)
                out.append({"symbol": sym, "name": str(row.get("schemeName") or ""),
                            "exchange": "MF", "held": False, "asset_class": "mutual_fund"})
            if len(out) >= limit:
                return out
    except Exception:
        pass

    from app.market import archive_reader

    sm = archive_reader.get_default_archive_sessionmaker()
    if sm is not None and len(out) < limit:
        with sm() as arch:
            for item in archive_reader.search_amfi_schemes(arch, query, limit=limit):
                if item["symbol"] not in seen:
                    seen.add(item["symbol"])
                    out.append(item)
                if len(out) >= limit:
                    break
    return out

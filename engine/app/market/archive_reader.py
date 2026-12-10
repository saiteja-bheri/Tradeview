"""Read-only queries over the separate `market_archive.sqlite3` database.

Used for:
  * automatic backup fallback when Yahoo Finance or mfapi.in fail;
  * instant offline search across archived AMFI schemes and BSE scrips;
  * backtesting exports and multi-symbol MF NAV vs. equity comparison charts.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.market_archive import (
    AmfiAmc,
    AmfiNavRow,
    AmfiScheme,
    BseBhavcopyRow,
    BseInstrument,
    IngestCalendar,
    IngestRun,
)
from app.market.parsers.bse_bhavcopy import BSE_SEGMENTS

# Process-wide default archive sessionmaker, set by create_app() so fallback
# helpers in history.py / mutual_funds.py can reach the archive cleanly.
_DEFAULT_ARCHIVE_SM: sessionmaker | None = None


def set_default_archive_sessionmaker(sm: sessionmaker | None) -> None:
    global _DEFAULT_ARCHIVE_SM
    _DEFAULT_ARCHIVE_SM = sm


def get_default_archive_sessionmaker() -> sessionmaker | None:
    return _DEFAULT_ARCHIVE_SM


# ---------------------------------------------------------------- AMFI queries

def amfi_nav_frame(archive_session: Session, scheme_code: str, start: date | None = None) -> pd.DataFrame:
    """Returns archived NAV history shaped like Yahoo/mfapi: indexed by date with
    columns `close`, `adj_close`, `dividend`, `split`."""
    code = str(scheme_code).strip()
    if code.upper().startswith("MF:"):
        code = code.partition(":")[2]
    stmt = select(AmfiNavRow.nav_date, AmfiNavRow.nav).where(AmfiNavRow.scheme_code == code)
    if start is not None:
        stmt = stmt.where(AmfiNavRow.nav_date >= start)
    rows = archive_session.execute(stmt.order_by(AmfiNavRow.nav_date)).all()
    if not rows:
        return pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])
    frame = pd.DataFrame(rows, columns=["date", "close"]).drop_duplicates("date").set_index("date").sort_index()
    frame["adj_close"] = frame["close"]
    frame["dividend"] = 0.0
    frame["split"] = 0.0
    frame.attrs["currency"] = "INR"
    frame.attrs["source"] = "amfi_archive"
    return frame


def amfi_nav_bars(
    archive_session: Session,
    scheme_code: str,
    start: date | None = None,
    end: date | None = None,
) -> list[dict[str, Any]]:
    code = str(scheme_code).strip()
    if code.upper().startswith("MF:"):
        code = code.partition(":")[2]
    stmt = select(AmfiNavRow).where(AmfiNavRow.scheme_code == code)
    if start is not None:
        stmt = stmt.where(AmfiNavRow.nav_date >= start)
    if end is not None:
        stmt = stmt.where(AmfiNavRow.nav_date <= end)
    rows = archive_session.scalars(stmt.order_by(AmfiNavRow.nav_date)).all()
    return [
        {
            "date": r.nav_date.isoformat(),
            "close": float(r.nav),
            "adj_close": float(r.nav),
            "repurchase_price": r.repurchase_price,
            "sale_price": r.sale_price,
            "source": r.source,
        }
        for r in rows
    ]


def amfi_scheme_info(archive_session: Session, scheme_code: str) -> dict[str, Any] | None:
    code = str(scheme_code).strip()
    if code.upper().startswith("MF:"):
        code = code.partition(":")[2]
    row = archive_session.get(AmfiScheme, code)
    if row is None:
        return None
    nav_count = archive_session.scalar(
        select(func.count()).where(AmfiNavRow.scheme_code == code)
    ) or 0
    return {
        "symbol": f"MF:{row.scheme_code}",
        "scheme_code": row.scheme_code,
        "name": row.scheme_name,
        "fund_house": row.fund_house,
        "mf_id": row.mf_id,
        "scheme_type": row.scheme_type,
        "category": row.scheme_category,
        "isin": row.isin_growth or row.isin_reinv,
        "isin_growth": row.isin_growth,
        "isin_reinv": row.isin_reinv,
        "first_nav_date": row.first_nav_date.isoformat() if row.first_nav_date else None,
        "last_nav_date": row.last_nav_date.isoformat() if row.last_nav_date else None,
        "latest_nav": row.latest_nav,
        "archived_bars": int(nav_count),
    }


def search_amfi_schemes(archive_session: Session, query: str, limit: int = 8) -> list[dict[str, Any]]:
    q = " ".join((query or "").split())
    if not q:
        return []
    like = f"%{q.replace('%', '').replace('_', '')}%"
    stmt = (
        select(AmfiScheme)
        .where(
            or_(
                AmfiScheme.scheme_code.ilike(like),
                AmfiScheme.scheme_name.ilike(like),
                AmfiScheme.fund_house.ilike(like),
                AmfiScheme.isin_growth.ilike(like),
                AmfiScheme.isin_reinv.ilike(like),
            )
        )
        .order_by(AmfiScheme.last_nav_date.desc().nullslast(), AmfiScheme.scheme_name)
        .limit(limit)
    )
    rows = archive_session.scalars(stmt).all()
    return [
        {
            "symbol": f"MF:{r.scheme_code}",
            "name": r.scheme_name,
            "exchange": "AMFI",
            "held": False,
            "asset_class": "mutual_fund",
            "fund_house": r.fund_house,
            "category": r.scheme_category,
            "latest_nav": r.latest_nav,
        }
        for r in rows
    ]


# ---------------------------------------------------------------- BSE queries

def _resolve_bse_filter(symbol: str, isin: str = "", scrip_code: str = ""):
    """Builds a SQLAlchemy filter locating a symbol in `bse_bhavcopy` (`equity` segment)."""
    sym_u = symbol.strip().upper()
    base = sym_u.rpartition(".")[0] if "." in sym_u else sym_u
    clauses = []
    if scrip_code:
        clauses.append(BseBhavcopyRow.scrip_code == scrip_code.strip())
    if isin:
        clauses.append(BseBhavcopyRow.isin == isin.strip().upper())
    if base.isdigit():
        clauses.append(BseBhavcopyRow.scrip_code == base)
    elif base:
        clauses.append(BseBhavcopyRow.symbol == base)
    return or_(*clauses) if clauses else None


def bse_equity_bars(
    archive_session: Session,
    symbol: str,
    *,
    isin: str = "",
    scrip_code: str = "",
    segment: str = "equity",
    start: date | None = None,
    end: date | None = None,
) -> list[dict[str, Any]]:
    cond = _resolve_bse_filter(symbol, isin=isin, scrip_code=scrip_code)
    if cond is None:
        return []
    stmt = select(BseBhavcopyRow).where(BseBhavcopyRow.segment == segment, cond)
    if start is not None:
        stmt = stmt.where(BseBhavcopyRow.trade_date >= start)
    if end is not None:
        stmt = stmt.where(BseBhavcopyRow.trade_date <= end)
    rows = archive_session.scalars(stmt.order_by(BseBhavcopyRow.trade_date)).all()

    # Deduplicate by trade_date if multiple matches existed (prefer exact scrip_code / isin)
    by_date: dict[date, BseBhavcopyRow] = {}
    for r in rows:
        if r.close is None or r.close <= 0:
            continue
        by_date[r.trade_date] = r

    return [
        {
            "date": d.isoformat(),
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": float(r.close),
            "adj_close": float(r.close),
            "prev_close": r.prev_close,
            "volume": r.volume,
            "turnover": r.turnover,
            "num_trades": r.num_trades,
            "source": f"bse_{segment}",
        }
        for d, r in sorted(by_date.items())
    ]


def bse_equity_frame(
    archive_session: Session,
    symbol: str,
    *,
    isin: str = "",
    scrip_code: str = "",
    start: date | None = None,
) -> pd.DataFrame:
    bars = bse_equity_bars(archive_session, symbol, isin=isin, scrip_code=scrip_code, start=start)
    if not bars:
        return pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])
    rows = [(date.fromisoformat(b["date"]), b["close"]) for b in bars]
    frame = pd.DataFrame(rows, columns=["date", "close"]).drop_duplicates("date").set_index("date").sort_index()
    frame["adj_close"] = frame["close"]
    frame["dividend"] = 0.0
    frame["split"] = 0.0
    frame.attrs["currency"] = "INR"
    frame.attrs["source"] = "bse_archive"
    return frame


def bse_instrument_info(
    archive_session: Session,
    symbol: str,
    *,
    isin: str = "",
    scrip_code: str = "",
    segment: str = "equity",
) -> dict[str, Any] | None:
    sym_u = symbol.strip().upper()
    base = sym_u.rpartition(".")[0] if "." in sym_u else sym_u
    clauses = []
    if scrip_code:
        clauses.append(BseInstrument.scrip_code == scrip_code.strip())
    if isin:
        clauses.append(BseInstrument.isin == isin.strip().upper())
    if base.isdigit():
        clauses.append(BseInstrument.scrip_code == base)
    elif base:
        clauses.append(BseInstrument.symbol == base)
    if not clauses:
        return None
    inst = archive_session.scalars(
        select(BseInstrument).where(BseInstrument.segment == segment, or_(*clauses)).limit(1)
    ).first()
    if inst is None:
        return None
    count = archive_session.scalar(
        select(func.count()).where(
            BseBhavcopyRow.segment == segment,
            BseBhavcopyRow.scrip_code == inst.scrip_code,
        )
    ) or 0
    return {
        "segment": inst.segment,
        "scrip_code": inst.scrip_code,
        "symbol": f"{inst.symbol or inst.scrip_code}.BO",
        "ticker": inst.symbol,
        "isin": inst.isin,
        "name": inst.name,
        "group_code": inst.group_code,
        "instrument_type": inst.instrument_type,
        "first_seen": inst.first_seen.isoformat() if inst.first_seen else None,
        "last_seen": inst.last_seen.isoformat() if inst.last_seen else None,
        "archived_bars": int(count),
    }


def search_bse_instruments(
    archive_session: Session,
    query: str,
    *,
    segment: str = "equity",
    limit: int = 8,
) -> list[dict[str, Any]]:
    q = " ".join((query or "").split())
    if not q:
        return []
    like = f"%{q.replace('%', '').replace('_', '')}%"
    stmt = (
        select(BseInstrument)
        .where(
            BseInstrument.segment == segment,
            or_(
                BseInstrument.symbol.ilike(like),
                BseInstrument.scrip_code.ilike(like),
                BseInstrument.name.ilike(like),
                BseInstrument.isin.ilike(like),
            ),
        )
        .order_by(BseInstrument.last_seen.desc().nullslast(), BseInstrument.symbol)
        .limit(limit)
    )
    rows = archive_session.scalars(stmt).all()
    out = []
    for r in rows:
        sym = f"{r.symbol or r.scrip_code}.BO"
        out.append({
            "symbol": sym,
            "name": r.name or r.symbol or r.scrip_code,
            "exchange": "BSE",
            "held": False,
            "asset_class": "equity",
            "scrip_code": r.scrip_code,
            "isin": r.isin,
        })
    return out


# ---------------------------------------------------------------- status & coverage

def archive_status(archive_session: Session, db_path: str = "") -> dict[str, Any]:
    """Coverage summary for Settings -> Data -> Market Data Archive."""
    bse_rows = archive_session.execute(
        select(
            BseBhavcopyRow.segment,
            func.count(),
            func.count(func.distinct(BseBhavcopyRow.trade_date)),
            func.min(BseBhavcopyRow.trade_date),
            func.max(BseBhavcopyRow.trade_date),
        ).group_by(BseBhavcopyRow.segment)
    ).all()
    zero_rows_by_seg = dict(
        archive_session.execute(
            select(IngestCalendar.segment, func.count())
            .where(IngestCalendar.source == "bse", IngestCalendar.status == "zero_rows")
            .group_by(IngestCalendar.segment)
        ).all()
    )
    bse_by_seg = {
        seg: {
            "segment": seg,
            "label": BSE_SEGMENTS.get(seg, {}).get("label", seg),
            "rows": int(cnt),
            "dates": int(ndates),
            "zero_trade_days": int(zero_rows_by_seg.get(seg, 0)),
            "first_date": lo.isoformat() if lo else None,
            "last_date": hi.isoformat() if hi else None,
        }
        for seg, cnt, ndates, lo, hi in bse_rows
    }
    segments_list = [
        bse_by_seg.get(
            seg,
            {
                "segment": seg,
                "label": meta["label"],
                "rows": 0,
                "dates": 0,
                "zero_trade_days": int(zero_rows_by_seg.get(seg, 0)),
                "first_date": None,
                "last_date": None,
            },
        )
        for seg, meta in BSE_SEGMENTS.items()
    ]

    bse_total_rows = sum(s["rows"] for s in segments_list)
    bse_instruments_count = archive_session.scalar(select(func.count()).select_from(BseInstrument)) or 0

    amfi_nav_count, amfi_first, amfi_last = archive_session.execute(
        select(func.count(), func.min(AmfiNavRow.nav_date), func.max(AmfiNavRow.nav_date))
    ).one()
    amfi_scheme_count = archive_session.scalar(select(func.count()).select_from(AmfiScheme)) or 0
    amfi_amc_count = archive_session.scalar(select(func.count()).select_from(AmfiAmc)) or 0

    type_rows = archive_session.execute(
        select(
            AmfiScheme.scheme_type,
            func.count(func.distinct(AmfiScheme.scheme_code)),
            func.count(AmfiNavRow.nav_date),
            func.min(AmfiNavRow.nav_date),
            func.max(AmfiNavRow.nav_date),
        )
        .outerjoin(AmfiNavRow, AmfiNavRow.scheme_code == AmfiScheme.scheme_code)
        .group_by(AmfiScheme.scheme_type)
        .order_by(func.count(func.distinct(AmfiScheme.scheme_code)).desc())
    ).all()
    amfi_by_type = [
        {
            "scheme_type": (st or "Other / Unclassified"),
            "schemes": int(scnt),
            "nav_rows": int(ncnt),
            "first_date": lo.isoformat() if lo else None,
            "last_date": hi.isoformat() if hi else None,
        }
        for st, scnt, ncnt, lo, hi in type_rows
    ]

    cat_rows = archive_session.execute(
        select(
            AmfiScheme.scheme_category,
            func.count(func.distinct(AmfiScheme.scheme_code)),
            func.count(AmfiNavRow.nav_date),
            func.max(AmfiNavRow.nav_date),
        )
        .outerjoin(AmfiNavRow, AmfiNavRow.scheme_code == AmfiScheme.scheme_code)
        .where(AmfiScheme.scheme_category != "")
        .group_by(AmfiScheme.scheme_category)
        .order_by(func.count(func.distinct(AmfiScheme.scheme_code)).desc())
        .limit(12)
    ).all()
    amfi_top_categories = [
        {
            "category": cat,
            "schemes": int(scnt),
            "nav_rows": int(ncnt),
            "last_date": hi.isoformat() if hi else None,
        }
        for cat, scnt, ncnt, hi in cat_rows
    ]

    amc_rows = archive_session.execute(
        select(
            AmfiScheme.fund_house,
            func.count(func.distinct(AmfiScheme.scheme_code)),
            func.count(AmfiNavRow.nav_date),
            func.max(AmfiNavRow.nav_date),
        )
        .outerjoin(AmfiNavRow, AmfiNavRow.scheme_code == AmfiScheme.scheme_code)
        .where(AmfiScheme.fund_house != "")
        .group_by(AmfiScheme.fund_house)
        .order_by(AmfiScheme.fund_house)
    ).all()
    amfi_by_amc = [
        {
            "fund_house": fh,
            "schemes": int(scnt),
            "nav_rows": int(ncnt),
            "last_date": hi.isoformat() if hi else None,
        }
        for fh, scnt, ncnt, hi in amc_rows
    ]

    runs = archive_session.scalars(select(IngestRun).order_by(IngestRun.id.desc()).limit(10)).all()
    recent_runs = [
        {
            "id": r.id,
            "kind": r.kind,
            "sources": json.loads(r.sources_json or "[]"),
            "start_date": r.start_date.isoformat() if r.start_date else None,
            "end_date": r.end_date.isoformat() if r.end_date else None,
            "status": r.status,
            "items_total": r.items_total,
            "items_done": r.items_done,
            "rows_inserted": r.rows_inserted,
            "errors": json.loads(r.errors_json or "[]")[-10:],
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        }
        for r in runs
    ]

    cal_errors = archive_session.scalar(
        select(func.count()).where(IngestCalendar.status == "error")
    ) or 0

    size_bytes = 0
    if db_path:
        try:
            p = Path(db_path)
            if p.exists():
                size_bytes = p.stat().st_size
        except OSError:
            pass

    return {
        "database": db_path,
        "size_bytes": size_bytes,
        "bse": {
            "total_rows": int(bse_total_rows),
            "instruments": int(bse_instruments_count),
            "segments": segments_list,
        },
        "amfi": {
            "total_nav_rows": int(amfi_nav_count or 0),
            "schemes": int(amfi_scheme_count),
            "amcs": int(amfi_amc_count),
            "first_date": amfi_first.isoformat() if amfi_first else None,
            "last_date": amfi_last.isoformat() if amfi_last else None,
            "by_type": amfi_by_type,
            "top_categories": amfi_top_categories,
            "by_amc": amfi_by_amc,
        },
        "calendar_errors": int(cal_errors),
        "recent_runs": recent_runs,
    }


def list_amfi_schemes(
    archive_session: Session,
    *,
    query: str = "",
    fund_house: str = "",
    scheme_type: str = "",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Paginated, filterable list of archived AMFI schemes with their latest NAV & bar count."""
    base = select(AmfiScheme)
    q = " ".join((query or "").split())
    if q:
        like = f"%{q.replace('%', '').replace('_', '')}%"
        base = base.where(
            or_(
                AmfiScheme.scheme_code.ilike(like),
                AmfiScheme.scheme_name.ilike(like),
                AmfiScheme.fund_house.ilike(like),
                AmfiScheme.scheme_category.ilike(like),
                AmfiScheme.isin_growth.ilike(like),
                AmfiScheme.isin_reinv.ilike(like),
            )
        )
    if fund_house:
        base = base.where(AmfiScheme.fund_house == fund_house)
    if scheme_type:
        base = base.where(AmfiScheme.scheme_type == scheme_type)

    total = archive_session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = archive_session.scalars(
        base.order_by(AmfiScheme.last_nav_date.desc().nullslast(), AmfiScheme.scheme_name)
        .offset(max(offset, 0))
        .limit(max(1, min(limit, 200)))
    ).all()

    codes = [r.scheme_code for r in rows]
    counts: dict[str, int] = {}
    if codes:
        for sc, cnt in archive_session.execute(
            select(AmfiNavRow.scheme_code, func.count())
            .where(AmfiNavRow.scheme_code.in_(codes))
            .group_by(AmfiNavRow.scheme_code)
        ).all():
            counts[sc] = int(cnt)

    return {
        "total": int(total),
        "items": [
            {
                "symbol": f"MF:{r.scheme_code}",
                "scheme_code": r.scheme_code,
                "name": r.scheme_name,
                "fund_house": r.fund_house,
                "scheme_type": r.scheme_type,
                "category": r.scheme_category,
                "isin": r.isin_growth or r.isin_reinv,
                "first_nav_date": r.first_nav_date.isoformat() if r.first_nav_date else None,
                "last_nav_date": r.last_nav_date.isoformat() if r.last_nav_date else None,
                "latest_nav": r.latest_nav,
                "archived_bars": counts.get(r.scheme_code, 0),
            }
            for r in rows
        ],
    }

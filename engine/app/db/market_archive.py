"""Separate historical market-data archive database (market_archive.sqlite3).

Kept strictly independent from `ledger.sqlite3` so:
  * bulk BSE Bhavcopy (all 10 segments) and AMFI NAV history never bloat the
    personal trade ledger;
  * `POST /api/reset` wipes only the user's ledger and never destroys archived
    market history;
  * all writes are non-destructive and idempotent (`INSERT OR IGNORE` /
    `ON CONFLICT DO NOTHING` for historical time-series rows) so backdated
    records are preserved permanently for backup, fallback, and backtesting.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Iterable

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    event,
    inspect,
    text,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ArchiveBase(DeclarativeBase):
    pass


class BseInstrument(ArchiveBase):
    """Master registry of BSE scrips/contracts/indices discovered from Bhavcopy files."""

    __tablename__ = "bse_instruments"

    segment: Mapped[str] = mapped_column(String(32), primary_key=True)
    scrip_code: Mapped[str] = mapped_column(String(64), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), default="", index=True)
    isin: Mapped[str] = mapped_column(String(24), default="", index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    group_code: Mapped[str] = mapped_column(String(16), default="")
    instrument_type: Mapped[str] = mapped_column(String(32), default="")
    first_seen: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_seen: Mapped[date | None] = mapped_column(Date, nullable=True)


class BseBhavcopyRow(ArchiveBase):
    """Daily BSE Bhavcopy record across all 10 segments.

    Composite PK `(segment, record_key, trade_date)` ensures strict deduplication
    without ever overwriting historical records. Any extra segment-specific
    columns are preserved verbatim in `extra_json`.
    """

    __tablename__ = "bse_bhavcopy"
    __table_args__ = (
        Index("ix_bse_bhav_isin_date", "isin", "trade_date"),
        Index("ix_bse_bhav_sym_date", "symbol", "trade_date"),
        Index("ix_bse_bhav_seg_date", "segment", "trade_date"),
    )

    segment: Mapped[str] = mapped_column(String(32), primary_key=True)
    record_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)

    scrip_code: Mapped[str] = mapped_column(String(64), default="", index=True)
    symbol: Mapped[str] = mapped_column(String(64), default="", index=True)
    isin: Mapped[str] = mapped_column(String(24), default="", index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    series: Mapped[str] = mapped_column(String(32), default="")

    open: Mapped[float | None] = mapped_column(Float, nullable=True)
    high: Mapped[float | None] = mapped_column(Float, nullable=True)
    low: Mapped[float | None] = mapped_column(Float, nullable=True)
    close: Mapped[float | None] = mapped_column(Float, nullable=True)
    last: Mapped[float | None] = mapped_column(Float, nullable=True)
    prev_close: Mapped[float | None] = mapped_column(Float, nullable=True)
    settlement_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    turnover: Mapped[float | None] = mapped_column(Float, nullable=True)
    num_trades: Mapped[int | None] = mapped_column(Integer, nullable=True)
    open_interest: Mapped[float | None] = mapped_column(Float, nullable=True)

    expiry_date: Mapped[str] = mapped_column(String(32), default="")
    strike_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    option_type: Mapped[str] = mapped_column(String(8), default="")

    source_file: Mapped[str] = mapped_column(String(256), default="")
    extra_json: Mapped[str] = mapped_column(Text, default="{}")


class AmfiAmc(ArchiveBase):
    """AMFI Mutual Fund house registry (mfId + mfName from AMFI portal)."""

    __tablename__ = "amfi_amcs"

    mf_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    mf_name: Mapped[str] = mapped_column(String(200), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AmfiScheme(ArchiveBase):
    """AMFI Mutual Fund scheme master parsed from NAVAll.txt & historical reports."""

    __tablename__ = "amfi_schemes"

    scheme_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    scheme_name: Mapped[str] = mapped_column(String(300), default="", index=True)
    fund_house: Mapped[str] = mapped_column(String(200), default="", index=True)
    mf_id: Mapped[str] = mapped_column(String(16), default="", index=True)
    scheme_type: Mapped[str] = mapped_column(String(120), default="")
    scheme_category: Mapped[str] = mapped_column(String(200), default="")
    isin_growth: Mapped[str] = mapped_column(String(24), default="", index=True)
    isin_reinv: Mapped[str] = mapped_column(String(24), default="", index=True)
    first_nav_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_nav_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    latest_nav: Mapped[float | None] = mapped_column(Float, nullable=True)


class AmfiNavRow(ArchiveBase):
    """Historical Mutual Fund NAVs indexed by `(scheme_code, nav_date)`."""

    __tablename__ = "amfi_nav_history"
    __table_args__ = (Index("ix_amfi_nav_date", "nav_date"),)

    scheme_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    nav_date: Mapped[date] = mapped_column(Date, primary_key=True)
    nav: Mapped[float] = mapped_column(Float)
    repurchase_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    sale_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="navall")


class IngestCalendar(ArchiveBase):
    """Checkpoint ledger tracking every ingested `(source, segment, trade_date)`."""

    __tablename__ = "ingest_calendar"
    __table_args__ = (Index("ix_ingest_cal_status", "source", "segment", "status"),)

    source: Mapped[str] = mapped_column(String(32), primary_key=True)   # bse | amfi | amfi_history
    segment: Mapped[str] = mapped_column(String(64), primary_key=True)  # equity | ... | navall | mf:22
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    status: Mapped[str] = mapped_column(String(24), default="ok")       # ok | holiday | not_found | error
    rows_parsed: Mapped[int] = mapped_column(Integer, default=0)
    rows_inserted: Mapped[int] = mapped_column(Integer, default=0)
    source_url: Mapped[str] = mapped_column(String(512), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    ingested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class IngestRun(ArchiveBase):
    """Audit log of automated syncs and manual historical backfills."""

    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32), default="auto_90d")   # auto_90d | daily_sync | backfill | upload
    sources_json: Mapped[str] = mapped_column(Text, default="[]")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="running")  # running | completed | stopped | failed
    items_total: Mapped[int] = mapped_column(Integer, default=0)
    items_done: Mapped[int] = mapped_column(Integer, default=0)
    rows_inserted: Mapped[int] = mapped_column(Integer, default=0)
    errors_json: Mapped[str] = mapped_column(Text, default="[]")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


ARCHIVE_POOL_SIZE, ARCHIVE_POOL_OVERFLOW = 6, 20


def _configure_sqlite(dbapi_conn, _connection_record) -> None:
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.execute("PRAGMA temp_store=MEMORY")
        cur.execute("PRAGMA cache_size=-32000")
    finally:
        cur.close()


def make_archive_sessionmaker(url: str) -> sessionmaker:
    is_memory = ":memory:" in url
    kwargs = {"connect_args": {"check_same_thread": False, "timeout": 30}}
    if is_memory:
        kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_size"] = ARCHIVE_POOL_SIZE
        kwargs["max_overflow"] = ARCHIVE_POOL_OVERFLOW
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite") and not is_memory:
        event.listen(engine, "connect", _configure_sqlite)
    ArchiveBase.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


# ---------------------------------------------------------------- non-destructive bulk writers

def _chunks(items: list[dict], size: int = 500) -> Iterable[list[dict]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def insert_bse_rows(session: Session, rows: list[dict]) -> int:
    """Inserts BSE Bhavcopy rows idempotently (ON CONFLICT DO NOTHING) and
    enriches `bse_instruments` without overwriting existing historical bars."""
    if not rows:
        return 0

    inserted = 0
    inst_map: dict[tuple[str, str], dict] = {}
    prepared: list[dict] = []

    for r in rows:
        extra = r.get("extra")
        extra_str = extra if isinstance(extra, str) else json.dumps(extra or {}, ensure_ascii=False)
        prepared.append({
            "segment": r["segment"],
            "record_key": r["record_key"],
            "trade_date": r["trade_date"],
            "scrip_code": r.get("scrip_code") or "",
            "symbol": r.get("symbol") or "",
            "isin": r.get("isin") or "",
            "name": r.get("name") or "",
            "series": r.get("series") or "",
            "open": r.get("open"),
            "high": r.get("high"),
            "low": r.get("low"),
            "close": r.get("close"),
            "last": r.get("last"),
            "prev_close": r.get("prev_close"),
            "settlement_price": r.get("settlement_price"),
            "volume": r.get("volume"),
            "turnover": r.get("turnover"),
            "num_trades": r.get("num_trades"),
            "open_interest": r.get("open_interest"),
            "expiry_date": r.get("expiry_date") or "",
            "strike_price": r.get("strike_price"),
            "option_type": r.get("option_type") or "",
            "source_file": r.get("source_file") or "",
            "extra_json": extra_str,
        })
        scrip = r.get("scrip_code") or r["record_key"]
        key = (r["segment"], scrip)
        td = r["trade_date"]
        cur = inst_map.get(key)
        if cur is None:
            inst_map[key] = {
                "segment": r["segment"],
                "scrip_code": scrip,
                "symbol": r.get("symbol") or "",
                "isin": r.get("isin") or "",
                "name": r.get("name") or "",
                "group_code": r.get("series") or "",
                "instrument_type": r.get("instrument_type") or "",
                "first_seen": td,
                "last_seen": td,
            }
        else:
            if td < cur["first_seen"]:
                cur["first_seen"] = td
            if td > cur["last_seen"]:
                cur["last_seen"] = td
            if not cur["isin"] and r.get("isin"):
                cur["isin"] = r["isin"]
            if not cur["symbol"] and r.get("symbol"):
                cur["symbol"] = r["symbol"]
            if not cur["name"] and r.get("name"):
                cur["name"] = r["name"]

    for batch in _chunks(prepared, 400):
        stmt = sqlite_insert(BseBhavcopyRow).values(batch).on_conflict_do_nothing(
            index_elements=["segment", "record_key", "trade_date"]
        )
        res = session.execute(stmt)
        inserted += max(res.rowcount or 0, 0)

    inst_rows = list(inst_map.values())
    for batch in _chunks(inst_rows, 400):
        ins = sqlite_insert(BseInstrument).values(batch)
        stmt = ins.on_conflict_do_update(
            index_elements=["segment", "scrip_code"],
            set_={
                "symbol": text("CASE WHEN excluded.symbol != '' THEN excluded.symbol ELSE bse_instruments.symbol END"),
                "isin": text("CASE WHEN excluded.isin != '' THEN excluded.isin ELSE bse_instruments.isin END"),
                "name": text("CASE WHEN excluded.name != '' THEN excluded.name ELSE bse_instruments.name END"),
                "group_code": text(
                    "CASE WHEN excluded.group_code != '' THEN excluded.group_code ELSE bse_instruments.group_code END"
                ),
                "instrument_type": text(
                    "CASE WHEN excluded.instrument_type != '' THEN excluded.instrument_type "
                    "ELSE bse_instruments.instrument_type END"
                ),
                "first_seen": text(
                    "CASE WHEN bse_instruments.first_seen IS NULL OR excluded.first_seen < bse_instruments.first_seen "
                    "THEN excluded.first_seen ELSE bse_instruments.first_seen END"
                ),
                "last_seen": text(
                    "CASE WHEN bse_instruments.last_seen IS NULL OR excluded.last_seen > bse_instruments.last_seen "
                    "THEN excluded.last_seen ELSE bse_instruments.last_seen END"
                ),
            },
        )
        session.execute(stmt)

    return inserted


def insert_amfi_nav_rows(session: Session, rows: list[dict], source: str = "navall") -> int:
    """Inserts AMFI NAV records idempotently (ON CONFLICT DO NOTHING) and updates
    `amfi_schemes` span & metadata without overwriting historical NAV rows."""
    if not rows:
        return 0

    nav_prepared: list[dict] = []
    scheme_map: dict[str, dict] = {}

    for r in rows:
        code = str(r["scheme_code"]).strip()
        nd: date = r["nav_date"]
        nav_val = float(r["nav"])
        nav_prepared.append({
            "scheme_code": code,
            "nav_date": nd,
            "nav": nav_val,
            "repurchase_price": r.get("repurchase_price"),
            "sale_price": r.get("sale_price"),
            "source": r.get("source") or source,
        })
        cur = scheme_map.get(code)
        if cur is None:
            scheme_map[code] = {
                "scheme_code": code,
                "scheme_name": r.get("scheme_name") or "",
                "fund_house": r.get("fund_house") or "",
                "mf_id": r.get("mf_id") or "",
                "scheme_type": r.get("scheme_type") or "",
                "scheme_category": r.get("scheme_category") or "",
                "isin_growth": r.get("isin_growth") or "",
                "isin_reinv": r.get("isin_reinv") or "",
                "first_nav_date": nd,
                "last_nav_date": nd,
                "latest_nav": nav_val,
            }
        else:
            if nd < cur["first_nav_date"]:
                cur["first_nav_date"] = nd
            if nd >= cur["last_nav_date"]:
                cur["last_nav_date"] = nd
                cur["latest_nav"] = nav_val
            for field in ("scheme_name", "fund_house", "mf_id", "scheme_type", "scheme_category", "isin_growth", "isin_reinv"):
                if not cur[field] and r.get(field):
                    cur[field] = r[field]

    inserted = 0
    for batch in _chunks(nav_prepared, 500):
        stmt = sqlite_insert(AmfiNavRow).values(batch).on_conflict_do_nothing(
            index_elements=["scheme_code", "nav_date"]
        )
        res = session.execute(stmt)
        inserted += max(res.rowcount or 0, 0)

    scheme_rows = list(scheme_map.values())
    for batch in _chunks(scheme_rows, 400):
        ins = sqlite_insert(AmfiScheme).values(batch)
        stmt = ins.on_conflict_do_update(
            index_elements=["scheme_code"],
            set_={
                "scheme_name": text(
                    "CASE WHEN excluded.scheme_name != '' THEN excluded.scheme_name ELSE amfi_schemes.scheme_name END"
                ),
                "fund_house": text(
                    "CASE WHEN excluded.fund_house != '' THEN excluded.fund_house ELSE amfi_schemes.fund_house END"
                ),
                "mf_id": text(
                    "CASE WHEN excluded.mf_id != '' THEN excluded.mf_id ELSE amfi_schemes.mf_id END"
                ),
                "scheme_type": text(
                    "CASE WHEN excluded.scheme_type != '' THEN excluded.scheme_type ELSE amfi_schemes.scheme_type END"
                ),
                "scheme_category": text(
                    "CASE WHEN excluded.scheme_category != '' THEN excluded.scheme_category "
                    "ELSE amfi_schemes.scheme_category END"
                ),
                "isin_growth": text(
                    "CASE WHEN excluded.isin_growth != '' THEN excluded.isin_growth ELSE amfi_schemes.isin_growth END"
                ),
                "isin_reinv": text(
                    "CASE WHEN excluded.isin_reinv != '' THEN excluded.isin_reinv ELSE amfi_schemes.isin_reinv END"
                ),
                "first_nav_date": text(
                    "CASE WHEN amfi_schemes.first_nav_date IS NULL "
                    "OR excluded.first_nav_date < amfi_schemes.first_nav_date "
                    "THEN excluded.first_nav_date ELSE amfi_schemes.first_nav_date END"
                ),
                "latest_nav": text(
                    "CASE WHEN amfi_schemes.last_nav_date IS NULL "
                    "OR excluded.last_nav_date >= amfi_schemes.last_nav_date "
                    "THEN excluded.latest_nav ELSE amfi_schemes.latest_nav END"
                ),
                "last_nav_date": text(
                    "CASE WHEN amfi_schemes.last_nav_date IS NULL "
                    "OR excluded.last_nav_date > amfi_schemes.last_nav_date "
                    "THEN excluded.last_nav_date ELSE amfi_schemes.last_nav_date END"
                ),
            },
        )
        session.execute(stmt)

    return inserted


def upsert_amfi_amcs(session: Session, amcs: list[dict[str, str]]) -> int:
    if not amcs:
        return 0
    now = _utcnow()
    rows = [{"mf_id": str(a["mfId"]).strip(), "mf_name": str(a["mfName"]).strip(), "updated_at": now}
            for a in amcs if a.get("mfId")]
    ins = sqlite_insert(AmfiAmc).values(rows)
    stmt = ins.on_conflict_do_update(
        index_elements=["mf_id"],
        set_={"mf_name": ins.excluded.mf_name, "updated_at": ins.excluded.updated_at},
    )
    session.execute(stmt)
    return len(rows)


def record_calendar(
    session: Session,
    source: str,
    segment: str,
    trade_date: date,
    *,
    status: str,
    rows_parsed: int = 0,
    rows_inserted: int = 0,
    source_url: str = "",
    error: str = "",
) -> None:
    ins = sqlite_insert(IngestCalendar).values({
        "source": source,
        "segment": segment,
        "trade_date": trade_date,
        "status": status,
        "rows_parsed": rows_parsed,
        "rows_inserted": rows_inserted,
        "source_url": source_url,
        "error": error[:500] if error else "",
        "ingested_at": _utcnow(),
    })
    stmt = ins.on_conflict_do_update(
        index_elements=["source", "segment", "trade_date"],
        set_={
            "status": ins.excluded.status,
            "rows_parsed": ins.excluded.rows_parsed,
            "rows_inserted": text("ingest_calendar.rows_inserted + excluded.rows_inserted"),
            "source_url": text(
                "CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE ingest_calendar.source_url END"
            ),
            "error": ins.excluded.error,
            "ingested_at": ins.excluded.ingested_at,
        },
    )
    session.execute(stmt)

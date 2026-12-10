"""REST API for the separate historical market-data archive (`market_archive.sqlite3`).

Provides:
  * Archive coverage stats & active job progress (`GET /api/archive/status`)
  * On-demand latest/90-day sync (`POST /api/archive/sync`)
  * Manual deeper historical backfill (`POST /api/archive/backfill`, `POST /api/archive/backfill/stop`)
  * Manual BSE CSV/ZIP or AMFI NAVAll TXT upload (`POST /api/archive/upload`)
  * HTML link/AMC inspector (`POST /api/archive/parse-html`)
  * Backtesting JSON/CSV exports (`GET /api/archive/mf/{code}`, `GET /api/archive/bse/{symbol}`)
  * Beta multi-symbol Equity + Mutual Fund NAV comparison series (`GET /api/archive/compare`)
"""
from __future__ import annotations

import asyncio
import csv
import io
from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import get_session, read_upload, require_token
from app.db.market_archive import AmfiAmc
from app.db.models import Instrument, PriceBar
from app.market import archive_reader, history, symbols
from app.market.parsers.amfi_nav import parse_amfi_html
from app.market.parsers.bse_bhavcopy import BSE_SEGMENT_IDS, BSE_SEGMENTS, parse_bse_html
from app.quant import service

router = APIRouter(prefix="/api/archive", dependencies=[Depends(require_token)])


def _archive_sm(request: Request):
    sm = getattr(request.app.state, "archive_sessionmaker", None)
    if sm is None:
        raise HTTPException(status_code=503, detail="Market archive database is not initialized")
    return sm


def _manager(request: Request):
    mgr = getattr(request.app.state, "ingest_manager", None)
    if mgr is None:
        raise HTTPException(status_code=503, detail="Archive ingestion manager is not initialized")
    return mgr


# ---------------------------------------------------------------- status & sync controls

@router.get("/status")
async def status(request: Request, session: Session = Depends(get_session)):
    sm = _archive_sm(request)
    mgr = _manager(request)
    db_path = getattr(request.app.state, "archive_db_path", "")
    settings = service.get_settings(session)

    def _read():
        with sm() as arch:
            info = archive_reader.archive_status(arch, db_path=db_path)
        info["progress"] = mgr.progress()
        info["auto_sync"] = {
            "enabled": bool(settings.get("archive_auto_sync", True)),
            "days": int(settings.get("archive_auto_days", 90) or 90),
        }
        info["segments_meta"] = [
            {"id": seg_id, "label": meta["label"]} for seg_id, meta in BSE_SEGMENTS.items()
        ]
        return info

    return await asyncio.to_thread(_read)


class SyncIn(BaseModel):
    mode: Literal["latest", "90d"] = "90d"
    sources: list[Literal["bse", "amfi"]] = Field(default_factory=lambda: ["bse", "amfi"])
    segments: list[str] | None = None
    include_amfi_history: bool = True
    days: int = Field(default=90, ge=1, le=90)


@router.post("/sync")
async def trigger_sync(body: SyncIn, request: Request):
    """Triggers a background sync for the latest day or rolling 90-day window."""
    mgr = _manager(request)
    segs = body.segments or list(BSE_SEGMENT_IDS)
    invalid = [s for s in segs if s not in BSE_SEGMENTS]
    if invalid:
        raise HTTPException(status_code=400, detail=f"Unknown BSE segment(s): {', '.join(invalid)}")

    today = date.today()
    # "latest" scans the last 7 calendar days (skipping already-archived days)
    # so weekends, holidays, or 1-day-delayed segments (EGR, Commodity) still sync.
    start = today - timedelta(days=7) if body.mode == "latest" else today - timedelta(days=body.days)
    include_hist = body.include_amfi_history and body.mode != "latest"
    return mgr.start_background_job(
        kind="daily_sync" if body.mode == "latest" else "auto_90d",
        sources=list(body.sources),
        segments=segs,
        start_date=start,
        end_date=today,
        include_amfi_history=include_hist,
        force=False,
    )


class BackfillIn(BaseModel):
    start_date: date
    end_date: date | None = None
    sources: list[Literal["bse", "amfi"]] = Field(default_factory=lambda: ["bse", "amfi"])
    segments: list[str] | None = None
    amfi_mf_ids: list[str] | None = None
    include_amfi_history: bool = True
    force: bool = False


@router.post("/backfill")
async def start_backfill(body: BackfillIn, request: Request):
    """Starts a manual historical backfill beyond the automatic 90-day window."""
    mgr = _manager(request)
    end = body.end_date or date.today()
    if body.start_date > end:
        raise HTTPException(status_code=400, detail="start_date must be on or before end_date")
    if body.start_date.year < 1995:
        raise HTTPException(status_code=400, detail="start_date must be 1995 or later")
    segs = body.segments or list(BSE_SEGMENT_IDS)
    invalid = [s for s in segs if s not in BSE_SEGMENTS]
    if invalid:
        raise HTTPException(status_code=400, detail=f"Unknown BSE segment(s): {', '.join(invalid)}")

    return mgr.start_background_job(
        kind="backfill",
        sources=list(body.sources),
        segments=segs,
        start_date=body.start_date,
        end_date=end,
        amfi_mf_ids=body.amfi_mf_ids,
        include_amfi_history=body.include_amfi_history,
        force=body.force,
    )


@router.post("/backfill/stop")
async def stop_backfill(request: Request):
    mgr = _manager(request)
    was_running = mgr.request_stop()
    return {"stopping": was_running, "progress": mgr.progress()}


@router.get("/amcs")
async def list_amcs(request: Request):
    sm = _archive_sm(request)

    def _read():
        with sm() as arch:
            rows = arch.scalars(select(AmfiAmc).order_by(AmfiAmc.mf_name)).all()
            return [{"mf_id": r.mf_id, "mf_name": r.mf_name} for r in rows]

    return await asyncio.to_thread(_read)


# ---------------------------------------------------------------- manual file upload & HTML inspect

@router.post("/upload")
async def upload_archive_file(
    request: Request,
    file: UploadFile = File(...),
    source: Literal["bse", "amfi"] = Form(...),
    segment: str = Form("equity"),
    trade_date: date | None = Form(None),
):
    """Manually ingest a BSE Bhavcopy CSV/ZIP or AMFI NAVAll/history TXT into the archive."""
    if source == "bse" and segment not in BSE_SEGMENTS:
        raise HTTPException(status_code=400, detail=f"Unknown BSE segment '{segment}'")
    raw = await read_upload(file)
    mgr = _manager(request)
    try:
        return await asyncio.to_thread(
            mgr.ingest_uploaded_file,
            source,
            raw,
            segment=segment,
            trade_date=trade_date,
            filename=file.filename or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class HtmlInspectIn(BaseModel):
    source: Literal["bse", "amfi"]
    html: str = Field(min_length=10, max_length=2_000_000)


@router.post("/parse-html")
async def inspect_html(body: HtmlInspectIn):
    """Parses AMFI or BSE portal HTML and returns discovered links & AMC metadata JSON."""
    if body.source == "amfi":
        return parse_amfi_html(body.html)
    return parse_bse_html(body.html)


# ---------------------------------------------------------------- backtesting & inspection exports

@router.get("/mf")
async def list_amfi_schemes(
    request: Request,
    q: str = Query("", max_length=100),
    fund_house: str = Query("", max_length=200),
    scheme_type: str = Query("", max_length=120),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Browse/search archived AMFI Mutual Fund schemes and their latest updated NAVs."""
    sm = _archive_sm(request)

    def _read():
        with sm() as arch:
            return archive_reader.list_amfi_schemes(
                arch, query=q, fund_house=fund_house, scheme_type=scheme_type, limit=limit, offset=offset,
            )

    return await asyncio.to_thread(_read)


@router.get("/mf/{scheme_code}")
async def get_amfi_scheme(
    scheme_code: str,
    request: Request,
    start: date | None = None,
    end: date | None = None,
    format: Literal["json", "csv"] = "json",
):
    sm = _archive_sm(request)
    code = scheme_code.strip().upper().removeprefix("MF:")

    def _read():
        with sm() as arch:
            meta = archive_reader.amfi_scheme_info(arch, code)
            bars = archive_reader.amfi_nav_bars(arch, code, start=start, end=end)
            return meta, bars

    meta, bars = await asyncio.to_thread(_read)
    if meta is None and not bars:
        raise HTTPException(status_code=404, detail=f"AMFI scheme {code} not found in archive")

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["date", "nav", "repurchase_price", "sale_price", "source"])
        for b in bars:
            w.writerow([b["date"], b["close"], b.get("repurchase_price") or "", b.get("sale_price") or "", b.get("source") or ""])
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="amfi-{code}-nav.csv"'},
        )

    return {"meta": meta, "bars": bars}


@router.get("/bse/{symbol_or_code}")
async def get_bse_history(
    symbol_or_code: str,
    request: Request,
    segment: str = Query("equity"),
    isin: str = Query(""),
    start: date | None = None,
    end: date | None = None,
    format: Literal["json", "csv"] = "json",
):
    if segment not in BSE_SEGMENTS:
        raise HTTPException(status_code=400, detail=f"Unknown BSE segment '{segment}'")
    sm = _archive_sm(request)

    def _read():
        with sm() as arch:
            meta = archive_reader.bse_instrument_info(arch, symbol_or_code, isin=isin, segment=segment)
            bars = archive_reader.bse_equity_bars(
                arch, symbol_or_code, isin=isin, segment=segment, start=start, end=end,
            )
            return meta, bars

    meta, bars = await asyncio.to_thread(_read)
    if meta is None and not bars:
        raise HTTPException(status_code=404, detail=f"{symbol_or_code} not found in BSE {segment} archive")

    if format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["date", "open", "high", "low", "close", "prev_close", "volume", "turnover", "num_trades"])
        for b in bars:
            w.writerow([
                b["date"], b.get("open") or "", b.get("high") or "", b.get("low") or "",
                b["close"], b.get("prev_close") or "", b.get("volume") or "",
                b.get("turnover") or "", b.get("num_trades") or "",
            ])
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in symbol_or_code)
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="bse-{segment}-{safe}.csv"'},
        )

    return {"meta": meta, "bars": bars}


# ---------------------------------------------------------------- Beta MF NAV + Equity comparison

def _load_symbol_series(
    ledger: Session,
    arch: Session,
    symbol: str,
    start: date | None,
    end: date | None,
    *,
    allow_remote: bool,
    fetcher=None,
) -> dict:
    sym = symbol.strip().upper()
    inst = ledger.get(Instrument, sym)
    name = inst.name if inst and inst.name else ""
    isin = inst.isin if inst else ""
    source = ""
    points: list[tuple[date, float]] = []

    # 1. Local ledger PriceBar cache
    q = select(PriceBar).where(PriceBar.symbol == sym)
    if start is not None:
        q = q.where(PriceBar.date >= start)
    if end is not None:
        q = q.where(PriceBar.date <= end)
    cached = ledger.scalars(q.order_by(PriceBar.date)).all()
    if cached:
        points = [(b.date, float(b.close)) for b in cached if b.close and b.close > 0]
        source = "ledger_cache"

    # 2. Separate archive DB (backup / MF NAV / BSE Bhavcopy)
    if not points:
        if symbols.namespace(sym) == "MF":
            code = sym.partition(":")[2]
            meta = archive_reader.amfi_scheme_info(arch, code)
            if meta and not name:
                name = meta["name"]
            bars = archive_reader.amfi_nav_bars(arch, code, start=start, end=end)
            if bars:
                points = [(date.fromisoformat(b["date"]), float(b["close"])) for b in bars]
                source = "amfi_archive"
        else:
            meta = archive_reader.bse_instrument_info(arch, sym, isin=isin)
            if meta and not name:
                name = meta["name"]
            bars = archive_reader.bse_equity_bars(arch, sym, isin=isin, start=start, end=end)
            if bars:
                points = [(date.fromisoformat(b["date"]), float(b["close"])) for b in bars]
                source = "bse_archive"

    # 3. Remote on-demand fetch if not yet in cache or archive
    if not points and allow_remote:
        fetch_start = start or (date.today() - timedelta(days=3650))
        try:
            frame = (fetcher or history.fetch_any)(sym, fetch_start)
            if not frame.empty:
                points = [
                    (d, float(r.close))
                    for d, r in frame.iterrows()
                    if (end is None or d <= end) and r.close and r.close > 0
                ]
                source = frame.attrs.get("source") or ("mfapi" if symbols.namespace(sym) == "MF" else "yahoo")
        except Exception:
            pass

    return {
        "symbol": sym,
        "name": name,
        "asset_class": symbols.asset_class(sym, name),
        "source": source or "none",
        "points": points,
    }


@router.get("/compare")
async def compare_series(
    request: Request,
    symbols_param: str = Query(..., alias="symbols", description="Comma-separated symbols, e.g. RELIANCE.NS,MF:122639"),
    days: int = Query(0, ge=0, le=20000, description="0 = all available history"),
    start: date | None = None,
    end: date | None = None,
    normalize: Literal["pct", "base100", "raw"] = "pct",
    fetch: bool = Query(True, description="Fetch remotely when missing from cache and archive"),
):
    """Multi-symbol comparison series (Beta feature) supporting Mutual Fund NAVs
    overlaid alongside equities/indices."""
    raw_syms = [s.strip().upper() for s in symbols_param.split(",") if s.strip()]
    uniq_syms = list(dict.fromkeys(raw_syms))[:8]
    if not uniq_syms:
        raise HTTPException(status_code=400, detail="Provide at least one symbol")

    sm = _archive_sm(request)
    fetcher = getattr(request.app.state, "price_fetcher", None)
    effective_start = start or (date.today() - timedelta(days=days) if days > 0 else None)

    def _run():
        with request.app.state.sessionmaker() as ledger, sm() as arch:
            series_out = []
            for sym in uniq_syms:
                raw = _load_symbol_series(
                    ledger, arch, sym, effective_start, end, allow_remote=fetch, fetcher=fetcher,
                )
                pts = raw["points"]
                base = pts[0][1] if pts else None
                bars = []
                for d, val in pts:
                    if normalize == "pct" and base:
                        norm_val = (val / base - 1.0) * 100.0
                    elif normalize == "base100" and base:
                        norm_val = (val / base) * 100.0
                    else:
                        norm_val = val
                    bars.append({"date": d.isoformat(), "value": round(norm_val, 6), "close": val})
                series_out.append({
                    "symbol": raw["symbol"],
                    "name": raw["name"],
                    "asset_class": raw["asset_class"],
                    "source": raw["source"],
                    "bars": bars,
                })
            return {"normalize": normalize, "series": series_out}

    return await asyncio.to_thread(_run)

"""REST surface. Strictly read-only with respect to markets: the only writes
are to the local ledger database (imports, manual corporate actions, settings)."""
from __future__ import annotations

import asyncio
import hmac
import csv
import io
import json
import logging
import re
import uuid
from datetime import datetime, timedelta

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config
from app.ai import memo as memo_ai
from app.ai.gemini import InsightError
from app.db.models import Bond, CorporateAction, Instrument, Memo, Trade, WealthItem
from app.ledger.positions import held_on
from app.ledger import detect, ingest, mapping, table, upstox, workbook
from app.market import commodities, symbols
from app.market import search as market_search
from app.market.live import LiveHub
from app.quant import service
from app.quant import wealth as wealth_math


def _unreadable(exc: Exception) -> HTTPException:
    """Last line of defence for uploads: a file that trips a parser in an
    unexpected way is the user's file being unreadable, not a server fault.
    Logged with its traceback so a real parser bug is still visible."""
    log.exception("upload could not be parsed")
    return HTTPException(status_code=400, detail=f"{table.UNREADABLE} ({exc.__class__.__name__}). "
                                                 "Check it opens in a spreadsheet, or export it again from the broker.")


log = logging.getLogger(__name__)


def get_session(request: Request):
    with request.app.state.sessionmaker() as session:
        yield session


MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # far above any broker report or holdings workbook


async def read_upload(file: UploadFile) -> bytes:
    """The uploaded file, refused when it is too big to be a trade report."""
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413,
                            detail=f"That file is over {MAX_UPLOAD_BYTES // (1024 * 1024)} MB; "
                                   "a trade report or holdings file is far smaller")
    return content


def require_token(request: Request) -> None:
    token = request.app.state.token
    if token and not hmac.compare_digest(request.headers.get("x-qt-token", "").encode(), token.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing engine token")


def _poke(request: Request) -> None:
    """Tell the live hub the ledger changed so clients get a fresh snapshot."""
    hub = request.app.state.hub
    if hub is not None:
        hub.poke()


router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])


class SettingsIn(BaseModel):
    benchmark: str | None = None
    benchmark_name: str | None = None
    cov_horizon_days: int | None = None
    cov_lookback_days: int | None = None
    confidence: float | None = None
    horizon_days: int | None = None
    lookback_days: int | None = None
    risk_free_rate: float | None = None
    display_currency: str | None = None
    insight_frequency: str | None = None
    beta_mf_nav_compare: bool | None = None
    archive_auto_sync: bool | None = None
    archive_auto_days: int | None = None
    factor_source: Literal["iima", "combined", "upload"] | None = None


class ActionIn(BaseModel):
    symbol: str
    ex_date: date
    kind: Literal["split", "bonus", "dividend"]
    value: float = Field(gt=0, description="Share multiplier for split/bonus; cash per share for dividend")


class TradeIn(BaseModel):
    """A trade the user made elsewhere and is recording here. Bookkeeping only:
    nothing in this engine can send it, or anything else, to a broker."""
    symbol: str = Field(min_length=1, max_length=40)
    side: Literal["BUY", "SELL"]
    # Upper bounds far above any real trade (a billion shares, a billion per share)
    # but low enough that quantity x price never overflows the maths.
    quantity: float = Field(gt=0, le=1e9)
    price: float = Field(gt=0, le=1e9)
    traded_at: datetime
    name: str | None = Field(default=None, max_length=120)
    # "INTL" when the symbol was picked from an international search result (AAPL),
    # so a bare ticker is not turned into an NSE one. Price is in that listing's currency.
    market: Literal["IN", "INTL"] | None = None

    @field_validator("traded_at")
    @classmethod
    def _not_in_future(cls, v: datetime) -> datetime:
        if v.date() > date.today():
            raise ValueError(f"Trade date {v.date():%d %b %Y} is in the future; record trades once they happen")
        if v.year < 1900:
            raise ValueError(f"Trade date {v.date():%d %b %Y} is before 1900; check the year")
        return v


def _check_sale(session: Session, symbol: str, body: "TradeIn", skip_id: int | None = None) -> None:
    """A recorded sale cannot exceed what the ledger held at that moment."""
    if body.side != "SELL":
        return
    # The whole ledger: shares can reach this symbol through a demerger or rename.
    trades = [t for t in session.scalars(select(Trade)) if t.id != skip_id]
    actions = session.scalars(select(CorporateAction)).all()
    held = held_on(trades, actions, symbol, body.traded_at.replace(tzinfo=None))
    if body.quantity > held + 1e-9:
        raise HTTPException(status_code=400, detail=(
            f"You held {held:g} {symbol} on {body.traded_at:%d %b %Y}, so a sale of {body.quantity:g} is not "
            "possible. Record the earlier purchase (or the split/bonus) first, or correct the quantity."))


_LEDGER_SYMBOL = re.compile(r"^[A-Z0-9&_-]{1,30}\.(NS|BO)$")


def _ledger_symbol(raw: str, session: Session | None = None, market: str | None = None) -> str:
    symbol = raw.strip().upper()
    ns = symbols.namespace(symbol)
    if ns:
        if not symbols.is_namespaced(symbol):
            raise HTTPException(status_code=400, detail="Use MF:<scheme code>, CMDTY:<name> or BOND:<id>")
        if ns == "CMDTY" and symbols_commodity_unknown(symbol):
            raise HTTPException(status_code=400, detail="Unknown commodity. Choose from "
                                + ", ".join(f"CMDTY:{c}" for c in commodities.COMMODITIES))
        if ns == "BOND" and session is not None and session.get(Bond, symbol) is None:
            raise HTTPException(status_code=400, detail=f"Add the terms for {symbol} under BONDS first")
        return symbol
    known_intl = session is not None and session.get(Instrument, symbol) is not None
    if symbols.is_international(symbol) and (market == "INTL" or known_intl or (
            "." in symbol and not symbols.is_indian(symbol))):
        return symbol
    if "." not in symbol:
        symbol += ".BO" if symbol.isdigit() else ".NS"
    elif symbol.endswith(".NS") and symbol[:-3].isdigit():
        symbol = f"{symbol[:-3]}.BO"
    if not _LEDGER_SYMBOL.match(symbol):
        raise HTTPException(status_code=400,
                            detail="Symbol must be an NSE or BSE ticker (RELIANCE, RELIANCE.BO), an "
                                   "international listing picked from search (AAPL, VOD.L), a fund "
                                   "(MF:122639), a commodity (CMDTY:GOLD) or a bond (BOND:GOI2033)")
    return symbol


def symbols_commodity_unknown(symbol: str) -> bool:
    return commodities.name_of(symbol) not in commodities.COMMODITIES


def _trade_json(t: Trade, names: dict[str, str]) -> dict:
    return {"id": t.id, "symbol": t.symbol, "name": names.get(t.symbol, ""), "side": t.side,
            "quantity": t.quantity, "price": t.price, "traded_at": t.traded_at.isoformat(),
            "broker": t.broker}


def _names(session: Session) -> dict[str, str]:
    return {i.symbol: i.name or "" for i in session.scalars(select(Instrument))}


def _remember_instrument(session: Session, symbol: str, name: str | None) -> None:
    ingest.remember_instrument(session, symbol, name)


class UpstoxTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096)


def _upstox_state(request: Request) -> dict:
    store, hub = request.app.state.token_store, request.app.state.hub
    return {
        "configured": store.get() is not None,
        "source": store.source(),  # environment | keychain | None; the token itself is never returned
        "feed": hub.status if hub else {"source": "none", "state": "off", "detail": "Live feed is off"},
    }


async def restart_feed(app) -> None:
    """Rebuilds the price feed after credentials, a login or the chosen source change."""
    ctx = await asyncio.to_thread(app.state.feed_context)
    feed = await asyncio.to_thread(app.state.feed_factory, ctx)
    if feed is None:
        return
    if app.state.hub is None:
        app.state.hub = LiveHub(app.state.sessionmaker, feed)
        await app.state.hub.start()
    else:
        await app.state.hub.set_feed(feed)


async def _restart_feed(request: Request) -> None:
    await restart_feed(request.app)


@router.get("/upstox")
async def upstox_status(request: Request):
    return await asyncio.to_thread(_upstox_state, request)


@router.put("/upstox/token")
async def save_upstox_token(body: UpstoxTokenIn, request: Request):
    """Saves an Upstox Analytics Token to the system credential store and
    switches the live feed to Upstox."""
    token = body.token.strip()
    if any(c.isspace() for c in token):
        raise HTTPException(status_code=400, detail="That does not look like a token (it contains spaces)")
    try:
        await asyncio.to_thread(request.app.state.token_store.set, token)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    await _restart_feed(request)
    return await asyncio.to_thread(_upstox_state, request)


@router.delete("/upstox/token")
async def remove_upstox_token(request: Request):
    await asyncio.to_thread(request.app.state.token_store.clear)
    await _restart_feed(request)
    return await asyncio.to_thread(_upstox_state, request)


@router.get("/ledger/import/formats")
def import_formats():
    """The headings each supported file needs, for the import page."""
    return {**mapping.formats(), "everything": workbook.guide(), "broker_labels": detect.BROKER_LABELS}


@router.get("/ledger/import/template")
def import_template():
    return Response(content=mapping.template_csv(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="trades-template.csv"'})


def _preview(content: bytes) -> dict:
    rows = table.read_rows(content)
    if not rows:
        raise ValueError("The file is empty")
    broker = detect.detect(content)
    out = mapping.guess(rows)
    out["missing"] = mapping.missing(out["mapping"])
    out["broker"] = broker
    if broker == "upstox":       # not a Zerodha or Groww layout: is it really Upstox's?
        try:
            upstox.parse(detect.to_csv(content))
        except ValueError:
            out["broker"] = "generic"
    out["fields"] = [{"field": f, "label": spec[0], "required": spec[1], "format": spec[3]}
                     for f, spec in mapping.FIELDS.items()]
    return out


@router.post("/ledger/import/preview")
async def import_preview(file: UploadFile = File(...)):
    """What the file looks like: broker, heading row, each field's column and sample rows."""
    content = await read_upload(file)
    try:
        return await asyncio.to_thread(_preview, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unreadable(exc) from exc


@router.post("/ledger/import")
async def import_ledger(request: Request, file: UploadFile = File(...),
                        broker: str = Query("auto", pattern="^(auto|upstox|zerodha|groww|generic)$"),
                        columns: str | None = Form(default=None, description="JSON {field: heading} chosen by the user"),
                        header_row: int | None = Form(default=None),
                        session: Session = Depends(get_session)):
    """Reads an Upstox, Zerodha or Groww report or any trade file (CSV or Excel).
    The broker is recognised from the headings. A file in another layout is read
    through a column mapping: matched automatically from its headings, or given
    in `columns` when the user chose the columns in the import dialog."""
    content = await read_upload(file)

    def run():
        if columns or broker == "generic":
            rows = table.read_rows(content)
            chosen = json.loads(columns) if columns else None
            head = header_row if header_row is not None else mapping.find_header(rows)
            chosen = chosen or mapping.guess(rows, head)["mapping"]
            return "generic", mapping.parse(rows, chosen, head)
        try:
            return detect.parse(content, broker)
        except ValueError as first:
            if broker != "auto":
                raise
            rows = table.read_rows(content)
            head = mapping.find_header(rows)
            guessed = mapping.guess(rows, head)["mapping"]
            if mapping.missing(guessed):
                raise ValueError(f"{first}. Choose the columns in the import dialog.") from first
            return "generic", mapping.parse(rows, guessed, head)

    try:
        source, parsed = await asyncio.to_thread(run)
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unreadable(exc) from exc

    result = ingest.store_trades(session, parsed.trades)
    session.commit()
    _poke(request)
    return {"broker": source, "imported": result.imported, "duplicates": result.duplicates,
            "updated": result.updated, "skipped": parsed.skipped + result.skipped}


@router.get("/import/everything/template")
def everything_template():
    """An Excel workbook with sheets for stocks & funds, bonds and wealth (FD, pension, insurance, cash)."""
    return Response(content=workbook.template_xlsx(),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="holdings-template.xlsx"'})


@router.post("/import/everything/preview")
async def everything_preview(file: UploadFile = File(...)):
    """What each sheet of the file holds (trades, bonds or wealth) and how its columns were matched."""
    content = await read_upload(file)
    try:
        return await asyncio.to_thread(workbook.preview, content)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unreadable(exc) from exc


@router.post("/import/everything")
async def everything_import(request: Request, file: UploadFile = File(...)):
    """Imports every recognised sheet in one go: trades (stocks, ETFs, mutual funds,
    commodities), bond terms and holdings, and deposits, pension, cash and insurance."""
    content = await read_upload(file)

    def run():
        with request.app.state.sessionmaker() as s:
            return workbook.import_all(s, content)

    try:
        result = await asyncio.to_thread(run)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _unreadable(exc) from exc
    _poke(request)
    return result


@router.get("/ledger/trades")
def list_trades(session: Session = Depends(get_session)):
    names = _names(session)
    rows = session.scalars(select(Trade).order_by(Trade.traded_at.desc(), Trade.id.desc())).all()
    return [_trade_json(t, names) for t in rows]


@router.post("/ledger/trades", status_code=201)
def record_trade(body: TradeIn, request: Request, session: Session = Depends(get_session)):
    """Records a trade that already happened at a broker. Local bookkeeping only."""
    symbol = _ledger_symbol(body.symbol, session, body.market)
    _check_sale(session, symbol, body)
    trade = Trade(broker="manual", trade_id=f"m:{uuid.uuid4().hex}", symbol=symbol, side=body.side,
                  quantity=body.quantity, price=body.price,
                  traded_at=body.traded_at.replace(tzinfo=None),
                  imported_at=datetime.now().replace(microsecond=0))
    session.add(trade)
    _remember_instrument(session, symbol, body.name)
    session.commit()
    _poke(request)
    return _trade_json(trade, _names(session))


@router.put("/ledger/trades/{trade_id}")
def amend_trade(trade_id: int, body: TradeIn, request: Request,
                session: Session = Depends(get_session)):
    """Corrects a ledger entry. The row keeps its identity, so a later import does not duplicate it."""
    trade = session.get(Trade, trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="No such trade in the ledger")
    symbol = _ledger_symbol(body.symbol, session, body.market)
    _check_sale(session, symbol, body, skip_id=trade.id)
    trade.symbol = symbol
    trade.side, trade.quantity, trade.price = body.side, body.quantity, body.price
    trade.traded_at = body.traded_at.replace(tzinfo=None)
    _remember_instrument(session, trade.symbol, body.name)
    session.commit()
    _poke(request)
    return _trade_json(trade, _names(session))


@router.delete("/ledger/trades/{trade_id}")
def remove_trade(trade_id: int, request: Request, session: Session = Depends(get_session)):
    trade = session.get(Trade, trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="No such trade in the ledger")
    session.delete(trade)
    session.commit()
    _poke(request)
    return {"deleted": trade_id}


@router.get("/ledger/export")
def export_ledger(session: Session = Depends(get_session)):
    """The whole ledger as a CSV that IMPORT CSV reads back."""
    trades = session.scalars(select(Trade).order_by(Trade.traded_at, Trade.id)).all()
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=upstox.EXPORT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(upstox.export_rows(trades, _names(session)))
    name = f"quant-terminal-ledger-{datetime.now():%Y-%m-%d}.csv"
    return Response(content=out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/benchmarks")
def list_benchmarks(q: str = Query("", max_length=64), limit: int = Query(40, ge=1, le=60)):
    """Benchmark choices: built-in indices and ETFs, plus a live lookup for anything else."""
    return market_search.search_benchmarks(q, limit)


@router.get("/portfolio/holdings")
def holdings(session: Session = Depends(get_session)):
    """Holdings from cached prices only: fast, and never touches the network."""
    data = service.compute(session, refresh=False)
    keys = ("as_of", "portfolio_value", "net_delta", "realized_pnl", "unrealized_pnl",
            "dividends", "holdings", "warnings")
    return {k: data[k] for k in keys}


@router.get("/search")
def search_stocks(q: str = Query("", max_length=64), limit: int = Query(12, ge=1, le=25),
                  market: str = Query("ALL", pattern="^(ALL|INDIA|US|UK|EUROPE|ASIA|AMERICAS|PACIFIC|FUNDS)$"),
                  session: Session = Depends(get_session)):
    """Find a stock by company name or ticker on any market, each result tagged
    with its market, exchange and currency. `market` narrows the search."""
    return market_search.search(session, q, limit, market=market)


@router.get("/metrics")
def metrics(
    request: Request,
    benchmark: str | None = None,
    cov_horizon_days: int | None = None,
    confidence: float | None = None,
    horizon_days: int | None = None,
    lookback_days: int | None = None,
    risk_free_rate: float | None = None,
    cov_lookback_days: int | None = None,
    refresh: bool = Query(True, description="Refresh prices from Yahoo (at most once a day)"),
    live: bool = Query(True, description="Count today's live quotes as a provisional daily bar"),
    session: Session = Depends(get_session),
):
    overrides = {"benchmark": benchmark, "cov_horizon_days": cov_horizon_days, "confidence": confidence, "horizon_days": horizon_days,
                 "lookback_days": lookback_days, "risk_free_rate": risk_free_rate,
                 "cov_lookback_days": cov_lookback_days}
    try:
        return service.compute(session, overrides, refresh=refresh, quotes=_live_quotes(request, live))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _live_quotes(request: Request | None, wanted: bool = True) -> dict | None:
    hub = getattr(request.app.state, "hub", None) if request is not None else None
    return dict(hub.quotes) if wanted and hub is not None else None


@router.get("/period-returns")
def period_returns(
    request: Request,
    period: str = Query("1M", pattern="^(1D|1W|1M|3M|6M|1Y|YTD)$"),
    live: bool = Query(True),
    session: Session = Depends(get_session),
):
    """Every holding's return over the period (for the heatmap), and the benchmark's."""
    return service.period_returns(session, period, quotes=_live_quotes(request, live))


@router.get("/rolling")
def rolling_metrics(
    request: Request,
    window: int = Query(63, ge=10, le=756, description="Trading days in each trailing window"),
    span: int | None = Query(None, ge=21, le=2520, description="Trading days to plot (default: the risk lookback)"),
    live: bool = Query(True),
    session: Session = Depends(get_session),
):
    """Rolling Sharpe, Sortino, volatility, return, beta and alpha of today's mix."""
    return service.rolling(session, window, span, quotes=_live_quotes(request, live))


@router.get("/settings")
def read_settings(session: Session = Depends(get_session)):
    return service.get_settings(session)


@router.put("/settings")
def write_settings(body: SettingsIn, session: Session = Depends(get_session)):
    try:
        return service.save_settings(session, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/market/refresh")
def refresh_market(session: Session = Depends(get_session)):
    settings = service.get_settings(session)
    return {"warnings": service.refresh_market(session, settings["benchmark"], force=True,
                                               lookback_days=int(settings["lookback_days"]))}


@router.get("/corporate-actions")
def list_actions(symbol: str | None = None, session: Session = Depends(get_session)):
    query = select(CorporateAction).order_by(CorporateAction.ex_date.desc())
    if symbol:
        query = query.where(CorporateAction.symbol == symbol)
    return [
        {"id": a.id, "symbol": a.symbol, "ex_date": a.ex_date.isoformat(), "kind": a.kind,
         "value": a.value, "source": a.source, "review": a.review,
         "target": a.target or None, "cost_share": a.cost_share or None}
        for a in session.scalars(query)
    ]


class DemergerIn(BaseModel):
    """One company becomes two listed companies. Shares of the new company arrive
    at `new_shares_per_share` for each share held, and `cost_to_new_pct` of the
    purchase cost moves to them (from the company's cost-of-acquisition notice)."""
    symbol: str = Field(min_length=1, max_length=40)
    ex_date: date
    new_symbol: str = Field(min_length=1, max_length=40)
    new_name: str | None = Field(default=None, max_length=120)
    new_shares_per_share: float = Field(gt=0, le=1000)
    cost_to_new_pct: float = Field(gt=0, lt=100)
    continues_as: str | None = Field(default=None, max_length=40,
                                     description="New symbol the original company trades under, if it changed")
    continues_name: str | None = Field(default=None, max_length=120)

    @field_validator("ex_date")
    @classmethod
    def _not_in_future(cls, v: date) -> date:
        if v > date.today():
            raise ValueError("Record a demerger on or after its ex-date")
        return v


@router.post("/corporate-actions/demerger", status_code=201)
def add_demerger(body: DemergerIn, request: Request, session: Session = Depends(get_session)):
    parent = _ledger_symbol(body.symbol, session)
    child = _ledger_symbol(body.new_symbol, session)
    renamed = _ledger_symbol(body.continues_as, session) if body.continues_as else None
    if child == parent or renamed in (parent, child):
        raise HTTPException(status_code=400, detail="The new company and the continuing symbol must differ from the original")
    clash = session.scalar(select(CorporateAction).where(
        CorporateAction.symbol == parent, CorporateAction.ex_date == body.ex_date,
        CorporateAction.kind.in_(("demerger", "rename"))))
    if clash:
        raise HTTPException(status_code=409, detail=f"A {clash.kind} of {parent} on {body.ex_date} is already recorded")
    session.add(CorporateAction(symbol=parent, ex_date=body.ex_date, kind="demerger", value=body.new_shares_per_share,
                                target=child, cost_share=body.cost_to_new_pct / 100, source="manual"))
    _remember_instrument(session, child, body.new_name)
    if renamed:
        session.add(CorporateAction(symbol=parent, ex_date=body.ex_date, kind="rename", value=1.0,
                                    target=renamed, source="manual"))
        _remember_instrument(session, renamed, body.continues_name)
    session.commit()
    _poke(request)
    return {"symbol": parent, "new_symbol": child, "continues_as": renamed}


class ResetIn(BaseModel):
    confirm: str = Field(max_length=20, description='Must be exactly "RESET"')
    credentials: bool = Field(default=False, description="Also remove saved API keys and broker logins")


@router.post("/reset")
async def reset_everything(body: ResetIn, request: Request):
    """Empties the whole ledger database: trades, corporate actions, holdings
    records, wealth items, bonds, watchlist, history, news, memos, price cache and
    settings. Saved API keys and broker logins (in the system keychain) are
    removed only when `credentials` is true. Nothing is sent to any broker."""
    if body.confirm != "RESET":
        raise HTTPException(status_code=400, detail='Type RESET to confirm; nothing was changed')
    from app.db.models import Base

    def wipe() -> None:
        with request.app.state.sessionmaker() as s:
            for table in reversed(Base.metadata.sorted_tables):
                s.execute(table.delete())
            s.commit()

    await asyncio.to_thread(wipe)
    if body.credentials:
        state = request.app.state
        for store in (state.token_store, state.gemini_store):
            await asyncio.to_thread(store.clear)
        for source in state.sources.values():
            await asyncio.to_thread(source.clear)
    await restart_feed(request.app)
    _poke(request)
    return {"reset": True, "credentials_removed": body.credentials}


@router.delete("/corporate-actions/{action_id}")
def remove_action(action_id: int, request: Request, session: Session = Depends(get_session)):
    """Removes an action entered by hand (a demerger takes its rename with it).
    Actions from Yahoo or BSE come back on the next refresh, so they stay."""
    action = session.get(CorporateAction, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="No such corporate action")
    if action.source != "manual":
        raise HTTPException(status_code=400, detail=f"Only actions entered by hand can be removed; this one is from {action.source}")
    if action.kind == "demerger":
        for r in session.scalars(select(CorporateAction).where(
                CorporateAction.symbol == action.symbol, CorporateAction.ex_date == action.ex_date,
                CorporateAction.kind == "rename", CorporateAction.source == "manual")):
            session.delete(r)
    session.delete(action)
    session.commit()
    _poke(request)
    return {"deleted": action_id}


@router.post("/corporate-actions", status_code=201)
def add_action(body: ActionIn, request: Request, session: Session = Depends(get_session)):
    """Manual entry, mainly for bonus issues Yahoo has not recorded."""
    family = ("split", "bonus") if body.kind in ("split", "bonus") else ("dividend",)
    clash = session.scalar(
        select(CorporateAction).where(
            CorporateAction.symbol == body.symbol,
            CorporateAction.ex_date == body.ex_date,
            CorporateAction.kind.in_(family),
        )
    )
    if clash:
        raise HTTPException(
            status_code=409,
            detail=f"A {clash.kind} for {body.symbol} on {body.ex_date} already exists "
                   f"(source: {clash.source}); adding another would double-count it",
        )
    action = CorporateAction(symbol=body.symbol, ex_date=body.ex_date, kind=body.kind,
                             value=body.value, source="manual")
    session.add(action)
    session.commit()
    _poke(request)
    return {"id": action.id}


# ---------------------------------------------------------------- AI insight

class ApiKeyIn(BaseModel):
    key: str = Field(min_length=20, max_length=512)


def _memo_window(session: Session) -> tuple[str, Memo | None, datetime | None]:
    """(frequency, latest memo, when the next new memo may be generated)."""
    frequency = service.get_settings(session)["insight_frequency"]
    latest = session.scalars(select(Memo).order_by(Memo.created_at.desc()).limit(1)).first()
    next_at = latest.created_at + timedelta(seconds=config.INSIGHT_WINDOWS[frequency]) if latest else None
    return frequency, latest, next_at if next_at and next_at > datetime.now() else None


def _insight_state(request: Request) -> dict:
    store = request.app.state.gemini_store
    with request.app.state.sessionmaker() as session:
        frequency, latest, next_at = _memo_window(session)
    return {"configured": store.get() is not None, "source": store.source(),
            "model": config.gemini_model(), "frequency": frequency,
            "last_at": latest.created_at.isoformat() if latest else None,
            "next_at": next_at.isoformat() if next_at else None}


def _memo_json(m: Memo, cached: bool = False, next_at: datetime | None = None) -> dict:
    return {"id": m.id, "created_at": m.created_at.isoformat(), "model": m.model, "text": m.text,
            "payload": json.loads(m.payload), "unverified_numbers": json.loads(m.unverified),
            "cached": cached, "next_at": next_at.isoformat() if next_at else None}


@router.get("/insight")
def insight_status(request: Request):
    return _insight_state(request)


@router.put("/insight/key")
def save_insight_key(body: ApiKeyIn, request: Request):
    key = body.key.strip()
    if any(c.isspace() for c in key):
        raise HTTPException(status_code=400, detail="That does not look like an API key (it contains spaces)")
    try:
        request.app.state.gemini_store.set(key)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _insight_state(request)


@router.delete("/insight/key")
def remove_insight_key(request: Request):
    request.app.state.gemini_store.clear()
    return _insight_state(request)


def _wealth_for_ai(session: Session, data: dict) -> dict:
    by_class: dict[str, float] = {}
    for h in data["holdings"]:
        if h.get("value"):
            by_class[h.get("asset_class") or "equity"] = by_class.get(h.get("asset_class") or "equity", 0.0) + h["value"]
    from app.quant import cashflow

    return wealth_math.summary(session.scalars(select(WealthItem)).all(), data["portfolio_value"] or 0.0, by_class,
                               cashflow.balance(session)["balance"])


@router.get("/insight/preview")
def insight_preview(session: Session = Depends(get_session)):
    """Exactly what would be sent to the model, so the user can inspect it first."""
    data = service.compute(session, refresh=False)
    if not data["metrics"]:
        raise HTTPException(status_code=409, detail="No risk metrics yet. Import trades and refresh prices first.")
    return memo_ai.build_payload(data, _wealth_for_ai(session, data))


@router.post("/insight/memo")
def create_memo(request: Request, session: Session = Depends(get_session)):
    """Sends the locally computed risk figures to Gemini and stores the memo it writes."""
    api_key = request.app.state.gemini_store.get()
    if not api_key:
        raise HTTPException(status_code=409, detail="No Gemini API key saved.")
    # At most one new memo per hour (or per day): inside the window, the latest
    # memo is returned again and Gemini is not called.
    _, latest, next_at = _memo_window(session)
    if latest is not None and next_at is not None:
        return _memo_json(latest, cached=True, next_at=next_at)
    data = service.compute(session, refresh=False)
    if not data["metrics"]:
        raise HTTPException(status_code=409, detail="No risk metrics yet. Import trades and refresh prices first.")
    payload = memo_ai.build_payload(data, _wealth_for_ai(session, data))
    model = config.gemini_model()
    try:
        text = request.app.state.memo_generator(api_key, model, memo_ai.SYSTEM_INSTRUCTION, payload)
    except InsightError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    row = Memo(created_at=datetime.now(), model=model, payload=json.dumps(payload), text=text,
               unverified=json.dumps(memo_ai.unverified_numbers(text, payload)))
    session.add(row)
    session.commit()
    return _memo_json(row, next_at=_memo_window(session)[2])


@router.get("/insight/memos")
def list_memos(limit: int = Query(20, ge=1, le=100), session: Session = Depends(get_session)):
    rows = session.scalars(select(Memo).order_by(Memo.id.desc()).limit(limit)).all()
    return [_memo_json(m) for m in rows]

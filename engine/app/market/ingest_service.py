"""Automated ingestion and resumable backfill manager for BSE Bhavcopy (all 10
segments) and AMFI NAVAll.txt + historical NAV reports.

Design invariants:
  * All writes go exclusively to the separate `market_archive.sqlite3`.
  * Historical rows are never wiped or overwritten (`ON CONFLICT DO NOTHING`).
  * Background auto-sync covers the latest 90 days while the app runs; deeper
    backfills (>90 days) run only when explicitly triggered from Settings.
  * Every HTTP request is strictly read-only GET with polite throttling and
    injectable `fetch_bytes` for deterministic offline tests.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.brokers import http
from app.brokers.base import BrokerError
from app.db.market_archive import (
    AmfiAmc,
    IngestCalendar,
    IngestRun,
    insert_amfi_nav_rows,
    insert_bse_rows,
    record_calendar,
    upsert_amfi_amcs,
)
from app.market.parsers.amfi_nav import (
    AMFI_DEFAULT_AMCS,
    AMFI_HEADERS,
    AMFI_MAX_WINDOW_DAYS,
    AMFI_NAV_URLS,
    AMFI_PAGE_URL,
    build_history_url,
    parse_amfi_html,
    parse_nav_text,
    split_date_windows,
)
from app.market.parsers.bse_bhavcopy import (
    BSE_HEADERS,
    BSE_SEGMENT_IDS,
    BSE_SEGMENTS,
    candidate_urls,
    parse_bhavcopy_bytes,
)

log = logging.getLogger(__name__)

BytesFetcher = Callable[[str, dict[str, str] | None, float], bytes]


def _default_fetch(url: str, headers: dict[str, str] | None = None, timeout: float = 30.0) -> bytes:
    return http.get_bytes(url, headers=headers, timeout=timeout, retries=1, backoff=0.6)


def _trading_weekdays(start: date, end: date) -> list[date]:
    """Weekdays in `[start, end]`, newest first so recent data lands immediately."""
    days: list[date] = []
    cur = end
    while cur >= start:
        if cur.weekday() < 5:  # Mon..Fri
            days.append(cur)
        cur -= timedelta(days=1)
    return days


class ArchiveIngestManager:
    """Coordinates automated 90-day catch-up syncs and manual historical backfills."""

    def __init__(
        self,
        archive_sessionmaker: sessionmaker,
        *,
        fetcher: BytesFetcher | None = None,
        throttle_sec: float = 0.15,
    ):
        self._sm = archive_sessionmaker
        self._fetch: BytesFetcher = fetcher or _default_fetch
        self._throttle = max(0.0, throttle_sec)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "kind": None,
            "run_id": None,
            "sources": [],
            "segments": [],
            "start_date": None,
            "end_date": None,
            "items_total": 0,
            "items_done": 0,
            "rows_inserted": 0,
            "current_task": "",
            "started_at": None,
            "finished_at": None,
            "last_error": None,
        }
        self._seed_amcs()

    def _seed_amcs(self) -> None:
        with self._sm() as session:
            count = session.query(AmfiAmc).count()
            if count == 0:
                upsert_amfi_amcs(session, AMFI_DEFAULT_AMCS)
                session.commit()

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._state["running"])

    def progress(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def request_stop(self) -> bool:
        self._stop_event.set()
        return self.is_running

    # ---------------------------------------------------------------- atomic single-source helpers

    def refresh_amfi_amc_catalog(self) -> list[dict[str, str]]:
        """Optionally refreshes the AMC list from AMFI's nav-download HTML page."""
        try:
            raw = self._fetch(AMFI_PAGE_URL, AMFI_HEADERS, 20.0)
            parsed = parse_amfi_html(raw.decode("utf-8", errors="replace"))
            amcs = parsed["amcs"]
        except Exception:
            amcs = list(AMFI_DEFAULT_AMCS)
        with self._sm() as session:
            upsert_amfi_amcs(session, amcs)
            session.commit()
        return amcs

    def _known_amcs(self, session: Session) -> list[dict[str, str]]:
        rows = session.scalars(select(AmfiAmc).order_by(AmfiAmc.mf_name)).all()
        if rows:
            return [{"mfId": r.mf_id, "mfName": r.mf_name} for r in rows]
        upsert_amfi_amcs(session, AMFI_DEFAULT_AMCS)
        session.commit()
        return list(AMFI_DEFAULT_AMCS)

    def sync_amfi_latest(self, report_key: str = "navall") -> dict[str, Any]:
        """Downloads and ingests AMFI's latest NAV text report (`NAVAll.txt` by default)."""
        url = AMFI_NAV_URLS.get(report_key, AMFI_NAV_URLS["navall"])
        today = date.today()
        try:
            raw = self._fetch(url, AMFI_HEADERS, 45.0)
            parsed = parse_nav_text(raw, source=report_key)
        except Exception as exc:
            with self._sm() as session:
                record_calendar(session, "amfi", report_key, today, status="error", source_url=url, error=str(exc))
                session.commit()
            return {"source": "amfi", "report": report_key, "status": "error", "error": str(exc), "rows_inserted": 0}

        with self._sm() as session:
            inserted = insert_amfi_nav_rows(session, parsed["records"], source=report_key)
            cal_date = date.fromisoformat(parsed["max_date"]) if parsed["max_date"] else today
            record_calendar(
                session,
                "amfi",
                report_key,
                cal_date,
                status="ok",
                rows_parsed=parsed["rows_parsed"],
                rows_inserted=inserted,
                source_url=url,
            )
            session.commit()

        return {
            "source": "amfi",
            "report": report_key,
            "status": "ok",
            "rows_parsed": parsed["rows_parsed"],
            "rows_inserted": inserted,
            "schemes_seen": parsed["schemes_seen"],
            "min_date": parsed["min_date"],
            "max_date": parsed["max_date"],
        }

    def sync_amfi_history_window(
        self,
        mf_id: str,
        start_date: date,
        end_date: date,
        *,
        scheme_type: str | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """Downloads one <=90-day AMFI historical NAV window for a single AMC (`mf_id`)."""
        seg_key = f"mf:{mf_id}:{start_date.isoformat()}"
        if not force:
            with self._sm() as session:
                existing = session.get(IngestCalendar, ("amfi_history", seg_key, end_date))
                if existing and existing.status in ("ok", "not_found"):
                    return {"status": "skipped", "mf_id": mf_id, "rows_inserted": 0}

        url = build_history_url(mf_id, start_date, end_date, scheme_type=scheme_type)
        try:
            raw = self._fetch(url, AMFI_HEADERS, 45.0)
            parsed = parse_nav_text(raw, source="history_report", mf_id=mf_id)
        except Exception as exc:
            with self._sm() as session:
                record_calendar(
                    session, "amfi_history", seg_key, end_date,
                    status="error", source_url=url, error=str(exc),
                )
                session.commit()
            return {"status": "error", "mf_id": mf_id, "error": str(exc), "rows_inserted": 0}

        with self._sm() as session:
            if parsed["rows_parsed"] == 0:
                record_calendar(
                    session, "amfi_history", seg_key, end_date,
                    status="not_found", rows_parsed=0, rows_inserted=0, source_url=url,
                )
                session.commit()
                return {"status": "not_found", "mf_id": mf_id, "rows_inserted": 0}

            inserted = insert_amfi_nav_rows(session, parsed["records"], source="history_report")
            record_calendar(
                session, "amfi_history", seg_key, end_date,
                status="ok", rows_parsed=parsed["rows_parsed"], rows_inserted=inserted, source_url=url,
            )
            session.commit()
            return {
                "status": "ok",
                "mf_id": mf_id,
                "rows_parsed": parsed["rows_parsed"],
                "rows_inserted": inserted,
            }

    def sync_bse_segment_date(
        self,
        segment: str,
        trade_date: date,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        """Fetches & archives one `(segment, trade_date)` BSE Bhavcopy copy."""
        if segment not in BSE_SEGMENTS:
            raise ValueError(f"Unknown BSE segment: {segment}")
        if trade_date.weekday() >= 5:
            return {"segment": segment, "trade_date": trade_date.isoformat(), "status": "weekend", "rows_inserted": 0}

        urls = candidate_urls(segment, trade_date)
        primary_url = urls[0] if urls else ""

        if not force:
            with self._sm() as session:
                existing = session.get(IngestCalendar, ("bse", segment, trade_date))
                if existing and existing.status == "ok":
                    return {
                        "segment": segment,
                        "trade_date": trade_date.isoformat(),
                        "status": "skipped",
                        "rows_inserted": 0,
                    }
                # Only skip a cached holiday/not_found/zero_rows when it was checked against
                # the current primary URL — if the URL pattern changed, retry automatically.
                if (
                    existing
                    and existing.status in ("holiday", "not_found", "zero_rows")
                    and existing.source_url == primary_url
                ):
                    return {
                        "segment": segment,
                        "trade_date": trade_date.isoformat(),
                        "status": "skipped",
                        "rows_inserted": 0,
                    }

        last_err = ""
        all_404 = True
        got_zero_rows = False
        zero_url = ""

        for url in urls:
            try:
                raw = self._fetch(url, BSE_HEADERS, 30.0)
                parsed = parse_bhavcopy_bytes(segment, raw, trade_date, source_file=url.rsplit("/", 1)[-1])
                if parsed["rows_parsed"] == 0:
                    got_zero_rows = True
                    zero_url = zero_url or url
                    continue
                with self._sm() as session:
                    inserted = insert_bse_rows(session, parsed["records"])
                    record_calendar(
                        session,
                        "bse",
                        segment,
                        trade_date,
                        status="ok",
                        rows_parsed=parsed["rows_parsed"],
                        rows_inserted=inserted,
                        source_url=url,
                    )
                    session.commit()
                return {
                    "segment": segment,
                    "trade_date": trade_date.isoformat(),
                    "status": "ok",
                    "rows_parsed": parsed["rows_parsed"],
                    "rows_inserted": inserted,
                    "source_url": url,
                }
            except BrokerError as exc:
                last_err = str(exc)
                if exc.status not in (404, 410):
                    all_404 = False
            except Exception as exc:
                last_err = str(exc)
                all_404 = False

        # Distinguish confirmed zero-trade days (HTTP 200 header-only CSV like 311-byte
        # EGR/Currency files) from 404s; never permanently mark today as not_found.
        if got_zero_rows:
            cal_status = "zero_rows"
        elif all_404 and trade_date < date.today():
            cal_status = "not_found"
        else:
            cal_status = "error"
        with self._sm() as session:
            record_calendar(
                session,
                "bse",
                segment,
                trade_date,
                status=cal_status,
                rows_parsed=0,
                rows_inserted=0,
                source_url=primary_url,
                error="" if cal_status in ("not_found", "zero_rows") else last_err,
            )
            session.commit()
        return {
            "segment": segment,
            "trade_date": trade_date.isoformat(),
            "status": cal_status,
            "error": last_err if cal_status == "error" else "",
            "rows_inserted": 0,
        }

    # ---------------------------------------------------------------- manual file ingestion

    def ingest_uploaded_file(
        self,
        source: str,
        raw_bytes: bytes,
        *,
        segment: str = "equity",
        trade_date: date | None = None,
        filename: str = "",
    ) -> dict[str, Any]:
        """Ingests a locally uploaded BSE Bhavcopy CSV/ZIP or AMFI NAVAll/history TXT file."""
        src = source.strip().lower()
        if src == "bse":
            td = trade_date or date.today()
            parsed = parse_bhavcopy_bytes(segment, raw_bytes, td, source_file=filename or "upload")
            with self._sm() as session:
                inserted = insert_bse_rows(session, parsed["records"])
                record_calendar(
                    session, "bse", segment, td, status="ok",
                    rows_parsed=parsed["rows_parsed"], rows_inserted=inserted,
                    source_url=f"upload://{filename or 'file'}",
                )
                session.commit()
            return {
                "source": "bse",
                "segment": segment,
                "trade_date": td.isoformat(),
                "rows_parsed": parsed["rows_parsed"],
                "rows_inserted": inserted,
                "columns": parsed["columns"],
            }

        if src == "amfi":
            parsed = parse_nav_text(raw_bytes, source="manual_import")
            with self._sm() as session:
                inserted = insert_amfi_nav_rows(session, parsed["records"], source="manual_import")
                cal_dt = date.fromisoformat(parsed["max_date"]) if parsed["max_date"] else date.today()
                record_calendar(
                    session, "amfi", "manual_import", cal_dt, status="ok",
                    rows_parsed=parsed["rows_parsed"], rows_inserted=inserted,
                    source_url=f"upload://{filename or 'file'}",
                )
                session.commit()
            return {
                "source": "amfi",
                "rows_parsed": parsed["rows_parsed"],
                "rows_inserted": inserted,
                "schemes_seen": parsed["schemes_seen"],
                "min_date": parsed["min_date"],
                "max_date": parsed["max_date"],
            }

        raise ValueError("source must be 'bse' or 'amfi'")

    # ---------------------------------------------------------------- job orchestration

    def _run_job(
        self,
        *,
        kind: str,
        sources: list[str],
        segments: list[str],
        start_date: date,
        end_date: date,
        amfi_mf_ids: list[str] | None = None,
        include_amfi_history: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Executes a sync or backfill job synchronously (called in a worker thread)."""
        clean_sources = [s for s in sources if s in ("bse", "amfi")]
        clean_segments = [s for s in segments if s in BSE_SEGMENTS] if "bse" in clean_sources else []

        with self._sm() as session:
            amcs = self._known_amcs(session)
            if amfi_mf_ids:
                wanted_ids = {str(x).strip() for x in amfi_mf_ids}
                amcs = [a for a in amcs if a["mfId"] in wanted_ids]

        bse_days = _trading_weekdays(start_date, end_date) if "bse" in clean_sources else []
        amfi_windows = (
            split_date_windows(start_date, end_date, AMFI_MAX_WINDOW_DAYS)
            if ("amfi" in clean_sources and include_amfi_history)
            else []
        )

        total_items = (
            (1 if "amfi" in clean_sources else 0)
            + len(bse_days) * len(clean_segments)
            + len(amfi_windows) * len(amcs)
        )

        run_id: int | None = None
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        with self._sm() as session:
            run = IngestRun(
                kind=kind,
                sources_json=json.dumps(clean_sources),
                start_date=start_date,
                end_date=end_date,
                status="running",
                items_total=total_items,
                items_done=0,
                rows_inserted=0,
                errors_json="[]",
                started_at=now,
            )
            session.add(run)
            session.commit()
            run_id = run.id

        with self._lock:
            self._state.update({
                "running": True,
                "kind": kind,
                "run_id": run_id,
                "sources": clean_sources,
                "segments": clean_segments,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "items_total": total_items,
                "items_done": 0,
                "rows_inserted": 0,
                "current_task": "Starting...",
                "started_at": now.isoformat(),
                "finished_at": None,
                "last_error": None,
            })

        errors: list[str] = []
        done = 0
        total_inserted = 0

        def _tick(task_label: str, added: int = 0, err: str | None = None) -> None:
            nonlocal done, total_inserted
            done += 1
            total_inserted += added
            if err:
                errors.append(err)
            with self._lock:
                self._state["items_done"] = done
                self._state["rows_inserted"] = total_inserted
                self._state["current_task"] = task_label
                if err:
                    self._state["last_error"] = err
            if run_id is not None and (done % 10 == 0 or done == total_items):
                with self._sm() as s:
                    r = s.get(IngestRun, run_id)
                    if r is not None:
                        r.items_done = done
                        r.rows_inserted = total_inserted
                        r.errors_json = json.dumps(errors[-50:])
                        s.commit()

        final_status = "completed"
        try:
            # 1. Latest AMFI NAVAll.txt snapshot first (1 fast request covering all active schemes)
            if "amfi" in clean_sources and not self._stop_event.is_set():
                with self._lock:
                    self._state["current_task"] = "AMFI NAVAll.txt (latest)"
                res = self.sync_amfi_latest("navall")
                _tick("AMFI NAVAll.txt", res.get("rows_inserted", 0), res.get("error"))

            # 2. BSE Bhavcopy across all requested segments (newest dates first)
            for td in bse_days:
                if self._stop_event.is_set():
                    final_status = "stopped"
                    break
                for seg in clean_segments:
                    if self._stop_event.is_set():
                        final_status = "stopped"
                        break
                    label = f"BSE {BSE_SEGMENTS[seg]['label']} ({td.isoformat()})"
                    with self._lock:
                        self._state["current_task"] = label
                    res = self.sync_bse_segment_date(seg, td, force=force)
                    _tick(label, res.get("rows_inserted", 0), res.get("error") or None)
                    if res.get("status") not in ("skipped", "weekend") and self._throttle:
                        time.sleep(self._throttle)

            # 3. AMFI historical NAV chunks (<= 90 days per window, per AMC)
            if final_status == "completed" and amfi_windows:
                for w_start, w_end in amfi_windows:
                    if self._stop_event.is_set():
                        final_status = "stopped"
                        break
                    for amc in amcs:
                        if self._stop_event.is_set():
                            final_status = "stopped"
                            break
                        label = f"AMFI {amc['mfName']} ({w_start.isoformat()}..{w_end.isoformat()})"
                        with self._lock:
                            self._state["current_task"] = label
                        res = self.sync_amfi_history_window(amc["mfId"], w_start, w_end, force=force)
                        _tick(label, res.get("rows_inserted", 0), res.get("error") or None)
                        if res.get("status") != "skipped" and self._throttle:
                            time.sleep(self._throttle)
        except Exception as exc:
            log.exception("Archive ingestion job failed")
            final_status = "failed"
            errors.append(str(exc))
            with self._lock:
                self._state["last_error"] = str(exc)
        finally:
            finished = datetime.now(timezone.utc).replace(tzinfo=None)
            if run_id is not None:
                with self._sm() as s:
                    r = s.get(IngestRun, run_id)
                    if r is not None:
                        r.status = final_status
                        r.items_done = done
                        r.rows_inserted = total_inserted
                        r.errors_json = json.dumps(errors[-50:])
                        r.finished_at = finished
                        s.commit()
            with self._lock:
                self._state["running"] = False
                self._state["finished_at"] = finished.isoformat()
                self._state["current_task"] = final_status

        return self.progress()

    def start_background_job(
        self,
        *,
        kind: str = "backfill",
        sources: list[str] | None = None,
        segments: list[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        amfi_mf_ids: list[str] | None = None,
        include_amfi_history: bool = True,
        force: bool = False,
    ) -> dict[str, Any]:
        """Launches a sync or historical backfill on a daemon thread (non-blocking)."""
        with self._lock:
            if self._state["running"]:
                return {"started": False, "reason": "An archive job is already running", "progress": dict(self._state)}
            self._stop_event.clear()
            self._state["running"] = True
            self._state["kind"] = kind

        end = end_date or date.today()
        start = start_date or (end - timedelta(days=90))
        srcs = sources or ["bse", "amfi"]
        segs = segments or list(BSE_SEGMENT_IDS)

        def _target() -> None:
            self._run_job(
                kind=kind,
                sources=srcs,
                segments=segs,
                start_date=start,
                end_date=end,
                amfi_mf_ids=amfi_mf_ids,
                include_amfi_history=include_amfi_history,
                force=force,
            )

        t = threading.Thread(target=_target, name=f"archive-{kind}", daemon=True)
        self._worker = t
        t.start()
        return {"started": True, "progress": self.progress()}

    def run_auto_90d_sync(
        self,
        *,
        days: int = 90,
        segments: list[str] | None = None,
        include_amfi_history: bool = True,
    ) -> dict[str, Any]:
        """Runs the automatic rolling 90-day catch-up synchronously (called by scheduler)."""
        with self._lock:
            if self._state["running"]:
                return {"skipped": True, "reason": "already_running"}
            self._stop_event.clear()
            self._state["running"] = True
            self._state["kind"] = "auto_90d"
        end = date.today()
        start = end - timedelta(days=max(1, min(days, 90)))
        return self._run_job(
            kind="auto_90d",
            sources=["bse", "amfi"],
            segments=segments or list(BSE_SEGMENT_IDS),
            start_date=start,
            end_date=end,
            include_amfi_history=include_amfi_history,
            force=False,
        )

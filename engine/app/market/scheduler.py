"""Background scheduler that automatically keeps the latest 90 days of BSE
Bhavcopy (all 10 segments) and AMFI NAVAll / 90-day NAV history synced while
the app is running.

Deeper historical backfills (>90 days) are NEVER run automatically — users
trigger them explicitly from Settings -> Data -> Market Data Archive.
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy.orm import sessionmaker

from app.market.ingest_service import ArchiveIngestManager
from app.quant import service

log = logging.getLogger(__name__)


class ArchiveScheduler:
    def __init__(
        self,
        ledger_sessionmaker: sessionmaker,
        manager: ArchiveIngestManager,
        *,
        startup_delay_sec: float = 20.0,
        interval_sec: float = 6 * 3600.0,
    ):
        self._ledger_sm = ledger_sessionmaker
        self._manager = manager
        self._startup_delay = startup_delay_sec
        self._interval = interval_sec
        self._task: asyncio.Task | None = None

    def _auto_config(self) -> tuple[bool, int]:
        try:
            with self._ledger_sm() as session:
                s = service.get_settings(session)
                enabled = bool(s.get("archive_auto_sync", True))
                days = int(s.get("archive_auto_days", 90) or 90)
                return enabled, max(1, min(days, 90))
        except Exception:
            return True, 90

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="archive-auto-90d")

    async def stop(self) -> None:
        self._manager.request_stop()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        try:
            if self._startup_delay > 0:
                await asyncio.sleep(self._startup_delay)
            while True:
                enabled, days = await asyncio.to_thread(self._auto_config)
                if enabled and not self._manager.is_running:
                    try:
                        log.info("Archive scheduler: starting background %d-day catch-up sync", days)
                        await asyncio.to_thread(self._manager.run_auto_90d_sync, days=days)
                    except Exception as exc:
                        log.warning("Archive background sync failed: %s", exc)
                await asyncio.sleep(self._interval)
        except asyncio.CancelledError:
            self._manager.request_stop()
            raise

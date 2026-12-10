"""Parsers and normalized JSON mappers for BSE Bhavcopy (all 10 segments) and AMFI NAV reports."""
from __future__ import annotations

from app.market.parsers.amfi_nav import (
    AMFI_DEFAULT_AMCS,
    AMFI_HISTORY_URL,
    AMFI_MAX_WINDOW_DAYS,
    AMFI_NAV_URLS,
    AMFI_SCHEME_TYPES,
    build_history_url,
    parse_amfi_html,
    parse_nav_text,
    split_date_windows,
)
from app.market.parsers.bse_bhavcopy import (
    BSE_SEGMENT_IDS,
    BSE_SEGMENTS,
    candidate_urls,
    parse_bhavcopy_bytes,
    parse_bse_html,
)

__all__ = [
    "AMFI_DEFAULT_AMCS",
    "AMFI_HISTORY_URL",
    "AMFI_MAX_WINDOW_DAYS",
    "AMFI_NAV_URLS",
    "AMFI_SCHEME_TYPES",
    "BSE_SEGMENTS",
    "BSE_SEGMENT_IDS",
    "build_history_url",
    "candidate_urls",
    "parse_amfi_html",
    "parse_bhavcopy_bytes",
    "parse_bse_html",
    "parse_nav_text",
    "split_date_windows",
]

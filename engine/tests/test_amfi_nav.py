"""Tests for AMFI HTML parser, 90-day chunking, NAVAll/history parsing, and archive writes."""
from __future__ import annotations

from datetime import date

import pytest

from app.db.market_archive import AmfiNavRow, AmfiScheme, insert_amfi_nav_rows, make_archive_sessionmaker
from app.market.parsers.amfi_nav import (
    AMFI_DEFAULT_AMCS,
    AMFI_MAX_WINDOW_DAYS,
    build_history_url,
    parse_amfi_html,
    parse_nav_text,
    split_date_windows,
)

SAMPLE_AMFI_HTML = r"""
<html><body>
<a href="https://portal.amfiindia.com/spages/NAVAll.txt">Complete NAV Report</a>
<a href="https://portal.amfiindia.com/spages/NAVOpen.txt">Open Ended NAV Report</a>
<a href="https://portal.amfiindia.com/spages/NAVClose.txt">Close Ended NAV Report</a>
<a href="https://portal.amfiindia.com/spages/NAVInterval.txt">Interval Fund NAV Report</a>
<p>Note : One can download historical NAV for a maximum period of 90 days at a time</p>
<script>self.__next_f.push([1,"5:[\"$\",\"$L19\",null,{\"data\":[{\"mfId\":\"64\",\"mfName\":\"PPFAS Mutual Fund\"},{\"mfId\":\"22\",\"mfName\":\"SBI Mutual Fund\"},{\"mfId\":\"56\",\"mfName\":\"L\u0026T Mutual Fund\"}]}]\n"])</script>
</body></html>
"""

SAMPLE_NAVALL_TXT = """\
Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date

Open Ended Schemes(Equity Scheme - Flexi Cap Fund)

PPFAS Mutual Fund
122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;85.4321;01-Dec-2026
122640;INF879O01019;-;Parag Parikh Flexi Cap Fund - Regular Plan - Growth;78.1200;01-Dec-2026
999999;-;-;Broken Scheme;N.A.;01-Dec-2026
"""

SAMPLE_HISTORY_TXT = """\
Scheme Code;Scheme Name;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;Repurchase Price;Sale Price;Date

Open Ended Schemes ( Equity Scheme - Flexi Cap Fund )

PPFAS Mutual Fund
122639;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;INF879O01027;;84.1000;84.1000;84.1000;28-Nov-2026
122639;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;INF879O01027;;85.4321;;85.4321;01-Dec-2026
"""


def test_parse_amfi_html_extracts_links_and_amcs():
    out = parse_amfi_html(SAMPLE_AMFI_HTML)
    assert out["report_links"]["navall"] == "https://portal.amfiindia.com/spages/NAVAll.txt"
    assert out["report_links"]["navopen"] == "https://portal.amfiindia.com/spages/NAVOpen.txt"
    assert out["report_links"]["navclose"] == "https://portal.amfiindia.com/spages/NAVClose.txt"
    assert out["report_links"]["navinterval"] == "https://portal.amfiindia.com/spages/NAVInterval.txt"
    assert out["max_window_days"] == 90
    assert {"mfId": "64", "mfName": "PPFAS Mutual Fund"} in out["amcs"]
    assert {"mfId": "56", "mfName": "L&T Mutual Fund"} in out["amcs"]
    assert len(AMFI_DEFAULT_AMCS) == 84


def test_split_date_windows_enforces_90_day_limit_and_url():
    windows = split_date_windows(date(2026, 1, 1), date(2026, 12, 1))
    assert len(windows) == 4
    for s, e in windows:
        assert (e - s).days < AMFI_MAX_WINDOW_DAYS
    assert windows[0][1] == date(2026, 12, 1)
    assert windows[-1][0] == date(2026, 1, 1)

    url = build_history_url("64", date(2026, 1, 1), date(2026, 3, 31), scheme_type="1")
    assert "mf=64" in url and "tp=1" in url and "frmdt=01-Jan-2026" in url and "todt=31-Mar-2026" in url


def test_parse_navall_and_historical_text_and_idempotent_store():
    p1 = parse_nav_text(SAMPLE_NAVALL_TXT, source="navall")
    assert p1["rows_parsed"] == 2
    assert p1["rows_skipped"] == 1
    assert p1["records"][0]["fund_house"] == "PPFAS Mutual Fund"
    assert p1["records"][0]["scheme_category"] == "Equity Scheme - Flexi Cap Fund"
    assert p1["records"][0]["isin_growth"] == "INF879O01027"
    assert p1["records"][0]["isin_reinv"] == ""

    p2 = parse_nav_text(SAMPLE_HISTORY_TXT, source="history_report", mf_id="64")
    assert p2["rows_parsed"] == 2
    assert p2["records"][0]["repurchase_price"] == 84.1

    sm = make_archive_sessionmaker("sqlite:///:memory:")
    with sm() as s:
        n1 = insert_amfi_nav_rows(s, p1["records"], source="navall")
        s.commit()
        assert n1 == 2

        # Historical import overlaps on 01-Dec-2026 -> only 28-Nov-2026 is newly inserted
        n2 = insert_amfi_nav_rows(s, p2["records"], source="history_report")
        s.commit()
        assert n2 == 1

        scheme = s.get(AmfiScheme, "122639")
        assert scheme is not None
        assert scheme.first_nav_date == date(2026, 11, 28)
        assert scheme.last_nav_date == date(2026, 12, 1)
        assert scheme.latest_nav == pytest.approx(85.4321)
        assert s.get(AmfiNavRow, ("122639", date(2026, 11, 28))).nav == pytest.approx(84.1)

"""Tests for BSE Bhavcopy URL resolution, multi-format parsing, and non-destructive archival."""
from __future__ import annotations

import io
import zipfile
from datetime import date

import pytest
from sqlalchemy import select

from app.db.market_archive import BseBhavcopyRow, BseInstrument, insert_bse_rows, make_archive_sessionmaker
from app.market.parsers.bse_bhavcopy import (
    BSE_SEGMENT_IDS,
    BSE_SEGMENTS,
    candidate_urls,
    parse_bhavcopy_bytes,
    parse_bse_html,
)

UDIFF_EQUITY_CSV = """\
TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,FinInstrmNm,CustomExtra
2026-12-01,2026-12-01,CM,BSE,STK,500325,INE002A01018,RELIANCE,A,1290.0,1310.5,1285.0,1305.25,1304.0,1288.5,1500000,1950000000,45000,RELIANCE INDUSTRIES LTD,EXTRA1
2026-12-01,2026-12-01,CM,BSE,STK,532540,INE467B01029,TCS,A,4100.0,4150.0,4080.0,4125.0,4124.0,4095.0,500000,2060000000,22000,TATA CONSULTANCY SERVICES LTD,EXTRA2
"""

LEGACY_EQUITY_CSV = """\
SC_CODE,SC_NAME,SC_GROUP,SC_TYPE,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,NO_TRADES,NO_OF_SHRS,NET_TURNOV,ISIN_CODE
500325,RELIANCE IND,A,Q,2400.0,2450.0,2390.0,2440.5,2440.0,2395.0,12000,300000,730000000,INE002A01018
"""

DERIVATIVES_CSV = """\
TradDt,FinInstrmTp,FinInstrmId,TckrSymb,XpryDt,StrkPric,OptnTp,OpnPric,HghPric,LwPric,ClsPric,SttlmPric,OpnIntrst,TtlTradgVol
2026-12-01,OPTIDX,881234,SENSEX,2026-12-25,80000,CE,250.0,310.0,220.0,295.0,296.0,125000,45000
2026-12-01,OPTIDX,881235,SENSEX,2026-12-25,80000,PE,180.0,210.0,150.0,165.0,164.0,98000,32000
"""


def test_all_10_bse_segments_have_candidate_urls():
    assert len(BSE_SEGMENT_IDS) == 10
    expected = {
        "equity", "derivatives", "debt_clean_price", "currency_derivatives",
        "debt", "slb", "slb_new", "commodity_derivatives", "egr", "index_summary",
    }
    assert set(BSE_SEGMENTS.keys()) == expected
    for seg in BSE_SEGMENT_IDS:
        udiff_urls = candidate_urls(seg, date(2026, 12, 2))
        legacy_urls = candidate_urls(seg, date(2023, 5, 10))
        assert len(udiff_urls) >= 2
        assert len(legacy_urls) >= 2

    # Exact verified live BSE URLs from bseindia.com/markets/marketinfo/bhavcopy
    d = date(2026, 12, 2)
    assert candidate_urls("equity", d)[0] == "https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_20261202_F_0000.CSV"
    assert candidate_urls("derivatives", d)[0] == "https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_20261202_F_0000.CSV"
    assert "https://www.bseindia.com/download/BhavCopy/Derivative/MS_20261202-01.csv" in candidate_urls("derivatives", d)
    assert candidate_urls("currency_derivatives", d)[0] == "https://www.bseindia.com/bsedata/CIML_bhavcopy/BhavCopy_BSE_CD_0_0_0_20261202_F_0000.CSV"
    assert "https://www.bseindia.com/bsedata/CIML_bhavcopy/BFX_MS2_20261202.csv" in candidate_urls("currency_derivatives", d)
    assert candidate_urls("debt", d)[0] == "https://www.bseindia.com/download/BhavCopy/Debt/DEBTBHAVCOPY02122026.zip"
    assert candidate_urls("debt_clean_price", date(2024, 1, 2))[0] == "https://www.bseindia.com/download/BhavCopy/DebtClean/DB020124_C_CSV_CSV.zip"
    assert candidate_urls("slb", d)[0] == "https://www.bseindia.com/download/BhavCopy/SLB/SQ021226_CSV.ZIP"
    assert candidate_urls("slb_new", d)[0] == "https://www.bseindia.com/bsedata/SLBNEWBhavCopy/BSESLB_BhavCopy_20261202.csv"
    assert candidate_urls("commodity_derivatives", date(2026, 12, 1))[0] == "https://www.bseindia.com/download/BhavCopy/Commodity/Csv/BhavCopy_BSE_CO_0_0_0_20261201_F_0000.CSV"
    assert candidate_urls("egr", date(2026, 12, 1))[0] == "https://www.bseindia.com/download/BhavCopy/EGR/BhavCopy_BSE_EG_0_0_0_20261201_F_0000.CSV"
    assert candidate_urls("index_summary", d)[0] == "https://www.bseindia.com/bsedata/Index_Bhavcopy/INDEXSummary_02122026.csv"
    assert "EQ_ISINCODE_100523.zip" in candidate_urls("equity", date(2023, 5, 10))[0]


def test_parse_udiff_csv_and_preserve_extra_columns():
    parsed = parse_bhavcopy_bytes("equity", UDIFF_EQUITY_CSV.encode("utf-8"), date(2026, 12, 1), "udiff.csv")
    assert parsed["rows_parsed"] == 2
    rec = parsed["records"][0]
    assert rec["scrip_code"] == "500325"
    assert rec["symbol"] == "RELIANCE"
    assert rec["isin"] == "INE002A01018"
    assert rec["close"] == 1305.25
    assert rec["volume"] == 1500000.0
    assert rec["num_trades"] == 45000
    assert rec["extra"]["CustomExtra"] == "EXTRA1"


def test_parse_legacy_zip_and_derivatives_distinct_keys():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("EQ_ISINCODE_100523.CSV", LEGACY_EQUITY_CSV)
    parsed = parse_bhavcopy_bytes("equity", buf.getvalue(), date(2023, 5, 10), "EQ_ISINCODE_100523.zip")
    assert parsed["rows_parsed"] == 1
    assert parsed["records"][0]["scrip_code"] == "500325"
    assert parsed["records"][0]["isin"] == "INE002A01018"
    assert parsed["records"][0]["close"] == 2440.5

    fo = parse_bhavcopy_bytes("derivatives", DERIVATIVES_CSV.encode("utf-8"), date(2026, 12, 1))
    assert fo["rows_parsed"] == 2
    keys = {r["record_key"] for r in fo["records"]}
    assert len(keys) == 2  # CE and PE contracts never collide


def test_reject_html_error_page_and_detect_spa_shell():
    with pytest.raises(ValueError, match="HTML"):
        parse_bhavcopy_bytes("equity", b"<!DOCTYPE html><html><body>Not found</body></html>", date(2026, 12, 1))

    spa = parse_bse_html("<!DOCTYPE html><html><body><app-root></app-root></body></html>")
    assert spa["is_spa_shell"] is True
    assert len(spa["segments"]) == 10


def test_bse_insert_is_idempotent_and_preserves_history():
    sm = make_archive_sessionmaker("sqlite:///:memory:")
    parsed = parse_bhavcopy_bytes("equity", UDIFF_EQUITY_CSV.encode("utf-8"), date(2026, 12, 1))
    with sm() as s:
        first_ins = insert_bse_rows(s, parsed["records"])
        s.commit()
        assert first_ins == 2

        # Re-inserting modified close for same (segment, record_key, trade_date) must NOT overwrite
        tampered = [dict(parsed["records"][0], close=9999.0)]
        second_ins = insert_bse_rows(s, tampered)
        s.commit()
        assert second_ins == 0

        row = s.get(BseBhavcopyRow, ("equity", "500325", date(2026, 12, 1)))
        assert row is not None and row.close == 1305.25
        inst = s.get(BseInstrument, ("equity", "500325"))
        assert inst is not None and inst.isin == "INE002A01018"


def test_stale_not_found_checkpoint_retries_when_url_changes():
    from app.db.market_archive import record_calendar
    from app.market.ingest_service import ArchiveIngestManager

    sm = make_archive_sessionmaker("sqlite:///:memory:")
    td = date(2026, 12, 1)
    # Seed a stale not_found recorded against an old broken URL
    with sm() as s:
        record_calendar(
            s, "bse", "index_summary", td, status="not_found",
            source_url="https://www.bseindia.com/download/BhavCopy/Index/OLD_BROKEN.CSV",
        )
        s.commit()

    idx_csv = b"INDEX_CODE,INDEX_NAME,OPEN,HIGH,LOW,CLOSE,PREV_CLOSE,DT_TM\n16,BSE SENSEX,81000,81500,80900,81400,80950,01/12/2026 15:30:00\n"
    seen_urls: list[str] = []

    def fake_fetch(url: str, headers=None, timeout=30.0) -> bytes:
        seen_urls.append(url)
        return idx_csv

    mgr = ArchiveIngestManager(sm, fetcher=fake_fetch, throttle_sec=0.0)
    res = mgr.sync_bse_segment_date("index_summary", td)
    assert res["status"] == "ok"
    assert res["rows_inserted"] == 1
    assert seen_urls == ["https://www.bseindia.com/bsedata/Index_Bhavcopy/INDEXSummary_01122026.csv"]


def test_zero_trade_day_and_bse_api_response_parser():
    from app.market.ingest_service import ArchiveIngestManager
    from app.market.parsers.bse_bhavcopy import parse_bse_api_response

    urls = parse_bse_api_response("commodity_derivatives", {
        "dsedcudiff": [
            {"Filetype": "COM", "filename": "BhavCopy_BSE_CO_0_0_0_20261201_F_0000.CSV"},
            {"Filetype": "EGR", "filename": "BhavCopy_BSE_EG_0_0_0_20261201_F_0000.CSV"},
        ]
    })
    assert urls == ["https://www.bseindia.com/download/BhavCopy/Commodity/Csv/BhavCopy_BSE_CO_0_0_0_20261201_F_0000.CSV"]

    sm = make_archive_sessionmaker("sqlite:///:memory:")
    header_only = b"TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,ClsPric\n"
    mgr = ArchiveIngestManager(sm, fetcher=lambda url, h=None, t=30.0: header_only, throttle_sec=0.0)
    r1 = mgr.sync_bse_segment_date("egr", date(2026, 12, 1))
    assert r1["status"] == "zero_rows"
    # Second sync skips confirmed zero_rows cleanly
    r2 = mgr.sync_bse_segment_date("egr", date(2026, 12, 1))
    assert r2["status"] == "skipped"


def test_numeric_indian_ticker_maps_to_bse_and_retries_bo(monkeypatch):
    import pandas as pd
    from app.market import history, symbols

    assert symbols.to_yahoo("531540", "") == "531540.BO"
    assert symbols.to_yahoo("531540", "NSE") == "531540.BO"
    assert symbols.to_yahoo("531540", "BSE") == "531540.BO"
    assert symbols.to_yahoo("RELIANCE", "NSE") == "RELIANCE.NS"

    tried: list[str] = []

    def fake_fetch(sym: str, start: date) -> pd.DataFrame:
        tried.append(sym)
        if sym == "531540.BO":
            return pd.DataFrame(
                {"close": [10.0, 11.0], "adj_close": [10.0, 11.0], "dividend": [0.0, 0.0], "split": [0.0, 0.0]},
                index=[date(2026, 11, 1), date(2026, 11, 2)],
            )
        return pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])

    monkeypatch.setattr(history, "fetch", fake_fetch)
    frame = history.fetch_any("531540.NS", date(2026, 1, 1))
    assert tried == ["531540.NS", "531540.BO"]
    assert len(frame) == 2


def test_truncated_bo_history_falls_back_to_full_ns_series(monkeypatch):
    import pandas as pd
    from app.market import history

    tried: list[str] = []

    def fake_fetch(sym: str, start: date) -> pd.DataFrame:
        tried.append(sym)
        if sym == "MRPL.BO":
            # Simulates Yahoo returning only ~16 recent bars for a .BO listing
            return pd.DataFrame(
                {"close": [150.0, 152.0], "adj_close": [150.0, 152.0], "dividend": [0.0, 0.0], "split": [0.0, 0.0]},
                index=[date(2026, 11, 13), date(2026, 12, 8)],
            )
        if sym == "MRPL.NS":
            dates = [date(2022, 1, 3), date(2023, 6, 1), date(2024, 6, 3), date(2025, 6, 2), date(2026, 12, 8)]
            return pd.DataFrame(
                {"close": [50.0, 70.0, 200.0, 140.0, 152.0], "adj_close": [50.0, 70.0, 200.0, 140.0, 152.0],
                 "dividend": [0.0] * 5, "split": [0.0] * 5},
                index=dates,
            )
        return pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])

    monkeypatch.setattr(history, "fetch", fake_fetch)
    frame = history.fetch_any("MRPL.BO", date(2022, 1, 1))
    assert tried == ["MRPL.BO", "MRPL.NS"]
    assert len(frame) == 5
    assert frame.index.min() == date(2022, 1, 3)


def test_fetch_any_stitches_missing_dates_from_bhavcopy_sql(monkeypatch):
    import pandas as pd
    from app.market import archive_reader, history

    sm = make_archive_sessionmaker("sqlite:///:memory:")
    with sm() as s:
        insert_bse_rows(s, [
            {
                "segment": "equity", "record_key": "500109", "trade_date": date(2026, 10, 1),
                "scrip_code": "500109", "symbol": "MRPL", "isin": "INE103A01014",
                "name": "MANGALORE REFINERY", "open": 130.0, "high": 135.0, "low": 129.0, "close": 134.0,
            },
            {
                "segment": "equity", "record_key": "500109", "trade_date": date(2026, 10, 2),
                "scrip_code": "500109", "symbol": "MRPL", "isin": "INE103A01014",
                "name": "MANGALORE REFINERY", "open": 134.0, "high": 138.0, "low": 133.0, "close": 137.5,
            },
            {
                "segment": "equity", "record_key": "500109", "trade_date": date(2026, 11, 13),
                "scrip_code": "500109", "symbol": "MRPL", "isin": "INE103A01014",
                "name": "MANGALORE REFINERY", "open": 149.0, "high": 151.0, "low": 148.0, "close": 149.9,
            },
        ])
        s.commit()

    monkeypatch.setattr(archive_reader, "get_default_archive_sessionmaker", lambda: sm)

    def fake_fetch(sym: str, start: date) -> pd.DataFrame:
        if sym == "MRPL.BO":
            return pd.DataFrame(
                {"close": [150.5, 152.0], "adj_close": [150.5, 152.0], "dividend": [0.0, 0.0], "split": [0.0, 0.0]},
                index=[date(2026, 11, 13), date(2026, 12, 8)],
            )
        return pd.DataFrame(columns=["close", "adj_close", "dividend", "split"])

    monkeypatch.setattr(history, "fetch", fake_fetch)
    frame = history.fetch_any("MRPL.BO", date(2026, 1, 1), isin="INE103A01014")
    assert list(frame.index) == [date(2026, 10, 1), date(2026, 10, 2), date(2026, 11, 13), date(2026, 12, 8)]
    assert float(frame.loc[date(2026, 10, 1), "close"]) == 134.0
    # Overlapping date keeps primary (Yahoo) value
    assert float(frame.loc[date(2026, 11, 13), "close"]) == 150.5

    # When Yahoo is completely empty/unavailable, Bhavcopy SQL supplies the entire series
    monkeypatch.setattr(history, "fetch", lambda sym, start: pd.DataFrame(columns=["close", "adj_close", "dividend", "split"]))
    full_backup = history.fetch_any("500109.BO", date(2026, 1, 1))
    assert len(full_backup) == 3
    assert float(full_backup.loc[date(2026, 10, 2), "close"]) == 137.5


def test_mutual_funds_fetch_stitches_missing_dates_from_amfi_sql(monkeypatch):
    from app.db.market_archive import insert_amfi_nav_rows
    from app.market import archive_reader, mutual_funds

    sm = make_archive_sessionmaker("sqlite:///:memory:")
    with sm() as s:
        insert_amfi_nav_rows(s, [
            {
                "scheme_code": "120503", "nav_date": date(2026, 10, 1), "nav": 78.25,
                "scheme_name": "Test Equity Direct Growth", "isin_growth": "INF123456789",
            },
            {
                "scheme_code": "120503", "nav_date": date(2026, 11, 13), "nav": 79.90,
                "scheme_name": "Test Equity Direct Growth", "isin_growth": "INF123456789",
            },
        ])
        s.commit()

    monkeypatch.setattr(archive_reader, "get_default_archive_sessionmaker", lambda: sm)
    monkeypatch.setattr(mutual_funds, "scheme", lambda code: {
        "data": [
            {"date": "08-12-2026", "nav": "82.00"},
            {"date": "13-11-2026", "nav": "80.50"},
        ],
        "meta": {},
    })

    frame = mutual_funds.fetch("MF:120503", date(2026, 1, 1))
    assert list(frame.index) == [date(2026, 10, 1), date(2026, 11, 13), date(2026, 12, 8)]
    assert float(frame.loc[date(2026, 10, 1), "close"]) == 78.25
    assert float(frame.loc[date(2026, 11, 13), "close"]) == 80.50
    assert frame.attrs.get("source") == "mfapi+amfi_archive"

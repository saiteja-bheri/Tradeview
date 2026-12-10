"""End-to-end API tests for the separate Market Data Archive, 90-day auto-sync,
backup fallbacks, Beta MF NAV comparison, and ledger-reset isolation."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from app.main import create_app

BSE_SAMPLE_CSV = """\
TradDt,Sgmt,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,FinInstrmNm
2026-11-28,CM,BSE,500325,INE002A01018,RELIANCE,A,1270,1290,1265,1280.0,1275.0,1000000,1280000000,30000,RELIANCE INDUSTRIES LTD
2026-12-01,CM,BSE,500325,INE002A01018,RELIANCE,A,1285,1310,1280,1305.6,1280.0,1200000,1560000000,35000,RELIANCE INDUSTRIES LTD
"""

AMFI_SAMPLE_TXT = """\
Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date
Open Ended Schemes(Equity Scheme - Flexi Cap Fund)
PPFAS Mutual Fund
122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;80.0000;28-Nov-2026
122639;INF879O01027;-;Parag Parikh Flexi Cap Fund - Direct Plan - Growth;84.0000;01-Dec-2026
"""


def _make_client(tmp_path, fetcher=None) -> TestClient:
    ledger = tmp_path / "ledger.sqlite3"
    archive = tmp_path / "market_archive.sqlite3"
    app = create_app(
        db_url=f"sqlite:///{ledger.as_posix()}",
        archive_db_url=f"sqlite:///{archive.as_posix()}",
        archive_fetcher=fetcher,
        enable_archive_scheduler=False,
    )
    return TestClient(app)


def test_archive_upload_compare_fallback_and_reset_isolation(tmp_path):
    client = _make_client(tmp_path)

    # 1. Status starts empty with all 10 BSE segments + 84 seeded AMFI AMCs + 90d auto-sync config
    st = client.get("/api/archive/status").json()
    assert len(st["bse"]["segments"]) == 10
    assert st["amfi"]["amcs"] == 84
    assert st["auto_sync"] == {"enabled": True, "days": 90}

    # 2. Upload BSE Equity Bhavcopy & AMFI NAVAll.txt manually
    r_bse = client.post(
        "/api/archive/upload",
        data={"source": "bse", "segment": "equity", "trade_date": "2026-12-01"},
        files={"file": ("bse_cm.csv", BSE_SAMPLE_CSV.encode("utf-8"), "text/csv")},
    )
    assert r_bse.status_code == 200
    assert r_bse.json()["rows_inserted"] == 2

    r_amfi = client.post(
        "/api/archive/upload",
        data={"source": "amfi"},
        files={"file": ("NAVAll.txt", AMFI_SAMPLE_TXT.encode("utf-8"), "text/plain")},
    )
    assert r_amfi.status_code == 200
    assert r_amfi.json()["rows_inserted"] == 2

    # 3. Backtesting & AMFI browse endpoints (JSON & CSV)
    mf_list = client.get("/api/archive/mf?q=Parag").json()
    assert mf_list["total"] == 1
    assert mf_list["items"][0]["scheme_code"] == "122639"
    assert mf_list["items"][0]["latest_nav"] == 84.0
    assert mf_list["items"][0]["archived_bars"] == 2

    st_loaded = client.get("/api/archive/status").json()
    assert any(t["scheme_type"] == "Open Ended Schemes" for t in st_loaded["amfi"]["by_type"])
    assert any(a["fund_house"] == "PPFAS Mutual Fund" for a in st_loaded["amfi"]["by_amc"])

    mf = client.get("/api/archive/mf/122639").json()
    assert mf["meta"]["fund_house"] == "PPFAS Mutual Fund"
    assert len(mf["bars"]) == 2
    mf_csv = client.get("/api/archive/mf/122639?format=csv")
    assert mf_csv.status_code == 200 and "84.0" in mf_csv.text

    bse = client.get("/api/archive/bse/RELIANCE.BO").json()
    assert bse["meta"]["scrip_code"] == "500325"
    assert len(bse["bars"]) == 2

    # 4. Prices endpoint serves from archive backup directly (days=0 lifts 10Y cap)
    p = client.get("/api/prices/MF:122639?days=0&source=archive").json()
    assert p["source"] == "amfi_archive"
    assert len(p["bars"]) == 2

    # 5. Beta Compare endpoint aligns Equity + MF NAV with rebased % return
    cmp = client.get("/api/archive/compare?symbols=RELIANCE.BO,MF:122639&normalize=pct&fetch=false").json()
    assert len(cmp["series"]) == 2
    by_sym = {s["symbol"]: s for s in cmp["series"]}
    assert by_sym["RELIANCE.BO"]["bars"][0]["value"] == 0.0
    assert round(by_sym["RELIANCE.BO"]["bars"][1]["value"], 2) == 2.0  # 1305.6 / 1280 - 1 = +2%
    assert round(by_sym["MF:122639"]["bars"][1]["value"], 2) == 5.0    # 84 / 80 - 1 = +5%

    # 6. Beta toggle & factor_source settings persist cleanly
    s0 = client.get("/api/settings").json()
    assert s0["beta_mf_nav_compare"] is False
    assert s0["factor_source"] == "iima"
    s1 = client.put("/api/settings", json={"beta_mf_nav_compare": True, "archive_auto_sync": False, "factor_source": "combined"}).json()
    assert s1["beta_mf_nav_compare"] is True
    assert s1["archive_auto_sync"] is False
    assert s1["factor_source"] == "combined"
    s2 = client.put("/api/settings", json={"beta_mf_nav_compare": False, "factor_source": "iima"}).json()
    assert s2["beta_mf_nav_compare"] is False
    assert s2["factor_source"] == "iima"

    # 7. Ledger reset MUST NOT wipe the separate market_archive.sqlite3!
    reset = client.post("/api/reset", json={"confirm": "RESET", "credentials": False})
    assert reset.status_code == 200
    st_after = client.get("/api/archive/status").json()
    assert st_after["bse"]["total_rows"] == 2
    assert st_after["amfi"]["total_nav_rows"] == 2


def test_auto_90d_sync_idempotency_with_fake_fetcher(tmp_path):
    calls: list[str] = []

    def fake_fetch(url: str, headers=None, timeout=30.0) -> bytes:
        calls.append(url)
        if "NAVAll.txt" in url:
            return AMFI_SAMPLE_TXT.encode("utf-8")
        if "BhavCopy_BSE_CM_" in url:
            return BSE_SAMPLE_CSV.encode("utf-8")
        from app.brokers.base import BrokerError

        raise BrokerError("Not Found", status=404)

    client = _make_client(tmp_path, fetcher=fake_fetch)
    mgr = client.app.state.ingest_manager
    mgr._throttle = 0.0

    # Sync 3 days (equity only, no AMFI history loop) twice -> second run skips already-ingested days
    end = date.today() - timedelta(days=1)
    while end.weekday() >= 5:
        end -= timedelta(days=1)
    start = end - timedelta(days=2)

    r1 = mgr._run_job(
        kind="auto_90d",
        sources=["bse", "amfi"],
        segments=["equity"],
        start_date=start,
        end_date=end,
        include_amfi_history=False,
    )
    assert r1["rows_inserted"] > 0
    first_calls = len(calls)

    r2 = mgr._run_job(
        kind="auto_90d",
        sources=["bse", "amfi"],
        segments=["equity"],
        start_date=start,
        end_date=end,
        include_amfi_history=False,
    )
    assert r2["rows_inserted"] == 0
    # Only NAVAll.txt ran again; already-archived BSE dates were skipped via ingest_calendar
    assert len(calls) - first_calls == 1

"""整条流程离线跑一遍：把联网的部分换成假数据，检查输出文件齐全、数字对得上。"""
import datetime as dt
import json

import pandas as pd

import value.run as run
from value.sec import MissingContact


def _d(x: dt.date) -> str:
    return x.isoformat()


def fake_facts(today: dt.date, scale: float = 1.0) -> dict:
    e0 = today - dt.timedelta(days=160)          # 上个财年末
    fy_start = e0 - dt.timedelta(days=364)
    q1_end = e0 + dt.timedelta(days=91)
    pq1_end = fy_start + dt.timedelta(days=90)
    fy_filed, q_filed, pq_filed = e0 + dt.timedelta(days=30), q1_end + dt.timedelta(days=30), pq1_end + dt.timedelta(days=30)

    def flow(fy, q1, pq1):
        return [
            {"start": _d(fy_start), "end": _d(e0), "val": fy * scale, "filed": _d(fy_filed), "form": "10-K", "accn": "a-fy"},
            {"start": _d(e0 + dt.timedelta(days=1)), "end": _d(q1_end), "val": q1 * scale, "filed": _d(q_filed), "form": "10-Q", "accn": "a-q1"},
            {"start": _d(fy_start), "end": _d(pq1_end), "val": pq1 * scale, "filed": _d(pq_filed), "form": "10-Q", "accn": "a-pq1"},
        ]

    def inst(v):
        return [{"end": _d(q1_end), "val": v * scale, "filed": _d(q_filed), "form": "10-Q", "accn": "a-q1"}]

    gaap = {
        "Revenues": {"units": {"USD": flow(1000e6, 300e6, 250e6)}},
        "OperatingIncomeLoss": {"units": {"USD": flow(200e6, 60e6, 50e6)}},
        "NetIncomeLoss": {"units": {"USD": flow(150e6, 45e6, 40e6)}},
        "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": flow(220e6, 70e6, 60e6)}},
        "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": flow(50e6, 15e6, 12e6)}},
        "ShareBasedCompensation": {"units": {"USD": flow(20e6, 6e6, 5e6)}},
        "Assets": {"units": {"USD": inst(3000e6)}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": inst(100e6)}},
        "LongTermDebt": {"units": {"USD": inst(400e6)}},
        "StockholdersEquity": {"units": {"USD": inst(1200e6)}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            {"start": _d(fy_start), "end": _d(e0), "val": 100e6, "filed": _d(fy_filed), "form": "10-K", "accn": "a-fy"},
            {"start": _d(e0 + dt.timedelta(days=1)), "end": _d(q1_end), "val": 100e6, "filed": _d(q_filed), "form": "10-Q", "accn": "a-q1"},
        ]}},
        "EarningsPerShareDiluted": {"units": {"USD/shares": [
            {"start": _d(fy_start), "end": _d(e0), "val": 1.5 * scale, "filed": _d(fy_filed), "form": "10-K", "accn": "a-fy"}]}},
    }
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": _d(q1_end + dt.timedelta(days=20)), "val": 99e6, "filed": _d(q_filed), "form": "10-Q", "accn": "a-q1"}]}}}
    return {"entityName": "Fake", "facts": {"us-gaap": gaap, "dei": dei}}, _d(q_filed), _d(q1_end)


class FakeClient:
    def __init__(self, today):
        self.today = today

    def companyfacts(self, cik):
        return fake_facts(self.today)[0]

    def submissions(self, cik):
        _, filed, report = fake_facts(self.today)
        return {"sic": "1000", "sicDescription": "Test",
                "filings": {"recent": {"form": ["10-Q"], "filingDate": [filed], "items": [""], "reportDate": [report],
                                       "accessionNumber": ["a-q1"], "isXBRL": [1]}}}


def _setup(monkeypatch, tmp_path, client_factory):
    today = dt.datetime.now(dt.timezone.utc).date()
    companies = pd.DataFrame([
        {"ticker": "AAA", "tickers": "AAA", "name": "A Co", "sector": "Industrials", "sub_industry": "x",
         "cik": 1, "date_added": "", "price_ticker": "AAA"},
        {"ticker": "BBB", "tickers": "BBB BBBA", "name": "B Co", "sector": "Financials", "sub_industry": "y",
         "cik": 2, "date_added": "", "price_ticker": "BBB"},
    ])
    monkeypatch.setattr(run, "DATA", tmp_path / "data")
    monkeypatch.setattr(run, "fetch_universe", lambda log: (companies, companies))
    monkeypatch.setattr(run, "SecClient", client_factory(today))
    idx = pd.bdate_range(end=pd.Timestamp(today) - pd.Timedelta(days=1), periods=300)
    px = pd.DataFrame({"Close": 30.0, "Adj Close": 30.0, "Stock Splits": 0.0}, index=idx)
    monkeypatch.setattr(run, "fetch_prices", lambda tickers, log: {t: px for t in tickers})
    monkeypatch.setattr(run, "fetch_10y", lambda log: (pd.Series([4.1, 4.2], index=idx[-2:]), "美国财政部"))
    monkeypatch.setattr(run, "load_reference", lambda log: {
        "erp": {"value": 4.6, "date": "2026-12-01"}, "cpi_factor": {"value": 1.4}, "used_saved": [],
        "betas": {"Total Market (without financials)": {"levered": 1.0, "unlevered_cash": 0.9}}})
    return today


def test_full_run_offline(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, lambda today: (lambda: FakeClient(today)))
    assert run.main() == 0
    latest = tmp_path / "data" / "latest"
    for name in ("companies.csv", "fundamentals.csv", "health.json", "health.md", "spot_check.md", "rates.json", "run_meta.json"):
        assert (latest / name).exists(), name
    df = pd.read_csv(latest / "fundamentals.csv")
    assert len(df) == 2
    a = df[df["ticker"] == "AAA"].iloc[0]
    assert a["revenue_ttm"] == 300e6 + 1000e6 - 250e6
    assert a["shares"] == 99e6 and a["market_cap"] == 30.0 * 99e6
    assert a["ev"] == 30.0 * 99e6 + 400e6 - 100e6
    assert a["fcf_ttm"] == (70 + 220 - 60) * 1e6 - (15 + 50 - 12) * 1e6 - (6 + 20 - 5) * 1e6
    health = json.loads((latest / "health.json").read_text(encoding="utf-8"))
    assert health["completeness"] == 1.0 and health["pass"] is True
    meta = json.loads((latest / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "ok"
    assert not (tmp_path / "data" / "phase1_log.csv").exists()  # 不是正式定时运行，不计数


def test_schedule_run_counts_for_phase1(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, lambda today: (lambda: FakeClient(today)))
    monkeypatch.setenv("RUN_CONTEXT", "schedule")
    assert run.main() == 0
    log = (tmp_path / "data" / "phase1_log.csv").read_text(encoding="utf-8").splitlines()
    assert log[0] == "run_date,completeness,pass" and log[1].endswith("True")


def test_missing_contact_stops_cleanly(monkeypatch, tmp_path):
    def factory(today):
        def make():
            raise MissingContact("缺少 SEC_CONTACT_EMAIL")
        return make
    _setup(monkeypatch, tmp_path, factory)
    assert run.main() == 2
    meta = json.loads((tmp_path / "data" / "latest" / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "fail"

"""成分股合并、申报红旗、数据检查、闸门、利率解析、隐私检查。不联网。"""
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

from tools.should_run import RETRY_CRON, decide
from tools import privacy_check
from value.common import scrub
from value.filings import extract_filings
from value.health import build_health, check_complete, consecutive_passes, health_markdown
from value.rates import parse_treasury_csv
from value.universe import build_companies, pick_primary, to_yahoo

ROOT = Path(__file__).resolve().parents[1]


def test_universe_merges_share_classes():
    raw = pd.DataFrame({
        "Symbol": ["GOOGL", "GOOG", "BRK.B", "AAPL"],
        "Security": ["Alphabet A", "Alphabet C", "Berkshire", "Apple"],
        "GICS Sector": ["Communication Services"] * 2 + ["Financials", "Information Technology"],
        "GICS Sub-Industry": ["x", "x", "y", "z"],
        "CIK": [1652044, 1652044, 1067983, 320193],
    })
    c = build_companies(raw)
    assert len(c) == 3
    g = c[c["cik"] == 1652044].iloc[0]
    assert g["ticker"] == "GOOGL" and g["tickers"] == "GOOG GOOGL"
    b = c[c["cik"] == 1067983].iloc[0]
    assert b["ticker"] == "BRK-B" and b["price_ticker"] == "BRK-A"
    assert to_yahoo("BF.B") == "BF-B"
    assert pick_primary(["FOX", "FOXA"]) == "FOXA"


def test_filings_red_flags():
    sub = {"sic": "3571", "sicDescription": "Computers",
           "filings": {"recent": {
               "form": ["10-Q", "8-K", "NT 10-K", "8-K", "10-K"],
               "filingDate": ["2025-11-01", "2025-06-01", "2025-03-01", "2023-01-01", "2024-11-01"],
               "items": ["", "4.02,9.01", "", "4.01", ""],
               "reportDate": ["2025-09-30", "", "", "", "2024-09-30"]}}}
    f = extract_filings(sub, dt.date(2025, 12, 1))
    assert f["last_periodic_form"] == "10-Q" and f["last_periodic_filed"] == "2025-11-01"
    assert f["restatement_12m"] is True and f["nt_filing_12m"] is True
    assert f["auditor_change_12m"] is False  # 4.01 是两年前的


def test_completeness_rules():
    base = {"ticker": "A", "sector": "Industrials", "net_income_ttm": 1, "shares": 1, "price": 1,
            "market_cap": 1, "revenue_ttm": 1, "cfo_ttm": 1, "stale": False}
    assert check_complete(base) == []
    assert "收入" in check_complete({**base, "revenue_ttm": None})
    bank = {**base, "sector": "Financials", "revenue_ttm": None, "cfo_ttm": None}
    assert check_complete(bank) == []
    assert "最新财报过期" in check_complete({**base, "stale": True})


def test_health_pass_threshold_and_markdown():
    good = {"ticker": "A", "sector": "Industrials", "net_income_ttm": 1e9, "shares": 1e8, "price": 100.0,
            "market_cap": 1e10, "revenue_ttm": 5e9, "cfo_ttm": 1e9, "stale": False, "flags": [],
            "history_years": 10.0}
    recs = [dict(good, ticker=f"T{i}") for i in range(99)] + [dict(good, ticker="BAD", price=None, market_cap=None)]
    h = build_health(recs, [{"source": "x", "ok": True, "detail": "", "last_date": None}],
                     {"value": 4.2, "date": "2026-12-11", "source": "美国财政部", "start": "2015-01-02"},
                     dt.date(2026, 12, 12), [], [])
    assert h["completeness"] == 0.99 and h["pass"] is True
    md = health_markdown(h)
    assert "达标" in md and "BAD" in md


def test_consecutive_passes():
    log = [{"pass": "True"}, {"pass": "False"}, {"pass": "True"}, {"pass": "True"}]
    assert consecutive_passes(log) == 2


def test_gate():
    now = dt.datetime(2026, 12, 19, 22, 30, tzinfo=dt.timezone.utc)
    ok_meta = {"status": "ok", "run_utc": "2026-12-19T04:40:00+00:00"}
    assert decide("schedule", RETRY_CRON, ok_meta, now) is False
    assert decide("schedule", RETRY_CRON, {"status": "partial", "run_utc": "2026-12-19T04:40:00+00:00"}, now) is True
    assert decide("schedule", "17 4 * * 6", ok_meta, now) is True
    assert decide("workflow_dispatch", "", ok_meta, now) is True
    old = {"status": "ok", "run_utc": "2026-12-12T04:40:00+00:00"}
    assert decide("schedule", RETRY_CRON, old, now) is True


def test_treasury_csv():
    text = 'Date,"1 Mo","10 Yr","30 Yr"\n12/11/2026,4.1,4.25,4.6\n12/10/2026,4.1,4.20,4.5\n'
    s = parse_treasury_csv(text)
    assert s.sort_index().iloc[-1] == 4.25


def test_scrub_hides_secrets():
    os.environ["SEC_CONTACT_EMAIL"] = "someone" + "@" + "mail.test"
    try:
        msg = scrub("failed https://api.stlouisfed.org/x?api_key=" + "abcdef123456" + "&y=1 for someone" + "@" + "mail.test")
        assert "abcdef123456" not in msg and "mail.test" not in msg
    finally:
        del os.environ["SEC_CONTACT_EMAIL"]


def test_privacy_rules_catch_samples():
    email = "real.person" + "@" + "gmail.com"
    assert privacy_check.scan_text(f"contact {email}")
    assert not privacy_check.scan_text("41898282+github-actions[bot]" + "@" + "users.noreply.github.com")
    assert privacy_check.scan_text("持仓市值" + "：12345")


def test_repository_passes_privacy_check():
    r = subprocess.run([sys.executable, "tools/privacy_check.py"], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout


def test_finish_record_flags_stale_numbers_and_debt():
    from value.run import finish_record
    rec = {"ticker": "N", "sector": "Utilities", "period_end": "2026-03-31", "last_periodic_report_date": "2026-09-30",
           "last_periodic_filed": "2026-10-21", "shares": 2e9, "cash": 1e9, "debt": 1e9, "interest_ttm": 5e8,
           "net_income_ttm": 8e9, "revenue_ttm": 2.5e10, "cfo_ttm": 1e10, "flags": []}
    finish_record(rec, {"price": 70.0, "price_date": "2026-12-11", "price_years": 11.0, "splits": 1},
                  dt.date(2026, 12, 12))
    assert rec["stale_numbers"] is True
    assert "财报数字不是最新一期" in check_complete(rec)
    assert any("有息负债可能不全" in f for f in rec["flags"])
    bank = {**{k: v for k, v in rec.items() if k != "debt_suspect"}, "sector": "Financials", "flags": [],
            "period_end": "2026-09-30"}
    finish_record(bank, {"price": 70.0, "price_date": "2026-12-11"}, dt.date(2026, 12, 12))
    assert not bank.get("debt_suspect") and bank["stale_numbers"] is False


def test_gaps_markdown_lists_tags():
    from value.health import gaps_markdown
    md = gaps_markdown([{"ticker": "X", "name": "X Co", "tag_gaps": {"capex": ["PaymentsToAcquireOtherProductiveAssets"]}}],
                       dt.date(2026, 12, 12))
    assert "资本开支" in md and "PaymentsToAcquireOtherProductiveAssets" in md


def _split_series(pairs):
    import pandas as pd
    idx = pd.to_datetime(["2020-01-02"] + [d for d, _ in pairs])
    return pd.Series([0.0] + [v for _, v in pairs], index=idx)


def test_split_after_share_count_date_is_applied():
    from value.run import finish_record
    base = {"ticker": "S", "sector": "Information Technology", "shares": 142e6, "shares_source": "封面流通股数",
            "shares_split_ref": "2026-10-26", "cash": 0.0, "debt": 0.0, "net_income_ttm": 19e9, "flags": [],
            "period_end": "2026-10-02", "last_periodic_filed": "2026-11-05"}
    # 封面日期之后1拆8：股数要乘8，市值才对
    rec = dict(base, flags=[])
    finish_record(rec, {"price": 85.0, "price_date": "2026-12-11"}, dt.date(2026, 12, 12),
                  splits=_split_series([("2026-11-20", 8.0)]))
    assert rec["shares"] == 142e6 * 8 and rec["split_adjust"] == 8.0
    assert abs(rec["market_cap"] - 85.0 * 142e6 * 8) < 1
    assert any("拆股调整" in f and "2026-11-20" in f for f in rec["flags"])
    # 拆股在封面日期之前：财报里已经是拆股后的股数，不能再乘
    rec = dict(base, flags=[])
    finish_record(rec, {"price": 85.0, "price_date": "2026-12-11"}, dt.date(2026, 12, 12),
                  splits=_split_series([("2026-10-01", 8.0)]))
    assert rec["shares"] == 142e6 and rec["split_adjust"] is None
    # 并股（10并1）同样处理
    rec = dict(base, flags=[])
    finish_record(rec, {"price": 850.0, "price_date": "2026-12-11"}, dt.date(2026, 12, 12),
                  splits=_split_series([("2026-11-20", 0.1)]))
    assert abs(rec["shares"] - 142e5) < 1
    # Yahoo 倒推的股数本来就是最新口径，不调整
    rec = dict(base, flags=[], shares_source="Yahoo 总市值÷价格（备用）")
    finish_record(rec, {"price": 85.0, "price_date": "2026-12-11"}, dt.date(2026, 12, 12),
                  splits=_split_series([("2026-11-20", 8.0)]))
    assert rec["shares"] == 142e6


def test_price_not_written_to_public_csv(tmp_path):
    from value.run import COLUMNS, write_csv
    assert "price" not in COLUMNS and "market_cap" in COLUMNS and "split_adjust" in COLUMNS
    write_csv(tmp_path / "f.csv", [{"ticker": "A", "price": 123.45, "market_cap": 1e10, "flags": []}])
    text = (tmp_path / "f.csv").read_text(encoding="utf-8")
    assert "123.45" not in text


def test_valuation_ready_report_only():
    from value.health import valuation_ready
    ok = {"ticker": "A", "sector": "Industrials", "revenue_ttm": 1e9, "op_income_ttm": 1e8, "cfo_ttm": 1e8,
          "capex_ttm": 1e7, "sbc_ttm": 1e6, "debt": 0.0, "cash": 1.0, "ev": 1e10, "market_cap": 1e10,
          "net_income_ttm": 1e8}
    recs = [ok, dict(ok, ticker="B", capex_ttm=None), dict(ok, ticker="C", sector="Financials", capex_ttm=None),
            dict(ok, ticker="D", market_cap=5e7 * 1.0, net_income_ttm=1e8)]
    v = valuation_ready(recs)
    assert v["companies"] == 3 and v["ready"] == 1
    assert v["missing_by_field"]["资本开支"] == ["B"] and v["missing_by_field"]["数据异常"] == ["D"]


def test_spinoff_price_adjustment_is_not_a_split():
    from value.run import finish_record, _clean_ratio
    assert _clean_ratio(2.0) and _clean_ratio(1.5) and _clean_ratio(0.1) and _clean_ratio(8.0) and _clean_ratio(1.25)
    assert not _clean_ratio(1.118) and not _clean_ratio(1.03) and not _clean_ratio(0.97)
    rec = {"ticker": "IP", "sector": "Materials", "shares": 529.6e6, "shares_source": "封面流通股数",
           "shares_split_ref": "2026-10-30", "cash": 0.0, "debt": 0.0, "net_income_ttm": -3e9, "flags": [],
           "period_end": "2026-09-30", "last_periodic_filed": "2026-11-05"}
    finish_record(rec, {"price": 29.0, "price_date": "2026-12-18"}, dt.date(2026, 12, 19),
                  splits=_split_series([("2026-12-07", 1.118)]))
    assert rec["shares"] == 529.6e6 and rec["split_adjust"] is None
    assert any("不像拆股" in f for f in rec["flags"])

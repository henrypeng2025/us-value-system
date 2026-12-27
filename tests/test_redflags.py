"""红旗、名单、跟踪表、成分股修正表：用能手算的假数据核对。"""
import datetime as dt

import pandas as pd
import pytest

from value import industry as ind
from value import lists, redflags as rf, tracking
from value.filings import extract_filings
from value.universe import apply_fixes, build_companies, member_changes
from value.valuation import run_valuation, value_company
from tests.test_valuation import AS_OF, PARAMS, make, rec_from

N = 64


def flags(rows, **kw):
    rec = rec_from(rows, **kw)
    rec.update(debt=0.0, cash=1e9, nt_filing_12m=False, da_ttm=1e8)
    return rf.check(rec, value_company(rec, rows, PARAMS, AS_OF)), rec


def test_healthy_company_has_no_flags():
    f, _ = flags(make(rev=lambda i: 10e9 + i * 1e8, debt=lambda i: 0.0, cash=lambda i: 1e9))
    assert rf.lit(f) == [] and rf.unknown(f) == []


def test_revenue_and_profit_decline():
    # 收入每季都比上季少：同比降、3年年均降；经营利润跟着连续下降
    f, _ = flags(make(rev=lambda i: 20e9 - i * 1e8, debt=lambda i: 0.0, cash=lambda i: 1e9))
    assert {"收入下滑", "利润下行"} <= set(rf.lit(f))
    # 只有最近一季变差，不算"连续2个季度"
    rows = make(rev=lambda i: 10e9 + i * 1e8, margin=lambda i: 0.10 if i == N - 1 else 0.2, debt=lambda i: 0.0, cash=lambda i: 1e9)
    assert "利润下行" not in rf.lit(flags(rows)[0])
    # 同比降了，但3年年均还是正的：不打收入红旗
    rows = make(rev=lambda i: 10e9 + i * 2e8 - (3e9 if i >= N - 2 else 0) + (0 if i < N - 6 else 1.6e9), debt=lambda i: 0.0, cash=lambda i: 1e9)
    f, _ = flags(rows)
    assert "收入下滑" not in rf.lit(f)


def test_cyclical_merges_two_flags_into_one():
    f, _ = flags(make(rev=lambda i: 20e9 - i * 1e8, debt=lambda i: 0.0, cash=lambda i: 1e9), sector="Energy", sub="Integrated Oil & Gas")
    assert "周期下行" in rf.lit(f) and "收入下滑" not in f and "利润下行" not in f


def test_ai_cyclical_never_gets_margin_high_flag():
    rows = make(margin=lambda i: 0.1 + i * 0.005, rev=lambda i: 10e9 + i * 1e8, debt=lambda i: 0.0, cash=lambda i: 1e9)
    f, _ = flags(rows, sector="Information Technology", sub="Semiconductors")
    assert "周期高位" not in f and "AI周期可能见顶" in f
    f, _ = flags(rows, sector="Energy", sub="Integrated Oil & Gas")
    assert f["周期高位"][0] == rf.LIT


def test_debt_rules_by_industry():
    base = {"op_income_ttm": 1.0e9, "da_ttm": 0.5e9, "interest_ttm": 0.4e9, "cash": 0.0}
    rows = make(n=20)
    end = rows[-1]["end"]
    d = lambda debt, m, **kw: rf._debt({**base, "debt": debt, **kw}, rows, end, m)[0]  # noqa: E731
    assert d(1e9, ind.GENERAL) == rf.LIT                       # 利息覆盖2.5倍 < 3
    assert d(1e9, ind.UTILITY) == rf.OK                        # 公用事业放宽到2倍
    assert d(9.5e9, ind.UTILITY) == rf.LIT                     # 6.3倍 > 6
    assert d(6e9, ind.GENERAL, interest_ttm=0.2e9) == rf.LIT   # 4倍 > 3.5
    assert d(5e9, ind.GENERAL, interest_ttm=0.2e9) == rf.OK
    assert d(9e9, ind.BANK) == rf.NA and d(9e9, ind.CAPTIVE) == rf.NA
    assert d(5e9, ind.GENERAL, interest_ttm=None) == rf.UNKNOWN   # 3.3倍，利息没披露：说不清
    assert d(1e9, ind.GENERAL, interest_ttm=None) == rf.OK
    assert d(0, ind.GENERAL, interest_ttm=None, debt_suspect=True) == rf.UNKNOWN


def test_return_on_capital_falling_and_below_hurdle():
    rows = make(margin=lambda i: 0.2 - 0.002 * i, equity=lambda i: 30e9, debt=lambda i: 0.0, cash=lambda i: 0.0)
    assert "资本回报走低" in rf.lit(flags(rows)[0])
    rows = make(margin=lambda i: 0.2 - 0.002 * i, equity=lambda i: 3e9, debt=lambda i: 0.0, cash=lambda i: 0.0)
    assert "资本回报走低" not in rf.lit(flags(rows)[0])        # 在降，但还远高于折现率
    rows = make(equity=lambda i: -5e9, debt=lambda i: 1e9, cash=lambda i: 0.0)
    assert flags(rows)[0]["资本回报走低"][0] == rf.OK          # 投入资本是负的


def test_dilution():
    rows = make(shares=lambda i: 1e9 * 1.03 ** (i / 4), debt=lambda i: 0.0, cash=lambda i: 1e9)
    assert "持续稀释" in rf.lit(flags(rows)[0])
    rows = make(shares=lambda i: 1e9 * 1.01 ** (i / 4), debt=lambda i: 0.0, cash=lambda i: 1e9)
    assert "持续稀释" not in rf.lit(flags(rows)[0])


# ---------- 名单 ----------

def _universe():
    """6家同行，都比自己历史便宜；A 健康，B 有两面红旗，C 没跌过。"""
    recs = []
    for t, mc in (("A", 6e9), ("B", 6e9), ("C", 40e9), ("D", 6.5e9), ("E", 7e9), ("F", 7.5e9)):
        grow = (lambda i: 20e9 - i * 1.5e8) if t == "B" else (lambda i: 10e9 + i * 1e7)
        rows = make(rev=grow, mcap=lambda i: 20e9, debt=lambda i: 0.0, cash=lambda i: 0.0)
        rec = rec_from(rows, ticker=t, mcap=mc)
        rec.update(debt=0.0, cash=0.0, nt_filing_12m=False, da_ttm=1e8, price=mc / 1e9, _history=rows, flags=[], new_results_8k=None)
        recs.append(rec)
    return recs


def test_buckets_and_changes():
    recs = _universe()
    res = lists.build(run_valuation(recs, PARAMS, AS_OF), recs)
    by = {r["ticker"]: r for r in res}
    assert by["A"]["bucket"] == lists.CAND and by["A"]["rank"] is not None
    assert by["B"]["bucket"] == lists.TRAP and len(by["B"]["flags_lit"]) >= 2
    assert by["C"]["bucket"] == lists.WATCH
    prev = ("2026-12-19", {"A": {"name": "A"}, "B": {"name": "B"}, "GONE": {"name": "已调出"}})
    chg = {c["ticker"]: c for c in lists.changes(res, prev, {r["ticker"] for r in recs})}
    assert "A" not in chg and chg["B"]["reason"].startswith("2面") or "面红旗" in chg["B"]["reason"]
    assert chg["GONE"]["reason"] == "被调出标普500" and chg["D"]["change"] == "新进"
    text = lists.summary(res, list(chg.values()), prev, AS_OF, [])
    assert "规则未经回测" in text and "| A A |" in text


def test_watch_price_really_passes_both_gates():
    recs = _universe()
    res = lists.build(run_valuation(recs, PARAMS, AS_OF), recs)
    c = next(r for r in res if r["ticker"] == "C")
    assert c["drop_needed"] > 0 and c["price_needed"] == pytest.approx(40 * (1 - c["drop_needed"]))
    # 真的跌到那个价位重算一遍：两道都过；少跌2个百分点就不过
    for extra, ok in ((0.0, True), (-0.02, False)):
        again = _universe()
        k = 1 - (c["drop_needed"] + extra)
        again[2]["market_cap"] *= k
        again[2]["ev"] *= k
        r = next(x for x in run_valuation(again, PARAMS, AS_OF) if x["ticker"] == "C")
        assert r["pass_both"] is ok


def test_two_unknown_flags_block_candidate():
    recs = _universe()
    for r in recs[0]["_history"]:
        r["shares"] = None
    recs[0]["debt_suspect"] = True
    res = lists.build(run_valuation(recs, PARAMS, AS_OF), recs)
    a = next(r for r in res if r["ticker"] == "A")
    assert a["bucket"] == lists.SKIP and "无法判断" in a["bucket_reason"]


# ---------- 新业绩未入账、跟踪表、修正表 ----------

def _sub(rows):
    k = ("form", "filingDate", "reportDate", "items")
    return {"filings": {"recent": {c: [r[i] for r in rows] for i, c in enumerate(k)}}}


def test_new_results_not_in_filings_yet():
    q = ("10-Q", "2026-10-30", "2026-09-30", "")
    assert extract_filings(_sub([("8-K", "2026-10-29", "2026-10-29", "2.02,9.01"), q]), AS_OF)["new_results_8k"] is None
    assert extract_filings(_sub([("8-K", "2026-11-20", "2026-11-20", "2.02"), q]), AS_OF)["new_results_8k"] is None   # 还是同一季的补充
    assert extract_filings(_sub([("8-K", "2026-12-22", "2026-12-22", "2.02,9.01"), q]), AS_OF)["new_results_8k"] == "2026-12-22"
    assert extract_filings(_sub([("8-K", "2026-12-22", "2026-12-22", "5.02"), q]), AS_OF)["new_results_8k"] is None


def test_tracking_relative_return(tmp_path):
    idx = pd.bdate_range("2026-01-01", "2026-06-30")
    px = lambda a, b: pd.DataFrame({"Adj Close": [a if d < pd.Timestamp("2026-02-01") else b for d in idx]}, index=idx)  # noqa: E731
    p = tmp_path / "signals.csv"
    sig = tracking.add_signals(p, [{"ticker": "A", "rank": 1, "score": 90.0, "pass_both_adj": True}], "2.1", dt.date(2026, 1, 17))
    sig = tracking.add_signals(p, [{"ticker": "A", "rank": 2, "score": 91.0}], "2.1", dt.date(2026, 1, 17))     # 同一天重跑：换掉
    assert len(sig) == 1 and str(sig[0]["rank"]) == "2"
    row = tracking.compute(sig, {"A": px(10, 12), "SPY": px(100, 110)})[0]
    assert row["ret_1m"] == "20.0" and row["vs_spx_1m"] == "10.0" and "ret_6m" not in row


def test_universe_fixes():
    raw = pd.DataFrame({"Symbol": ["AAA", "BBB"], "Security": ["A", "B"], "GICS Sector": ["Energy", "Energy"],
                        "GICS Sub-Industry": ["x", "y"], "CIK": [1, 2], "Date added": ["", ""]})
    cols = ["action", "symbol", "security", "sector", "sub_industry", "cik", "from_date", "reason", "source"]
    fx = pd.DataFrame([["add", "CCC", "C", "Materials", "z", "3", "2026-12-01", "名单没更新", ""],
                       ["remove", "AAA", "", "", "", "", "2026-12-01", "调出", ""],
                       ["edit", "BBB", "", "", "yy", "", "", "行业写错", ""],
                       ["add", "BBB", "B", "Energy", "y", "2", "", "", ""],
                       ["remove", "BBB", "", "", "", "", "2027-06-01", "", ""]], columns=cols)
    out, notes = apply_fixes(raw, fx, AS_OF)
    c = build_companies(out)
    assert list(c["ticker"]) == ["BBB", "CCC"] and c.iloc[0]["sub_industry"] == "yy"
    assert "可以删掉" in notes[3] and "还没到" in notes[4]
    assert member_changes(build_companies(raw), c) == ["调入：CCC C", "调出：AAA A"]


# ---------- 2026-12-27 核对第一份名单时发现的几个问题 ----------

def _item(s, e, v, filed, form="10-Q"):
    return {"start": s, "end": e, "val": v, "filed": filed, "form": form, "accn": filed}


def test_spin_off_mixes_two_bases():
    from value.facts import best_ttm, restated_share
    items = [_item("2025-01-01", "2025-12-31", 200.0, "2026-02-01", "10-K"), _item("2025-01-01", "2025-09-30", 150.0, "2025-10-30"),
             _item("2026-01-01", "2026-09-30", 95.0, "2026-10-30"), _item("2025-01-01", "2025-09-30", 92.0, "2026-10-30")]
    gaap = {"Revenues": {"units": {"USD": items}}}
    t = best_ttm(gaap, ["Revenues"], "latest", None)
    assert t.value == 95 + 200 - 92                                        # 混了：多算了一整年已分出去的业务
    assert restated_share(gaap, t) == pytest.approx((92 - 150) / t.value)  # 查得出来
    gaap["Revenues"]["units"]["USD"][3]["val"] = 150.0
    assert restated_share(gaap, best_ttm(gaap, ["Revenues"], "latest", None)) == 0
    rows = make()
    rec = dict(rec_from(rows), _restated={"revenue": -0.25})
    assert value_company(rec, rows, PARAMS, AS_OF)["reason"].startswith("去年同期的数被改过")
    rec["_restated"] = {"revenue": -0.05}
    assert value_company(rec, rows, PARAMS, AS_OF)["status"] == "可估"


def test_debt_total_tag_that_covers_only_a_slice():
    from value.facts import Fact, compute_debt
    f = lambda v: Fact(None, dt.date(2026, 9, 30), v, dt.date(2026, 11, 1), "10-Q", "a", "t")  # noqa: E731
    none = {k: None for k in ("ltd_total", "ltd_noncurrent", "ltd_current", "debt_current", "st_borrowings", "notes", "secured")}
    assert compute_debt({**none, "ltd_total": f(23), "ltd_noncurrent": f(16434), "ltd_current": f(409)})[0] == 16843
    assert compute_debt({**none, "ltd_total": f(1000), "ltd_noncurrent": f(950), "ltd_current": f(100)})[0] == 1000


def test_missing_debt_blocks_valuation():
    from value.history import debt_gap
    assert debt_gap(0.4e9, 1.25e9, 44e9) > 0.05 and debt_gap(27e9, 1.25e9, 44e9) == 0 and debt_gap(0, 5e6, 10e9) < 0.05
    rows = make()
    rec = dict(rec_from(rows), interest_ttm=1e9, debt=0.0)
    assert "有息负债没取全" in value_company(rec, rows, PARAMS, AS_OF)["reason"]
    rows[-5]["debt"] = 9e9                       # 一年前的负债对得上：是今年还了债
    assert value_company(rec, rows, PARAMS, AS_OF)["status"] == "可估"


def test_reit_uses_operating_cash_flow_not_property_gains():
    rows = make(cfo_ttm=lambda i: 1e9, net_income_ttm=lambda i: 5e9 if i == N - 1 else 0.3e9)
    r = value_company(rec_from(rows, sector="Real Estate", sub="Office REITs"), rows, PARAMS, AS_OF)
    assert r["r_ffo_mcap"] == pytest.approx(100 * 1e9 / 20e9) and r["s1"] < 70


def test_company_specific_debt_names():
    from value.custom_tags import alias_instants
    cf = {"facts": {"us-gaap": {"LongTermNotesAndLoans": {"units": {"USD": [{"end": "2026-08-31", "val": 5.0}]}}}}}
    src = {"facts": {"dims": {"X[Y=Z]": {"units": {"USD": [{"end": "2026-09-30", "val": 7.0}]}}}}}
    alias_instants(cf, [src], {"LongTermDebtNoncurrent": ["LongTermNotesAndLoans", "X[Y=Z]"]})
    assert [i["val"] for i in cf["facts"]["us-gaap"]["LongTermDebtNoncurrent"]["units"]["USD"]] == [5.0, 7.0]

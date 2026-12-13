"""TTM 计算、标签合并、重述取值、负债组合、股数口径。全部用模拟的 SEC 数据，不联网。"""
import datetime as dt

from value.facts import (best_ttm, choose, compute_debt, eps_consistency, extract_company, merge_companyfacts,
                         merged_periods, parse_tag, tag_gaps, ttm_at, ttm_series)

D = dt.date.fromisoformat


def fact(start, end, val, filed, form="10-Q", accn="0000000000-00-000001", fy=None, fp=None):
    item = {"end": end, "val": val, "filed": filed, "form": form, "accn": accn}
    if start:
        item["start"] = start
    return item


def tax(**tags):
    """tags: 标签名 → (单位, [事实])"""
    return {name: {"units": {unit: items}} for name, (unit, items) in tags.items()}


# 一家财年截至9月30日的公司
REV = [
    fact("2023-10-01", "2024-09-30", 100.0, "2024-11-01", "10-K"),
    fact("2023-10-01", "2023-12-31", 25.0, "2024-02-01"),
    fact("2024-10-01", "2024-12-31", 30.0, "2025-02-01"),
    fact("2023-10-01", "2024-03-31", 50.0, "2024-05-01"),
    fact("2024-10-01", "2025-03-31", 62.0, "2025-05-01"),
]


def periods(items, tag="Revenues", unit="USD", mode="latest", as_of=None):
    return merged_periods(tax(**{tag: (unit, items)}), [tag], unit, mode, as_of)


def test_ttm_full_year():
    t = ttm_at(periods(REV), D("2024-09-30"))
    assert t.value == 100.0 and t.method == "全年"


def test_ttm_first_quarter():
    t = ttm_at(periods(REV), D("2024-12-31"))
    assert t.value == 30.0 + 100.0 - 25.0
    assert t.method.startswith("年初至今")


def test_ttm_half_year_uses_longest_ytd():
    t = ttm_at(periods(REV), D("2025-03-31"))
    assert t.value == 62.0 + 100.0 - 50.0


def test_ttm_missing_prior_ytd_returns_none():
    items = [x for x in REV if not (x["start"] == "2023-10-01" and x["end"] == "2023-12-31")]
    assert ttm_at(periods(items), D("2024-12-31")) is None


def test_ttm_52_53_week_year():
    items = [
        fact("2023-10-01", "2024-09-28", 200.0, "2024-11-01", "10-K"),   # 52周
        fact("2023-10-01", "2023-12-30", 40.0, "2024-02-01"),
        fact("2024-09-29", "2024-12-28", 50.0, "2025-02-01"),
    ]
    t = ttm_at(periods(items), D("2024-12-28"))
    assert t is not None and t.value == 50.0 + 200.0 - 40.0


def test_ttm_four_quarters_fallback():
    items = [
        fact("2024-01-01", "2024-03-31", 10.0, "2024-05-01"),
        fact("2024-04-01", "2024-06-30", 11.0, "2024-08-01"),
        fact("2024-07-01", "2024-09-30", 12.0, "2024-11-01"),
        fact("2024-10-01", "2024-12-31", 13.0, "2025-02-01", "10-K"),
    ]
    t = ttm_at(periods(items), D("2024-12-31"))
    assert t.value == 46.0 and t.method == "最近4个单季相加"


def test_restatement_latest_vs_point_in_time():
    items = [
        fact("2023-01-01", "2023-12-31", 100.0, "2024-02-01", "10-K", accn="a1"),
        fact("2023-01-01", "2023-12-31", 90.0, "2025-02-01", "10-K", accn="a2"),  # 一年后重述
    ]
    latest = periods(items)
    assert list(latest.values())[0].val == 90.0
    pit = periods(items, mode="pit", as_of=D("2024-06-30"))
    assert list(pit.values())[0].val == 100.0
    # 回测时还没申报的数字看不到
    assert periods(items, mode="pit", as_of=D("2024-01-15")) == {}


def test_tag_switch_merges_history():
    gaap = tax(
        SalesRevenueNet=("USD", [fact("2016-01-01", "2016-12-31", 80.0, "2017-02-01", "10-K")]),
        RevenueFromContractWithCustomerExcludingAssessedTax=(
            "USD", [fact("2018-01-01", "2018-12-31", 95.0, "2019-02-01", "10-K"),
                    fact("2017-01-01", "2017-12-31", 88.0, "2019-02-01", "10-K")]),
    )
    p = merged_periods(gaap, ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"])
    series = ttm_series(p)
    assert [t.value for t in series] == [80.0, 88.0, 95.0]
    assert series[0].tag == "SalesRevenueNet"


def test_non_periodic_forms_ignored():
    items = [fact("2024-01-01", "2024-12-31", 5.0, "2025-01-20", "8-K")]
    assert parse_tag(tax(Revenues=("USD", items)), "Revenues", "USD") == []


def test_compute_debt_orders():
    class F:
        def __init__(self, v):
            self.val = v
    assert compute_debt({"ltd_total": F(100), "st_borrowings": F(5)}) == (105, "长期债务合计+短期借款")
    assert compute_debt({"ltd_noncurrent": F(80), "debt_current": F(15)})[0] == 95
    assert compute_debt({"ltd_noncurrent": F(80), "ltd_current": F(10), "st_borrowings": F(3)})[0] == 93
    assert compute_debt({}) == (0.0, "未报告负债，按0")


def _company(dei_shares=1000.0, diluted=1000.0, eps=0.1):
    gaap = tax(
        Revenues=("USD", REV[:3]),
        NetIncomeLoss=("USD", [
            fact("2023-10-01", "2024-09-30", 100.0, "2024-11-01", "10-K"),
            fact("2023-10-01", "2023-12-31", 20.0, "2024-02-01"),
            fact("2024-10-01", "2024-12-31", 30.0, "2025-02-01"),
        ]),
        NetCashProvidedByUsedInOperatingActivities=("USD", [
            fact("2023-10-01", "2024-09-30", 150.0, "2024-11-01", "10-K"),
            fact("2023-10-01", "2023-12-31", 30.0, "2024-02-01"),
            fact("2024-10-01", "2024-12-31", 40.0, "2025-02-01"),
        ]),
        PaymentsToAcquirePropertyPlantAndEquipment=("USD", [
            fact("2023-10-01", "2024-09-30", 20.0, "2024-11-01", "10-K"),
            fact("2023-10-01", "2023-12-31", 5.0, "2024-02-01"),
            fact("2024-10-01", "2024-12-31", 6.0, "2025-02-01"),
        ]),
        ShareBasedCompensation=("USD", [
            fact("2023-10-01", "2024-09-30", 10.0, "2024-11-01", "10-K"),
            fact("2023-10-01", "2023-12-31", 2.0, "2024-02-01"),
            fact("2024-10-01", "2024-12-31", 3.0, "2025-02-01"),
        ]),
        Assets=("USD", [fact(None, "2024-12-31", 1000.0, "2025-02-01")]),
        CashAndCashEquivalentsAtCarryingValue=("USD", [fact(None, "2024-12-31", 50.0, "2025-02-01")]),
        LongTermDebt=("USD", [fact(None, "2024-12-31", 200.0, "2025-02-01")]),
        WeightedAverageNumberOfDilutedSharesOutstanding=("shares", [
            fact("2024-10-01", "2024-12-31", diluted, "2025-02-01"),
            fact("2023-10-01", "2024-09-30", diluted, "2024-11-01", "10-K"),
        ]),
        EarningsPerShareDiluted=("USD/shares", [fact("2023-10-01", "2024-09-30", eps, "2024-11-01", "10-K")]),
    )
    dei = tax(EntityCommonStockSharesOutstanding=("shares", [fact(None, "2025-01-20", dei_shares, "2025-02-01")]))
    return {"entityName": "Test Co", "facts": {"us-gaap": gaap, "dei": dei}}


def test_extract_company_basic():
    rec, detail = extract_company(_company(), D("2025-02-10"))
    assert rec["period_end"] == "2024-12-31"
    assert rec["revenue_ttm"] == 105.0
    assert rec["net_income_ttm"] == 110.0
    assert rec["cfo_ttm"] == 160.0
    assert rec["capex_ttm"] == 21.0
    assert rec["sbc_ttm"] == 11.0
    assert rec["fcf_ttm"] == 160.0 - 21.0 - 11.0
    assert rec["debt"] == 200.0 and rec["cash"] == 50.0
    assert rec["shares"] == 1000.0 and rec["shares_source"] == "封面流通股数"
    assert rec["flags"] == []
    assert detail["revenue"]["tags"] == ["Revenues"]


def test_cover_shares_mismatch_falls_back_to_diluted():
    rec, _ = extract_company(_company(dei_shares=400.0, diluted=1000.0), D("2025-02-10"))
    # 封面股数跟"净利润÷每股收益"倒推的股数对不上，改用对得上的稀释股数
    assert rec["shares"] == 1000.0 and rec["shares_source"] == "稀释加权股数"


def test_eps_consistency_flags_unit_problem():
    rec, _ = extract_company(_company(eps=0.1), D("2025-02-10"))
    assert rec["eps_check"] == 0.0
    rec2, _ = extract_company(_company(eps=0.2), D("2025-02-10"))
    assert rec2["eps_check"] > 0.15 and any("每股收益" in f for f in rec2["flags"])


def test_old_field_not_used_as_latest():
    cf = _company()
    # 资本开支只报到上个财年：不能拿来冒充最新一期
    cf["facts"]["us-gaap"]["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"] = [
        fact("2023-10-01", "2024-09-30", 20.0, "2024-11-01", "10-K")]
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["capex_ttm"] is None and rec["fcf_ttm"] is None
    assert any("资本开支只到" in f for f in rec["flags"])


def test_choose_ignores_future_filings_in_pit():
    items = [fact("2024-01-01", "2024-12-31", 1.0, "2025-02-01", "10-K")]
    facts = parse_tag(tax(Revenues=("USD", items)), "Revenues", "USD")
    assert choose(facts, "pit", D("2025-01-01")) == {}


def test_eps_consistency_none_without_data():
    assert eps_consistency({}) is None


def test_scale_error_in_diluted_shares_uses_cover():
    # 稀释股数标签单位报错（小了100万倍），封面股数是对的：按"净利润÷每股收益"核对后用封面股数
    rec, _ = extract_company(_company(dei_shares=1000.0, diluted=0.001), D("2025-02-10"))
    assert rec["shares"] == 1000.0 and rec["shares_source"] == "封面流通股数"


def test_stale_share_tags_fall_back_to_implied():
    cf = _company()
    del cf["facts"]["dei"]["EntityCommonStockSharesOutstanding"]
    cf["facts"]["us-gaap"]["WeightedAverageNumberOfDilutedSharesOutstanding"]["units"]["shares"] = [
        fact("2014-01-01", "2014-12-31", 1600.0, "2015-02-01", "10-K")]  # 十年前的
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["shares_source"] == "净利润÷每股收益倒推" and abs(rec["shares"] - 1000.0) < 1e-6


def test_ttm_does_not_mix_tags():
    gaap = tax(
        Revenues=("USD", [fact("2024-10-01", "2024-12-31", 30.0, "2025-02-01")]),   # 只有本季
        SalesRevenueNet=("USD", [fact("2023-10-01", "2024-09-30", 999.0, "2024-11-01", "10-K"),
                                 fact("2023-10-01", "2023-12-31", 1.0, "2024-02-01")]),
    )
    # 单个标签都算不出最新一期；两个标签没有重叠期间可以核对口径 → 允许接起来，但记为"混用"
    t = best_ttm(gaap, ["Revenues", "SalesRevenueNet"], "latest", None)
    assert t.value == 30.0 + 999.0 - 1.0 and t.note == "混用"


def test_ttm_joins_tags_that_agree():
    gaap = tax(
        RevenueFromContractWithCustomerExcludingAssessedTax=("USD", [
            fact("2024-10-01", "2024-12-31", 30.0, "2025-02-01"),
            fact("2023-10-01", "2023-12-31", 25.0, "2025-02-01")]),       # 今年换的新标签，带着去年同期对比数
        Revenues=("USD", [fact("2023-10-01", "2024-09-30", 100.0, "2024-11-01", "10-K"),
                          fact("2023-10-01", "2023-12-31", 25.0, "2024-02-01")]),   # 旧标签：同一期间也是25，口径一致
    )
    t = best_ttm(gaap, ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax"], "latest", None)
    assert t.value == 30.0 + 100.0 - 25.0 and t.note == "一致"


def test_merge_predecessor_facts():
    new = {"entityName": "New Holdco", "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        fact("2025-10-01", "2025-12-31", 30.0, "2026-02-01")]}}}}}
    old = {"entityName": "Old Co", "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        fact("2024-10-01", "2025-09-30", 100.0, "2025-11-01", "10-K"),
        fact("2024-10-01", "2024-12-31", 25.0, "2025-02-01")]}}}}}
    merged = merge_companyfacts(new, [old])
    t = best_ttm(merged["facts"]["us-gaap"], ["Revenues"], "latest", None)
    assert merged["entityName"] == "New Holdco" and t.value == 30.0 + 100.0 - 25.0


def test_compute_debt_notes_fallback():
    class F:
        def __init__(self, v):
            self.val = v
    debt, method = compute_debt({"notes": F(250), "secured": F(50), "st_borrowings": F(10)})
    assert debt == 310 and "可能不全" in method


def test_tag_gaps_lists_recent_candidates():
    cf = {"facts": {"us-gaap": {
        "PaymentsToAcquireOtherProductiveAssets": {"units": {"USD": [fact("2024-01-01", "2024-12-31", 5.0, "2025-02-01", "10-K")]}},
        "PaymentsToAcquireBusinessesNetOfCashAcquired": {"units": {"USD": [fact("2024-01-01", "2024-12-31", 5.0, "2025-02-01", "10-K")]}},
    }}}
    gaps = tag_gaps(cf, ["capex"], D("2025-03-01"))
    assert gaps["capex"] == ["PaymentsToAcquireOtherProductiveAssets"]


def test_debt_falls_back_to_recent_annual_value():
    cf = _company()
    g = cf["facts"]["us-gaap"]
    g["LongTermDebt"]["units"]["USD"] = [fact(None, "2024-09-30", 180.0, "2024-11-01", "10-K")]  # 只有年报里有
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["debt"] == 180.0 and "2024-09-30" in rec["debt_method"]
    assert any("有息负债用的是2024-09-30的数" in f for f in rec["flags"])
    del g["LongTermDebt"]
    rec2, _ = extract_company(cf, D("2025-02-10"))
    assert rec2["debt"] == 0.0 and any("有息负债未取到" in f for f in rec2["flags"])


def test_finance_lease_added_to_debt_once():
    cf = _company()
    g = cf["facts"]["us-gaap"]
    g["FinanceLeaseLiability"] = {"units": {"USD": [fact(None, "2024-12-31", 30.0, "2025-02-01")]}}
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["debt"] == 230.0 and rec["debt_method"].endswith("+融资租赁")
    # 负债标签本身已经含租赁：不再加
    g["LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"] = g.pop("LongTermDebt")
    rec2, _ = extract_company(cf, D("2025-02-10"))
    assert rec2["debt"] == 200.0 and "融资租赁" not in rec2["debt_method"]


def test_sbc_falls_back_to_last_12_months_when_quarter_not_disclosed():
    cf = _company()
    # 股权激励只在年报里披露：用上个财年的全年数并写明日期，不再按0
    cf["facts"]["us-gaap"]["ShareBasedCompensation"]["units"]["USD"] = [
        fact("2023-10-01", "2024-09-30", 10.0, "2024-11-01", "10-K")]
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["sbc_ttm"] == 10.0
    assert rec["fcf_ttm"] == 160.0 - 21.0 - 10.0
    assert any("股权激励用的是截至2024-09-30" in f for f in rec["flags"])
    assert not any("按0" in f for f in rec["flags"])


def test_sbc_too_old_is_not_used():
    cf = _company()
    cf["facts"]["us-gaap"]["ShareBasedCompensation"]["units"]["USD"] = [
        fact("2021-10-01", "2022-09-30", 10.0, "2022-11-01", "10-K")]
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["sbc_ttm"] is None and any("股权激励未报告，按0" in f for f in rec["flags"])


def test_split_reference_date_cover_vs_weighted():
    rec, _ = extract_company(_company(), D("2025-02-10"))
    # 封面流通股数：按封面日期算（之后拆股要补乘）
    assert rec["shares_source"] == "封面流通股数" and rec["shares_split_ref"] == "2025-01-20"
    rec2, _ = extract_company(_company(dei_shares=400.0, diluted=1000.0), D("2025-02-10"))
    # 加权股数：财报发出前已拆股的话公司会重报，所以按申报日算
    assert rec2["shares_source"] == "稀释加权股数" and rec2["shares_split_ref"] == "2025-02-01"


def test_extra_tags_only_for_listed_company():
    cf = _company()
    g = cf["facts"]["us-gaap"]
    # 这家公司年报用常规标签、季报换了另一个标签：常规标签算不到最新一期
    g["PaymentsToAcquirePropertyPlantAndEquipment"]["units"]["USD"] = [
        fact("2023-10-01", "2024-09-30", 20.0, "2024-11-01", "10-K")]
    g["PaymentsToAcquireOtherPropertyPlantAndEquipment"] = {"units": {"USD": [
        fact("2023-10-01", "2023-12-31", 5.0, "2025-02-01"),
        fact("2024-10-01", "2024-12-31", 6.0, "2025-02-01")]}}
    rec, _ = extract_company(cf, D("2025-02-10"))
    assert rec["capex_ttm"] is None          # 不在名单里：不用备用标签
    rec, detail = extract_company(cf, D("2025-02-10"), extra_tags={"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment"]})
    assert rec["capex_ttm"] == 6.0 + 20.0 - 5.0
    assert any("资本开支由几个口径可能不同的标签接起来算" in f for f in rec["flags"])

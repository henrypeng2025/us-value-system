"""AI成长名单：两档标准、排雷、存储芯片和第一太阳能的处理。"""
import datetime as dt

import pytest

from value import ai_growth as ag
from value import industry as ind
from value import lists, tracking
from value.valuation import dcf_value, implied_growth, run_valuation
from tests.test_valuation import AS_OF, PARAMS, make, rec_from

PARAMS_AI = {**PARAMS, "betas": {**PARAMS["betas"], "Computers/Peripherals": {"levered": 1.2, "unlevered_cash": 1.2}}}


def run(ticker="DELL", growth=0.30, mcap=60e9, sub="Technology Hardware, Storage & Peripherals", **kw):
    """收入每年增长 growth，经营利润率20%。"""
    rows = make(rev=lambda i: 10e9 * (1 + growth) ** ((i - 63) / 4), mcap=lambda i: mcap, debt=lambda i: 0.0, cash=lambda i: 0.0, **kw)
    rec = rec_from(rows, ticker=ticker, sector="Information Technology", sub=sub, mcap=mcap)
    rec.update(debt=0.0, cash=0.0, nt_filing_12m=False, da_ttm=1e8, price=mcap / 1e9, _history=rows, flags=[], new_results_8k=None)
    return lists.build(run_valuation([rec], PARAMS_AI, AS_OF), [rec])[0]


def price_for(g, growth=0.30, r=None):
    r = r or run()["discount_rate"]
    return dcf_value(10e9 * 0.2 * 0.79, g, r)


def test_two_tiers_follow_own_growth():
    r = run(mcap=price_for(0.10))
    assert r["ai_own"] == pytest.approx(0.30) and r["ai_required"] == pytest.approx(0.10, abs=1e-4)
    assert r["ai_tier"] == "一档"                                         # 上限 = min((30%+2.5%)/2, 15%) = 15%
    assert run(mcap=price_for(0.18))["ai_tier"] == "二档"                  # 超过15%，没超过20%
    x = run(mcap=price_for(0.25))
    assert x["ai_tier"] == "" and x["ai_reason"] == "股价要求的增长太高"
    # 算出来的"还要跌"真的正好到二档上限
    assert run(mcap=x["market_cap"] * (1 - x["ai_drop"]) * 0.9999)["ai_tier"] == "二档"
    # 增速18%：一档上限是10.25%，二档上限是18%
    r18 = run(growth=0.18)["discount_rate"]
    assert run(growth=0.18, mcap=price_for(0.10, r=r18))["ai_tier"] == "一档"
    assert run(growth=0.18, mcap=price_for(0.11, r=r18))["ai_tier"] == "二档"


def test_slow_growth_and_memory_use_ordinary_standard():
    assert run(growth=0.05, mcap=5e9)["ai_reason"].startswith("增长不到15%")
    assert run(ticker="WDC", mcap=5e9)["ai_reason"] == "存储芯片，不用AI标准"


def test_recent_slowdown_uses_the_lower_growth():
    slow = lambda i: 10e9 * 1.4 ** ((min(i, 59) - 59) / 4) * 1.16 ** (max(i - 59, 0) / 4)  # noqa: E731
    rows = make(rev=slow, mcap=lambda i: 40e9, debt=lambda i: 0.0, cash=lambda i: 0.0)
    yoy, cagr = ag.own_growth(rows, rows[-1]["end"])
    assert yoy == pytest.approx(0.16) and cagr > 0.25


def test_flags_and_peak_remove_from_list():
    r = run(mcap=price_for(0.10))
    r["flags_lit"] = ["持续稀释", "现金质量差"]
    assert ag.assess(r)["ai_reason"].startswith("2面红旗")
    r["flags_lit"] = ["AI周期可能见顶"]
    assert ag.assess(r)["ai_tier"] == "" and ag.assess(r)["ai_reason"] == "AI周期可能见顶"
    r["flags_lit"] = ["会计异常"]
    assert ag.assess(r)["ai_tier"] == "一档"


def test_first_solar_is_not_ai():
    assert not ind.ai_related("FSLR", "Semiconductors") and ind.ai_related("NVDA", "Semiconductors") and ind.ai_related("MSFT", "Systems Software")


def test_changes_summary_and_tracking(tmp_path):
    r = run(mcap=price_for(0.10))
    prev = ("2026-12-19", {"DELL": {"name": "Dell", "ai_tier": "二档"}, "OLD": {"name": "已调出", "ai_tier": "一档"}})
    chg = {c["ticker"]: c for c in lists.ai_changes([r], prev, {"DELL"})}
    assert chg["DELL"]["reason"] == "二档 → 一档" and chg["OLD"]["reason"] == "被调出标普500"
    text = lists.summary([r], [], None, AS_OF, [], list(chg.values()))
    assert "AI成长名单" in text and "一档" in text
    lists.write_lists([tmp_path], [r], [], AS_OF, list(chg.values()))
    assert "一档" in (tmp_path / "ai_growth.csv").read_text(encoding="utf-8")
    sig = tracking.add_signals(tmp_path / "s.csv", [], "2.2", dt.date(2026, 12, 26), [r])
    assert sig[0]["list"] == "AI一档" and sig[0]["ticker"] == "DELL"


def test_required_growth_matches_hand_calculation():
    r = run(mcap=50e9)
    assert r["ai_required"] == pytest.approx(implied_growth(50e9, 10e9 * 0.2 * 0.79, r["discount_rate"]), rel=1e-6)

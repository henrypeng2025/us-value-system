"""五项估值：用能手算的假数据核对。"""
import datetime as dt
import math

import pytest

from value import industry as ind
from value.baserates import prob_achieved, size_class
from value.reference import load_reference, parse_betas, parse_cpi, parse_erp
from value.valuation import (add_peer_scores, clean_rows, dcf_value, discount_rate, finalize, implied_growth,
                             normalized_at, peak_signals, percentile, run_valuation, trend_value, value_company)

AS_OF = dt.date(2026, 12, 26)
PARAMS = {"rf": 0.05, "erp": 0.046, "cpi_factor": 1.4,
          "betas": {"Total Market (without financials)": {"levered": 1.0, "unlevered_cash": 0.9},
                    "Semiconductor": {"levered": 1.5, "unlevered_cash": 1.5},
                    "Bank (Money Center)": {"levered": 0.76, "unlevered_cash": 0.44}}}


def quarters(n, last=dt.date(2026, 9, 30)):
    out = []
    y, m = last.year, last.month
    for _ in range(n):
        d = {3: 31, 6: 30, 9: 30, 12: 31}[m]
        out.append(dt.date(y, m, d))
        m -= 3
        if m == 0:
            y, m = y - 1, 12
    return out[::-1]


def make(n=64, rev=lambda i: 10e9, margin=lambda i: 0.2, mcap=lambda i: 20e9, fcf_share=0.8, **kw):
    rows = []
    for i, e in enumerate(quarters(n)):
        r = rev(i)
        op = r * margin(i)
        row = {"end": e.isoformat(), "revenue_ttm": r, "op_income_ttm": op, "net_income_ttm": op * 0.8, "cfo_ttm": op * fcf_share + 1e8,
               "capex_ttm": 1e8, "sbc_ttm": 0.0, "interest_ttm": 0.0, "shares": 1e9, "market_cap": mcap(i), "ev": mcap(i),
               "tsy10y": 2.0, "revenue_q": r / 4, "equity": 10e9, "goodwill": 0, "intangibles": 0, "da_ttm": 1e8}
        for k, f in kw.items():
            row[k] = f(i)
        rows.append(row)
    return rows


def rec_from(rows, ticker="T", sector="Industrials", sub="Building Products", mcap=None):
    last = rows[-1]
    m = mcap if mcap is not None else last["market_cap"]
    return {"ticker": ticker, "name": ticker, "sector": sector, "sub_industry": sub, "period_end": last["end"], "market_cap": m, "ev": m,
            **{k: last[k] for k in ("revenue_ttm", "op_income_ttm", "net_income_ttm", "cfo_ttm", "capex_ttm", "sbc_ttm", "interest_ttm", "equity")}}


def test_implied_growth_inverts_dcf():
    for g in (-0.05, 0.0, 0.03, 0.12):
        assert implied_growth(dcf_value(100, g, 0.09), 100, 0.09) == pytest.approx(g, abs=1e-6)
    assert implied_growth(1000, -5, 0.09) is None
    # 增长率等于永续增长率时，就是简单的 现金流×(1+g)/(r−g)
    assert dcf_value(100, 0.025, 0.09) == pytest.approx(100 * 1.025 / (0.09 - 0.025))


def test_discount_rate_floor():
    assert discount_rate(0.05, 0.046, 0.15) == pytest.approx(0.05 + 0.046 * 0.7)
    assert discount_rate(0.05, 0.046, 1.5) == pytest.approx(0.119)


def test_base_rate_uses_size_and_inflation():
    # 收入换成2015年美元再分组；正好是本组中位数时，约一半公司做到过
    med, _ = size_class(100e9 / 1.4)
    assert med == 1.1
    assert prob_achieved((1 + med / 100) * 1.025 - 1, 100e9, 1.4) == pytest.approx(0.5, abs=0.01)
    assert prob_achieved(0.02, 100e9, 1.4) > prob_achieved(0.05, 100e9, 1.4) > prob_achieved(0.20, 100e9, 1.4)


def test_history_percentile_two_versions():
    # 历史上企业价值一直是200亿，现在跌到100亿：比全部历史都便宜
    rows = make()
    r = value_company(rec_from(rows, mcap=10e9), rows, PARAMS, AS_OF)
    assert r["status"] == "可估" and r["s1"] == 100
    # 估值没变，但利率从2%涨到5%：不减利率不算便宜，减利率就排到最贵
    rows = make(mcap=lambda i: 20e9 + i * 1e6)
    r = value_company(rec_from(rows, mcap=20e9), rows, PARAMS, AS_OF)
    assert r["s1"] > 90 and r["s1_adj"] == 0


def test_short_history_uses_peers():
    rows = make(n=12)
    r = value_company(rec_from(rows), rows, PARAMS, AS_OF)
    assert r["s1"] is None and "无历史比较" in r["notes"]


def test_dropped_quarter_with_wrong_shares():
    rows = make()
    rows[-6]["shares"] = 1e6
    rows[-6]["market_cap"] = 20e6
    c = clean_rows(rows, AS_OF)
    assert c[-6]["market_cap"] is None and c[-7]["market_cap"] == 20e9


def test_trend_value_recovers_growth():
    q = quarters(40)
    pts = [(d, 1e9 * 1.10 ** ((d - q[0]).days / 365.25)) for d in q]
    assert trend_value(pts, q[-1]) == pytest.approx(pts[-1][1], rel=1e-6)


def test_cyclical_conservative_vs_relaxed():
    # 半导体：利润率前面20%，最近12个季度40%；收入最近翻倍
    rows = make(rev=lambda i: 10e9 if i < 52 else 20e9, margin=lambda i: 0.2 if i < 52 else 0.4)
    n = normalized_at(clean_rows(rows, AS_OF), len(rows) - 1, True, False)
    assert n["relaxed"] and n["quarters_above"] == 12
    assert n["relax_op"] == pytest.approx(0.4 * 20e9)                       # 最近3年平均利润率 × 实际收入
    assert n["cons_op"] == pytest.approx(0.2 * n["trend_revenue"])          # 10年中位数 × 趋势值
    # 见顶信号亮了就切回保守
    n = normalized_at(clean_rows(rows, AS_OF), len(rows) - 1, True, True)
    assert not n["relaxed"] and n["op"] == n["cons_op"]
    # 不是 AI 相关行业：一直用保守
    assert not normalized_at(clean_rows(rows, AS_OF), len(rows) - 1, False, False)["relaxed"]


def test_peak_signal_ignores_seasonality_and_clears():
    def rows_with(q):
        return [{"end": e.isoformat(), "revenue_q": v} for e, v in zip(quarters(len(q)), q)]
    # 季节性：每年圣诞季后连降两季，但都高于去年同期 → 不亮
    assert not any(peak_signals(rows_with([100, 80, 70, 75, 110, 88, 77, 82, 121, 97, 85, 90])))
    # 连降两季且低于去年同期 → 亮；之后连涨两季 → 解除
    s = peak_signals(rows_with([100, 100, 100, 100, 95, 90, 92, 95]))
    assert s[4] is False and s[5] is True and s[6] is True and s[7] is False
    # 存货天数比一年前高22%：收入还在涨（备货）不亮；收入环比下降、同比几乎没涨才亮
    def inv(q):
        return [{"end": e.isoformat(), "revenue_q": v, "inventory": s, "cogs_q": 91.25}
                for e, v, s in zip(quarters(6), q, [50, 50, 50, 50, 61, 62])]
    assert not any(peak_signals(inv([100, 110, 120, 130, 140, 150])))
    assert peak_signals(inv([100, 100, 100, 104, 102, 103]))[4] is True


def test_loss_quarters_are_not_compared():
    rows = make(margin=lambda i: -0.1 if 40 <= i < 46 else 0.2)
    r = value_company(rec_from(rows), rows, PARAMS, AS_OF)
    assert r["s1"] == 0                       # 其它季度估值都一样：不能因为有亏损季度就显得便宜


def test_beta_name_truncated_on_web_page():
    from value.valuation import beta_for
    b = {"Oil/Gas (Production and Exploratio": {"levered": 0.7}, "Oil/Gas (Integrated)": {"levered": 0.3}}
    assert beta_for(b, "Oil/Gas (Production and Exploration)")["levered"] == 0.7
    assert beta_for(b, "Software (Internet)") is None


def test_bank_gate_uses_own_return():
    rows = make(margin=lambda i: 0.15)                                      # 净利润12亿，净资产100亿：回报率12%
    r = value_company(rec_from(rows, sector="Financials", sub="Diversified Banks", mcap=10e9), rows, PARAMS, AS_OF)
    disc = 0.05 + 0.046 * 0.76
    assert r["method"] == ind.BANK and r["implied_return"] == pytest.approx(disc)   # 市净率1倍 → 要求回报率=折现率
    assert r["pass3"] is True
    r = value_company(rec_from(rows, sector="Financials", sub="Diversified Banks", mcap=30e9), rows, PARAMS, AS_OF)
    assert r["pass3"] is False


def test_loss_is_not_applicable_but_cyclical_trough_is_ok():
    rows = make(margin=lambda i: 0.2 if i < 63 else -0.05)
    r = value_company(rec_from(rows), rows, PARAMS, AS_OF)
    assert r["status"] == "暂不适用"
    r = value_company(rec_from(rows, sector="Materials", sub="Steel"), rows, PARAMS, AS_OF)
    assert r["status"] == "可估" and r["norm_op"] > 0                       # 周期股低谷亏损：按正常化利润估


def test_peers_and_gates():
    recs = []
    for i in range(6):
        rows = make(mcap=lambda _: 20e9)
        rec = rec_from(rows, ticker=f"P{i}", mcap=(5 + 5 * i) * 1e9)
        rec["_history"] = rows
        recs.append(rec)
    res = {r["ticker"]: r for r in run_valuation(recs, PARAMS, AS_OF, blocked={"P5": "数据不完整"})}
    assert res["P0"]["s2"] == 100 and res["P4"]["s2"] == 0
    assert res["P0"]["pass_both"] is True and res["P0"]["score"] > 80
    assert res["P5"]["status"] == "暂不适用" and res["P5"]["pass1"] is None
    assert res["P0"]["peer_count"] == 5


def test_method_and_parent_tables():
    assert ind.method_of("CAT", "Industrials", "Construction Machinery & Heavy Transportation Equipment") == ind.CAPTIVE
    assert ind.method_of("BRK-B", "Financials", "Multi-Sector Holdings") == ind.INSURANCE
    assert ind.method_of("V", "Financials", "Transaction & Payment Processing Services") == ind.GENERAL
    assert ind.parents("Data Center REITs", "Real Estate")[0] == "Equity REITs"
    assert ind.parents("新行业", "Industrials")[1] == "Industrials"


def test_reference_parsers_and_fallback(tmp_path):
    html = "<b>Implied ERP on December 1, 2026</b> = 4.62% (Trailing 12 month, with adjusted payout); 3.97%"
    assert parse_erp(html) == (4.62, "2026-12-01")
    f, d = parse_cpi('{"Results":{"series":[{"data":[{"year":"2026","period":"M11","value":"331.824"},{"year":"2026","period":"M10","value":"-"},{"year":"2025","period":"M12","value":"324.0"}]}]}}')
    assert f == 1.4 and d == "2026-11"
    rows = "".join(f"<tr><td>Ind {i}</td><td>10</td><td>1.10</td><td>5%</td><td>2%</td><td>1.0</td><td>1%</td><td>1.05</td></tr>" for i in range(90))
    head = "<tr><td>Industry Name</td><td>Number of firms</td><td>Beta</td><td>D/E Ratio</td><td>Effective Tax rate</td><td>Unlevered beta</td><td>Cash/Firm value</td><td>Unlevered beta corrected for cash</td></tr>"
    assert parse_betas(f"<table>{head}{rows}</table>")["Ind 3"] == {"levered": 1.1, "unlevered_cash": 1.05}

    import json
    p = tmp_path / "ref.json"
    p.write_text(json.dumps({"erp": {"value": 4.4, "date": "2026-11-01", "variant": "x"}, "betas_date": "2026-01", "betas": {"A": {}},
                             "cpi_factor": {"value": 1.4, "date": "x"}}), encoding="utf-8")

    class Log:
        def add(self, *a, **k):
            pass

    def boom(_):
        raise RuntimeError("网络不通")
    ref = load_reference(Log(), p, fetch=boom)
    assert ref["erp"]["value"] == 4.4 and set(ref["used_saved"]) == {"股权风险溢价", "行业风险系数", "物价倍数"}

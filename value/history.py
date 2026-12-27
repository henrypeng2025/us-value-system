"""历史数据：每家公司过去约10年、每个季度末的"最近12个月"数字、资产负债表、股数和市值。

第二期"跟自己历史比"要用。这里只整理数据，不算估值。

两步：
1) history_rows：只用 SEC 数据，得到每个季度末的期间型数字（12个月）、时点型数字和股数（附申报日期）。
2) add_market_data：拿到股价以后，按拆股调整股数，算市值和企业价值，并附上当时的10年期美债利率。

拆股调整的规则：某个股数是哪天申报的，就按那天之后发生的拆股去调整
（公司在拆股后的报告里会把旧期间的股数也改成拆股后的口径，所以按"申报日"而不是"期末"判断）。
"""
from __future__ import annotations

import datetime as dt

import pandas as pd

from .facts import (DEBT_PARTS, FLOW_TAGS, INSTANT_TAGS, QUARTER_DAYS, TTM, Fact, _agree, choose, compute_debt,
                    instant_at, instant_periods, parse_tag, ttm_at)

HIST_FLOWS = ["revenue", "op_income", "pretax_income", "net_income", "cfo", "capex", "sbc", "interest"]
# 财报往回取17年（SEC 结构化数据大约从2009年开始）：周期股在过去10年的每个时点，都要有之前至少5年的利润率可算。
# 市值受股价长度限制，仍然是11年左右。
HIST_YEARS = 17
# 只在估值里用的字段（不影响第一期的完整率）
VAL_FLOW_TAGS = {
    "da": FLOW_TAGS["da"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
             "CostOfGoodsSoldExcludingDepreciationDepletionAndAmortization", "CostOfSales"],
    "interest_paid": ["InterestPaidNet", "InterestPaid"],     # 没单独披露利息支出时，用实际付的利息代替（只用在负债红旗）
    "dividends": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends", "DividendsCommonStockCash",
                  "DividendsCash", "Dividends", "DividendsCommonStock"],
    "provision": ["ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanAndLeaseLosses", "ProvisionForLoanLossesExpensed",
                  "ProvisionForCreditLosses", "FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal"],
}
VAL_INSTANT_TAGS = {
    "inventory": ["InventoryNet", "InventoryNetOfAllowancesCustomerAdvancesAndProgressBillings", "InventoryFinishedGoodsNetOfReserves"],
    "goodwill": INSTANT_TAGS["goodwill"],
    "intangibles": INSTANT_TAGS["intangibles"],
}


def ttm_history(gaap: dict, tags: list[str], mode: str, as_of: dt.date | None,
                since: dt.date | None) -> dict[dt.date, TTM]:
    """每个期末的最近12个月：先按优先级用单个标签；算不出来再用口径一致的标签接起来；再不行才混用（记"混用"）。"""
    per = [choose(parse_tag(gaap, t, "USD"), mode, as_of) for t in tags]
    per = [p for p in per if p]
    if not per:
        return {}
    consistent: dict = {}
    for p in per:
        if not consistent:
            consistent = dict(p)
        elif _agree(consistent, p):
            for k, f in p.items():
                consistent.setdefault(k, f)
    loose: dict = {}
    for p in per:
        for k, f in p.items():
            loose.setdefault(k, f)
    ends = sorted({e for p in per for (s, e) in p if s is not None and (since is None or e >= since)})
    out: dict[dt.date, TTM] = {}
    for e in ends:
        t = None
        for p in per:
            t = ttm_at(p, e)
            if t is not None:
                break
        if t is None:
            t = ttm_at(consistent, e)
            if t is not None and len({x.tag for x in t.parts}) > 1:
                t.note = "一致"
        if t is None:
            t = ttm_at(loose, e)
            if t is not None and len({x.tag for x in t.parts}) > 1:
                t.note = "混用"
        if t is not None:
            out[e] = t
    return out


def quarter_values(gaap: dict, tags: list[str], mode: str, as_of: dt.date | None,
                   since: dt.date | None) -> dict[dt.date, float]:
    """每个季度末的单季数：直接报了单季就用；没有就用 年初至今 − 上一季的年初至今（第四季 = 全年 − 前三季）。"""
    out: dict[dt.date, float] = {}
    for t in tags:
        per = choose(parse_tag(gaap, t, "USD"), mode, as_of)
        flows = [f for f in per.values() if f.start is not None and (since is None or f.end >= since)]
        for f in flows:
            if f.end in out:
                continue
            same_end = [x for x in flows if x.end == f.end]
            q = [x for x in same_end if QUARTER_DAYS[0] <= x.days <= QUARTER_DAYS[1]]
            if q:
                out[f.end] = q[0].val
                continue
            for x in sorted(same_end, key=lambda x: x.days):
                prev = [y for y in flows if y.start == x.start and QUARTER_DAYS[0] <= (x.end - y.end).days <= QUARTER_DAYS[1] + 5]
                if x.days > QUARTER_DAYS[1] and prev:
                    out[f.end] = x.val - prev[0].val
                    break
    return out


def _shares_at(gaap: dict, end: dt.date, mode: str, as_of: dt.date | None) -> Fact | None:
    """期末那一季的加权稀释股数（优先单季）；没有就用基本股数。"""
    for tag in ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"):
        facts = [f for f in choose(parse_tag(gaap, tag, "shares"), mode, as_of).values()
                 if f.start is not None and abs((f.end - end).days) <= 3 and f.val > 0]
        if facts:
            return min(facts, key=lambda f: f.days)
    return None


def _cover_at(facts: dict, end: dt.date, mode: str, as_of: dt.date | None) -> Fact | None:
    """上面都没有时：这一季财报封面的流通股数（封面日期在期末之后10到80天），或资产负债表日的流通股数。"""
    cover = [f for f in choose(parse_tag(facts.get("dei", {}), "EntityCommonStockSharesOutstanding", "shares"), mode, as_of).values()
             if 10 <= (f.end - end).days <= 80 and f.val > 0]
    if cover:
        return min(cover, key=lambda f: f.end)
    bs = [f for f in choose(parse_tag(facts.get("us-gaap", {}), "CommonStockSharesOutstanding", "shares"), mode, as_of).values()
          if abs((f.end - end).days) <= 3 and f.val > 0]
    return bs[0] if bs else None


def _implied_at(gaap: dict, end: dt.date, mode: str, as_of: dt.date | None) -> tuple[float, dt.date] | None:
    """净利润 ÷ 每股收益 倒推的股数（同一期间、优先单季），附申报日期用于拆股调整。"""
    ni = {k: f for k, f in choose(parse_tag(gaap, "NetIncomeLoss", "USD"), mode, as_of).items()
          if f.start is not None and abs((f.end - end).days) <= 3}
    for eps_tag in ("EarningsPerShareDiluted", "EarningsPerShareBasic"):
        eps = choose(parse_tag(gaap, eps_tag, "USD/shares"), mode, as_of)
        best = None
        for k, n in ni.items():
            e = eps.get(k)
            if e is None or abs(e.val) < 0.10 or n.val == 0 or (n.val > 0) != (e.val > 0):
                continue
            if best is None or e.days < best[2]:
                best = (n.val / e.val, max(n.filed, e.filed), e.days)
        if best is not None:
            return best[0], best[1]
    return None


def history_rows(cf: dict, as_of: dt.date, mode: str = "latest", years: int = HIST_YEARS,
                 extra_tags: dict[str, list[str]] | None = None) -> list[dict]:
    """只用 SEC 数据的部分。每行一个季度末。金额单位美元，股数为申报时的口径（还没按拆股调整）。"""
    facts = (cf or {}).get("facts", {})
    gaap = facts.get("us-gaap", {})
    pit = as_of if mode == "pit" else None
    since = as_of - dt.timedelta(days=int(365.25 * years))
    extra_tags = extra_tags or {}
    flows = {name: ttm_history(gaap, FLOW_TAGS[name] + extra_tags.get(name, []), mode, pit, since) for name in HIST_FLOWS}
    val_flows = {name: ttm_history(gaap, tags, mode, pit, since) for name, tags in VAL_FLOW_TAGS.items()}
    val_inst = {name: instant_periods(gaap, tags, "USD", mode, pit) for name, tags in VAL_INSTANT_TAGS.items()}
    rev_q = quarter_values(gaap, FLOW_TAGS["revenue"], mode, pit, since)
    cogs_q = quarter_values(gaap, VAL_FLOW_TAGS["cogs"], mode, pit, since)
    ends = sorted(set(flows["net_income"]) | set(flows["revenue"]))
    inst = {name: instant_periods(gaap, tags, "USD", mode, pit) for name, tags in INSTANT_TAGS.items()}
    rows = []
    for e in ends:
        row: dict = {"end": e.isoformat()}
        mixed = []
        filed = []
        for name in HIST_FLOWS:
            t = flows[name].get(e)
            row[f"{name}_ttm"] = t.value if t is not None else None
            if t is not None:
                filed.append(t.available)
                if t.note == "混用":
                    mixed.append(name)
        if row.get("op_income_ttm") is None and row.get("pretax_income_ttm") is not None:
            row["op_income_ttm"] = row["pretax_income_ttm"] + (row.get("interest_ttm") or 0.0)
            row["op_income_estimated"] = True
        parts = {k: instant_at(inst[k], e) for k in DEBT_PARTS}
        if any(parts.values()):
            debt, _ = compute_debt(parts)
            used = {f.tag for f in parts.values() if f is not None}
            if not any("CapitalLease" in t for t in used):
                fl = instant_at(inst["fin_lease_total"], e)
                fl_val = fl.val if fl is not None else None
                if fl_val is None:
                    n, c = instant_at(inst["fin_lease_noncurrent"], e), instant_at(inst["fin_lease_current"], e)
                    if n is not None or c is not None:
                        fl_val = (n.val if n is not None else 0.0) + (c.val if c is not None else 0.0)
                debt += fl_val or 0.0
            row["debt"] = debt
        else:
            row["debt"] = None   # 这一期没报负债：不当成0
        for name in ("cash", "st_investments", "equity", "total_assets"):
            f = instant_at(inst[name], e)
            row[name] = f.val if f is not None else None
        for name, series in val_flows.items():
            row[f"{name}_ttm"] = series[e].value if e in series else None
        for name, per in val_inst.items():
            f = instant_at(per, e)
            row[name] = f.val if f is not None else None
        row["revenue_q"] = rev_q.get(e)
        row["cogs_q"] = cogs_q.get(e)
        # 股数：加权股数跟"净利润÷每股收益"倒推值核对，差超过25%（常见是标签单位报错，差1000倍）就用倒推值
        sh = _shares_at(gaap, e, mode, pit)
        imp = _implied_at(gaap, e, mode, pit)
        if sh is not None and (imp is None or 0.75 <= sh.val / imp[0] <= 1.33):
            row["shares_reported"], row["shares_filed"], row["shares_source"] = sh.val, sh.filed.isoformat(), "加权股数"
        elif imp is not None and imp[0] > 0:
            row["shares_reported"], row["shares_filed"], row["shares_source"] = imp[0], imp[1].isoformat(), "净利润÷每股收益"
        elif sh is None and imp is None:
            cv = _cover_at(facts, e, mode, pit)
            if cv is not None:
                row["shares_reported"], row["shares_filed"], row["shares_source"] = cv.val, cv.filed.isoformat(), "流通股数"
        row["filed"] = max(filed).isoformat() if filed else None
        row["mixed_tags"] = "、".join(mixed)
        rows.append(row)
    return rows


def split_factor_after(splits: pd.Series, date: dt.date) -> float:
    """date 之后发生的所有拆股的累计倍数（4拆1记4，1并10记0.1）。"""
    if splits is None or splits.empty:
        return 1.0
    s = splits[(splits > 0) & (splits.index > pd.Timestamp(date))]
    f = 1.0
    for v in s.values:
        f *= float(v)
    return f


def price_on(close: pd.Series, date: dt.date) -> float | None:
    """date 当天或之前最近一个交易日的收盘价（只按拆股调整过的价格）。"""
    s = close[close.index <= pd.Timestamp(date)]
    if s.empty or (pd.Timestamp(date) - s.index[-1]).days > 7:
        return None
    return float(s.iloc[-1])


def fix_share_scale(rows: list[dict]) -> None:
    """股数单位报错（差1000倍、100万倍）的季度：跟这家公司股数的中位数比，差得正好是1000的整数次方就改回来并标出。"""
    vals = sorted(r["shares"] for r in rows if r.get("shares"))
    if len(vals) < 4:
        return
    med = vals[len(vals) // 2]
    for r in rows:
        v = r.get("shares")
        if not v:
            continue
        for k in (1e3, 1e6, 1e-3, 1e-6):
            if 0.7 <= (v / med) / k <= 1.4:
                r["shares"] = v / k
                r["shares_source"] = (r.get("shares_source") or "") + "（单位报错，已改正）"
                break


DEBT_RATE_HIGH = 0.12       # 利息按12%的利率倒推负债：这样还比报出来的负债多很多，说明负债没取全
DEBT_GAP_MAX = 0.05         # 差额超过市值的5%才算影响结果


def debt_gap(debt: float | None, interest: float | None, mcap: float | None) -> float:
    """按利息倒推，有息负债至少少算了市值的百分之几（0 = 看不出少算）。"""
    if not interest or not mcap or interest <= 0 or mcap <= 0:
        return 0.0
    return max(0.0, (interest / DEBT_RATE_HIGH - (debt or 0.0)) / mcap)


def row_interest(row: dict) -> float | None:
    v = [row.get(k) for k in ("interest_ttm", "interest_paid_ttm") if row.get(k) is not None]
    return max(v) if v else None


def add_market_data(rows: list[dict], prices: pd.DataFrame | None, tsy: pd.Series | None) -> list[dict]:
    """补上：按拆股调整后的股数、季度末股价、市值、企业价值、当时的10年期美债利率。"""
    close = prices["Close"] if prices is not None and "Close" in prices.columns else None
    splits = prices["Stock Splits"].fillna(0) if prices is not None and "Stock Splits" in prices.columns else None
    first = close.index[0].date() if close is not None and len(close) else None
    for row in rows:
        sh, filed = row.get("shares_reported"), row.get("shares_filed")
        if first is not None and dt.date.fromisoformat(row["end"]) < first:
            row["shares"] = None      # 股价还没开始的年份：拆股记录不全，股数没法调整，也用不到
            continue
        row["shares"] = sh * split_factor_after(splits, dt.date.fromisoformat(filed)) if sh and filed else None
    fix_share_scale(rows)
    for row in rows:
        end = dt.date.fromisoformat(row["end"])
        row["price"] = price_on(close, end) if close is not None else None
        row["market_cap"] = row["price"] * row["shares"] if row["price"] is not None and row["shares"] else None
        if row["market_cap"] is not None and row.get("debt") is not None and row.get("cash") is not None:
            row["ev"] = row["market_cap"] + row["debt"] - row["cash"] - (row.get("st_investments") or 0.0)
        else:
            row["ev"] = None
        if row["ev"] is not None and debt_gap(row.get("debt"), row_interest(row), row["market_cap"]) > DEBT_GAP_MAX:
            row["ev"], row["debt_partial"] = None, True      # 负债没取全的季度，企业价值会算小，不用
        if tsy is not None and not tsy.empty:
            s = tsy[tsy.index <= pd.Timestamp(end)]
            row["tsy10y"] = float(s.iloc[-1]) if not s.empty and (pd.Timestamp(end) - s.index[-1]).days <= 7 else None
        else:
            row["tsy10y"] = None
    return rows


def coverage_years(rows: list[dict], field: str) -> float:
    """这个字段有值的季度覆盖了多少年（从最早到最晚）。"""
    ends = [dt.date.fromisoformat(r["end"]) for r in rows if r.get(field) is not None]
    return round((max(ends) - min(ends)).days / 365.25, 1) if len(ends) >= 2 else 0.0

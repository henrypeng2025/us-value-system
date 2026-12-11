"""从 SEC companyfacts 里提取财报数字，并计算最近12个月（TTM）的值。

原则：
- 只用 10-K / 10-Q（含修订版、过渡期报告）和外国公司的 20-F / 40-F 里的数字。
- 每个字段按候选标签的优先顺序取数：同一个期间，排在前面的标签有值就用它。
  每个数字都记下用了哪个标签、哪个期间、哪天申报，方便核对。
- 同一期间被申报过多次（后来的报告重述了旧数字）：
  实时（mode="latest"）用最新申报的值；回测（mode="pit"）只用 as_of 当天已经申报的、第一次公布的值。
- 算不出来就是 None，绝不估计补缺；某个字段只有旧期间的数据，也不拿来冒充最新一期。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

ANNUAL_FORMS = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
QUARTER_FORMS = {"10-Q", "10-Q/A", "10-QT", "10-QT/A"}
FORMS = ANNUAL_FORMS | QUARTER_FORMS

ANNUAL_DAYS = (350, 380)
QUARTER_DAYS = (80, 100)

# 期间型数字（利润表、现金流量表）：字段 → 候选标签（按优先顺序）
FLOW_TAGS: dict[str, list[str]] = {
    "revenue": [
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueGoodsNet",
        "SalesRevenueServicesNet",
        "RevenuesNetOfInterestExpense",
        "RegulatedAndUnregulatedOperatingRevenue",
    ],
    "op_income": ["OperatingIncomeLoss"],
    "pretax_income": [
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ],
    "net_income": ["NetIncomeLoss", "NetIncomeLossAvailableToCommonStockholdersBasic", "ProfitLoss"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PaymentsForCapitalImprovements",
        "PaymentsToAcquireOilAndGasPropertyAndEquipment",
        "PaymentsToExploreAndDevelopOilAndGasProperties",
    ],
    "sbc": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
           "DepreciationAndAmortization", "Depreciation"],
    "interest": ["InterestExpense", "InterestExpenseNonoperating", "InterestExpenseDebt", "InterestAndDebtExpense"],
}

# 时点型数字（资产负债表）
INSTANT_TAGS: dict[str, list[str]] = {
    "total_assets": ["Assets"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash"],
    "st_investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                       "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "goodwill": ["Goodwill"],
    "intangibles": ["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"],
    "ltd_total": ["LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities"],
    "ltd_noncurrent": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "ltd_current": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "debt_current": ["DebtCurrent"],
    "st_borrowings": ["ShortTermBorrowings", "CommercialPaper"],
}

# 主要的期间型字段：它们的最新一期必须跟公司最新一期对齐，否则不用
ALIGNED_FLOWS = ["revenue", "op_income", "pretax_income", "net_income", "cfo", "capex", "sbc", "da", "interest"]
FIELD_CN = {"revenue": "收入", "op_income": "经营利润", "net_income": "净利润", "cfo": "经营现金流", "capex": "资本开支"}


@dataclass(frozen=True)
class Fact:
    start: dt.date | None
    end: dt.date
    val: float
    filed: dt.date
    form: str
    accn: str
    tag: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1 if self.start else 0


@dataclass
class TTM:
    value: float
    end: dt.date
    method: str
    parts: tuple[Fact, ...] = field(default_factory=tuple)

    @property
    def available(self) -> dt.date:
        return max(p.filed for p in self.parts)

    @property
    def tag(self) -> str:
        return self.parts[0].tag if self.parts else ""


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def parse_tag(taxonomy: dict, tag: str, unit: str) -> list[Fact]:
    node = taxonomy.get(tag) if taxonomy else None
    if not node:
        return []
    out: list[Fact] = []
    for item in node.get("units", {}).get(unit, []):
        if item.get("form", "") not in FORMS:
            continue
        try:
            out.append(Fact(
                start=_date(item["start"]) if item.get("start") else None,
                end=_date(item["end"]),
                val=float(item["val"]),
                filed=_date(item["filed"]),
                form=item["form"],
                accn=str(item.get("accn", "")),
                tag=tag,
            ))
        except (KeyError, ValueError, TypeError):
            continue
    return out


def choose(facts: list[Fact], mode: str = "latest", as_of: dt.date | None = None) -> dict[tuple, Fact]:
    """同一期间只留一个值：latest = 最新申报；pit = as_of 当天已申报的第一次公布值。"""
    best: dict[tuple, Fact] = {}
    for f in facts:
        if as_of is not None and f.filed > as_of:
            continue
        key = (f.start, f.end)
        cur = best.get(key)
        if cur is None:
            best[key] = f
        elif mode == "latest" and (f.filed, f.accn) > (cur.filed, cur.accn):
            best[key] = f
        elif mode == "pit" and (f.filed, f.accn) < (cur.filed, cur.accn):
            best[key] = f
    return best


def merged_periods(taxonomy: dict, tags: list[str], unit: str = "USD", mode: str = "latest",
                   as_of: dt.date | None = None) -> dict[tuple, Fact]:
    """多个候选标签合并：同一期间，优先级高的标签先占位。"""
    out: dict[tuple, Fact] = {}
    for tag in tags:
        for key, f in choose(parse_tag(taxonomy, tag, unit), mode, as_of).items():
            out.setdefault(key, f)
    return out


def _is_annual(f: Fact) -> bool:
    return f.start is not None and ANNUAL_DAYS[0] <= f.days <= ANNUAL_DAYS[1]


def _quarter_chain(periods: dict[tuple, Fact], end: dt.date) -> list[Fact] | None:
    quarters = [f for f in periods.values() if f.start is not None and QUARTER_DAYS[0] <= f.days <= QUARTER_DAYS[1]]
    chain: list[Fact] = []
    cur_end = end
    for _ in range(4):
        cands = [f for f in quarters if abs((f.end - cur_end).days) <= 3]
        if not cands:
            return None
        f = min(cands, key=lambda x: abs((x.end - cur_end).days))
        chain.append(f)
        cur_end = f.start - dt.timedelta(days=1)
    return chain


def ttm_at(periods: dict[tuple, Fact], end: dt.date) -> TTM | None:
    """截至 end 的最近12个月。

    1) 有这一期的全年数 → 直接用
    2) 否则：年初至今 + 上一财年全年 − 上年同期年初至今（季报里现金流量表只报年初至今，所以统一这样算）
    3) 再不行：最近4个单季相加
    """
    durs = [f for (s, e), f in periods.items() if s is not None and e == end]
    if not durs:
        return None
    annual = [f for f in durs if _is_annual(f)]
    if annual:
        f = min(annual, key=lambda x: abs(x.days - 365))
        return TTM(f.val, end, "全年", (f,))
    ytds = [f for f in durs if QUARTER_DAYS[0] <= f.days < ANNUAL_DAYS[0]]
    if ytds:
        ytd = max(ytds, key=lambda x: x.days)
        fy_cands = [f for f in periods.values() if _is_annual(f) and -3 <= (ytd.start - f.end).days <= 10]
        if fy_cands:
            fy_prev = min(fy_cands, key=lambda f: abs((ytd.start - f.end).days - 1))
            target_end = ytd.end - dt.timedelta(days=364)
            prev_cands = [f for f in periods.values()
                          if f.start is not None and abs(f.days - ytd.days) <= 14
                          and abs((f.end - target_end).days) <= 14
                          and abs((f.start - fy_prev.start).days) <= 14]
            if prev_cands:
                ytd_prev = min(prev_cands, key=lambda f: abs((f.end - target_end).days))
                return TTM(ytd.val + fy_prev.val - ytd_prev.val, end, "年初至今+上年全年-上年同期",
                           (ytd, fy_prev, ytd_prev))
    chain = _quarter_chain(periods, end)
    if chain:
        return TTM(sum(f.val for f in chain), end, "最近4个单季相加", tuple(chain))
    return None


def ttm_series(periods: dict[tuple, Fact], since: dt.date | None = None) -> list[TTM]:
    ends = sorted({e for (s, e) in periods if s is not None and (since is None or e >= since)})
    out = []
    for e in ends:
        t = ttm_at(periods, e)
        if t is not None:
            out.append(t)
    return out


def latest_ttm(periods: dict[tuple, Fact]) -> TTM | None:
    ends = sorted({e for (s, e) in periods if s is not None}, reverse=True)
    for e in ends[:4]:
        t = ttm_at(periods, e)
        if t is not None:
            return t
    return None


def instant_periods(taxonomy: dict, tags: list[str], unit: str = "USD", mode: str = "latest",
                    as_of: dt.date | None = None) -> dict[dt.date, Fact]:
    merged = merged_periods(taxonomy, tags, unit, mode, as_of)
    return {e: f for (s, e), f in merged.items() if s is None}


def instant_at(periods: dict[dt.date, Fact], anchor: dt.date, tol_days: int = 3) -> Fact | None:
    cands = [f for e, f in periods.items() if abs((e - anchor).days) <= tol_days]
    return min(cands, key=lambda f: abs((f.end - anchor).days)) if cands else None


def compute_debt(inst: dict[str, Fact | None]) -> tuple[float, str]:
    """有息负债。不同公司的报法不同，按固定顺序组合，并记下用的哪种组合。"""
    v = {k: (f.val if f is not None else None) for k, f in inst.items()}
    stb = v.get("st_borrowings") or 0.0
    if v.get("ltd_total") is not None:
        return v["ltd_total"] + stb, "长期债务合计+短期借款"
    if v.get("ltd_noncurrent") is not None:
        if v.get("debt_current") is not None:
            return v["ltd_noncurrent"] + v["debt_current"], "非流动长期债务+流动债务合计"
        return v["ltd_noncurrent"] + (v.get("ltd_current") or 0.0) + stb, "非流动+一年内到期长期债务+短期借款"
    if v.get("debt_current") is not None:
        return v["debt_current"], "只有流动债务"
    if v.get("st_borrowings") is not None:
        return stb, "只有短期借款"
    return 0.0, "未报告负债，按0"


def _latest_fact(facts: list[Fact], prefer_quarter: bool = False) -> Fact | None:
    if not facts:
        return None
    if prefer_quarter:
        return max(facts, key=lambda f: (f.end, -(f.days if f.start else 0)))
    return max(facts, key=lambda f: (f.end, f.filed))


def extract_company(cf: dict, as_of: dt.date, mode: str = "latest") -> tuple[dict, dict]:
    """返回 (一行记录, 核对明细)。记录里的金额单位都是美元，股数是股。"""
    facts = (cf or {}).get("facts", {})
    gaap = facts.get("us-gaap", {})
    dei = facts.get("dei", {})
    pit_as_of = as_of if mode == "pit" else None
    rec: dict = {"entity_name": (cf or {}).get("entityName", "")}
    detail: dict = {}
    flags: list[str] = []

    # 期间型
    ttms: dict[str, TTM | None] = {}
    periods_by_field: dict[str, dict] = {}
    for name, tags in FLOW_TAGS.items():
        p = merged_periods(gaap, tags, "USD", mode, pit_as_of)
        periods_by_field[name] = p
        ttms[name] = latest_ttm(p)

    anchor_candidates = [t.end for k in ("net_income", "revenue") if (t := ttms.get(k)) is not None]
    period_end = max(anchor_candidates) if anchor_candidates else None
    rec["period_end"] = period_end.isoformat() if period_end else None

    for name in ALIGNED_FLOWS:
        t = ttms.get(name)
        if t is not None and period_end is not None and t.end != period_end:
            # 只有旧期间的数据：不拿来冒充最新一期
            if name in FIELD_CN:
                flags.append(f"{FIELD_CN[name]}只到{t.end.isoformat()}，不用旧数据")
            t = None
            ttms[name] = None
        rec[f"{name}_ttm"] = t.value if t is not None else None
        if t is not None:
            detail[name] = {"value": t.value, "end": t.end.isoformat(), "method": t.method,
                            "tags": sorted({p.tag for p in t.parts}),
                            "filed": t.available.isoformat(), "accn": t.parts[0].accn}

    # 经营利润：没有报告值时，用税前利润+利息支出推算，并标出来
    rec["op_income_method"] = "报告值" if rec.get("op_income_ttm") is not None else None
    if rec.get("op_income_ttm") is None and rec.get("pretax_income_ttm") is not None:
        rec["op_income_ttm"] = rec["pretax_income_ttm"] + (rec.get("interest_ttm") or 0.0)
        rec["op_income_method"] = "税前利润+利息（推算）"

    # 自由现金流 = 经营现金流 − 资本开支 − 股权激励
    if rec.get("cfo_ttm") is not None and rec.get("capex_ttm") is not None:
        sbc = rec.get("sbc_ttm")
        if sbc is None:
            flags.append("股权激励未报告，按0")
            sbc = 0.0
        rec["fcf_ttm"] = rec["cfo_ttm"] - rec["capex_ttm"] - sbc
    else:
        rec["fcf_ttm"] = None

    rec["revenue_tag"] = detail.get("revenue", {}).get("tags", [""])[0] if "revenue" in detail else ""
    rec["ttm_filed"] = max((d["filed"] for d in detail.values()), default=None)

    # 历史深度：收入（没有就用净利润）的 TTM 能往回算多少年
    base = "revenue" if periods_by_field["revenue"] else "net_income"
    since = as_of - dt.timedelta(days=int(365.25 * 11))
    series = ttm_series(periods_by_field[base], since)
    if series:
        rec["history_years"] = round((series[-1].end - series[0].end).days / 365.25, 1)
        rec["history_points"] = len(series)
    else:
        rec["history_years"] = 0.0
        rec["history_points"] = 0

    # 时点型：都取最新一期资产负债表那一天的值
    inst_periods = {name: instant_periods(gaap, tags, "USD", mode, pit_as_of) for name, tags in INSTANT_TAGS.items()}
    bs_dates = sorted(inst_periods["total_assets"], reverse=True)
    bs_date = bs_dates[0] if bs_dates else None
    rec["balance_sheet_date"] = bs_date.isoformat() if bs_date else None
    inst: dict[str, Fact | None] = {}
    for name, p in inst_periods.items():
        inst[name] = instant_at(p, bs_date) if bs_date else None
    for name in ("total_assets", "cash", "st_investments", "equity", "goodwill", "intangibles"):
        f = inst.get(name)
        rec[name] = f.val if f is not None else None
        if f is not None:
            detail[name] = {"value": f.val, "end": f.end.isoformat(), "tags": [f.tag],
                            "filed": f.filed.isoformat(), "accn": f.accn}
    if bs_date is not None:
        debt, method = compute_debt({k: inst.get(k) for k in ("ltd_total", "ltd_noncurrent", "ltd_current",
                                                               "debt_current", "st_borrowings")})
        rec["debt"], rec["debt_method"] = debt, method
        detail["debt"] = {"value": debt, "end": bs_date.isoformat(), "method": method}
    else:
        rec["debt"], rec["debt_method"] = None, None
    if bs_date is not None and period_end is not None and abs((bs_date - period_end).days) > 5:
        flags.append(f"资产负债表日{bs_date.isoformat()}与利润表期末不一致")

    # 股数：封面流通股数（单一股类公司）→ 资产负债表流通股数 → 稀释加权股数
    diluted = _latest_fact(list(choose(parse_tag(gaap, "WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
                                       mode, pit_as_of).values()), prefer_quarter=True)
    if diluted is None:
        diluted = _latest_fact(list(choose(parse_tag(gaap, "WeightedAverageNumberOfSharesOutstandingBasic", "shares"),
                                           mode, pit_as_of).values()), prefer_quarter=True)
    cover = _latest_fact(list(choose(parse_tag(dei, "EntityCommonStockSharesOutstanding", "shares"),
                                     mode, pit_as_of).values()))
    bs_shares = _latest_fact(list(choose(parse_tag(gaap, "CommonStockSharesOutstanding", "shares"),
                                         mode, pit_as_of).values()))
    shares, source, shares_date = None, None, None
    for f, label in ((cover, "封面流通股数"), (bs_shares, "资产负债表流通股数")):
        if f is None or f.val <= 0 or (as_of - f.end).days > 200:
            continue
        if diluted is not None and diluted.val > 0:
            ratio = f.val / diluted.val
            if not (0.85 <= ratio <= 1.15):
                flags.append(f"{label}与稀释股数相差过大（{ratio:.2f}倍），改用稀释股数")
                continue
        shares, source, shares_date = f.val, label, f.end
        break
    if shares is None and diluted is not None and diluted.val > 0:
        shares, source, shares_date = diluted.val, "稀释加权股数", diluted.end
    rec["shares"], rec["shares_source"] = shares, source
    rec["shares_date"] = shares_date.isoformat() if shares_date else None
    rec["diluted_shares"] = diluted.val if diluted is not None else None

    # 股数口径核对：最近一个财年 净利润÷稀释股数 跟报告的稀释每股收益比
    rec["eps_check"] = eps_consistency(gaap, mode, pit_as_of)
    if rec["eps_check"] is not None and rec["eps_check"] > 0.15:
        flags.append(f"每股收益对不上（差{rec['eps_check']:.0%}），股数口径可疑")

    rec["flags"] = flags
    return rec, detail


def eps_consistency(gaap: dict, mode: str = "latest", as_of: dt.date | None = None) -> float | None:
    """最近一个财年：|净利润÷稀释股数 − 报告的稀释每股收益| ÷ |报告值|。算不了返回 None。"""
    ni = {k: f for k, f in merged_periods(gaap, ["NetIncomeLoss"], "USD", mode, as_of).items() if _is_annual(f)}
    sh = {k: f for k, f in merged_periods(gaap, ["WeightedAverageNumberOfDilutedSharesOutstanding",
                                                 "WeightedAverageNumberOfSharesOutstandingBasic"],
                                          "shares", mode, as_of).items() if _is_annual(f)}
    eps = {k: f for k, f in merged_periods(gaap, ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
                                           "USD/shares", mode, as_of).items() if _is_annual(f)}
    keys = sorted(set(ni) & set(sh) & set(eps), key=lambda k: k[1], reverse=True)
    for k in keys:
        if sh[k].val > 0 and abs(eps[k].val) > 0.05:
            implied = ni[k].val / sh[k].val
            return abs(implied - eps[k].val) / abs(eps[k].val)
    return None

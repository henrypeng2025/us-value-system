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
    # 总收入类标签排在前面；"客户合同收入"只是总收入的一部分（公用事业等还有非合同收入），排在后面
    "revenue": [
        "Revenues",
        "RegulatedAndUnregulatedOperatingRevenue",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "SalesRevenueGoodsNet",
        "SalesRevenueServicesNet",
        "RevenuesNetOfInterestExpense",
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
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash",
             # 有终止经营业务的公司季报里只报这个（含少量受限现金）
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations"],
    "st_investments": ["ShortTermInvestments", "MarketableSecuritiesCurrent",
                       "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "goodwill": ["Goodwill"],
    "intangibles": ["IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet"],
    "ltd_total": ["DebtLongtermAndShorttermCombinedAmount", "LongTermDebt",
                  "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
                  "DebtAndCapitalLeaseObligations", "DebtInstrumentCarryingAmount"],
    "ltd_noncurrent": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "ltd_current": ["LongTermDebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "debt_current": ["DebtCurrent"],
    "st_borrowings": ["ShortTermBorrowings", "CommercialPaper"],
    # 以上都没有时的退路（REIT、部分公司只按票据类型报）：可能不全，单独标出来
    "notes": ["SeniorNotes", "SeniorLongTermNotes", "UnsecuredDebt", "NotesPayable", "LongTermNotesPayable",
              "ConvertibleLongTermNotesPayable", "ConvertibleNotesPayable"],
    "secured": ["SecuredDebt"],
    # 融资租赁负债：利息在经营利润之下，属于负债性质，算进有息负债；经营租赁不算（费用已经扣在经营利润里）
    "fin_lease_total": ["FinanceLeaseLiability"],
    "fin_lease_noncurrent": ["FinanceLeaseLiabilityNoncurrent"],
    "fin_lease_current": ["FinanceLeaseLiabilityCurrent"],
    # 经营租赁负债：不算进有息负债，只记下来备查（跟别家数据对照时用）
    "op_lease_total": ["OperatingLeaseLiability"],
    "op_lease_noncurrent": ["OperatingLeaseLiabilityNoncurrent"],
    "op_lease_current": ["OperatingLeaseLiabilityCurrent"],
}
DEBT_SPLIT_RATIO = 1.3
DEBT_PARTS = ("ltd_total", "ltd_noncurrent", "ltd_current", "debt_current", "st_borrowings", "notes", "secured")

# 主要的期间型字段：它们的最新一期必须跟公司最新一期对齐，否则不用
SBC_OLD_MAX_DAYS = 400   # 股权激励只有旧期间的数时，最多往回用多久的
ALIGNED_FLOWS = ["revenue", "op_income", "pretax_income", "net_income", "cfo", "capex", "sbc", "da", "interest"]
RESTATED_NOTE = 0.03     # 去年同期被改动超过12个月合计的3%就标出来（超过10%不估值，见 valuation.py）
RESTATED_CN = {"revenue": "收入", "op_income": "经营利润", "pretax_income": "税前利润", "cfo": "经营现金流", "net_income": "净利润"}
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
    note: str = ""   # "" 单一标签；"一致" 几个标签在重叠期间数值相同；"混用" 口径没法核对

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


def restated_share(gaap: dict, t: TTM | None, floor: float = 0.0) -> float | None:
    """上年同期的数后来被改了多少，占最近12个月合计的比例（负数 = 改小了）。floor：合计很小时，至少用这个数当分母。

    分拆或终止经营以后，新季报会把去年同期改成不含分出去业务的数，但上年全年还是原来的口径：
    "年初至今 + 上年全年 − 上年同期"就混了两种口径（安波福2026年分拆，12个月收入算成206亿，实际约127亿）。
    """
    if t is None or len(t.parts) != 3 or not t.value:
        return None
    _, fy, prev = t.parts
    old = [f for f in parse_tag(gaap, prev.tag, "USD") if (f.start, f.end) == (prev.start, prev.end) and f.filed <= fy.filed]
    if not old:
        return None
    first = min(old, key=lambda f: (f.filed, f.accn))
    return (prev.val - first.val) / max(abs(t.value), floor)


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
    # 有的公司用"长期债务"标签报的只是其中一小块（万豪只报了2300万，实际160多亿）：
    # 非流动加流动比它多出两成以上时，用后者
    split = (v.get("ltd_noncurrent") or 0.0) + (v.get("debt_current") if v.get("debt_current") is not None else (v.get("ltd_current") or 0.0) + stb)
    if v.get("ltd_total") is not None and not (v.get("ltd_noncurrent") is not None and split > DEBT_SPLIT_RATIO * (v["ltd_total"] + stb)):
        return v["ltd_total"] + stb, "长期债务合计+短期借款"
    if v.get("ltd_noncurrent") is not None:
        if v.get("debt_current") is not None:
            return v["ltd_noncurrent"] + v["debt_current"], "非流动长期债务+流动债务合计"
        return v["ltd_noncurrent"] + (v.get("ltd_current") or 0.0) + stb, "非流动+一年内到期长期债务+短期借款"
    if v.get("notes") is not None or v.get("secured") is not None:
        total = (v.get("notes") or 0.0) + (v.get("secured") or 0.0) + (v.get("debt_current") or 0.0) + stb
        return total, "按票据类标签合计（可能不全）"
    if v.get("debt_current") is not None:
        return v["debt_current"], "只有流动债务"
    if v.get("st_borrowings") is not None:
        return stb, "只有短期借款"
    return 0.0, "未报告负债，按0"


def _fresh(f: Fact | None, as_of: dt.date, max_days: int = 200) -> bool:
    return f is not None and f.val > 0 and (as_of - f.end).days <= max_days


def _latest_fact(facts: list[Fact], prefer_quarter: bool = False) -> Fact | None:
    if not facts:
        return None
    if prefer_quarter:
        return max(facts, key=lambda f: (f.end, -(f.days if f.start else 0)))
    return max(facts, key=lambda f: (f.end, f.filed))


def _agree(a: dict, b: dict) -> bool:
    overlap = set(a) & set(b)
    if not overlap:
        return False
    return all(abs(a[k].val - b[k].val) <= 0.005 * max(abs(a[k].val), 1.0) for k in overlap)


def best_ttm(gaap: dict, tags: list[str], mode: str, as_of: dt.date | None) -> TTM | None:
    """最近12个月。

    1) 每个标签单独算（同一个12个月里不混用标签），取期末最新的；期末一样取优先级高的。
    2) 单个标签都算不到最新一期（常见原因：公司今年换了标签，去年的数只在旧标签下）：
       把在重叠期间数值完全一致的标签接起来再算（口径一致，记"一致"）。
    3) 还不行：按优先级直接接起来算，记"混用"，由调用方标出来。
    """
    per = [(tag, choose(parse_tag(gaap, tag, "USD"), mode, as_of)) for tag in tags]
    per = [(t, p) for t, p in per if p]
    if not per:
        return None
    best: TTM | None = None
    for _, p in per:
        t = latest_ttm(p)
        if t is not None and (best is None or t.end > best.end):
            best = t
    latest_end = max(e for _, p in per for (s, e) in p if s is not None) if any(
        s is not None for _, p in per for (s, e) in p) else None
    if latest_end is None or (best is not None and best.end >= latest_end):
        return best
    for i, (_, base) in enumerate(per):
        if not any(e == latest_end for (s, e) in base if s is not None):
            continue
        merged = dict(base)
        for j, (_, other) in enumerate(per):
            if j != i and _agree(merged, other):
                for k, f in other.items():
                    merged.setdefault(k, f)
        t = latest_ttm(merged)
        if t is not None and (best is None or t.end > best.end):
            t.note = "一致" if len({x.tag for x in t.parts}) > 1 else ""
            best = t
        break
    if best is None or best.end < latest_end:
        merged = {}
        for _, p in per:
            for k, f in p.items():
                merged.setdefault(k, f)
        t = latest_ttm(merged)
        if t is not None and (best is None or t.end > best.end):
            t.note = "混用" if len({x.tag for x in t.parts}) > 1 else ""
            best = t
    return best


def ttm_series_tags(gaap: dict, tags: list[str], mode: str, as_of: dt.date | None,
                    since: dt.date | None = None) -> list[TTM]:
    """历史上每个期末的最近12个月：每个期末按优先级用第一个算得出来的标签（标签换过名也能接上）。"""
    per_tag = [choose(parse_tag(gaap, t, "USD"), mode, as_of) for t in tags]
    ends = sorted({e for p in per_tag for (s, e) in p if s is not None and (since is None or e >= since)})
    out = []
    for e in ends:
        for p in per_tag:
            t = ttm_at(p, e)
            if t is not None:
                out.append(t)
                break
    return out


def implied_shares(gaap: dict, mode: str, as_of: dt.date | None) -> tuple | None:
    """用 净利润 ÷ 每股收益 倒推股数（不受股数标签口径错误、多类股票的影响）。取最近一个能算的期间，优先单季。"""
    ni = choose(parse_tag(gaap, "NetIncomeLoss", "USD"), mode, as_of)
    best = None
    for eps_tag in ("EarningsPerShareDiluted", "EarningsPerShareBasic"):
        eps = choose(parse_tag(gaap, eps_tag, "USD/shares"), mode, as_of)
        for key, e in eps.items():
            n = ni.get(key)
            if n is None or e.start is None or abs(e.val) < 0.10 or n.val == 0 or (n.val > 0) != (e.val > 0):
                continue
            rank = (e.end, -e.days)
            if best is None or rank > best[0]:
                best = (rank, n.val / e.val, e.end, max(e.filed, n.filed))
        if best is not None:
            break
    return (best[1], best[2], best[3]) if best else None


def _split_ref(f: Fact, label: str) -> dt.date:
    """这个股数是哪一天的口径：之后发生的拆股要补乘上去。

    封面流通股数是封面日期那天的实际股数；其它（加权股数、资产负债表股数）在财报发出前如果已拆股，
    公司会按拆股后口径重报，所以按申报日算。
    """
    return f.end if label == "封面流通股数" else max(f.end, f.filed)


def pick_shares(cover: Fact | None, bs_shares: Fact | None, diluted: Fact | None, basic: Fact | None,
                implied: tuple | None, as_of: dt.date, flags: list[str]):
    """选股数。优先封面流通股数；有"净利润÷每股收益"倒推值时，用它核对口径（差超过25%的不用）。

    返回 (股数, 来源, 股数日期, 拆股参照日)。
    """
    cands = [(f, label) for f, label in ((cover, "封面流通股数"), (bs_shares, "资产负债表流通股数"),
                                         (diluted, "稀释加权股数"), (basic, "基本加权股数")) if _fresh(f, as_of)]
    if implied is not None and implied[1] is not None and (as_of - implied[1]).days <= 200 and implied[0] > 0:
        ref = implied[0]
        for f, label in cands:
            if 0.75 <= f.val / ref <= 1.25:
                return f.val, label, f.end, _split_ref(f, label)
        if cands:
            flags.append("股数标签跟净利润÷每股收益对不上，改用倒推股数")
        return ref, "净利润÷每股收益倒推", implied[1], (implied[2] if len(implied) > 2 and implied[2] else implied[1])
    if cands:
        f, label = cands[0]
        if diluted is not None and _fresh(diluted, as_of) and label != "稀释加权股数":
            ratio = f.val / diluted.val
            if not (0.85 <= ratio <= 1.15):
                flags.append(f"{label}与稀释股数相差{ratio:.2f}倍，股数口径可疑")
        return f.val, label, f.end, _split_ref(f, label)
    return None, None, None, None


def merge_companyfacts(primary: dict, others: list[dict]) -> dict:
    """公司换了申报主体（例如迁册成立新控股公司）：把前身主体的历史财报接上。同一期间以后来的申报为准。"""
    if not others:
        return primary
    out = {"entityName": primary.get("entityName", ""), "facts": {}}
    for src in [primary] + others:
        for taxo, tags in (src or {}).get("facts", {}).items():
            t_out = out["facts"].setdefault(taxo, {})
            for tag, node in tags.items():
                n_out = t_out.setdefault(tag, {"units": {}})
                for unit, items in node.get("units", {}).items():
                    n_out["units"].setdefault(unit, []).extend(items)
    return out


GAP_PATTERNS = {
    "revenue": r"Revenue|Sales",
    "net_income": r"NetIncome|ProfitLoss",
    "cfo": r"NetCashProvidedBy.*Operating",
    "capex": r"^Payments(To|For).*(Property|Plant|Equipment|Capital|Productive|Software|Construction|Facilit)",
    "sbc": r"ShareBased|StockBased|StockCompensation|StockOption|RestrictedStock",
    "debt": r"^(?!.*(AvailableForSale|Securities|Investment|Receivable|Proceeds|Repayments|Payments|Maturities|Gain|Loss|Amortization|Interest)).*(Debt|NotesPayable|SeniorNotes|Borrowing|LoansPayable|LineOfCredit)",
}


def tag_gaps(cf: dict, fields: list[str], as_of: dt.date) -> dict[str, list[str]]:
    """缺数据的字段：列出这家公司近一年真的在用、名字像这个字段的标签，用来补充候选标签。"""
    import re

    gaap = (cf or {}).get("facts", {}).get("us-gaap", {})
    recent = as_of - dt.timedelta(days=400)
    out: dict[str, list[str]] = {}
    for field_name in fields:
        rx = re.compile(GAP_PATTERNS[field_name])
        hits = []
        for tag, node in gaap.items():
            if not rx.search(tag):
                continue
            items = node.get("units", {}).get("USD", [])
            if any(it.get("form") in FORMS and it.get("filed", "") >= recent.isoformat() for it in items):
                hits.append(tag)
        out[field_name] = sorted(hits)[:15]
    return out


def recent_facts_text(cf: dict, tags: list[str], n: int = 6) -> str:
    """调试用：某个字段最近几条原始记录（期间、表格、申报日）。"""
    gaap = (cf or {}).get("facts", {}).get("us-gaap", {})
    rows = []
    for tag in tags:
        for f in parse_tag(gaap, tag, "USD"):
            rows.append(f)
    rows.sort(key=lambda f: (f.end, f.filed), reverse=True)
    return "；".join(f"{f.tag} {f.start}~{f.end} {f.form} {f.filed}" for f in rows[:n])


def extract_company(cf: dict, as_of: dt.date, mode: str = "latest",
                    extra_tags: dict[str, list[str]] | None = None) -> tuple[dict, dict]:
    """返回 (一行记录, 核对明细)。记录里的金额单位都是美元，股数是股。"""
    facts = (cf or {}).get("facts", {})
    gaap = facts.get("us-gaap", {})
    dei = facts.get("dei", {})
    pit_as_of = as_of if mode == "pit" else None
    rec: dict = {"entity_name": (cf or {}).get("entityName", "")}
    detail: dict = {}
    flags: list[str] = []

    # 期间型：每个字段单独找最新的12个月
    extra_tags = extra_tags or {}
    ttms: dict[str, TTM | None] = {name: best_ttm(gaap, tags + extra_tags.get(name, []), mode, pit_as_of)
                                   for name, tags in FLOW_TAGS.items()}
    anchor_candidates = [t.end for k in ("net_income", "revenue") if (t := ttms.get(k)) is not None]
    period_end = max(anchor_candidates) if anchor_candidates else None
    rec["period_end"] = period_end.isoformat() if period_end else None

    sbc_old = None
    for name in ALIGNED_FLOWS:
        t = ttms.get(name)
        if name == "sbc" and t is not None and period_end is not None and 0 < (period_end - t.end).days <= SBC_OLD_MAX_DAYS:
            sbc_old = t
        if t is not None and period_end is not None and t.end != period_end:
            # 只有旧期间的数据：不拿来冒充最新一期
            if name in FIELD_CN and name != "op_income":
                flags.append(f"{FIELD_CN[name]}只到{t.end.isoformat()}，不用旧数据")
            t = None
            ttms[name] = None
        rec[f"{name}_ttm"] = t.value if t is not None else None
        if t is not None and t.note == "混用" and name in FIELD_CN:
            flags.append(f"{FIELD_CN[name]}由几个口径可能不同的标签接起来算（{'、'.join(sorted({x.tag for x in t.parts}))}）")
        if t is not None:
            detail[name] = {"value": t.value, "end": t.end.isoformat(), "method": t.method + (f"（{t.note}）" if t.note else ""),
                            "tags": sorted({p.tag for p in t.parts}),
                            "filed": t.available.isoformat(), "accn": t.parts[0].accn}

    # 分拆、终止经营：去年同期被改过，12个月合计就混了两种口径
    small = 0.05 * (rec.get("revenue_ttm") or 0.0)       # 利润接近0时，改一点点就是几倍，用收入的5%垫底
    changed = {k: restated_share(gaap, ttms.get(k), small) for k in RESTATED_CN}
    if rec.get("op_income_ttm") is not None:
        changed.pop("pretax_income")
    changed = {k: x for k, x in changed.items() if x is not None}
    rec["_restated"] = changed
    rec["restated_share"] = changed.get("revenue")
    big = {k: x for k, x in changed.items() if abs(x) >= RESTATED_NOTE}
    if big:
        flags.append("去年同期的数被改过（" + "，".join(f"{RESTATED_CN[k]}影响{100 * x:+.0f}%" for k, x in big.items())
                     + "），多半是分拆、出售或重新归类，12个月合计混了两种口径")

    # 经营利润：没有报告值时，用税前利润+利息支出推算，并标出来
    rec["op_income_method"] = "报告值" if rec.get("op_income_ttm") is not None else None
    if rec.get("op_income_ttm") is None and rec.get("pretax_income_ttm") is not None:
        rec["op_income_ttm"] = rec["pretax_income_ttm"] + (rec.get("interest_ttm") or 0.0)
        rec["op_income_method"] = "税前利润+利息（推算）"

    # 自由现金流 = 经营现金流 − 资本开支 − 股权激励
    if rec.get("sbc_ttm") is None and sbc_old is not None and sbc_old.value > 0:
        # 很多公司季报里不单独披露股权激励，只在年报里有：用最近一个12个月的数并写明日期，比按0准
        rec["sbc_ttm"] = sbc_old.value
        flags.append(f"股权激励用的是截至{sbc_old.end.isoformat()}的12个月数（最新一期没单独披露）")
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

    # 历史深度：收入（没有就用净利润）的12个月数据能往回算多少年
    since = as_of - dt.timedelta(days=int(365.25 * 11))
    series = ttm_series_tags(gaap, FLOW_TAGS["revenue"], mode, pit_as_of, since) or \
        ttm_series_tags(gaap, FLOW_TAGS["net_income"], mode, pit_as_of, since)
    rec["history_years"] = round((series[-1].end - series[0].end).days / 365.25, 1) if series else 0.0
    rec["history_points"] = len(series)

    # 时点型：都取最新一期资产负债表那一天的值
    inst_periods = {name: instant_periods(gaap, tags, "USD", mode, pit_as_of) for name, tags in INSTANT_TAGS.items()}
    bs_dates = sorted(inst_periods["total_assets"], reverse=True)
    bs_date = bs_dates[0] if bs_dates else None
    rec["balance_sheet_date"] = bs_date.isoformat() if bs_date else None
    inst: dict[str, Fact | None] = {name: (instant_at(p, bs_date) if bs_date else None)
                                    for name, p in inst_periods.items()}
    for name in ("total_assets", "cash", "st_investments", "equity", "goodwill", "intangibles"):
        f = inst.get(name)
        rec[name] = f.val if f is not None else None
        if f is not None:
            detail[name] = {"value": f.val, "end": f.end.isoformat(), "tags": [f.tag],
                            "filed": f.filed.isoformat(), "accn": f.accn}
    if bs_date is not None:
        parts = {k: inst.get(k) for k in DEBT_PARTS}
        debt, method = compute_debt(parts)
        used_old = None
        old_parts: dict = {}
        if method == "未报告负债，按0":
            # 最新一期的负债只在带维度的附注里（取不到）：退一步用一年内最近一期报的数，并标出日期
            old_parts = {}
            for k in DEBT_PARTS:
                cands = [f for e, f in inst_periods[k].items() if 0 <= (bs_date - e).days <= 400]
                old_parts[k] = max(cands, key=lambda f: f.end) if cands else None
            if any(old_parts.values()):
                debt, method = compute_debt(old_parts)
                used_old = max(f.end for f in old_parts.values() if f is not None)
                method += f"（用{used_old.isoformat()}的数）"
                flags.append(f"有息负债用的是{used_old.isoformat()}的数")
            else:
                flags.append("有息负债未取到（按0）")
        # 加上融资租赁负债（用的负债标签本身已经含租赁的就不加，避免重复）
        used_tags = {f.tag for f in (old_parts if used_old else parts).values() if f is not None} if (
            used_old or any(parts.values())) else set()
        if not any("CapitalLease" in t for t in used_tags):
            ref_date = used_old or bs_date

            def near(k):
                f = instant_at(inst_periods[k], ref_date)
                return f
            fl_total = near("fin_lease_total")
            fl = fl_total.val if fl_total is not None else None
            if fl is None:
                n, c = near("fin_lease_noncurrent"), near("fin_lease_current")
                if n is not None or c is not None:
                    fl = (n.val if n is not None else 0.0) + (c.val if c is not None else 0.0)
            if fl:
                debt += fl
                method += "+融资租赁"
                rec["finance_lease"] = fl
        rec["debt"], rec["debt_method"] = debt, method
        detail["debt"] = {"value": debt, "end": (used_old or bs_date).isoformat(), "method": method}
        # 经营租赁负债（备查，不进企业价值）：最新一期没有就用一年内最近一期
        ol = None
        for k in ("op_lease_total",):
            f = instant_at(inst_periods[k], bs_date) or max(
                (x for e, x in inst_periods[k].items() if 0 <= (bs_date - e).days <= 400), key=lambda x: x.end, default=None)
            if f is not None:
                ol = f.val
        if ol is None:
            parts_ol = [instant_at(inst_periods[k], bs_date) for k in ("op_lease_noncurrent", "op_lease_current")]
            if any(parts_ol):
                ol = sum(p.val for p in parts_ol if p is not None)
        rec["operating_lease"] = ol
    else:
        rec["debt"], rec["debt_method"] = None, None
    if bs_date is not None and period_end is not None and abs((bs_date - period_end).days) > 5:
        flags.append(f"资产负债表日{bs_date.isoformat()}与利润表期末{period_end.isoformat()}不一致")

    # 股数
    def latest(taxo, tag, prefer_quarter=False):
        return _latest_fact(list(choose(parse_tag(taxo, tag, "shares"), mode, pit_as_of).values()), prefer_quarter)

    diluted = latest(gaap, "WeightedAverageNumberOfDilutedSharesOutstanding", True)
    basic = latest(gaap, "WeightedAverageNumberOfSharesOutstandingBasic", True)
    cover = latest(dei, "EntityCommonStockSharesOutstanding")
    bs_shares = latest(gaap, "CommonStockSharesOutstanding")
    imp = implied_shares(gaap, mode, pit_as_of)
    shares, source, shares_date, split_ref = pick_shares(cover, bs_shares, diluted, basic, imp, as_of, flags)
    rec["shares_split_ref"] = split_ref.isoformat() if split_ref else None
    rec["shares"], rec["shares_source"] = shares, source
    rec["shares_date"] = shares_date.isoformat() if shares_date else None
    rec["diluted_shares"] = diluted.val if diluted is not None else None
    rec["implied_shares"] = imp[0] if imp else None

    rec["eps_check"] = eps_consistency(gaap, mode, pit_as_of)
    rec["flags"] = flags
    return rec, detail


def eps_consistency(gaap: dict, mode: str = "latest", as_of: dt.date | None = None) -> float | None:
    """最近一个财年：|净利润÷稀释股数 − 报告的稀释每股收益| ÷ |报告值|。只做记录，算不了返回 None。"""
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

"""美股价值投资系统：全局设置。

这里只放常量；改动这些数字会改变结果，改之前要在设计说明书里记一笔。
"""
from __future__ import annotations

# 标普500成分股表：GitHub 上公开整理的版本（含 SEC 公司编号 CIK 和 GICS 细分行业），美股监控也在用。
SP500_LIST_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
MIN_UNIVERSE_ROWS = 490  # 少于这个数，说明名单下载不完整，整次运行判为失败

# SEC 官方接口（免费、不需要密钥；要求请求里带联系方式，每秒不超过10次）
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
SEC_MAX_PER_SECOND = 8  # 留余量，低于 SEC 规定的 10 次/秒
SEC_WORKERS = 4

# 股价：Yahoo 日线（美股监控已在用）。取 11 年，够做"跟自己过去10年比"。
PRICE_PERIOD = "11y"

# 公司层面算市值时用哪只股票的价格。
# 伯克希尔的股数按 A 股当量报告，所以市值要用 A 股价格；B 股照样在名单里。
PRICE_TICKER_OVERRIDE = {"BRK-B": "BRK-A"}
# 观察表里的价位要换回名单上那只股票：1股 BRK-A = 1500股 BRK-B
PRICE_UNIT = {"BRK-B": 1500.0}

# 换了申报主体的公司：新主体（成分股表里的 CIK）→ 前身主体。历史财报从前身接上。
# ExxonMobil：2026-07-01 迁册到得州，ExxonMobil Holdings Corporation 成为 Exxon Mobil Corporation 的继任申报主体（见其 2026-07-01 的 8-K）。
PREDECESSOR_CIKS = {2115436: [34088]}

# 10年期美债利率：财政部官网（官方、免费）；取不到再用 FRED（需要密钥）或 Yahoo ^TNX。
TREASURY_CSV_URL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)
RATE_START_YEAR = 2015

# 数据检查的标准
STALE_FILING_DAYS = 135      # 最近一份 10-K/10-Q 距今超过这么多天，算"过期"
DEI_SHARES_MAX_AGE_DAYS = 200
SHARES_RATIO_RANGE = (0.85, 1.15)  # 封面股数 ÷ 稀释股数，超出这个范围说明股数口径可疑
EPS_TOLERANCE = 0.15         # 净利润÷股数 跟报告的每股收益差超过 15%，说明股数口径可疑
PE_MIN = 1.0                 # 市盈率低于1倍，几乎一定是市值或股数算错了（高市盈率可能是真的，不报）
DEBT_RATE_MAX = 0.15         # 利息支出÷有息负债超过15%，说明负债没取全
COMPLETENESS_PASS = 0.98     # 第一期过关：每周至少 98% 的成分股数据完整

# 抽查名单：覆盖普通公司、金融、伯克希尔、REIT、公用事业、周期股
# 个别公司用的标签跟大多数公司不一样：只给这几家加备用标签（逐家看过它们最近一份申报后才加，2026-12-13）。
# 不给所有公司统一加，是因为"Other"这类标签在有的公司是主要的资本开支，在有的公司只是很小的一行。
EXTRA_TAGS: dict[str, dict[str, list[str]]] = {
    "ADP": {"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment"]},
    "LLY": {"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment"]},
    "WEC": {"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment"]},   # 年报用这个，季报用常规标签
    "LNT": {"capex": ["PaymentsToAcquireOtherPropertyPlantAndEquipment"]},   # 同上
    "VZ": {"capex": ["PaymentsToAcquireOtherProductiveAssets"]},
    "INCY": {"capex": ["PaymentsToAcquireOtherProductiveAssets"]},
    "BAX": {"capex": ["PaymentsToAcquireOtherProductiveAssets"]},            # 季报用这个，年报用常规标签
    "RL": {"capex": ["PaymentsToAcquireMachineryAndEquipment"]},             # 年报用这个，季报用常规标签
    "ED": {"capex": ["PaymentsForConstructionInProcess"]},
    "VEEV": {"capex": ["PaymentsForSoftware"]},                               # 只有这一行（2026-12-22 核对）
    "SO": {"sbc": ["StockOptionPlanExpense"]},                                # 这家用它报全部股权激励
    "TDY": {"sbc": ["StockOptionPlanExpense"]},                               # 同上；年报只用这个标签
    "FE": {"sbc": ["SharebasedCompensationArrangementBySharebasedPaymentAwardCompensationCost1"]},   # 只在年报附注里
    "NVR": {"pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"]},   # 只在美国经营
    "PHM": {"pretax_income": ["IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic"]},   # 只在美国经营
}

# 资本开支、股权激励不用标准标签（或分成几行报）的公司：逐家看过最近一份年报和两份季报原文后才加（2026-12-22）。
# 每个字段是几行相加；每行可以写几个备选名字，按顺序用第一个有数的。名字带 [维度=成员] 的是带维度的数字。
CUSTOM_FLOW_TAGS: dict[str, dict[str, list[list[str]]]] = {
    # 资本开支
    "CI": {"capex": [["PaymentsForProceedsFromPropertyPlantAndEquipment"]]},          # 购买固定资产净额（扣了出售所得）
    "CMS": {"capex": [["PaymentsToAcquirePropertyPlantAndEquipment",                   # 季报不带维度
                       "PaymentsToAcquirePropertyPlantAndEquipment[PropertyPlantAndEquipmentByTypeAxis=OngoingCapitalExpendituresMember]"]]},
    "COP": {"capex": [["PaymentToAcquireProductiveAssetsAndInvestments"]]},           # 资本开支和投资（含少量投资）
    "D": {"capex": [["PaymentsToAcquirePropertyPlantAndEquipmentIncludingNuclearFuel"]]},
    "DAL": {"capex": [["PaymentsForFlightEquipment"], ["PaymentsToAcquireOtherProductiveAssets"]]},   # 飞机 + 地面设备
    "DTE": {"capex": [["PlantAndEquipmentExpendituresUtility"], ["PlantAndEquipmentExpendituresNonUtility"]],
            "sbc": [["AllocatedShareBasedCompensationExpenseEquityAndLiability"]]},   # 只在年报附注里
    "FCX": {"capex": [["PaymentsToAcquireProductiveAssets",
                       "SegmentExpenditureAdditionToLongLivedAssets"]]},               # 2026年季报只按矿区报，分部报告总数等于各矿区之和
    "NEE": {"capex": [["CapitalExpendituresOfFPL"], ["CapitalExpendituresIndependentPowerInvestmentsAndNuclearFuelPurchases"]]},
    "PSX": {"capex": [["CapitalExpendituresAndInvestments"]]},
    "ROP": {"capex": [["PaymentsToAcquireOtherProductiveAssets"], ["PaymentsToDevelopSoftware"]]},   # 设备 + 软件开发
    "TKO": {"capex": [["PaymentsToAcquirePropertyPlantAndEquipmentAndOther"]]},
    "TPL": {"capex": [["PaymentsToAcquireEquipmentAndOtherAcquisitionOfRealEstate"]]},
    "TWLO": {"capex": [["PaymentsToAcquireOtherProductiveAssets"], ["PaymentsToDevelopSoftware"]]},  # 设备 + 软件开发
    "URI": {"capex": [["PaymentsToAcquirePropertySubjectToOrAvailableForOperatingLease"],             # 租赁设备
                      ["PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets"]]},            # 自用设备
    "VLO": {"capex": [["SegmentExpenditureAdditionToLongLivedAssets"]]},              # 含检修和催化剂支出、合并的特殊目的实体
    # 股权激励
    "BE": {"sbc": [["SharebasedCompensationAndIssuanceOfStockAndWarrantsForServicesOrClaims"]]},
    "CVX": {"sbc": [["StockOptionPlanExpense"],
                    ["CompensationExpenseForStockAppreciationRightsRestrictedStockPerformanceUnitsAndRestrictedStockUnits"]]},
    "EME": {"sbc": [["Noncashsharebasedcompensationexpense", "Noncashsharebasedcompensation"]]},   # 季报和年报名字不一样
    "XOM": {"sbc": [["AmortizationOfStockBasedAwards"]]},
}

# 有息负债不用标准标签、或只在带维度的数字里报的公司（2026-12-27 逐家看过最近一份季报原文）：
# 左边是标准标签，右边是这家公司实际用的名字；把后者的数放到前者名下，其余计算不变。
CUSTOM_DEBT_TAGS: dict[str, dict[str, list[str]]] = {
    "ORCL": {"LongTermDebtNoncurrent": ["LongTermNotesAndLoans"], "LongTermDebtCurrent": ["NotesPayableCurrent"]},
    "TMUS": {"LongTermDebtNoncurrent": ["LongTermDebtNoncurrent[RelatedPartyTransactionsByRelatedPartyAxis=NonrelatedPartyMember]"]},
    "NVR": {"SeniorNotes": ["SeniorNotes[StatementBusinessSegmentsAxis=HomeBuildingSegmentMember]"]},
}

# 逐家查过、财报里确实没有单独列出的（2026-12-22）：按0算，并标出来；估值字段齐全率里不算缺。
# 资本开支：现金流量表里没有单独一行，只有很小的"其他投资活动"。
# 股权激励：没有单独披露费用金额（有的只有"发给员工的股票价值"或"员工福利和股权激励"合计，都不是这个数，不拿来凑）。
NOT_DISCLOSED: dict[str, list[str]] = {
    "capex": ["ABNB", "APP"],
    "sbc": ["CMS", "CNP", "ETN", "ETR", "EXC", "HAL", "IP", "KMI", "MO", "PM", "VZ"],
}

SPOT_CHECK = ["AAPL", "MSFT", "NVDA", "JPM", "XOM", "KO", "BRK-B", "O", "NEE", "CAT"]

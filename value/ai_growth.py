"""AI成长名单（2026-12-27 定，设计说明书第5节）：AI 相关公司的单独标准，跟普通候选分开列，不混排。

普通标准问的是"便不便宜"，这里问的是"股价要求的增长，这家公司做不做得到"。

1. 增长是真的：最近一年、过去3年平均，收入增长都不低于15%。
2. 股价要求的增长：用企业价值倒推未来10年每年要增长多少。利润 = 最近3年平均经营利润率 × 最近12个月收入，扣税；
   扩产的资本开支不扣（只当作跟折旧相等），所以比普通标准宽。
3. 一档：要求的增长 ≤（自己的增速 + 2.5%）÷ 2，最高15%。增长会逐年放慢，从现在的速度降到长期的2.5%，10年平均大约就是一半。
   二档：要求的增长 ≤ 自己的增速，最高20%。自己的增速 = 最近一年和3年平均里较低的那个。
4. 比自己历史便宜多少只显示，不当门槛。
5. 2面及以上红旗、2面及以上无法判断、"AI周期可能见顶"亮了，都出局。存储芯片不用这套：利润最高的时候往往就是要见顶的时候。
"""
from __future__ import annotations

from . import industry as ind
from . import redflags as rf
from .valuation import PERPETUAL, TAX, dcf_value, implied_growth

MIN_GROWTH = 0.15
CAP_1, CAP_2 = 0.15, 0.20
TIER1, TIER2 = "一档", "二档"


def own_growth(rows: list[dict], end: str) -> tuple[float | None, float | None]:
    """(最近一年收入增长, 过去3年平均每年增长)。"""
    v = [rf._n((rf.at(rows, end, q) or {}).get("revenue_ttm")) for q in (0, 4, 12)]
    yoy = v[0] / v[1] - 1 if v[0] and v[1] and v[0] > 0 and v[1] > 0 else None
    cagr = (v[0] / v[2]) ** (1 / 3) - 1 if v[0] and v[2] and v[0] > 0 and v[2] > 0 else None
    return yoy, cagr


def after_tax_profit(rows: list[dict], end: str) -> float | None:
    """最近3年平均经营利润率 × 最近12个月收入 × (1 − 税率)。"""
    now = rf._n((rf.at(rows, end, 0) or {}).get("revenue_ttm"))
    m = []
    for q in (0, 4, 8):
        r = rf.at(rows, end, q) or {}
        rev, op = rf._n(r.get("revenue_ttm")), rf._n(r.get("op_income_ttm"))
        if rev and rev > 0 and op is not None:
            m.append(op / rev)
    return sum(m) / len(m) * now * (1 - TAX) if m and now else None


def assess(r: dict) -> dict:
    """r 是 value_company 的结果，已经加上红旗。返回 AI 名单要用的字段；不达标的写明原因。"""
    out = {"ai_tier": "", "ai_reason": "", "ai_required": None, "ai_yoy": None, "ai_cagr": None, "ai_own": None, "ai_drop": None}
    if r["ticker"] in ind.MEMORY:
        return {**out, "ai_reason": "存储芯片，不用AI标准"}
    if r["status"] != "可估":
        return {**out, "ai_reason": r.get("reason") or r["status"]}
    if r["method"] != ind.GENERAL:
        return {**out, "ai_reason": "数据中心地产，按普通标准看"}
    rows, end = r.get("_rows") or [], r["period_end"]
    yoy, cagr = own_growth(rows, end)
    out.update(ai_yoy=yoy, ai_cagr=cagr)
    if yoy is None or cagr is None:
        return {**out, "ai_reason": "收入历史不到3年"}
    own = out["ai_own"] = min(yoy, cagr)
    profit = after_tax_profit(rows, end)
    out["ai_required"] = g = implied_growth(r.get("_ev"), profit, r["discount_rate"])
    if own < MIN_GROWTH:
        return {**out, "ai_reason": "增长不到15%，按普通标准看"}
    if g is None:
        return {**out, "ai_reason": "3年平均没有盈利，倒推不出来"}
    cap1, cap2 = min((own + PERPETUAL) / 2, CAP_1), min(own, CAP_2)
    # 股价再跌多少能进二档（财务数字不变）
    room = dcf_value(profit, cap2, r["discount_rate"]) - (r["_ev"] - r["_mcap"])
    out["ai_drop"] = max(0.0, 1 - room / r["_mcap"])
    if "AI周期可能见顶" in r["flags_lit"]:
        return {**out, "ai_reason": "AI周期可能见顶"}
    if len(r["flags_lit"]) > rf.MAX_FLAGS:
        return {**out, "ai_reason": f"{len(r['flags_lit'])}面红旗：" + "、".join(r["flags_lit"])}
    if len(r["flags_unknown"]) > rf.MAX_UNKNOWN:
        return {**out, "ai_reason": "红旗无法判断：" + "、".join(r["flags_unknown"])}
    if g <= cap1:
        return {**out, "ai_tier": TIER1}
    if g <= cap2:
        return {**out, "ai_tier": TIER2}
    return {**out, "ai_reason": "股价要求的增长太高"}


def picked(results: list[dict]) -> list[dict]:
    """名单：一档在前，二档在后；同一档里，要求的增长离自己的增速越远越靠前。"""
    out = [r for r in results if r.get("ai_tier")]
    return sorted(out, key=lambda r: (r["ai_tier"] != TIER1, r["ai_required"] - r["ai_own"], r["ticker"]))

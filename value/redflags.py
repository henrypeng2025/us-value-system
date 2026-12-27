"""红旗（设计说明书第6、7节）。

每面红旗四种状态：亮、不亮、无法判断（数据不够，不当作没有红旗）、不适用（这个行业不用这一条）。
每面都附一句说明，名单上直接显示。

判断"单季同比下降"用最近12个月的数：这一季末的12个月合计比上一季末少，就等于这一季比去年同期少。
"""
from __future__ import annotations

import datetime as dt

from . import industry as ind
from .valuation import TAX

LIT, OK, UNKNOWN, NA = "亮", "不亮", "无法判断", "不适用"

MARGIN_HIGH_PCTL = 80.0        # 周期高位：利润率高于自己10年里80%的时间
DILUTION_MAX = 0.02            # 3年里股数平均每年净增加超过2%
# 负债标准：（净负债 ÷ 息税折旧摊销前利润 的上限，利息覆盖倍数的下限）
DEBT_LIMITS = {ind.GENERAL: (3.5, 3.0), ind.UTILITY: (6.0, 2.0), ind.REIT: (7.0, 2.5)}
PROVISION_JUMP = 1.5           # 银行：贷款损失准备比一年前多50%以上
SAFE_COVER = 10.0              # 利息覆盖到10倍以上，不用再看负债倍数
MAX_FLAGS = 1                  # 2面及以上进"疑似价值陷阱"
MAX_UNKNOWN = 1                # 2面及以上无法判断，按数据不完整处理

ORDER = ["收入下滑", "利润下行", "周期下行", "资本回报走低", "负债压力", "持续稀释", "现金质量差", "周期高位", "AI周期可能见顶",
         "分红覆盖不足", "贷款损失准备上升", "会计异常"]


def _n(x) -> float | None:
    return float(x) if x is not None and x == x else None


def at(rows: list[dict], end: str, quarters: int) -> dict | None:
    """往回数 quarters 个季度的那一行（按日期找，前后差不超过25天），缺了就返回 None。"""
    want = dt.date.fromisoformat(end) - dt.timedelta(days=round(91.31 * quarters))
    best = min(rows, key=lambda r: abs((dt.date.fromisoformat(r["end"]) - want).days), default=None)
    if best is None or abs((dt.date.fromisoformat(best["end"]) - want).days) > 25:
        return None
    return best


def _pct(x: float) -> str:
    return f"{100 * x:+.1f}%"


def _revenue(rows, end, method) -> tuple[str, str]:
    now, y1, y3 = (at(rows, end, q) for q in (0, 4, 12))
    v = [_n((r or {}).get("revenue_ttm")) for r in (now, y1, y3)]
    if None in v or min(v) <= 0:
        return (NA, "") if method in (ind.BANK, ind.INSURANCE) else (UNKNOWN, "收入历史不够")
    yoy, cagr = v[0] / v[1] - 1, (v[0] / v[2]) ** (1 / 3) - 1
    return (LIT if yoy < 0 and cagr < 0 else OK), f"同比{_pct(yoy)}，3年年均{_pct(cagr)}"


def _profit(rows, end, method) -> tuple[str, str]:
    key, cn = {ind.BANK: ("net_income_ttm", "净利润"), ind.INSURANCE: ("net_income_ttm", "净利润"), ind.BROKER: ("net_income_ttm", "净利润"),
               ind.REIT: ("ffo", "经营现金流")}.get(method, ("op_income_ttm", "经营利润"))
    got = [at(rows, end, q) for q in (0, 1, 2, 4)]
    v = [_n((r or {}).get(key)) for r in got]
    if None in v[:3]:
        return UNKNOWN, f"{cn}历史不够"
    if key == "op_income_ttm" and len({bool(r.get("op_income_estimated")) for r in got[:3]}) > 1:
        return UNKNOWN, "经营利润的口径中间换过"
    lit = v[0] < v[1] < v[2]
    note = f"最近12个月{cn}同比{_pct(v[0] / v[3] - 1)}" if v[3] and v[3] > 0 else ""
    return (LIT if lit else OK), (f"连续2个季度{cn}低于去年同期" + (f"；{note}" if note else "")) if lit else note


def _return_at(r: dict | None, method: str, no_debt: bool = False) -> float | None:
    if r is None:
        return None
    eq, debt = _n(r.get("equity")), _n(r.get("debt"))
    if debt is None and no_debt:
        debt = 0.0
    if method == ind.BANK:
        base, top = _n(r.get("tbv")), _n(r.get("net_income_ttm"))
    elif method in (ind.INSURANCE, ind.BROKER, ind.CAPTIVE):
        base, top = eq, _n(r.get("net_income_ttm"))
    elif method == ind.REIT:
        ffo = _n(r.get("ffo"))
        base = eq + debt if eq is not None and debt is not None else None
        top = ffo + (_n(r.get("interest_ttm")) or _n(r.get("interest_paid_ttm")) or 0.0) if ffo is not None else None
    else:
        cash = _n(r.get("cash"))
        base = eq + debt - cash - (_n(r.get("st_investments")) or 0.0) if None not in (eq, debt, cash) else None
        op = _n(r.get("op_income_ttm"))
        top = op * (1 - TAX) if op is not None else None
    if base is None or top is None:
        return None
    return top / base if base > 0 else float("inf")


def _returns(rows, end, method, hurdle, no_debt) -> tuple[str, str]:
    v = [_return_at(at(rows, end, q), method, no_debt) for q in (0, 4, 8, 12)]
    if v[0] == float("inf"):
        return OK, "投入资本是负的（长期回购），不算低回报"
    if v[0] is not None and hurdle is not None and v[0] >= hurdle:
        return OK, f"回报率{100 * v[0]:.1f}%，不低于折现率"
    if None in v or hurdle is None:
        return UNKNOWN, "资本回报历史不够"
    lit = v[0] < v[1] < v[2] < v[3] and v[0] < hurdle
    old = "、".join("—" if x == float("inf") else f"{100 * x:.1f}%" for x in reversed(v))
    return (LIT if lit else OK), f"近4年{old}，折现率{100 * hurdle:.1f}%"


def _debt(rec, rows, end, method) -> tuple[str, str]:
    if method not in DEBT_LIMITS:
        return NA, ""
    cap, floor = DEBT_LIMITS[method]
    debt, cash, op = _n(rec.get("debt")), _n(rec.get("cash")) or 0.0, _n(rec.get("op_income_ttm"))
    interest, paid = _recent(rec, rows, end, "interest_ttm"), False
    if interest is None:
        interest, paid = _recent({}, rows, end, "interest_paid_ttm"), True
    if method == ind.REIT:                            # REITs：折旧不是真实支出，卖房收益不算；用 经营现金流 + 利息
        cfo = _n(rec.get("cfo_ttm"))
        op = ebitda = cfo + (interest or 0.0) if cfo is not None else None
    else:
        da = _recent(rec, rows, end, "da_ttm")
        ebitda = op + da if op is not None and da is not None else None
    if op is None:
        return UNKNOWN, "经营利润缺失"
    base = op
    cover = base / interest if base is not None and interest and interest > 0 else None
    cover_txt = f"利息覆盖{cover:.{2 if abs(cover - floor) < 0.1 else 1}f}倍" + ("（按实付利息）" if paid else "") if cover is not None else ""
    if cover is not None and cover < floor:
        return LIT, f"{cover_txt}，低于{floor:g}倍"
    if cover is not None and cover >= SAFE_COVER:
        return OK, cover_txt
    if debt is None or rec.get("debt_suspect"):
        return UNKNOWN, "有息负债没取全"
    net = debt - cash - (_n(rec.get("st_investments")) or 0.0)
    if net <= 0:
        return OK, "净现金"
    low = ebitda if ebitda is not None else op        # 折旧缺失时只用经营利润，分母偏小，结果偏严
    lev = net / low if low > 0 else float("inf")
    lev_txt = f"净负债是折旧前利润的{lev:.1f}倍"
    if lev > cap:
        if ebitda is None:
            return UNKNOWN, "折旧摊销缺失，负债倍数算不准"
        return LIT, f"{lev_txt}，超过{cap:g}倍" + (f"；{cover_txt}" if cover_txt else "")
    if cover is None and lev > cap / 2:
        return UNKNOWN, f"{lev_txt}，但利息支出没披露"
    return OK, "；".join(x for x in (lev_txt, cover_txt) if x)


def _recent(rec: dict, rows: list[dict], end: str, key: str) -> float | None:
    """最新一期的数；季报里没披露的，用最近一年内能算出来的12个月数（折旧、利息常常只有年报才有）。"""
    v = _n(rec.get(key))
    if v is not None:
        return v
    for q in range(0, 5):
        v = _n((at(rows, end, q) or {}).get(key))
        if v is not None:
            return v
    return None


def _dilution(rows, end) -> tuple[str, str]:
    a, b = (_n((at(rows, end, q) or {}).get("shares")) for q in (0, 12))
    if not a or not b:
        return UNKNOWN, "股数历史不够"
    g = (a / b) ** (1 / 3) - 1
    if not -0.35 < g < 0.60:
        return UNKNOWN, "股数历史跳变，口径可疑"
    return (LIT if g > DILUTION_MAX else OK), f"股数3年平均每年{_pct(g)}"


def check(rec: dict, val: dict) -> dict[str, tuple[str, str]]:
    """一家公司的全部红旗：名字 → (状态, 说明)。val 是 value_company 的结果。"""
    method, rows, end = val.get("method"), val.get("_rows") or [], val.get("period_end")
    out: dict[str, tuple[str, str]] = {}
    if not method or not rows or not end:
        return {"收入下滑": (UNKNOWN, "没有历史数据"), "利润下行": (UNKNOWN, "没有历史数据")}
    rev, prof = _revenue(rows, end, method), _profit(rows, end, method)
    cyc = val.get("cyclical") == "是"
    if cyc:                                 # 周期行业：两面合并算一面
        lit = [n for n, x in (("收入", rev), ("利润", prof)) if x[0] == LIT]
        state = LIT if lit else UNKNOWN if UNKNOWN in (rev[0], prof[0]) else OK
        out["周期下行"] = (state, "；".join(x[1] for x in (rev, prof) if x[1] and (x[0] == LIT or not lit)))
    else:
        out["收入下滑"], out["利润下行"] = rev, prof
    # 公司一直没报过有息负债（不少轻资产公司就是这样）：历史上缺的负债当作0，不算"数据不够"
    no_debt = str(rec.get("debt_method") or "").startswith("未报告负债") and not rec.get("debt_suspect") or \
        (_n(rec.get("debt")) == 0 and not (_n(rec.get("interest_ttm")) or 0) > 2e7)
    out["资本回报走低"] = _returns(rows, end, method, _n(val.get("discount_rate")), no_debt)
    out["负债压力"] = _debt(rec, rows, end, method)
    out["持续稀释"] = _dilution(rows, end)
    if method in (ind.GENERAL, ind.CAPTIVE):
        q = _n(val.get("cash_quality"))
        out["现金质量差"] = (UNKNOWN, "3年现金流或利润不全") if q is None else \
            (LIT if val.get("cash_flag") else OK, f"3年自由现金流是净利润的{100 * q:.0f}%")
        if q is None and _loss_years(rows, end):
            out["现金质量差"] = (NA, "3年合计亏损，算不了比例")
    if cyc:
        ai = ind.ai_cyclical(val["ticker"], val.get("sub_industry") or "")
        if ai:
            pk = val.get("ai_peak")
            out["AI周期可能见顶"] = (UNKNOWN, "历史不够") if pk is None else \
                (LIT if pk else OK, "收入连续下滑，或存货上升同时收入不再增长；已切回保守算法" if pk else "")
        else:
            m = _n(val.get("margin_pctl"))
            out["周期高位"] = (UNKNOWN, "利润率历史不够") if m is None else \
                (LIT if m > MARGIN_HIGH_PCTL else OK, f"利润率高于自己10年里{m:.0f}%的时间")
    if method == ind.REIT:
        last = at(rows, end, 0) or {}
        div, ffo = _recent({}, rows, end, "dividends_ttm"), _n(last.get("ffo"))
        out["分红覆盖不足"] = (UNKNOWN, "分红数据没取到") if div is None or ffo is None else \
            (LIT if div > ffo else OK, f"分红是经营现金流的{100 * div / ffo:.0f}%" if ffo > 0 else "经营现金流是负的")
    if method == ind.BANK:
        a, b = (_n((at(rows, end, q) or {}).get("provision_ttm")) for q in (0, 4))
        out["贷款损失准备上升"] = (UNKNOWN, "贷款损失准备没取到") if a is None or b is None else \
            (LIT if a > 0 and a > PROVISION_JUMP * max(b, 0.0) else OK, f"同比{_pct(a / b - 1)}" if b > 0 else "一年前是冲回")
    acc = [cn for k, cn in (("nt_filing_12m", "延迟申报"), ("restatement_12m", "宣布旧财报不可靠"), ("auditor_change_12m", "更换审计师")) if rec.get(k)]
    out["会计异常"] = (UNKNOWN, "申报记录没取到") if rec.get("nt_filing_12m") is None else \
        (LIT if acc else OK, rec.get("filing_events") or "最近12个月" + "、".join(acc) if acc else "")
    return {k: out[k] for k in ORDER if k in out}


def _loss_years(rows, end) -> bool:
    v = [_n((at(rows, end, q) or {}).get("net_income_ttm")) for q in (0, 4, 8)]
    return None not in v and sum(v) <= 0


def lit(flags: dict) -> list[str]:
    return [k for k, (s, _) in flags.items() if s == LIT]


def unknown(flags: dict) -> list[str]:
    return [k for k, (s, _) in flags.items() if s == UNKNOWN]


def describe(flags: dict, state: str = LIT) -> str:
    return "；".join(f"{k}（{d}）" if d else k for k, (s, d) in flags.items() if s == state)

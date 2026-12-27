"""五项估值（设计说明书第5、7节）。

输入：每家公司最新一期的数字（record）和每个季度末的历史（rows，见 history.py）。
输出：①跟自己历史比、②跟同行比、③反向DCF、④周期正常化、⑤现金质量，以及两道门槛过没过。

几个口径：
- "便宜度"一律 0 到 100：100 = 比全部历史（或全部同行）都便宜。
- 自由现金流 = 经营现金流 − 资本开支 − 股权激励。
- ③用企业价值倒推时，现金流要用"还没付利息的"（经营现金流已经扣了利息），所以加回税后利息；
  用市值倒推的行业（券商资管、公用事业、REITs、带金融子公司）用付完利息的，折现率相应用含负债的风险系数。
"""
from __future__ import annotations

import datetime as dt
import math

from . import industry as ind
from .baserates import prob_achieved
from .history import DEBT_GAP_MAX, debt_gap

RULE_VERSION = "2.2-未回测"

HISTORY_YEARS = 10
MIN_HISTORY_YEARS = 5.0
MIN_POINTS = 16
GATE1 = 70.0             # ① 比自己过去10年里70%的时间便宜
GATE3 = 0.60             # ③ 同规模公司里至少60%做到过
PERPETUAL = 0.025        # 永续增长率
INFLATION = 0.025
BETA_FLOOR = 0.70        # 行业风险系数下限：公用事业、石油等行业算出来只有0.15到0.3，折现率会低得不合理
TAX = 0.21
MIN_PEERS = 5
AI_ABOVE_QUARTERS = 8    # 利润率连续8个季度高于10年中位数 → 放宽算法
DIO_RISE = 1.20          # 存货周转天数比一年前上升超过20%
STOCK_SIGNAL_GROWTH = 0.10   # 存货信号只在收入也不再增长时算数：最近一季环比下降、同比增长不到10%
CASH_QUALITY_MIN = 0.60
RESTATED_MAX = 0.10      # 去年同期被改动超过12个月合计的10%（分拆、终止经营）：口径混了，等下一份年报再估
ONE_OFF = 1.5            # 最近12个月净利润是前两年平均的1.5倍以上：可能含一次性收益，名单上标出来


def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def _num(x) -> float | None:
    return float(x) if x is not None and not (isinstance(x, float) and math.isnan(x)) else None


# ---------- 历史整理 ----------

def clean_rows(rows: list[dict], as_of: dt.date) -> list[dict]:
    """去掉股数异常的季度的市值（多半是拆股或单位口径错），补上两种自由现金流。返回新列表，不改原数据。"""
    out = [dict(r) for r in rows]
    vals = [(i, r["shares"]) for i, r in enumerate(out) if r.get("shares")]
    for pos, (i, s) in enumerate(vals):
        near = [v for j, (_, v) in enumerate(vals) if j != pos and abs(j - pos) <= 4]
        if len(near) >= 3:
            med = sorted(near)[len(near) // 2]
            if not 0.4 <= s / med <= 2.5:
                out[i]["market_cap"] = out[i]["ev"] = None
                out[i]["dropped"] = True
    for r in out:
        cfo, capex, sbc = _num(r.get("cfo_ttm")), _num(r.get("capex_ttm")), _num(r.get("sbc_ttm")) or 0.0
        r["fcf"] = cfo - capex - sbc if cfo is not None and capex is not None else None
        r["fcf_u"] = r["fcf"] + (1 - TAX) * (_num(r.get("interest_ttm")) or 0.0) if r["fcf"] is not None else None
        g, itg, eq = _num(r.get("goodwill")) or 0.0, _num(r.get("intangibles")) or 0.0, _num(r.get("equity"))
        r["tbv"] = eq - g - itg if eq is not None else None
        # REITs 用经营现金流代替 FFO："净利润 + 折旧"会把卖房收益算进去（卡姆登2026年卖加州资产，净利润里有9.7亿是卖房收益）；
        # 经营现金流不含卖房收益和减值，跟公司自己公布的 FFO 很接近
        r["ffo"] = cfo
    return out


def _drop_bad_cover(rows: list[dict], rec: dict) -> list[dict]:
    """股数来自财报封面的季度：最新一季跟现在用的股数对得上才用（多类股票的封面常常只报其中一类）。"""
    cv = [r for r in rows if r.get("shares_source") == "流通股数" and r.get("shares")]
    now = _num(rec.get("shares"))
    if not cv or (now and abs(cv[-1]["shares"] / now - 1) < 0.15):
        return rows
    return [{**r, "shares": None, "market_cap": None, "ev": None} if r.get("shares_source") == "流通股数" else r for r in rows]


def _window(rows: list[dict], end: dt.date, years: float = HISTORY_YEARS) -> list[dict]:
    lo = end - dt.timedelta(days=int(365.25 * years) + 10)
    return [r for r in rows if lo <= _d(r["end"]) <= end]


def _median(v: list[float]) -> float:
    s = sorted(v)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _pctl(v: list[float], q: float) -> float:
    s = sorted(v)
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _span(rows: list[dict]) -> float:
    return (_d(rows[-1]["end"]) - _d(rows[0]["end"])).days / 365.25 if len(rows) >= 2 else 0.0


def trend_value(points: list[tuple[dt.date, float]], at: dt.date) -> float | None:
    """收入趋势线（按复合增长拟合）在 at 这天的值。"""
    pts = [(d, v) for d, v in points if v and v > 0]
    if len(pts) < 8:
        return None
    x = [(d - pts[0][0]).days / 365.25 for d, _ in pts]
    y = [math.log(v) for _, v in pts]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxx = sum((a - mx) ** 2 for a in x)
    if sxx == 0:
        return None
    b = sum((a - mx) * (c - my) for a, c in zip(x, y)) / sxx
    return math.exp(my + b * ((at - pts[0][0]).days / 365.25 - mx))


# ---------- ④ 周期股 ----------

def margin_points(rows: list[dict], key: str) -> list[tuple[dt.date, float]]:
    return [(_d(r["end"]), r[key] / r["revenue_ttm"]) for r in rows
            if _num(r.get(key)) is not None and (_num(r.get("revenue_ttm")) or 0) > 0]


def swings_widely(rows: list[dict]) -> bool:
    """10年经营利润率的90分位和10分位相差超过中位数。

    只作提示，不当周期股处理：2026-12 用全部公司检验，名单以外符合这一条的67家里没有真周期股，
    都是利润率一路上升的、有一次性减值的，或疫情两年亏损的；按周期股算会把前一类压得过低、把衰退的公司抬高。
    """
    m = [v for _, v in margin_points(rows, "op_income_ttm")]
    if len(m) < MIN_POINTS:
        return False
    med = _median(m)
    return med > 0 and _pctl(m, 0.9) - _pctl(m, 0.1) > med


def peak_signals(rows: list[dict]) -> list[bool]:
    """每个季度末是不是处在"AI周期可能见顶"状态（触发后要满足解除条件才解除）。"""
    out, on = [], False
    for i, r in enumerate(rows):
        q = [_num(rows[j].get("revenue_q")) if j >= 0 else None for j in (i, i - 1, i - 2, i - 4)]
        dio = _dio(rows, i)
        dio_y = _dio(rows, i - 4)
        rev_down = None not in q and q[0] < q[1] < q[2] and q[0] < q[3]
        flat = None not in (q[0], q[1], q[3]) and q[0] < q[1] and q[0] < (1 + STOCK_SIGNAL_GROWTH) * q[3]
        stock_up = flat and dio is not None and dio_y is not None and dio_y > 0 and dio > DIO_RISE * dio_y
        if rev_down or stock_up:
            on = True
        elif on:
            rev_up = None not in q[:3] and q[0] > q[1] > q[2]
            stock_ok = dio is None or dio_y is None or dio <= DIO_RISE * dio_y
            if rev_up and stock_ok:
                on = False
        out.append(on)
    return out


def _dio(rows: list[dict], i: int) -> float | None:
    if i < 0:
        return None
    # 用最近一季的营业成本：用过去12个月的话，公司高速增长时分母偏小，天数会被算高（英伟达就会误报）
    inv, cogs = _num(rows[i].get("inventory")), _num(rows[i].get("cogs_q"))
    return inv / cogs * 91.25 if inv is not None and cogs and cogs > 0 else None


def normalized_at(rows: list[dict], i: int, ai: bool, peak: bool) -> dict | None:
    """第 i 个季度末、只用当时已有的历史，算正常化的经营利润和自由现金流。历史不足5年返回 None。"""
    end = _d(rows[i]["end"])
    win = _window(rows[: i + 1], end)
    m = margin_points(win, "op_income_ttm")
    rev = _num(rows[i].get("revenue_ttm"))
    if len(m) < MIN_POINTS or (m[-1][0] - m[0][0]).days / 365.25 < MIN_HISTORY_YEARS - 0.3 or not rev or rev <= 0:
        return None
    med = _median([v for _, v in m])
    trend = trend_value([(_d(r["end"]), _num(r.get("revenue_ttm")) or 0) for r in win], end)
    if trend is None:
        return None
    above = 0
    for _, v in reversed(m):
        if v > med:
            above += 1
        else:
            break
    out = {"median_margin": med, "trend_revenue": trend, "quarters_above": above, "margin": m[-1][1],
           "margin_pctl": 100 * sum(v < m[-1][1] for _, v in m) / len(m)}
    f = {k: margin_points(win, k) for k in ("fcf", "fcf_u")}
    enough = {k: len(v) >= MIN_POINTS for k, v in f.items()}
    out["cons_op"] = med * trend
    out["cons_rev"] = trend
    for k in f:
        out[f"cons_{k}"] = _median([v for _, v in f[k]]) * trend if enough[k] else None
    avg = lambda v: sum(x for _, x in v[-12:]) / len(v[-12:])  # noqa: E731  最近3年 = 最近12个季度末
    out["relax_op"] = avg(m) * rev
    out["relax_rev"] = rev
    for k in f:
        out[f"relax_{k}"] = avg(f[k]) * rev if enough[k] else None
    out["relaxed"] = bool(ai and above >= AI_ABOVE_QUARTERS and not peak)
    p = "relax" if out["relaxed"] else "cons"
    out.update(op=out[f"{p}_op"], rev=out[f"{p}_rev"], fcf=out[f"{p}_fcf"], fcf_u=out[f"{p}_fcf_u"])
    return out


# ---------- ① 跟自己历史比 ----------

RATIO_CN = {"op_ev": "经营利润÷企业价值", "op_mcap": "经营利润÷市值", "fcf_mcap": "自由现金流÷市值",
            "ni_mcap": "净利润÷市值", "tbv_mcap": "有形净资产÷市值", "bv_mcap": "净资产÷市值", "ffo_mcap": "经营现金流÷市值"}
METHOD_RATIOS = {ind.GENERAL: ("op_ev", "fcf_mcap"), ind.CAPTIVE: ("op_mcap", "fcf_mcap"), ind.UTILITY: ("op_ev",),
                 ind.BROKER: ("op_mcap", "ni_mcap"), ind.BANK: ("tbv_mcap", "ni_mcap"),
                 ind.INSURANCE: ("bv_mcap", "ni_mcap"), ind.REIT: ("ffo_mcap",)}


def ratio(name: str, src: dict, mcap: float | None, ev: float | None, norm: dict | None) -> float | None:
    """某个比率（%）。周期股用正常化后的经营利润和自由现金流。"""
    top, den = name.split("_")
    base = ev if den == "ev" else mcap
    if base is None or base <= 0:
        return None
    if top == "op":
        n = norm["op"] if norm else _num(src.get("op_income_ttm"))
    elif top == "fcf":
        n = norm["fcf"] if norm else _num(src.get("fcf"))
    elif top == "ni":
        n = _num(src.get("net_income_ttm"))
    else:
        n = _num(src.get({"tbv": "tbv", "bv": "equity", "ffo": "ffo"}[top]))
    return 100 * n / base if n is not None else None


def percentile(series: list[float], cur: float) -> float:
    return 100 * sum(v < cur for v in series) / len(series)


# ---------- ③ 反向DCF ----------

def discount_rate(rf: float, erp: float, beta: float) -> float:
    return rf + erp * max(beta, BETA_FLOOR)


def _key(name: str) -> str:
    return "".join(c for c in name.lower() if c.isalnum())


def beta_for(betas: dict, name: str) -> dict | None:
    """按名字找行业风险系数；网页上的写法有时多空格、少标点，所以只比字母和数字。"""
    if name in betas:
        return betas[name]
    want = _key(name)
    for k, v in betas.items():
        have = _key(k)
        if have == want or (len(have) >= 20 and want.startswith(have)):      # 网页会把长名字截断
            return v
    return None


def dcf_value(cash: float, g: float, r: float) -> float:
    pv = sum(cash * (1 + g) ** t / (1 + r) ** t for t in range(1, 11))
    return pv + cash * (1 + g) ** 10 * (1 + PERPETUAL) / (r - PERPETUAL) / (1 + r) ** 10


def max_growth(revenue: float, cpi_factor: float) -> float:
    """门槛③允许的最高增长率：同规模公司里正好 GATE3 的比例做到过。"""
    lo, hi = -0.60, 1.50
    for _ in range(60):
        mid = (lo + hi) / 2
        if prob_achieved(mid, revenue, cpi_factor, INFLATION) >= GATE3:
            lo = mid
        else:
            hi = mid
    return lo


def implied_growth(value: float, cash: float, r: float) -> float | None:
    """市场价格默认的未来10年年增长率。现金流不是正数就倒推不出来。"""
    if value is None or cash is None or value <= 0 or cash <= 0 or r <= PERPETUAL:
        return None
    lo, hi = -0.60, 1.50
    if dcf_value(cash, lo, r) >= value:
        return lo
    if dcf_value(cash, hi, r) <= value:
        return hi
    for _ in range(80):
        mid = (lo + hi) / 2
        if dcf_value(cash, mid, r) < value:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ---------- 单家公司 ----------

def value_company(rec: dict, rows: list[dict], params: dict, as_of: dt.date) -> dict:
    """①③④⑤（②要等所有公司都算完）。params: rf, erp, betas, cpi_factor。"""
    sub, sector = rec.get("sub_industry") or "", rec.get("sector") or ""
    method = ind.method_of(rec["ticker"], sector, sub)
    out: dict = {"ticker": rec["ticker"], "name": rec.get("name"), "sector": sector, "sub_industry": sub, "method": method,
                 "period_end": rec.get("period_end"), "notes": [], "_ratio_hist": {}}
    rows = clean_rows(_drop_bad_cover(rows, rec), as_of)
    pend = rec.get("period_end")
    rows = [r for r in rows if not pend or _d(r["end"]) <= _d(pend)]
    last = rows[-1] if rows else None
    mcap, ev = _num(rec.get("market_cap")), _num(rec.get("ev"))
    cur = dict(last) if last else {}
    for k in ("revenue_ttm", "op_income_ttm", "net_income_ttm", "cfo_ttm", "capex_ttm", "interest_ttm", "equity"):
        if _num(rec.get(k)) is not None:
            cur[k] = rec[k]
    cur["sbc_ttm"] = _num(rec.get("sbc_ttm")) or 0.0
    cfo, capex = _num(rec.get("cfo_ttm")), _num(rec.get("capex_ttm"))
    cur["ffo"] = cfo
    cur["fcf"] = cfo - capex - cur["sbc_ttm"] if cfo is not None and capex is not None else None
    cur["fcf_u"] = cur["fcf"] + (1 - TAX) * (_num(rec.get("interest_ttm")) or 0.0) if cur["fcf"] is not None else None
    if rows:
        rows = rows[:-1] + [{**last, **{k: cur.get(k) for k in ("fcf", "fcf_u")}}]

    win = _window(rows, _d(pend) if pend else as_of)
    out["_ratio_hist"]["op_margin"] = [(d.isoformat(), 100 * v, None) for d, v in margin_points(win, "op_income_ttm")]
    # ④ 是不是周期股（金融、REITs、公用事业不做）
    can_cycle = method in (ind.GENERAL, ind.CAPTIVE)
    listed = can_cycle and ind.listed_cyclical(sector, sub)
    if can_cycle and not listed and swings_widely(win):
        out["notes"].append("利润率历史波动大（一次性项目、疫情或长期上升）")
    ai = can_cycle and ind.ai_cyclical(rec["ticker"], sub)
    out["cyclical"] = "是" if listed else ""
    cyc = listed
    peaks = peak_signals(rows) if ai else [False] * len(rows)
    if ai:
        out["_ratio_hist"]["dio"] = [(r["end"], _dio(rows, i), None) for i, r in enumerate(rows) if _dio(rows, i) is not None]
        out["_ratio_hist"]["revenue_q_b"] = [(r["end"], r["revenue_q"] / 1e9, None) for r in rows if _num(r.get("revenue_q")) is not None]
    norms = [normalized_at(rows, i, ai, peaks[i]) if cyc else None for i in range(len(rows))]
    norm = norms[-1] if norms else None
    if cyc and norm is None:
        out["notes"].append("周期股但历史不足5年，利润没法正常化")
    if norm:
        out.update(margin_now=norm["margin"], margin_median=norm["median_margin"], margin_pctl=norm["margin_pctl"],
                   quarters_above=norm["quarters_above"], norm_method="放宽" if norm["relaxed"] else "保守",
                   norm_op=norm["op"], norm_op_cons=norm["cons_op"], norm_op_relax=norm["relax_op"],
                   ai_peak=bool(peaks[-1]) if ai else None)

    # 能不能估
    if method in (ind.BANK, ind.INSURANCE, ind.REIT, ind.BROKER, ind.UTILITY):
        need = {ind.BANK: "tbv", ind.INSURANCE: "equity", ind.REIT: "ffo", ind.BROKER: "net_income_ttm"}.get(method, "op_income_ttm")
        need_cn = {ind.BANK: "有形净资产", ind.INSURANCE: "净资产", ind.REIT: "经营现金流", ind.BROKER: "净利润"}.get(method, "经营利润")
        profit = _num(cur.get("ffo" if method == ind.REIT else "net_income_ttm"))
        missing = [n for n, v in (("市值", mcap), (need_cn, _num(cur.get(need)))) if v is None]
    else:
        profit = norm["op"] if norm else _num(cur.get("op_income_ttm"))
        missing = [n for n, v in (("市值", mcap), ("收入", _num(cur.get("revenue_ttm"))), ("经营利润", _num(cur.get("op_income_ttm"))),
                                  ("自由现金流", cur.get("fcf"))) if v is None]
        if method == ind.GENERAL and ev is None:
            missing.append("企业价值")
        if cyc and norm is None:
            missing.append("正常化利润")
    before = next((r for r in reversed(rows[:-1]) if 330 <= (_d(rows[-1]["end"]) - _d(r["end"])).days <= 400), None) if rows else None
    interest = max((x for x in (_num(rec.get("interest_ttm")), _num(cur.get("interest_paid_ttm"))) if x is not None), default=None)
    # 负债跟利息对不上：一年前的负债对得上的话，是今年还了债，不算没取全
    known_debt = max(_num(rec.get("debt")) or 0.0, _num((before or {}).get("debt")) or 0.0)
    # 只看这个行业估值真正用到的数字
    used_fields = {ind.BANK: ("net_income",), ind.INSURANCE: ("net_income",), ind.BROKER: ("revenue", "net_income"),
                   ind.REIT: ("revenue", "cfo"), ind.UTILITY: ("revenue", "op_income", "pretax_income")
                   }.get(method, ("revenue", "op_income", "pretax_income", "cfo"))
    restated = max((abs(x) for k, x in (rec.get("_restated") or {}).items() if k in used_fields), default=0.0)
    if restated > RESTATED_MAX:
        out["status"], out["reason"] = "暂不适用", (f"去年同期的数被改过（影响约{100 * restated:.0f}%），多半是分拆、出售或重新归类，"
                                                f"12个月数字混了两种口径，等下一份年报")
    elif method in (ind.GENERAL, ind.UTILITY) and debt_gap(known_debt, interest, mcap) > DEBT_GAP_MAX:
        out["status"], out["reason"] = "暂不适用", "有息负债没取全，企业价值算不准"
    elif missing:
        out["status"], out["reason"] = "暂不适用", "缺：" + "、".join(missing)
    elif profit is None or profit <= 0:
        out["status"], out["reason"] = "暂不适用", "亏损，算不了"
    else:
        out["status"], out["reason"] = "可估", ""

    # ① 跟自己历史比（两个版本：不减利率、减利率）
    prior = [_num(r.get("net_income_ttm")) for r in rows if _num(r.get("net_income_ttm")) is not None
             and pend and (330 <= (_d(pend) - _d(r["end"])).days <= 400 or 700 <= (_d(pend) - _d(r["end"])).days <= 760)]
    ni_now = _num(cur.get("net_income_ttm"))
    if method in (ind.BANK, ind.INSURANCE, ind.BROKER, ind.UTILITY) and ni_now and len(prior) == 2 and sum(prior) > 0 \
            and ni_now > ONE_OFF * sum(prior) / 2:
        out["notes"].append("净利润比前两年高很多，可能含一次性收益")
    rf = params["rf"]
    scores, scores_adj, used = [], [], []
    for name in METHOD_RATIOS[method]:
        now = ratio(name, cur, mcap, ev, norm)
        out[f"r_{name}"] = now
        pts = []
        for r, n in zip(rows, norms):
            if cyc and n is None:
                continue
            if _d(r["end"]) < as_of - dt.timedelta(days=int(365.25 * HISTORY_YEARS) + 45):
                continue
            # 当时亏损的季度不参与比较：没有盈利就谈不上当时是贵还是便宜，算进来会让现在显得更便宜
            earn = n["op"] if cyc else _num(r.get("net_income_ttm" if method in (ind.BANK, ind.INSURANCE) else
                                                  "ffo" if method == ind.REIT else "op_income_ttm"))
            if earn is None or earn <= 0:
                continue
            v = ratio(name, r, _num(r.get("market_cap")), _num(r.get("ev")), n if cyc else None)
            if v is not None:
                pts.append((r["end"], v, _num(r.get("tsy10y"))))
        out["_ratio_hist"][name] = pts
        span = (_d(pts[-1][0]) - _d(pts[0][0])).days / 365.25 if len(pts) >= 2 else 0.0
        out[f"n_{name}"] = len(pts)
        if now is None or len(pts) < MIN_POINTS or span < MIN_HISTORY_YEARS - 0.3:
            continue
        used.append(name)
        scores.append(percentile([v for _, v, _ in pts], now))
        adj = [v - t for _, v, t in pts if t is not None]
        if len(adj) >= MIN_POINTS:
            scores_adj.append(percentile(adj, now - 100 * rf))
    out["s1"] = sum(scores) / len(scores) if scores else None
    out["s1_adj"] = sum(scores_adj) / len(scores_adj) if scores_adj else None
    out["s1_used"] = "、".join(RATIO_CN[n] for n in used)
    out["_used"] = used
    if out["status"] == "可估" and not used:
        out["notes"].append("无历史比较")
    elif len(used) < len(METHOD_RATIOS[method]) and used:
        out["notes"].append("历史比较只用了一个比率")

    # ③ 反向DCF
    b = beta_for(params["betas"], ind.damodaran_name(sub))
    if b is None:
        b = beta_for(params["betas"], "Total Market (without financials)") or {"levered": 1.0, "unlevered_cash": 0.9}
        out["notes"].append("行业风险系数用全市场平均")
    on_ev = method == ind.GENERAL
    r = discount_rate(rf, params["erp"], b["unlevered_cash"] if on_ev else b["levered"])
    out["discount_rate"] = r
    revenue = _num(cur.get("revenue_ttm"))
    if method in (ind.BANK, ind.INSURANCE):
        book = cur.get("tbv") if method == ind.BANK else _num(cur.get("equity"))
        hist = [x["net_income_ttm"] / x[k] for x in win for k in (("tbv",) if method == ind.BANK else ("equity",))
                if _num(x.get("net_income_ttm")) is not None and (_num(x.get(k)) or 0) > 0]
        if mcap and book and book > 0 and len(hist) >= MIN_POINTS:
            need = PERPETUAL + mcap / book * (r - PERPETUAL)
            out.update(implied_return=need, own_return_median=_median(hist))
            out["p3"] = sum(h >= need for h in hist) / len(hist)
            out["pass3"] = need <= _median(hist)
            out["_max_mcap3"] = book * (_median(hist) - PERPETUAL) / (r - PERPETUAL)      # 市值降到这里，③正好过
        else:
            out["p3"], out["pass3"] = None, None
    else:
        if method in (ind.BROKER, ind.UTILITY):
            key, target = "net_income_ttm", mcap
        elif method == ind.REIT:
            key, target = "ffo", mcap
        else:
            key, target = ("fcf_u", ev) if on_ev else ("fcf", mcap)
        if norm and key in ("fcf_u", "fcf"):
            cash, revenue = norm[key], norm["rev"]
        else:                                   # 其它：最近3年合计的利润率（现金流率）× 最近12个月收入，免得被某一年的一次性项目带偏
            yrs = [rows[i] for i in (-1, -5, -9) if len(rows) >= abs(i)]
            ok = [(x[key], x["revenue_ttm"]) for x in yrs if _num(x.get(key)) is not None and (_num(x.get("revenue_ttm")) or 0) > 0]
            cash = sum(a for a, _ in ok) / sum(c for _, c in ok) * revenue if ok and revenue else None
        out["norm_cash"] = cash
        g = implied_growth(target, cash, r)
        out["implied_growth"] = g
        if g is not None and revenue:
            out["p3"] = prob_achieved(g, revenue, params["cpi_factor"], INFLATION)
            out["pass3"] = out["p3"] >= GATE3
            top = dcf_value(cash, max_growth(revenue, params["cpi_factor"]), r)
            out["_max_mcap3"] = top - ((ev - mcap) if on_ev else 0.0)
        else:
            out["p3"], out["pass3"] = None, (False if cash is not None and cash <= 0 else None)
            if cash is not None and cash <= 0:
                out["notes"].append("正常化自由现金流是负的，倒推不出增长率")

    out["_mcap"], out["_ev"], out["_rows"] = mcap, ev, rows

    # ⑤ 现金质量（金融、公用事业、REITs 不用）
    if method in (ind.GENERAL, ind.CAPTIVE) and len(rows) >= 9:
        yrs = [rows[i] for i in (-1, -5, -9)]
        f3, n3 = [x.get("fcf") for x in yrs], [_num(x.get("net_income_ttm")) for x in yrs]
        if None not in f3 and None not in n3 and sum(n3) > 0:
            out["cash_quality"] = sum(f3) / sum(n3)
            out["cash_flag"] = out["cash_quality"] < CASH_QUALITY_MIN
    return out


# ---------- ② 跟同行比 ----------

FAMILY = {ind.GENERAL: "一般", ind.CAPTIVE: "一般", ind.UTILITY: "公用", ind.BANK: "银行", ind.INSURANCE: "保险",
          ind.BROKER: "券商", ind.REIT: "REIT"}


def add_peer_scores(results: list[dict]) -> None:
    """同一细分行业里比；同行（含自己）不到5家就并到行业、行业组、板块。只跟同一类估值方法的公司比。"""
    ok = [r for r in results if r["status"] == "可估"]
    for r in ok:
        fam = FAMILY[r["method"]]
        ind_, grp = ind.parents(r["sub_industry"], r["sector"])
        pool = [x for x in ok if FAMILY[x["method"]] == fam]
        levels = [("细分行业", [x for x in pool if x["sub_industry"] == r["sub_industry"]]),
                  ("行业", [x for x in pool if ind.parents(x["sub_industry"], x["sector"])[0] == ind_]),
                  ("行业组", [x for x in pool if ind.parents(x["sub_industry"], x["sector"])[1] == grp]),
                  ("板块", [x for x in pool if x["sector"] == r["sector"]])]
        for label, peers in levels:
            if len(peers) >= MIN_PEERS:
                break
        r["peer_level"], r["peer_count"] = label, len(peers)
        s = []
        r["_peer_vals"] = {}
        for slot, name in enumerate(METHOD_RATIOS[r["method"]]):
            mine = r.get(f"r_{name}")
            others = []
            for x in peers:
                if x is r:
                    continue
                names = METHOD_RATIOS[x["method"]]
                v = x.get(f"r_{names[slot]}") if slot < len(names) else None
                if v is not None:
                    others.append(v)
            if mine is not None and len(others) >= 2:
                s.append(percentile(others, mine))
                r["_peer_vals"][name] = others
        r["s2"] = sum(s) / len(s) if s else None


def finalize(results: list[dict]) -> None:
    """两道门槛和综合分。门槛①用不减利率的版本（2026-12-27 定），减利率的版本并排列出（名单上的"算上利率也便宜"）。"""
    for r in results:
        if r["status"] != "可估":
            r["pass1"] = r["pass1_adj"] = r["pass_both"] = r["pass_both_adj"] = None
            r["score"] = None
            continue
        no_hist = r["s1"] is None
        g1 = r["s2"] if no_hist else r["s1"]
        g1a = r["s2"] if no_hist else r["s1_adj"]
        r["pass1"] = g1 is not None and g1 >= GATE1
        r["pass1_adj"] = g1a is not None and g1a >= GATE1
        r["pass_both"] = bool(r["pass1"] and r["pass3"])
        r["pass_both_adj"] = bool(r["pass1_adj"] and r["pass3"])
        parts = [r["s2"], 100 * r["p3"] if r["p3"] is not None else None] + ([] if no_hist else [r["s1"]])
        r["score"] = sum(parts) / len(parts) if None not in parts else None


def run_valuation(records: list[dict], params: dict, as_of: dt.date, blocked: dict[str, str] | None = None) -> list[dict]:
    """blocked: 数据不完整或异常的公司 → 原因（照样列出，但不估）。"""
    results = []
    for rec in records:
        try:
            v = value_company(rec, rec.get("_history") or [], params, as_of)
        except Exception as e:  # noqa: BLE001  一家出错不影响别家，写明原因
            v = {"ticker": rec["ticker"], "name": rec.get("name"), "sector": rec.get("sector"), "sub_industry": rec.get("sub_industry"),
                 "method": "", "status": "出错", "reason": f"{type(e).__name__}: {str(e)[:120]}", "notes": [], "_ratio_hist": {},
                 "_rows": []}
        if blocked and rec["ticker"] in blocked and v["status"] == "可估":
            v["status"], v["reason"] = "暂不适用", blocked[rec["ticker"]]
        for k in ("s1", "s1_adj", "s2", "p3", "pass3", "score"):
            v.setdefault(k, None)
        results.append(v)
    add_peer_scores(results)
    finalize(results)
    return results

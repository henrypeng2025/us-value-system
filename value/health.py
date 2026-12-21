"""数据健康报告：每周检查数据完整不完整、新不新、口径对不对。

第一期过关条件（设计说明书第11节）：连续3周、每周至少 98% 的成分股数据完整；抽查10只跟公开数据一致。
"""
from __future__ import annotations

import datetime as dt

from .config import COMPLETENESS_PASS, PE_MIN, SPOT_CHECK

REQUIRED_ALL = {"net_income_ttm": "净利润", "shares": "股数", "price": "股价", "market_cap": "市值"}
REQUIRED_NONFIN = {"revenue_ttm": "收入", "cfo_ttm": "经营现金流"}

COVERAGE_FIELDS = [
    ("revenue_ttm", "收入（12个月）"), ("op_income_ttm", "经营利润（12个月）"), ("net_income_ttm", "净利润（12个月）"),
    ("cfo_ttm", "经营现金流（12个月）"), ("capex_ttm", "资本开支（12个月）"), ("sbc_ttm", "股权激励（12个月）"),
    ("fcf_ttm", "自由现金流（12个月）"), ("cash", "现金"), ("debt", "有息负债"), ("equity", "股东权益"),
    ("shares", "股数"), ("price", "股价"), ("market_cap", "市值"), ("ev", "企业价值"),
]


def is_financial(rec: dict) -> bool:
    return rec.get("sector") == "Financials"


# 第二期五项估值（通用方法）要用到的字段。只用来报告，不改"完整"的定义，也不影响第一期过关。
VALUATION_FIELDS = [("revenue_ttm", "收入"), ("op_income_ttm", "经营利润"), ("cfo_ttm", "经营现金流"),
                    ("capex_ttm", "资本开支"), ("sbc_ttm", "股权激励"), ("debt", "有息负债"), ("cash", "现金"),
                    ("ev", "企业价值")]
GENERAL_METHOD_EXCLUDED = ("Financials", "Real Estate")   # 银行、保险、REITs 第二期用单独指标


def valuation_ready(records: list[dict]) -> dict:
    """用通用方法估值的公司里，估值要用的字段齐不齐。"""
    general = [r for r in records if r.get("sector") not in GENERAL_METHOD_EXCLUDED]
    missing_by_field = {cn: [] for _, cn in VALUATION_FIELDS}
    missing_by_field["数据异常"] = []
    not_ready = 0
    for r in general:
        miss = [cn for k, cn in VALUATION_FIELDS if r.get(k) is None
                and not (k == "sbc_ttm" and r.get("sbc_not_disclosed"))]   # 逐家查过确实没披露的不算缺
        if anomalies(r):
            miss.append("数据异常")
        for cn in miss:
            missing_by_field[cn].append(r["ticker"])
        not_ready += bool(miss)
    n = len(general)
    return {"companies": n, "ready": n - not_ready, "ratio": round((n - not_ready) / n, 4) if n else 0.0,
            "missing_by_field": {k: v for k, v in missing_by_field.items() if v}}


def check_complete(rec: dict) -> list[str]:
    """返回缺的项目；空列表 = 完整。"""
    missing = [cn for k, cn in REQUIRED_ALL.items() if rec.get(k) is None]
    if not is_financial(rec):
        missing += [cn for k, cn in REQUIRED_NONFIN.items() if rec.get(k) is None]
    if rec.get("stale"):
        missing.append("最新财报过期")
    if rec.get("stale_numbers"):
        missing.append("财报数字不是最新一期")
    if rec.get("error"):
        missing.append("下载出错")
    return missing


def anomalies(rec: dict) -> list[str]:
    out = []
    mcap, ni = rec.get("market_cap"), rec.get("net_income_ttm")
    if mcap is not None and ni is not None and ni > 0:
        pe = mcap / ni
        if pe < PE_MIN:
            out.append(f"市盈率{pe:.1f}倍，市值或股数口径可疑")
    if mcap is not None and not (1e9 <= mcap <= 2e13):
        out.append("市值不在10亿到20万亿美元之间")
    if not is_financial(rec) and rec.get("revenue_ttm") is not None and rec["revenue_ttm"] <= 0:
        out.append("收入不是正数")
    if rec.get("price_stale"):
        out.append("股价不是最近几天的")
    return out


def consecutive_passes(phase_log: list[dict]) -> int:
    n = 0
    for row in reversed(phase_log):
        if str(row.get("pass")).lower() in ("true", "1", "yes"):
            n += 1
        else:
            break
    return n


def build_health(records: list[dict], fetch_log: list[dict], rate_info: dict, run_date: dt.date,
                 dual_class: list[str], phase_log: list[dict]) -> dict:
    total = len(records)
    incomplete, flagged = [], []
    for r in records:
        miss = check_complete(r)
        if miss:
            incomplete.append({"ticker": r["ticker"], "missing": miss})
        notes = list(r.get("flags") or []) + anomalies(r)
        if notes:
            flagged.append({"ticker": r["ticker"], "notes": notes})
    complete_n = total - len(incomplete)
    ratio = complete_n / total if total else 0.0

    coverage = []
    fin = [r for r in records if is_financial(r)]
    nonfin = [r for r in records if not is_financial(r)]
    for k, cn in COVERAGE_FIELDS:
        coverage.append({
            "field": cn,
            "nonfin": sum(r.get(k) is not None for r in nonfin), "nonfin_total": len(nonfin),
            "fin": sum(r.get(k) is not None for r in fin), "fin_total": len(fin),
        })

    short = [r["ticker"] for r in records if (r.get("history_years") or 0) < 1]
    depth = {"10年以上": 0, "5到10年": 0, "不足5年": 0}
    for r in records:
        y = r.get("history_years") or 0
        depth["10年以上" if y >= 9.5 else "5到10年" if y >= 5 else "不足5年"] += 1

    return {
        "run_date": run_date.isoformat(),
        "companies": total,
        "complete": complete_n,
        "completeness": round(ratio, 4),
        "pass": ratio >= COMPLETENESS_PASS,
        "threshold": COMPLETENESS_PASS,
        "sources": fetch_log,
        "rate": rate_info,
        "coverage": coverage,
        "history_depth": depth,
        "incomplete": incomplete,
        "flagged": flagged,
        "dual_class": dual_class,
        "short_history": short,
        "phase1_consecutive_passes": consecutive_passes(phase_log),
        "valuation_ready": valuation_ready(records),
    }


def _pct(a: int, b: int) -> str:
    return f"{a}/{b}（{a / b:.0%}）" if b else "—"


def health_markdown(h: dict) -> str:
    lines = [f"# 数据健康报告 {h['run_date']}", ""]
    verdict = "达标" if h["pass"] else "未达标"
    lines.append(f"本周数据完整率 {h['completeness']:.1%}（{h['complete']}/{h['companies']} 家），"
                 f"标准 {h['threshold']:.0%}：**{verdict}**。")
    lines.append(f"第一期计数：正式每周运行已连续 {h['phase1_consecutive_passes']} 周达标（需要连续3周）。")
    lines.append("")
    lines.append("## 数据来源")
    lines.append("")
    lines.append("| 来源 | 结果 | 最新日期 | 说明 |")
    lines.append("| --- | --- | --- | --- |")
    for s in h["sources"]:
        lines.append(f"| {s['source']} | {'成功' if s['ok'] else '失败'} | {s.get('last_date') or ''} | {s.get('detail', '')} |")
    rate = h.get("rate") or {}
    lines.append("")
    if rate.get("value") is not None:
        lines.append(f"10年期美债利率：{rate['value']:.2f}%（{rate['date']}，来源：{rate['source']}；历史从 {rate['start']} 起）。")
    else:
        lines.append("10年期美债利率：未获取。")
    lines += ["", "## 字段覆盖", "", "| 字段 | 非金融公司 | 金融公司 |", "| --- | --- | --- |"]
    for c in h["coverage"]:
        lines.append(f"| {c['field']} | {_pct(c['nonfin'], c['nonfin_total'])} | {_pct(c['fin'], c['fin_total'])} |")
    lines += ["", "金融公司不要求收入和经营现金流，它们的估值在第二期用单独规则。"]
    vr = h.get("valuation_ready")
    if vr:
        lines += ["", "## 估值字段齐全率（只报告，不计入过关）", "",
                  f"第二期用通用方法估值的 {vr['companies']} 家公司（不含金融和房地产）里，"
                  f"估值要用的字段全部取到的有 {vr['ready']} 家（{vr['ratio']:.1%}）。缺的字段："]
        for cn, ts in vr["missing_by_field"].items():
            lines.append(f"- {cn}：{len(ts)} 家（{'、'.join(ts[:60])}{'…' if len(ts) > 60 else ''}）")
        if not vr["missing_by_field"]:
            lines.append("- 无。")
    lines += ["",
              "## 历史深度（能往回算多少年的12个月数据）", ""]
    for k, v in h["history_depth"].items():
        lines.append(f"- {k}：{v} 家")
    if h.get("short_history"):
        lines += ["", "不到1年历史的（新上市、分拆，或换了申报主体还没接上前身）：" + "、".join(h["short_history"])]
    lines += ["", f"## 数据不完整的公司（{len(h['incomplete'])} 家）", ""]
    if h["incomplete"]:
        for x in h["incomplete"][:80]:
            lines.append(f"- {x['ticker']}：缺 {'、'.join(x['missing'])}")
    else:
        lines.append("无。")
    lines += ["", f"## 需要留意的公司（{len(h['flagged'])} 家）", ""]
    if h["flagged"]:
        for x in h["flagged"][:120]:
            lines.append(f"- {x['ticker']}：{'；'.join(x['notes'])}")
    else:
        lines.append("无。")
    if h.get("dual_class"):
        lines += ["", "## 合并的多类股票", ""]
        for d in h["dual_class"]:
            lines.append(f"- {d}")
    lines.append("")
    return "\n".join(lines)


def _money(v) -> str:
    if v is None:
        return "未获取"
    return f"{v / 1e8:,.1f} 亿美元"


def _shares(v) -> str:
    return "未获取" if v is None else f"{v / 1e8:,.3f} 亿股"


def spot_check_markdown(records: list[dict], details: dict, run_date: dt.date) -> str:
    """抽查表：每个数字写明期间、用的标签和原文链接，方便跟公开数据逐项核对。"""
    by_ticker = {r["ticker"]: r for r in records}
    lines = [f"# 抽查核对表 {run_date.isoformat()}", "",
             "每个数字都可以点链接到 SEC 原文核对。金额单位：亿美元；股数：亿股。", ""]
    fields = [("revenue", "收入（12个月）"), ("op_income", "经营利润（12个月）"), ("net_income", "净利润（12个月）"),
              ("cfo", "经营现金流（12个月）"), ("capex", "资本开支（12个月）"), ("sbc", "股权激励（12个月）"),
              ("cash", "现金"), ("debt", "有息负债"), ("equity", "股东权益")]
    for t in SPOT_CHECK:
        r = by_ticker.get(t)
        if r is None:
            lines += [f"## {t}", "", "不在本周名单里。", ""]
            continue
        d = details.get(t, {})
        cik = r.get("cik")
        lines += [f"## {t} {r.get('name', '')}", "",
                  f"最近一期：{r.get('period_end')}；最近定期报告：{r.get('last_periodic_form')} "
                  f"{r.get('last_periodic_filed')}；[SEC 申报列表](https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=10-&dateb=&owner=include&count=40)",
                  "", "| 项目 | 数值 | 期末 | 算法/标签 | 申报日 |", "| --- | --- | --- | --- | --- |"]
        for k, cn in fields:
            x = d.get(k)
            if x is None:
                lines.append(f"| {cn} | 未获取 | | | |")
                continue
            how = x.get("method") or ""
            tags = "、".join(x.get("tags") or [])
            lines.append(f"| {cn} | {_money(x['value'])} | {x.get('end', '')} | {how} {tags} | {x.get('filed', '')} |")
        lines.append(f"| 股数 | {_shares(r.get('shares'))} | {r.get('shares_date') or ''} | {r.get('shares_source') or ''} | |")
        lines.append(f"| 股价 | {'已取到（第三方行情，数值不写进仓库）' if r.get('price') is not None else '未获取'} | {r.get('price_date') or ''} | {r.get('price_ticker')} | |")
        lines.append(f"| 市值 | {_money(r.get('market_cap'))} | | 股价×股数"
                     + (f"（股数已按拆股乘{r['split_adjust']:g}）" if r.get("split_adjust") else "") + " | |")
        lines.append(f"| 企业价值 | {_money(r.get('ev'))} | | 市值+有息负债−现金−短期投资 | |")
        if r.get("flags"):
            lines.append("")
            lines.append("留意：" + "；".join(r["flags"]))
        lines.append("")
    return "\n".join(lines)


GAP_CN = {"revenue": "收入", "net_income": "净利润", "cfo": "经营现金流", "capex": "资本开支", "sbc": "股权激励",
          "debt": "有息负债"}


def gaps_markdown(records: list[dict], run_date: dt.date) -> str:
    """缺数据的公司在用哪些相近标签：用来补充候选标签。只列标签名，不含数值。"""
    lines = [f"# 标签缺口 {run_date.isoformat()}", "",
             "下面这些公司缺某个字段。右边是它们近一年在用、名字相近的 SEC 标签，用来判断要不要加进候选标签。", ""]
    n = 0
    for r in records:
        gaps = r.get("tag_gaps") or {}
        if not gaps and not r.get("ni_recent"):
            continue
        n += 1
        lines.append(f"## {r['ticker']} {r.get('name', '')}")
        for f, tags in gaps.items():
            lines.append(f"- {GAP_CN.get(f, f)}：{'、'.join(tags) if tags else '没有相近标签'}")
        if r.get("ni_recent"):
            lines.append(f"- 最近的原始记录：{r['ni_recent']}")
        lines.append("")
    if n == 0:
        lines.append("无。")
    return "\n".join(lines)


HIST_FIELDS = [("revenue_ttm", "收入"), ("op_income_ttm", "经营利润"), ("net_income_ttm", "净利润"),
               ("cfo_ttm", "经营现金流"), ("capex_ttm", "资本开支"), ("debt", "有息负债"), ("shares", "股数"),
               ("market_cap", "市值"), ("ev", "企业价值")]


def market_cap_jumps(rows: list[dict]) -> list[str]:
    """相邻两个季度市值变化超过8倍：正常股价很少这样，多半是拆股没调对或股数口径换了，列出来查。"""
    out = []
    prev = None
    for r in rows:
        m = r.get("market_cap")
        if m and prev and prev[1] and (m / prev[1] > 8 or m / prev[1] < 1 / 8):
            out.append(f"{prev[0]}→{r['end']}（{m / prev[1]:.1f}倍）")
        if m:
            prev = (r["end"], m)
    return out


def history_markdown(records: list[dict], run_date: dt.date) -> str:
    """历史数据覆盖情况：每个字段有多少家公司能往回算10年。"""
    from .history import coverage_years

    lines = [f"# 历史数据覆盖 {run_date.isoformat()}", "",
             "第二期\"跟自己历史比\"要用每家公司过去约10年、每个季度末的数字。下表是每个字段能往回覆盖多少年。", "",
             "| 字段 | 10年左右 | 5到10年 | 不到5年 | 没有 |", "| --- | --- | --- | --- | --- |"]
    for f, cn in HIST_FIELDS:
        b = [0, 0, 0, 0]
        for r in records:
            y = coverage_years(r.get("_history") or [], f)
            b[0 if y >= 9.5 else 1 if y >= 5 else 2 if y > 0 else 3] += 1
        lines.append(f"| {cn} | {b[0]} | {b[1]} | {b[2]} | {b[3]} |")
    jumps = [(r["ticker"], market_cap_jumps(r.get("_history") or [])) for r in records]
    jumps = [(t, j) for t, j in jumps if j]
    lines += ["", f"## 历史市值跳变（{len(jumps)} 家，多半是拆股或股数口径的问题，要逐个查）", ""]
    for t, j in jumps[:80]:
        lines.append(f"- {t}：{'；'.join(j[:4])}")
    if not jumps:
        lines.append("无。")
    mixed = [r["ticker"] for r in records if any(x.get("mixed_tags") for x in (r.get("_history") or []))]
    lines += ["", f"## 有季度用了口径可能不同的标签（{len(mixed)} 家）", "", "、".join(mixed[:150]) or "无。", ""]
    return "\n".join(lines)

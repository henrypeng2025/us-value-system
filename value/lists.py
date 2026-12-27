"""每周的名单（设计说明书第8节）：候选名单、疑似价值陷阱观察区、观察表、暂不适用，以及跟上一期比的变化。

归类顺序：算不了的 → 暂不适用；没过门槛的 → 观察表；过了门槛的再看红旗：
2面及以上红旗 → 疑似价值陷阱；2面及以上无法判断 → 暂不适用（数据不够）；其余按综合分排，前20名进候选，后面的是候补。
AI 相关公司另有一套标准（ai_growth.py），单独出一张名单，跟上面的归类互不影响。
"""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from . import ai_growth
from . import industry as ind
from . import redflags as rf
from .config import PRICE_UNIT
from .valuation import GATE1, METHOD_RATIOS, RULE_VERSION, percentile

TOP_N = 20
CAND, BACKUP, TRAP, WATCH, SKIP = "候选", "候补", "疑似价值陷阱", "观察", "暂不适用"
STEP = 0.005          # 观察表：股价每次往下试0.5%
MAX_DROP = 0.90

# 数据标记：财报数字能用、但周报要先核对的
MARKS = [("股权激励用的是截至", "股权激励是旧数"), ("有息负债用的是", "负债是旧数"), ("有息负债未取到", "负债没披露，按0"),
         ("有息负债可能不全", "负债可能不全"), ("口径可能不同的标签", "口径混用"), ("股权激励未报告", "股权激励没报，按0"),
         ("没有单独披露股权激励", "股权激励没披露，按0"), ("没有单独列资本开支", "资本开支没披露，按0"), ("Yahoo 总市值倒推", "股数用备用来源"),
         ("改用倒推股数", "股数是倒推的"), ("股数口径可疑", "股数口径可疑"), ("不像拆股", "刚分拆过业务"), ("去年同期的数被改过", "业务口径变过"), ("资产负债表日", "资产负债表日期不一致")]


def data_marks(rec: dict) -> list[str]:
    out = []
    for f in rec.get("flags") or []:
        for key, mark in MARKS:
            if key in f and mark not in out:
                out.append(mark)
    if "可能不全" in (rec.get("debt_method") or "") and "负债可能不全" not in out:
        out.append("负债可能不全")
    return out


NOTE_MARKS = {"净利润比前两年高很多，可能含一次性收益": "净利润可能含一次性收益", "历史比较只用了一个比率": "历史比较只用了一个比率"}


def _gate1_at(r: dict, drop: float) -> bool:
    """股价跌 drop 之后，①（没有历史的用②）过不过70分位。财务数字不变，同行的价格也不变。"""
    mcap, ev = r["_mcap"], r.get("_ev")
    no_hist = r["s1"] is None
    s = []
    for name in (METHOD_RATIOS[r["method"]] if no_hist else r["_used"]):
        now = r.get(f"r_{name}")
        series = (r.get("_peer_vals") or {}).get(name) if no_hist else [v for _, v, _ in r["_ratio_hist"][name]]
        if now is None or not series:
            continue
        base = ev if name.endswith("_ev") else mcap
        left = base - mcap * drop
        cur = float("inf") if left <= 0 and now > 0 else float("-inf") if left <= 0 else now * base / left
        s.append(percentile(series, cur))
    return bool(s) and sum(s) / len(s) >= GATE1


def needed_drop(r: dict) -> tuple[float | None, str]:
    """股价要再跌多少，①③两道门槛才都过。返回 (跌幅, 卡在哪一道)；跌90%也过不了就返回 None。"""
    top = r.get("_max_mcap3")
    why = [n for n, ok in (("①", r["pass1"]), ("③", r["pass3"])) if not ok]
    if top is None or not r.get("_mcap"):
        return None, "".join(why)
    d3 = max(0.0, 1 - top / r["_mcap"])
    for i in range(int(MAX_DROP / STEP) + 1):
        d = i * STEP
        if d + 1e-12 >= d3 and _gate1_at(r, d):
            return d, "".join(why)
    return None, "".join(why)


def build(results: list[dict], records: list[dict]) -> list[dict]:
    """给每家公司定归类（bucket），附红旗、数据标记、观察表的价位。返回按代码排的列表（就是传进来的 results，加了字段）。"""
    recs = {r["ticker"]: r for r in records}
    ranked = []
    for r in results:
        rec = recs[r["ticker"]]
        flags = rf.check(rec, r) if r["status"] == "可估" else {}
        r["_flags"] = flags
        r["flags_lit"], r["flags_unknown"] = rf.lit(flags), rf.unknown(flags)
        r["marks"] = data_marks(rec) + [NOTE_MARKS[n] for n in r.get("notes") or [] if n in NOTE_MARKS]
        r["new_results"] = rec.get("new_results_8k") or ""
        r["market_cap"], r["ai_related"] = rec.get("market_cap"), ind.ai_related(r["ticker"], r.get("sub_industry") or "")
        r["rank"], r["drop_needed"], r["price_needed"], r["stuck_at"] = None, None, None, ""
        if r["status"] != "可估":
            r["bucket"], r["bucket_reason"] = SKIP, r.get("reason") or r["status"]
        elif not r["pass_both"]:
            r["bucket"] = WATCH
            r["drop_needed"], r["stuck_at"] = needed_drop(r)
            if r["drop_needed"] is not None and rec.get("price") is not None:
                r["price_needed"] = rec["price"] / PRICE_UNIT.get(r["ticker"], 1.0) * (1 - r["drop_needed"])
            r["bucket_reason"] = "没过门槛" + r["stuck_at"]
        elif len(r["flags_lit"]) > rf.MAX_FLAGS:
            r["bucket"], r["bucket_reason"] = TRAP, f"{len(r['flags_lit'])}面红旗：" + "、".join(r["flags_lit"])
        elif len(r["flags_unknown"]) > rf.MAX_UNKNOWN:
            r["bucket"], r["bucket_reason"] = SKIP, "红旗无法判断：" + "、".join(r["flags_unknown"])
        elif r["score"] is None:
            r["bucket"], r["bucket_reason"] = SKIP, "同行太少，排不了名"
        else:
            r["bucket"], r["bucket_reason"] = CAND, ""
            ranked.append(r)
        if r["ai_related"]:
            r.update(ai_growth.assess(r))
    ranked.sort(key=lambda r: (-r["score"], r["ticker"]))
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
        if i > TOP_N:
            r["bucket"], r["bucket_reason"] = BACKUP, f"过了全部条件，综合分排第{i}，不在前{TOP_N}名"
    return results


def pick(results: list[dict], bucket: str) -> list[dict]:
    out = [r for r in results if r.get("bucket") == bucket]
    if bucket == WATCH:
        return sorted(out, key=lambda r: (r["drop_needed"] is None, r["drop_needed"] or 0, r["ticker"]))
    if bucket in (CAND, BACKUP):
        return sorted(out, key=lambda r: r["rank"])
    if bucket == TRAP:
        return sorted(out, key=lambda r: (-(r["score"] or 0), r["ticker"]))
    return sorted(out, key=lambda r: r["ticker"])


# ---------- 跟上一期比 ----------

def previous(archive: Path, as_of: dt.date, name: str = "candidates.csv") -> tuple[str, dict[str, dict]] | None:
    """存档里最近一期（早于今天）的名单：(日期, {代码: 那一行})。"""
    days = sorted(p.parent.name for p in archive.glob(f"*/{name}") if p.parent.name < as_of.isoformat())
    if not days:
        return None
    with (archive / days[-1] / name).open(encoding="utf-8") as fh:
        return days[-1], {row["ticker"]: row for row in csv.DictReader(fh)}


def changes(results: list[dict], prev: tuple[str, dict] | None, members: set[str]) -> list[dict]:
    if prev is None:
        return []
    old = prev[1]
    now = {r["ticker"]: r for r in results}
    cur = pick(results, CAND)
    out = [{"ticker": r["ticker"], "name": r["name"], "change": "新进", "reason": f"综合分第{r['rank']}"} for r in cur if r["ticker"] not in old]
    keep = {r["ticker"] for r in cur}
    for t, row in old.items():
        if t in keep:
            continue
        if t not in members or t not in now:
            why = "被调出标普500"
        else:
            r = now[t]
            why = {WATCH: "不再过门槛" + r["stuck_at"], BACKUP: f"综合分掉到第{r['rank']}", TRAP: r["bucket_reason"],
                   SKIP: r["bucket_reason"]}.get(r["bucket"], r["bucket_reason"])
        out.append({"ticker": t, "name": row.get("name", ""), "change": "退出", "reason": why})
    return out


def ai_changes(results: list[dict], prev: tuple[str, dict] | None, members: set[str]) -> list[dict]:
    """AI成长名单跟上一期比：新进、退出、换档。"""
    if prev is None:
        return []
    old, now = prev[1], {r["ticker"]: r for r in results}
    out = []
    for r in ai_growth.picked(results):
        was = old.get(r["ticker"])
        if was is None:
            out.append({"ticker": r["ticker"], "name": r["name"], "change": "新进", "reason": r["ai_tier"]})
        elif was.get("ai_tier") != r["ai_tier"]:
            out.append({"ticker": r["ticker"], "name": r["name"], "change": "换档", "reason": f"{was.get('ai_tier')} → {r['ai_tier']}"})
    for t, row in old.items():
        r = now.get(t)
        if t not in members or r is None:
            out.append({"ticker": t, "name": row.get("name", ""), "change": "退出", "reason": "被调出标普500"})
        elif not r.get("ai_tier"):
            out.append({"ticker": t, "name": r["name"], "change": "退出", "reason": r.get("ai_reason") or "不再算 AI 相关"})
    return out


# ---------- 写文件 ----------

HEAD = [("rule_version", "规则版本"), ("run_date", "日期")]
CAND_COLS = ["rank", "ticker", "name", "sector", "sub_industry", "method", "score", "s1", "rate_ok", "s2", "peer_level", "implied_growth",
             "implied_return", "p3", "flags", "flags_unknown", "marks", "new_results", "norm_method", "period_end", "market_cap", "notes"]
WATCH_COLS = ["ticker", "name", "sector", "ai_related", "drop_needed", "price_needed", "stuck_at", "s1", "s2", "p3", "implied_growth",
              "implied_return", "flags", "norm_method", "period_end", "market_cap", "notes"]
AI_COLS = ["ticker", "name", "sub_industry", "ai_tier", "ai_reason", "ai_required", "ai_own", "ai_yoy", "ai_cagr", "ai_drop", "s1", "flags",
           "flags_unknown", "marks", "new_results", "bucket", "period_end", "market_cap"]
SKIP_COLS = ["ticker", "name", "sector", "method", "bucket_reason", "flags", "period_end", "market_cap"]


def _cell(r: dict, c: str):
    if c == "flags":
        return rf.describe(r.get("_flags") or {})
    if c == "rate_ok":
        return "是" if r.get("pass_both_adj") else "否"
    if c == "ai_related":
        return "是" if r.get(c) else ""
    v = r.get(c)
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        return "；".join(str(x) for x in v)
    if isinstance(v, float):
        return f"{v:.0f}" if abs(v) >= 1e6 else f"{v:.4g}"
    return v


def write_lists(folders: list[Path], results: list[dict], chg: list[dict], as_of: dt.date, ai_chg: list[dict] | None = None) -> None:
    ai_in = ai_growth.picked(results)
    ai_out = sorted((r for r in results if r.get("ai_related") and not r.get("ai_tier")), key=lambda r: r["ticker"])
    for folder in folders:
        folder.mkdir(parents=True, exist_ok=True)
        for name, rows, cols in (("candidates.csv", pick(results, CAND) + pick(results, BACKUP), ["bucket"] + CAND_COLS),
                                 ("traps.csv", pick(results, TRAP), CAND_COLS[1:]),
                                 ("ai_growth.csv", ai_in, AI_COLS), ("ai_others.csv", ai_out, AI_COLS),
                                 ("watchlist.csv", pick(results, WATCH), WATCH_COLS),
                                 ("not_applicable.csv", pick(results, SKIP), SKIP_COLS)):
            if name == "candidates.csv":
                rows = [r for r in rows if r["bucket"] == CAND]
                cols = CAND_COLS
            with (folder / name).open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow([k for k, _ in HEAD] + cols)
                for r in rows:
                    w.writerow([RULE_VERSION, as_of.isoformat()] + [_cell(r, c) for c in cols])
        with (folder / "changes.csv").open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["rule_version", "run_date", "list", "ticker", "name", "change", "reason"])
            for label, items in (("候选", chg), ("AI成长", ai_chg or [])):
                for c in items:
                    w.writerow([RULE_VERSION, as_of.isoformat(), label, c["ticker"], c["name"], c["change"], c["reason"]])


def _p(x, d=0) -> str:
    return "—" if x is None else f"{x:.{d}f}"


def _pc(x, d=1) -> str:
    return "—" if x is None else f"{100 * x:.{d}f}%"


def _growth(r: dict) -> str:
    if r.get("implied_return") is not None:
        return f"长期回报率{_pc(r['implied_return'])}"
    return f"每年{_pc(r.get('implied_growth'))}"


def _ai_section(results: list[dict], ai_chg: list[dict]) -> list[str]:
    L = ["", "## AI成长名单（单独的标准，不跟候选混排）", "",
         "看的是股价要求的增长，公司做不做得到，不是便不便宜。粗略回放没看出它比一般AI股更好，只用来找值得研究的公司。", "",
         "| 公司 | 档 | 股价要求每年增长 | 自己的增速 | 最近一年 | 3年平均 | 比自己历史便宜 | 红旗 | 数据标记 |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in ai_growth.picked(results):
        marks = "；".join(r["marks"] + ([f"新业绩未入账（{r['new_results']}）"] if r["new_results"] else [])
                         + ([f"无法判断：{'、'.join(r['flags_unknown'])}"] if r["flags_unknown"] else [])
                         + (["也在普通候选里"] if r["bucket"] == CAND else [])) or "无"
        s1 = f"{r['s1']:.0f}%" if r["s1"] is not None else "无历史比较"
        L.append(f"| {r['ticker']} {r['name']} | {r['ai_tier']} | {_pc(r['ai_required'])} | {_pc(r['ai_own'], 0)} | {_pc(r['ai_yoy'], 0)} | "
                 f"{_pc(r['ai_cagr'], 0)} | {s1} | {rf.describe(r['_flags']) or '无'} | {marks} |")
    if ai_chg:
        L += ["", "跟上一期比：" + "；".join(f"{c['ticker']} {c['change']}（{c['reason']}）" for c in ai_chg)]
    rest = [r for r in results if r.get("ai_related") and not r.get("ai_tier")]
    near = sorted((r for r in rest if r.get("ai_drop") is not None), key=lambda r: (r["ai_drop"], r["ticker"]))
    L += ["", f"### 其余AI相关（{len(rest)} 家）", "",
          "增长达标、但没进名单的：", "", "| 公司 | 没进的原因 | 股价要求每年增长 | 自己的增速 | 按AI标准还要跌 | 按普通标准还要跌 | 红旗 |", "| --- | --- | --- | --- | --- | --- | --- |"]
    for r in near:
        usual = _pc(r["drop_needed"]) if r["drop_needed"] is not None else ("已在候选" if r["bucket"] == CAND else "跌90%也不过" if r["bucket"] == WATCH else r["bucket"])
        L.append(f"| {r['ticker']} {r['name']} | {r['ai_reason']} | {_pc(r['ai_required'])} | {_pc(r['ai_own'], 0)} | "
                 f"{_pc(r['ai_drop'])} | {usual} | {rf.describe(r['_flags']) or '无'} |")
    groups: dict[str, list[str]] = {}
    for r in sorted((r for r in rest if r.get("ai_drop") is None), key=lambda r: r["ticker"]):
        groups.setdefault(r["ai_reason"], []).append(r["ticker"])
    L += ["", "其它："] + [f"- {why}：{'、'.join(ts)}" for why, ts in sorted(groups.items(), key=lambda kv: -len(kv[1]))]
    return L


def summary(results: list[dict], chg: list[dict], prev: tuple[str, dict] | None, as_of: dt.date, universe_notes: list[str],
            ai_chg: list[dict] | None = None) -> str:
    cand, back, trap, watch, skip = (pick(results, b) for b in (CAND, BACKUP, TRAP, WATCH, SKIP))
    L = [f"# 候选名单 {as_of.isoformat()}（规则版本 {RULE_VERSION}）", "",
         "**规则未经回测，只当参考，不是买卖建议。**", "",
         f"候选 {len(cand)} 家，候补 {len(back)} 家，AI成长名单 {len(ai_growth.picked(results))} 家，疑似价值陷阱 {len(trap)} 家，观察 {len(watch)} 家，暂不适用 {len(skip)} 家。", "",
         "## 候选", "", "| 排名 | 公司 | 行业 | 综合分 | 比自己历史便宜 | 算上利率也便宜 | 比同行便宜 | 市场默认的增长 | 做到过的比例 | 红旗 | 数据标记 |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in cand:
        s1 = f"{r['s1']:.0f}%" if r["s1"] is not None else "无历史比较"
        marks = "；".join(r["marks"] + ([f"新业绩未入账（{r['new_results']}）"] if r["new_results"] else [])
                         + ([f"无法判断：{'、'.join(r['flags_unknown'])}"] if r["flags_unknown"] else [])) or "无"
        L.append(f"| {r['rank']} | {r['ticker']} {r['name']} | {r['sub_industry']} | {_p(r['score'])} | {s1} | {'是' if r['pass_both_adj'] else '否'} | "
                 f"{_p(r['s2'])}% | {_growth(r)} | {_pc(r['p3'], 0)} | {rf.describe(r['_flags']) or '无'} | {marks} |")
    if back:
        L += ["", "候补（过了全部条件，排在20名以后）：" + "、".join(f"{r['ticker']}（{_p(r['score'])}）" for r in back)]
    L += _ai_section(results, ai_chg or [])
    L += ["", "## 候选跟上一期比", ""]
    if prev is None:
        L.append("第一期，没有上一期。")
    elif not chg:
        L.append(f"跟 {prev[0]} 那期相同。")
    else:
        L += [f"上一期 {prev[0]}。", "", "| 公司 | 变化 | 原因 |", "| --- | --- | --- |"]
        L += [f"| {c['ticker']} {c['name']} | {c['change']} | {c['reason']} |" for c in chg]
    L += ["", "## 疑似价值陷阱（便宜，但有2面及以上红旗）", "", "| 公司 | 综合分 | 红旗 |", "| --- | --- | --- |"]
    L += [f"| {r['ticker']} {r['name']} | {_p(r['score'])} | {rf.describe(r['_flags'])} |" for r in trap]
    L += ["", "## 观察表：离普通门槛最近的20家", "", "价位是按现在的财务数字算出来的门槛，不是行情；出了新财报会变。过了价位还要再看红旗。", ""]
    row = lambda r: (f"| {r['ticker']} {r['name']} | {_pc(r['drop_needed'])} | {_p(r['price_needed'], 1)} | {r['stuck_at']} | "  # noqa: E731
                     f"{_growth(r)} | {rf.describe(r['_flags']) or '无'} |")
    head = ["| 公司 | 还要跌 | 跌到（美元） | 卡在 | 市场默认的增长 | 红旗 |", "| --- | --- | --- | --- | --- | --- |"]
    L += head + [row(r) for r in [x for x in watch if x["drop_needed"] is not None][:20]]
    L += ["", "## 暂不适用", ""] + [f"- {r['ticker']} {r['name']}：{r['bucket_reason']}" for r in skip]
    if universe_notes:
        L += ["", "## 成分股名单", ""] + [f"- {n}" for n in universe_notes]
    return "\n".join(L) + "\n"

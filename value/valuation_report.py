"""估值结果写文件：总表（CSV，每份带规则版本号）、一页分布摘要（md）。股价不写。"""
from __future__ import annotations

import csv
import datetime as dt
from collections import Counter
from pathlib import Path

from .valuation import GATE1, GATE3, RULE_VERSION

COLS = ["ticker", "name", "sector", "sub_industry", "method", "status", "reason", "period_end", "cyclical", "norm_method", "ai_peak",
        "s1", "s1_adj", "s1_used", "s2", "peer_level", "peer_count", "implied_growth", "p3", "implied_return", "own_return_median",
        "discount_rate", "pass1", "pass1_adj", "pass3", "pass_both", "pass_both_adj", "score",
        "r_op_ev", "r_op_mcap", "r_fcf_mcap", "r_ni_mcap", "r_tbv_mcap", "r_bv_mcap", "r_ffo_mcap",
        "margin_now", "margin_median", "margin_pctl", "quarters_above", "norm_op", "norm_op_cons", "norm_op_relax", "norm_cash",
        "cash_quality", "cash_flag", "bucket", "bucket_reason", "rank", "flags_lit", "flags_unknown", "marks", "notes"]


def _fmt(v):
    if isinstance(v, bool) or v is None:
        return "" if v is None else str(v)
    if isinstance(v, float):
        return f"{v:.0f}" if abs(v) >= 1e6 else f"{v:.4g}"
    return "；".join(v) if isinstance(v, list) else v


def write_csv(path: Path, results: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(COLS + ["rule_version"])
        for r in sorted(results, key=lambda r: r["ticker"]):
            w.writerow([_fmt(r.get(c)) for c in COLS] + [RULE_VERSION])


def write_ratio_history(path: Path, results: list[dict]) -> None:
    """每家公司每个季度末的比率（%）和当时的美债利率，只在测试分支写，用来看分布。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["ticker", "ratio", "end", "value", "tsy10y"])
        for r in results:
            for name, pts in r.get("_ratio_hist", {}).items():
                for end, v, t in pts:
                    w.writerow([r["ticker"], name, end, f"{v:.4g}", "" if t is None else f"{t:.2f}"])


def summary_md(results: list[dict], params: dict, as_of: dt.date) -> str:
    ok = [r for r in results if r["status"] == "可估"]
    st = Counter(r["status"] for r in results)
    lines = [f"# 估值试算 {as_of.isoformat()}（规则版本 {RULE_VERSION}）", "",
             "**规则未经回测。这一页是全部公司的分布，名单见 candidates.md。**", "",
             f"- 能估的 {len(ok)} 家，共 {len(results)} 家（" + "，".join(f"{k} {v}" for k, v in st.items()) + "）",
             f"- 10年期美债 {100 * params['rf']:.2f}%；股权风险溢价 {params['erp_pct']:.2f}%（{params['erp_date']}）；"
             f"物价倍数 {params['cpi_factor']}" + (f"；沿用旧值：{'、'.join(params['used_saved'])}" if params["used_saved"] else ""), "",
             "| 便宜度（①） | 不减利率 | 减利率 |", "| --- | --- | --- |"]
    for lo, hi in ((0, 10), (10, 30), (30, 50), (50, 70), (70, 90), (90, 101)):
        a = sum(1 for r in ok if r["s1"] is not None and lo <= r["s1"] < hi)
        b = sum(1 for r in ok if r["s1_adj"] is not None and lo <= r["s1_adj"] < hi)
        lines.append(f"| {lo}到{min(hi, 100)}分位 | {a} | {b} |")
    g = lambda k: sum(1 for r in ok if r.get(k))  # noqa: E731
    lines += ["", f"- 过门槛①（≥{GATE1:.0f}分位）：不减利率 {g('pass1')} 家，减利率 {g('pass1_adj')} 家",
              f"- 过门槛③（同规模达成概率≥{GATE3:.0%}）：{g('pass3')} 家",
              f"- 两道都过：不减利率 {g('pass_both')} 家，减利率 {g('pass_both_adj')} 家", ""]
    return "\n".join(lines) + "\n"

"""从 SEC 申报历史（submissions）里取：最近一次定期报告的日期，以及会计异常类红旗。

红旗（第6节"会计异常"）：最近12个月内
- 延迟申报：NT 10-K / NT 10-Q
- 宣布旧财报不可靠（财报重述）：8-K 第 4.02 项
- 更换审计师：8-K 第 4.01 项

另外记下"新业绩未入账"：已经发了业绩公告（8-K 第 2.02 项），季报或年报还没交到 SEC。
"""
from __future__ import annotations

import datetime as dt

PERIODIC = {"10-K", "10-Q", "10-KT", "10-QT", "20-F", "40-F"}
NEXT_QUARTER_DAYS = 80   # 业绩公告要在最近报告期末至少80天之后才算下一季的（公司有时会就同一季补发公告）


def extract_filings(sub: dict | None, as_of: dt.date) -> dict:
    out = {"last_periodic_form": None, "last_periodic_filed": None, "last_periodic_report_date": None,
           "nt_filing_12m": None, "restatement_12m": None, "auditor_change_12m": None, "new_results_8k": None,
           "filing_events": None,
           "sic": None, "sic_description": None}
    if not sub:
        return out
    out["sic"] = sub.get("sic")
    out["sic_description"] = sub.get("sicDescription")
    recent = (sub.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    n = len(forms)
    dates = recent.get("filingDate") or [""] * n
    items = recent.get("items") or [""] * n
    reports = recent.get("reportDate") or [""] * n
    year_ago = as_of - dt.timedelta(days=365)
    nt = restate = auditor = False
    results: list[dt.date] = []
    events: list[str] = []
    last: tuple | None = None
    for i in range(n):
        try:
            filed = dt.date.fromisoformat(dates[i])
        except (ValueError, TypeError, IndexError):
            continue
        if filed > as_of:
            continue
        form = forms[i] or ""
        if form in PERIODIC and (last is None or filed > last[1]):
            last = (form, filed, reports[i] if i < len(reports) else "")
        if filed >= year_ago:
            if form.startswith("NT 10-K") or form.startswith("NT 10-Q"):
                nt = True
                events.append(f"{dates[i]} 延迟申报（{form}）")
            if form.startswith("8-K"):
                its = str(items[i] if i < len(items) else "")
                restate = restate or "4.02" in its
                auditor = auditor or "4.01" in its
                events += [f"{dates[i]} {cn}" for code, cn in (("4.02", "宣布旧财报不可靠"), ("4.01", "更换审计师")) if code in its]
                if "2.02" in its:
                    results.append(filed)
    out["filing_events"] = "；".join(sorted(events)) or None
    if last is not None:
        out["last_periodic_form"], filed, report = last
        out["last_periodic_filed"] = filed.isoformat()
        out["last_periodic_report_date"] = report or None
        if report:
            nxt = dt.date.fromisoformat(report) + dt.timedelta(days=NEXT_QUARTER_DAYS)
            newer = [d for d in results if d > filed and d >= nxt]
            if newer:
                out["new_results_8k"] = max(newer).isoformat()
    out["nt_filing_12m"], out["restatement_12m"], out["auditor_change_12m"] = nt, restate, auditor
    return out

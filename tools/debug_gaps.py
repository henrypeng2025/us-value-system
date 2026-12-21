"""调试：缺资本开支或股权激励的公司，实际用的是哪些标签。只在测试分支运行。

用法：python tools/debug_gaps.py capex:ABNB,CI,... sbc:XOM,SO,... dims:CMS,FCX,...
dims：在最近一份 10-K 和两份 10-Q 原文里，列出名字像资本开支的全部数字，包括带维度的（写出维度）。
对每家公司：
1) companyfacts 里名字相关、近500天有申报的 us-gaap 标签，各列最近几条；
2) 最近一份 10-K 和最近两份 10-Q 的 XBRL 原文里，名字相关的全部标签（含公司自定义标签），
   只列不带维度的、2025年以后结束的期间。
"""
from __future__ import annotations

import datetime as dt
import io
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from value.common import http_get  # noqa: E402
from value.config import PREDECESSOR_CIKS, SP500_LIST_URL  # noqa: E402
from value.sec import SecClient  # noqa: E402
from value.xbrl import ARCHIVE, parse_instance, pick_instance  # noqa: E402

PATTERNS = {
    "capex": re.compile(r"Capital|Expenditure|Additions|Construction|PaymentsTo|PaymentsFor|PurchaseOf|PurchasesOf"
                        r"|PropertyPlant|Equipment|Software|ProductiveAssets", re.I),
    "sbc": re.compile(r"ShareBased|StockBased|StockCompensation|StockOption|RestrictedStock|EquityCompensation"
                      r"|IncentiveCompensation|CompensationExpense|CompensationCost|PerformanceShare|ShareAward"
                      r"|EquityAward|LongTermIncentive|StockAward|StockPlan", re.I),
}
DROP = re.compile(r"Dividend|Repurchase|Treasury|IncomeTax|DeferredTax|Repayment|ProceedsFrom|Redemption"
                  r"|PaymentsOfDebt|PaymentsOfFinancing|PaymentsForRepurchase|Tier1|RiskBased|Accumulated"
                  r"|AdditionalPaidInCapital|WorkingCapital|Capitalization|CapitalStock|PaidInCapital", re.I)


def fmt(v: float) -> str:
    return f"{v:,.0f}"


def companyfacts_lines(client: SecClient, ciks: list[int], pat: re.Pattern, since: str) -> list[str]:
    out = []
    for cik in ciks:
        gaap = (client.companyfacts(cik) or {}).get("facts", {}).get("us-gaap", {})
        for tag, node in sorted(gaap.items()):
            if not pat.search(tag) or DROP.search(tag):
                continue
            items = [it for u in node.get("units", {}).values() for it in u
                     if it.get("filed", "") >= since and it.get("start")]
            if not items:
                continue
            items.sort(key=lambda it: (it["end"], it.get("start", ""), it.get("filed", "")))
            out.append(f"  [cf {cik}] {tag}: {len(items)} 条，最近：")
            for it in items[-4:]:
                out.append(f"      {it.get('start')}~{it['end']} {fmt(it['val'])} {it.get('form')} {it.get('filed')}")
    return out


def instance_lines(client: SecClient, cik: int, accn: str, form: str, filed: str, pat: re.Pattern) -> list[str]:
    folder = accn.replace("-", "")
    base = ARCHIVE.format(cik=int(cik), folder=folder)
    idx = client.get_json(base + "index.json")
    names = [i.get("name", "") for i in ((idx or {}).get("directory") or {}).get("item", [])]
    inst = pick_instance(names)
    if not inst:
        return [f"  [{form} {filed}] 找不到 XBRL 原文"]
    data = client.get_bytes(base + inst)
    if not data:
        return [f"  [{form} {filed}] 原文下载失败"]
    parsed = parse_instance(data, form, filed, accn, keep_all=True)
    rows = []
    for taxo, tags in parsed.get("facts", {}).items():
        for tag, node in tags.items():
            if not pat.search(tag) or DROP.search(tag):
                continue
            for unit, items in node.get("units", {}).items():
                if unit != "USD":
                    continue
                for it in items:
                    if it.get("start") and it["end"] >= "2025-01-01":
                        rows.append((taxo, tag, it["start"], it["end"], it["val"]))
    rows.sort(key=lambda r: (r[0] != "us-gaap", r[1], r[3], r[2]))
    out = [f"  [{form} {filed} 原文] {len(rows)} 条"]
    for taxo, tag, s, e, v in rows[:45]:
        out.append(f"      {taxo}:{tag} {s}~{e} {fmt(v)}")
    if len(rows) > 45:
        out.append(f"      ……还有 {len(rows) - 45} 条")
    return out


XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
CAPEX_WIDE = re.compile(r"Capital|Expenditure|Additions|Construction|PaymentsTo|PaymentsFor|PurchaseOf|PurchasesOf"
                        r"|PropertyPlant|Equipment|Software|ProductiveAssets|Turnaround", re.I)
CAPEX_SKIP = re.compile(r"Dividend|Repurchase|Treasury|IncomeTax|DeferredTax|Securities|Investments?$|Business"
                        r"|Restructuring|Legal|Pension|Tier1|PaidInCapital|WorkingCapital|Amortization|Depreciation"
                        r"|Impairment|GainLoss|Accumulated|Lease(Liabilit|Obligation)", re.I)


def dims_lines(client: SecClient, cik: int, accn: str, form: str, filed: str) -> list[str]:
    import xml.etree.ElementTree as ET
    folder = accn.replace("-", "")
    base = ARCHIVE.format(cik=int(cik), folder=folder)
    idx = client.get_json(base + "index.json")
    names = [i.get("name", "") for i in ((idx or {}).get("directory") or {}).get("item", [])]
    inst = pick_instance(names)
    data = client.get_bytes(base + inst) if inst else None
    if not data:
        return [f"  [{form} {filed}] 原文没拿到"]
    root = ET.fromstring(data)
    ctx = {}
    for c in root.iter(f"{{{XBRLI}}}context"):
        per = c.find(f"{{{XBRLI}}}period")
        s, e = per.find(f"{{{XBRLI}}}startDate"), per.find(f"{{{XBRLI}}}endDate")
        if s is None or e is None:
            continue
        dims = []
        for holder in (c.find(f"{{{XBRLI}}}entity"), c):
            seg = holder.find(f"{{{XBRLI}}}segment") if holder is not None else None
            scen = holder.find(f"{{{XBRLI}}}scenario") if holder is not None else None
            for box in (seg, scen):
                if box is None:
                    continue
                for m in box:
                    dims.append(f"{m.get('dimension', '').split(':')[-1]}={(m.text or '').split(':')[-1]}")
        ctx[c.get("id")] = (s.text, e.text, ";".join(dims))
    rows = []
    for el in root:
        if not isinstance(el.tag, str) or not el.tag.startswith("{"):
            continue
        ns, local = el.tag[1:].split("}", 1)
        if not CAPEX_WIDE.search(local) or CAPEX_SKIP.search(local):
            continue
        c = ctx.get(el.get("contextRef"))
        if not c or c[1] < "2025-01-01" or el.text is None:
            continue
        try:
            v = float(el.text.strip())
        except ValueError:
            continue
        taxo = "us-gaap" if "fasb.org" in ns else "custom"
        rows.append((local, c[2], c[0], c[1], v, taxo))
    rows = sorted(set(rows), key=lambda r: (r[0], r[1], r[3], r[2]))
    out = [f"  [{form} {filed} 原文，含维度] {len(rows)} 条"]
    for local, dims, s, e, v, taxo in rows[:70]:
        out.append(f"      {taxo}:{local} [{dims or '无维度'}] {s}~{e} {fmt(v)}")
    if len(rows) > 70:
        out.append(f"      ……还有 {len(rows) - 70} 条")
    return out


def recent_periodic(sub: dict | None) -> list[tuple[str, str, str]]:
    recent = ((sub or {}).get("filings") or {}).get("recent") or {}
    forms, accns, dates = recent.get("form") or [], recent.get("accessionNumber") or [], recent.get("filingDate") or []
    k = [(accns[i], forms[i], dates[i]) for i in range(len(forms)) if forms[i] == "10-K"][:1]
    q = [(accns[i], forms[i], dates[i]) for i in range(len(forms)) if forms[i] == "10-Q"][:2]
    return sorted(k + q, key=lambda x: x[2], reverse=True)


def main(args: list[str]) -> int:
    raw = pd.read_csv(io.StringIO(http_get(SP500_LIST_URL).text))
    raw["yahoo"] = raw["Symbol"].astype(str).str.replace(".", "-", regex=False)
    cik_of = dict(zip(raw["yahoo"], raw["CIK"]))
    client = SecClient()
    since = (dt.date.today() - dt.timedelta(days=500)).isoformat()
    for a in args:
        field, tickers = a.split(":", 1)
        if field == "dims":
            for t in tickers.split(","):
                cik = int(cik_of[t])
                print(f"===== dims {t} CIK {cik}")
                try:
                    for accn, form, filed in recent_periodic(client.submissions(cik)):
                        for line in dims_lines(client, cik, accn, form, filed):
                            print(line)
                except Exception as e:
                    print(f"  出错：{type(e).__name__} {str(e)[:200]}")
                sys.stdout.flush()
            continue
        pat = PATTERNS[field]
        for t in tickers.split(","):
            if t not in cik_of:
                print(f"===== {t}：不在成分股名单里")
                continue
            cik = int(cik_of[t])
            print(f"===== {field} {t} CIK {cik}")
            try:
                for line in companyfacts_lines(client, [cik] + PREDECESSOR_CIKS.get(cik, []), pat, since):
                    print(line)
                for accn, form, filed in recent_periodic(client.submissions(cik)):
                    for line in instance_lines(client, cik, accn, form, filed, pat):
                        print(line)
            except Exception as e:  # 调试工具：一家出错不影响别家
                print(f"  出错：{type(e).__name__} {str(e)[:200]}")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

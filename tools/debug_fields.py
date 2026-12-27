"""调试：①有息负债可能没取全的公司，实际用的是哪些标签；②REITs 出售房产的收益用哪些标签；③分红、贷款损失准备缺数的。只在测试分支运行。"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.debug_gaps import XBRLI, recent_periodic  # noqa: E402
from value.facts import best_ttm  # noqa: E402
from value.sec import SecClient  # noqa: E402
from value.xbrl import ARCHIVE, pick_instance  # noqa: E402

DEBT = re.compile(r"Debt|NotesPayable|SeniorNotes|Borrowing|LoansPayable|CommercialPaper|LineOfCredit|CapitalLease|FinanceLeaseLiability", re.I)
DEBT_SKIP = re.compile(r"Securities|Receivable|Proceeds|Repay|Payments|Maturit|GainLoss|Amortiz|InterestRate|Unamortized|FairValue|Extinguish"
                       r"|Issuance|Cost|Expense|Undiscounted|Term$|Percent|Covenant|Capacity|RemainingBorrowing|Face", re.I)
GAIN = re.compile(r"(Gain|Loss).*(Sale|Dispos|RealEstate|Propert)|FundsFromOperations|Impairment.*RealEstate", re.I)
DIV = re.compile(r"Dividend", re.I)
PROV = re.compile(r"Provision.*(Loan|Credit|Lease)|CreditLossExpense", re.I)


def cf_tags(cf, pat, skip, since, instant, n=3):
    out = []
    for tag, node in sorted((cf or {}).get("facts", {}).get("us-gaap", {}).items()):
        if not pat.search(tag) or (skip and skip.search(tag)):
            continue
        items = [it for it in node.get("units", {}).get("USD", []) if it.get("end", "") >= since and bool(it.get("start")) != instant]
        if items:
            items.sort(key=lambda it: (it["end"], it.get("start") or "", it.get("filed", "")))
            out.append(f"  {tag}: " + " | ".join(f"{(it.get('start') or '')}~{it['end']} {it['val'] / 1e6:,.0f}" for it in items[-n:]))
    return out


def instance_debt(client, cik):
    import xml.etree.ElementTree as ET
    accn, form, filed = recent_periodic(client.submissions(cik))[0]
    base = ARCHIVE.format(cik=int(cik), folder=accn.replace("-", ""))
    idx = client.get_json(base + "index.json")
    inst = pick_instance([i.get("name", "") for i in ((idx or {}).get("directory") or {}).get("item", [])])
    data = client.get_bytes(base + inst) if inst else None
    if not data:
        return ["  原文没拿到"]
    root = ET.fromstring(data)
    ctx = {}
    for c in root.iter(f"{{{XBRLI}}}context"):
        i = c.find(f"{{{XBRLI}}}period/{{{XBRLI}}}instant")
        if i is None:
            continue
        dims = [f"{m.get('dimension', '').split(':')[-1]}={(m.text or '').split(':')[-1]}" for m in c.iter() if m.get("dimension")]
        ctx[c.get("id")] = (i.text, ";".join(dims))
    last = max((v[0] for v in ctx.values() if v[0] <= filed), default="")
    rows = set()
    for el in root:
        if not isinstance(el.tag, str) or "}" not in el.tag:
            continue
        ns, local = el.tag[1:].split("}", 1)
        c = ctx.get(el.get("contextRef"))
        if c is None or not DEBT.search(local) or DEBT_SKIP.search(local) or not el.text:
            continue
        try:
            v = float(el.text)
        except ValueError:
            continue
        if c[0] >= (dt.date.fromisoformat(last) - dt.timedelta(days=75)).isoformat() and abs(v) >= 1e8 and c[1].count("=") <= 1:
            rows.add((local, c[1], c[0], round(v / 1e6), "" if "fasb" in ns else "自定义"))
    return [f"  [{form} {filed}] " + " ".join(str(x) for x in r) for r in sorted(rows)][:60]


def main() -> int:
    f = pd.read_csv(Path(__file__).resolve().parents[1] / "data" / "latest" / "fundamentals.csv")
    client = SecClient()
    today = dt.date.today()
    since = (today - dt.timedelta(days=200)).isoformat()
    print("##### ① 有息负债跟利息对不上")
    for r in f.itertuples():
        if r.sector == "Financials":
            continue
        cf = client.companyfacts(int(r.cik))
        gaap = (cf or {}).get("facts", {}).get("us-gaap", {})
        paid = best_ttm(gaap, ["InterestPaidNet", "InterestPaid"], "latest", None)
        paid = paid.value if paid is not None and (today - paid.end).days < 420 else None
        want = max(paid or 0, r.interest_ttm if r.interest_ttm == r.interest_ttm else 0)
        debt = r.debt if r.debt == r.debt else 0
        if want > 2e7 and want / 0.07 > debt + 0.03 * r.market_cap:
            print(f"== {r.ticker} 负债 {debt / 1e6:,.0f} 利息 {want / 1e6:,.0f} 市值 {r.market_cap / 1e6:,.0f} 方法 {r.debt_method}")
            for line in cf_tags(cf, DEBT, DEBT_SKIP, since, True):
                print(line)
            try:
                for line in instance_debt(client, int(r.cik)):
                    print(line)
            except Exception as e:  # noqa: BLE001
                print(f"  出错 {type(e).__name__}")
        sys.stdout.flush()
    print("##### ② REITs 出售收益、FFO")
    for r in f[f.sub_industry.str.contains("REIT")].itertuples():
        cf = client.companyfacts(int(r.cik))
        print(f"== {r.ticker}")
        for line in cf_tags(cf, GAIN, re.compile(r"Tax|Derivative|Securit|Extinguish|Debt|Swap|Hedg", re.I), since, False):
            print(line)
        for line in cf_tags(cf, DIV, re.compile(r"Preferred|PerShare|Tax|Stock$", re.I), since, False, 2):
            print("  分红" + line)
    print("##### ③ 银行贷款损失准备")
    for r in f[f.sub_industry.isin(["Diversified Banks", "Regional Banks", "Consumer Finance"])].itertuples():
        print(f"== {r.ticker}")
        for line in cf_tags(client.companyfacts(int(r.cik)), PROV, re.compile("Tax", re.I), since, False, 2):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

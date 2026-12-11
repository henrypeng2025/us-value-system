"""调试：查看几家公司在 SEC companyfacts 里最近的原始记录（只在测试分支运行，输出到 data/logs/debug_facts.txt）。

用法：python tools/debug_facts.py NEE AEP C ...
只打印期间、表格类型、申报日和标签名，不打印联系邮箱。
"""
from __future__ import annotations

import datetime as dt
import io
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from value.common import http_get  # noqa: E402
from value.config import SP500_LIST_URL  # noqa: E402
from value.sec import SecClient  # noqa: E402

TAGS = ["NetIncomeLoss", "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
        "EarningsPerShareDiluted", "NetCashProvidedByUsedInOperatingActivities"]


def main(tickers: list[str]) -> int:
    raw = pd.read_csv(io.StringIO(http_get(SP500_LIST_URL).text))
    raw["yahoo"] = raw["Symbol"].astype(str).str.replace(".", "-", regex=False)
    cik_of = dict(zip(raw["yahoo"], raw["CIK"]))
    client = SecClient()
    since = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    for t in tickers:
        cik = cik_of.get(t)
        print(f"===== {t} CIK {cik}")
        if cik is None:
            continue
        cf = client.companyfacts(int(cik)) or {}
        facts = cf.get("facts", {})
        print("taxonomies:", {k: len(v) for k, v in facts.items()})
        recent_forms = Counter()
        recent_tags = 0
        for taxo, tags in facts.items():
            for tag, node in tags.items():
                hit = False
                for unit, items in node.get("units", {}).items():
                    for it in items:
                        if it.get("filed", "") >= since:
                            recent_forms[(it.get("form"), it.get("filed"))] += 1
                            hit = True
                recent_tags += hit
        print("recent filings (form, filed) -> fact count:", sorted(recent_forms.items())[-12:])
        print("tags with recent facts:", recent_tags)
        gaap = facts.get("us-gaap", {})
        for tag in TAGS:
            node = gaap.get(tag)
            if not node:
                print(f"  {tag}: none")
                continue
            for unit, items in node.get("units", {}).items():
                rows = sorted((it for it in items if it.get("end", "") >= "2025-06-01"),
                              key=lambda it: (it.get("end", ""), it.get("filed", "")))[-10:]
                print(f"  {tag} [{unit}]")
                for it in rows:
                    print(f"     {it.get('start', '')}~{it.get('end')} {it.get('form')} fp={it.get('fp')} fy={it.get('fy')} "
                          f"filed={it.get('filed')} frame={it.get('frame', '')}")
        sub = client.submissions(int(cik)) or {}
        rec = (sub.get("filings") or {}).get("recent") or {}
        rows = [(f, d, r) for f, d, r in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("reportDate", []))
                if f in ("10-K", "10-Q", "10-K/A", "10-Q/A")][:6]
        print("  recent periodic filings:", rows)
        print("  isXBRL flags:", list(zip(rec.get("form", [])[:15], rec.get("isXBRL", [])[:15], rec.get("isInlineXBRL", [])[:15])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

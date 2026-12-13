"""调试：某几家公司实际在用哪些标签（含公司自定义标签）。只在测试分支运行。

用法：python tools/debug_tags.py NEE:Revenue|Capital|Payments CAT:Debt|Borrowing ...
对每家公司：列出 companyfacts 里名字匹配、近400天有申报的 us-gaap 标签和它最新一条；
再读它最近一份 10-Q/10-K 的 XBRL 原文，列出名字匹配的所有标签（含自定义）在最新期间的值。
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
from value.config import SP500_LIST_URL  # noqa: E402
from value.sec import SecClient  # noqa: E402
from value.xbrl import ARCHIVE, parse_instance, pick_instance  # noqa: E402


def main(args: list[str]) -> int:
    raw = pd.read_csv(io.StringIO(http_get(SP500_LIST_URL).text))
    raw["yahoo"] = raw["Symbol"].astype(str).str.replace(".", "-", regex=False)
    cik_of = dict(zip(raw["yahoo"], raw["CIK"]))
    client = SecClient()
    since = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    for a in args:
        if "=" in a and ":" not in a:
            # 形如 CMS=标签1,标签2：把这几个标签2024年以来的全部原始记录列出来
            t, tags = a.split("=", 1)
            cik = int(cik_of[t])
            gaap = (client.companyfacts(cik) or {}).get("facts", {}).get("us-gaap", {})
            print(f"===== {t} CIK {cik} 原始记录")
            for tag in tags.split(","):
                items = [it for u in gaap.get(tag, {}).get("units", {}).values() for it in u if it.get("end", "") >= "2024-01-01"]
                print(f"  {tag}: {len(items)} 条")
                for it in sorted(items, key=lambda it: (it.get("end", ""), it.get("start", ""), it.get("filed", ""))):
                    print(f"    {it.get('start', '')}~{it['end']} {it['val']:,.0f} {it.get('form')} {it.get('filed')}")
            continue
        t, pat = a.split(":", 1)
        rx = re.compile(pat)
        cik = int(cik_of[t])
        print(f"===== {t} CIK {cik} /{pat}/")
        cf = client.companyfacts(cik) or {}
        gaap = cf.get("facts", {}).get("us-gaap", {})
        for tag, node in sorted(gaap.items()):
            if not rx.search(tag):
                continue
            items = [it for u in node.get("units", {}).values() for it in u if it.get("filed", "") >= since]
            if not items:
                continue
            last = max(items, key=lambda it: (it.get("end", ""), it.get("filed", "")))
            print(f"  [gaap] {tag}: {last.get('start', '')}~{last['end']} {last['val']:,.0f} {last['form']} {last['filed']}")
        sub = client.submissions(cik) or {}
        rec = (sub.get("filings") or {}).get("recent") or {}
        for form, filed, accn in zip(rec.get("form", []), rec.get("filingDate", []), rec.get("accessionNumber", [])):
            if form in ("10-Q", "10-K"):
                base = ARCHIVE.format(cik=cik, folder=accn.replace("-", ""))
                idx = client.get_json(base + "index.json") or {}
                inst = pick_instance([i.get("name", "") for i in (idx.get("directory") or {}).get("item", [])])
                print(f"  latest {form} {filed} instance={inst}")
                if inst:
                    data = parse_instance(client.get_bytes(base + inst), form, filed, accn, keep_all=True)
                    for taxo, tags in data["facts"].items():
                        for tag, node in sorted(tags.items()):
                            if not rx.search(tag):
                                continue
                            items = [it for u in node["units"].values() for it in u]
                            last = max(items, key=lambda it: (it["end"], it.get("start", "")))
                            dur = f"{last.get('start', '')}~" if last.get("start") else ""
                            print(f"  [{taxo}] {tag}: {dur}{last['end']} {last['val']:,.0f}")
                break
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""折现率和基准率要用的公开参数：股权风险溢价、行业风险系数、物价倍数。

- 股权风险溢价、行业风险系数：Damodaran（纽约大学）公开网页。
- 物价倍数（2015年到现在）：美国 CPI，劳工统计局公开接口。
每次运行先联网取；取不到就用 data/reference/market_reference.json 里上次存的，并写明日期，绝不当成最新的。
"""
from __future__ import annotations

import datetime as dt
import io
import json
import re
from pathlib import Path

import pandas as pd

from .common import FetchLog, http_get

REF_FILE = Path(__file__).resolve().parents[1] / "data" / "reference" / "market_reference.json"
ERP_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/home.htm"
BETA_URL = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/Betas.html"
CPI_URL = "https://api.bls.gov/publicAPI/v1/timeseries/data/CUUR0000SA0"   # 美国劳工统计局，未季调 CPI-U，免密钥
CPI_2015 = 237.017   # 2015年平均（1982-84=100），劳工统计局公布


def _text(html: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html).replace("&nbsp;", " ").replace("\xa0", " ")
    return re.sub(r"\s+", " ", t)


def parse_erp(html: str) -> tuple[float, str]:
    """网页上"Implied ERP on December 1, 2026 = 4.62% (Trailing 12 month, with adjusted payout)"这一句。"""
    m = re.search(r"Implied ERP on\s+([A-Z][a-z]+ \d{1,2}, ?\d{4})\s*=\s*([\d.]+)\s*%", _text(html))
    if not m:
        raise ValueError("网页里找不到隐含股权风险溢价")
    v = float(m.group(2))
    if not 2.0 <= v <= 9.0:
        raise ValueError(f"股权风险溢价数值异常：{v}")
    return v, dt.datetime.strptime(m.group(1).replace(", ", ","), "%B %d,%Y").date().isoformat()


def parse_betas(html: str) -> dict[str, dict[str, float]]:
    for df in pd.read_html(io.StringIO(html)):
        d = df.copy()
        if not isinstance(d.columns[0], str) or "Industry" not in str(d.columns[0]):
            hit = [i for i in range(min(12, len(d))) if "Industry Name" in str(d.iloc[i, 0])]
            if not hit:
                continue
            d.columns = [str(x) for x in d.iloc[hit[0]]]
            d = d.iloc[hit[0] + 1:]
        cols = {re.sub(r"\s+", " ", str(c)).strip().lower(): c for c in d.columns}
        lev = next((c for k, c in cols.items() if k == "beta"), None)
        unl = next((c for k, c in cols.items() if k.startswith("unlevered beta corrected for cash")), None)
        if lev is None or unl is None:
            continue
        out = {}
        for _, r in d.iterrows():
            name = re.sub(r"\s+", " ", str(r.iloc[0])).strip()
            try:
                out[name] = {"levered": round(float(r[lev]), 4), "unlevered_cash": round(float(r[unl]), 4)}
            except (TypeError, ValueError):
                continue
        if len(out) >= 80:
            return out
    raise ValueError("网页里找不到行业风险系数表")


def parse_cpi(text: str) -> tuple[float, str]:
    """最近一个月的 CPI ÷ 2015年平均。"""
    data = json.loads(text)["Results"]["series"][0]["data"]
    pts = [(f"{d['year']}-{d['period'][1:]}", float(d["value"])) for d in data
           if d["period"].startswith("M") and d["period"] != "M13" and d["value"] not in ("-", "")]
    month, v = max(pts)
    f = v / CPI_2015
    if not 1.2 <= f <= 2.5:
        raise ValueError(f"物价倍数异常：{f}")
    return round(f, 4), month


def load_reference(log: FetchLog, path: Path = REF_FILE, fetch=None) -> dict:
    """返回参数；联网取到的写回文件（下次备用），没取到的沿用旧值并标 stale=True。"""
    fetch = fetch or (lambda u: http_get(u, timeout=60).text)
    ref = json.loads(path.read_text(encoding="utf-8"))
    ref["used_saved"] = []
    try:
        v, d = parse_erp(fetch(ERP_URL))
        ref["erp"] = {"value": v, "date": d, "variant": ref["erp"]["variant"]}
        log.add("股权风险溢价（Damodaran）", True, f"{v}%", d)
    except Exception as e:  # noqa: BLE001
        ref["used_saved"].append("股权风险溢价")
        log.add("股权风险溢价（Damodaran）", False, f"沿用 {ref['erp']['date']} 的值：{e!r}")
    try:
        b = parse_betas(fetch(BETA_URL))
        ref["betas"] = b
        log.add("行业风险系数（Damodaran）", True, f"{len(b)} 个行业")
    except Exception as e:  # noqa: BLE001
        ref["used_saved"].append("行业风险系数")
        log.add("行业风险系数（Damodaran）", False, f"沿用 {ref['betas_date']} 的值：{e!r}")
    try:
        v, d = parse_cpi(fetch(CPI_URL))
        ref["cpi_factor"] = {"value": v, "date": d, "note": "2015年平均到最新一个月的美国 CPI-U 倍数（劳工统计局）"}
        log.add("物价倍数（劳工统计局 CPI）", True, f"{v}", d)
    except Exception as e:  # noqa: BLE001
        ref["used_saved"].append("物价倍数")
        log.add("物价倍数（劳工统计局 CPI）", False, f"沿用旧值：{e!r}")
    save = {k: v for k, v in ref.items() if k != "used_saved"}
    path.write_text(json.dumps(save, ensure_ascii=False, indent=1), encoding="utf-8")
    return ref

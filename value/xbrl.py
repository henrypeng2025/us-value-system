"""SEC 的整理数据（companyfacts）有时缺最近的几份季报/年报（实测：不少公用事业、REIT 和个别大公司缺了 2026 年的季报）。
这时直接读那份申报自带的 XBRL 原文，取出不带维度的数字（也就是母公司合并报表的数字），补进来。

只补 10-K / 10-Q；只取 us-gaap 和 dei 两套标签；每家公司最多补 4 份。
"""
from __future__ import annotations

import datetime as dt
import xml.etree.ElementTree as ET

XBRLI = "http://www.xbrl.org/2003/instance"
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
PERIODIC = {"10-K", "10-Q"}
ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/"


def facts_accessions(cf: dict) -> set[str]:
    have = set()
    for tags in (cf or {}).get("facts", {}).values():
        for node in tags.values():
            for items in node.get("units", {}).values():
                for it in items:
                    if it.get("accn"):
                        have.add(it["accn"])
    return have


def missing_filings(sub: dict | None, cf: dict, as_of: dt.date, days: int = 400, limit: int = 4) -> list[dict]:
    """申报历史里有、整理数据里没有的近期 10-K/10-Q（只要带 XBRL 的）。"""
    if not sub:
        return []
    recent = (sub.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    n = len(forms)
    accns = recent.get("accessionNumber") or [""] * n
    dates = recent.get("filingDate") or [""] * n
    xbrl = recent.get("isXBRL") or [1] * n
    have = facts_accessions(cf)
    since = (as_of - dt.timedelta(days=days)).isoformat()
    out = []
    for i in range(n):
        if forms[i] not in PERIODIC or not dates[i] or dates[i] < since or dates[i] > as_of.isoformat():
            continue
        if accns[i] in have or not (xbrl[i] if i < len(xbrl) else 1):
            continue
        out.append({"accn": accns[i], "form": forms[i], "filed": dates[i]})
    out.sort(key=lambda x: x["filed"], reverse=True)
    return out[:limit]


def pick_instance(names: list[str]) -> str | None:
    for n in names:
        if n.endswith("_htm.xml"):
            return n
    skip = ("_cal.xml", "_def.xml", "_lab.xml", "_pre.xml")
    for n in names:
        if n.endswith(".xml") and n != "FilingSummary.xml" and not n.endswith(skip):
            return n
    return None


def _unit_name(u: ET.Element) -> str | None:
    def tail(m: str) -> str:
        return m.split(":")[-1].strip()

    div = u.find(f"{{{XBRLI}}}divide")
    if div is not None:
        num = [tail(m.text or "") for m in div.iter(f"{{{XBRLI}}}measure")]
        if len(num) == 2 and num[0] == "USD" and num[1] == "shares":
            return "USD/shares"
        return None
    ms = [tail(m.text or "") for m in u.iter(f"{{{XBRLI}}}measure")]
    if ms == ["USD"]:
        return "USD"
    if ms == ["shares"]:
        return "shares"
    return None


def parse_instance(data: bytes, form: str, filed: str, accn: str, keep_all: bool = False,
                   keep_dims: bool = False) -> dict:
    """把一份 XBRL 原文变成跟 companyfacts 一样的结构，只留不带维度的数字。

    keep_dims：同时留下带维度的数字，放在 "dims" 下，名字写成 标签[维度=成员;…]（只给逐家核对过的公司用）。
    """
    root = ET.fromstring(data)
    contexts: dict[str, tuple[str | None, str]] = {}
    dims_of: dict[str, str] = {}
    for ctx in root.iter(f"{{{XBRLI}}}context"):
        ent = ctx.find(f"{{{XBRLI}}}entity")
        if ent is None:
            continue
        seg, scen = ent.find(f"{{{XBRLI}}}segment"), ctx.find(f"{{{XBRLI}}}scenario")
        if seg is not None or scen is not None:
            if not keep_dims:
                continue
            members, typed = [], False
            for box in (seg, scen):
                for m in (box if box is not None else []):
                    dim = (m.get("dimension") or "").split(":")[-1]
                    mem = (m.text or "").strip().split(":")[-1]
                    if not dim or not mem:
                        typed = True
                    members.append(f"{dim}={mem}")
            if typed or not members:
                continue
            dims_of[ctx.get("id")] = ";".join(sorted(members))
        per = ctx.find(f"{{{XBRLI}}}period")
        if per is None:
            continue
        inst = per.find(f"{{{XBRLI}}}instant")
        if inst is not None and inst.text:
            contexts[ctx.get("id")] = (None, inst.text.strip())
            continue
        s, e = per.find(f"{{{XBRLI}}}startDate"), per.find(f"{{{XBRLI}}}endDate")
        if s is not None and e is not None and s.text and e.text:
            contexts[ctx.get("id")] = (s.text.strip(), e.text.strip())
    units = {u.get("id"): _unit_name(u) for u in root.iter(f"{{{XBRLI}}}unit")}

    out: dict = {"facts": {}}
    seen = set()
    for el in root:
        tag = el.tag
        if not isinstance(tag, str) or not tag.startswith("{"):
            continue
        ns, local = tag[1:].split("}", 1)
        if ns.startswith("http://fasb.org/us-gaap/"):
            taxo = "us-gaap"
        elif ns.startswith("http://xbrl.sec.gov/dei/"):
            taxo = "dei"
        elif keep_all:
            taxo = "custom"   # 公司自定义标签：只在调试时看，正式计算不用
        else:
            continue
        cref = el.get("contextRef")
        if cref not in contexts or el.get(XSI_NIL) == "true" or el.text is None:
            continue
        if cref in dims_of:
            taxo, local = "dims", f"{local}[{dims_of[cref]}]"
        unit = units.get(el.get("unitRef"))
        if unit is None:
            continue
        try:
            val = float(el.text.strip())
        except ValueError:
            continue
        start, end = contexts[cref]
        key = (taxo, local, unit, start, end)
        if key in seen:
            continue
        seen.add(key)
        item = {"end": end, "val": val, "filed": filed, "form": form, "accn": accn}
        if start:
            item["start"] = start
        out["facts"].setdefault(taxo, {}).setdefault(local, {"units": {}})["units"].setdefault(unit, []).append(item)
    return out


def fetch_missing(client, cik: int, sub: dict | None, cf: dict, as_of: dt.date) -> tuple[list[dict], list[str]]:
    """返回 (补来的数据, 补了哪些申报的说明)。"""
    found, notes = [], []
    for f in missing_filings(sub, cf, as_of):
        folder = f["accn"].replace("-", "")
        base = ARCHIVE.format(cik=int(cik), folder=folder)
        try:
            idx = client.get_json(base + "index.json")
            names = [i.get("name", "") for i in ((idx or {}).get("directory") or {}).get("item", [])]
            inst = pick_instance(names)
            if not inst:
                notes.append(f"{f['form']} {f['filed']} 找不到 XBRL 原文")
                continue
            data = client.get_bytes(base + inst)
            if not data:
                continue
            found.append(parse_instance(data, f["form"], f["filed"], f["accn"]))
            notes.append(f"{f['form']} {f['filed']}")
        except Exception as e:  # noqa: BLE001
            notes.append(f"{f['form']} {f['filed']} 读取失败：{type(e).__name__}")
    return found, notes

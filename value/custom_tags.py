"""个别公司的资本开支、股权激励不用标准标签（或分成几行报）：按逐家核对过的标签取数。

数据来源：SEC 整理数据（companyfacts）里的标准标签，加上这家公司最近一份年报和两份季报的 XBRL 原文
（原文里才有公司自定义标签）。同一期间几行都有才相加，缺一行就不算这个期间。
算出来的数放进一个虚拟标签（_custom_capex、_custom_sbc），之后照常算最近12个月。
名单和标签在 config.CUSTOM_FLOW_TAGS，每一项都是看过这家公司申报原文后才加的。
"""
from __future__ import annotations

from .xbrl import ARCHIVE, parse_instance, pick_instance

VIRTUAL = "_custom_{field}"


def recent_filings(subs: list[tuple[int, dict | None]]) -> list[dict]:
    """几份申报历史里（含前身公司，传入 (CIK, 申报历史)）：最近一份 10-K 和最近两份 10-Q。"""
    rows = []
    for cik, sub in subs:
        recent = ((sub or {}).get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        accns = recent.get("accessionNumber") or []
        dates = recent.get("filingDate") or []
        for i in range(len(forms)):
            if forms[i] in ("10-K", "10-Q") and i < len(accns) and i < len(dates):
                rows.append({"cik": cik, "form": forms[i], "accn": accns[i], "filed": dates[i]})
    rows.sort(key=lambda r: r["filed"], reverse=True)
    k = [r for r in rows if r["form"] == "10-K"][:1]
    q = [r for r in rows if r["form"] == "10-Q"][:2]
    return k + q


def fetch_instances(client, filings: list[dict]) -> tuple[list[dict], list[str]]:
    """读这几份申报的 XBRL 原文（保留公司自定义标签）。"""
    parsed, notes = [], []
    for f in filings:
        base = ARCHIVE.format(cik=int(f["cik"]), folder=f["accn"].replace("-", ""))
        try:
            idx = client.get_json(base + "index.json")
            names = [i.get("name", "") for i in ((idx or {}).get("directory") or {}).get("item", [])]
            inst = pick_instance(names)
            data = client.get_bytes(base + inst) if inst else None
            if not data:
                notes.append(f"{f['form']} {f['filed']} 原文没拿到")
                continue
            parsed.append(parse_instance(data, f["form"], f["filed"], f["accn"], keep_all=True, keep_dims=True))
        except Exception as e:  # 一份读不到不影响别的
            notes.append(f"{f['form']} {f['filed']} 原文读取出错：{type(e).__name__}")
    return parsed, notes


def _items(sources: list[dict], name: str) -> dict[tuple, dict]:
    """某个标签在所有来源里的数（只要美元、有起止日期的）；同一期间取最晚申报的那条。"""
    out: dict[tuple, dict] = {}
    for src in sources:
        for taxo in ("us-gaap", "custom", "dims"):
            node = (src.get("facts", {}).get(taxo) or {}).get(name)
            if not node:
                continue
            for it in node.get("units", {}).get("USD", []):
                if not it.get("start"):
                    continue
                key = (it["start"], it["end"])
                if key not in out or it.get("filed", "") > out[key].get("filed", ""):
                    out[key] = it
    return out


def build_sum(sources: list[dict], components: list[list[str]]) -> list[dict]:
    """几行相加。components 里每一项是一行，可以写几个备选名字（不同申报里名字不一样时）。"""
    per_component = []
    for alts in components:
        merged: dict[tuple, dict] = {}
        for name in alts:
            for key, it in _items(sources, name).items():
                merged.setdefault(key, it)
        per_component.append(merged)
    if not per_component:
        return []
    keys = set(per_component[0])
    for comp in per_component[1:]:
        keys &= set(comp)
    out = []
    for key in sorted(keys):
        parts = [comp[key] for comp in per_component]
        latest = max(parts, key=lambda it: it.get("filed", ""))
        out.append({"start": key[0], "end": key[1], "val": float(sum(p["val"] for p in parts)),
                    "filed": latest.get("filed"), "form": latest.get("form"), "accn": latest.get("accn")})
    return out


def apply_custom(cf: dict, sources: list[dict], spec: dict[str, list[list[str]]]) -> dict[str, list[str]]:
    """把算出来的数作为虚拟标签放进 companyfacts，返回要额外用的标签（给 extract_company 的 extra_tags）。"""
    extra: dict[str, list[str]] = {}
    gaap = cf.setdefault("facts", {}).setdefault("us-gaap", {})
    for field, components in spec.items():
        items = build_sum([cf] + sources, components)
        if not items:
            continue
        tag = VIRTUAL.format(field=field)
        gaap[tag] = {"units": {"USD": items}}
        extra[field] = [tag]
    return extra


def needs_filings(cf: dict, spec: dict[str, list[list[str]]]) -> bool:
    """要不要读申报原文：有任何一个名字不在整理数据的标准标签里，就要读。"""
    gaap = (cf or {}).get("facts", {}).get("us-gaap", {})
    return any(name not in gaap for comps in spec.values() for alts in comps for name in alts)


def describe(spec: dict[str, list[list[str]]], field: str) -> str:
    return " + ".join(alts[0] for alts in spec.get(field, []))


def alias_instants(cf: dict, sources: list[dict], spec: dict[str, list[str]]) -> list[str]:
    """时点数字（负债）：把公司实际用的名字下的数，放到标准标签名下（标准标签已经有的日期不动）。返回说明。"""
    gaap = cf.setdefault("facts", {}).setdefault("us-gaap", {})
    done = []
    for target, names in spec.items():
        node = gaap.setdefault(target, {"units": {}})["units"].setdefault("USD", [])
        have = {it["end"] for it in node}
        for name in names:
            for src in [cf] + sources:
                for taxo in ("us-gaap", "custom", "dims"):
                    for it in ((src.get("facts", {}).get(taxo) or {}).get(name) or {}).get("units", {}).get("USD", []):
                        if not it.get("start") and it["end"] not in have:
                            node.append(dict(it))
                            done.append(it["end"])
    return sorted(set(done))

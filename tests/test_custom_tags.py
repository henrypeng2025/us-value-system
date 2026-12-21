"""逐家核对标签：几行相加、备选名字、带维度的数字、没披露的按0。"""
import datetime as dt

from value.custom_tags import apply_custom, build_sum, needs_filings, recent_filings
from value.facts import extract_company
from value.run import apply_not_disclosed
from value.xbrl import parse_instance


def _it(start, end, val, filed, form="10-Q"):
    return {"start": start, "end": end, "val": val, "filed": filed, "form": form, "accn": "x"}


def _src(taxo, name, items):
    return {"facts": {taxo: {name: {"units": {"USD": items}}}}}


def test_sum_needs_every_line_in_the_period():
    a = _src("custom", "A", [_it("2026-01-01", "2026-09-30", 100, "2026-11-01"),
                             _it("2025-01-01", "2025-12-31", 120, "2026-02-01", "10-K")])
    b = _src("custom", "B", [_it("2026-01-01", "2026-09-30", 5, "2026-11-01")])
    out = build_sum([a, b], [["A"], ["B"]])
    assert [(x["end"], x["val"]) for x in out] == [("2026-09-30", 105.0)]   # 2025 年只有 A，不算


def test_alternative_names_fill_different_periods():
    q = _src("custom", "NewName", [_it("2026-01-01", "2026-09-30", 20, "2026-11-01")])
    k = _src("custom", "OldName", [_it("2025-01-01", "2025-12-31", 25, "2026-02-01", "10-K")])
    out = build_sum([q, k], [["NewName", "OldName"]])
    assert sorted((x["end"], x["val"]) for x in out) == [("2025-12-31", 25.0), ("2026-09-30", 20.0)]


def test_apply_custom_feeds_ttm():
    cf = {"facts": {"us-gaap": {
        "NetIncomeLoss": {"units": {"USD": [_it("2025-01-01", "2025-12-31", 10, "2026-02-01", "10-K"),
                                            _it("2025-01-01", "2025-09-30", 7, "2026-11-01"),
                                            _it("2026-01-01", "2026-09-30", 9, "2026-11-01")]}},
        "PaymentsForFlightEquipment": {"units": {"USD": [
            _it("2025-01-01", "2025-12-31", 40, "2026-02-01", "10-K"), _it("2025-01-01", "2025-09-30", 30, "2026-11-01"),
            _it("2026-01-01", "2026-09-30", 33, "2026-11-01")]}},
        "PaymentsToAcquireOtherProductiveAssets": {"units": {"USD": [
            _it("2025-01-01", "2025-12-31", 10, "2026-02-01", "10-K"), _it("2025-01-01", "2025-09-30", 7, "2026-11-01"),
            _it("2026-01-01", "2026-09-30", 6, "2026-11-01")]}},
    }}}
    spec = {"capex": [["PaymentsForFlightEquipment"], ["PaymentsToAcquireOtherProductiveAssets"]]}
    assert not needs_filings(cf, spec)          # 都是标准标签，不用读原文
    extra = apply_custom(cf, [], spec)
    assert extra == {"capex": ["_custom_capex"]}
    rec, _ = extract_company(cf, dt.date(2026, 12, 1), extra_tags=extra)
    assert rec["capex_ttm"] == (33 + 6) + (40 + 10) - (30 + 7)


def test_dimension_facts_kept_only_when_asked():
    xml = b"""<?xml version="1.0"?>
<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi"
      xmlns:us-gaap="http://fasb.org/us-gaap/2025" xmlns:iso4217="http://www.xbrl.org/2003/iso4217">
 <context id="c1"><entity><identifier scheme="x">1</identifier></entity>
  <period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
 <context id="c2"><entity><identifier scheme="x">1</identifier><segment>
  <xbrldi:explicitMember dimension="us-gaap:PropertyPlantAndEquipmentByTypeAxis">cms:OngoingCapitalExpendituresMember</xbrldi:explicitMember>
  </segment></entity><period><startDate>2025-01-01</startDate><endDate>2025-12-31</endDate></period></context>
 <unit id="usd"><measure>iso4217:USD</measure></unit>
 <us-gaap:SegmentExpenditureAdditionToLongLivedAssets contextRef="c1" unitRef="usd">3970</us-gaap:SegmentExpenditureAdditionToLongLivedAssets>
 <us-gaap:PaymentsToAcquirePropertyPlantAndEquipment contextRef="c2" unitRef="usd">3824</us-gaap:PaymentsToAcquirePropertyPlantAndEquipment>
</xbrl>"""
    plain = parse_instance(xml, "10-K", "2026-02-10", "a")
    assert "dims" not in plain["facts"] and "PaymentsToAcquirePropertyPlantAndEquipment" not in plain["facts"]["us-gaap"]
    full = parse_instance(xml, "10-K", "2026-02-10", "a", keep_all=True, keep_dims=True)
    name = "PaymentsToAcquirePropertyPlantAndEquipment[PropertyPlantAndEquipmentByTypeAxis=OngoingCapitalExpendituresMember]"
    assert full["facts"]["dims"][name]["units"]["USD"][0]["val"] == 3824
    out = build_sum([full], [["PaymentsToAcquirePropertyPlantAndEquipment", name]])
    assert [(x["end"], x["val"]) for x in out] == [("2025-12-31", 3824.0)]


def test_recent_filings_includes_predecessor_10k():
    new = {"filings": {"recent": {"form": ["10-Q", "10-Q", "8-K"], "accessionNumber": ["q3", "q2", "e"],
                                  "filingDate": ["2026-11-02", "2026-08-03", "2026-07-01"]}}}
    old = {"filings": {"recent": {"form": ["10-Q", "10-K"], "accessionNumber": ["q1", "k"],
                                  "filingDate": ["2026-05-01", "2026-02-18"]}}}
    got = recent_filings([(2, new), (1, old)])
    assert [(r["cik"], r["accn"]) for r in got] == [(1, "k"), (2, "q3"), (2, "q2")]


def test_not_disclosed():
    rec = {"sbc_ttm": None, "cfo_ttm": 100.0, "capex_ttm": 10.0, "fcf_ttm": 90.0, "flags": ["股权激励未报告，按0"]}
    apply_not_disclosed(rec, "KMI")
    assert rec["sbc_not_disclosed"] and not any(f == "股权激励未报告，按0" for f in rec["flags"])
    assert any("没有单独披露股权激励" in f for f in rec["flags"])
    rec = {"sbc_ttm": 5.0, "cfo_ttm": 100.0, "capex_ttm": None, "fcf_ttm": None, "flags": []}
    apply_not_disclosed(rec, "ABNB")
    assert rec["capex_ttm"] == 0.0 and rec["fcf_ttm"] == 95.0 and any("没有单独列资本开支" in f for f in rec["flags"])
    rec = {"sbc_ttm": None, "cfo_ttm": 100.0, "capex_ttm": None, "fcf_ttm": None, "flags": []}
    apply_not_disclosed(rec, "AAPL")                   # 不在名单里：什么都不改
    assert rec["capex_ttm"] is None and "sbc_not_disclosed" not in rec


def test_valuation_ready_ignores_not_disclosed_sbc():
    from value.health import valuation_ready
    r = {"ticker": "KMI", "sector": "Energy", "revenue_ttm": 1.0, "op_income_ttm": 1.0, "cfo_ttm": 1.0,
         "capex_ttm": 1.0, "sbc_ttm": None, "sbc_not_disclosed": True, "debt": 1.0, "cash": 1.0, "ev": 1e10,
         "market_cap": 1e10, "net_income_ttm": 1e8}
    assert valuation_ready([r])["ready"] == 1

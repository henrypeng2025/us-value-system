"""读申报自带的 XBRL 原文：只取不带维度的数字；找出整理数据里缺的申报。不联网。"""
import datetime as dt

from value.facts import best_ttm, merge_companyfacts
from value.xbrl import missing_filings, parse_instance, pick_instance

SAMPLE = b"""<?xml version="1.0" encoding="utf-8"?>
<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:us-gaap="http://fasb.org/us-gaap/2026"
  xmlns:dei="http://xbrl.sec.gov/dei/2026" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:iso4217="http://www.xbrl.org/2003/iso4217"
  xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <xbrli:context id="ytd"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:context id="ytd_sub"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier>
    <xbrli:segment><xbrldi:explicitMember dimension="dei:LegalEntityAxis">x:SubMember</xbrldi:explicitMember></xbrli:segment></xbrli:entity>
    <xbrli:period><xbrli:startDate>2026-01-01</xbrli:startDate><xbrli:endDate>2026-09-30</xbrli:endDate></xbrli:period></xbrli:context>
  <xbrli:context id="bs"><xbrli:entity><xbrli:identifier scheme="http://www.sec.gov/CIK">0000000001</xbrli:identifier></xbrli:entity>
    <xbrli:period><xbrli:instant>2026-09-30</xbrli:instant></xbrli:period></xbrli:context>
  <xbrli:unit id="usd"><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unit>
  <xbrli:unit id="usdps"><xbrli:divide><xbrli:unitNumerator><xbrli:measure>iso4217:USD</xbrli:measure></xbrli:unitNumerator>
    <xbrli:unitDenominator><xbrli:measure>xbrli:shares</xbrli:measure></xbrli:unitDenominator></xbrli:divide></xbrli:unit>
  <us-gaap:NetIncomeLoss contextRef="ytd" unitRef="usd" decimals="-6">1500000000</us-gaap:NetIncomeLoss>
  <us-gaap:NetIncomeLoss contextRef="ytd_sub" unitRef="usd" decimals="-6">900000000</us-gaap:NetIncomeLoss>
  <us-gaap:EarningsPerShareDiluted contextRef="ytd" unitRef="usdps" decimals="2">-1.25</us-gaap:EarningsPerShareDiluted>
  <us-gaap:Assets contextRef="bs" unitRef="usd" decimals="-6">9000000000</us-gaap:Assets>
  <us-gaap:Goodwill contextRef="bs" unitRef="usd" xsi:nil="true"/>
</xbrli:xbrl>"""


def test_parse_instance_keeps_parent_only():
    cf = parse_instance(SAMPLE, "10-Q", "2026-10-21", "0000000001-26-000010")
    ni = cf["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
    assert len(ni) == 1 and ni[0]["val"] == 1.5e9 and ni[0]["start"] == "2026-01-01"
    assert cf["facts"]["us-gaap"]["EarningsPerShareDiluted"]["units"]["USD/shares"][0]["val"] == -1.25
    assert cf["facts"]["us-gaap"]["Assets"]["units"]["USD"][0] == {
        "end": "2026-09-30", "val": 9e9, "filed": "2026-10-21", "form": "10-Q", "accn": "0000000001-26-000010"}
    assert "Goodwill" not in cf["facts"]["us-gaap"]


def test_missing_filings_and_merge():
    cf = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
        {"start": "2025-01-01", "end": "2025-12-31", "val": 2e9, "filed": "2026-02-13", "form": "10-K", "accn": "k25"},
        {"start": "2025-01-01", "end": "2025-09-30", "val": 1.4e9, "filed": "2025-10-28", "form": "10-Q", "accn": "q325"}]}}}}}
    sub = {"filings": {"recent": {"form": ["10-Q", "8-K", "10-K", "10-Q"],
                                  "filingDate": ["2026-10-21", "2026-09-01", "2026-02-13", "2025-10-28"],
                                  "accessionNumber": ["0000000001-26-000010", "x", "k25", "q325"],
                                  "isXBRL": [1, 1, 1, 1]}}}
    miss = missing_filings(sub, cf, dt.date(2026, 12, 12))
    assert [m["accn"] for m in miss] == ["0000000001-26-000010"]
    merged = merge_companyfacts(cf, [parse_instance(SAMPLE, "10-Q", "2026-10-21", "0000000001-26-000010")])
    t = best_ttm(merged["facts"]["us-gaap"], ["NetIncomeLoss"], "latest", None)
    assert t.end == dt.date(2026, 9, 30) and t.value == 1.5e9 + 2e9 - 1.4e9


def test_pick_instance():
    assert pick_instance(["a.htm", "a_htm.xml", "a_cal.xml"]) == "a_htm.xml"
    assert pick_instance(["FilingSummary.xml", "abc-20260930.xml", "abc-20260930_lab.xml"]) == "abc-20260930.xml"
    assert pick_instance(["a.htm"]) is None

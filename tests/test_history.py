"""历史数据：标签换名能接上、拆股按申报日调整、市值和企业价值。不联网。"""
import datetime as dt

import pandas as pd

from value.health import market_cap_jumps
from value.history import add_market_data, history_rows, split_factor_after, ttm_history


def f(start, end, val, filed, form="10-Q", accn="x"):
    d = {"end": end, "val": val, "filed": filed, "form": form, "accn": accn}
    if start:
        d["start"] = start
    return d


def company():
    gaap = {
        "SalesRevenueNet": {"units": {"USD": [f("2016-01-01", "2016-12-31", 80.0, "2017-02-01", "10-K")]}},
        "Revenues": {"units": {"USD": [f("2017-01-01", "2017-12-31", 90.0, "2018-02-01", "10-K")]}},
        "NetIncomeLoss": {"units": {"USD": [f("2016-01-01", "2016-12-31", 8.0, "2017-02-01", "10-K"),
                                            f("2017-01-01", "2017-12-31", 9.0, "2018-02-01", "10-K")]}},
        "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
            f("2016-01-01", "2016-12-31", 100.0, "2017-02-01", "10-K"),
            f("2017-01-01", "2017-12-31", 400.0, "2018-02-01", "10-K")]}},  # 2017年中4拆1，2018年的报告已是拆股后口径
        "LongTermDebt": {"units": {"USD": [f(None, "2016-12-31", 50.0, "2017-02-01", "10-K")]}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [f(None, "2016-12-31", 10.0, "2017-02-01", "10-K"),
                                                                    f(None, "2017-12-31", 12.0, "2018-02-01", "10-K")]}},
    }
    return {"facts": {"us-gaap": gaap}}


def test_history_rows_and_market_data():
    rows = history_rows(company(), dt.date(2018, 6, 30), years=11)
    assert [r["end"] for r in rows] == ["2016-12-31", "2017-12-31"]
    assert rows[0]["revenue_ttm"] == 80.0 and rows[1]["revenue_ttm"] == 90.0
    assert rows[1]["debt"] is None   # 2017年末没报负债：不当成0
    idx = pd.to_datetime(["2016-12-30", "2017-07-03", "2017-12-29"])
    prices = pd.DataFrame({"Close": [5.0, 6.0, 7.0], "Stock Splits": [0.0, 4.0, 0.0]}, index=idx)
    tsy = pd.Series([2.4, 2.4], index=pd.to_datetime(["2016-12-30", "2017-12-29"]))
    rows = add_market_data(rows, prices, tsy)
    # 2016年的股数是拆股前申报的：×4；2017年的已是拆股后口径：不再调整
    assert rows[0]["shares"] == 400.0 and rows[1]["shares"] == 400.0
    assert rows[0]["market_cap"] == 5.0 * 400.0
    assert rows[0]["ev"] == 2000.0 + 50.0 - 10.0
    assert rows[1]["ev"] is None and rows[1]["tsy10y"] == 2.4


def test_split_factor():
    s = pd.Series([0.0, 4.0, 0.1], index=pd.to_datetime(["2015-01-01", "2017-07-03", "2020-01-02"]))
    assert split_factor_after(s, dt.date(2016, 1, 1)) == 4.0 * 0.1
    assert split_factor_after(s, dt.date(2018, 1, 1)) == 0.1
    assert split_factor_after(pd.Series(dtype=float), dt.date(2018, 1, 1)) == 1.0


def test_ttm_history_marks_mixed():
    gaap = {
        "Revenues": {"units": {"USD": [f("2024-10-01", "2024-12-31", 30.0, "2025-02-01")]}},
        "SalesRevenueNet": {"units": {"USD": [f("2023-10-01", "2024-09-30", 999.0, "2024-11-01", "10-K"),
                                              f("2023-10-01", "2023-12-31", 1.0, "2024-02-01")]}},
    }
    h = ttm_history(gaap, ["Revenues", "SalesRevenueNet"], "latest", None, None)
    assert h[dt.date(2024, 12, 31)].note == "混用" and h[dt.date(2024, 9, 30)].value == 999.0


def test_market_cap_jumps():
    rows = [{"end": "2020-03-31", "market_cap": 100.0}, {"end": "2020-06-30", "market_cap": 110.0},
            {"end": "2020-09-30", "market_cap": 300.0}, {"end": "2020-12-31", "market_cap": 3000.0}]
    assert market_cap_jumps(rows) == ["2020-09-30→2020-12-31（10.0倍）"]


def test_share_scale_error_fixed():
    from value.history import fix_share_scale
    rows = [{"shares": 700e6}, {"shares": 710e6}, {"shares": 0.72e6}, {"shares": 705e6}, {"shares": 698e6}]
    fix_share_scale(rows)
    assert abs(rows[2]["shares"] - 720e6) < 1 and "单位报错" in rows[2]["shares_source"]

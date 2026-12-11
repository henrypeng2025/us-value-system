"""10年期美债利率。

顺序：美国财政部官网（官方、免费）→ FRED（有 FRED_API_KEY 时）→ Yahoo ^TNX。
每次都记下用的是哪个来源；全取不到就标"未获取"，不估计。
"""
from __future__ import annotations

import datetime as dt
import io
import os

import pandas as pd

from .common import FetchLog, http_get
from .config import RATE_START_YEAR, TREASURY_CSV_URL


def parse_treasury_csv(text: str) -> pd.Series:
    df = pd.read_csv(io.StringIO(text))
    if "10 Yr" not in df.columns or "Date" not in df.columns:
        raise ValueError("财政部数据缺少 Date 或 10 Yr 列")
    s = pd.Series(pd.to_numeric(df["10 Yr"], errors="coerce").values,
                  index=pd.to_datetime(df["Date"], format="%m/%d/%Y"))
    return s.dropna()


def _treasury(start_year: int) -> pd.Series:
    parts = []
    for year in range(start_year, dt.date.today().year + 1):
        r = http_get(TREASURY_CSV_URL.format(year=year), timeout=60)
        parts.append(parse_treasury_csv(r.text))
    s = pd.concat(parts).sort_index()
    return s[~s.index.duplicated(keep="last")]


def _fred(start_year: int) -> pd.Series:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        raise RuntimeError("没有 FRED_API_KEY")
    url = ("https://api.stlouisfed.org/fred/series/observations"
           f"?series_id=DGS10&api_key={key}&file_type=json&observation_start={start_year}-01-01")
    obs = http_get(url, timeout=60).json()["observations"]
    s = pd.Series({pd.Timestamp(o["date"]): o["value"] for o in obs})
    return pd.to_numeric(s.replace(".", pd.NA), errors="coerce").dropna().sort_index()


def _tnx(start_year: int) -> pd.Series:
    import yfinance as yf

    df = yf.download("^TNX", start=f"{start_year}-01-01", auto_adjust=False, progress=False, threads=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    s = df["Close"].dropna()
    s.index = pd.to_datetime(s.index).tz_localize(None)
    if len(s) and s.median() > 20:  # 有的版本是收益率×10
        s = s / 10.0
    return s


def fetch_10y(log: FetchLog, start_year: int = RATE_START_YEAR) -> tuple[pd.Series | None, str | None]:
    for name, fn in (("美国财政部", _treasury), ("FRED", _fred), ("Yahoo ^TNX", _tnx)):
        try:
            s = fn(start_year)
            if s is None or s.empty:
                raise RuntimeError("空数据")
            if not (0 < float(s.iloc[-1]) < 25):
                raise RuntimeError(f"数值异常：{float(s.iloc[-1])}")
            log.add(f"10年期美债利率（{name}）", True, f"{len(s)} 天", str(s.index[-1].date()))
            return s, name
        except Exception as e:  # noqa: BLE001
            log.add(f"10年期美债利率（{name}）", False, repr(e))
    return None, None

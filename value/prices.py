"""股价：Yahoo 日线（美股监控已在用的做法）。

取不复权的收盘价（Yahoo 的 Close 只按拆股调整，不按分红调整），用来算市值；
同时取拆股记录，第二期算历史市值时把 SEC 的历史股数按拆股调整。
原始行情不写进公开仓库，只写算出来的结果。
"""
from __future__ import annotations

import time

import pandas as pd

from .common import FetchLog
from .config import PRICE_PERIOD

KEEP = ("Close", "Adj Close", "Stock Splits")


def _take(out: dict, t: str, sub: pd.DataFrame):
    sub = sub.dropna(how="all")
    if "Close" not in sub.columns:
        return
    sub = sub[sub["Close"].notna()]
    if len(sub):
        sub = sub.copy()
        sub.index = pd.to_datetime(sub.index).tz_localize(None)
        out[t] = sub[[c for c in KEEP if c in sub.columns]].astype(float)


def fetch_prices(tickers: list[str], log: FetchLog, period: str = PRICE_PERIOD) -> dict[str, pd.DataFrame]:
    """返回 {代码: DataFrame[Close, Adj Close, Stock Splits]}。批量下载后对缺的代码逐个重试。"""
    import yfinance as yf

    out: dict[str, pd.DataFrame] = {}
    chunk = 100
    for i in range(0, len(tickers), chunk):
        part = tickers[i:i + chunk]
        df = None
        for attempt in range(2):
            try:
                df = yf.download(part, period=period, auto_adjust=False, actions=True, progress=False,
                                 group_by="ticker", threads=True)
                break
            except Exception as e:  # noqa: BLE001
                print(f"[fetch] yahoo chunk {i} attempt {attempt} failed: {e!r}", flush=True)
                time.sleep(5)
        if df is None or df.empty:
            continue
        for t in part:
            try:
                _take(out, t, df[t] if isinstance(df.columns, pd.MultiIndex) else df)
            except Exception:  # noqa: BLE001
                pass

    retry = [t for t in tickers if t not in out]
    if 0 < len(retry) <= 80:
        print(f"[fetch] Yahoo 批量缺 {len(retry)} 个，逐个重试: {retry[:10]}", flush=True)
        for t in retry:
            for attempt in range(3):
                try:
                    df = yf.download(t, period=period, auto_adjust=False, actions=True, progress=False, threads=False)
                    if df is not None and not df.empty:
                        if isinstance(df.columns, pd.MultiIndex):
                            df.columns = df.columns.get_level_values(0)
                        _take(out, t, df)
                except Exception as e:  # noqa: BLE001
                    print(f"[fetch] yahoo {t} attempt {attempt} failed: {e!r}", flush=True)
                if t in out:
                    break
                time.sleep(3)

    missing = [t for t in tickers if t not in out]
    last = max((d.index[-1] for d in out.values()), default=None)
    log.add("Yahoo 股价", len(out) >= 0.98 * len(tickers),
            f"{len(out)}/{len(tickers)} 成功" + (f"，缺 {missing[:10]}" if missing else ""),
            str(last.date()) if last is not None else None)
    return out


def summarize(df: pd.DataFrame | None) -> dict:
    """最新收盘价、日期、历史年数、拆股次数。"""
    if df is None or df.empty:
        return {"price": None, "price_date": None, "price_years": 0.0, "splits": 0}
    splits = df["Stock Splits"] if "Stock Splits" in df.columns else pd.Series(dtype=float)
    return {
        "price": float(df["Close"].iloc[-1]),
        "price_date": df.index[-1].date().isoformat(),
        "price_years": round((df.index[-1] - df.index[0]).days / 365.25, 1),
        "splits": int((splits.fillna(0) > 0).sum()),
    }


def yahoo_market_cap(ticker: str) -> tuple[float, float] | None:
    """备用：Yahoo 报的总市值和当时价格（只给 SEC 股数取不到的少数公司用）。"""
    import yfinance as yf

    for attempt in range(2):
        try:
            info = yf.Ticker(ticker).info or {}
            mcap = info.get("marketCap")
            price = info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose")
            if mcap and price and mcap > 0 and price > 0:
                return float(mcap), float(price)
            return None
        except Exception as e:  # noqa: BLE001
            print(f"[fetch] yahoo info {ticker} attempt {attempt} failed: {e!r}", flush=True)
            time.sleep(3)
    return None

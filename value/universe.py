"""标普500成分股名单。

同一家公司的几类股票（例如 GOOGL 和 GOOG）按 SEC 公司编号（CIK）合并成一家，
名单上只留一只"主代码"做公司层面的计算，其它代码记在 tickers 一栏。
"""
from __future__ import annotations

import io

import pandas as pd

from .common import FetchLog, http_get
from .config import MIN_UNIVERSE_ROWS, PRICE_TICKER_OVERRIDE, SP500_LIST_URL


def to_yahoo(symbol: str) -> str:
    """BRK.B → BRK-B（Yahoo 的写法）。"""
    return str(symbol).strip().upper().replace(".", "-")


def pick_primary(tickers: list[str]) -> str:
    """多类股票里选主代码：代码最长的那只（通常是 A 类，如 GOOGL、FOXA、NWSA），一样长按字母排。"""
    return sorted(tickers, key=lambda t: (-len(t), t))[0]


def build_companies(raw: pd.DataFrame) -> pd.DataFrame:
    """把成分股表（每行一只股票）变成公司表（每行一家公司）。"""
    need = {"Symbol", "Security", "GICS Sector", "GICS Sub-Industry", "CIK"}
    missing = need - set(raw.columns)
    if missing:
        raise ValueError(f"成分股表缺少列：{sorted(missing)}")
    df = raw.copy()
    df["yahoo"] = df["Symbol"].map(to_yahoo)
    df["cik"] = pd.to_numeric(df["CIK"], errors="coerce")
    bad = df[df["cik"].isna()]
    if len(bad):
        raise ValueError(f"有 {len(bad)} 只股票缺少 CIK：{list(bad['yahoo'])[:10]}")
    df["cik"] = df["cik"].astype(int)

    rows = []
    for cik, g in df.groupby("cik", sort=False):
        tickers = list(g["yahoo"])
        primary = pick_primary(tickers)
        first = g[g["yahoo"] == primary].iloc[0]
        rows.append({
            "ticker": primary,
            "tickers": " ".join(sorted(tickers)),
            "name": str(first["Security"]),
            "sector": str(first["GICS Sector"]),
            "sub_industry": str(first["GICS Sub-Industry"]),
            "cik": int(cik),
            "date_added": str(first.get("Date added", "")),
            "price_ticker": PRICE_TICKER_OVERRIDE.get(primary, primary),
        })
    out = pd.DataFrame(rows).sort_values("ticker").reset_index(drop=True)
    return out


def fetch_universe(log: FetchLog) -> tuple[pd.DataFrame, pd.DataFrame]:
    """返回 (原始成分股表, 公司表)。名单不完整就抛异常，整次运行判失败。"""
    r = http_get(SP500_LIST_URL, timeout=60)
    raw = pd.read_csv(io.StringIO(r.text))
    if len(raw) < MIN_UNIVERSE_ROWS:
        log.add("标普500成分股名单", False, f"只有 {len(raw)} 行，少于 {MIN_UNIVERSE_ROWS}")
        raise RuntimeError("成分股名单不完整")
    companies = build_companies(raw)
    log.add("标普500成分股名单", True, f"{len(raw)} 只股票，合并后 {len(companies)} 家公司")
    return raw, companies

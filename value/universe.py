"""标普500成分股名单。

同一家公司的几类股票（例如 GOOGL 和 GOOG）按 SEC 公司编号（CIK）合并成一家，
名单上只留一只"主代码"做公司层面的计算，其它代码记在 tickers 一栏。

公开整理的名单偶尔会更新得慢、代码或行业写错：用 data/reference/universe_fixes.csv 人工修正，
每条写明生效日期、原因和来源。名单自己更新到位以后，会提示这条可以删掉。
"""
from __future__ import annotations

import datetime as dt
import io
from pathlib import Path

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


FIXES = Path(__file__).resolve().parents[1] / "data" / "reference" / "universe_fixes.csv"
FIX_COLS = {"security": "Security", "sector": "GICS Sector", "sub_industry": "GICS Sub-Industry", "cik": "CIK"}


def apply_fixes(raw: pd.DataFrame, fixes: pd.DataFrame, today: dt.date) -> tuple[pd.DataFrame, list[str]]:
    """按修正表改名单：add 加进来，remove 去掉，edit 改名称、行业或公司编号。返回 (改后的名单, 说明)。"""
    out, notes = raw.copy(), []
    for f in fixes.fillna("").astype(str).to_dict("records"):
        sym, act = f["symbol"].strip().upper(), f["action"].strip()
        if f["from_date"] and dt.date.fromisoformat(f["from_date"]) > today:
            notes.append(f"{sym}：{f['from_date']} 起生效，还没到")
            continue
        hit = out["Symbol"].map(to_yahoo) == to_yahoo(sym)
        if act == "add":
            if hit.any():
                notes.append(f"{sym}：公开名单已经有了，修正表里这条可以删掉")
                continue
            row = {"Symbol": sym, "Date added": f["from_date"], **{c: f[k] for k, c in FIX_COLS.items()}}
            out = pd.concat([out, pd.DataFrame([row])], ignore_index=True)
        elif act == "remove":
            if not hit.any():
                notes.append(f"{sym}：公开名单已经去掉了，修正表里这条可以删掉")
                continue
            out = out[~hit].reset_index(drop=True)
        elif act == "edit":
            new = {c: f[k] for k, c in FIX_COLS.items() if f[k]}
            if not hit.any() or all((out.loc[hit, c].astype(str) == v).all() for c, v in new.items()):
                notes.append(f"{sym}：公开名单已经改好或没有这只，修正表里这条可以删掉")
                continue
            for c, v in new.items():
                out[c] = out[c].astype(object)
                out.loc[hit, c] = v
        else:
            raise ValueError(f"修正表里不认识的动作：{act}")
        notes.append(f"{sym}：按修正表{ {'add': '加入', 'remove': '去掉', 'edit': '更正'}[act] }（{f['reason']}）")
    return out, notes


def load_fixes(path: Path = FIXES) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str) if path.exists() else pd.DataFrame(columns=["action", "symbol"])


def member_changes(old: pd.DataFrame | None, new: pd.DataFrame) -> list[str]:
    """跟上一次的名单比：谁被调入、谁被调出。"""
    if old is None or old.empty:
        return []
    a, b = {int(r.cik): r for r in old.itertuples()}, {int(r.cik): r for r in new.itertuples()}
    out = [f"调入：{b[c].ticker} {b[c].name}" for c in b if c not in a] + [f"调出：{a[c].ticker} {a[c].name}" for c in a if c not in b]
    return sorted(out)


def fetch_universe(log: FetchLog) -> tuple[pd.DataFrame, pd.DataFrame]:
    """返回 (原始成分股表, 公司表)。名单不完整就抛异常，整次运行判失败。"""
    r = http_get(SP500_LIST_URL, timeout=60)
    raw = pd.read_csv(io.StringIO(r.text))
    if len(raw) < MIN_UNIVERSE_ROWS:
        log.add("标普500成分股名单", False, f"只有 {len(raw)} 行，少于 {MIN_UNIVERSE_ROWS}")
        raise RuntimeError("成分股名单不完整")
    raw, notes = apply_fixes(raw, load_fixes(), dt.date.today())
    companies = build_companies(raw)
    companies.attrs["fix_notes"] = notes
    log.add("标普500成分股名单", True, f"{len(raw)} 只股票，合并后 {len(companies)} 家公司" + (f"；修正表 {len(notes)} 条" if notes else ""))
    return raw, companies

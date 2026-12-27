"""跟踪表：每期候选之后1、3、6、12个月，跟标普500比表现怎么样。

- 每期正式运行把候选名单和AI成长名单（list 一栏区分）记进 data/tracking/signals.csv（只加不改；同一天重跑就换掉当天的）。
- 之后每周用含分红的复权价算收益，只写百分比，不写价格。标普500用 SPY 的复权价。
- 被收购或退市的，用最后一个交易日的价，并标出来。
"""
from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

import pandas as pd

BENCH = "SPY"
MONTHS = (1, 3, 6, 12)
SIG_COLS = ["run_date", "rule_version", "list", "ticker", "rank", "score", "rate_ok"]
OUT_COLS = SIG_COLS + [f"{k}_{m}m" for m in MONTHS for k in ("ret", "vs_spx")] + ["note"]


def read_signals(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def add_signals(path: Path, cands: list[dict], rule_version: str, as_of: dt.date, ai: list[dict] | None = None) -> list[dict]:
    rows = [r for r in read_signals(path) if r["run_date"] != as_of.isoformat()]
    rows += [{"run_date": as_of.isoformat(), "rule_version": rule_version, "list": "候选", "ticker": r["ticker"], "rank": r["rank"],
              "score": f"{r['score']:.1f}", "rate_ok": "是" if r.get("pass_both_adj") else "否"} for r in cands]
    rows += [{"run_date": as_of.isoformat(), "rule_version": rule_version, "list": "AI" + r["ai_tier"], "ticker": r["ticker"], "rank": i,
              "score": "", "rate_ok": ""} for i, r in enumerate(ai or [], 1)]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=SIG_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return rows


def _on(s: pd.Series, d: pd.Timestamp) -> float | None:
    x = s[s.index <= d]
    return float(x.iloc[-1]) if len(x) else None


def compute(signals: list[dict], prices: dict[str, pd.DataFrame]) -> list[dict]:
    adj = {t: p["Adj Close"].dropna() for t, p in prices.items() if p is not None and "Adj Close" in p.columns}
    bench = adj.get(BENCH)
    out = []
    for sig in signals:
        row = dict(sig, note="")
        s = adj.get(sig["ticker"])
        d0 = pd.Timestamp(sig["run_date"])
        if bench is None or s is None or _on(s, d0) is None:
            row["note"] = "价格没取到"
            out.append(row)
            continue
        for m in MONTHS:
            d1 = d0 + pd.DateOffset(months=m)
            if bench.index[-1] < d1:
                continue
            if s.index[-1] < d1 - pd.Timedelta(days=10):
                row["note"] = f"{s.index[-1].date()} 之后没有交易（退市或被收购），用最后一天的价"
            a, b = _on(s, d1) / _on(s, d0) - 1, _on(bench, d1) / _on(bench, d0) - 1
            row[f"ret_{m}m"], row[f"vs_spx_{m}m"] = f"{100 * a:.1f}", f"{100 * (a - b):.1f}"
        out.append(row)
    return out


def write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=OUT_COLS, extrasaction="ignore", restval="")
        w.writeheader()
        w.writerows(rows)

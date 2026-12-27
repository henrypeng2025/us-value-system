"""每周运行：数据底座（第一期）、估值和排雷（第二期）。

顺序：成分股名单 → SEC 财报和申报历史 → 股价 → 10年期利率 → 市值和企业价值 → 数据健康报告
→ 五项估值 → 红旗 → 候选名单、观察表等 → 跟踪表。
结果写进 data/latest/，并按日期存一份到 data/archive/。原始行情和 SEC 原始数据都不写进仓库。

用法：python -m value.run
环境变量：SEC_CONTACT_EMAIL（必需）、FRED_API_KEY（可选）、RUN_CONTEXT（schedule 时记入第一期计数）
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from . import lists, tracking
from .common import FetchLog, scrub
from .custom_tags import alias_instants, apply_custom, describe, fetch_instances, needs_filings, recent_filings
from .config import CUSTOM_DEBT_TAGS, CUSTOM_FLOW_TAGS, DEBT_RATE_MAX, EXTRA_TAGS, NOT_DISCLOSED, PREDECESSOR_CIKS, SEC_WORKERS, SPOT_CHECK, STALE_FILING_DAYS
from .facts import FLOW_TAGS, extract_company, merge_companyfacts, recent_facts_text, tag_gaps
from .filings import extract_filings
from .health import anomalies, build_health, consecutive_passes, gaps_markdown, health_markdown, history_markdown, spot_check_markdown
from .history import add_market_data, history_rows
from .prices import fetch_prices, summarize, yahoo_market_cap
from .rates import fetch_10y
from .reference import load_reference
from .sec import MissingContact, SecClient
from .universe import fetch_universe, member_changes
from .valuation import RULE_VERSION, run_valuation
from .valuation_report import summary_md, write_csv as write_valuation, write_ratio_history
from .xbrl import fetch_missing

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

COLUMNS = [
    "ticker", "tickers", "name", "sector", "sub_industry", "cik", "entity_name",
    "period_end", "balance_sheet_date", "last_periodic_form", "last_periodic_filed", "stale",
    "revenue_ttm", "op_income_ttm", "op_income_method", "net_income_ttm", "cfo_ttm", "capex_ttm", "sbc_ttm",
    "fcf_ttm", "da_ttm", "interest_ttm", "cash", "st_investments", "debt", "debt_method", "equity", "goodwill",
    "intangibles", "total_assets", "operating_lease", "shares", "shares_source", "shares_date", "diluted_shares", "eps_check",
    "price_ticker", "price_date", "price_years", "splits", "split_adjust", "market_cap", "ev",
    "history_years", "history_points", "revenue_tag",
    "nt_filing_12m", "restatement_12m", "auditor_change_12m", "filing_events", "new_results_8k", "restated_share", "sic", "sic_description",
    "last_periodic_report_date", "stale_numbers", "implied_shares", "xbrl_added", "flags", "error",
]


def process_company(client: SecClient, company: dict, as_of: dt.date) -> tuple[dict, dict]:
    rec = dict(company)
    detail: dict = {}
    try:
        cf = client.companyfacts(company["cik"])
        sub = client.submissions(company["cik"])
        added: list[str] = []
        if cf is not None:
            # 整理数据缺了近期季报/年报：直接读那几份申报的 XBRL 原文补上
            extra, added = fetch_missing(client, company["cik"], sub, cf, as_of)
            if extra:
                cf = merge_companyfacts(cf, extra)
        if cf is None:
            rec["error"] = "SEC 没有这家公司的财报数据"
            rec["flags"] = []
        else:
            preds = [client.companyfacts(c) for c in PREDECESSOR_CIKS.get(int(company["cik"]), [])]
            preds = [p for p in preds if p]
            if preds:
                cf = merge_companyfacts(cf, preds)
            ticker = company.get("ticker")
            extra_tags = {k: list(v) for k, v in EXTRA_TAGS.get(ticker, {}).items()}
            spec = CUSTOM_FLOW_TAGS.get(ticker)
            custom_notes: list[str] = []
            if spec:
                # 逐家核对过的标签（含公司自定义标签、几行相加）：需要时读最近一份年报和两份季报原文
                sources: list[dict] = []
                if needs_filings(cf, spec):
                    cik = int(company["cik"])
                    subs = [(cik, sub)] + [(c, client.submissions(c)) for c in PREDECESSOR_CIKS.get(cik, [])]
                    sources, custom_notes = fetch_instances(client, recent_filings(subs))
                for field, tags in apply_custom(cf, sources, spec).items():
                    extra_tags[field] = tags + extra_tags.get(field, [])
            debt_spec = CUSTOM_DEBT_TAGS.get(ticker)
            if debt_spec:
                gaap_tags = cf.get("facts", {}).get("us-gaap", {})
                srcs = [] if all(n in gaap_tags for names in debt_spec.values() for n in names) else \
                    fetch_instances(client, recent_filings([(int(company["cik"]), sub)]))[0]
                alias_instants(cf, srcs, debt_spec)
            facts_rec, detail = extract_company(cf, as_of, mode="latest", extra_tags=extra_tags)
            rec.update(facts_rec)
            if debt_spec:
                rec["flags"].append("有息负债按逐家核对的标签取")
            for field in (spec or {}):
                cn = {"capex": "资本开支", "sbc": "股权激励"}.get(field, field)
                if rec.get(f"{field}_ttm") is not None:
                    rec["flags"].append(f"{cn}按逐家核对的标签取（{describe(spec, field)}）")
                else:
                    rec["flags"].append(f"{cn}按逐家核对的标签也没算出最近12个月"
                                        + (f"（{'；'.join(custom_notes)}）" if custom_notes else ""))
            apply_not_disclosed(rec, ticker)
            try:
                rec["_history"] = history_rows(cf, as_of, extra_tags=extra_tags)
            except Exception as e:  # noqa: BLE001
                rec["_history"] = []
                rec["flags"].append(f"历史数据整理出错：{type(e).__name__}")
            if preds:
                rec["flags"].append("已接上前身申报主体的历史财报")
            if added:
                rec["xbrl_added"] = "；".join(added)
            # 缺数据的字段：记下这家公司近一年在用的相近标签，方便补充候选标签
            fin = company.get("sector") == "Financials"
            missing = [f for f in ("revenue", "net_income", "cfo", "capex", "sbc")
                       if rec.get(f"{f}_ttm") is None and not (fin and f in ("revenue", "capex"))]
            if not fin and (rec.get("debt_method") or "").startswith(("未报告负债", "只有短期借款", "只有流动债务",
                                                                       "按票据类标签合计")):
                missing.append("debt")
            if missing:
                rec["tag_gaps"] = tag_gaps(cf, missing, as_of)
            if rec.get("net_income_ttm") is None or rec.get("revenue_ttm") is None:
                rec["ni_recent"] = recent_facts_text(cf, FLOW_TAGS["net_income"][:1] + FLOW_TAGS["revenue"][:2])
        rec.update(extract_filings(sub, as_of))
    except Exception as e:  # noqa: BLE001
        rec["error"] = scrub(repr(e))[:200]
        rec.setdefault("flags", [])
    return rec, detail


def apply_not_disclosed(rec: dict, ticker: str | None):
    """逐家查过、财报里确实没有单独列出的：按0算，标出来，估值字段齐全率里不算缺。"""
    flags = rec.setdefault("flags", [])
    if ticker in NOT_DISCLOSED.get("sbc", []) and rec.get("sbc_ttm") is None:
        rec["flags"] = flags = [f for f in flags if f != "股权激励未报告，按0"]
        flags.append("公司没有单独披露股权激励（逐家查过），按0；自由现金流可能略偏高")
        rec["sbc_not_disclosed"] = True
    if ticker in NOT_DISCLOSED.get("capex", []) and rec.get("capex_ttm") is None and rec.get("cfo_ttm") is not None:
        rec["capex_ttm"] = 0.0
        rec["capex_not_disclosed"] = True
        rec["fcf_ttm"] = rec["cfo_ttm"] - (rec.get("sbc_ttm") or 0.0)
        flags.append("现金流量表没有单独列资本开支（逐家查过，只有很小的其他投资），按0")


def _clean_ratio(v: float) -> bool:
    """拆股比例是不是整齐的小整数比（包括并股）：p/q，p、q 都不超过 20，且较小的那个不超过 4。"""
    if v <= 0:
        return False
    r = v if v >= 1 else 1 / v
    for q in range(1, 5):
        p = round(r * q)
        if 1 <= p <= 20 * q and p != q and abs(r - p / q) <= 0.005 * r:
            return True
    return False


def finish_record(rec: dict, price_info: dict, as_of: dt.date, splits=None):
    """补上股价、市值、企业价值。splits 是这只股票的拆股记录（日期 → 倍数）。"""
    rec.update(price_info)
    rec.setdefault("flags", [])
    # 财报里的股数是财报那天的口径：之后拆过股，要按拆股倍数补上，不然"今天的股价 × 拆股前的股数"会把市值算小
    rec["split_adjust"] = None
    ref = rec.get("shares_split_ref")
    if splits is not None and ref and rec.get("shares") and "Yahoo" not in (rec.get("shares_source") or ""):
        s = splits[(splits > 0) & (splits.index > pd.Timestamp(ref))]
        # 只认整齐的拆股比例（2拆1、3拆2、1并10 这类）。Yahoo 会把分拆子公司后的价格调整也记成"拆股"，
        # 比例是 1.118 这种零碎数（IP 2026-12-07 分拆欧洲业务），那不是股数变化，不能乘。
        odd = s[[not _clean_ratio(float(v)) for v in s.values]]
        s = s[[_clean_ratio(float(v)) for v in s.values]]
        for d, v in odd.items():
            rec["flags"].append(f"{d.date().isoformat()} 的股价调整比例 {float(v):g} 不像拆股（多半是分拆子公司），股数没有调整；"
                                "财务数字可能还含已分出去的业务")
        factor = 1.0
        for v in s.values:
            factor *= float(v)
        if abs(factor - 1.0) > 1e-9:
            rec["shares"] = rec["shares"] * factor
            rec["split_adjust"] = round(factor, 6)
            when = "、".join(d.date().isoformat() for d in s.index)
            rec["flags"].append(f"股数按{when}的拆股调整（乘{factor:g}）")
    last = rec.get("last_periodic_filed") or rec.get("ttm_filed")
    rec["stale"] = (not last) or (as_of - dt.date.fromisoformat(last)).days > STALE_FILING_DAYS
    # 财报数字停在旧期间，而公司已经交了更新的报告：不能拿旧数字冒充最新
    report, pend = rec.get("last_periodic_report_date"), rec.get("period_end")
    rec["stale_numbers"] = False
    if report and pend and dt.date.fromisoformat(pend) < dt.date.fromisoformat(report) - dt.timedelta(days=10):
        rec["stale_numbers"] = True
        rec["flags"].append(f"财报数字停在{pend}，最新报告期是{report}")
    pd_ = rec.get("price_date")
    rec["price_stale"] = bool(pd_) and (as_of - dt.date.fromisoformat(pd_)).days > 7
    price, shares = rec.get("price"), rec.get("shares")
    rec["market_cap"] = price * shares if price is not None and shares is not None else None
    if rec["market_cap"] is not None and rec.get("debt") is not None and rec.get("cash") is not None:
        rec["ev"] = rec["market_cap"] + rec["debt"] - rec["cash"] - (rec.get("st_investments") or 0.0)
    else:
        rec["ev"] = None
    # 负债核对（非金融公司）：利息支出跟负债对不上，说明负债没取全
    if rec.get("sector") != "Financials":
        interest, debt = rec.get("interest_ttm"), rec.get("debt")
        if interest is not None and interest > 0 and debt is not None and (debt <= 0 or interest / debt > DEBT_RATE_MAX):
            rec["flags"].append("有息负债可能不全（利息支出对不上）")
            rec["debt_suspect"] = True


def write_csv(path: Path, records: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in records:
            row = dict(r)
            row["flags"] = "；".join(r.get("flags") or [])
            for k, v in list(row.items()):
                if isinstance(v, float):
                    row[k] = f"{v:.6g}" if abs(v) < 1e6 else f"{v:.0f}"
            w.writerow(row)


def read_phase_log() -> list[dict]:
    p = DATA / "phase1_log.csv"
    if not p.exists():
        return []
    with p.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def append_phase_log(run_date: dt.date, completeness: float, passed: bool):
    p = DATA / "phase1_log.csv"
    new = not p.exists()
    with p.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["run_date", "completeness", "pass"])
        w.writerow([run_date.isoformat(), f"{completeness:.4f}", str(passed)])


def write_meta(status: str, reason: str, run_utc: dt.datetime, extra: dict | None = None):
    meta = {"status": status, "reason": reason, "run_utc": run_utc.isoformat(timespec="seconds"),
            "run_sydney": run_utc.astimezone(ZoneInfo("Australia/Sydney")).isoformat(timespec="minutes")}
    meta.update(extra or {})
    (DATA / "latest").mkdir(parents=True, exist_ok=True)
    (DATA / "latest" / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def do_valuation(records: list[dict], health: dict, rate_info: dict, log: FetchLog, as_of: dt.date,
                 prices: dict, universe_notes: list[str]) -> None:
    """第二期：五项估值、红旗、各份名单。出错只记下来，不影响数据底座的结果。"""
    if rate_info.get("value") is None:
        log.add("估值", False, "没有美债利率，没算")
        return
    ref = load_reference(log)
    params = {"rf": rate_info["value"] / 100, "erp": ref["erp"]["value"] / 100, "erp_pct": ref["erp"]["value"],
              "erp_date": ref["erp"]["date"], "betas": ref["betas"], "cpi_factor": ref["cpi_factor"]["value"],
              "used_saved": ref["used_saved"]}
    blocked = {x["ticker"]: "数据不完整" for x in health.get("incomplete", [])}
    for r in records:
        a = anomalies(r)
        if a:
            blocked[r["ticker"]] = "数据异常：" + "；".join(a)
    results = lists.build(run_valuation(records, params, as_of, blocked), records)
    prev = lists.previous(DATA / "archive", as_of)
    chg = lists.changes(results, prev, {r["ticker"] for r in records})
    folders = [DATA / "latest", DATA / "archive" / as_of.isoformat()]
    lists.write_lists(folders, results, chg, as_of)
    text = lists.summary(results, chg, prev, as_of, universe_notes)
    for folder in folders:
        (folder / "candidates.md").write_text(text, encoding="utf-8")
    write_valuation(DATA / "latest" / "valuation.csv", results)
    write_valuation(DATA / "archive" / as_of.isoformat() / "valuation.csv", results)
    (DATA / "latest" / "valuation.md").write_text(summary_md(results, params, as_of), encoding="utf-8")
    if os.environ.get("RUN_CONTEXT") == "dev":
        write_ratio_history(DATA / "logs" / "ratio_history.csv", results)
        # 试算 AI 单独标准用的原料（只在测试分支写）：AI 相关公司每个季度末的12个月数字，不含股价
        keep = ["end", "revenue_ttm", "op_income_ttm", "net_income_ttm", "cfo_ttm", "capex_ttm", "sbc_ttm", "da_ttm", "interest_ttm", "fcf",
                "fcf_u", "equity", "debt", "cash", "st_investments", "market_cap", "ev", "revenue_q", "tsy10y"]
        pd.DataFrame([{"ticker": r["ticker"], **{k: x.get(k) for k in keep}} for r in results if r.get("ai_related") for x in r.get("_rows") or []]
                     ).to_csv(DATA / "logs" / "ai_inputs.csv", index=False, float_format="%.6g")
    n = sum(1 for r in results if r["status"] == "可估")
    log.add("估值", True, f"{n} 家可估，{sum(1 for r in results if r['status'] == '出错')} 家出错；"
            + "，".join(f"{b} {len(lists.pick(results, b))}" for b in (lists.CAND, lists.BACKUP, lists.TRAP, lists.WATCH, lists.SKIP)))
    do_tracking(results, records, prices, log, as_of)


def do_tracking(results: list[dict], records: list[dict], prices: dict, log: FetchLog, as_of: dt.date) -> None:
    """跟踪表：只有正式的每周运行（和测试分支）才记候选；收益只写百分比。"""
    if os.environ.get("RUN_CONTEXT") not in ("schedule", "dev"):
        return
    sig = tracking.add_signals(DATA / "tracking" / "signals.csv", lists.pick(results, lists.CAND), RULE_VERSION, as_of)
    by_ticker = {r["ticker"]: prices.get(r["price_ticker"]) for r in records}
    extra = sorted({s["ticker"] for s in sig} - {t for t, p in by_ticker.items() if p is not None} | {tracking.BENCH})
    by_ticker.update(fetch_prices(extra, FetchLog()))        # 标普500基准，加上已经调出指数的老候选
    if by_ticker.get(tracking.BENCH) is None:
        log.add("跟踪表", False, "标普500基准没取到")
    tracking.write(DATA / "latest" / "tracking.csv", tracking.compute(sig, by_ticker))


def main() -> int:
    run_utc = dt.datetime.now(dt.timezone.utc)
    as_of = run_utc.date()
    log = FetchLog()
    latest = DATA / "latest"
    latest.mkdir(parents=True, exist_ok=True)

    try:
        raw, companies = fetch_universe(log)
    except Exception as e:  # noqa: BLE001
        write_meta("fail", f"成分股名单下载失败：{scrub(repr(e))}", run_utc)
        return 2
    old_list = pd.read_csv(latest / "companies.csv") if (latest / "companies.csv").exists() else None
    universe_notes = member_changes(old_list, companies) + companies.attrs.get("fix_notes", [])
    companies.to_csv(latest / "companies.csv", index=False)
    dual = [f"{r.ticker}：{r.tickers}" for r in companies.itertuples() if " " in r.tickers]

    try:
        client = SecClient()
    except MissingContact as e:
        log.add("SEC 财报", False, str(e))
        write_meta("fail", "缺少 SEC_CONTACT_EMAIL，没有下载财报", run_utc)
        (latest / "health.md").write_text(
            f"# 数据健康报告 {as_of.isoformat()}\n\n没有运行：缺少 SEC_CONTACT_EMAIL（仓库的加密设置里还没放联系邮箱）。\n",
            encoding="utf-8")
        return 2

    records: list[dict] = []
    details: dict = {}
    rows = companies.to_dict("records")
    with ThreadPoolExecutor(max_workers=SEC_WORKERS) as pool:
        futs = {pool.submit(process_company, client, c, as_of): c["ticker"] for c in rows}
        for i, fut in enumerate(as_completed(futs), 1):
            rec, detail = fut.result()
            records.append(rec)
            details[rec["ticker"]] = detail
            if i % 50 == 0:
                print(f"[sec] {i}/{len(rows)}", flush=True)
    errors = [r["ticker"] for r in records if r.get("error")]
    log.add("SEC 财报和申报历史", len(errors) <= 0.02 * len(records),
            f"{len(records) - len(errors)}/{len(records)} 成功" + (f"，出错 {errors[:10]}" if errors else ""))

    price_tickers = sorted({r["price_ticker"] for r in records})
    prices = fetch_prices(price_tickers, log)
    # SEC 里取不到股数的少数公司（多类股票、合并申报）：用 Yahoo 报的总市值÷价格倒推，并标出来
    no_shares = [r for r in records if r.get("shares") is None and not r.get("error")]
    if 0 < len(no_shares) <= 60:
        got = 0
        for r in no_shares:
            ym = yahoo_market_cap(r["price_ticker"])
            if ym is not None:
                r["shares"] = ym[0] / ym[1]
                r["shares_source"] = "Yahoo 总市值÷价格（备用）"
                r.setdefault("flags", []).append("SEC 取不到股数，用 Yahoo 总市值倒推")
                got += 1
        log.add("Yahoo 备用股数", got == len(no_shares), f"{got}/{len(no_shares)} 家补上")
    for rec in records:
        pdf = prices.get(rec["price_ticker"])
        finish_record(rec, summarize(pdf), as_of,
                      splits=pdf["Stock Splits"].fillna(0) if pdf is not None and "Stock Splits" in pdf.columns else None)

    tsy, src = fetch_10y(log)
    rate_info = {"value": None, "date": None, "source": None, "start": None}
    if tsy is not None:
        rate_info = {"value": float(tsy.iloc[-1]), "date": tsy.index[-1].date().isoformat(), "source": src,
                     "start": tsy.index[0].date().isoformat()}
    (latest / "rates.json").write_text(json.dumps(rate_info, ensure_ascii=False, indent=2), encoding="utf-8")

    # 历史数据：按拆股调整股数，算每个季度末的市值和企业价值（全量不写进仓库，只写覆盖情况和抽查公司的样本）
    for rec in records:
        rec["_history"] = add_market_data(rec.get("_history") or [], prices.get(rec["price_ticker"]), tsy)
    sample_dir = latest / "history_sample"
    sample_dir.mkdir(parents=True, exist_ok=True)
    for rec in records:
        if rec["ticker"] in SPOT_CHECK and rec.get("_history"):
            # 股价是第三方行情，不写进公开仓库；只写算出来的市值和企业价值
            pd.DataFrame(rec["_history"]).drop(columns=["price"], errors="ignore").to_csv(
                sample_dir / f"{rec['ticker']}.csv", index=False, float_format="%.6g")

    records.sort(key=lambda r: r["ticker"])
    phase_log = read_phase_log()
    health = build_health(records, log.entries, rate_info, as_of, dual, phase_log)
    if os.environ.get("RUN_CONTEXT") == "schedule":
        # 只有正式的每周定时运行才计入第一期"连续3周"
        append_phase_log(as_of, health["completeness"], health["pass"])
        health["phase1_consecutive_passes"] = consecutive_passes(read_phase_log())

    write_csv(latest / "fundamentals.csv", records)
    (latest / "health.json").write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")
    (latest / "health.md").write_text(health_markdown(health), encoding="utf-8")
    (latest / "spot_check.md").write_text(spot_check_markdown(records, details, as_of), encoding="utf-8")
    (latest / "tag_gaps.md").write_text(gaps_markdown(records, as_of), encoding="utf-8")
    (latest / "history_coverage.md").write_text(history_markdown(records, as_of), encoding="utf-8")
    archive = DATA / "archive" / as_of.isoformat()
    write_csv(archive / "fundamentals.csv", records)
    (archive / "health.json").write_text(json.dumps(health, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        do_valuation(records, health, rate_info, log, as_of, prices, universe_notes)
    except Exception as e:  # noqa: BLE001
        log.add("估值", False, scrub(repr(e))[:300])

    status = "ok" if health["pass"] else "partial"
    write_meta(status, f"完整率 {health['completeness']:.1%}", run_utc,
               {"companies": health["companies"], "complete": health["complete"],
                "valuation": [{k: e.get(k) for k in ("ok", "detail")} for e in log.entries if e.get("source") == "估值"]})
    print(f"[done] {status}：完整率 {health['completeness']:.1%}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

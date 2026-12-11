"""隐私检查：公开仓库里不能出现用户的财产、持仓、账户、密钥和身份信息。

本仓库是公开的。用户的要求：财产、持仓、个人信息绝不能泄露到任何公开的地方。
这个脚本在两处自动运行，查出问题就停下，不提交也不推送：
  - 每周运行提交结果之前（.github/workflows/weekly.yml、dev-test.yml）
  - 测试（tests/test_privacy.py 检查整个仓库）

查的内容（命中即失败；输出里只给文件、行号和类别，不打印命中的值本身）：
  密钥       私钥文件头、接口 id / key / token 赋值、按文件名识别的密钥和配置文件
  账户       "账户 / 账号 / account" 附近的长串数字、银行卡式号码
  财产持仓   持仓市值、账户净资产、可用资金、持股数量、成本价、盈亏等字段后面跟着数字
  身份       邮箱（白名单除外）、电话号码、证件号码、电脑名称、Claude 用户编号
  Norgate    Norgate 数据按许可不能进仓库：按文件名和内容标记识别

用法：python tools/privacy_check.py [文件或目录 ...]    不给参数时检查 git 跟踪的全部文件
退出码：0 通过；1 查出问题
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

EMAIL_OK = re.compile(r"(?i)^(noreply@anthropic\.com|[^@\s]+@users\.noreply\.github\.com|[^@\s]+@example\.(com|org))$")

RULES: list[tuple[str, re.Pattern]] = [
    ("密钥：私钥文件头", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("密钥：接口 id/key/token 赋值", re.compile(
        r"(?i)\b(tiger_?id|private_?key|secret_?key|access_?token|api_?secret|app_?secret|api_?key)\b\s*[:=]\s*[\"']?"
        r"[A-Za-z0-9+/_\-]{12,}")),
    ("账户：号码", re.compile(r"(?i)(账户|帐户|账号|帐号|户口|account(?:_?(?:id|no|number))?)\s*[:=：#]?\s*[\"']?\d[\d \-]{5,}\d")),
    ("账户：银行卡式号码", re.compile(r"(?<![\d.\-])(?:\d{4}[ \-]){3}\d{4}(?![\d.\-])")),
    ("财产持仓：带数值的字段", re.compile(
        r"(?i)(持仓市值|账户净资产|账户资产|可用资金|现金余额|持股数量|持仓数量|持仓成本|成本价|浮动盈亏|已实现盈亏|"
        r"net_?liquidation|market_?value|cash_?balance|buying_?power|unrealized_?pnl|realized_?pnl|average_?cost|"
        r"position_?qty|quantity)\s*[\"']?\s*[:=：]\s*[\"']?[$¥€A]?\$?\s*-?\d")),
    ("身份：电话号码", re.compile(r"(?<![\d.])(?:\+61[ \-]?\d(?:[ \-]?\d){8}|\+86[ \-]?1\d{10}|04\d{2}[ \-]?\d{3}[ \-]?\d{3})(?![\d.])")),
    ("身份：证件号码", re.compile(r"(?i)(护照|身份证|驾照|驾驶证|税号|passport|TFN|tax file number|driver'?s? licen[cs]e)\s*(号码|号|no\.?|number)?\s*[:=：#]\s*[A-Z0-9]{6,}")),
    ("身份：电脑名称", re.compile(r"\bDESKTOP-[A-Z0-9]{6,}\b")),
    ("身份：Claude 用户编号", re.compile(r"\bu_[A-Za-z0-9]{20,}\b")),
    ("Norgate 数据", re.compile(r"(?i)\bnorgatedata\.(price_timeseries|index_constituent_timeseries|assetid)")),
]
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

BAD_NAMES = re.compile(r"(?i)(\.pem|\.key|\.p12|\.pfx|\.keystore)$|(^|/)\.env(\.|$)|private_key|credentials?\.json$|norgate.*\.(csv|parquet|pkl|xlsx)$")
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".xlsx", ".xls", ".zip", ".gz", ".parquet", ".pkl", ".ico", ".pdf"}


def tracked_files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [ROOT / p for p in out.decode("utf-8").split("\0") if p]


def expand(args: list[str]) -> list[Path]:
    if not args:
        return tracked_files()
    files: list[Path] = []
    for a in args:
        p = Path(a)
        p = p if p.is_absolute() else Path.cwd() / p
        files += sorted(x for x in p.rglob("*") if x.is_file() and ".git" not in x.parts) if p.is_dir() else [p]
    return files


def text_of(path: Path) -> str | None:
    if path.suffix.lower() in BINARY:
        return None
    data = path.read_bytes()
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", "replace")


def scan_text(text: str) -> list[tuple[int, str]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for name, rx in RULES:
            if rx.search(line):
                found.append((n, name))
        for m in EMAIL.finditer(line):
            if not EMAIL_OK.match(m.group(0)):
                found.append((n, "身份：邮箱"))
    return found


def scan(paths: list[Path]) -> list[str]:
    problems = []
    for path in paths:
        if not path.exists():
            continue
        try:
            rel = path.resolve().relative_to(ROOT).as_posix()
        except ValueError:
            rel = str(path)
        if BAD_NAMES.search(rel):
            problems.append(f"{rel}: 密钥、配置或 Norgate 文件不能放进公开仓库（按文件名判断）")
            continue
        text = text_of(path)
        if text is None:
            continue
        for n, name in scan_text(text):
            problems.append(f"{rel}:{n}: {name}")
    return problems


def main(argv: list[str]) -> int:
    problems = scan(expand(argv))
    if problems:
        print("隐私检查未通过：公开仓库里不能出现财产、持仓、账户、密钥或身份信息。以下位置需要处理（不显示命中的值）：")
        for p in problems[:50]:
            print("  " + p)
        if len(problems) > 50:
            print(f"  …… 另有 {len(problems) - 50} 处")
        return 1
    print("隐私检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

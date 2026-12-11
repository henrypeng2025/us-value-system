"""公共工具：采集日志、带重试的下载。"""
from __future__ import annotations

import os
import re
import time

import requests

SECRET_VARS = ("FRED_API_KEY", "SEC_CONTACT_EMAIL")
_KEY_IN_URL = re.compile(r"(?i)(api_key=)[^&\s'\"]+")


def scrub(text: str) -> str:
    """把密钥和联系邮箱从文字里抹掉（错误信息里可能带着网址或请求头）。"""
    out = _KEY_IN_URL.sub(r"\1***", str(text))
    for var in SECRET_VARS:
        v = os.environ.get(var, "").strip()
        if v:
            out = out.replace(v, "***")
    return out

BROWSER_UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}


class FetchLog:
    """记录每个数据源成功与否。只记来源、结果、最新日期，不记请求头（里面有联系邮箱）。"""

    def __init__(self):
        self.entries: list[dict] = []

    def add(self, source: str, ok: bool, detail: str = "", last_date: str | None = None):
        detail = scrub(detail)
        self.entries.append({"source": source, "ok": ok, "detail": detail[:300], "last_date": last_date})
        print(f"[fetch] {source}: {'OK' if ok else 'FAIL'} {last_date or ''} {detail[:200]}", flush=True)


def http_get(url: str, headers: dict | None = None, timeout: int = 60, retries: int = 3,
             session: requests.Session | None = None) -> requests.Response:
    """下载一个网址；非 200 或出错时重试，最后仍失败就抛异常。"""
    last_exc: Exception | None = None
    getter = session.get if session is not None else requests.get
    for attempt in range(retries):
        try:
            r = getter(url, headers=headers or BROWSER_UA, timeout=timeout)
            if r.status_code == 200:
                return r
            last_exc = RuntimeError(f"HTTP {r.status_code}")
        except Exception as e:  # noqa: BLE001
            last_exc = e
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET failed after {retries} tries: {last_exc!r}")

"""SEC 官方接口客户端。

SEC 的访问规则：请求里要写明身份（联系方式），每秒不超过 10 次。
联系邮箱只从环境变量 SEC_CONTACT_EMAIL 读取（GitHub 加密设置），不写进代码、不打印、不进日志。
"""
from __future__ import annotations

import os
import threading
import time

import requests

from .config import SEC_FACTS_URL, SEC_MAX_PER_SECOND, SEC_SUBMISSIONS_URL


class MissingContact(RuntimeError):
    """没有配置 SEC 要求的联系邮箱。"""


class RateLimiter:
    """多线程共用的限速器：任意 1 秒内最多 max_per_second 次。"""

    def __init__(self, max_per_second: int):
        self.interval = 1.0 / max_per_second
        self.lock = threading.Lock()
        self.next_time = 0.0

    def wait(self):
        with self.lock:
            now = time.monotonic()
            if now < self.next_time:
                time.sleep(self.next_time - now)
                now = time.monotonic()
            self.next_time = now + self.interval


class SecClient:
    def __init__(self, email: str | None = None, max_per_second: int = SEC_MAX_PER_SECOND):
        email = (email if email is not None else os.environ.get("SEC_CONTACT_EMAIL", "")).strip()
        if not email or "@" not in email:
            raise MissingContact("缺少 SEC_CONTACT_EMAIL（SEC 要求请求里带联系邮箱）")
        self._headers = {"User-Agent": f"us-value-system {email}", "Accept-Encoding": "gzip, deflate"}
        self.limiter = RateLimiter(max_per_second)
        self.local = threading.local()

    def _session(self) -> requests.Session:
        s = getattr(self.local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update(self._headers)
            self.local.session = s
        return s

    def get_json(self, url: str, retries: int = 4) -> dict | None:
        """返回 JSON；404 返回 None；其它错误重试，最后抛异常。"""
        last: Exception | None = None
        for attempt in range(retries):
            self.limiter.wait()
            try:
                r = self._session().get(url, timeout=90)
                if r.status_code == 200:
                    return r.json()
                if r.status_code == 404:
                    return None
                last = RuntimeError(f"HTTP {r.status_code}")
                # 429/403 说明请求太快或被暂时限制，多等一会
                time.sleep((10 if r.status_code in (403, 429) else 3) * (attempt + 1))
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"SEC 请求失败：{last!r}")

    def get_bytes(self, url: str, retries: int = 4) -> bytes | None:
        """原始文件（XBRL 原文）；404 返回 None。"""
        last: Exception | None = None
        for attempt in range(retries):
            self.limiter.wait()
            try:
                r = self._session().get(url, timeout=120)
                if r.status_code == 200:
                    return r.content
                if r.status_code == 404:
                    return None
                last = RuntimeError(f"HTTP {r.status_code}")
                time.sleep((10 if r.status_code in (403, 429) else 3) * (attempt + 1))
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"SEC 请求失败：{last!r}")

    def companyfacts(self, cik: int) -> dict | None:
        return self.get_json(SEC_FACTS_URL.format(cik=cik))

    def submissions(self, cik: int) -> dict | None:
        return self.get_json(SEC_SUBMISSIONS_URL.format(cik=cik))

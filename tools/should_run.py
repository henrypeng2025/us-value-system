"""每周任务的闸门：决定这一次要不要真的跑。

- 手动触发或推送：一定跑
- 周六下午的正式运行：一定跑
- 周日上午的补跑：只有周六那次没成功（或根本没跑）才跑

输出给 GitHub Actions：run=yes 或 run=no
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RETRY_CRON = "23 22 * * 6"


def decide(event: str, cron: str, meta: dict | None, now: dt.datetime) -> bool:
    if event != "schedule" or cron != RETRY_CRON:
        return True
    if not meta or meta.get("status") != "ok":
        return True
    try:
        last = dt.datetime.fromisoformat(meta["run_utc"])
    except (KeyError, ValueError):
        return True
    return (now - last) > dt.timedelta(hours=30)


def main() -> int:
    meta_path = ROOT / "data" / "latest" / "run_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
    now = dt.datetime.now(dt.timezone.utc)
    ok = decide(os.environ.get("GITHUB_EVENT_NAME", ""), os.environ.get("SCHEDULE_CRON", ""), meta, now)
    print(f"run={'yes' if ok else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations
from datetime import datetime, timezone


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_ms() -> int:
    """可核墙钟：UTC 毫秒，时间窗留样的唯一计时依据。"""
    return int(datetime.now(timezone.utc).timestamp() * 1000)


def row_dict(row) -> dict:
    return dict(row) if row is not None else {}

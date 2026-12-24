"""延时一次性任务时间校验。

只接受带时区的 RFC 3339 时间，秒固定为 00，且必须晚于当前时间。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

MAX_LENGTH = 40
# 与 Dagu 一次性 schedule 的时间格式保持一致。
RUN_AT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00(?:Z|[+-]\d{2}:\d{2})$")


def validate_run_at(value, now=None, require_future=True):
    """校验并返回 run_at 字符串。"""
    if not isinstance(value, str):
        raise ValueError("run_at 必须是 RFC 3339 时间字符串")
    text = value.strip()
    if not text:
        raise ValueError("run_at 不能为空")
    if len(text) > MAX_LENGTH or not RUN_AT_RE.match(text):
        raise ValueError(
            "run_at 必须是带时区的 RFC 3339 时间，秒固定为 00，"
            "例如 2099-12-24T09:15:00+08:00"
        )
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        raise ValueError("run_at 不是合法时间") from None
    if parsed.tzinfo is None:
        raise ValueError("run_at 必须带时区偏移或 Z")
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    if require_future and parsed <= reference:
        raise ValueError("run_at 必须晚于当前时间")
    return text

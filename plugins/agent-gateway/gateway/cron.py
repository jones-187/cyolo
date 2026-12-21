"""5 段 cron 表达式校验。

只接受数字、`*`、列表、范围和步长；不接受 `@daily` 等描述符和英文月份/星期名。
"""

from __future__ import annotations

import re

FIELD_SPECS = (
    (0, 59, "分钟"),
    (0, 23, "小时"),
    (1, 31, "日期"),
    (1, 12, "月份"),
    (0, 6, "星期"),
)
MAX_LENGTH = 100
_DIGITS = re.compile(r"^[0-9]+$")


def _parse_number(text, lo, hi, label):
    if not _DIGITS.match(text):
        raise ValueError(f"{label}不是数字：{text}")
    value = int(text)
    if not lo <= value <= hi:
        raise ValueError(f"{label}超出范围 {lo}-{hi}：{text}")
    return value


def _validate_field(field, lo, hi, label):
    if not field:
        raise ValueError(f"{label}字段为空")
    for item in field.split(","):
        if not item:
            raise ValueError(f"{label}字段有空列表项")
        pieces = item.split("/")
        if len(pieces) > 2:
            raise ValueError(f"{label}字段步长格式不合法：{item}")
        base = pieces[0]
        if len(pieces) == 2:
            if not _DIGITS.match(pieces[1]) or int(pieces[1]) <= 0:
                raise ValueError(f"{label}字段步长必须是正整数：{item}")
        if base == "*":
            continue
        if "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2:
                raise ValueError(f"{label}字段范围格式不合法：{item}")
            start = _parse_number(bounds[0], lo, hi, label)
            end = _parse_number(bounds[1], lo, hi, label)
            if start > end:
                raise ValueError(f"{label}字段范围起点大于终点：{item}")
        else:
            _parse_number(base, lo, hi, label)


def validate_cron(expression):
    """校验并规范化 5 段 cron 表达式，返回单空格分隔的字符串。"""
    if not isinstance(expression, str):
        raise ValueError("schedule 必须是 5 段 cron 字符串")
    normalized = " ".join(expression.split())
    if not normalized:
        raise ValueError("schedule 必须是 5 段 cron 表达式")
    if len(normalized) > MAX_LENGTH:
        raise ValueError("schedule 过长")
    fields = normalized.split(" ")
    if len(fields) != 5:
        raise ValueError("schedule 必须是 5 段 cron 表达式")
    for field, (lo, hi, label) in zip(fields, FIELD_SPECS):
        _validate_field(field, lo, hi, label)
    return normalized

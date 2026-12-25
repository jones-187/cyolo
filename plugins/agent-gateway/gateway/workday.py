"""中国法定工作日判断。

节假日表按年保存在 `holidays/<年份>.json`，只列落在工作日的法定节假日和
落在周末的调休补班日；普通周末按星期几判断。表里没有的年份按周末规则判断，
并在 stderr 打警告，不静默当作工作日。

只依赖标准库，宿主和容器都能直接运行：

    cyolo-workday-check [--date YYYY-MM-DD]

stdout 输出一行 `<run|skip> <日期> <说明>`：工作日是 `run`，周末或法定节假日是 `skip`。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HOLIDAY_DIR = Path(__file__).resolve().parent / "holidays"
TZ_OFFSET = timedelta(hours=8)
WEEKDAY_NAMES = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def load_year(year, data_dir=None):
    """读取指定年份的节假日表；没有该年数据时返回 None。"""
    directory = Path(data_dir) if data_dir else HOLIDAY_DIR
    path = directory / f"{year}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def china_today(now=None):
    """按中国标准时间（UTC+8，无夏令时）返回今天的日期。"""
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    return reference.astimezone(timezone(TZ_OFFSET)).date()


def classify(day, data_dir=None, warn=None):
    """判断 `day` 是不是中国法定工作日，返回 (是否工作日, 说明)。"""
    text = day.isoformat()
    weekday = WEEKDAY_NAMES[day.weekday()]
    data = load_year(day.year, data_dir)
    if data is None:
        message = f"{day.year} 年节假日表缺失，按周末规则判断"
        (warn or (lambda _msg: None))(message)
        if day.weekday() >= 5:
            return False, f"{weekday} 周末（{message}）"
        return True, f"{weekday} 工作日（{message}）"
    makeup = data.get("makeup_workdays") or []
    if text in makeup:
        return True, f"{weekday} 调休补班"
    holidays = data.get("holidays") or {}
    if text in holidays:
        return False, f"{weekday} {holidays[text]}"
    if day.weekday() >= 5:
        return False, f"{weekday} 周末"
    return True, f"{weekday} 工作日"


def main(argv=None):
    parser = argparse.ArgumentParser(description="判断指定日期是否为中国法定工作日")
    parser.add_argument("--date", help="YYYY-MM-DD，默认取中国标准时间的今天")
    args = parser.parse_args(argv)
    if args.date:
        try:
            day = date.fromisoformat(args.date)
        except ValueError:
            parser.error(f"日期不合法：{args.date}")
        if day.isoformat() != args.date:
            parser.error(f"日期不合法：{args.date}")
    else:
        day = china_today()
    workday, reason = classify(
        day, warn=lambda message: print(f"警告：{message}", file=sys.stderr)
    )
    print(f"{'run' if workday else 'skip'} {day.isoformat()} {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

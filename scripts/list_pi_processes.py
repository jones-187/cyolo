#!/usr/bin/env python3
"""列出容器内的 Pi 进程，供 cyolo clean 展示。只读 /proc，不改任何状态。

输出每行一个进程，字段用制表符分隔：PID、启动时间、存活时长、内存 MB、起始时间戳。
最后一项供宿主侧脚本 scripts/match_pi_clients.py 配对终端用。
没有 Pi 进程时不输出任何行。脚本经标准输入送进容器，所以无法 import 同目录模块。
"""

import os
import time
from pathlib import Path


def is_pi(arguments):
    """判定是否 Pi 进程；与 scripts/check_pi_processes.py 中的同名函数保持一致。"""
    if not arguments:
        return False
    executable = Path(arguments[0]).name
    if executable == "pi":
        return True
    if executable not in ("node", "nodejs"):
        return False
    for argument in arguments[1:]:
        if argument.startswith("-"):
            continue
        if Path(argument).name == "pi":
            return True
        return "/@earendil-works/pi-coding-agent/" in argument and argument.endswith("/cli.js")
    return False


def start_time(pid):
    """读 /proc/<pid>/stat 的第 22 个字段，换算成起始时间戳。"""
    raw = Path(f"/proc/{pid}/stat").read_text()
    ticks = int(raw[raw.rindex(")") + 2:].split()[19])
    return boot_time() + ticks / os.sysconf("SC_CLK_TCK")


def boot_time():
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    raise RuntimeError("读取不到 btime")


def resident_mb(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) // 1024
    return 0


def duration(seconds):
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分"
    return f"{minutes} 分钟"


def main():
    now = time.time()
    rows = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            arguments = (entry / "cmdline").read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if not is_pi([argument for argument in arguments if argument]):
            continue
        pid = int(entry.name)
        try:
            began = start_time(pid)
            rss = resident_mb(pid)
        except (OSError, ValueError, IndexError):
            continue
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(began))
        rows.append((began, f"{pid}\t{started}\t{duration(now - began)}\t{rss}\t{int(began)}"))
    for _, row in sorted(rows):
        print(row)


if __name__ == "__main__":
    main()

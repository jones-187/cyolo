#!/usr/bin/env python3
"""结束容器内的 Pi 进程：先 SIGTERM，超时仍未退出再 SIGKILL。

由 cyolo clean 经标准输入送进容器执行，参数是制表符无关的“PID:起始时间戳”。
发送信号前按启动时间核对 PID，起始时间对不上（已退出或被复用）就不发信号。
输出每行一个“结果<TAB>PID”：gone 处理前已退出，term 收到 SIGTERM 后退出，
kill 超时后被 SIGKILL 强制结束，stuck 强制结束后仍未退出。
"""

import os
import signal
import sys
import time
from pathlib import Path

# 给 Pi 优雅关闭（保存会话、清理扩展）留的时间。
GRACE_SECONDS = 5.0
KILL_WAIT_SECONDS = 2.0
POLL_SECONDS = 0.1
START_TOLERANCE_SECONDS = 2.0


def boot_time():
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    raise RuntimeError("读取不到 btime")


def process_start(pid):
    """返回存活进程的起始时间戳；进程不存在或已是僵尸时返回 None。"""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    fields = raw[raw.rindex(")") + 2:].split()
    if fields[0] in ("Z", "X"):
        return None
    ticks = int(fields[19])
    return boot_time() + ticks / os.sysconf("SC_CLK_TCK")


def still_target(pid, started):
    current = process_start(pid)
    return current is not None and abs(current - started) <= START_TOLERANCE_SECONDS


def survivors(pending, timeout):
    """返回等待 timeout 秒后仍未退出的目标。"""
    deadline = time.monotonic() + timeout
    while True:
        pending = [(pid, started) for pid, started in pending if still_target(pid, started)]
        if not pending or time.monotonic() >= deadline:
            return pending
        time.sleep(POLL_SECONDS)


def parse_targets(arguments):
    targets = []
    for argument in arguments:
        pid_text, separator, start_text = argument.partition(":")
        if not separator:
            raise SystemExit(f"目标格式错误：{argument}")
        targets.append((int(pid_text), float(start_text)))
    return targets


def main():
    targets = parse_targets(sys.argv[1:])
    gone = []
    termed = []
    pending = []
    for pid, started in targets:
        if not still_target(pid, started):
            gone.append(pid)
            continue
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            gone.append(pid)
            continue
        termed.append(pid)
        pending.append((pid, started))

    pending = survivors(pending, GRACE_SECONDS)

    forced = []
    for pid, started in pending:
        try:
            os.kill(pid, signal.SIGKILL)
            forced.append(pid)
        except ProcessLookupError:
            pass

    still_running = survivors(pending, KILL_WAIT_SECONDS) if forced else []
    stuck = {pid for pid, _ in still_running}
    exited = [pid for pid in termed if pid not in forced and pid not in stuck]
    killed = [pid for pid in forced if pid not in stuck]
    for outcome, pids in (("gone", gone), ("term", exited), ("kill", killed), ("stuck", [pid for pid, _ in still_running])):
        for pid in pids:
            print(f"{outcome}\t{pid}")


if __name__ == "__main__":
    main()

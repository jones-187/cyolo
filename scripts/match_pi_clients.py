#!/usr/bin/env python3
"""给容器内的 Pi 进程标上宿主侧是否还有终端。

读 scripts/list_pi_processes.py 的制表符输出（标准输入），扫描宿主 /proc 里的
docker exec 客户端，按起始时刻配对，输出同样的行并追加一列：连着 / 已断 / 多个。
第一行固定输出 #clients=<客户端个数>。

判据是「谁还在拉这个终端」：容器里的 pty 主端由 Docker 守护进程持有，孤儿和活会话
都看得到主端，所以只能在宿主侧数 docker exec 客户端。
"""

import os
import sys
from pathlib import Path

# 实测同一次会话里，客户端与容器内 pi 进程的起始时刻相差 3.5 秒。
TOLERANCE_SECONDS = 30.0
# 进程行的字段位置，与 scripts/list_pi_processes.py 的输出顺序对应。
START_EPOCH_FIELD = 4


def boot_epoch():
    for line in Path("/proc/stat").read_text().splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    raise RuntimeError("读取不到 btime")


def start_epoch(entry, boot):
    raw = (Path(entry) / "stat").read_text()
    ticks = int(raw[raw.rindex(")") + 2:].split()[19])
    return boot + ticks / os.sysconf("SC_CLK_TCK")


def exec_clients(container, boot):
    """找出所有 `docker exec ... <容器> pi ...` 的宿主进程起始时刻。"""
    clients = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = [item for item in (entry / "cmdline").read_bytes().decode(errors="replace").split("\0") if item]
        except OSError:
            continue
        if len(argv) < 3 or Path(argv[0]).name != "docker" or argv[1] != "exec":
            continue
        if container not in argv:
            continue
        rest = argv[argv.index(container) + 1:]
        if rest[:1] != ["pi"]:
            continue
        if "--version" in rest:
            continue
        try:
            clients.append(start_epoch(entry, boot))
        except (OSError, ValueError, IndexError):
            continue
    return clients


def classify(process_start, clients, tolerance=TOLERANCE_SECONDS):
    matched = [client for client in clients if abs(client - process_start) <= tolerance]
    if not matched:
        return "已断"
    if len(matched) > 1:
        return "多个"
    return "连着"


def main():
    container = sys.argv[1] if len(sys.argv) > 1 else "pi_yolo_env"
    boot = boot_epoch()
    clients = exec_clients(container, boot)
    print(f"#clients={len(clients)}")
    for row in sys.stdin.read().splitlines():
        if not row:
            continue
        fields = row.split("\t")
        if len(fields) <= START_EPOCH_FIELD:
            sys.exit("进程行缺少起始时间戳列，未做任何清理。")
        state = classify(float(fields[START_EPOCH_FIELD]), clients)
        print("\t".join(fields + [state]))


if __name__ == "__main__":
    main()

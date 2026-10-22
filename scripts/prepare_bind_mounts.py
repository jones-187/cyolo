#!/usr/bin/env python3
"""创建容器前检查读写挂载的宿主目录。

Docker 在 bind 源路径缺失时会以 root 建一个空目录，容器用户随后写不进去。
$HOME 下缺失的目录在这里以宿主用户建好，其余情况明确拒绝创建容器。

判据是宿主用户能不能在目录里建文件，而不是属主是否本人：`/tmp` 属主是 root
但 1777 可写，按属主比对会把它误判成不可用。
"""

import grp
import json
import os
import pwd
import sys
from pathlib import Path


def writable(path):
    return os.access(path, os.W_OK | os.X_OK)


def describe(path):
    info = os.stat(path)
    try:
        user = pwd.getpwuid(info.st_uid).pw_name
    except KeyError:
        user = str(info.st_uid)
    try:
        group = grp.getgrgid(info.st_gid).gr_name
    except KeyError:
        group = str(info.st_gid)
    return f"{user}:{group}，权限 {info.st_mode & 0o777:o}"


def writable_sources(config):
    sources = []
    for service in config["services"].values():
        for volume in service.get("volumes", []):
            if volume["type"] != "bind" or volume.get("read_only"):
                continue
            if volume["source"] not in sources:
                sources.append(volume["source"])
    return sources


def main():
    try:
        config = json.load(sys.stdin)
    except json.JSONDecodeError:
        print("无法解析 Compose 配置 JSON。", file=sys.stderr)
        return 1
    home = Path(os.environ["HOME"])
    homes = {home, home.resolve()}
    host_user = os.environ["HOST_USER"]
    chown = f"sudo chown -R {host_user}:{os.environ['HOST_GID']}"
    for source in writable_sources(config):
        path = Path(source)
        if path.exists():
            if writable(path):
                continue
            print(f"宿主目录不可写：{path}", file=sys.stderr)
            print(f"  当前属主 {describe(path)}；容器以 {host_user} 运行，写入会失败。", file=sys.stderr)
            print(f"  修复：{chown} {path}", file=sys.stderr)
            return 1
        if not any(base == path or base in path.parents for base in homes):
            print(f"宿主目录不存在：{path}", file=sys.stderr)
            print(f"  不在 {home} 下，不会自动创建；请确认该路径已挂载，或先手工创建。", file=sys.stderr)
            return 1
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            print(f"无法创建宿主目录：{path}（{error.strerror}）", file=sys.stderr)
            print(f"  检查上级目录的属主和权限；必要时 {chown} {path.parent}", file=sys.stderr)
            return 1
        print(f"已创建宿主目录：{path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

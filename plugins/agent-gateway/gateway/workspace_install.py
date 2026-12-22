from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SOURCE_DIR = PLUGIN_DIR / "workspace"
MANIFEST_NAME = ".agent-gateway-workspace.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_files() -> list[Path]:
    if not SOURCE_DIR.is_dir():
        raise SystemExit(f"找不到工作区默认文件目录：{SOURCE_DIR}")
    files = []
    for path in sorted(SOURCE_DIR.rglob("*")):
        if path.is_file():
            files.append(path.relative_to(SOURCE_DIR))
    return files


def load_manifest(target: Path) -> dict:
    path = target / MANIFEST_NAME
    if not path.is_file():
        return {"schema": 1, "files": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"读取安装清单失败：{path}：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        raise SystemExit(f"安装清单格式不正确：{path}")
    data.setdefault("schema", 1)
    return data


def write_manifest(target: Path, manifest: dict) -> None:
    path = target / MANIFEST_NAME
    temp = target / f".{MANIFEST_NAME}.tmp"
    temp.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def unique_backup_path(dest: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = dest.with_name(f"{dest.name}.bak-{stamp}")
    index = 1
    while backup.exists():
        backup = dest.with_name(f"{dest.name}.bak-{stamp}-{index}")
        index += 1
    return backup


def copy_default(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    mode = stat.S_IMODE(src.stat().st_mode)
    os.chmod(dest, mode)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="cyolo-agent-gateway-install-workspace",
        description="把 agent-gateway 插件自带的工作区默认文件安装到指定目录。",
    )
    parser.add_argument(
        "target",
        nargs="?",
        default=str(Path.home() / "projects" / "agent-tasks"),
        help="目标工作目录，默认 ~/projects/agent-tasks",
    )
    parser.add_argument("--dry-run", action="store_true", help="只显示将要执行的操作")
    parser.add_argument("--force", action="store_true", help="覆盖已存在文件，覆盖前先备份")
    args = parser.parse_args(argv)

    target = Path(args.target).expanduser()
    if target.exists() and not target.is_dir():
        print(f"目标不是目录：{target}", file=sys.stderr)
        return 1
    manifest = load_manifest(target) if target.exists() else {"schema": 1, "files": {}}
    files = source_files()
    if not args.dry_run:
        target.mkdir(parents=True, exist_ok=True)
    for rel in files:
        src = SOURCE_DIR / rel
        dest = target / rel
        key = rel.as_posix()
        source_hash = sha256_file(src)
        if not dest.exists():
            if args.dry_run:
                print(f"[dry-run] 将安装: {key}")
            else:
                copy_default(src, dest)
                manifest["files"][key] = source_hash
                print(f"已安装: {key}")
            continue
        if not dest.is_file():
            print(f"目标路径不是文件，跳过: {key}", file=sys.stderr)
            continue
        current_hash = sha256_file(dest)
        previous_hash = manifest["files"].get(key)
        if args.force:
            if args.dry_run:
                print(f"[dry-run] 将覆盖: {key}")
            else:
                backup = unique_backup_path(dest)
                shutil.copy2(dest, backup)
                print(f"已备份: {key} -> {backup.name}")
                copy_default(src, dest)
                manifest["files"][key] = source_hash
                print(f"已覆盖: {key}")
            continue
        if current_hash == source_hash:
            if not args.dry_run:
                manifest["files"][key] = source_hash
            print(f"无变化: {key}")
            continue
        if previous_hash is not None and current_hash == previous_hash:
            if args.dry_run:
                print(f"[dry-run] 将更新: {key}")
            else:
                copy_default(src, dest)
                manifest["files"][key] = source_hash
                print(f"已更新: {key}")
            continue
        if previous_hash is not None:
            print(f"已跳过（本地已修改）: {key}")
        else:
            print(f"已跳过（已存在且与默认不同）: {key}")
    if not args.dry_run:
        write_manifest(target, manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

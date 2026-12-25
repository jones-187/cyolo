#!/usr/bin/env python3
"""按当前模板重新渲染已有任务的 DAG 定义。

模板或标签规则变化后，用于把 Dagu 里的旧 DAG 同步到最新版本。
不修改任务 id、运行历史、prompt 和任务索引。

    cyolo-agent-gateway-sync-dags [--config <config.json>] [--dry-run]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gateway.app import Gateway, workday_only_enabled
    from gateway.dagu_client import DaguError, RestDaguClient
    from gateway.server import DEFAULT_CONFIG, load_config
    from gateway.templates import TemplateError, render_pi_task
else:
    from .app import Gateway, workday_only_enabled
    from .dagu_client import DaguError, RestDaguClient
    from .server import DEFAULT_CONFIG, load_config
    from .templates import TemplateError, render_pi_task

STOPPED_STATES = ("disabled", "cancelled")
TERMINAL_STATES = ("succeeded", "failed", "cancelled")


def _dag_description(task, default_name):
    name = task.get("name") or default_name
    description = task.get("description")
    return f"{name}：{description}" if description else name


def desired_spec(gateway, task):
    """返回 (spec, drop_schedule)，spec 为当前模板渲染出的 DAG YAML。"""
    profile = (gateway.config.get("profiles") or {}).get(task["profile"])
    if profile is None:
        raise TemplateError("任务 profile 不存在")
    kind = gateway._kind(task)
    common = {
        "task_id": task["id"],
        "dag_name": task["dag_name"],
        "state_dir": gateway.state_dir,
        "profile_cfg": profile,
        "settings": gateway.config,
        "slug": task.get("slug"),
    }
    if kind == "periodic":
        spec = render_pi_task(
            profile["template"],
            schedule=task.get("schedule"),
            description=_dag_description(task, "周期任务"),
            workday_only=workday_only_enabled(task),
            **common,
        )
        return spec, False
    if gateway._is_delayed(task):
        drop_schedule = bool(task.get("schedule_cleared")) or (
            task.get("state") in TERMINAL_STATES
        )
        spec = render_pi_task(
            profile["template"],
            run_at=task["run_at"],
            description=_dag_description(task, "一次性任务"),
            drop_schedule=drop_schedule,
            **common,
        )
        return spec, drop_schedule
    spec = render_pi_task(
        profile["template"],
        description=_dag_description(task, "一次性任务"),
        **common,
    )
    return spec, False


def sync_all(gateway, dagu, dry_run=False):
    """把索引里仍存在的 agent DAG 按当前模板逐份更新。

    返回 [(dag_name, action), ...]，action 是 updated / unchanged / missing / would_update。
    """
    targets = {}
    for task in gateway.store.tasks.values():
        dag_name = task.get("dag_name")
        if not isinstance(dag_name, str):
            continue
        # 立即一次性任务共用 agent-once，只需要同步一次。
        if dag_name in targets and dag_name == "agent-once":
            continue
        targets.setdefault(dag_name, task)

    results = []
    for dag_name in sorted(targets):
        task = targets[dag_name]
        spec, drop_schedule = desired_spec(gateway, task)
        try:
            payload = dagu.get_spec(dag_name)
        except DaguError as exc:
            if exc.status == 404:
                results.append((dag_name, "missing"))
                continue
            raise
        current = payload.get("spec") if isinstance(payload, dict) else None
        if current == spec:
            if drop_schedule and not task.get("schedule_cleared"):
                task["schedule_cleared"] = True
                gateway.store.save()
            results.append((dag_name, "unchanged"))
            continue
        if dry_run:
            results.append((dag_name, "would_update"))
            continue
        dagu.update_dag(dag_name, spec)
        if drop_schedule and not task.get("schedule_cleared"):
            task["schedule_cleared"] = True
            gateway.store.save()
        if task.get("state") in STOPPED_STATES:
            dagu.set_suspend(dag_name, True)
        results.append((dag_name, "updated"))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="按当前模板同步已有任务的 DAG 定义")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--dry-run", action="store_true", help="只显示计划，不修改 Dagu")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    key_text = Path(config["dagu_api_key_file"]).read_text(encoding="utf-8").strip()
    if not key_text:
        raise SystemExit(f"密钥文件为空：{config['dagu_api_key_file']}")
    dagu = RestDaguClient(
        config["dagu_url"],
        key_text,
        timeout=float(config["dagu_timeout"]),
    )
    gateway = Gateway(config, dagu)
    for dag_name, action in sync_all(gateway, dagu, dry_run=args.dry_run):
        print(f"{dag_name}: {action}")


if __name__ == "__main__":
    main()

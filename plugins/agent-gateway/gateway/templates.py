"""固定 pi 模板渲染。

模板里不出现任何 prompt 内容，只出现由网关生成并校验过的任务 id、固定路径和配置值。
"""

from __future__ import annotations

import re
from pathlib import Path

from .cron import validate_cron
from .run_at import validate_run_at

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,24}$")
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,18}[a-z0-9])?$")
ONCE_DAG_NAME = "agent-once"
ONCE_DAG_NAME_RE = re.compile(r"^agent-once(?:-[a-z0-9-]{1,24})?$")
# 总长度不超过 Dagu 的 40 字符限制；旧名 agent-cron-<id> 仍匹配。
CRON_DAG_NAME_RE = re.compile(r"^agent-cron-[a-z0-9][a-z0-9-]{0,28}$")
DAG_NAME_RE = re.compile(
    r"^(?:agent-once(?:-[a-z0-9-]{1,24})?|agent-cron-[a-z0-9][a-z0-9-]{0,28})$"
)

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"


class TemplateError(ValueError):
    pass


def validate_task_id(task_id):
    if not TASK_ID_RE.match(task_id):
        raise TemplateError("任务 id 不合法")
    return task_id


def validate_slug(slug):
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise TemplateError("slug 不合法")
    return slug


def _safe_path(value, label):
    if not isinstance(value, str) or not value or "\n" in value or "'" in value:
        raise TemplateError(f"{label} 不合法")
    return value


def _yaml_quote(value, label):
    if not isinstance(value, str) or not value or "\n" in value or "\r" in value:
        raise TemplateError(f"{label} 不合法")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in value):
        raise TemplateError(f"{label} 不合法")
    if "@@" in value:
        raise TemplateError(f"{label} 不合法")
    return "'" + value.replace("'", "''") + "'"


def _workday_gate(settings):
    """生成周期任务里按中国法定工作日跳过本次运行的 shell 片段。

    检查脚本和 headless 脚本在宿主同一个 bin 目录；脚本的 stderr 原样进步骤日志。
    脚本缺文件或执行失败时落回继续运行，避免误跳过正常工作日的任务。
    """
    checker = Path(settings["headless_script"]).parent / "cyolo-workday-check"
    checker_path = _safe_path(str(checker), "workday_check")
    return (
        f"      daycheck=$('{checker_path}') || daycheck='run'\n"
        '      echo "工作日检查：$daycheck"\n'
        "      if [ \"${daycheck%% *}\" = 'skip' ]; then\n"
        "        echo \"非工作日，跳过本次运行\"\n"
        "        exit 0\n"
        "      fi\n"
    )


def render_pi_task(
    template_name,
    *,
    task_id,
    dag_name,
    state_dir,
    profile_cfg,
    settings,
    schedule=None,
    run_at=None,
    description=None,
    slug=None,
    drop_schedule=False,
    workday_only=False,
):
    """渲染一份一次性、延时一次性或周期 pi 任务的 DAG YAML。"""
    validate_task_id(task_id)
    slug = "" if slug is None else validate_slug(slug)
    if schedule is not None and run_at is not None:
        raise TemplateError("schedule 和 run_at 不能同时指定")
    if drop_schedule and run_at is None:
        raise TemplateError("只有延时一次性任务可以清除调度")
    normalized_schedule = None
    normalized_run_at = None
    if run_at is not None:
        if not ONCE_DAG_NAME_RE.match(dag_name) or dag_name == ONCE_DAG_NAME:
            raise TemplateError("延时一次性任务的 DAG 名必须使用 agent-once- 前缀")
        try:
            normalized_run_at = validate_run_at(
                run_at, require_future=not drop_schedule
            )
        except ValueError as exc:
            raise TemplateError(str(exc)) from None
        template_path = TEMPLATE_DIR / f"{template_name}-at.yaml.tmpl"
    elif schedule is None:
        if not ONCE_DAG_NAME_RE.match(dag_name):
            raise TemplateError("一次性任务的 DAG 名必须是 agent-once 或旧 agent-once- 前缀")
        template_path = TEMPLATE_DIR / f"{template_name}.yaml.tmpl"
    else:
        if not CRON_DAG_NAME_RE.match(dag_name):
            raise TemplateError("周期任务的 DAG 名必须使用 agent-cron- 前缀")
        try:
            normalized_schedule = validate_cron(schedule)
        except ValueError as exc:
            raise TemplateError(str(exc)) from None
        template_path = TEMPLATE_DIR / f"{template_name}-cron.yaml.tmpl"
    if workday_only and normalized_schedule is None:
        raise TemplateError("只有周期任务支持 workday_only")
    if not template_path.is_file():
        raise TemplateError(f"找不到模板：{template_name}")
    if description is None:
        description = (
            "cyolo 网关周期任务" if schedule is not None else "cyolo 网关一次性任务"
        )

    prompt_dir = Path(state_dir) / "prompts"
    prompt_path = prompt_dir / f"{task_id}.txt"
    values = {
        "@@DAG_NAME@@": dag_name,
        "@@TASK_ID@@": task_id,
        "@@SLUG@@": slug,
        "@@DESCRIPTION@@": _yaml_quote(description, "description"),
        "@@QUEUE@@": _safe_path(settings["queue"], "queue"),
        "@@RETENTION_DAYS@@": str(int(settings["history_retention_days"])),
        "@@HOST_WORKDIR@@": _safe_path(settings["host_workdir"], "host_workdir"),
        "@@HEADLESS_SCRIPT@@": _safe_path(settings["headless_script"], "headless_script"),
        "@@DAGU_ENV_FILE@@": _safe_path(settings["dagu_env_file"], "dagu_env_file"),
        "@@CWD@@": _safe_path(profile_cfg["cwd"], "cwd"),
        "@@PROMPT_DIR@@": _safe_path(str(prompt_dir), "prompt_dir"),
        "@@PROMPT_PATH@@": _safe_path(str(prompt_path), "prompt_path"),
        "@@TIMEOUT_SEC@@": str(int(settings["step_timeout_sec"])),
    }
    # 只放固定取值、低基数的标签：Dagu UI 的标签下拉会列出每个不同取值，
    # 不能把任务 id 之类的逐任务值写进 DAG 顶层标签。
    labels = ["agent-task", "agent-periodic" if normalized_schedule is not None else "agent-once"]
    values["@@LABELS@@"] = (
        "[" + ", ".join(_yaml_quote(label, "labels") for label in labels) + "]"
    )
    if normalized_schedule is not None:
        values["@@SCHEDULE@@"] = normalized_schedule
    values["@@WORKDAY_GATE@@"] = (
        _workday_gate(settings) if workday_only else ""
    )
    if normalized_run_at is not None:
        values["@@SCHEDULE_BLOCK@@"] = (
            ""
            if drop_schedule
            else f"schedule:\n  - at: '{normalized_run_at}'\n"
        )
    text = template_path.read_text(encoding="utf-8")
    for token, value in values.items():
        text = text.replace(token, value)
    if "@@" in text:
        raise TemplateError("模板还有未替换的占位符")
    return text

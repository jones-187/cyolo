"""网关业务逻辑。

HTTP 层只做鉴权和解析，任务校验、状态机和 Dagu 调用都在这里。
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .cron import validate_cron
from .dagu_client import DaguError
from .run_at import validate_run_at
from .store import TaskStore
from .templates import (
    DAG_NAME_RE,
    ONCE_DAG_NAME,
    TASK_ID_RE,
    TemplateError,
    render_pi_task,
    validate_slug,
)

TERMINAL_STOPPED_STATES = ("disabled", "cancelled")
WAKE_PI_STEP_ID = "wake_pi"
LOG_TAIL_LINES = 200
LOG_MAX_CHARS = 20000
ACTIVE_RUN_STATUSES = ("queued", "running", "waiting")
FAILED_RUN_STATUSES = (
    "failed",
    "aborted",
    "rejected",
    "partially_succeeded",
)
TERMINAL_RUN_STATUSES = ("succeeded",) + FAILED_RUN_STATUSES
NAME_MAX_LEN = 60
DESCRIPTION_MAX_LEN = 200
UPDATE_FIELDS = {"prompt", "name", "description", "schedule", "workday_only"}
RERENDER_FIELDS = {"name", "description", "schedule", "workday_only"}
WORKDAY_ONLY_HINT = (
    "周期任务必须传 workday_only：true 表示只在国务院规定的法定工作日运行，"
    "跳过周末和法定节假日，调休补班的周末照常运行；"
    "false 表示按 cron 原样运行"
)


def workday_only_enabled(task):
    """旧周期任务索引里没有 workday_only 时按未开启处理。"""
    return bool(task.get("workday_only"))


class GatewayError(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_task_text(value, field, max_len):
    if not isinstance(value, str):
        raise GatewayError(400, "bad_request", f"{field} 必须是字符串")
    text = value.strip()
    if not text:
        raise GatewayError(400, "bad_request", f"{field} 不能为空")
    if len(text) > max_len:
        raise GatewayError(400, "bad_request", f"{field} 长度不能超过 {max_len}")
    if any(ord(ch) < 32 or ch == "\x7f" for ch in text) or "@@" in text:
        raise GatewayError(400, "bad_request", f"{field} 包含不允许的字符")
    return text


def _validate_slug(value):
    if not isinstance(value, str):
        raise GatewayError(400, "bad_request", "slug 必须是字符串")
    try:
        return validate_slug(value.strip())
    except TemplateError:
        raise GatewayError(
            400,
            "bad_request",
            "slug 只能包含小写字母、数字和连字符，不能以连字符开头或结尾，最长 20 个字符",
        ) from None


def _parse_workday_only(value):
    if not isinstance(value, bool):
        raise GatewayError(400, "bad_request", "workday_only 必须是 true 或 false")
    return value


def _parse_task_metadata(payload):
    name = None
    if "name" in payload:
        name = _validate_task_text(payload["name"], "name", NAME_MAX_LEN)
    description = None
    if "description" in payload:
        description = _validate_task_text(
            payload["description"], "description", DESCRIPTION_MAX_LEN
        )
    schedule = None
    if "schedule" in payload:
        try:
            schedule = validate_cron(payload["schedule"])
        except ValueError as exc:
            raise GatewayError(400, "bad_request", str(exc)) from None
    run_at = None
    if "run_at" in payload:
        try:
            run_at = validate_run_at(payload["run_at"])
        except ValueError as exc:
            raise GatewayError(400, "bad_request", str(exc)) from None
    if schedule is not None and run_at is not None:
        raise GatewayError(400, "bad_request", "schedule 和 run_at 不能同时指定")
    return name, description, schedule, run_at


def _under_root(path, roots):
    real = os.path.realpath(path)
    for root in roots:
        base = os.path.realpath(root)
        if real == base or real.startswith(base.rstrip("/") + "/"):
            return True
    return False


class Gateway:
    def __init__(self, config, dagu_client):
        self.config = config
        self.dagu = dagu_client
        self.state_dir = Path(config["state_dir"]).resolve()
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        self.prompts_dir = self.state_dir / "prompts"
        self.prompts_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.prompts_dir, 0o700)
        self.runtime_dir = Path(config["runtime_dir"])
        self.store = TaskStore(self.state_dir)
        self._validate_config()

    def _validate_config(self):
        cfg = self.config
        roots = cfg.get("allowed_cwd_roots") or []
        if not roots:
            raise ValueError("缺少 allowed_cwd_roots")
        profiles = cfg.get("profiles") or {}
        if not profiles:
            raise ValueError("至少需要一个 profile")
        for name, profile in profiles.items():
            if not TASK_ID_RE.match(name.replace("_", "-")):
                raise ValueError(f"profile 名不合法：{name}")
            if not _under_root(profile["cwd"], roots):
                raise ValueError(f"profile {name} 的 cwd 不在允许根目录内")
        if not cfg.get("queue"):
            raise ValueError("缺少 queue")
        if not cfg.get("headless_script"):
            raise ValueError("缺少 headless_script")
        if not cfg.get("dagu_env_file"):
            raise ValueError("缺少 dagu_env_file")

    # --- 内部工具 ---

    @staticmethod
    def _kind(task):
        return task.get("kind") or "once"

    @staticmethod
    def _is_delayed(task):
        return bool(task.get("run_at"))

    def _assert_agent_dag(self, dag_name):
        if not isinstance(dag_name, str) or not DAG_NAME_RE.match(dag_name):
            raise GatewayError(
                403,
                "forbidden_dag",
                "只允许操作 agent-once、旧 agent-once- 前缀或 agent-cron- 前缀的任务",
            )

    def _get_task(self, task_id):
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            raise GatewayError(400, "bad_request", "任务 id 不合法")
        task = self.store.tasks.get(task_id)
        if task is None:
            raise GatewayError(404, "not_found", "任务不存在")
        self._assert_agent_dag(task.get("dag_name"))
        return task

    def _write_prompt(self, task_id, prompt_bytes):
        path = self.prompts_dir / f"{task_id}.txt"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(prompt_bytes)
        return path

    def _overwrite_prompt(self, task_id, prompt_bytes):
        path = self.prompts_dir / f"{task_id}.txt"
        tmp_path = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(prompt_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            try:
                tmp_path.unlink()
            except FileNotFoundError:
                pass
            raise
        return path

    def _validate_prompt(self, payload):
        prompt = payload.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise GatewayError(400, "bad_request", "prompt 必须是非空字符串")
        prompt_bytes = prompt.encode("utf-8")
        if len(prompt_bytes) > int(self.config["prompt_max_bytes"]):
            raise GatewayError(413, "prompt_too_large", "prompt 超过长度上限")
        return prompt_bytes

    @staticmethod
    def _run_status_label(run):
        if not isinstance(run, dict):
            return None
        label = run.get("statusLabel") or run.get("status")
        if isinstance(label, (int, float)):
            return None
        return label

    def _stop_or_dequeue(self, dag_name, run_id, run_status):
        if run_status == "queued":
            self.dagu.dequeue_run(dag_name, run_id)
        elif run_status in ("running", "waiting"):
            self.dagu.stop_run(dag_name, run_id)

    def _latest_periodic_run(self, dag_name):
        runs = self.dagu.list_runs(dag_name, limit=1)
        if not runs:
            return None, None
        latest = runs[0]
        if not isinstance(latest, dict):
            return None, None
        run_id = latest.get("dagRunId") or latest.get("run_id")
        run_status = self._run_status_label(latest)
        if run_id and run_status is None:
            run = self.dagu.get_run(dag_name, run_id)
            run_status = self._run_status_label(run)
        return run_id, run_status

    def _latest_run_optional(self, dag_name):
        try:
            return self._latest_periodic_run(dag_name)
        except DaguError as exc:
            if exc.status == 404:
                return None, None
            raise

    def _apply_run_state(self, task, run_status):
        if not run_status or task["state"] in TERMINAL_STOPPED_STATES:
            return
        if run_status in ACTIVE_RUN_STATUSES:
            new_state = "running"
        elif run_status == "succeeded":
            new_state = "succeeded"
        elif run_status in FAILED_RUN_STATUSES:
            new_state = "failed"
        else:
            new_state = task["state"]
        if new_state != task["state"]:
            task["state"] = new_state
            task["updated_at"] = _now()
            self.store.save()

    @staticmethod
    def _dag_description(task):
        display_name = task.get("name") or "一次性任务"
        description = task.get("description")
        return f"{display_name}：{description}" if description else display_name

    def _clear_delayed_schedule(self, task):
        """延时一次性任务进入终态后去掉 DAG 的 at 调度，使其不再算 active。

        只改 DAG 定义，保留任务运行历史、prompt 和标签。
        返回 None 表示成功或无需更新，失败时返回错误文本。
        """
        if task.get("schedule_cleared"):
            return None
        profile = (self.config.get("profiles") or {}).get(task["profile"])
        if profile is None:
            return "任务 profile 不存在"
        try:
            spec = render_pi_task(
                profile["template"],
                task_id=task["id"],
                dag_name=task["dag_name"],
                state_dir=self.state_dir,
                profile_cfg=profile,
                settings=self.config,
                run_at=task["run_at"],
                description=self._dag_description(task),
                slug=task.get("slug"),
                drop_schedule=True,
            )
        except TemplateError as exc:
            return str(exc)
        try:
            self.dagu.update_dag(task["dag_name"], spec)
        except DaguError as exc:
            return str(exc)
        task["schedule_cleared"] = True
        task["updated_at"] = _now()
        self.store.save()
        return None

    def _refresh(self, task):
        """从 Dagu 读取最新运行状态；一次性任务更新任务状态，周期任务只刷新最近运行。"""
        dagu_error = None
        run_status = None
        if self._kind(task) == "periodic":
            try:
                run_id, run_status = self._latest_periodic_run(task["dag_name"])
            except DaguError as exc:
                dagu_error = str(exc)
            else:
                if run_id and task.get("run_id") != run_id:
                    task["run_id"] = run_id
                    task["updated_at"] = _now()
                    self.store.save()
            return run_status, dagu_error
        if self._is_delayed(task):
            try:
                if task.get("run_id"):
                    run = self.dagu.get_run(task["dag_name"], task["run_id"])
                    run_status = self._run_status_label(run)
                else:
                    run_id, run_status = self._latest_run_optional(task["dag_name"])
                    if run_id:
                        task["run_id"] = run_id
                        task["updated_at"] = _now()
                        self.store.save()
            except DaguError as exc:
                dagu_error = str(exc)
            else:
                self._apply_run_state(task, run_status)
                if run_status in TERMINAL_RUN_STATUSES and not task.get("schedule_cleared"):
                    clear_error = self._clear_delayed_schedule(task)
                    if clear_error:
                        dagu_error = clear_error
            return run_status, dagu_error
        if task.get("run_id"):
            try:
                run = self.dagu.get_run(task["dag_name"], task["run_id"])
                run_status = self._run_status_label(run)
            except DaguError as exc:
                dagu_error = str(exc)
        self._apply_run_state(task, run_status)
        return run_status, dagu_error

    def _view(self, task, run_status=None, dagu_error=None):
        kind = self._kind(task)
        view = {
            "id": task["id"],
            "name": task.get("name") or ("一次性任务" if kind == "once" else "周期任务"),
            "slug": task.get("slug"),
            "description": task.get("description"),
            "dag_name": task["dag_name"],
            "profile": task["profile"],
            "kind": kind,
            "schedule": task.get("schedule"),
            "run_at": task.get("run_at"),
            "workday_only": task.get("workday_only"),
            "state": task["state"],
            "run_id": task.get("run_id"),
            "created_at": task["created_at"],
            "updated_at": task["updated_at"],
        }
        view["run_status"] = run_status
        if task.get("last_error"):
            view["last_error"] = task["last_error"]
        if dagu_error:
            view["dagu_error"] = dagu_error
        return view

    # --- 对外操作 ---

    def create_task(self, payload):
        if not isinstance(payload, dict):
            raise GatewayError(400, "bad_request", "请求体必须是 JSON 对象")
        unknown = sorted(
            set(payload)
            - {
                "prompt",
                "profile",
                "schedule",
                "run_at",
                "name",
                "slug",
                "description",
                "workday_only",
            }
        )
        if unknown:
            raise GatewayError(
                400,
                "bad_request",
                "未知字段：" + ", ".join(unknown),
            )
        prompt_bytes = self._validate_prompt(payload)
        name, description, schedule, run_at = _parse_task_metadata(payload)
        workday_only = None
        if "workday_only" in payload:
            if schedule is None:
                raise GatewayError(400, "bad_request", "只有周期任务支持 workday_only")
            workday_only = _parse_workday_only(payload["workday_only"])
        elif schedule is not None:
            raise GatewayError(400, "bad_request", WORKDAY_ONLY_HINT)
        slug = None
        if "slug" in payload:
            slug = _validate_slug(payload["slug"])
        profile_name = payload.get("profile") or "pi-default"
        profile = (self.config.get("profiles") or {}).get(profile_name)
        if profile is None:
            raise GatewayError(400, "bad_request", "未知 profile")
        env_file = Path(self.config["dagu_env_file"])
        if not env_file.is_file() or not os.access(env_file, os.R_OK):
            raise GatewayError(500, "env_file_unavailable", "Dagu 环境文件不存在或不可读")

        task_id = secrets.token_hex(6)
        kind = "periodic" if schedule is not None else "once"
        delayed = run_at is not None
        if kind == "periodic":
            if slug:
                for existing in self.store.tasks.values():
                    if self._kind(existing) == "periodic" and existing.get("slug") == slug:
                        raise GatewayError(409, "slug_conflict", "slug 已被其他周期任务使用")
                dag_name = f"agent-cron-{slug}"
            else:
                dag_name = f"agent-cron-{task_id}"
        elif delayed:
            dag_name = f"agent-once-{task_id}"
        else:
            dag_name = ONCE_DAG_NAME
        display_name = name or ("一次性任务" if kind == "once" else "周期任务")
        if kind == "periodic" or delayed:
            dag_description = self._dag_description(
                {"name": display_name, "description": description}
            )
        else:
            # 固定共享 DAG 的 description 不随单个任务变化。
            dag_description = "cyolo 网关一次性任务"
        run_id = task_id if (schedule is None and not delayed) else None
        self._assert_agent_dag(dag_name)
        prompt_path = self._write_prompt(task_id, prompt_bytes)
        created = _now()
        task = {
            "id": task_id,
            "name": display_name,
            "slug": slug,
            "description": description,
            "dag_name": dag_name,
            "profile": profile_name,
            "kind": kind,
            "schedule": schedule,
            "run_at": run_at,
            "workday_only": workday_only,
            "state": "created",
            "run_id": None,
            "created_at": created,
            "updated_at": created,
        }
        try:
            spec = render_pi_task(
                profile["template"],
                task_id=task_id,
                dag_name=dag_name,
                state_dir=self.state_dir,
                profile_cfg=profile,
                settings=self.config,
                schedule=schedule,
                run_at=run_at,
                description=dag_description,
                slug=slug,
                workday_only=bool(workday_only),
            )
        except TemplateError as exc:
            raise GatewayError(500, "template_error", str(exc)) from None

        self.store.tasks[task_id] = task
        self.store.save()
        os.makedirs(self.runtime_dir, mode=0o700, exist_ok=True)
        try:
            if kind == "once" and not delayed:
                self.dagu.ensure_dag(dag_name, spec)
                returned = self.dagu.start_dag(dag_name, run_id, singleton=False)
            else:
                self.dagu.create_dag(dag_name, spec)
                # Dagu 可能保留已删除同名 DAG 的暂停状态，创建后显式恢复调度。
                self.dagu.set_suspend(dag_name, False)
                returned = None
        except DaguError as exc:
            task["state"] = "failed"
            task["last_error"] = "Dagu 调用失败"
            task["updated_at"] = _now()
            self.store.save()
            status = 409 if exc.status == 409 else 502
            raise GatewayError(status, "dagu_error", "创建或触发 Dagu 任务失败") from None
        task["run_id"] = returned or run_id
        task["state"] = "triggered" if (kind == "once" and not delayed) else "scheduled"
        task["updated_at"] = _now()
        self.store.save()
        run_status, dagu_error = self._refresh(task)
        return self._view(task, run_status, dagu_error)

    def update_task(self, task_id, payload):
        if not isinstance(payload, dict):
            raise GatewayError(400, "bad_request", "请求体必须是 JSON 对象")
        task = self._get_task(task_id)
        unknown = sorted(set(payload) - UPDATE_FIELDS)
        if unknown:
            raise GatewayError(400, "bad_request", "未知字段：" + ", ".join(unknown))
        if not payload:
            raise GatewayError(400, "bad_request", "至少提供一个要修改的字段")
        if self._kind(task) != "periodic":
            raise GatewayError(409, "not_supported", "只有周期任务支持修改")
        prompt_bytes = None
        if "prompt" in payload:
            prompt_bytes = self._validate_prompt(payload)
        name, description, schedule, _ = _parse_task_metadata(payload)

        workday_only = None
        if "workday_only" in payload:
            workday_only = _parse_workday_only(payload["workday_only"])

        if RERENDER_FIELDS & set(payload):
            try:
                _, run_status = self._latest_periodic_run(task["dag_name"])
            except DaguError as exc:
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行状态失败") from exc
            if run_status in ACTIVE_RUN_STATUSES:
                raise GatewayError(
                    409,
                    "task_active",
                    "任务正在运行，请等待结束后再修改名称、描述、调度或工作日设置",
                )
            new_name = (
                name
                if "name" in payload
                else (task.get("name") or "周期任务")
            )
            new_description = (
                description if "description" in payload else task.get("description")
            )
            new_schedule = schedule if "schedule" in payload else task.get("schedule")
            new_workday_only = (
                workday_only
                if "workday_only" in payload
                else workday_only_enabled(task)
            )
            dag_description = (
                f"{new_name}：{new_description}" if new_description else new_name
            )
            profile = (self.config.get("profiles") or {}).get(task["profile"])
            if profile is None:
                raise GatewayError(500, "profile_missing", "任务 profile 不存在")
            try:
                spec = render_pi_task(
                    profile["template"],
                    task_id=task["id"],
                    dag_name=task["dag_name"],
                    state_dir=self.state_dir,
                    profile_cfg=profile,
                    settings=self.config,
                    schedule=new_schedule,
                    description=dag_description,
                    slug=task.get("slug"),
                    workday_only=new_workday_only,
                )
            except TemplateError as exc:
                raise GatewayError(500, "template_error", str(exc)) from None
            try:
                self.dagu.update_dag(task["dag_name"], spec)
            except DaguError as exc:
                raise GatewayError(502, "dagu_error", "更新 Dagu 任务失败") from None
            if task["state"] in TERMINAL_STOPPED_STATES:
                try:
                    self.dagu.set_suspend(task["dag_name"], True)
                except DaguError as exc:
                    raise GatewayError(502, "dagu_error", "停用 Dagu 调度失败") from exc

        if prompt_bytes is not None:
            self._overwrite_prompt(task["id"], prompt_bytes)
        if "name" in payload:
            task["name"] = name
        if "description" in payload:
            task["description"] = description
        if "schedule" in payload:
            task["schedule"] = schedule
        if "workday_only" in payload:
            task["workday_only"] = workday_only
        task["updated_at"] = _now()
        self.store.save()
        run_status, dagu_error = self._refresh(task)
        return self._view(task, run_status, dagu_error)

    def list_profiles(self):
        profiles = self.config.get("profiles") or {}
        return [
            {
                "name": name,
                "template": profile.get("template"),
                "cwd": profile.get("cwd"),
            }
            for name, profile in sorted(profiles.items())
        ]

    def list_tasks(self, state_filter=None):
        items = []
        for task_id in sorted(
            self.store.tasks, key=lambda key: self.store.tasks[key]["created_at"], reverse=True
        ):
            task = self.store.tasks[task_id]
            if not DAG_NAME_RE.match(task.get("dag_name", "")):
                continue
            run_status, dagu_error = self._refresh(task)
            view = self._view(task, run_status, dagu_error)
            if state_filter and view["state"] != state_filter:
                continue
            items.append(view)
        return items

    def get_task(self, task_id):
        task = self._get_task(task_id)
        run_status, dagu_error = self._refresh(task)
        return self._view(task, run_status, dagu_error)

    def get_task_prompt(self, task_id):
        task = self._get_task(task_id)
        path = self.prompts_dir / f"{task['id']}.txt"
        try:
            prompt = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise GatewayError(404, "prompt_missing", "任务 prompt 文件不存在") from None
        except OSError:
            raise GatewayError(500, "prompt_unreadable", "读取任务 prompt 失败") from None
        return {"task_id": task["id"], "prompt": prompt}

    @staticmethod
    def _cap_log(text):
        if not isinstance(text, str):
            text = "" if text is None else str(text)
        if len(text) <= LOG_MAX_CHARS:
            return text, False
        return text[-LOG_MAX_CHARS:], True

    @staticmethod
    def _run_summary(run, fallback_run_id=None):
        return {
            "run_id": run.get("dagRunId") or run.get("run_id") or fallback_run_id,
            "run_status": Gateway._run_status_label(run),
            "started_at": run.get("startedAt"),
            "finished_at": run.get("finishedAt"),
        }

    def list_task_runs(self, task_id, limit=20, cursor=None):
        if not isinstance(limit, int) or limit < 1 or limit > 100:
            raise GatewayError(400, "bad_request", "limit 必须在 1 到 100 之间")
        if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 1000):
            raise GatewayError(400, "bad_request", "cursor 不合法")
        task = self._get_task(task_id)
        kind = self._kind(task)
        if kind == "once" and not self._is_delayed(task):
            run_id = task.get("run_id")
            if not run_id:
                return {"task_id": task_id, "kind": kind, "runs": [], "next_cursor": None}
            try:
                run = self.dagu.get_run(task["dag_name"], run_id)
            except DaguError as exc:
                if exc.status == 404:
                    return {"task_id": task_id, "kind": kind, "runs": [], "next_cursor": None}
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行记录失败") from exc
            return {
                "task_id": task_id,
                "kind": kind,
                "runs": [self._run_summary(run, run_id)],
                "next_cursor": None,
            }
        try:
            runs, next_cursor = self.dagu.list_runs_page(
                task["dag_name"],
                limit=limit,
                cursor=cursor,
            )
        except DaguError as exc:
            if exc.status == 404:
                runs, next_cursor = [], None
            else:
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行列表失败") from exc
        items = []
        for run in runs:
            if not isinstance(run, dict):
                continue
            summary = self._run_summary(run)
            if summary["run_id"]:
                items.append(summary)
        return {
            "task_id": task_id,
            "kind": kind,
            "runs": items[:limit],
            "next_cursor": next_cursor,
        }

    def get_task_log(self, task_id, run_id=None):
        task = self._get_task(task_id)
        if run_id is None:
            run_status, dagu_error = self._refresh(task)
            if dagu_error:
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行状态失败")
            selected_run_id = task.get("run_id")
            if not selected_run_id:
                raise GatewayError(404, "no_run", "任务还没有运行记录")
        else:
            if not isinstance(run_id, str) or not run_id or len(run_id) > 200 or "/" in run_id:
                raise GatewayError(400, "bad_request", "run_id 不合法")
            if (
                self._kind(task) == "once"
                and not self._is_delayed(task)
                and run_id != task.get("run_id")
            ):
                raise GatewayError(404, "run_not_found", "运行记录不存在")
            try:
                run = self.dagu.get_run(task["dag_name"], run_id)
            except DaguError as exc:
                if exc.status == 404:
                    raise GatewayError(404, "run_not_found", "运行记录不存在") from None
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行状态失败") from None
            run_status = self._run_status_label(run)
            selected_run_id = run_id
        try:
            stdout = self.dagu.get_step_log(
                task["dag_name"],
                selected_run_id,
                WAKE_PI_STEP_ID,
                stream="stdout",
                tail=LOG_TAIL_LINES,
            )
            stderr = self.dagu.get_step_log(
                task["dag_name"],
                selected_run_id,
                WAKE_PI_STEP_ID,
                stream="stderr",
                tail=LOG_TAIL_LINES,
            )
        except DaguError:
            raise GatewayError(502, "dagu_error", "读取 Dagu 日志失败") from None
        stdout, stdout_truncated = self._cap_log(stdout)
        stderr, stderr_truncated = self._cap_log(stderr)
        return {
            "task_id": task["id"],
            "run_id": selected_run_id,
            "run_status": run_status,
            "stdout": stdout,
            "stderr": stderr,
            "truncated": {
                "stdout": stdout_truncated,
                "stderr": stderr_truncated,
            },
        }

    def disable_task(self, task_id):
        task = self._get_task(task_id)
        if self._kind(task) == "once":
            raise GatewayError(409, "not_supported", "一次性任务不支持停用，请使用取消")
        try:
            self.dagu.set_suspend(task["dag_name"], True)
        except DaguError as exc:
            raise GatewayError(502, "dagu_error", "停用 Dagu 调度失败") from exc
        if task["state"] != "disabled":
            task["state"] = "disabled"
            task["updated_at"] = _now()
            self.store.save()
        run_status, dagu_error = self._refresh(task)
        return self._view(task, run_status, dagu_error)

    def _list_all_runs(self, dag_name):
        all_runs = []
        cursor = None
        while True:
            runs, next_cursor = self.dagu.list_runs_page(
                dag_name,
                limit=100,
                cursor=cursor,
            )
            all_runs.extend(runs)
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return all_runs

    def _delete_task_runs(self, task):
        kind = self._kind(task)
        dag_name = task["dag_name"]
        if kind == "once" and not self._is_delayed(task):
            run_id = task.get("run_id")
            if run_id:
                try:
                    run = self.dagu.get_run(dag_name, run_id)
                except DaguError as exc:
                    if exc.status != 404:
                        raise GatewayError(502, "dagu_error", "读取 Dagu 运行状态失败") from exc
                else:
                    if self._run_status_label(run) in ACTIVE_RUN_STATUSES:
                        raise GatewayError(409, "task_active", "任务正在运行，请先取消")
                try:
                    self.dagu.delete_run(dag_name, run_id)
                except DaguError as exc:
                    if exc.status != 404:
                        raise GatewayError(502, "dagu_error", "删除 Dagu 运行记录失败") from exc
            elif task["state"] in ("triggered", "running"):
                raise GatewayError(409, "task_active", "任务正在运行，请先取消")
            if dag_name != ONCE_DAG_NAME:
                try:
                    self.dagu.delete_dag(dag_name)
                except DaguError as exc:
                    if exc.status != 404:
                        raise GatewayError(502, "dagu_error", "删除 Dagu DAG 失败") from exc
            return

        try:
            runs = self._list_all_runs(dag_name)
        except DaguError as exc:
            if exc.status == 404:
                runs = []
            else:
                raise GatewayError(502, "dagu_error", "读取 Dagu 运行列表失败") from exc
        for run in runs:
            if self._run_status_label(run) in ACTIVE_RUN_STATUSES:
                raise GatewayError(409, "task_active", "任务正在运行，请先取消")
        try:
            self.dagu.set_suspend(dag_name, True)
        except DaguError as exc:
            if exc.status != 404:
                raise GatewayError(502, "dagu_error", "停用 Dagu 调度失败") from exc
        for run in runs:
            run_id = run.get("dagRunId") or run.get("run_id")
            if not run_id:
                continue
            try:
                self.dagu.delete_run(dag_name, run_id)
            except DaguError as exc:
                if exc.status != 404:
                    raise GatewayError(502, "dagu_error", "删除 Dagu 运行记录失败") from exc
        try:
            self.dagu.delete_dag(dag_name)
        except DaguError as exc:
            if exc.status != 404:
                raise GatewayError(502, "dagu_error", "删除 Dagu DAG 失败") from exc

    def delete_task(self, task_id):
        task = self._get_task(task_id)
        self._delete_task_runs(task)
        prompt_path = self.prompts_dir / f"{task_id}.txt"
        try:
            prompt_path.unlink()
        except FileNotFoundError:
            pass
        self.store.tasks.pop(task_id, None)
        self.store.save()
        return {"id": task_id, "deleted": True}

    def run_task(self, task_id):
        task = self._get_task(task_id)
        if self._kind(task) != "periodic":
            raise GatewayError(409, "not_supported", "只有周期任务支持立即执行一次")
        try:
            run_id = self.dagu.start_dag(task["dag_name"], None, singleton=False)
        except DaguError as exc:
            raise GatewayError(502, "dagu_error", "触发 Dagu 任务失败") from exc
        if not run_id:
            raise GatewayError(502, "dagu_error", "触发 Dagu 任务失败")
        task["run_id"] = run_id
        task["updated_at"] = _now()
        self.store.save()
        run_status = None
        try:
            run = self.dagu.get_run(task["dag_name"], run_id)
            run_status = self._run_status_label(run)
        except DaguError:
            pass
        return self._view(task, run_status)

    def cancel_task(self, task_id):
        task = self._get_task(task_id)
        if task["state"] == "cancelled":
            run_status, dagu_error = self._refresh(task)
            return self._view(task, run_status, dagu_error)
        run_status = None
        try:
            if self._kind(task) == "periodic":
                run_id, run_status = self._latest_periodic_run(task["dag_name"])
                if run_id:
                    task["run_id"] = run_id
                    self._stop_or_dequeue(task["dag_name"], run_id, run_status)
            elif self._is_delayed(task):
                run_id, run_status = self._latest_run_optional(task["dag_name"])
                if run_id:
                    task["run_id"] = run_id
                    self._stop_or_dequeue(task["dag_name"], run_id, run_status)
                try:
                    self.dagu.set_suspend(task["dag_name"], True)
                except DaguError as exc:
                    if exc.status != 404:
                        raise
                if not run_id:
                    # 还没触发时删除 DAG，避免以后恢复调度或调度器重启时补跑。
                    try:
                        self.dagu.delete_dag(task["dag_name"])
                    except DaguError as exc:
                        if exc.status != 404:
                            raise
            elif task.get("run_id"):
                run = self.dagu.get_run(task["dag_name"], task["run_id"])
                run_status = self._run_status_label(run)
                self._stop_or_dequeue(task["dag_name"], task["run_id"], run_status)
            if self._kind(task) == "periodic":
                self.dagu.set_suspend(task["dag_name"], True)
        except DaguError as exc:
            raise GatewayError(502, "dagu_error", "取消 Dagu 任务失败") from exc
        task["state"] = "cancelled"
        task["updated_at"] = _now()
        self.store.save()
        return self._view(task, run_status)

#!/usr/bin/env python3
"""cyolo local MCP Server（Streamable HTTP）。

给 MCP SuperAssistant G 提供五个受控工具：investigate、implement、get_diff、
read_session、list_sessions。服务跑在宿主；investigate、implement 通过 docker exec
进 pi_yolo_env 执行无头 Pi，get_diff 在宿主执行只读 git，read_session 只按精确 ID
读取历史 Pi 会话摘要，并可选调用一次无头 Pi 生成会话总结；list_sessions 只读列出
最近历史会话摘要。
"""

from __future__ import annotations

import argparse
import getpass
import hmac
from collections import deque
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from local_mcp.redaction import redact_text
else:
    from .redaction import redact_text

SERVER_NAME = "cyolo-local-mcp"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
DEFAULT_PORT = 3006
DEFAULT_TIMEOUT = 110
MAX_TIMEOUT = 115
DEFAULT_MAX_OUTPUT = 12000
GIT_TIMEOUT = 20
MAX_BODY_BYTES = 1024 * 1024
CAPTURE_LIMIT = 200_000
CONTAINER_NAME = "pi_yolo_env"
MAX_SESSION_BYTES = 50 * 1024 * 1024
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
MAX_USER_MESSAGES = 20
MAX_USER_CHARS = 350
MAX_ASSISTANT_MESSAGES = 5
MAX_ASSISTANT_CHARS = 600
MAX_SUMMARY_CHARS = 1200
MAX_DIGEST_CHARS = 24000
DEFAULT_LIST_LIMIT = 10
MAX_LIST_LIMIT = 30
MAX_LIST_FILES = 200
MAX_FIRST_MESSAGE_CHARS = 120

PLUGIN_DIR = Path(__file__).resolve().parents[1]
HEADLESS_SCRIPT = PLUGIN_DIR / "bin" / "cyolo-local-mcp-headless-pi.sh"

CORS_ALLOW_HEADERS = (
    "Content-Type, Authorization, Accept, Last-Event-ID, "
    "Mcp-Session-Id, Mcp-Protocol-Version"
)


class LocalMcpError(Exception):
    def __init__(self, code: int, message: str, http_status: int = 200, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.data = data


class InvalidParams(LocalMcpError):
    def __init__(self, message: str, data=None):
        super().__init__(-32602, f"Input validation error: {message}", 400, data)


class ProcessResult:
    def __init__(self, returncode: int, stdout: str, stderr: str, timed_out: bool):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.timed_out = timed_out


class CappedBuffer:
    """保留输出开头和结尾，避免超长日志占满内存或上下文。"""

    def __init__(self, limit: int):
        self.limit = limit
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    def append(self, chunk: bytes) -> None:
        self.total += len(chunk)
        head_cap = self.limit // 2
        tail_cap = self.limit - head_cap
        if len(self.head) < head_cap:
            take = min(head_cap - len(self.head), len(chunk))
            self.head.extend(chunk[:take])
            chunk = chunk[take:]
        if chunk:
            self.tail.extend(chunk)
            if len(self.tail) > tail_cap:
                del self.tail[: len(self.tail) - tail_cap]

    def text(self) -> str:
        head = bytes(self.head).decode("utf-8", "replace")
        tail = bytes(self.tail).decode("utf-8", "replace")
        if self.total <= self.limit:
            return head + tail
        return f"{head}\n[...输出过长，已省略中间部分...]\n{tail}"


def run_process(
    command: list[str],
    *,
    input_text: str = "",
    timeout: float,
    env: dict | None = None,
    cwd: str | Path | None = None,
) -> ProcessResult:
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=str(cwd) if cwd else None,
        start_new_session=True,
    )
    out = CappedBuffer(CAPTURE_LIMIT)
    err = CappedBuffer(CAPTURE_LIMIT)

    def read_stream(stream, target):
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                target.append(chunk)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def write_input():
        if process.stdin is None:
            return
        try:
            if input_text:
                process.stdin.write(input_text.encode("utf-8"))
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    out_thread = threading.Thread(target=read_stream, args=(process.stdout, out), daemon=True)
    err_thread = threading.Thread(target=read_stream, args=(process.stderr, err), daemon=True)
    in_thread = threading.Thread(target=write_input, daemon=True)
    out_thread.start()
    err_thread.start()
    in_thread.start()

    timed_out = False
    try:
        returncode = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            returncode = process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                returncode = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                returncode = 124

    in_thread.join(timeout=1)
    out_thread.join(timeout=2)
    err_thread.join(timeout=2)
    return ProcessResult(returncode, out.text(), err.text(), timed_out)


def truncate_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    marker = "\n\n[...输出过长，已截断...]\n\n"
    remaining = max(0, limit - len(marker))
    head_len = int(remaining * 0.7)
    tail_len = remaining - head_len
    return text[:head_len] + marker + (text[-tail_len:] if tail_len else "")


def clip_session_text(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n[...内容过长，已截断...]"


def extract_session_text(content) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            value = block.get("text")
            if isinstance(value, str) and value.strip():
                parts.append(value)
        elif isinstance(block, str) and block.strip():
            parts.append(block)
    return "\n".join(parts)


def has_tool_call(content) -> bool:
    if not isinstance(content, list):
        return False
    return any(
        isinstance(block, dict) and block.get("type") == "toolCall"
        for block in content
    )


class SessionMismatchError(Exception):
    pass


def parse_session_file(
    path: Path,
    session_id: str,
    *,
    deadline: float | None = None,
    include_summary: bool = False,
) -> dict:
    meta = {}
    user_count = 0
    conclusion_count = 0
    skipped_lines = 0
    timed_out = False
    recent_users = deque(maxlen=MAX_USER_MESSAGES)
    recent_conclusions = deque(maxlen=MAX_ASSISTANT_MESSAGES)
    digest_parts = []

    with path.open(encoding="utf-8", errors="replace") as stream:
        for line_number, raw_line in enumerate(stream, 1):
            if deadline is not None and time.monotonic() > deadline:
                timed_out = True
                break
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                skipped_lines += 1
                continue
            if not isinstance(entry, dict):
                skipped_lines += 1
                continue
            if entry.get("type") == "session":
                recorded_id = entry.get("id")
                if isinstance(recorded_id, str) and recorded_id and recorded_id != session_id:
                    raise SessionMismatchError
                if not meta:
                    meta = {
                        "cwd": entry.get("cwd"),
                        "timestamp": entry.get("timestamp"),
                    }
                continue
            if entry.get("type") != "message":
                continue
            message = entry.get("message")
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            timestamp = entry.get("timestamp") or message.get("timestamp") or ""
            if not isinstance(timestamp, str):
                timestamp = str(timestamp)
            timestamp = timestamp[:64]
            content = message.get("content")
            if role == "user":
                user_count += 1
                text = extract_session_text(content).strip()
                if text:
                    recent_users.append((timestamp, text))
                    if include_summary and len(digest_parts) < 2000:
                        digest_parts.append("用户：" + clip_session_text(text, 1200))
            elif role == "assistant":
                if has_tool_call(content):
                    continue
                text = extract_session_text(content).strip()
                if text:
                    conclusion_count += 1
                    recent_conclusions.append((timestamp, text))
                    if include_summary and len(digest_parts) < 2000:
                        digest_parts.append("助手：" + clip_session_text(text, 1200))

    digest = "\n\n".join(digest_parts)
    if len(digest) > MAX_DIGEST_CHARS:
        digest = truncate_text(digest, MAX_DIGEST_CHARS)
    return {
        "cwd": meta.get("cwd") if isinstance(meta.get("cwd"), str) else "未知",
        "started": (
            meta.get("timestamp")
            if isinstance(meta.get("timestamp"), str)
            else "未知"
        ),
        "user_count": user_count,
        "conclusion_count": conclusion_count,
        "skipped_lines": skipped_lines,
        "recent_users": list(recent_users),
        "recent_conclusions": list(recent_conclusions),
        "digest": digest,
        "timed_out": timed_out,
    }


def render_session_summary(
    session_id: str,
    data: dict,
    pi_summary: str | None = None,
) -> str:
    user_count = data["user_count"]
    conclusion_count = data["conclusion_count"]
    recent_users = data["recent_users"]
    recent_conclusions = data["recent_conclusions"]
    lines = [
        f"会话 ID：{session_id}",
        f"工作目录：{data['cwd']}",
        f"开始时间：{data['started']}",
        (
            f"用户消息：共 {user_count} 条"
            + (f"，只显示最近 {len(recent_users)} 条" if user_count > len(recent_users) else "")
        ),
        (
            f"助手结论：共 {conclusion_count} 条"
            + (
                f"，只显示最近 {len(recent_conclusions)} 条"
                if conclusion_count > len(recent_conclusions)
                else ""
            )
        ),
    ]
    if data["timed_out"]:
        lines.append("读取超时，以下内容可能不完整。")
    if data["skipped_lines"]:
        lines.append(f"无法解析的行：{data['skipped_lines']} 行")
    if pi_summary is not None:
        lines.extend(["", "## Pi 会话总结", clip_session_text(pi_summary, MAX_SUMMARY_CHARS)])
    lines.extend(["", "## 用户消息"])
    if recent_users:
        for timestamp, text in recent_users:
            label = f"[{timestamp}] " if timestamp else ""
            lines.append(label + clip_session_text(text, MAX_USER_CHARS))
    else:
        lines.append("（没有用户消息）")
    lines.extend(["", "## 最近结论"])
    if recent_conclusions:
        for timestamp, text in recent_conclusions:
            label = f"[{timestamp}] " if timestamp else ""
            lines.append(label + clip_session_text(text, MAX_ASSISTANT_CHARS))
    else:
        lines.append("（没有助手结论）")
    return "\n".join(lines)


def resolve_allowed_roots() -> list[Path]:
    roots = [Path.home() / "projects", Path("/tmp")]
    resolved = []
    for root in roots:
        try:
            value = root.resolve()
        except OSError:
            continue
        if value not in resolved:
            resolved.append(value)
    return resolved


def is_under_roots(path: Path, roots: list[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def resolve_tool_path(raw: str, base: Path, roots: list[Path], field: str) -> Path:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        raise InvalidParams(f"{field} 路径无法解析") from None
    if not is_under_roots(resolved, roots):
        raise InvalidParams(
            f"{field} 必须在允许目录内：{'、'.join(str(root) for root in roots)}"
        )
    if not resolved.exists():
        raise InvalidParams(f"{field} 路径不存在：{resolved}")
    return resolved


def validate_string(
    args: dict,
    field: str,
    *,
    required: bool,
    max_len: int,
    allow_control: bool = False,
) -> str | None:
    if field not in args or args[field] is None:
        if required:
            raise InvalidParams(f"缺少必填字段 {field}")
        return None
    value = args[field]
    if not isinstance(value, str):
        raise InvalidParams(f"{field} 必须是字符串")
    value = value.strip()
    if not value:
        if required:
            raise InvalidParams(f"{field} 不能为空")
        return None
    if len(value) > max_len:
        raise InvalidParams(f"{field} 长度不能超过 {max_len}")
    if not allow_control and any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise InvalidParams(f"{field} 不能包含控制字符")
    return value


def reject_unknown_fields(args: dict, allowed: set[str]) -> None:
    unknown = sorted(set(args) - allowed)
    if unknown:
        raise InvalidParams(f"未知字段：{', '.join(unknown)}")


class LocalMcpConfig:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        workdir: Path,
        timeout: int,
        max_output: int,
        container: str = CONTAINER_NAME,
        sessions_dir: Path | None = None,
        auth_token: str | None = None,
    ):
        self.host = host
        self.port = port
        self.workdir = workdir
        self.timeout = timeout
        self.max_output = max_output
        self.container = container
        self.auth_token = auth_token or None
        self.sessions_dir = (
            Path(sessions_dir).expanduser()
            if sessions_dir is not None
            else Path.home() / ".pi" / "agent" / "sessions"
        )
        self.username = getpass.getuser()
        self.roots = resolve_allowed_roots()


class LocalMcpApp:
    def __init__(self, config: LocalMcpConfig):
        self.config = config
        self._implement_lock = threading.Lock()
        self._local = threading.local()

    def tool_definitions(self) -> list[dict]:
        timeout = self.config.timeout
        return [
            {
                "name": "investigate",
                "description": (
                    f"只读调查问题；单次最多约 {timeout} 秒，超时终止。"
                    "读取文件、搜代码、查配置和日志，返回精简结论、文件路径和关键片段，不改文件。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "要调查的问题，尽量具体",
                        },
                        "scope": {
                            "type": "string",
                            "description": "可选；调查范围，路径或关键词",
                        },
                    },
                    "required": ["query"],
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
            {
                "name": "implement",
                "description": (
                    f"按方案改代码并跑测试；单次最多约 {timeout} 秒，超时终止。"
                    "不提交、不推送，返回改动摘要和测试结果。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "plan": {
                            "type": "string",
                            "description": "实现方案，写明要改什么、验收或测试要求",
                        },
                    },
                    "required": ["plan"],
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": False,
                    "destructiveHint": True,
                    "idempotentHint": False,
                    "openWorldHint": False,
                },
            },
            {
                "name": "get_diff",
                "description": (
                    f"返回当前 git status 和精简 diff；单次最多约 {timeout} 秒，通常很快。"
                    "可选 target 指定仓库或目录。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "target": {
                            "type": "string",
                            "description": "可选；git 仓库或目录路径，默认使用服务工作目录",
                        },
                    },
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
            {
                "name": "read_session",
                "description": (
                    f"按精确 ID 查看历史 Pi 会话摘要；单次最多约 {timeout} 秒，超时终止。"
                    "返回工作目录、最近 20 条用户消息和最近 5 条助手结论；"
                    "可选 include_summary=true 额外调用一次无头 Pi 总结整个会话。"
                    "不含思考过程、工具输出和敏感值。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "session_id": {
                            "type": "string",
                            "description": "要查看的历史 Pi 会话 ID，必须精确匹配",
                        },
                        "include_summary": {
                            "type": "boolean",
                            "description": (
                                "可选，默认 false；true 时额外调用一次无头 Pi 总结整个会话，"
                                "耗时更长，最多约 110 秒，超时终止"
                            ),
                        },
                    },
                    "required": ["session_id"],
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
            {
                "name": "list_sessions",
                "description": (
                    f"列出最近历史 Pi 会话摘要；单次最多约 {timeout} 秒，通常很快。"
                    "按修改时间倒序返回会话 ID、更新时间、工作目录和首句摘要；"
                    "可选 limit 控制条数，可选 cwd 按工作目录路径或关键词过滤。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": MAX_LIST_LIMIT,
                            "default": DEFAULT_LIST_LIMIT,
                            "description": (
                                f"可选；返回会话条数，默认 {DEFAULT_LIST_LIMIT}，"
                                f"范围 1~{MAX_LIST_LIMIT}"
                            ),
                        },
                        "cwd": {
                            "type": "string",
                            "description": (
                                "可选；按工作目录过滤。绝对路径或 ~ 开头按该目录及其子目录匹配，"
                                "其他值按忽略大小写的子串匹配"
                            ),
                        },
                    },
                    "additionalProperties": False,
                },
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
        ]

    def finalize_output_with_count(self, text: str) -> tuple[str, int]:
        redacted, count = redact_text(text)
        note = f"\n\n[敏感信息已自动脱敏 {count} 处]" if count else ""
        limit = max(0, self.config.max_output - len(note))
        return truncate_text(redacted, limit) + note, count

    def finalize_output(self, text: str) -> str:
        return self.finalize_output_with_count(text)[0]

    def _set_exit_code(self, value: str) -> None:
        self._local.exit_code = value

    def run_headless(self, mode: str, workdir: Path, prompt: str) -> tuple[str, bool]:
        script = HEADLESS_SCRIPT
        if not script.is_file():
            return f"找不到无头调用脚本：{script}", True
        command = [
            str(script),
            "--workdir",
            str(workdir),
            "--mode",
            mode,
            "--timeout",
            str(self.config.timeout),
        ]
        result = run_process(
            command,
            input_text=prompt,
            timeout=self.config.timeout + 5,
            env=os.environ.copy(),
        )
        self._set_exit_code("124" if result.timed_out else str(result.returncode))
        if result.timed_out or result.returncode == 124:
            partial = result.stdout.strip() or result.stderr.strip()
            text = f"工具调用超过约 {self.config.timeout} 秒上限，已在容器内终止。"
            if partial:
                text += f"\n\n已产生的部分输出：\n{partial}"
            return text, True
        if result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip() or "没有错误输出。"
            return f"执行失败（退出码 {result.returncode}）。\n{detail}", True
        output = result.stdout.strip()
        if not output:
            output = result.stderr.strip() or "命令已执行，但没有文本输出。"
        return output, False

    def run_git(
        self, workdir: Path, args: list[str], *, timeout: float = GIT_TIMEOUT
    ) -> ProcessResult:
        result = run_process(
            ["git", *args], input_text=None, timeout=timeout, cwd=workdir
        )
        self._set_exit_code("124" if result.timed_out else str(result.returncode))
        return result

    def investigate(self, args: dict) -> tuple[str, bool]:
        reject_unknown_fields(args, {"query", "scope"})
        query = validate_string(args, "query", required=True, max_len=4000)
        scope = validate_string(args, "scope", required=False, max_len=500)
        workdir = self.config.workdir
        scope_line = ""
        if scope:
            scope_line = f"\n调查范围：{scope}"
            candidate = Path(scope).expanduser()
            if not candidate.is_absolute():
                candidate = self.config.workdir / candidate
            try:
                resolved = candidate.resolve()
            except OSError:
                resolved = None
            if (
                resolved is not None
                and resolved.exists()
                and is_under_roots(resolved, self.config.roots)
            ):
                workdir = resolved if resolved.is_dir() else resolved.parent
                scope_line = f"\n调查范围：{resolved}"
        prompt = (
            "你是只读调查助手。禁止修改任何文件，禁止执行写操作。\n"
            f"工作目录：{workdir}\n"
            f"问题：{query}{scope_line}\n\n"
            "要求：\n"
            "1. 用搜索、读取和只读命令定位证据。\n"
            "2. 输出简洁结论、证据文件路径和关键片段；片段每处不超过 20 行。\n"
            "3. 无法确认的地方明确写“未确认”。\n"
            "4. 不要读取或输出密钥、token、密码、完整环境变量或敏感配置。\n"
            "5. 总输出控制在 3000 字以内。\n"
        )
        return self.run_headless("investigate", workdir, prompt)

    def implement(self, args: dict) -> tuple[str, bool]:
        reject_unknown_fields(args, {"plan"})
        plan = validate_string(args, "plan", required=True, max_len=16000, allow_control=True)
        if not self._implement_lock.acquire(blocking=False):
            return "当前已有 implement 修改任务正在执行，请等待完成后再试。", True
        try:
            return self._run_implement(plan)
        finally:
            self._implement_lock.release()

    def _run_implement(self, plan: str) -> tuple[str, bool]:
        workdir = self.config.workdir
        prompt = (
            "你是本地代码实现助手。按下面方案修改代码并运行相关测试。\n"
            f"工作目录：{workdir}\n\n"
            f"方案：\n{plan}\n\n"
            "要求：\n"
            "1. 只按方案修改，跨仓库时按方案中的路径操作。\n"
            "2. 不要执行 git commit、git push、切分支或删除无关文件。\n"
            "3. 修改后运行最相关的测试；失败时如实返回关键失败原因，不要伪造通过。\n"
            "4. 返回：改动摘要（文件列表）、测试命令和结果、未完成项或风险。\n"
            "5. 不输出密钥、token、密码或完整环境变量。\n"
            "6. 总输出控制在 4000 字以内。\n"
        )
        return self.run_headless("implement", workdir, prompt)

    def get_diff(self, args: dict) -> tuple[str, bool]:
        reject_unknown_fields(args, {"target"})
        target = validate_string(args, "target", required=False, max_len=500)
        if target:
            resolved = resolve_tool_path(target, self.config.workdir, self.config.roots, "target")
            workdir = resolved if resolved.is_dir() else resolved.parent
        else:
            workdir = self.config.workdir

        timeout_seconds = max(0.1, min(float(GIT_TIMEOUT), float(self.config.timeout)))
        deadline = time.monotonic() + timeout_seconds

        def remaining() -> float:
            return max(0.1, deadline - time.monotonic())

        def git_timeout_message(label: str) -> str:
            return f"{label} 超过 {timeout_seconds:g} 秒未完成，已终止。"

        if time.monotonic() > deadline:
            return git_timeout_message("git 读取"), True
        status = self.run_git(workdir, ["status", "--short", "--branch"], timeout=remaining())
        if status.timed_out:
            return git_timeout_message("git status"), True
        if status.returncode != 0:
            detail = status.stderr.strip() or status.stdout.strip() or "未知错误"
            return f"无法读取 git 状态：{detail}", True

        if time.monotonic() > deadline:
            return git_timeout_message("git diff"), True
        diff = self.run_git(
            workdir,
            ["diff", "--no-color", "--no-ext-diff", "--unified=2", "HEAD"],
            timeout=remaining(),
        )
        if diff.timed_out:
            return git_timeout_message("git diff"), True
        if diff.returncode != 0:
            if time.monotonic() > deadline:
                return git_timeout_message("git diff"), True
            staged = self.run_git(
                workdir,
                ["diff", "--no-color", "--no-ext-diff", "--unified=2", "--cached"],
                timeout=remaining(),
            )
            if staged.timed_out:
                return git_timeout_message("git diff"), True
            if time.monotonic() > deadline:
                return git_timeout_message("git diff"), True
            unstaged = self.run_git(
                workdir,
                ["diff", "--no-color", "--no-ext-diff", "--unified=2"],
                timeout=remaining(),
            )
            if unstaged.timed_out:
                return git_timeout_message("git diff"), True
            if staged.returncode != 0 or unstaged.returncode != 0:
                detail = (
                    unstaged.stderr.strip()
                    or staged.stderr.strip()
                    or diff.stderr.strip()
                    or "未知错误"
                )
                return f"无法读取 git diff：{detail}", True
            diff_text = "\n".join(
                part for part in (staged.stdout.strip(), unstaged.stdout.strip()) if part
            )
        else:
            diff_text = diff.stdout.strip()

        status_text = status.stdout.strip() or "（工作区干净）"
        parts = [
            f"工作目录：{workdir}",
            "## git status",
            status_text,
            "## git diff",
            diff_text or "（没有未提交的已跟踪文件改动）",
        ]
        return "\n".join(parts), False

    def generate_session_summary(self, session_id: str, data: dict) -> str:
        workdir = self.config.workdir
        cwd = data.get("cwd")
        if isinstance(cwd, str) and cwd and cwd != "未知":
            try:
                candidate = Path(cwd).resolve()
            except OSError:
                candidate = None
            if (
                candidate is not None
                and candidate.is_dir()
                and is_under_roots(candidate, self.config.roots)
            ):
                workdir = candidate
        digest, _ = redact_text(data.get("digest", ""))
        if not digest.strip():
            digest = "（会话中没有可用的用户消息或助手结论）"
        prompt = (
            "你是历史会话总结助手。请根据下面的会话转写，用简体中文总结这次会话。\n"
            f"会话 ID：{session_id}\n"
            f"工作目录：{cwd or '未知'}\n\n"
            "总结要包含：会话目标、已完成工作、关键决定、当前状态和未完成项、下一步建议。\n"
            "不要编造转写里没有的内容；不要输出密钥、token、密码或完整环境变量；"
            "总长不超过 800 字。\n\n"
            "会话转写（已脱敏）：\n"
            f"{digest}\n"
        )
        summary_text, is_error = self.run_headless("summarize", workdir, prompt)
        if is_error:
            detail = clip_session_text(summary_text, 600)
            if detail:
                return f"生成总结失败，仍返回下面提取的消息。\n\n{detail}"
            return "生成总结失败，仍返回下面提取的消息。"
        return clip_session_text(summary_text, MAX_SUMMARY_CHARS)

    def read_session(self, args: dict) -> tuple[str, bool]:
        reject_unknown_fields(args, {"session_id", "include_summary"})
        session_id = validate_string(
            args, "session_id", required=True, max_len=128
        )
        if not SESSION_ID_RE.fullmatch(session_id):
            raise InvalidParams("session_id 只能包含字母、数字、下划线和连字符")
        include_summary = args.get("include_summary", False)
        if not isinstance(include_summary, bool):
            raise InvalidParams("include_summary 必须是布尔值")
        sessions_root = self.config.sessions_dir
        if not sessions_root.is_dir():
            return "找不到历史会话目录，无法读取。", True
        try:
            root = sessions_root.resolve()
        except OSError:
            return "历史会话目录无法访问。", True

        deadline = time.monotonic() + max(1.0, float(self.config.timeout))
        matches = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if time.monotonic() > deadline:
                return "读取会话超过时间上限，已终止。", True
            for name in filenames:
                if name != f"{session_id}.jsonl" and not name.endswith(
                    f"_{session_id}.jsonl"
                ):
                    continue
                candidate = Path(dirpath) / name
                try:
                    resolved = candidate.resolve()
                except OSError:
                    continue
                if resolved != root and root not in resolved.parents:
                    continue
                if resolved.is_file():
                    matches.append(resolved)
        unique_matches = sorted(set(matches))
        if not unique_matches:
            return f"找不到会话：{session_id}", True
        if len(unique_matches) > 1:
            return f"找到多个匹配会话，无法确定：{session_id}", True
        path = unique_matches[0]
        try:
            if path.stat().st_size > MAX_SESSION_BYTES:
                return "会话文件过大，拒绝读取。", True
            data = parse_session_file(
                path,
                session_id,
                deadline=deadline,
                include_summary=include_summary,
            )
        except SessionMismatchError:
            return "会话文件 ID 与请求不一致，拒绝读取。", True
        except OSError:
            return "无法读取会话文件。", True

        pi_summary = None
        if include_summary:
            if data["timed_out"]:
                pi_summary = "读取会话超时，未生成 Pi 总结。"
            else:
                pi_summary = self.generate_session_summary(session_id, data)
        return render_session_summary(session_id, data, pi_summary), False

    def _read_session_list_entry(self, path: Path) -> dict | None:
        header_seen = False
        header_id = None
        cwd = "-"
        first_message = ""
        found_user = False
        try:
            with path.open(encoding="utf-8", errors="replace") as stream:
                for raw_line in stream:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    except (json.JSONDecodeError, ValueError):
                        continue
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("type") == "session":
                        if not header_seen:
                            header_seen = True
                            recorded_id = entry.get("id")
                            if (
                                isinstance(recorded_id, str)
                                and SESSION_ID_RE.fullmatch(recorded_id)
                            ):
                                header_id = recorded_id
                            raw_cwd = entry.get("cwd")
                            if isinstance(raw_cwd, str) and raw_cwd.strip():
                                cwd = raw_cwd.strip()
                        if found_user:
                            break
                        continue
                    if found_user or entry.get("type") != "message":
                        continue
                    message = entry.get("message")
                    if not isinstance(message, dict) or message.get("role") != "user":
                        continue
                    text = extract_session_text(message.get("content")).strip()
                    if not text:
                        continue
                    first_message = text
                    found_user = True
                    if header_seen:
                        break
        except OSError:
            return None

        session_id = header_id
        if session_id is None:
            stem = path.name[: -len(".jsonl")]
            match = re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-\d{3}Z_(.+)", stem
            )
            candidate_id = match.group(1) if match else stem
            if SESSION_ID_RE.fullmatch(candidate_id):
                session_id = candidate_id
        if session_id is None:
            return None

        normalized = re.sub(r"\s+", " ", first_message).strip()
        if normalized:
            normalized = normalized[:MAX_FIRST_MESSAGE_CHARS]
        else:
            normalized = "（无用户消息）"
        return {
            "session_id": session_id,
            "cwd": cwd,
            "first_message": normalized,
        }

    @staticmethod
    def _normalize_cwd_path(raw: str) -> Path:
        candidate = Path(raw).expanduser()
        try:
            return candidate.resolve(strict=False)
        except OSError:
            return Path(os.path.normpath(str(candidate)))

    def _cwd_matcher(self, cwd_filter: str | None):
        if not cwd_filter:
            return lambda _cwd: True
        if os.path.isabs(cwd_filter) or cwd_filter.startswith("~"):
            target = self._normalize_cwd_path(cwd_filter)

            def match_directory(cwd: str) -> bool:
                if not cwd or cwd == "-":
                    return False
                value = self._normalize_cwd_path(cwd)
                return value == target or target in value.parents

            return match_directory
        needle = cwd_filter.lower()

        def match_keyword(cwd: str) -> bool:
            return bool(cwd) and cwd != "-" and needle in cwd.lower()

        return match_keyword

    def list_sessions(self, args: dict) -> tuple[str, bool]:
        reject_unknown_fields(args, {"limit", "cwd"})
        limit = args.get("limit", DEFAULT_LIST_LIMIT)
        if limit is None:
            limit = DEFAULT_LIST_LIMIT
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise InvalidParams("limit 必须是整数")
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise InvalidParams(f"limit 必须在 1 到 {MAX_LIST_LIMIT} 之间")
        cwd_filter = validate_string(args, "cwd", required=False, max_len=500)

        sessions_root = self.config.sessions_dir
        if not sessions_root.is_dir():
            return "找不到历史会话目录，无法列出。", True
        try:
            root = sessions_root.resolve()
        except OSError:
            return "历史会话目录无法访问。", True

        candidates = []
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            for name in filenames:
                if not name.endswith(".jsonl"):
                    continue
                candidate = Path(dirpath) / name
                try:
                    resolved = candidate.resolve()
                except OSError:
                    continue
                if resolved != root and root not in resolved.parents:
                    continue
                if not resolved.is_file():
                    continue
                try:
                    mtime = resolved.stat().st_mtime
                except OSError:
                    continue
                candidates.append((mtime, resolved))
        if not candidates:
            return "历史会话目录里没有可用的会话文件。", False
        candidates.sort(key=lambda item: item[0], reverse=True)
        matcher = self._cwd_matcher(cwd_filter)

        total_matches = 0
        rows = []
        for mtime, path in candidates[:MAX_LIST_FILES]:
            item = self._read_session_list_entry(path)
            if item is None:
                continue
            if not matcher(item["cwd"]):
                continue
            total_matches += 1
            if len(rows) < limit:
                rows.append((mtime, item))
        if total_matches == 0:
            if cwd_filter:
                return f"没有找到工作目录匹配“{cwd_filter}”的历史会话。", False
            return "没有找到可用的历史会话。", False

        lines = [
            f"历史会话：共匹配 {total_matches} 条，按更新时间倒序显示最近 {len(rows)} 条。"
        ]
        if len(candidates) > MAX_LIST_FILES:
            lines.append(f"（只扫描最近 {MAX_LIST_FILES} 个会话文件）")
        for mtime, item in rows:
            stamp = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat(
                timespec="seconds"
            )
            lines.append(
                f"- {item['session_id']} | {stamp} | {item['cwd']} | {item['first_message']}"
            )
        if total_matches > len(rows):
            lines.append(
                f"另外还有 {total_matches - len(rows)} 条未显示；可提高 limit 或按 cwd 过滤。"
            )
        return "\n".join(lines), False

    def _audit_target(self, name: str, arguments) -> str:
        if not isinstance(arguments, dict):
            return "-"
        if name == "read_session":
            value = arguments.get("session_id")
        elif name == "get_diff":
            value = arguments.get("target")
        elif name == "list_sessions":
            value = arguments.get("cwd")
        else:
            return "-"
        if isinstance(value, str) and value.strip():
            return self._sanitize_log_field(value.strip())
        return "-"

    @staticmethod
    def _sanitize_log_field(value: str, limit: int = 200) -> str:
        cleaned = re.sub(r"[\s\x00-\x1f\x7f]+", "_", value)
        return cleaned[:limit] or "-"

    def _audit_log(
        self,
        tool: str,
        target: str,
        status: str,
        exit_code: str,
        redacted: int,
        elapsed_ms: int,
    ) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sys.stderr.write(
            f"{stamp} audit tool={self._sanitize_log_field(tool)} "
            f"target={target} status={status} exit={exit_code} "
            f"redacted={redacted} ms={elapsed_ms}\n"
        )
        sys.stderr.flush()

    def call_tool(self, name: str, arguments: dict) -> dict:
        started = time.monotonic()
        self._local.exit_code = None
        tool_label = name if isinstance(name, str) and name else "-"
        target = self._audit_target(name, arguments)
        status = "error"
        redacted_count = 0
        try:
            if not isinstance(arguments, dict):
                raise InvalidParams("arguments 必须是对象")
            handlers = {
                "investigate": self.investigate,
                "implement": self.implement,
                "get_diff": self.get_diff,
                "read_session": self.read_session,
                "list_sessions": self.list_sessions,
            }
            handler = handlers.get(name)
            if handler is None:
                raise InvalidParams(f"未知工具：{name}")
            try:
                text, is_error = handler(arguments)
            except InvalidParams:
                raise
            except Exception as exc:  # noqa: BLE001 - 工具失败要返回给调用方
                text = f"工具执行异常：{type(exc).__name__}"
                is_error = True
            output, redacted_count = self.finalize_output_with_count(text)
            status = "error" if is_error else "ok"
            return {
                "content": [{"type": "text", "text": output}],
                "isError": bool(is_error),
            }
        finally:
            exit_code = getattr(self._local, "exit_code", None) or "-"
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self._audit_log(
                tool_label, target, status, exit_code, redacted_count, elapsed_ms
            )


def json_rpc_result(message_id, result):
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def json_rpc_error(message_id, code, message, data=None):
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": message_id, "error": error}


def handle_rpc_message(app: LocalMcpApp, message) -> tuple[dict | None, int, dict]:
    """处理单条 JSON-RPC 消息，返回 (响应, HTTP 状态码, 额外响应头)。"""
    headers: dict[str, str] = {}
    if not isinstance(message, dict):
        return json_rpc_error(None, -32600, "Invalid Request"), 400, headers
    method = message.get("method")
    message_id = message.get("id")
    has_id = "id" in message
    if not isinstance(method, str) or not method:
        return json_rpc_error(message_id if has_id else None, -32600, "Invalid Request"), 400, headers

    if not has_id or method.startswith("notifications/"):
        return None, 202, headers

    try:
        if method == "initialize":
            requested = message.get("params", {}).get("protocolVersion") if isinstance(message.get("params"), dict) else None
            protocol_version = (
                requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
            )
            session_id = uuid.uuid4().hex
            headers["Mcp-Session-Id"] = session_id
            result = {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "本地编码闭环工具：只读调查、按方案实现、查看 git diff、按精确 ID 查看历史会话摘要、列出最近历史会话。"
                    f"单次工具调用最多约 {app.config.timeout} 秒。"
                ),
            }
            return json_rpc_result(message_id, result), 200, headers
        if method == "ping":
            return json_rpc_result(message_id, {}), 200, headers
        if method == "tools/list":
            return json_rpc_result(message_id, {"tools": app.tool_definitions()}), 200, headers
        if method == "tools/call":
            params = message.get("params")
            if not isinstance(params, dict):
                raise InvalidParams("tools/call 缺少 params")
            name = params.get("name")
            if not isinstance(name, str) or not name:
                raise InvalidParams("缺少工具名 name")
            arguments = params.get("arguments", {})
            if arguments is None:
                arguments = {}
            result = app.call_tool(name, arguments)
            return json_rpc_result(message_id, result), 200, headers
        if method in ("resources/list", "prompts/list"):
            raise LocalMcpError(-32601, f"Method not found: {method}")
        raise LocalMcpError(-32601, f"Method not found: {method}")
    except LocalMcpError as exc:
        response = json_rpc_error(message_id, exc.code, exc.message, exc.data)
        return response, exc.http_status, headers
    except Exception as exc:  # noqa: BLE001
        return json_rpc_error(message_id, -32603, f"Internal error: {type(exc).__name__}"), 200, headers


def allowed_origin(origin: str) -> bool:
    if not origin:
        return False
    if origin.startswith("chrome-extension://") or origin.startswith("moz-extension://"):
        return len(origin.split("://", 1)[1]) > 0
    match = re.match(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$", origin)
    return bool(match)


class McpHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, app: LocalMcpApp):
        self.app = app
        super().__init__(address, handler)


class McpRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "cyolo-local-mcp/1"

    def _start_timer(self) -> None:
        self._started_at = time.monotonic()

    def log_request(self, code="-", size="-"):
        path = urlparse(self.path).path
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        started = getattr(self, "_started_at", None)
        elapsed = ""
        if started is not None:
            elapsed = f" {int((time.monotonic() - started) * 1000)}ms"
        sys.stderr.write(f"{stamp} {self.command or '-'} {path} {code}{elapsed}\n")
        sys.stderr.flush()

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        if allowed_origin(origin):
            return True
        self.close_connection = True
        self._send_plain(403, "Origin not allowed")
        return False

    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin and allowed_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", CORS_ALLOW_HEADERS)
        self.send_header(
            "Access-Control-Expose-Headers", "Mcp-Session-Id, Mcp-Protocol-Version"
        )
        self.send_header("Access-Control-Max-Age", "600")
        if self.headers.get("Access-Control-Request-Private-Network", "").lower() == "true":
            self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_bytes(self, status: int, body: bytes, content_type: str | None) -> None:
        self.send_response(status)
        self._cors_headers()
        if content_type:
            self.send_header("Content-Type", content_type)
        if status not in (204, 304):
            self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, payload, extra_headers: dict | None = None):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_plain(self, status: int, message: str) -> None:
        self._send_bytes(status, message.encode("utf-8"), "text/plain; charset=utf-8")

    def _route_path(self) -> str:
        path = urlparse(self.path).path
        return "/mcp" if path in ("/", "/mcp", "/mcp/") else path

    def _authorized(self) -> bool:
        token = self.server.app.config.auth_token
        if not token:
            return True
        header = self.headers.get("Authorization")
        if not isinstance(header, str):
            return False
        return hmac.compare_digest(header, f"Bearer {token}")

    @staticmethod
    def _payload_is_ping(payload) -> bool:
        if isinstance(payload, dict):
            return payload.get("method") == "ping"
        if isinstance(payload, list) and payload:
            return all(
                isinstance(item, dict) and item.get("method") == "ping"
                for item in payload
            )
        return False

    def do_OPTIONS(self):
        self._start_timer()
        if not self._origin_allowed():
            return
        if self._route_path() != "/mcp":
            self._send_plain(404, "Not Found")
            return
        self._send_bytes(204, b"", None)

    def do_GET(self):
        self._start_timer()
        if not self._origin_allowed():
            return
        if self._route_path() != "/mcp":
            self._send_plain(404, "Not Found")
            return
        self.send_response(405)
        self._cors_headers()
        self.send_header("Allow", "POST, OPTIONS, DELETE")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_DELETE(self):
        self._start_timer()
        if not self._origin_allowed():
            return
        if self._route_path() != "/mcp":
            self._send_plain(404, "Not Found")
            return
        self._send_bytes(204, b"", None)

    def do_POST(self):
        self._start_timer()
        if not self._origin_allowed():
            return
        if self._route_path() != "/mcp":
            self.close_connection = True
            self._send_plain(404, "Not Found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.close_connection = True
            self._send_plain(400, "Bad Content-Length")
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self.close_connection = True
            self._send_plain(413, "Request body too large")
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            if not self._authorized():
                self.close_connection = True
                self._send_json(401, json_rpc_error(None, -32001, "Unauthorized"))
                return
            self._send_json(
                400,
                json_rpc_error(None, -32700, "Parse error"),
            )
            return
        if not self._payload_is_ping(payload) and not self._authorized():
            self.close_connection = True
            self._send_json(401, json_rpc_error(None, -32001, "Unauthorized"))
            return

        extra_headers: dict[str, str] = {}
        if isinstance(payload, list):
            if not payload:
                self._send_json(400, json_rpc_error(None, -32600, "Invalid Request"))
                return
            responses = []
            status = 200
            for item in payload:
                response, item_status, item_headers = handle_rpc_message(self.server.app, item)
                if response is not None:
                    responses.append(response)
                status = max(status, item_status)
                extra_headers.update(item_headers)
            if not responses:
                self._send_bytes(202, b"", None)
                return
            self._send_json(status, responses, extra_headers)
            return

        response, status, extra_headers = handle_rpc_message(self.server.app, payload)
        if response is None:
            self._send_bytes(202, b"", None)
            return
        self._send_json(status, response, extra_headers)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="cyolo local MCP Server")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口，默认 3006")
    parser.add_argument(
        "--token-file",
        default=None,
        help="可选；读取 Bearer Token 的文件路径，优先于 CYOLO_LOCAL_MCP_TOKEN",
    )
    parser.add_argument(
        "--workdir",
        default=str(Path.home() / "projects"),
        help="工具默认工作目录，默认 $HOME/projects",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"单次工具调用超时秒数，默认 {DEFAULT_TIMEOUT}，最大 {MAX_TIMEOUT}",
    )
    parser.add_argument(
        "--max-output",
        type=int,
        default=DEFAULT_MAX_OUTPUT,
        help=f"单次工具输出最大字符数，默认 {DEFAULT_MAX_OUTPUT}",
    )
    args = parser.parse_args(argv)
    token = None
    if args.token_file:
        try:
            token = Path(args.token_file).expanduser().read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise SystemExit(f"无法读取 token 文件：{args.token_file}（{exc}）") from None
    else:
        env_token = os.environ.get("CYOLO_LOCAL_MCP_TOKEN", "")
        token = env_token.strip() if env_token else ""
    args.auth_token = token or None
    return args


def build_config(args) -> LocalMcpConfig:
    if not 1 <= args.port <= 65535:
        raise SystemExit(f"端口不合法：{args.port}")
    if not 1 <= args.timeout <= MAX_TIMEOUT:
        raise SystemExit(f"超时必须在 1 到 {MAX_TIMEOUT} 秒之间（扩展单次调用上限 120 秒）")
    if args.max_output < 500:
        raise SystemExit("--max-output 不能小于 500")
    roots = resolve_allowed_roots()
    workdir = Path(args.workdir).expanduser()
    try:
        workdir = workdir.resolve()
    except OSError as exc:
        raise SystemExit(f"工作目录无法解析：{args.workdir}（{exc}）") from None
    if not workdir.is_dir():
        raise SystemExit(f"工作目录不存在或不是目录：{workdir}")
    if not is_under_roots(workdir, roots):
        raise SystemExit(
            f"工作目录必须在允许目录内：{'、'.join(str(root) for root in roots)}；当前 {workdir}"
        )
    return LocalMcpConfig(
        host=args.host,
        port=args.port,
        workdir=workdir,
        timeout=args.timeout,
        max_output=args.max_output,
        auth_token=getattr(args, "auth_token", None),
    )


def create_server(config: LocalMcpConfig) -> McpHTTPServer:
    app = LocalMcpApp(config)
    return McpHTTPServer((config.host, config.port), McpRequestHandler, app)


def main(argv=None) -> int:
    args = parse_args(argv)
    config = build_config(args)
    try:
        server = create_server(config)
    except OSError as exc:
        sys.stderr.write(
            f"无法监听 {config.host}:{config.port}：{exc}。"
            "端口被占用时用 --port 换一个空闲端口。\n"
        )
        return 1
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sys.stderr.write(
        f"{stamp} listening http://{config.host}:{config.port}/mcp "
        f"timeout={config.timeout}s\n"
    )
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

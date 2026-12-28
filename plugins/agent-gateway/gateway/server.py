#!/usr/bin/env python3
"""受限调度网关 HTTP 入口。

只提供固定前缀任务的创建、查询、修改、删除、停用和取消。日志不打印请求体和鉴权头。
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from gateway.app import Gateway, GatewayError
    from gateway.dagu_client import DaguError, RestDaguClient
else:
    from .app import Gateway, GatewayError
    from .dagu_client import DaguError, RestDaguClient

DEFAULT_CONFIG = Path.home() / ".local" / "state" / "cyolo-agent-gateway" / "config.json"


def _read_secret(path):
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise SystemExit(f"密钥文件为空：{path}")
    return text


class GatewayHTTPServer(HTTPServer):
    allow_reuse_address = True

    def __init__(self, address, handler, gateway, token, max_body):
        super().__init__(address, handler)
        self.gateway = gateway
        self.token = token
        self.max_body = max_body


class Handler(BaseHTTPRequestHandler):
    server_version = "cyolo-agent-gateway/1"

    def log_message(self, fmt, *args):
        # 只保留方法、路径和状态码；不记录请求体、查询串或鉴权头。
        sys.stderr.write(
            "%s %s\n" % (self.log_date_time_string(), fmt % args)
        )

    def _send_json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self):
        header = self.headers.get("Authorization", "")
        expected = "Bearer " + self.server.token
        if not hmac.compare_digest(header.encode("utf-8"), expected.encode("utf-8")):
            self.send_response(401)
            self.send_header("WWW-Authenticate", "Bearer")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            raw = json.dumps(
                {"code": "unauthorized", "message": "缺少或错误的 Bearer token"},
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return False
        return True

    def _read_json_body(self):
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            return {}
        try:
            length = int(length_header)
        except ValueError:
            raise GatewayError(400, "bad_request", "Content-Length 不合法") from None
        if length < 0 or length > self.server.max_body:
            raise GatewayError(413, "payload_too_large", "请求体过大")
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise GatewayError(400, "bad_request", "请求体不是合法 JSON") from None

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query, keep_blank_values=True)
        try:
            if method == "GET" and path == "/v1/health":
                self._send_json(200, {"status": "ok"})
                return
            if not self._authorized():
                return
            if method == "GET" and path == "/v1/profiles":
                self._send_json(200, {"profiles": self.server.gateway.list_profiles()})
                return
            if method == "GET" and path == "/v1/tasks":
                self._send_json(200, {"tasks": self.server.gateway.list_tasks()})
                return
            parts = [part for part in path.split("/") if part]
            if len(parts) == 3 and parts[0] == "v1" and parts[1] == "tasks":
                task_id = parts[2]
                if method == "GET":
                    self._send_json(200, self.server.gateway.get_task(task_id))
                    return
                if method == "PATCH":
                    body = self._read_json_body()
                    self._send_json(200, self.server.gateway.update_task(task_id, body))
                    return
                if method == "DELETE":
                    self._send_json(200, self.server.gateway.delete_task(task_id))
                    return
                if method == "POST":
                    self._read_json_body()
                    raise GatewayError(405, "method_not_allowed", "请使用具体的动作接口")
            if len(parts) == 4 and parts[0] == "v1" and parts[1] == "tasks":
                task_id, action = parts[2], parts[3]
                if method == "POST" and action == "disable":
                    self._read_json_body()
                    self._send_json(200, self.server.gateway.disable_task(task_id))
                    return
                if method == "POST" and action == "cancel":
                    self._read_json_body()
                    self._send_json(200, self.server.gateway.cancel_task(task_id))
                    return
                if method == "POST" and action == "run":
                    self._read_json_body()
                    self._send_json(200, self.server.gateway.run_task(task_id))
                    return
                if method == "GET" and action == "prompt":
                    self._send_json(200, self.server.gateway.get_task_prompt(task_id))
                    return
                if method == "GET" and action == "log":
                    run_id_values = query.get("run_id")
                    run_id = run_id_values[0] if run_id_values else None
                    if run_id == "":
                        raise GatewayError(400, "bad_request", "run_id 不合法")
                    self._send_json(200, self.server.gateway.get_task_log(task_id, run_id))
                    return
                if method == "GET" and action == "runs":
                    limit = 20
                    if "limit" in query:
                        try:
                            limit = int(query["limit"][0])
                        except (TypeError, ValueError):
                            raise GatewayError(400, "bad_request", "limit 必须是整数") from None
                    cursor = query.get("cursor", [None])[0]
                    if cursor == "":
                        raise GatewayError(400, "bad_request", "cursor 不合法")
                    self._send_json(
                        200,
                        self.server.gateway.list_task_runs(task_id, limit, cursor),
                    )
                    return
            if method == "POST" and path == "/v1/tasks":
                body = self._read_json_body()
                self._send_json(201, self.server.gateway.create_task(body))
                return
            raise GatewayError(404, "not_found", "接口不存在")
        except GatewayError as exc:
            self._send_json(exc.status, {"code": exc.code, "message": exc.message})
        except DaguError:
            self._send_json(502, {"code": "dagu_error", "message": "Dagu 调用失败"})
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"内部错误：{type(exc).__name__}\n")
            self._send_json(500, {"code": "internal_error", "message": "内部错误"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


def load_config(path):
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    config.setdefault("listen_host", "172.18.0.1")
    config.setdefault("listen_port", 8765)
    config.setdefault("queue", "agent")
    config.setdefault("history_retention_days", 90)
    config.setdefault("prompt_max_bytes", 65536)
    config.setdefault("step_timeout_sec", 1800)
    config.setdefault("dagu_timeout", 10)
    config.setdefault(
        "headless_script",
        str(Path(__file__).resolve().parent.parent / "bin/cyolo-headless-pi.sh"),
    )
    config.setdefault(
        "dagu_env_file",
        str(Path.home() / ".config" / "cyolo" / "env"),
    )
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description="cyolo 受限调度网关")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args(argv)

    config = load_config(args.config)
    token = _read_secret(config["token_file"])
    dagu_key = _read_secret(config["dagu_api_key_file"])
    dagu = RestDaguClient(
        config["dagu_url"],
        dagu_key,
        timeout=float(config["dagu_timeout"]),
    )
    gateway = Gateway(config, dagu)
    max_body = int(config["prompt_max_bytes"]) + 4096
    server = GatewayHTTPServer(
        (config["listen_host"], int(config["listen_port"])),
        Handler,
        gateway,
        token,
        max_body,
    )
    sys.stderr.write(
        "cyolo-agent-gateway 启动：http://%s:%s（Dagu=%s）\n"
        % (config["listen_host"], config["listen_port"], config["dagu_url"])
    )
    server.serve_forever()


if __name__ == "__main__":
    main()

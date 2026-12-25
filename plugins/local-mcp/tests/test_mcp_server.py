import http.client
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN_DIR))

from local_mcp import mcp_server


class ServerHarness:
    def __init__(self, config):
        self.server = mcp_server.create_server(config)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def request(self, method, path, payload=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = None
        request_headers = dict(headers or {})
        if payload is not None:
            if isinstance(payload, (dict, list)):
                body = json.dumps(payload).encode("utf-8")
                request_headers.setdefault("Content-Type", "application/json")
            else:
                body = payload.encode("utf-8")
        connection.request(method, path, body=body, headers=request_headers)
        response = connection.getresponse()
        raw = response.read()
        response_headers = dict(response.getheaders())
        connection.close()
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                parsed = raw.decode("utf-8", "replace")
        return response.status, response_headers, parsed

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class McpServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self.tmp.name) / "repo"
        self.workdir.mkdir()
        self.sessions_dir = Path(self.tmp.name) / "sessions"
        self.sessions_dir.mkdir()
        self.config = mcp_server.LocalMcpConfig(
            host="127.0.0.1",
            port=0,
            workdir=self.workdir,
            timeout=110,
            max_output=1200,
            sessions_dir=self.sessions_dir,
        )
        self.harness = ServerHarness(self.config)
        self.original_headless = mcp_server.HEADLESS_SCRIPT
        self.original_path = os.environ.get("PATH")

    def tearDown(self):
        mcp_server.HEADLESS_SCRIPT = self.original_headless
        if self.original_path is not None:
            os.environ["PATH"] = self.original_path
        self.harness.close()
        self.tmp.cleanup()

    def rpc(self, method, params=None, message_id=1, headers=None):
        payload = {"jsonrpc": "2.0", "id": message_id, "method": method}
        if params is not None:
            payload["params"] = params
        return self.harness.request("POST", "/mcp", payload, headers=headers)

    def write_session(self, session_id, entries, filename=None):
        folder = self.sessions_dir / "--home-jones-projects-demo--"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (filename or f"2026-12-25T00-00-00-000Z_{session_id}.jsonl")
        with path.open("w", encoding="utf-8") as stream:
            for entry in entries:
                stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return path

    def make_fake_headless(self, body):
        script = Path(self.tmp.name) / "fake-headless.sh"
        script.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        mcp_server.HEADLESS_SCRIPT = script
        return script

    def test_initialize_and_cors(self):
        origin = "chrome-extension://abcdefghijklmnop"
        status, headers, body = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
            headers={"Origin": origin},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Mcp-Session-Id") is not None, True)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), origin)
        self.assertIn("Mcp-Session-Id", headers.get("Access-Control-Expose-Headers", ""))
        self.assertIn("Mcp-Protocol-Version", headers.get("Access-Control-Expose-Headers", ""))
        result = body["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "cyolo-local-mcp")
        self.assertIn("tools", result["capabilities"])

        status, headers, body = self.rpc(
            "initialize",
            {"protocolVersion": "2099-01-01", "capabilities": {}},
            headers={"Origin": "http://localhost:3006"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://localhost:3006")
        self.assertEqual(body["result"]["protocolVersion"], mcp_server.DEFAULT_PROTOCOL_VERSION)

    def test_cors_preflight_and_rejected_origin(self):
        status, headers, body = self.harness.request(
            "OPTIONS",
            "/mcp",
            headers={
                "Origin": "chrome-extension://abcdefghijklmnop",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type, mcp-session-id",
            },
        )
        self.assertEqual(status, 204)
        self.assertEqual(
            headers.get("Access-Control-Allow-Origin"),
            "chrome-extension://abcdefghijklmnop",
        )
        allow_headers = headers.get("Access-Control-Allow-Headers", "")
        for name in (
            "Content-Type",
            "Authorization",
            "Accept",
            "Last-Event-ID",
            "Mcp-Session-Id",
            "Mcp-Protocol-Version",
        ):
            self.assertIn(name, allow_headers)

        status, headers, body = self.rpc(
            "ping",
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_ping_returns_fast(self):
        started = time.monotonic()
        status, headers, body = self.rpc("ping")
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body, {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertLess(elapsed, 1)

    def test_notification_returns_202(self):
        status, headers, body = self.harness.request(
            "POST",
            "/mcp",
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertEqual(status, 202)
        self.assertIsNone(body)

    def test_tools_list_and_timeout_in_first_58_chars(self):
        status, headers, body = self.rpc("tools/list")
        self.assertEqual(status, 200)
        tools = body["result"]["tools"]
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["investigate", "implement", "get_diff", "read_session", "list_sessions"],
        )
        for tool in tools:
            description = tool["description"]
            one_liner = description.strip().replace("\n", " ")[:58]
            self.assertIn("110 秒", one_liner, f"{tool['name']} 的紧凑模式摘要必须看到超时")
            self.assertIn("inputSchema", tool)
        by_name = {tool["name"]: tool for tool in tools}
        self.assertEqual(by_name["investigate"]["inputSchema"]["required"], ["query"])
        self.assertEqual(by_name["implement"]["inputSchema"]["required"], ["plan"])
        self.assertEqual(by_name["read_session"]["inputSchema"]["required"], ["session_id"])
        self.assertIn("include_summary", by_name["read_session"]["inputSchema"]["properties"])
        self.assertEqual(
            by_name["read_session"]["inputSchema"]["properties"]["include_summary"]["type"],
            "boolean",
        )
        self.assertEqual(by_name["investigate"]["annotations"]["readOnlyHint"], True)
        self.assertEqual(by_name["implement"]["annotations"]["readOnlyHint"], False)
        self.assertEqual(by_name["read_session"]["annotations"]["readOnlyHint"], True)
        list_schema = by_name["list_sessions"]["inputSchema"]
        self.assertEqual(list_schema["additionalProperties"], False)
        self.assertNotIn("required", list_schema)
        limit_schema = list_schema["properties"]["limit"]
        self.assertEqual(limit_schema["type"], "integer")
        self.assertEqual(limit_schema["default"], 10)
        self.assertEqual(limit_schema["minimum"], 1)
        self.assertEqual(limit_schema["maximum"], 30)
        self.assertEqual(list_schema["properties"]["cwd"]["type"], "string")
        self.assertEqual(
            by_name["list_sessions"]["annotations"],
            {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        )

    def test_invalid_params_return_400_and_minus_32602(self):
        cases = [
            ("tools/call", {"name": "investigate", "arguments": {}}),
            ("tools/call", {"name": "investigate", "arguments": {"query": 123}}),
            ("tools/call", {"name": "investigate", "arguments": {"query": "  "}}),
            ("tools/call", {"name": "investigate", "arguments": {"query": "x", "scope": []}}),
            ("tools/call", {"name": "investigate", "arguments": {"query": "x", "extra": 1}}),
            ("tools/call", {"name": "implement", "arguments": {}}),
            ("tools/call", {"name": "implement", "arguments": {"plan": ""}}),
            ("tools/call", {"name": "implement", "arguments": {"plan": "x", "bad": 1}}),
            ("tools/call", {"name": "get_diff", "arguments": {"target": "/etc/passwd"}}),
            ("tools/call", {"name": "get_diff", "arguments": {"target": 123}}),
            ("tools/call", {"name": "read_session", "arguments": {}}),
            ("tools/call", {"name": "read_session", "arguments": {"session_id": 123}}),
            ("tools/call", {"name": "read_session", "arguments": {"session_id": "../etc/passwd"}}),
            ("tools/call", {"name": "read_session", "arguments": {"session_id": "abc", "include_summary": "yes"}}),
            ("tools/call", {"name": "read_session", "arguments": {"session_id": "abc", "extra": 1}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"limit": 0}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"limit": 31}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"limit": True}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"limit": "10"}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"cwd": 123}}),
            ("tools/call", {"name": "list_sessions", "arguments": {"extra": 1}}),
            ("tools/call", {"name": "unknown", "arguments": {}}),
            ("tools/call", {"arguments": {}}),
            ("tools/call", {"name": "get_diff", "arguments": []}),
        ]
        for method, params in cases:
            status, headers, body = self.rpc(method, params)
            self.assertEqual(status, 400, params)
            self.assertIn("error", body, params)
            self.assertEqual(body["error"]["code"], -32602, params)
            self.assertTrue(
                body["error"]["message"].startswith("Input validation error:"),
                body["error"]["message"],
            )

    def test_tools_call_requires_object_arguments(self):
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "get_diff", "arguments": "not-an-object"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], -32602)

    def test_parse_error_and_unknown_method(self):
        status, headers, body = self.harness.request("POST", "/mcp", "{not-json")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], -32700)

        status, headers, body = self.rpc("resources/list")
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], -32601)

    def test_http_routes(self):
        status, headers, body = self.harness.request("GET", "/mcp")
        self.assertEqual(status, 405)
        status, headers, body = self.harness.request("GET", "/")
        self.assertEqual(status, 405)
        status, headers, body = self.harness.request("POST", "/other", {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(status, 404)
        status, headers, body = self.harness.request("DELETE", "/mcp")
        self.assertEqual(status, 204)

    def test_investigate_calls_headless_and_redacts(self):
        capture = Path(self.tmp.name) / "capture"
        token = "real" + "token1234567890"
        password = "real" + "-password-123"
        self.make_fake_headless(
            f'cat > "{capture}.stdin"\n'
            f'printf \'%s\\n\' "$@" > "{capture}.args"\n'
            "printf '结论：找到原因。\\n'\n"
            "printf 'Authorization: Bear" + "er " + token + "\\n'\n"
            "printf 'password = \"" + password + "\"\\n'\n"
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "investigate", "arguments": {"query": "为什么测试失败?", "scope": "src"}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("结论：找到原因。", text)
        self.assertNotIn(token, text)
        self.assertNotIn(password, text)
        self.assertIn("[已脱敏:header]", text)
        self.assertIn("[已脱敏:secret_assignment]", text)
        self.assertIn("[敏感信息已自动脱敏 2 处]", text)
        self.assertIn("为什么测试失败?", Path(f"{capture}.stdin").read_text(encoding="utf-8"))
        args = Path(f"{capture}.args").read_text(encoding="utf-8")
        self.assertIn("investigate", args)
        self.assertIn("--timeout", args)

    def test_implement_requires_plan_and_uses_implement_mode(self):
        capture = Path(self.tmp.name) / "implement"
        self.make_fake_headless(
            f'cat > "{capture}.stdin"\n'
            f'printf \'%s\\n\' "$@" > "{capture}.args"\n'
            "printf '改动摘要：a.py\\n'\n"
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "implement", "arguments": {"plan": "修改 a.py 并运行测试"}},
        )
        self.assertEqual(status, 200)
        text = body["result"]["content"][0]["text"]
        self.assertIn("改动摘要：a.py", text)
        self.assertIn("implement", Path(f"{capture}.args").read_text(encoding="utf-8"))
        prompt = Path(f"{capture}.stdin").read_text(encoding="utf-8")
        self.assertIn("不要执行 git commit", prompt)
        self.assertIn("修改 a.py 并运行测试", prompt)

    def test_headless_timeout_and_error_are_reported_and_redacted(self):
        self.make_fake_headless(
            "printf '部分输出 token = \"real-secret-value\"\\n'\n"
            "exit 124\n"
        )
        self.config.timeout = 1
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "investigate", "arguments": {"query": "查超时"}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], True)
        text = result["content"][0]["text"]
        self.assertIn("超过约 1 秒上限", text)
        self.assertIn("部分输出", text)
        self.assertNotIn("real-secret-value", text)
        self.assertIn("[已脱敏:secret_assignment]", text)

        self.make_fake_headless("echo '致命错误' >&2\nexit 2\n")
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "investigate", "arguments": {"query": "查失败"}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("退出码 2", result["content"][0]["text"])
        self.assertIn("致命错误", result["content"][0]["text"])

    def test_truncates_long_output(self):
        self.make_fake_headless(
            "python3 -c \"print('A' * 3000 + ' END')\"\n"
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "investigate", "arguments": {"query": "长输出"}},
        )
        text = body["result"]["content"][0]["text"]
        self.assertIn("[...输出过长，已截断...]", text)
        self.assertLessEqual(len(text), self.config.max_output)
        self.assertTrue(text.endswith(" END"))

    def install_fake_git(self, body):
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        git = bin_dir / "git"
        git.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + body, encoding="utf-8")
        git.chmod(git.stat().st_mode | stat.S_IXUSR)
        os.environ["PATH"] = f"{bin_dir}:{self.original_path or ''}"
        return git

    def test_get_diff_status_and_redacted_diff(self):
        secret_value = "real" + "-secret-value"
        diff_line = "+token = \"" + secret_value + "\""
        self.install_fake_git(
            'if [[ " $* " == *" status "* ]]; then\n'
            "  printf '## main\\n M a.py\\n'\n"
            "elif [[ \" $* \" == *\" diff \"* ]]; then\n"
            "  printf 'diff --git a/a.py b/a.py\\n%s\\n' " + "'" + diff_line + "'" + "\n"
            "fi\n"
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "get_diff", "arguments": {}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("## git status", text)
        self.assertIn("M a.py", text)
        self.assertNotIn(secret_value, text)
        self.assertIn("[已脱敏:secret_assignment]", text)

    def test_get_diff_falls_back_when_no_head(self):
        self.install_fake_git(
            'if [[ " $* " == *" status "* ]]; then\n'
            "  printf '## main\\n?? new.py\\n'\n"
            "elif [[ \" $* \" == *\" diff \"* && \" $* \" == *\" HEAD \"* ]]; then\n"
            "  printf 'fatal: ambiguous argument HEAD\\n' >&2\n"
            "  exit 128\n"
            'elif [[ " $* " == *" --cached "* ]]; then\n'
            "  printf 'cached change\\n'\n"
            "else\n"
            "  printf 'unstaged change\\n'\n"
            "fi\n"
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "get_diff", "arguments": {}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("cached change", text)
        self.assertIn("unstaged change", text)

    def test_get_diff_reports_not_git_repo(self):
        self.install_fake_git("printf 'fatal: not a git repository\\n' >&2\nexit 128\n")
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "get_diff", "arguments": {}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("无法读取 git 状态", result["content"][0]["text"])

    def test_read_session_returns_only_controlled_summary(self):
        self.config.max_output = 12000
        session_id = "01a2ac46-7247-70e0-97c8-9cea9884e3fd"
        secret = "real" + "-secret-value-123"
        tool_secret = "real" + "-tool-secret-456"
        entries = [
            {
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2026-12-25T08:17:07.656Z",
                "cwd": "/workspace/demo",
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:08.000Z",
                "message": {"role": "system", "content": "系统提示不返回"},
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:09.000Z",
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "第一个问题：看登录"},
                        {"type": "image", "data": "ignored"},
                    ],
                },
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:10.000Z",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "思考内容不返回"},
                        {"type": "toolCall", "name": "bash", "arguments": {}},
                        {"type": "text", "text": "中间过程不返回"},
                    ],
                },
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:11.000Z",
                "message": {
                    "role": "toolResult",
                    "toolName": "bash",
                    "content": [{"type": "text", "text": tool_secret}],
                },
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:12.000Z",
                "message": {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "第二条呢 " + "api_key = '" + secret + "'",
                        }
                    ],
                },
            },
            {
                "type": "message",
                "timestamp": "2026-12-25T08:17:13.000Z",
                "message": {
                    "role": "assistant",
                    "content": [
                        {
                            "type": "text",
                            "text": "最终结论：" + "token = '" + secret + "'",
                        }
                    ],
                },
            },
        ]
        self.write_session(session_id, entries)
        self.write_session(
            "other-session-id",
            [
                {
                    "type": "session",
                    "version": 3,
                    "id": "other-session-id",
                    "timestamp": "2026-12-25T08:00:00.000Z",
                    "cwd": "/workspace/other",
                },
                {
                    "type": "message",
                    "message": {"role": "user", "content": "别的会话内容"},
                },
            ],
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": session_id}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn(f"会话 ID：{session_id}", text)
        self.assertIn("工作目录：/workspace/demo", text)
        self.assertIn("第一个问题：看登录", text)
        self.assertIn("最终结论：", text)
        self.assertIn("[已脱敏:secret_assignment]", text)
        self.assertNotIn(secret, text)
        self.assertNotIn(tool_secret, text)
        self.assertNotIn("思考内容不返回", text)
        self.assertNotIn("中间过程不返回", text)
        self.assertNotIn("系统提示不返回", text)
        self.assertNotIn("别的会话内容", text)
        self.assertNotIn("## Pi 会话总结", text)

    def test_read_session_limits_recent_messages_and_truncates(self):
        self.config.max_output = 12000
        session_id = "session-limits-123"
        entries = [
            {
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2026-12-25T08:00:00.000Z",
                "cwd": "/workspace/demo",
            }
        ]
        for index in range(1, 26):
            entries.append(
                {
                    "type": "message",
                    "timestamp": f"2026-12-25T08:00:{index:02d}.000Z",
                    "message": {
                        "role": "user",
                        "content": f"用户消息-{index:02d} " + ("A" * 1200),
                    },
                }
            )
        for index in range(1, 8):
            entries.append(
                {
                    "type": "message",
                    "timestamp": f"2026-12-25T08:01:{index:02d}.000Z",
                    "message": {
                        "role": "assistant",
                        "content": f"结论-{index:02d} " + ("B" * 1800),
                    },
                }
            )
        self.write_session(session_id, entries)
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": session_id}},
        )
        text = body["result"]["content"][0]["text"]
        self.assertIn("用户消息：共 25 条，只显示最近 20 条", text)
        self.assertIn("用户消息-25", text)
        self.assertIn("用户消息-06", text)
        self.assertNotIn("用户消息-05", text)
        self.assertNotIn("用户消息-01", text)
        self.assertIn("助手结论：共 7 条，只显示最近 5 条", text)
        self.assertIn("结论-07", text)
        self.assertIn("结论-03", text)
        self.assertNotIn("结论-02", text)
        self.assertNotIn("结论-01", text)
        self.assertIn("[...内容过长，已截断...]", text)

    def test_read_session_optional_pi_summary_uses_whole_session_digest(self):
        self.config.max_output = 12000
        session_id = "summary-session-id"
        secret = "real" + "-secret-value-789"
        capture = Path(self.tmp.name) / "summary-capture"
        self.make_fake_headless(
            f'cat > "{capture}.stdin"\n'
            f'printf \'%s\\n\' "$@" > "{capture}.args"\n'
            "printf 'Pi 总结：目标、决定和下一步。\\n'\n"
        )
        entries = [
            {
                "type": "session",
                "version": 3,
                "id": session_id,
                "timestamp": "2026-12-25T09:00:00.000Z",
                "cwd": "/workspace/demo",
            }
        ]
        for index in range(1, 23):
            content = f"用户消息-{index:02d}"
            if index == 1:
                content += " " + "api_key = '" + secret + "'"
            entries.append(
                {
                    "type": "message",
                    "timestamp": f"2026-12-25T09:00:{index:02d}.000Z",
                    "message": {"role": "user", "content": content},
                }
            )
        entries.append(
            {
                "type": "message",
                "timestamp": "2026-12-25T09:01:00.000Z",
                "message": {"role": "assistant", "content": "会话结论-最终"},
            }
        )
        self.write_session(session_id, entries)
        status, headers, body = self.rpc(
            "tools/call",
            {
                "name": "read_session",
                "arguments": {"session_id": session_id, "include_summary": True},
            },
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("## Pi 会话总结", text)
        self.assertIn("Pi 总结：目标、决定和下一步。", text)
        self.assertIn("## 用户消息", text)
        self.assertLess(text.index("## Pi 会话总结"), text.index("## 用户消息"))
        self.assertIn("用户消息-22", text)
        self.assertNotIn("用户消息-01", text)
        self.assertIn("会话结论-最终", text)

        prompt = Path(f"{capture}.stdin").read_text(encoding="utf-8")
        args = Path(f"{capture}.args").read_text(encoding="utf-8")
        self.assertIn("summarize", args)
        self.assertIn("用户消息-01", prompt)
        self.assertIn("用户消息-22", prompt)
        self.assertIn("会话结论-最终", prompt)
        self.assertNotIn(secret, prompt)
        self.assertIn("[已脱敏:secret_assignment]", prompt)

    def test_read_session_summary_failure_still_returns_messages(self):
        self.config.max_output = 12000
        session_id = "summary-failure-id"
        self.make_fake_headless("echo '模型不可用' >&2\nexit 2\n")
        self.write_session(
            session_id,
            [
                {
                    "type": "session",
                    "version": 3,
                    "id": session_id,
                    "timestamp": "2026-12-25T09:00:00.000Z",
                    "cwd": "/workspace/demo",
                },
                {
                    "type": "message",
                    "message": {"role": "user", "content": "需要保留的用户消息"},
                },
            ],
        )
        status, headers, body = self.rpc(
            "tools/call",
            {
                "name": "read_session",
                "arguments": {"session_id": session_id, "include_summary": True},
            },
        )
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("生成总结失败", text)
        self.assertIn("需要保留的用户消息", text)

    def test_read_session_rejects_mismatched_header_id(self):
        session_id = "requested-session-id"
        self.write_session(
            session_id,
            [
                {
                    "type": "session",
                    "version": 3,
                    "id": "different-session-id",
                    "timestamp": "2026-12-25T09:00:00.000Z",
                    "cwd": "/workspace/demo",
                },
                {
                    "type": "message",
                    "message": {"role": "user", "content": "不应返回"},
                },
            ],
        )
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": session_id}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("不一致", result["content"][0]["text"])

    def test_read_session_not_found_and_missing_dir(self):
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": "missing-session-id"}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("找不到会话", result["content"][0]["text"])

        self.config.sessions_dir = Path(self.tmp.name) / "missing-sessions"
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": "missing-session-id"}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("找不到历史会话目录", result["content"][0]["text"])

    def test_read_session_blocks_symlink_escape(self):
        session_id = "symlink-session-id"
        outside = Path(self.tmp.name) / "outside.jsonl"
        outside.write_text(
            json.dumps(
                {
                    "type": "session",
                    "version": 3,
                    "id": session_id,
                    "cwd": "/tmp/outside",
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        folder = self.sessions_dir / "--home-jones-projects-demo--"
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / f"2026-12-25T00-00-00-000Z_{session_id}.jsonl"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("当前环境不支持 symlink")
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "read_session", "arguments": {"session_id": session_id}},
        )
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("找不到会话", result["content"][0]["text"])

    def test_list_sessions_orders_limits_filters_and_redacts(self):
        self.config.max_output = 12000
        base = 1790000000
        secret = "real" + "-secret-value-xyz"
        old_path = self.write_session(
            "session-old",
            [
                {
                    "type": "session",
                    "id": "session-old",
                    "cwd": "/workspace/cyolo",
                },
                {"type": "message", "message": {"role": "user", "content": "旧会话首句"}},
            ],
        )
        mid_path = self.write_session(
            "session-mid",
            [
                {
                    "type": "session",
                    "id": "session-mid",
                    "cwd": "/workspace/laser",
                },
                {"type": "message", "message": {"role": "user", "content": "中间会话首句"}},
            ],
        )
        new_path = self.write_session(
            "session-new",
            [
                {
                    "type": "session",
                    "id": "session-new",
                    "cwd": "/workspace/cyolo/plugins/local-mcp",
                },
                {
                    "type": "message",
                    "message": {
                        "role": "user",
                        "content": "新会话首句 " + "token = '" + secret + "'",
                    },
                },
            ],
        )
        os.utime(old_path, (base - 300, base - 300))
        os.utime(mid_path, (base - 200, base - 200))
        os.utime(new_path, (base - 100, base - 100))

        status, headers, body = self.rpc(
            "tools/call", {"name": "list_sessions", "arguments": {}}
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("共匹配 3 条", text)
        self.assertLess(text.index("session-new"), text.index("session-mid"))
        self.assertLess(text.index("session-mid"), text.index("session-old"))
        expected_time = datetime.fromtimestamp(
            base - 100, tz=timezone.utc
        ).isoformat(timespec="seconds")
        self.assertIn(expected_time, text)
        self.assertIn("新会话首句", text)
        self.assertNotIn(secret, text)
        self.assertIn("[已脱敏:secret_assignment]", text)

        status, headers, body = self.rpc(
            "tools/call", {"name": "list_sessions", "arguments": {"limit": 1}}
        )
        text = body["result"]["content"][0]["text"]
        self.assertIn("共匹配 3 条", text)
        self.assertIn("session-new", text)
        self.assertNotIn("session-mid", text)
        self.assertNotIn("session-old", text)

        status, headers, body = self.rpc(
            "tools/call",
            {
                "name": "list_sessions",
                "arguments": {"cwd": "/workspace/cyolo"},
            },
        )
        text = body["result"]["content"][0]["text"]
        self.assertIn("共匹配 2 条", text)
        self.assertIn("session-new", text)
        self.assertIn("session-old", text)
        self.assertNotIn("session-mid", text)

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status, headers, body = self.rpc(
                "tools/call",
                {"name": "list_sessions", "arguments": {"cwd": "CYOLO"}},
            )
        text = body["result"]["content"][0]["text"]
        self.assertIn("共匹配 2 条", text)
        self.assertIn("session-new", text)
        self.assertIn("session-old", text)
        self.assertNotIn("session-mid", text)
        logs = [line for line in stderr.getvalue().splitlines() if " audit " in line]
        self.assertTrue(logs)
        self.assertIn("tool=list_sessions", logs[-1])
        self.assertIn("target=CYOLO", logs[-1])

        status, headers, body = self.rpc(
            "tools/call",
            {"name": "list_sessions", "arguments": {"cwd": "LASER"}},
        )
        text = body["result"]["content"][0]["text"]
        self.assertIn("共匹配 1 条", text)
        self.assertIn("session-mid", text)
        self.assertNotIn("session-new", text)

        status, headers, body = self.rpc(
            "tools/call",
            {"name": "list_sessions", "arguments": {"cwd": "不存在的关键词"}},
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        self.assertIn("没有找到", result["content"][0]["text"])

    def test_list_sessions_skips_symlink_outside_sessions_dir(self):
        self.config.max_output = 12000
        inside = self.write_session(
            "inside-list-session",
            [
                {
                    "type": "session",
                    "id": "inside-list-session",
                    "cwd": "/workspace/demo",
                },
                {"type": "message", "message": {"role": "user", "content": "正常会话"}},
            ],
        )
        os.utime(inside, (1000000, 1000000))
        outside = Path(self.tmp.name) / "outside-list.jsonl"
        outside.write_text(
            json.dumps(
                {
                    "type": "session",
                    "id": "outside-list-session",
                    "cwd": "/tmp/outside",
                },
                ensure_ascii=False,
            )
            + "\n"
            + json.dumps(
                {"type": "message", "message": {"role": "user", "content": "目录外会话"}},
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        link = self.sessions_dir / "2026-12-25T00-00-00-000Z_outside-list-session.jsonl"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("当前环境不支持 symlink")
        status, headers, body = self.rpc(
            "tools/call", {"name": "list_sessions", "arguments": {}}
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], False)
        text = result["content"][0]["text"]
        self.assertIn("inside-list-session", text)
        self.assertIn("正常会话", text)
        self.assertNotIn("outside-list-session", text)
        self.assertNotIn("目录外会话", text)

    def test_list_sessions_missing_sessions_dir(self):
        self.config.sessions_dir = Path(self.tmp.name) / "missing-list-sessions"
        status, headers, body = self.rpc(
            "tools/call", {"name": "list_sessions", "arguments": {}}
        )
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["isError"], True)
        self.assertIn("找不到历史会话目录", result["content"][0]["text"])

    def test_finalize_output_keeps_redaction_note_within_limit(self):
        self.config.max_output = 220
        app = mcp_server.LocalMcpApp(self.config)
        secret = "real" + "-secret-value-123"
        text = "A" * 500 + " " + "token = '" + secret + "'"
        output = app.finalize_output(text)
        self.assertLessEqual(len(output), 220)
        self.assertIn("[敏感信息已自动脱敏 1 处]", output)
        self.assertNotIn(secret, output)

    def test_config_validation(self):
        with self.assertRaises(SystemExit):
            mcp_server.build_config(
                mcp_server.parse_args(["--timeout", "116", "--workdir", str(self.workdir)])
            )
        with self.assertRaises(SystemExit):
            mcp_server.build_config(
                mcp_server.parse_args(["--workdir", "/etc"])
            )
        with self.assertRaises(SystemExit):
            mcp_server.build_config(
                mcp_server.parse_args(["--max-output", "10"])
            )

    def test_parse_args_defaults_to_loopback(self):
        args = mcp_server.parse_args([])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertEqual(args.port, 3006)

    def test_auth_token_requires_bearer_except_ping(self):
        config = mcp_server.LocalMcpConfig(
            host="127.0.0.1",
            port=0,
            workdir=self.workdir,
            timeout=110,
            max_output=1200,
            sessions_dir=self.sessions_dir,
            auth_token="unit-test-token-value",
        )
        harness = ServerHarness(config)
        try:
            status, headers, body = harness.request(
                "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["result"], {})

            status, headers, body = harness.request(
                "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
            self.assertEqual(status, 401)
            self.assertNotIn("unit-test-token-value", json.dumps(body))

            status, headers, body = harness.request(
                "POST",
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Authorization": "Bearer wrong-token"},
            )
            self.assertEqual(status, 401)

            status, headers, body = harness.request(
                "POST",
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                headers={"Authorization": "Bearer unit-test-token-value"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(len(body["result"]["tools"]), 5)

            status, headers, body = harness.request(
                "POST",
                "/mcp",
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_diff", "arguments": {}},
                },
            )
            self.assertEqual(status, 401)

            status, headers, body = harness.request(
                "OPTIONS",
                "/mcp",
                headers={
                    "Origin": "chrome-extension://abcdefghijklmnop",
                    "Access-Control-Request-Method": "POST",
                },
            )
            self.assertEqual(status, 204)
            self.assertIn("Authorization", headers.get("Access-Control-Allow-Headers", ""))
        finally:
            harness.close()

    def test_implement_concurrent_call_is_rejected_without_blocking(self):
        marker = Path(self.tmp.name) / "implement-once"
        self.make_fake_headless(
            f'if [ ! -f "{marker}" ]; then\n'
            f'  touch "{marker}"\n'
            "  sleep 1\n"
            "fi\n"
            "cat >/dev/null\n"
            "printf '实现完成\\n'\n"
        )
        first_result = {}

        def run_first():
            first_result["value"] = self.rpc(
                "tools/call",
                {"name": "implement", "arguments": {"plan": "并发测试方案"}},
            )

        worker = threading.Thread(target=run_first)
        worker.start()
        deadline = time.monotonic() + 2
        while not self.harness.server.app._implement_lock.locked():
            if time.monotonic() > deadline:
                self.fail("第一个 implement 没有及时进入执行状态")
            time.sleep(0.01)

        started = time.monotonic()
        status, headers, body = self.rpc(
            "tools/call",
            {"name": "implement", "arguments": {"plan": "第二个并发方案"}},
        )
        elapsed = time.monotonic() - started
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["isError"], True)
        self.assertEqual(
            body["result"]["content"][0]["text"],
            "当前已有 implement 修改任务正在执行，请等待完成后再试。",
        )
        self.assertLess(elapsed, 0.8)

        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(first_result["value"][0], 200)
        self.assertEqual(first_result["value"][2]["result"]["isError"], False)

        status, headers, body = self.rpc(
            "tools/call",
            {"name": "implement", "arguments": {"plan": "锁释放后的方案"}},
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["isError"], False)
        self.assertIn("实现完成", body["result"]["content"][0]["text"])

    def test_tool_call_audit_log_contains_fields_and_hides_prompt(self):
        self.make_fake_headless(
            "cat >/dev/null\n"
            "printf 'password = \"real-password-123\"\\n'\n"
        )
        secret_query = "审计机密查询内容XYZ"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status, headers, body = self.rpc(
                "tools/call",
                {"name": "investigate", "arguments": {"query": secret_query}},
            )
        self.assertEqual(status, 200)
        logs = [line for line in stderr.getvalue().splitlines() if " audit " in line]
        self.assertTrue(logs)
        line = logs[-1]
        self.assertIn("tool=investigate", line)
        self.assertIn("target=-", line)
        self.assertIn("status=ok", line)
        self.assertIn("redacted=1", line)
        self.assertIn("ms=", line)
        self.assertNotIn(secret_query, line)
        self.assertNotIn("real-password-123", line)

        secret_plan = "机密实现方案PLANXYZ"
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            status, headers, body = self.rpc(
                "tools/call",
                {"name": "implement", "arguments": {"plan": secret_plan}},
            )
        self.assertEqual(status, 200)
        logs = [line for line in stderr.getvalue().splitlines() if " audit " in line]
        self.assertTrue(logs)
        line = logs[-1]
        self.assertIn("tool=implement", line)
        self.assertIn("target=-", line)
        self.assertIn("ms=", line)
        self.assertNotIn(secret_plan, line)

    def test_run_process_timeout_kills_process_group(self):
        started = time.monotonic()
        result = mcp_server.run_process(["sleep", "5"], timeout=0.2)
        elapsed = time.monotonic() - started
        self.assertTrue(result.timed_out)
        self.assertLess(elapsed, 3)


if __name__ == "__main__":
    unittest.main()

import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRY = ROOT / "bin" / "cyolo-headless-pi.sh"
TOKEN = "fake-token-for-test"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json
import os
import sys

payload = {
    "argv": sys.argv[1:],
    "has_token": bool(os.environ.get("CYOLO_AGENT_GATEWAY_TOKEN")),
    "token_matches": os.environ.get("CYOLO_AGENT_GATEWAY_TOKEN") == "fake-token-for-test",
    "token_file_env_present": "CYOLO_AGENT_GATEWAY_TOKEN_FILE" in os.environ,
    "stdin": sys.stdin.read(),
}
with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(payload) + "\n")
'''


class HeadlessEntryTest(unittest.TestCase):
    def run_entry(self, args, *, home, project, extra_env=None, stdin_text=""):
        tools = home / "tools"
        tools.mkdir(exist_ok=True)
        docker = tools / "docker"
        docker.write_text(FAKE_DOCKER, encoding="utf-8")
        docker.chmod(0o755)
        log = home / "docker.jsonl"
        env = {
            "PATH": f"{tools}:/usr/bin:/bin",
            "HOME": str(home),
            "FAKE_DOCKER_LOG": str(log),
            "NEWAPI_API_KEY": "dummy-key",
            "QYAPI_MCP_APIKEY": "dummy-qyapi",
            "HTTP_PROXY": "http://127.0.0.1:9",
        }
        env.update(extra_env or {})
        result = subprocess.run(
            [str(ENTRY), *args],
            cwd=project,
            env=env,
            input=stdin_text,
            text=True,
            capture_output=True,
        )
        calls = []
        if log.exists():
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        return result, calls

    def _setup_home(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "home"
        project = home / "projects" / "demo"
        project.mkdir(parents=True)
        token_dir = home / ".local" / "state" / "cyolo-agent-gateway"
        token_dir.mkdir(parents=True)
        token_file = token_dir / "token"
        token_file.write_text(TOKEN, encoding="utf-8")
        token_file.chmod(0o600)
        return home, project

    def test_passes_token_by_env_name_and_stdin_prompt(self):
        home, project = self._setup_home()
        result, calls = self.run_entry(
            ["--workdir", str(project)], home=home, project=project, stdin_text="prompt-body\n"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertTrue(call["has_token"])
        self.assertTrue(call["token_matches"])
        self.assertFalse(call["token_file_env_present"])
        self.assertEqual(call["stdin"], "prompt-body\n")
        argv = call["argv"]
        env_names = [argv[index + 1] for index, arg in enumerate(argv) if arg == "--env"]
        self.assertIn("CYOLO_AGENT_GATEWAY_TOKEN", env_names)
        self.assertIn("NEWAPI_API_KEY", env_names)
        self.assertIn("QYAPI_MCP_APIKEY", env_names)
        self.assertIn("HTTP_PROXY", env_names)
        self.assertEqual(argv[-3:], ["pi", "-p", "--no-session"])
        self.assertFalse(any(TOKEN in arg for arg in argv))

    def test_token_file_override_is_loaded_but_path_not_passed(self):
        home, project = self._setup_home()
        custom = home / "custom-token"
        custom.write_text(TOKEN, encoding="utf-8")
        result, calls = self.run_entry(
            ["--workdir", str(project)],
            home=home,
            project=project,
            extra_env={"CYOLO_AGENT_GATEWAY_TOKEN_FILE": str(custom)},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(calls[0]["token_matches"])
        self.assertFalse(calls[0]["token_file_env_present"])

    def test_task_identity_env_vars_are_passed_by_name(self):
        home, project = self._setup_home()
        identity = {
            "CYOLO_TASK_ID": "abc123def456",
            "CYOLO_TASK_SLUG": "evo-test",
            "CYOLO_TASK_DAG_NAME": "agent-cron-evo-test",
            "CYOLO_TASK_RUN_ID": "run-1",
        }
        result, calls = self.run_entry(
            ["--workdir", str(project)],
            home=home,
            project=project,
            extra_env=identity,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = calls[0]["argv"]
        env_names = [argv[index + 1] for index, arg in enumerate(argv) if arg == "--env"]
        for name in identity:
            self.assertIn(name, env_names)
        self.assertFalse(any("abc123def456" in arg for arg in argv))

    def test_rejects_workdir_outside_allowed_roots(self):
        home, project = self._setup_home()
        result, calls = self.run_entry(["--workdir", "/etc"], home=home, project=project)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不在允许范围", result.stderr)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
WRAPPER = PLUGIN_DIR / "bin" / "cyolo-local-mcp-headless-pi.sh"
EXTENSION = PLUGIN_DIR / "pi" / "readonly-extension.ts"


class HeadlessWrapperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.workdir = self.home / "projects" / "demo"
        self.workdir.mkdir(parents=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.args_log = self.root / "args.txt"
        self.stdin_file = self.root / "stdin.txt"
        fake_docker = self.bin / "docker"
        fake_docker.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'printf \'%s\\n\' "$@" > "$FAKE_DOCKER_ARGS_FILE"\n'
            'cat > "$FAKE_DOCKER_STDIN_FILE"\n',
            encoding="utf-8",
        )
        fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IXUSR)

    def tearDown(self):
        self.tmp.cleanup()

    def run_wrapper(self, args, stdin_text="", extra_env=None):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(self.home),
                "PATH": f"{self.bin}:/usr/bin:/bin",
                "FAKE_DOCKER_ARGS_FILE": str(self.args_log),
                "FAKE_DOCKER_STDIN_FILE": str(self.stdin_file),
                "CYOLO_TEST_SECRET_VALUE": "super-secret-value-123",
            }
        )
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(WRAPPER), *args],
            input=stdin_text,
            text=True,
            capture_output=True,
            env=env,
            check=False,
        )

    def read_args(self):
        return self.args_log.read_text(encoding="utf-8").splitlines()

    def test_investigate_runs_pi_with_readonly_extension(self):
        result = self.run_wrapper(
            ["--workdir", str(self.workdir), "--mode", "investigate", "--timeout", "110"],
            stdin_text="调查问题\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.read_args()
        self.assertEqual(args[0], "exec")
        self.assertIn("-i", args)
        container_index = args.index("pi_yolo_env")
        before_container = args[:container_index]
        self.assertIn("--workdir", before_container)
        self.assertEqual(before_container[before_container.index("--workdir") + 1], str(self.workdir))
        self.assertIn("--env", before_container)
        after_container = args[container_index + 1 :]
        self.assertEqual(
            after_container[:6],
            ["timeout", "--signal=TERM", "--kill-after=2", "110s", "pi", "-p"],
        )
        self.assertIn("--no-session", after_container)
        self.assertIn("--no-mcp", after_container)
        self.assertIn("--no-extensions", after_container)
        self.assertIn("-e", after_container)
        self.assertEqual(after_container[after_container.index("-e") + 1], str(EXTENSION))
        self.assertIn("--tools", after_container)
        self.assertEqual(
            after_container[after_container.index("--tools") + 1],
            "read,grep,find,ls,bash",
        )
        self.assertEqual(self.stdin_file.read_text(encoding="utf-8"), "调查问题\n")
        raw_log = self.args_log.read_text(encoding="utf-8")
        self.assertNotIn("super-secret-value-123", raw_log)
        self.assertIn("CYOLO_TEST_SECRET_VALUE", args)

    def test_implement_uses_default_pi_tools(self):
        result = self.run_wrapper(
            ["--workdir", str(self.workdir), "--mode", "implement", "--timeout", "90"],
            stdin_text="实现方案\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.read_args()
        container_index = args.index("pi_yolo_env")
        after_container = args[container_index + 1 :]
        self.assertEqual(
            after_container[:6],
            ["timeout", "--signal=TERM", "--kill-after=2", "90s", "pi", "-p"],
        )
        self.assertIn("--no-session", after_container)
        self.assertIn("--no-mcp", after_container)
        self.assertNotIn("--no-extensions", after_container)
        self.assertNotIn("--tools", after_container)
        self.assertNotIn(str(EXTENSION), args)

    def test_summarize_runs_pi_without_tools_or_context(self):
        result = self.run_wrapper(
            ["--workdir", str(self.workdir), "--mode", "summarize", "--timeout", "110"],
            stdin_text="历史会话内容\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.read_args()
        container_index = args.index("pi_yolo_env")
        after_container = args[container_index + 1 :]
        self.assertIn("--no-session", after_container)
        self.assertIn("--no-mcp", after_container)
        self.assertIn("--no-extensions", after_container)
        self.assertIn("--no-tools", after_container)
        self.assertIn("--no-skills", after_container)
        self.assertIn("--no-context-files", after_container)
        self.assertNotIn("-e", after_container)
        self.assertEqual(self.stdin_file.read_text(encoding="utf-8"), "历史会话内容\n")

    def test_rejects_workdir_outside_allowed_roots(self):
        result = self.run_wrapper(
            ["--workdir", "/etc", "--mode", "investigate"],
            stdin_text="x",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("workdir 不在允许范围", result.stderr)
        self.assertFalse(self.args_log.exists())

    def test_rejects_missing_workdir_and_bad_mode(self):
        missing = self.run_wrapper(["--mode", "investigate"])
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("必须指定 --workdir", missing.stderr)

        bad_mode = self.run_wrapper(
            ["--workdir", str(self.workdir), "--mode", "edit"],
            stdin_text="x",
        )
        self.assertNotEqual(bad_mode.returncode, 0)
        self.assertIn("--mode 只能是 investigate、implement 或 summarize", bad_mode.stderr)

    def test_rejects_nonexistent_workdir(self):
        result = self.run_wrapper(
            ["--workdir", str(self.home / "projects" / "missing"), "--mode", "investigate"],
            stdin_text="x",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("workdir 不存在", result.stderr)


if __name__ == "__main__":
    unittest.main()

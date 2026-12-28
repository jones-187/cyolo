import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.app import Gateway, GatewayError  # noqa: E402
from gateway.dagu_client import DaguClient, DaguError  # noqa: E402
from gateway.server import GatewayHTTPServer, Handler  # noqa: E402
from gateway.templates import TemplateError, render_pi_task  # noqa: E402


class FakeDagu(DaguClient):
    def __init__(self):
        self.dags = {}
        self.runs = {}
        self.created = []
        self.updated = []
        self.started = []
        self.suspended = []
        self.stopped = []
        self.dequeued = []
        self.deleted_runs = []
        self.deleted_dags = []
        self.latest_runs = {}
        self.step_logs = {}
        self.fail_create = False
        self.fail_start = False

    def create_dag(self, name, spec):
        if self.fail_create:
            raise DaguError("boom", 500, "internal_error")
        if name in self.dags:
            raise DaguError("exists", 409, "already_exists")
        self.dags[name] = spec
        self.created.append(name)

    def ensure_dag(self, name, spec):
        if self.fail_create:
            raise DaguError("boom", 500, "internal_error")
        if name not in self.dags:
            self.dags[name] = spec
            self.created.append(name)
            return "created"
        if self.dags[name] != spec:
            self.dags[name] = spec
            return "updated"
        return "unchanged"

    def update_dag(self, name, spec):
        if name not in self.dags:
            raise DaguError("not found", 404, "not_found")
        self.dags[name] = spec
        self.updated.append(name)

    def get_spec(self, name):
        if name not in self.dags:
            raise DaguError("not found", 404, "not_found")
        return {"spec": self.dags[name]}

    def set_suspend(self, name, suspend):
        if name not in self.dags:
            raise DaguError("not found", 404, "not_found")
        self.suspended.append((name, suspend))

    def start_dag(self, name, dag_run_id, labels=None, singleton=True):
        if self.fail_start:
            raise DaguError("boom", 500, "internal_error")
        if dag_run_id is None:
            dag_run_id = f"manual-run-{len(self.started) + 1}"
        self.started.append((name, dag_run_id, labels, singleton))
        self.runs[(name, dag_run_id)] = {"statusLabel": "queued"}
        return dag_run_id

    def get_run(self, name, run_id):
        if (name, run_id) not in self.runs:
            raise DaguError("run not found", 404, "not_found")
        return self.runs[(name, run_id)]

    def list_runs(self, name, limit=20):
        if name not in self.dags:
            raise DaguError("not found", 404, "not_found")
        return list(self.latest_runs.get(name, []))[:limit]

    def stop_run(self, name, run_id):
        self.stopped.append((name, run_id))
        self.runs[(name, run_id)] = {"statusLabel": "aborted"}

    def dequeue_run(self, name, run_id):
        self.dequeued.append((name, run_id))

    def delete_run(self, name, run_id):
        self.deleted_runs.append((name, run_id))
        self.runs.pop((name, run_id), None)

    def delete_dag(self, name):
        if name not in self.dags:
            raise DaguError("not found", 404, "not_found")
        del self.dags[name]
        self.deleted_dags.append(name)

    def get_step_log(self, name, run_id, step, stream="stdout", tail=200):
        return self.step_logs.get((name, run_id, step, stream), "")


def make_config(root):
    state = root / "state"
    runtime = root / "runtime"
    return {
        "state_dir": str(state),
        "runtime_dir": str(runtime),
        "queue": "agent",
        "history_retention_days": 90,
        "prompt_max_bytes": 1024,
        "step_timeout_sec": 1800,
        "host_workdir": str(root),
        "headless_script": str(ROOT / "bin/cyolo-headless-pi.sh"),
        "dagu_env_file": str(root / "dagu.env"),
        "allowed_cwd_roots": [str(root), "/tmp"],
        "profiles": {
            "pi-default": {"template": "pi-default", "cwd": str(root)},
        },
    }


def _wake_pi_command(spec):
    lines = spec.splitlines()
    start = lines.index("    run: |") + 1
    command = []
    for line in lines[start:]:
        if not line.startswith("      "):
            break
        command.append(line[6:])
    return "\n".join(command)


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        Path(self.config["dagu_env_file"]).write_text("EXAMPLE_KEY='fake'\n", encoding="utf-8")
        self.dagu = FakeDagu()
        self.gateway = Gateway(self.config, self.dagu)

    def tearDown(self):
        self._tmp.cleanup()

    def test_create_task_keeps_prompt_out_of_dag_spec(self):
        prompt = 'run $(touch /tmp/pwned); echo "quoted" ${params.x} \'x\''
        view = self.gateway.create_task({"prompt": prompt})
        task_id = view["id"]
        self.assertEqual(view["state"], "running")
        self.assertEqual(len(self.dagu.created), 1)
        dag_name = self.dagu.created[0]
        self.assertEqual(dag_name, "agent-once")
        spec = self.dagu.dags[dag_name]
        self.assertNotIn(prompt, spec)
        self.assertNotIn("$(touch /tmp/pwned)", spec)
        self.assertNotIn("touch /tmp/pwned", spec)
        self.assertNotIn("params.x", spec)
        self.assertIn("bin/cyolo-headless-pi.sh", spec)
        self.assertIn("--workdir", spec)
        self.assertIn("DAG_RUN_ID", spec)
        self.assertNotIn("NEWAPI_API_KEY", spec)
        self.assertIn("hist_retention_days: 90", spec)
        self.assertIn("queue: agent", spec)
        self.assertIn(f"dotenv: '{self.config['dagu_env_file']}'", spec)
        self.assertEqual(self.dagu.started[0][1], task_id)
        self.assertEqual(self.dagu.started[0][3], False)
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{task_id}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), prompt)
        mode = stat.S_IMODE(prompt_file.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_dag_templates_log_prompt_and_feed_same_text(self):
        prompt_dir = Path(self.config["state_dir"]) / "prompts"
        once = self.gateway.create_task({"prompt": "one prompt"})
        once_spec = self.dagu.dags["agent-once"]
        self.assertIn("===== 提示词 =====", once_spec)
        self.assertIn("===== 输出 =====", once_spec)
        self.assertIn(
            "prompt=$(cat '" + str(prompt_dir) + "'/\"$DAG_RUN_ID\".txt) || exit 1",
            once_spec,
        )
        self.assertIn("printf '%s\\n' \"$prompt\" |", once_spec)
        periodic = self.gateway.create_task(
            {"prompt": "cron prompt", "schedule": "0 9 * * *", "workday_only": False}
        )
        periodic_spec = self.dagu.dags[periodic["dag_name"]]
        self.assertIn("===== 提示词 =====", periodic_spec)
        self.assertIn(
            "prompt=$(cat '" + str(prompt_dir / f"{periodic['id']}.txt") + "') || exit 1",
            periodic_spec,
        )
        self.assertIn("printf '%s\\n' \"$prompt\" |", periodic_spec)
        self.assertNotIn("one prompt", once_spec)
        self.assertNotIn("cron prompt", periodic_spec)

    def test_dag_templates_pass_task_identity_env_names(self):
        periodic = self.gateway.create_task(
            {
                "prompt": "cron prompt",
                "slug": "identity-check",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        periodic_spec = self.dagu.dags[periodic["dag_name"]]
        self.assertIn(f"CYOLO_TASK_ID='{periodic['id']}'", periodic_spec)
        self.assertIn("CYOLO_TASK_SLUG='identity-check'", periodic_spec)
        self.assertIn("CYOLO_TASK_DAG_NAME='agent-cron-identity-check'", periodic_spec)
        self.assertIn('CYOLO_TASK_RUN_ID="$DAG_RUN_ID"', periodic_spec)

        once = self.gateway.create_task({"prompt": "once prompt"})
        once_spec = self.dagu.dags["agent-once"]
        self.assertIn('CYOLO_TASK_ID="$DAG_RUN_ID"', once_spec)
        self.assertIn("CYOLO_TASK_SLUG=''", once_spec)
        self.assertIn("CYOLO_TASK_DAG_NAME='agent-once'", once_spec)
        self.assertIn('CYOLO_TASK_RUN_ID="$DAG_RUN_ID"', once_spec)
        self.assertNotIn(periodic["id"], once_spec)

        no_slug = self.gateway.create_task(
            {"prompt": "no slug prompt", "schedule": "0 9 * * *", "workday_only": False}
        )
        no_slug_spec = self.dagu.dags[no_slug["dag_name"]]
        self.assertIn("CYOLO_TASK_SLUG=''", no_slug_spec)
        self.assertIn(
            f"CYOLO_TASK_DAG_NAME='agent-cron-{no_slug['id']}'", no_slug_spec
        )

    def test_patch_periodic_task_keeps_identity_env_names(self):
        view = self.gateway.create_task(
            {
                "prompt": "cron prompt",
                "slug": "identity-patch",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        self.gateway.update_task(view["id"], {"description": "新描述"})
        spec = self.dagu.dags[view["dag_name"]]
        self.assertIn(f"CYOLO_TASK_ID='{view['id']}'", spec)
        self.assertIn("CYOLO_TASK_SLUG='identity-patch'", spec)
        self.assertIn("CYOLO_TASK_DAG_NAME='agent-cron-identity-patch'", spec)

    def test_rendered_wake_pi_command_logs_prompt_and_pipes_same_text(self):
        fake = self.root / "fake-headless.sh"
        fake.write_text(
            "#!/bin/sh\nprintf 'ARGV:%s\\n' \"$*\"\nprintf 'STDIN:\\n'\ncat\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        self.config["headless_script"] = str(fake)
        prompt = "第一行\n第二行 $(echo bad) `x` \"quoted\""
        view = self.gateway.create_task({"prompt": prompt})
        spec = self.dagu.dags["agent-once"]
        env = dict(os.environ, DAG_RUN_ID=view["id"])
        result = subprocess.run(
            ["sh", "-c", _wake_pi_command(spec)],
            env=env,
            text=True,
            capture_output=True,
            cwd=self.root,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("===== 提示词 =====", result.stdout)
        self.assertIn(prompt, result.stdout)
        self.assertIn("===== 输出 =====", result.stdout)
        self.assertIn("ARGV:--workdir " + str(self.root), result.stdout)
        self.assertIn("STDIN:\n" + prompt + "\n", result.stdout)

    def test_rendered_wake_pi_command_passes_task_identity_env(self):
        fake = self.root / "fake-headless-env.sh"
        fake.write_text(
            "#!/bin/sh\nenv | grep '^CYOLO_TASK_' | sort\ncat >/dev/null\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        self.config["headless_script"] = str(fake)
        periodic = self.gateway.create_task(
            {
                "prompt": "cron prompt",
                "slug": "identity-run",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        env = dict(os.environ, DAG_RUN_ID="run-42")
        periodic_result = subprocess.run(
            ["sh", "-c", _wake_pi_command(self.dagu.dags[periodic["dag_name"]])],
            env=env,
            text=True,
            capture_output=True,
            cwd=self.root,
        )
        self.assertEqual(periodic_result.returncode, 0, periodic_result.stderr)
        for line in (
            f"CYOLO_TASK_ID={periodic['id']}",
            "CYOLO_TASK_SLUG=identity-run",
            "CYOLO_TASK_DAG_NAME=agent-cron-identity-run",
            "CYOLO_TASK_RUN_ID=run-42",
        ):
            self.assertIn(line, periodic_result.stdout)

        once = self.gateway.create_task({"prompt": "once prompt"})
        once_result = subprocess.run(
            ["sh", "-c", _wake_pi_command(self.dagu.dags["agent-once"])],
            env=dict(os.environ, DAG_RUN_ID=once["id"]),
            text=True,
            capture_output=True,
            cwd=self.root,
        )
        self.assertEqual(once_result.returncode, 0, once_result.stderr)
        for line in (
            f"CYOLO_TASK_ID={once['id']}",
            "CYOLO_TASK_SLUG=",
            "CYOLO_TASK_DAG_NAME=agent-once",
            f"CYOLO_TASK_RUN_ID={once['id']}",
        ):
            self.assertIn(line, once_result.stdout)

    def test_create_task_rejects_missing_env_file(self):
        Path(self.config["dagu_env_file"]).unlink()
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({"prompt": "hello"})
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(ctx.exception.code, "env_file_unavailable")
        self.assertEqual(self.dagu.created, [])

    def test_once_tasks_share_fixed_dag_and_keep_separate_runs(self):
        first = self.gateway.create_task({"prompt": "one"})
        second = self.gateway.create_task({"prompt": "two"})
        self.assertEqual(first["dag_name"], "agent-once")
        self.assertEqual(second["dag_name"], "agent-once")
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(self.dagu.created, ["agent-once"])
        self.assertEqual(len(self.dagu.started), 2)
        self.assertTrue(all(entry[0] == "agent-once" for entry in self.dagu.started))
        self.assertTrue(all(entry[3] is False for entry in self.dagu.started))
        for task_id in (first["id"], second["id"]):
            prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{task_id}.txt"
            self.assertTrue(prompt_file.is_file())
        self.dagu.runs[("agent-once", second["run_id"])] = {"statusLabel": "failed"}
        self.assertEqual(self.gateway.get_task(second["id"])["state"], "failed")
        self.assertEqual(self.gateway.get_task(first["id"])["state"], "running")

    def test_once_task_updates_fixed_dag_spec_when_config_changes(self):
        self.gateway.create_task({"prompt": "one"})
        self.config["step_timeout_sec"] = 99
        self.gateway.create_task({"prompt": "two"})
        self.assertEqual(self.dagu.created, ["agent-once"])
        self.assertIn("timeout_sec: 99", self.dagu.dags["agent-once"])

    def test_create_periodic_task_uses_cron_prefix_and_schedule(self):
        schedule = "0 9 * * 1-5"
        view = self.gateway.create_task({"prompt": "daily check", "schedule": schedule, "workday_only": False})
        self.assertEqual(view["kind"], "periodic")
        self.assertEqual(view["schedule"], schedule)
        self.assertEqual(view["state"], "scheduled")
        self.assertIsNone(view["run_id"])
        self.assertIn("run_status", view)
        self.assertIsNone(view["run_status"])
        self.assertEqual(len(self.dagu.created), 1)
        dag_name = self.dagu.created[0]
        self.assertTrue(dag_name.startswith("agent-cron-"))
        self.assertEqual(self.dagu.started, [])
        spec = self.dagu.dags[dag_name]
        self.assertIn('schedule: "0 9 * * 1-5"', spec)
        self.assertIn(f"dotenv: '{self.config['dagu_env_file']}'", spec)
        self.assertNotIn("daily check", spec)
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "daily check")
        self.assertEqual(stat.S_IMODE(prompt_file.stat().st_mode), 0o600)

    def test_create_periodic_task_requires_workday_only_choice(self):
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({"prompt": "cron", "schedule": "0 9 * * *"})
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(ctx.exception.code, "bad_request")
        self.assertIn("workday_only", ctx.exception.message)
        self.assertEqual(self.dagu.created, [])

    def test_workday_only_rejects_non_bool_and_once_tasks(self):
        for bad in ("true", 1, None):
            with self.subTest(workday_only=bad):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.create_task(
                        {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": bad}
                    )
                self.assertEqual(ctx.exception.status, 400)
        for payload in (
            {"prompt": "hi", "workday_only": True},
            {"prompt": "hi", "workday_only": False},
            {
                "prompt": "hi",
                "run_at": "2099-12-24T09:15:00+08:00",
                "workday_only": True,
            },
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.create_task(payload)
                self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(self.dagu.created, [])

    def test_workday_only_true_renders_gate_and_view_exposes_choice(self):
        view = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": True}
        )
        self.assertIs(view["workday_only"], True)
        spec = self.dagu.dags[view["dag_name"]]
        self.assertIn("cyolo-workday-check", spec)
        self.assertIn("跳过本次运行", spec)
        plain = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": False}
        )
        self.assertIs(plain["workday_only"], False)
        self.assertNotIn("cyolo-workday-check", self.dagu.dags[plain["dag_name"]])
        once = self.gateway.create_task({"prompt": "once"})
        self.assertIsNone(once["workday_only"])

    def test_update_workday_only_rewrites_dag_spec(self):
        view = self.gateway.create_task(
            {
                "prompt": "cron",
                "slug": "workday-patch",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        updated = self.gateway.update_task(view["id"], {"workday_only": True})
        self.assertIs(updated["workday_only"], True)
        self.assertIn("cyolo-workday-check", self.dagu.dags[view["dag_name"]])
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task(view["id"], {"workday_only": "yes"})
        self.assertEqual(ctx.exception.status, 400)
        self.dagu.latest_runs[view["dag_name"]] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task(view["id"], {"workday_only": False})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "task_active")

    def _install_fake_headless(self, checker_command):
        bin_dir = self.root / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        marker = self.root / "pi-called.txt"
        headless = bin_dir / "cyolo-headless-pi.sh"
        headless.write_text(
            "#!/bin/sh\nprintf 'called\\n' >> '" + str(marker) + "'\ncat >/dev/null\n",
            encoding="utf-8",
        )
        headless.chmod(0o755)
        checker = bin_dir / "cyolo-workday-check"
        checker.write_text("#!/bin/sh\n" + checker_command + "\n", encoding="utf-8")
        checker.chmod(0o755)
        self.config["headless_script"] = str(headless)
        return marker

    def _run_wake_pi(self, spec, run_id="run-1"):
        return subprocess.run(
            ["sh", "-c", _wake_pi_command(spec)],
            env=dict(os.environ, DAG_RUN_ID=run_id),
            text=True,
            capture_output=True,
            cwd=self.root,
        )

    def test_workday_gate_skips_run_without_invoking_pi(self):
        marker = self._install_fake_headless("echo 'skip 2026-10-01 周四 国庆节'")
        view = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": True}
        )
        result = self._run_wake_pi(self.dagu.dags[view["dag_name"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("跳过本次运行", result.stdout)
        self.assertIn("2026-10-01", result.stdout)
        self.assertFalse(marker.exists())

    def test_workday_gate_runs_pi_on_workday(self):
        marker = self._install_fake_headless("echo 'run 2026-12-25 周五 工作日'")
        view = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": True}
        )
        result = self._run_wake_pi(self.dagu.dags[view["dag_name"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists())
        self.assertIn("工作日检查：run 2026-12-25", result.stdout)
        self.assertIn("===== 提示词 =====", result.stdout)

    def test_workday_gate_runs_pi_when_checker_fails(self):
        marker = self._install_fake_headless("echo 'boom' >&2; exit 1")
        view = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": True}
        )
        result = self._run_wake_pi(self.dagu.dags[view["dag_name"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists())
        self.assertIn("工作日检查：run", result.stdout)
        self.assertIn("boom", result.stderr)

    def test_create_periodic_task_with_name_slug_and_description(self):
        view = self.gateway.create_task(
            {
                "prompt": "检查仓库并汇报",
                "name": "仓库工作日巡检",
                "slug": "repo-weekday-check",
                "description": "工作日 9 点检查仓库提交、测试和文档一致性",
                "schedule": "0 9 * * 1-5",
                "workday_only": False,
            }
        )
        self.assertEqual(view["dag_name"], "agent-cron-repo-weekday-check")
        self.assertLessEqual(len(view["dag_name"]), 40)
        self.assertEqual(view["name"], "仓库工作日巡检")
        self.assertEqual(view["slug"], "repo-weekday-check")
        self.assertEqual(view["description"], "工作日 9 点检查仓库提交、测试和文档一致性")
        spec = self.dagu.dags[view["dag_name"]]
        self.assertIn(
            "description: '仓库工作日巡检：工作日 9 点检查仓库提交、测试和文档一致性'",
            spec,
        )
        self.assertNotIn("检查仓库并汇报", spec)

    def test_rejects_duplicate_periodic_slug(self):
        payload = {
            "prompt": "first",
            "slug": "daily-check",
            "schedule": "0 9 * * *",
            "workday_only": False,
        }
        first = self.gateway.create_task(payload)
        self.assertEqual(first["dag_name"], "agent-cron-daily-check")
        self.gateway.disable_task(first["id"])
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({**payload, "prompt": "second"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "slug_conflict")
        self.assertEqual(len(self.dagu.created), 1)
        prompt_files = sorted(
            path.name
            for path in (Path(self.config["state_dir"]) / "prompts").iterdir()
        )
        self.assertEqual(prompt_files, [f"{first['id']}.txt"])

    def test_create_task_description_escapes_yaml_quote(self):
        view = self.gateway.create_task(
            {
                "prompt": "hi",
                "name": "It's 巡检",
                "slug": "quote-test",
                "description": "A's 描述",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        spec = self.dagu.dags[view["dag_name"]]
        self.assertIn("description: 'It''s 巡检：A''s 描述'", spec)

    def test_create_once_task_keeps_metadata_in_view_only(self):
        view = self.gateway.create_task(
            {
                "prompt": "hi",
                "name": "一次性检查",
                "slug": "once-check",
                "description": "只跑一次",
            }
        )
        self.assertEqual(view["dag_name"], "agent-once")
        self.assertEqual(view["name"], "一次性检查")
        self.assertEqual(view["slug"], "once-check")
        self.assertEqual(view["description"], "只跑一次")
        spec = self.dagu.dags["agent-once"]
        self.assertIn("description: 'cyolo 网关一次性任务'", spec)
        self.assertNotIn("只跑一次", spec)

    def test_rejects_invalid_name_description_and_slug(self):
        bad_payloads = (
            {"name": ""},
            {"name": "x" * 61},
            {"name": "a\nb"},
            {"name": "a@@b"},
            {"description": ""},
            {"description": "x" * 201},
            {"description": "a\rb"},
            {"slug": ""},
            {"slug": "Bad"},
            {"slug": "-bad"},
            {"slug": "bad-"},
            {"slug": "a_b"},
            {"slug": "x" * 21},
            {"slug": None},
        )
        for extra in bad_payloads:
            with self.subTest(extra=extra):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", **extra, "workday_only": False})
                self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(self.dagu.created, [])

    def test_rejects_invalid_schedule_and_unknown_fields(self):
        for bad in (
            "* * * *",
            "@daily",
            "60 * * * *",
            "0 24 * * *",
            "* * 0 * *",
            "* * * 13 *",
            "* * * * 7",
            "* * * * 8",
            "*/0 * * * *",
            "1-2-3 * * * *",
            "a * * * *",
            "",
            None,
        ):
            with self.subTest(schedule=bad):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.create_task({"prompt": "hi", "schedule": bad, "workday_only": False})
                self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({"prompt": "hi", "foo": 1})
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(GatewayError):
            self.gateway.create_task({"prompt": "hi", "profile": "other"})
        with self.assertRaises(GatewayError):
            self.gateway.create_task({"prompt": ""})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({"prompt": "x" * 2000})
        self.assertEqual(ctx.exception.status, 413)

    def test_update_periodic_prompt_keeps_identity_history_and_schedule(self):
        created = self.gateway.create_task(
            {
                "prompt": "旧提示词",
                "name": "巡检",
                "slug": "update-prompt",
                "description": "每天检查一次",
                "schedule": "0 9 * * *",
                "workday_only": False,
            }
        )
        dag_name = created["dag_name"]
        spec_before = self.dagu.dags[dag_name]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"}
        ]
        updated = self.gateway.update_task(created["id"], {"prompt": "新提示词"})
        self.assertEqual(updated["id"], created["id"])
        self.assertEqual(updated["slug"], "update-prompt")
        self.assertEqual(updated["name"], "巡检")
        self.assertEqual(updated["description"], "每天检查一次")
        self.assertEqual(updated["schedule"], "0 9 * * *")
        self.assertEqual(updated["state"], "scheduled")
        self.assertEqual(updated["dag_name"], dag_name)
        self.assertEqual(self.dagu.dags[dag_name], spec_before)
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{created['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "新提示词")
        self.assertEqual(stat.S_IMODE(prompt_file.stat().st_mode), 0o600)
        runs = self.gateway.list_task_runs(created["id"])
        self.assertEqual([run["run_id"] for run in runs["runs"]], ["run-1"])

    def test_update_periodic_metadata_and_schedule_rewrites_dag_spec(self):
        created = self.gateway.create_task(
            {
                "prompt": "原提示词",
                "name": "旧名字",
                "slug": "update-meta",
                "description": "旧描述",
                "schedule": "0 9 * * 1-5",
                "workday_only": False,
            }
        )
        self.dagu.latest_runs[created["dag_name"]] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"}
        ]
        updated = self.gateway.update_task(
            created["id"],
            {
                "name": "新名字",
                "description": "新描述",
                "schedule": "30 8 * * 1-5",
                "workday_only": False,
            },
        )
        self.assertEqual(updated["name"], "新名字")
        self.assertEqual(updated["description"], "新描述")
        self.assertEqual(updated["schedule"], "30 8 * * 1-5")
        self.assertEqual(updated["dag_name"], "agent-cron-update-meta")
        self.assertEqual(updated["id"], created["id"])
        spec = self.dagu.dags[updated["dag_name"]]
        self.assertIn("description: '新名字：新描述'", spec)
        self.assertIn('schedule: "30 8 * * 1-5"', spec)
        self.assertNotIn("旧描述", spec)
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{created['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "原提示词")
        self.assertEqual(self.dagu.updated, [created["dag_name"]])
        runs = self.gateway.list_task_runs(created["id"])
        self.assertEqual([run["run_id"] for run in runs["runs"]], ["run-1"])

    def test_update_disabled_periodic_task_keeps_dagu_suspended(self):
        created = self.gateway.create_task(
            {"prompt": "hi", "slug": "update-disabled", "schedule": "0 9 * * *", "workday_only": False}
        )
        self.gateway.disable_task(created["id"])
        updated = self.gateway.update_task(created["id"], {"description": "新描述"})
        self.assertEqual(updated["state"], "disabled")
        self.assertEqual(updated["description"], "新描述")
        self.assertEqual(self.dagu.suspended[-1], (created["dag_name"], True))

    def test_update_once_task_is_rejected(self):
        view = self.gateway.create_task({"prompt": "hi"})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task(view["id"], {"prompt": "new"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "hi")

    def test_update_task_rejects_bad_fields(self):
        view = self.gateway.create_task(
            {"prompt": "hi", "slug": "update-validate", "schedule": "0 9 * * *", "workday_only": False}
        )
        for payload in ({}, {"foo": 1}, {"profile": "other"}, {"slug": "new-slug"}):
            with self.subTest(payload=payload):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.update_task(view["id"], payload)
                self.assertEqual(ctx.exception.status, 400)
        for extra in (
            {"name": ""},
            {"name": "a\nb"},
            {"name": None},
            {"description": ""},
            {"description": "x" * 201},
            {"schedule": "@daily"},
            {"schedule": None},
            {"prompt": ""},
            {"prompt": 1},
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.update_task(view["id"], extra)
                self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task(view["id"], {"prompt": "x" * 2000})
        self.assertEqual(ctx.exception.status, 413)
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task("no-such-task", {"prompt": "hi"})
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.dagu.updated, [])

    def test_update_task_rejects_spec_change_while_running_but_allows_prompt(self):
        view = self.gateway.create_task(
            {"prompt": "hi", "slug": "update-running", "schedule": "0 9 * * *", "workday_only": False}
        )
        self.dagu.latest_runs[view["dag_name"]] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        for payload in (
            {"schedule": "0 10 * * *"},
            {"name": "新名字"},
            {"description": "新描述"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.update_task(view["id"], payload)
                self.assertEqual(ctx.exception.status, 409)
                self.assertEqual(ctx.exception.code, "task_active")
        updated = self.gateway.update_task(view["id"], {"prompt": "新提示词"})
        self.assertEqual(updated["schedule"], "0 9 * * *")
        self.assertEqual(updated["name"], "周期任务")
        self.assertIsNone(updated["description"])
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "新提示词")
        self.assertEqual(self.dagu.updated, [])

    def test_update_task_without_stored_name_uses_default_name(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        self.gateway.store.tasks[view["id"]].pop("name")
        self.gateway.update_task(view["id"], {"description": "新描述"})
        spec = self.dagu.dags[view["dag_name"]]
        self.assertIn("description: '周期任务：新描述'", spec)

    def test_periodic_task_refreshes_latest_run_status_without_stopping_schedule(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "*/5 * * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"},
            {"dagRunId": "run-0", "statusLabel": "failed"},
        ]
        detail = self.gateway.get_task(view["id"])
        self.assertEqual(detail["state"], "scheduled")
        self.assertEqual(detail["run_id"], "run-1")
        self.assertEqual(detail["run_status"], "succeeded")
        self.dagu.latest_runs[dag_name] = [{"dagRunId": "run-2", "statusLabel": "failed"}]
        failed = self.gateway.get_task(view["id"])
        self.assertEqual(failed["state"], "scheduled")
        self.assertEqual(failed["run_id"], "run-2")
        self.assertEqual(failed["run_status"], "failed")
        self.assertEqual(self.dagu.started, [])

    def test_run_periodic_task_triggers_once_and_keeps_schedule(self):
        view = self.gateway.create_task(
            {"prompt": "hi", "slug": "daily-check", "schedule": "0 9 * * *", "workday_only": False}
        )
        triggered = self.gateway.run_task(view["id"])
        self.assertEqual(triggered["state"], "scheduled")
        self.assertEqual(triggered["dag_name"], "agent-cron-daily-check")
        self.assertEqual(triggered["run_id"], "manual-run-1")
        self.assertEqual(triggered["run_status"], "queued")
        self.assertEqual(
            self.dagu.started,
            [("agent-cron-daily-check", "manual-run-1", None, False)],
        )
        self.assertEqual(self.dagu.suspended, [(triggered["dag_name"], False)])
        self.assertEqual(self.gateway.get_task(view["id"])["schedule"], "0 9 * * *")

    def test_run_once_task_is_rejected(self):
        view = self.gateway.create_task({"prompt": "hi"})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.run_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        self.assertEqual(len(self.dagu.started), 1)

    def test_run_unknown_task_returns_404(self):
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.run_task("no-such-task")
        self.assertEqual(ctx.exception.status, 404)

    def test_recreated_periodic_slug_clears_dagu_suspension(self):
        payload = {"prompt": "hi", "slug": "same-slug", "schedule": "0 9 * * *", "workday_only": False}
        first = self.gateway.create_task(payload)
        self.gateway.delete_task(first["id"])
        second = self.gateway.create_task(payload)
        self.assertEqual(second["dag_name"], first["dag_name"])
        self.assertEqual(self.dagu.suspended[-1], (second["dag_name"], False))

    def test_periodic_disable_suspends_and_keeps_history(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        disabled = self.gateway.disable_task(view["id"])
        self.assertEqual(disabled["state"], "disabled")
        self.assertEqual(self.dagu.suspended, [(view["dag_name"], False), (view["dag_name"], True)])
        again = self.gateway.disable_task(view["id"])
        self.assertEqual(again["state"], "disabled")

    def test_periodic_cancel_stops_latest_run_and_suspends(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        self.dagu.latest_runs[view["dag_name"]] = [
            {"dagRunId": "run-active", "statusLabel": "running"}
        ]
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.dagu.stopped, [(view["dag_name"], "run-active")])
        self.assertEqual(self.dagu.suspended, [(view["dag_name"], False), (view["dag_name"], True)])

    def test_periodic_cancel_queued_latest_run_dequeues(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        self.dagu.latest_runs[view["dag_name"]] = [
            {"dagRunId": "run-queued", "statusLabel": "queued"}
        ]
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.dagu.dequeued, [(view["dag_name"], "run-queued")])
        self.assertEqual(self.dagu.stopped, [])
        self.assertEqual(self.dagu.suspended, [(view["dag_name"], False), (view["dag_name"], True)])

    def test_delete_once_task_deletes_only_its_run_and_keeps_shared_dag(self):
        view = self.gateway.create_task({"prompt": "hi"})
        self.dagu.runs[("agent-once", view["run_id"])] = {"statusLabel": "succeeded"}
        result = self.gateway.delete_task(view["id"])
        self.assertEqual(result, {"id": view["id"], "deleted": True})
        self.assertEqual(self.dagu.deleted_runs, [("agent-once", view["run_id"])])
        self.assertEqual(self.dagu.deleted_dags, [])
        self.assertIn("agent-once", self.dagu.dags)
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertFalse(prompt_file.exists())
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task(view["id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.gateway.list_tasks(), [])

    def test_delete_running_once_task_is_rejected(self):
        view = self.gateway.create_task({"prompt": "hi"})
        self.dagu.runs[("agent-once", view["run_id"])] = {"statusLabel": "running"}
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.delete_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "task_active")
        self.assertEqual(self.dagu.deleted_runs, [])
        self.assertEqual(self.dagu.deleted_dags, [])
        self.assertIsNotNone(self.gateway.get_task(view["id"]))

    def test_delete_periodic_task_deletes_runs_and_dag(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"},
            {"dagRunId": "run-2", "statusLabel": "failed"},
        ]
        result = self.gateway.delete_task(view["id"])
        self.assertEqual(result, {"id": view["id"], "deleted": True})
        self.assertEqual(self.dagu.suspended, [(dag_name, False), (dag_name, True)])
        self.assertEqual(
            self.dagu.deleted_runs,
            [(dag_name, "run-1"), (dag_name, "run-2")],
        )
        self.assertEqual(self.dagu.deleted_dags, [dag_name])
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertFalse(prompt_file.exists())
        self.assertEqual(self.gateway.list_tasks(), [])

    def test_delete_periodic_task_with_active_run_is_rejected(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-active", "statusLabel": "running"}
        ]
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.delete_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "task_active")
        self.assertEqual(self.dagu.deleted_runs, [])
        self.assertEqual(self.dagu.deleted_dags, [])
        self.assertIsNotNone(self.gateway.get_task(view["id"]))

    def test_delete_legacy_once_task_deletes_run_and_own_dag(self):
        task_id = "legacydelete"
        dag_name = f"agent-once-{task_id}"
        run_id = f"{task_id}-r1"
        self.gateway.store.tasks[task_id] = {
            "id": task_id,
            "dag_name": dag_name,
            "profile": "pi-default",
            "state": "running",
            "run_id": run_id,
            "created_at": "2026-12-21T00:00:00+00:00",
            "updated_at": "2026-12-21T00:00:00+00:00",
        }
        self.dagu.dags[dag_name] = "spec"
        self.dagu.runs[(dag_name, run_id)] = {"statusLabel": "succeeded"}
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{task_id}.txt"
        prompt_file.write_text("legacy", encoding="utf-8")
        result = self.gateway.delete_task(task_id)
        self.assertEqual(result, {"id": task_id, "deleted": True})
        self.assertEqual(self.dagu.deleted_runs, [(dag_name, run_id)])
        self.assertEqual(self.dagu.deleted_dags, [dag_name])
        self.assertFalse(prompt_file.exists())
        self.assertNotIn(task_id, self.gateway.store.tasks)

    def test_delete_unknown_task_returns_404(self):
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.delete_task("missing123")
        self.assertEqual(ctx.exception.status, 404)

    def test_list_task_runs_for_periodic_task_returns_history(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {
                "dagRunId": "run-2",
                "statusLabel": "failed",
                "startedAt": "2026-12-21T09:00:00+08:00",
                "finishedAt": "2026-12-21T09:01:00+08:00",
            },
            {
                "dagRunId": "run-1",
                "statusLabel": "succeeded",
                "startedAt": "2026-12-20T09:00:00+08:00",
                "finishedAt": "2026-12-20T09:01:00+08:00",
            },
        ]
        result = self.gateway.list_task_runs(view["id"], limit=10)
        self.assertEqual(result["task_id"], view["id"])
        self.assertEqual(result["kind"], "periodic")
        self.assertEqual([run["run_id"] for run in result["runs"]], ["run-2", "run-1"])
        self.assertEqual(result["runs"][0]["run_status"], "failed")
        self.assertEqual(result["runs"][1]["started_at"], "2026-12-20T09:00:00+08:00")
        limited = self.gateway.list_task_runs(view["id"], limit=1)
        self.assertEqual(len(limited["runs"]), 1)

    def test_list_task_runs_for_once_task_returns_only_own_run(self):
        first = self.gateway.create_task({"prompt": "one"})
        second = self.gateway.create_task({"prompt": "two"})
        self.dagu.runs[("agent-once", first["run_id"])] = {
            "statusLabel": "succeeded",
            "startedAt": "2026-12-21T09:00:00+08:00",
        }
        self.dagu.runs[("agent-once", second["run_id"])] = {
            "statusLabel": "running",
            "startedAt": "2026-12-21T09:01:00+08:00",
        }
        result = self.gateway.list_task_runs(first["id"])
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(result["runs"][0]["run_id"], first["run_id"])
        self.assertEqual(result["runs"][0]["run_status"], "succeeded")

    def test_get_task_log_can_select_historical_periodic_run(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-latest", "statusLabel": "failed"},
            {"dagRunId": "run-old", "statusLabel": "succeeded"},
        ]
        self.dagu.runs[(dag_name, "run-old")] = {"statusLabel": "succeeded"}
        self.dagu.step_logs[(dag_name, "run-old", "wake_pi", "stdout")] = "old ok\n"
        self.dagu.step_logs[(dag_name, "run-old", "wake_pi", "stderr")] = ""
        log = self.gateway.get_task_log(view["id"], run_id="run-old")
        self.assertEqual(log["run_id"], "run-old")
        self.assertEqual(log["run_status"], "succeeded")
        self.assertEqual(log["stdout"], "old ok\n")

    def test_get_task_log_rejects_unknown_or_foreign_run_id(self):
        periodic = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task_log(periodic["id"], run_id="missing-run")
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "run_not_found")
        first = self.gateway.create_task({"prompt": "one"})
        second = self.gateway.create_task({"prompt": "two"})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task_log(first["id"], run_id=second["run_id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "run_not_found")

    def test_list_task_runs_rejects_bad_limit(self):
        view = self.gateway.create_task({"prompt": "hi"})
        for bad in (0, 101, "x"):
            with self.subTest(limit=bad):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.list_task_runs(view["id"], limit=bad)
                self.assertEqual(ctx.exception.status, 400)

    def test_get_task_log_returns_latest_run_outputs(self):
        view = self.gateway.create_task({"prompt": "hi"})
        dag_name = view["dag_name"]
        run_id = view["run_id"]
        self.dagu.runs[(dag_name, run_id)] = {"statusLabel": "failed"}
        self.dagu.step_logs[(dag_name, run_id, "wake_pi", "stdout")] = "out line\n"
        self.dagu.step_logs[(dag_name, run_id, "wake_pi", "stderr")] = "boom line\n"
        log = self.gateway.get_task_log(view["id"])
        self.assertEqual(log["task_id"], view["id"])
        self.assertEqual(log["run_id"], run_id)
        self.assertEqual(log["run_status"], "failed")
        self.assertEqual(log["stdout"], "out line\n")
        self.assertEqual(log["stderr"], "boom line\n")
        self.assertFalse(log["truncated"]["stdout"])
        self.assertFalse(log["truncated"]["stderr"])

    def test_get_task_log_for_periodic_uses_latest_run(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-latest", "statusLabel": "failed"}
        ]
        self.dagu.step_logs[(dag_name, "run-latest", "wake_pi", "stderr")] = "periodic fail\n"
        log = self.gateway.get_task_log(view["id"])
        self.assertEqual(log["run_id"], "run-latest")
        self.assertEqual(log["run_status"], "failed")
        self.assertEqual(log["stderr"], "periodic fail\n")

    def test_get_task_prompt_returns_stored_text_without_running(self):
        view = self.gateway.create_task(
            {"prompt": "原始需求\n包含中文", "slug": "prompt-read", "schedule": "0 9 * * *", "workday_only": False}
        )
        payload = self.gateway.get_task_prompt(view["id"])
        self.assertEqual(payload, {"task_id": view["id"], "prompt": "原始需求\n包含中文"})
        self.gateway.update_task(view["id"], {"prompt": "更新后的需求"})
        self.assertEqual(
            self.gateway.get_task_prompt(view["id"])["prompt"],
            "更新后的需求",
        )

    def test_get_task_prompt_rejects_unknown_task_and_missing_file(self):
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task_prompt("missing00000")
        self.assertEqual(ctx.exception.status, 404)
        view = self.gateway.create_task(
            {"prompt": "temp", "slug": "prompt-missing", "schedule": "0 9 * * *", "workday_only": False}
        )
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        prompt_file.unlink()
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task_prompt(view["id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "prompt_missing")

    def test_get_task_log_without_run_returns_404(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task_log(view["id"])
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(ctx.exception.code, "no_run")

    def test_legacy_task_without_kind_is_treated_as_once(self):
        task_id = "legacy123"
        dag_name = f"agent-once-{task_id}"
        self.gateway.store.tasks[task_id] = {
            "id": task_id,
            "dag_name": dag_name,
            "profile": "pi-default",
            "state": "running",
            "run_id": f"{task_id}-r1",
            "created_at": "2026-12-21T00:00:00+00:00",
            "updated_at": "2026-12-21T00:00:00+00:00",
        }
        self.dagu.runs[(dag_name, f"{task_id}-r1")] = {"statusLabel": "succeeded"}
        view = self.gateway.get_task(task_id)
        self.assertEqual(view["kind"], "once")
        self.assertIsNone(view["schedule"])
        self.assertEqual(view["state"], "succeeded")
        self.assertEqual(view["name"], "一次性任务")
        self.assertIsNone(view["slug"])
        self.assertIsNone(view["description"])

    def test_create_failure_is_marked_failed(self):
        self.dagu.fail_create = True
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task({"prompt": "hi"})
        self.assertEqual(ctx.exception.status, 502)
        tasks = self.gateway.list_tasks()
        self.assertEqual(tasks[0]["state"], "failed")
        self.assertEqual(self.dagu.started, [])

    def test_disable_is_idempotent_and_keeps_state(self):
        view = self.gateway.create_task({"prompt": "hi", "schedule": "0 9 * * *", "workday_only": False})
        task_id = view["id"]
        disabled = self.gateway.disable_task(task_id)
        self.assertEqual(disabled["state"], "disabled")
        self.assertEqual(self.dagu.suspended, [(view["dag_name"], False), (view["dag_name"], True)])
        again = self.gateway.disable_task(task_id)
        self.assertEqual(again["state"], "disabled")
        self.dagu.runs[(view["dag_name"], "run-1")] = {"statusLabel": "succeeded"}
        self.dagu.latest_runs[view["dag_name"]] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"}
        ]
        refreshed = self.gateway.get_task(task_id)
        self.assertEqual(refreshed["state"], "disabled")

    def test_disable_once_is_rejected(self):
        view = self.gateway.create_task({"prompt": "hi"})
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.disable_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        self.assertEqual(self.dagu.suspended, [])

    def test_cancel_queued_dequeues_and_suspends(self):
        view = self.gateway.create_task({"prompt": "hi"})
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.dagu.dequeued, [(view["dag_name"], view["run_id"])])
        self.assertEqual(self.dagu.stopped, [])
        self.assertEqual(self.dagu.suspended, [])

    def test_cancel_running_stops(self):
        view = self.gateway.create_task({"prompt": "hi"})
        self.dagu.runs[(view["dag_name"], view["run_id"])] = {"statusLabel": "running"}
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.dagu.stopped, [(view["dag_name"], view["run_id"])])
        self.assertEqual(self.dagu.suspended, [])

    def test_failed_run_maps_to_failed_without_retry(self):
        view = self.gateway.create_task({"prompt": "hi"})
        self.dagu.runs[(view["dag_name"], view["run_id"])] = {"statusLabel": "failed"}
        detail = self.gateway.get_task(view["id"])
        self.assertEqual(detail["state"], "failed")
        self.assertEqual(len(self.dagu.started), 1)

    def test_only_agent_prefix_is_operated(self):
        view = self.gateway.create_task({"prompt": "hi"})
        self.gateway.store.tasks[view["id"]]["dag_name"] = "other-task"
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.get_task(view["id"])
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(self.gateway.list_tasks(), [])

    def test_list_filter_by_state(self):
        self.gateway.create_task({"prompt": "one"})
        second = self.gateway.create_task({"prompt": "two", "schedule": "0 9 * * *", "workday_only": False})
        self.gateway.disable_task(second["id"])
        self.assertEqual(len(self.gateway.list_tasks()), 2)
        self.assertEqual(len(self.gateway.list_tasks("disabled")), 1)

    def test_list_profiles_returns_only_name_template_and_cwd(self):
        self.config["profiles"]["alpha"] = {
            "template": "pi-default",
            "cwd": str(self.root / "alpha"),
        }
        self.config["token_file"] = "/secret/token"
        profiles = self.gateway.list_profiles()
        self.assertEqual([item["name"] for item in profiles], ["alpha", "pi-default"])
        self.assertEqual(
            profiles,
            [
                {
                    "name": "alpha",
                    "template": "pi-default",
                    "cwd": str(self.root / "alpha"),
                },
                {
                    "name": "pi-default",
                    "template": "pi-default",
                    "cwd": str(self.root),
                },
            ],
        )


    def test_create_delayed_once_task_uses_own_dag_and_at_schedule(self):
        run_at = "2099-12-24T09:15:00+08:00"
        view = self.gateway.create_task(
            {
                "prompt": "明天再检查一次",
                "run_at": run_at,
                "name": "延时检查",
                "slug": "delayed-check",
                "description": "只跑一次",
            }
        )
        task_id = view["id"]
        dag_name = f"agent-once-{task_id}"
        self.assertEqual(view["kind"], "once")
        self.assertIsNone(view["schedule"])
        self.assertEqual(view["run_at"], run_at)
        self.assertEqual(view["state"], "scheduled")
        self.assertEqual(view["dag_name"], dag_name)
        self.assertEqual(view["name"], "延时检查")
        self.assertEqual(view["slug"], "delayed-check")
        self.assertEqual(view["description"], "只跑一次")
        self.assertIsNone(view["run_id"])
        self.assertIsNone(view["run_status"])
        self.assertEqual(self.dagu.created, [dag_name])
        self.assertEqual(self.dagu.started, [])
        self.assertEqual(self.dagu.suspended, [(dag_name, False)])
        spec = self.dagu.dags[dag_name]
        self.assertIn(f"schedule:\n  - at: '{run_at}'", spec)
        self.assertIn("description: '延时检查：只跑一次'", spec)
        self.assertNotIn("明天再检查一次", spec)
        prompt_path = Path(self.config["state_dir"]) / "prompts" / f"{task_id}.txt"
        self.assertIn(f"prompt=$(cat '{prompt_path}') || exit 1", spec)
        self.assertIn(f"CYOLO_TASK_ID='{task_id}'", spec)
        self.assertIn("CYOLO_TASK_SLUG='delayed-check'", spec)
        self.assertIn(f"CYOLO_TASK_DAG_NAME='{dag_name}'", spec)
        self.assertIn('CYOLO_TASK_RUN_ID="$DAG_RUN_ID"', spec)
        self.assertEqual(prompt_path.read_text(encoding="utf-8"), "明天再检查一次")
        self.assertEqual(stat.S_IMODE(prompt_path.stat().st_mode), 0o600)

    def test_rejects_bad_run_at_and_conflict_with_schedule(self):
        bad_values = (
            None,
            "",
            123,
            "2099-01-01T09:00:00",
            "2099-01-01T09:00:30+08:00",
            "2000-01-01T00:00:00+08:00",
            "2099-02-30T09:00:00+08:00",
            "2099-01-01 09:00:00+08:00",
            "2099-12-24T09:15:00+0800",
        )
        for bad in bad_values:
            with self.subTest(run_at=bad):
                with self.assertRaises(GatewayError) as ctx:
                    self.gateway.create_task({"prompt": "hi", "run_at": bad})
                self.assertEqual(ctx.exception.status, 400)
                self.assertEqual(ctx.exception.code, "bad_request")
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.create_task(
                {
                    "prompt": "hi",
                    "schedule": "0 9 * * *",
                    "workday_only": False,
                    "run_at": "2099-12-24T09:15:00+08:00",
                }
            )
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(self.dagu.created, [])

    def test_delayed_once_refreshes_run_after_schedule_fires(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        initial = self.gateway.get_task(view["id"])
        self.assertEqual(initial["state"], "scheduled")
        self.assertIsNone(initial["run_id"])
        self.assertIsNone(initial["run_status"])
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "running"}
        running = self.gateway.get_task(view["id"])
        self.assertEqual(running["state"], "running")
        self.assertEqual(running["run_id"], "run-1")
        self.assertEqual(running["run_status"], "running")
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "succeeded"}
        done = self.gateway.get_task(view["id"])
        self.assertEqual(done["state"], "succeeded")
        self.assertEqual(done["run_status"], "succeeded")
        self.assertEqual(self.dagu.started, [])

    def test_dag_templates_include_agent_task_and_kind_labels(self):
        once = self.gateway.create_task({"prompt": "once prompt"})
        once_spec = self.dagu.dags["agent-once"]
        self.assertIn("labels: ['agent-task', 'agent-once']", once_spec)
        self.assertNotIn(f"task={once['id']}", once_spec)

        periodic = self.gateway.create_task(
            {"prompt": "cron prompt", "schedule": "0 9 * * *", "workday_only": False}
        )
        periodic_spec = self.dagu.dags[periodic["dag_name"]]
        self.assertIn("labels: ['agent-task', 'agent-periodic']", periodic_spec)
        self.assertNotIn(f"task={periodic['id']}", periodic_spec)

        delayed = self.gateway.create_task(
            {"prompt": "delayed prompt", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        delayed_spec = self.dagu.dags[delayed["dag_name"]]
        self.assertIn("labels: ['agent-task', 'agent-once']", delayed_spec)
        self.assertNotIn(f"task={delayed['id']}", delayed_spec)

    def test_delayed_once_clears_schedule_after_terminal_run(self):
        view = self.gateway.create_task(
            {
                "prompt": "delayed",
                "run_at": "2099-12-24T09:15:00+08:00",
                "name": "延时清理",
                "description": "跑完去掉调度",
            }
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "running"}
        self.assertEqual(self.gateway.get_task(view["id"])["state"], "running")
        self.assertIn("schedule:", self.dagu.dags[dag_name])
        self.assertEqual(self.dagu.updated, [])

        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "succeeded"}
        done = self.gateway.get_task(view["id"])
        self.assertEqual(done["state"], "succeeded")
        self.assertEqual(self.dagu.updated, [dag_name])
        spec = self.dagu.dags[dag_name]
        self.assertNotIn("schedule:", spec)
        self.assertNotIn("2099-12-24T09:15:00+08:00", spec)
        self.assertIn("description: '延时清理：跑完去掉调度'", spec)
        self.assertIn("labels: ['agent-task', 'agent-once']", spec)

        self.gateway.get_task(view["id"])
        self.assertEqual(self.dagu.updated, [dag_name])

    def test_delayed_once_clears_schedule_after_failed_run(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "failed"}
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "failed"}
        self.assertEqual(self.gateway.get_task(view["id"])["state"], "failed")
        self.assertNotIn("schedule:", self.dagu.dags[dag_name])

    def test_sync_dags_keeps_workday_gate(self):
        from gateway.sync_dags import sync_all

        view = self.gateway.create_task(
            {
                "prompt": "cron",
                "slug": "workday-sync",
                "schedule": "0 9 * * *",
                "workday_only": True,
            }
        )
        self.dagu.dags[view["dag_name"]] = "name: old-dag\n"
        results = dict(sync_all(self.gateway, self.dagu))
        self.assertEqual(results[view["dag_name"]], "updated")
        self.assertIn("cyolo-workday-check", self.dagu.dags[view["dag_name"]])

    def test_sync_dags_relabels_old_specs_and_skips_missing(self):
        from gateway.sync_dags import sync_all

        periodic = self.gateway.create_task(
            {"prompt": "cron", "schedule": "0 9 * * *", "workday_only": False}
        )
        delayed = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = periodic["dag_name"]
        self.dagu.dags[dag_name] = "name: old-dag\nlabels: ['kind=periodic', 'task=old']\n"
        self.gateway.store.tasks[delayed["id"]]["state"] = "succeeded"
        self.gateway.store.tasks[delayed["id"]]["schedule_cleared"] = False

        self.gateway.create_task({"prompt": "shared once"})
        legacy = self.gateway.create_task({"prompt": "legacy"})
        self.gateway.store.tasks[legacy["id"]]["dag_name"] = "agent-once-missing"

        results = dict(sync_all(self.gateway, self.dagu))
        self.assertEqual(results[dag_name], "updated")
        self.assertIn(
            "labels: ['agent-task', 'agent-periodic']",
            self.dagu.dags[dag_name],
        )
        self.assertEqual(results[delayed["dag_name"]], "updated")
        delayed_spec = self.dagu.dags[delayed["dag_name"]]
        self.assertIn("labels: ['agent-task', 'agent-once']", delayed_spec)
        self.assertNotIn("schedule:", delayed_spec)
        self.assertTrue(self.gateway.store.tasks[delayed["id"]]["schedule_cleared"])
        self.assertEqual(results["agent-once"], "updated")
        self.assertEqual(results["agent-once-missing"], "missing")

        again = dict(sync_all(self.gateway, self.dagu))
        self.assertEqual(again[dag_name], "unchanged")
        self.assertEqual(again[delayed["dag_name"]], "unchanged")

        self.dagu.dags[dag_name] = "name: old-dag\n"
        dry = dict(sync_all(self.gateway, self.dagu, dry_run=True))
        self.assertEqual(dry[dag_name], "would_update")
        self.assertEqual(self.dagu.dags[dag_name], "name: old-dag\n")

    def test_delayed_once_clears_schedule_after_past_run_at(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.gateway.store.tasks[view["id"]]["run_at"] = "2020-01-01T09:15:00+08:00"
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"}
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "succeeded"}
        detail = self.gateway.get_task(view["id"])
        self.assertEqual(detail["state"], "succeeded")
        self.assertNotIn("dagu_error", detail)
        self.assertNotIn("schedule:", self.dagu.dags[dag_name])

    def test_delayed_once_keeps_schedule_when_clearing_fails(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "succeeded"}
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "succeeded"}

        def fail_update(name, spec):
            raise DaguError("boom", 500, "internal_error")

        self.dagu.update_dag = fail_update
        detail = self.gateway.get_task(view["id"])
        self.assertEqual(detail["state"], "succeeded")
        self.assertEqual(detail["run_status"], "succeeded")
        self.assertIn("dagu_error", detail)
        self.assertNotIn("schedule_cleared", self.gateway.store.tasks[view["id"]])
        self.assertIn("schedule:", self.dagu.dags[dag_name])

    def test_delayed_once_cancel_before_fire_deletes_dag_and_keeps_cancelled(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.dagu.deleted_dags, [dag_name])
        self.assertEqual(self.dagu.stopped, [])
        self.assertEqual(self.dagu.dequeued, [])
        self.assertIn((dag_name, True), self.dagu.suspended)
        detail = self.gateway.get_task(view["id"])
        self.assertEqual(detail["state"], "cancelled")
        self.assertNotIn("dagu_error", detail)
        self.assertEqual(self.gateway.list_task_runs(view["id"])["runs"], [])
        self.assertEqual(self.gateway.cancel_task(view["id"])["state"], "cancelled")
        self.assertEqual(self.dagu.deleted_dags, [dag_name])
        result = self.gateway.delete_task(view["id"])
        self.assertEqual(result, {"id": view["id"], "deleted": True})
        self.assertNotIn(view["id"], self.gateway.store.tasks)

    def test_delayed_once_cancel_stops_active_run(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        cancelled = self.gateway.cancel_task(view["id"])
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(cancelled["run_id"], "run-1")
        self.assertEqual(self.dagu.stopped, [(dag_name, "run-1")])
        self.assertEqual(self.dagu.deleted_dags, [])
        self.assertIn((dag_name, True), self.dagu.suspended)

    def test_delayed_once_runs_logs_and_delete_flow(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {
                "dagRunId": "run-1",
                "statusLabel": "succeeded",
                "startedAt": "2099-12-24T09:15:00+08:00",
            }
        ]
        self.dagu.runs[(dag_name, "run-1")] = {"statusLabel": "succeeded"}
        self.dagu.step_logs[(dag_name, "run-1", "wake_pi", "stdout")] = "delayed ok\n"
        self.dagu.step_logs[(dag_name, "run-1", "wake_pi", "stderr")] = ""
        runs = self.gateway.list_task_runs(view["id"])
        self.assertEqual(runs["kind"], "once")
        self.assertEqual([run["run_id"] for run in runs["runs"]], ["run-1"])
        log = self.gateway.get_task_log(view["id"], run_id="run-1")
        self.assertEqual(log["run_id"], "run-1")
        self.assertEqual(log["run_status"], "succeeded")
        self.assertEqual(log["stdout"], "delayed ok\n")
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.update_task(view["id"], {"prompt": "new"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.run_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.disable_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "not_supported")
        result = self.gateway.delete_task(view["id"])
        self.assertEqual(result, {"id": view["id"], "deleted": True})
        self.assertEqual(self.dagu.deleted_runs, [(dag_name, "run-1")])
        self.assertEqual(self.dagu.deleted_dags, [dag_name])
        self.assertNotIn(view["id"], self.gateway.store.tasks)

    def test_delete_delayed_once_task_rejects_active_run(self):
        view = self.gateway.create_task(
            {"prompt": "delayed", "run_at": "2099-12-24T09:15:00+08:00"}
        )
        dag_name = view["dag_name"]
        self.dagu.latest_runs[dag_name] = [
            {"dagRunId": "run-1", "statusLabel": "running"}
        ]
        with self.assertRaises(GatewayError) as ctx:
            self.gateway.delete_task(view["id"])
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(ctx.exception.code, "task_active")
        self.assertEqual(self.dagu.deleted_runs, [])
        self.assertEqual(self.dagu.deleted_dags, [])
        self.assertIsNotNone(self.gateway.get_task(view["id"]))

    def test_render_delayed_once_rejects_bad_dag_name_and_conflicts(self):
        common = {
            "task_id": "abc",
            "state_dir": self.config["state_dir"],
            "profile_cfg": self.config["profiles"]["pi-default"],
            "settings": self.config,
            "run_at": "2099-12-24T09:15:00+08:00",
        }
        for dag_name in ("agent-once", "agent-cron-abc", "other-abc"):
            with self.subTest(dag_name=dag_name):
                with self.assertRaises(TemplateError):
                    render_pi_task("pi-default", dag_name=dag_name, **common)
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                dag_name="agent-once-abc",
                schedule="0 9 * * *",
                task_id="abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                run_at="2099-12-24T09:15:00+08:00",
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                dag_name="agent-once-abc",
                task_id="abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                run_at="2099-12-24T09:15:30+08:00",
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                dag_name="agent-once-abc",
                task_id="abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                drop_schedule=True,
            )

class ProfilesHttpTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.config = make_config(self.root)
        Path(self.config["dagu_env_file"]).write_text("EXAMPLE_KEY='fake'\n", encoding="utf-8")
        self.gateway = Gateway(self.config, FakeDagu())
        self.server = GatewayHTTPServer(
            ("127.0.0.1", 0), Handler, self.gateway, "test-token", 4096
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self._tmp.cleanup()

    def _get(self, path, token=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(self.base + path, headers=headers)
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def _post(self, path, token=None, body=None):
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(
            self.base + path, data=data, method="POST", headers=headers
        )
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def _patch(self, path, token=None, body=None):
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        request = urllib.request.Request(
            self.base + path, data=data, method="PATCH", headers=headers
        )
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def test_profiles_requires_auth_and_returns_profile_workdir(self):
        status, _ = self._get("/v1/profiles")
        self.assertEqual(status, 401)
        status, payload = self._get("/v1/profiles", "test-token")
        self.assertEqual(status, 200)
        self.assertEqual(
            payload,
            {
                "profiles": [
                    {
                        "name": "pi-default",
                        "template": "pi-default",
                        "cwd": str(self.root),
                    }
                ]
            },
        )

    def test_run_endpoint_triggers_periodic_task(self):
        view = self.gateway.create_task(
            {"prompt": "hi", "slug": "manual-check", "schedule": "0 9 * * *", "workday_only": False}
        )
        status, payload = self._post(f"/v1/tasks/{view['id']}/run", "test-token", {})
        self.assertEqual(status, 200)
        self.assertEqual(payload["dag_name"], "agent-cron-manual-check")
        self.assertEqual(payload["run_id"], "manual-run-1")
        status, _ = self._post(f"/v1/tasks/{view['id']}/run", None, {})
        self.assertEqual(status, 401)

    def test_get_prompt_endpoint_returns_prompt_with_auth(self):
        view = self.gateway.create_task(
            {"prompt": "按 prompt 执行", "slug": "prompt-http", "schedule": "0 9 * * *", "workday_only": False}
        )
        status, _ = self._get(f"/v1/tasks/{view['id']}/prompt", None)
        self.assertEqual(status, 401)
        status, payload = self._get(f"/v1/tasks/{view['id']}/prompt", "test-token")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"task_id": view["id"], "prompt": "按 prompt 执行"})

    def test_patch_task_updates_periodic_prompt(self):
        view = self.gateway.create_task(
            {"prompt": "old", "slug": "patch-check", "schedule": "0 9 * * *", "workday_only": False}
        )
        status, _ = self._patch(f"/v1/tasks/{view['id']}", None, {"prompt": "new"})
        self.assertEqual(status, 401)
        status, payload = self._patch(
            f"/v1/tasks/{view['id']}", "test-token", {"prompt": "new"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["id"], view["id"])
        prompt_file = Path(self.config["state_dir"]) / "prompts" / f"{view['id']}.txt"
        self.assertEqual(prompt_file.read_text(encoding="utf-8"), "new")

    def test_template_rejects_bad_placeholder(self):
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="bad id",
                dag_name="agent-once-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="abc",
                dag_name="other-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="abc",
                dag_name="agent-once-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                schedule="0 9 * * *",
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="abc",
                dag_name="agent-cron-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="abc",
                dag_name="agent-cron-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                schedule="@daily",
            )
        with self.assertRaises(TemplateError):
            render_pi_task(
                "pi-default",
                task_id="abc",
                dag_name="agent-cron-abc",
                state_dir=self.config["state_dir"],
                profile_cfg=self.config["profiles"]["pi-default"],
                settings=self.config,
                schedule="0 9 * * *",
                slug="Bad Slug",
            )


if __name__ == "__main__":
    unittest.main()

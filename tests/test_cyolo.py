#!/usr/bin/env python3
import json
import os
import pathlib
import pty
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENTRY = ROOT / "bin" / "cyolo"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
state = json.loads(os.environ["FAKE_DOCKER_STATE"])
argv = sys.argv[1:]
previous = 0
if os.path.exists(os.environ["FAKE_DOCKER_LOG"]):
    previous = sum(1 for line in open(os.environ["FAKE_DOCKER_LOG"], encoding="utf-8") if "python3" in line)
with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(argv, ensure_ascii=False) + "\n")
if argv[:1] == ["info"]:
    raise SystemExit(0)
if argv[:2] == ["image", "inspect"]:
    raise SystemExit(0 if state.get("image", True) else 1)
if argv[:1] == ["compose"] and "config" in argv:
    config = state.get("compose_config")
    if config is None:
        projects = os.path.join(os.environ["HOME"], "projects")
        config = {"services": {"pi": {"volumes": [{"type": "bind", "source": projects, "target": projects}]}}}
    print(json.dumps(config))
    raise SystemExit(state.get("compose_config_status", 0))
if argv and argv[0] == "compose":
    with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(["__compose_env__", os.environ.get("MODSEARCH_PACKAGE_DIR", "")]) + "\n")
    raise SystemExit(state.get("compose_status", 0))
if argv[:2] == ["container", "inspect"]:
    if not state.get("container", True): raise SystemExit(1)
    print(state.get("state", "running")); raise SystemExit(0)
if argv[:3] == ["container", "ls", "-a"]:
    if state.get("container", True): print("pi_yolo_env")
    raise SystemExit(0)
if argv[:1] == ["start"]: raise SystemExit(state.get("start_status", 0))
if argv[:1] == ["exec"]:
    if state.get("exec_status", 0): raise SystemExit(state["exec_status"])
    if "pi" in argv and "--version" in argv: print("pi " + state.get("container_version", "0.99.1"))
    elif "python3" in argv and "-" in argv and argv[argv.index("--user") + 1] != "root":
        specs = argv[argv.index("-") + 1:]
        if not specs:
            if state.get("clean_list_status", 0): raise SystemExit(state["clean_list_status"])
            sys.stdout.write(state.get("clean_list", ""))
        else:
            if state.get("kill_status", 0): raise SystemExit(state["kill_status"])
            if "clean_report" in state:
                sys.stdout.write(state["clean_report"])
            else:
                for spec in specs:
                    sys.stdout.write(f"term\t{spec.split(':')[0]}\n")
    elif "python3" in argv and "-" in argv:
        if state.get("process_check_status", 0): raise SystemExit(state["process_check_status"])
        checks = state.get("process_checks", [])
        print(checks[previous] if previous < len(checks) else ("busy" if state.get("processes", "") else "idle"))
    raise SystemExit(0)
raise SystemExit(64)
'''


class CyoloCliTests(unittest.TestCase):
    def run_cli(self, cwd, *args, state=None, extra_env=None, host_home=None, temp_dir=None, entry=None, stdin_text=None, tty=False):
        state = {"image": True, "container": True, "state": "running", **(state or {})}
        with tempfile.TemporaryDirectory(dir=temp_dir) as td:
            td = pathlib.Path(td); tools = td / "tools"; tools.mkdir()
            docker = tools / "docker"; docker.write_text(FAKE_DOCKER, encoding="utf-8"); docker.chmod(0o755)
            pi = tools / "pi"; pi.write_text("#!/bin/sh\nprintf '%s\\n' 'pi 0.99.1'\n", encoding="utf-8"); pi.chmod(0o755)
            log = td / "docker.jsonl"; home = pathlib.Path(host_home) if host_home else td / "home"; (home / "projects").mkdir(parents=True, exist_ok=True)
            package = home / "modsearch-package"; (package / "dist").mkdir(parents=True, exist_ok=True)
            (package / "dist" / "main.js").write_text("// fixture\n", encoding="utf-8")
            skill = home / ".agents" / "skills"; skill.mkdir(parents=True, exist_ok=True)
            if not (skill / "modsearch").exists() and not (skill / "modsearch").is_symlink():
                (skill / "modsearch").symlink_to(package / "skills" / "modsearch", target_is_directory=True)
            (package / "skills" / "modsearch").mkdir(parents=True, exist_ok=True)
            env = {
                "PATH": f"{tools}:/usr/bin:/bin", "HOME": str(home), "HOST_USER": "tester",
                "HOST_UID": "1001", "HOST_GID": "1001", "FAKE_DOCKER_STATE": json.dumps(state),
                "FAKE_DOCKER_LOG": str(log), "CYolo_SECRET": "line one\nline two 'quoted'",
                "SHLVL": "42", "PI_CODING_AGENT_DIR": "/private/pi",
                "PI_CODING_AGENT_SESSION_DIR": "/private/session",
            }; env.update(extra_env or {})
            (home / "app" / "claude-docker").mkdir(parents=True, exist_ok=True)
            (home / "app" / "codex-docker").mkdir(parents=True, exist_ok=True)
            master = slave = None
            stdin_kwargs = {}
            if tty:
                # clean 要靠真实终端确认，用一个伪终端当 stdin。
                master, slave = pty.openpty()
                if stdin_text:
                    os.write(master, stdin_text.encode())
                stdin_kwargs["stdin"] = slave
            elif stdin_text is not None:
                stdin_kwargs["input"] = stdin_text
            else:
                stdin_kwargs["stdin"] = subprocess.DEVNULL
            try:
                result = subprocess.run(
                    [str(entry or ENTRY), *args], cwd=cwd, env=env, text=True, capture_output=True, **stdin_kwargs
                )
            finally:
                if slave is not None:
                    os.close(slave)
                    os.close(master)
            calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            return result, calls

    def test_project_root_and_deep_subdirectory_keep_physical_cwd(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as td:
            home = pathlib.Path(td) / "home"
            for project in (home / "projects", home / "projects" / "demo" / "a" / "b"):
                project.mkdir(parents=True, exist_ok=True)
                result, calls = self.run_cli(project, "pi", host_home=home, temp_dir="/tmp")
                self.assertEqual(result.returncode, 0, result.stderr)
                call = next(c for c in calls if c[:1] == ["exec"] and "-it" in c)
                self.assertEqual(call[call.index("--workdir") + 1], str(project))

            sibling = home / "projects-other"
            sibling.mkdir()
            result, calls = self.run_cli(sibling, "pi", host_home=home, temp_dir="/tmp")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("没有固定映射", result.stderr)
            self.assertFalse(any(c[:1] == ["exec"] for c in calls))

    def test_path_boundary_and_unmapped_directory(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as td:
            result, calls = self.run_cli(td, "pi")
        self.assertNotEqual(result.returncode, 0); self.assertIn("没有固定映射", result.stderr)
        self.assertFalse(any(c[:1] == ["exec"] for c in calls))

    def test_arguments_and_wrapper_flags_are_byte_preserving(self):
        with tempfile.TemporaryDirectory() as td:
            project = pathlib.Path(td) / "home" / "projects" / "demo"; project.mkdir(parents=True)
            values = ["--model", "a b", "line\none", "quote'\"", "--flag"]
            result, calls = self.run_cli(project, "pi", "--allow-version-mismatch", "--", *values)
        self.assertEqual(result.returncode, 0, result.stderr)
        call = next(c for c in calls if c[:1] == ["exec"] and "-it" in c)
        self.assertEqual(call[-len(values):], values)

    def test_bare_command_defaults_to_pi(self):
        with tempfile.TemporaryDirectory() as td:
            result, calls = self.run_cli(td)
        self.assertEqual(result.returncode, 0, result.stderr)
        call = next(c for c in calls if c[:1] == ["exec"] and "-it" in c); self.assertEqual(call[-1], "pi")

    def test_running_container_does_not_compose_up(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", state={"state": "running"})
        self.assertEqual(result.returncode, 0, result.stderr); self.assertFalse(any(c[:1] == ["compose"] for c in calls))

    def test_stopped_container_is_started(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", state={"state": "exited"})
        self.assertEqual(result.returncode, 0, result.stderr); self.assertIn(["start", "pi_yolo_env"], calls)

    def test_missing_image_explains_build_command(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", state={"image": False, "container": False})
        self.assertNotEqual(result.returncode, 0); self.assertIn("cyolo pi --build", result.stderr)
        self.assertFalse(any(c[:1] == ["compose"] for c in calls))

    def test_version_mismatch_gives_update_and_emergency_commands(self):
        with tempfile.TemporaryDirectory() as td: result, _ = self.run_cli(td, "pi", state={"container_version": "0.98.0"})
        self.assertNotEqual(result.returncode, 0); self.assertIn("cyolo pi --build", result.stderr)
        self.assertIn("cyolo pi --allow-version-mismatch", result.stderr)

    def test_allow_version_mismatch_runs_with_existing_different_pi(self):
        with tempfile.TemporaryDirectory() as td:
            result, calls = self.run_cli(td, "pi", "--allow-version-mismatch", state={"container_version": "0.98.0"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any(c[:1] == ["exec"] and "-it" in c for c in calls))

    def test_allow_version_mismatch_does_not_hide_missing_pi(self):
        with tempfile.TemporaryDirectory() as td:
            result, _ = self.run_cli(td, "pi", "--allow-version-mismatch", state={"container_version": "0.98.0", "exec_status": 127})
        self.assertNotEqual(result.returncode, 0)

    def test_build_failure_does_not_start_or_exec(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", "--build", state={"container": False, "compose_status": 7})
        self.assertNotEqual(result.returncode, 0); self.assertFalse(any(c[:1] == ["start"] for c in calls))
        self.assertFalse(any(c[:1] == ["exec"] and "-it" in c for c in calls))
        self.assertFalse(any(c[:1] == ["compose"] and "up" in c for c in calls))

    def test_build_receives_resolved_modsearch_package_directory(self):
        with tempfile.TemporaryDirectory() as td:
            result, calls = self.run_cli(td, "pi", "--build", state={"container": False})
        self.assertEqual(result.returncode, 0, result.stderr)
        env_calls = [c for c in calls if c[:1] == ["__compose_env__"]]
        self.assertTrue(env_calls)
        self.assertTrue(env_calls[0][1].endswith("/modsearch-package"))

    def test_idle_before_build_then_busy_before_replace_rejects_compose_up(self):
        with tempfile.TemporaryDirectory() as td:
            result, calls = self.run_cli(td, "pi", "--build", state={"process_checks": ["idle", "busy"]})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[:1] == ["compose"] and "up" in c for c in calls))

    def test_running_pi_rejects_build(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", "--build", state={"processes": "123 node /usr/bin/pi"})
        self.assertNotEqual(result.returncode, 0); self.assertIn("拒绝更新", result.stderr)
        self.assertFalse(any(c[:1] == ["compose"] for c in calls))

    def test_process_check_failure_rejects_build(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi", "--build", state={"process_check_status": 2})
        self.assertNotEqual(result.returncode, 0); self.assertIn("无法可靠检查", result.stderr)
        self.assertFalse(any(c[:1] == ["compose"] for c in calls))

    def test_environment_uses_names_without_values_and_filters_runtime_names(self):
        with tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, "pi")
        self.assertEqual(result.returncode, 0, result.stderr)
        call = next(c for c in calls if c[:1] == ["exec"] and "-it" in c)
        names = [call[i + 1] for i, item in enumerate(call[:-1]) if item == "--env"]
        self.assertIn("CYolo_SECRET", names)
        for forbidden in ("HOME", "PATH", "SHLVL", "PI_CODING_AGENT_DIR", "PI_CODING_AGENT_SESSION_DIR"): self.assertNotIn(forbidden, names)
        rendered = json.dumps(calls, ensure_ascii=False); self.assertNotIn("line one", rendered); self.assertNotIn("line two", rendered)

    def test_missing_writable_mount_under_home_is_created_before_up(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            cache = home / ".cache" / "itl-api"
            config = {"services": {"pi": {"volumes": [{"type": "bind", "source": str(cache), "target": str(cache)}]}}}
            result, calls = self.run_cli(project, "pi", state={"container": False, "compose_config": config}, host_home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(cache.is_dir())
            self.assertEqual(cache.stat().st_uid, os.getuid())
            self.assertIn("已创建宿主目录", result.stderr)
            subcommands = [c for c in calls if c[:1] == ["compose"]]
            self.assertIn("config", subcommands[0])
            self.assertIn("up", subcommands[1])

    @unittest.skipIf(os.geteuid() == 0, "root 不检查目录写权限")
    def test_unwritable_mount_blocks_container_creation(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            cache = home / ".cache" / "itl-api"; cache.mkdir(parents=True); cache.chmod(0o555)
            config = {"services": {"pi": {"volumes": [{"type": "bind", "source": str(cache), "target": str(cache)}]}}}
            result, calls = self.run_cli(project, "pi", state={"container": False, "compose_config": config}, host_home=home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(str(cache), result.stderr)
            self.assertIn("sudo chown", result.stderr)
            self.assertFalse(any(c[:1] == ["compose"] and "up" in c for c in calls))

    def test_read_only_and_volume_mounts_are_not_checked_or_created(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            read_only = home / "readonly-missing"
            config = {"services": {"pi": {"volumes": [
                {"type": "bind", "source": str(read_only), "target": str(read_only), "read_only": True},
                {"type": "volume", "source": "pi_yolo_uv_cache", "target": str(home / ".cache" / "uv")},
            ]}}}
            result, calls = self.run_cli(project, "pi", state={"container": False, "compose_config": config}, host_home=home)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(read_only.exists())
            self.assertTrue(any(c[:1] == ["compose"] and "up" in c for c in calls))

    def test_missing_writable_mount_outside_home_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            outside = pathlib.Path(td) / "outside" / "cache"
            config = {"services": {"pi": {"volumes": [{"type": "bind", "source": str(outside), "target": str(outside)}]}}}
            result, calls = self.run_cli(project, "pi", state={"container": False, "compose_config": config}, host_home=home)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(outside.exists())
            self.assertIn(str(outside), result.stderr)
            self.assertFalse(any(c[:1] == ["compose"] and "up" in c for c in calls))

    @unittest.skipIf(os.geteuid() == 0, "root 不检查目录写权限")
    def test_build_checks_mounts_before_building(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            cache = home / ".cache" / "itl-api"; cache.mkdir(parents=True); cache.chmod(0o555)
            config = {"services": {"pi": {"volumes": [{"type": "bind", "source": str(cache), "target": str(cache)}]}}}
            result, calls = self.run_cli(project, "pi", "--build", state={"container": False, "compose_config": config}, host_home=home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(str(cache), result.stderr)
            self.assertFalse(any(c[:1] == ["compose"] and "build" in c for c in calls))

    def test_unreadable_compose_config_blocks_container_creation(self):
        with tempfile.TemporaryDirectory() as td:
            home = pathlib.Path(td) / "home"; project = home / "projects" / "demo"; project.mkdir(parents=True)
            result, calls = self.run_cli(project, "pi", state={"container": False, "compose_config_status": 1}, host_home=home)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("无法读取 Compose 配置", result.stderr)
            self.assertFalse(any(c[:1] == ["compose"] and "up" in c for c in calls))

    def test_local_override_file_is_loaded_only_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            shutil.copytree(ROOT / "bin", repo / "bin")
            shutil.copytree(ROOT / "scripts", repo / "scripts")
            # 本地 override 不属于仓库内容，复制时不带，否则 -f 计数会多一份。
            shutil.copytree(ROOT / "pi", repo / "pi", ignore=shutil.ignore_patterns("docker-compose.override.yml"))
            entry = repo / "bin" / "cyolo"
            result, calls = self.run_cli(td, "pi", state={"container": False}, entry=entry)
            self.assertEqual(result.returncode, 0, result.stderr)
            compose = next(c for c in calls if c[:1] == ["compose"])
            self.assertEqual(compose.count("-f"), 1)

            local = repo / "pi" / "docker-compose.override.yml"
            local.write_text("services:\n  pi:\n    volumes: []\n", encoding="utf-8")
            result, calls = self.run_cli(td, "pi", state={"container": False}, entry=entry)
            self.assertEqual(result.returncode, 0, result.stderr)
            compose = next(c for c in calls if c[:1] == ["compose"])
            self.assertEqual(compose.count("-f"), 2)
            self.assertIn(str(local), compose)

    def test_clean_lists_processes_and_kills_all_after_confirmation(self):
        listing = "111\t2026-11-02 08:09\t22 小时 4 分\t429\t1000000000\n222\t2026-10-29 01:44\t5 天 4 小时\t465\t1000000100\n"
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"clean_list": listing}, stdin_text="yes\n", tty=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("111", result.stdout)
        self.assertIn("429", result.stdout)
        self.assertIn("2 个 Pi 进程", result.stdout)
        self.assertIn("宿主上对应的终端有", result.stdout)
        self.assertIn("终端 已断", result.stdout)
        self.assertNotIn("#clients=", result.stdout)
        # 清理完必须返回，不能再落到 exec pi 的分支。
        self.assertFalse(any(c[:1] == ["exec"] and "-it" in c for c in calls))
        kill = next(c for c in calls if c[:1] == ["exec"] and "python3" in c and c[-1] != "-")
        self.assertEqual(kill[kill.index("-") + 1:], ["111:1000000000", "222:1000000100"])
        self.assertIn("PID 111 已退出。", result.stdout)
        self.assertIn("PID 222 已退出。", result.stdout)
        self.assertIn("Pi 进程已全部结束。", result.stdout)

    def test_clean_escalates_to_sigkill_when_process_ignores_sigterm(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n222\t2026-10-29 01:44\t5 天\t465\t1000000100\n"
        result, _ = self.run_cli(
            tempfile.gettempdir(), "clean",
            state={"clean_list": listing, "clean_report": "term\t111\nkill\t222\n"},
            stdin_text="yes\n", tty=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PID 111 已退出。", result.stdout)
        self.assertIn("PID 222 没有响应，已强制结束。", result.stdout)
        self.assertIn("Pi 进程已全部结束。", result.stdout)

    def test_clean_reports_gone_process_as_already_exited(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        result, _ = self.run_cli(
            tempfile.gettempdir(), "clean",
            state={"clean_list": listing, "clean_report": "gone\t111\n"},
            stdin_text="yes\n", tty=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("PID 111 在处理前已经退出。", result.stdout)
        self.assertIn("Pi 进程已全部结束。", result.stdout)
        self.assertNotIn("PID 111 已退出", result.stdout)

    def test_clean_fails_when_process_survives_sigkill(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        result, _ = self.run_cli(
            tempfile.gettempdir(), "clean",
            state={"clean_list": listing, "clean_report": "kill\t111\nstuck\t111\n"},
            stdin_text="yes\n", tty=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PID 111 强制结束后仍未退出。", result.stderr)
        self.assertIn("部分 Pi 进程没能结束", result.stderr)
        self.assertNotIn("PID 111 没有响应，已强制结束。", result.stdout)

    def test_clean_reports_signal_failure(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        result, _ = self.run_cli(
            tempfile.gettempdir(), "clean",
            state={"clean_list": listing, "kill_status": 1},
            stdin_text="yes\n", tty=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("无法结束容器里的 Pi 进程", result.stderr)

    def test_clean_cancel_kills_nothing(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"clean_list": listing}, stdin_text="no\n", tty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("已取消", result.stdout)
        self.assertFalse(any("python3" in c and c[-1] != "-" for c in calls))

    def test_clean_without_processes_skips_confirmation(self):
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"clean_list": ""})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("没有 Pi 进程", result.stdout)
        self.assertFalse(any("python3" in c and c[-1] != "-" for c in calls))

    def test_clean_refuses_without_terminal(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"clean_list": listing})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不是交互式终端", result.stderr)
        self.assertFalse(any("python3" in c and c[-1] != "-" for c in calls))

    def test_help_works_without_docker_or_mapped_directory(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as td:
            for args in (("--help",), ("help",)):
                with self.subTest(args=args):
                    result, calls = self.run_cli(td, *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("用法：", result.stdout)
                    self.assertIsNone(result.stderr or None)
                    self.assertEqual(calls, [])
            result, _ = self.run_cli(td, "--help")
            self.assertIn("cyolo clean", result.stdout)
            self.assertIn("--allow-version-mismatch", result.stdout)

    def test_clean_help_does_not_touch_docker(self):
        with tempfile.TemporaryDirectory() as td:
            result, calls = self.run_cli(td, "clean", "--help")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("用法：cyolo clean", result.stdout)
            self.assertEqual(calls, [])

    def test_clean_messages_do_not_expose_signal_names(self):
        listing = "111\t2026-11-02 08:09\t22 小时\t429\t1000000000\n"
        cases = [
            (("clean", "--help"), None, False),
            (("clean",), {"clean_list": listing}, True),
            (("clean",), {"clean_list": listing, "clean_report": "gone\t111\n"}, True),
            (("clean",), {"clean_list": listing, "clean_report": "kill\t111\n"}, True),
            (("clean",), {"clean_list": listing, "clean_report": "kill\t111\nstuck\t111\n"}, True),
        ]
        for args, state, confirmed in cases:
            with self.subTest(args=args, state=state):
                if confirmed:
                    result, _ = self.run_cli(
                        tempfile.gettempdir(), *args, state=state, stdin_text="yes\n", tty=True
                    )
                else:
                    result, _ = self.run_cli(tempfile.gettempdir(), *args, state=state)
                output = result.stdout + result.stderr
                self.assertNotIn("SIGTERM", output)
                self.assertNotIn("SIGKILL", output)

    def test_pi_help_still_passes_to_pi(self):
        result, calls = self.run_cli(tempfile.gettempdir(), "pi", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("用法：", result.stdout)
        call = next(c for c in calls if c[:1] == ["exec"] and "-it" in c)
        self.assertEqual(call[-2:], ["pi", "--help"])

    def test_clean_rejects_arguments(self):
        result, _ = self.run_cli(tempfile.gettempdir(), "clean", "all")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不接受参数", result.stderr)

    def test_clean_reports_missing_or_stopped_container(self):
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"container": False})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("找不到容器", result.stderr)
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"state": "exited"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("没有在运行", result.stderr)
        self.assertFalse(any(c[:1] == ["exec"] for c in calls))

    def test_clean_reports_list_failure_without_killing(self):
        result, calls = self.run_cli(tempfile.gettempdir(), "clean", state={"clean_list_status": 3})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("无法读取容器内进程列表", result.stderr)
        self.assertFalse(any("python3" in c and c[-1] != "-" for c in calls))

    def test_deprecated_entries_warn_and_use_old_compose(self):
        for name in ("cc", "cx"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td: result, calls = self.run_cli(td, name, "--help")
            self.assertEqual(result.returncode, 0, result.stderr); self.assertIn("停止维护", result.stderr)
            self.assertTrue(any(c[:1] == ["compose"] and "up" in c for c in calls))
            old_exec = next(c for c in calls if c[:1] == ["exec"])
            self.assertTrue("claude_yolo_env" in old_exec or "codex_yolo_env" in old_exec)
            self.assertTrue(any("YOLO" in item or "dangerously" in item for item in old_exec))
            self.assertFalse(any(c[:1] == ["image"] for c in calls))


class MatchPiClientsTests(unittest.TestCase):
    """配对逻辑单独测，避免测试机上有真实会话时结果飘。"""

    @staticmethod
    def module():
        import importlib.util
        spec = importlib.util.spec_from_file_location("match_pi_clients", ROOT / "scripts" / "match_pi_clients.py")
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        return loaded

    def test_classify_matches_by_start_time_with_tolerance(self):
        match = self.module()
        start = 1793606910.0
        self.assertEqual(match.classify(start, [start - 3.5]), "连着")
        self.assertEqual(match.classify(start, []), "已断")
        self.assertEqual(match.classify(start, [start - 3.5, start + 1]), "多个")
        self.assertEqual(match.classify(start, [start - 60]), "已断")



if __name__ == "__main__": unittest.main()

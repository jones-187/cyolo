import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = ROOT / "bin" / "cyolo-agent-gateway-install-workspace"
WORKSPACE_SRC = ROOT / "workspace"
MANIFEST_NAME = ".agent-gateway-workspace.json"


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class WorkspaceInstallTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.target = self.tmp / "agent-tasks"

    def run_installer(self, *args, script=INSTALLER, home=None, cwd=None):
        env = dict(os.environ)
        if home is not None:
            env["HOME"] = str(home)
        return subprocess.run(
            [str(script), *args],
            env=env,
            cwd=str(cwd or self.tmp),
            text=True,
            capture_output=True,
        )

    def copy_plugin(self):
        plugin = self.tmp / "plugin"
        shutil.copytree(
            ROOT,
            plugin,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        return plugin

    def test_installs_defaults_and_records_manifest(self):
        result = self.run_installer(str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        for rel in ["AGENTS.md", "README.md", "bin/notify-webhook.sh", "templates/report.html"]:
            installed = self.target / rel
            self.assertTrue(installed.is_file(), rel)
            self.assertEqual(installed.read_bytes(), (WORKSPACE_SRC / rel).read_bytes(), rel)
        script_mode = stat.S_IMODE((self.target / "bin/notify-webhook.sh").stat().st_mode)
        self.assertEqual(script_mode, 0o755)
        manifest = json.loads((self.target / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], 1)
        for rel in ["AGENTS.md", "README.md", "bin/notify-webhook.sh", "templates/report.html"]:
            self.assertEqual(manifest["files"][rel], sha256(WORKSPACE_SRC / rel))

    def test_existing_modified_file_is_preserved_on_first_install(self):
        self.target.mkdir(parents=True)
        custom = "# 我的本地约定\n"
        (self.target / "AGENTS.md").write_text(custom, encoding="utf-8")
        (self.target / "README.md").write_bytes((WORKSPACE_SRC / "README.md").read_bytes())
        result = self.run_installer(str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / "AGENTS.md").read_text(encoding="utf-8"), custom)
        manifest = json.loads((self.target / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertNotIn("AGENTS.md", manifest["files"])
        self.assertEqual(manifest["files"]["README.md"], sha256(WORKSPACE_SRC / "README.md"))
        self.assertTrue((self.target / "bin/notify-webhook.sh").is_file())

    def test_update_refreshes_unmodified_and_skips_modified_managed_files(self):
        plugin = self.copy_plugin()
        script = plugin / "bin/cyolo-agent-gateway-install-workspace"
        first = self.run_installer(str(self.target), script=script)
        self.assertEqual(first.returncode, 0, first.stderr)
        manifest_before = json.loads((self.target / MANIFEST_NAME).read_text(encoding="utf-8"))
        old_agents_hash = manifest_before["files"]["AGENTS.md"]

        (self.target / "AGENTS.md").write_text("# 本地修改\n", encoding="utf-8")
        (plugin / "workspace" / "AGENTS.md").write_text("# 上游新默认\n", encoding="utf-8")
        new_script = "#!/usr/bin/env bash\necho new-notify\n"
        (plugin / "workspace" / "bin/notify-webhook.sh").write_text(new_script, encoding="utf-8")
        second = self.run_installer(str(self.target), script=script)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual((self.target / "AGENTS.md").read_text(encoding="utf-8"), "# 本地修改\n")
        self.assertEqual(
            (self.target / "bin/notify-webhook.sh").read_text(encoding="utf-8"),
            new_script,
        )
        manifest_after = json.loads((self.target / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest_after["files"]["AGENTS.md"], old_agents_hash)
        self.assertEqual(
            manifest_after["files"]["bin/notify-webhook.sh"],
            sha256(plugin / "workspace" / "bin/notify-webhook.sh"),
        )

    def test_force_overwrites_after_backup(self):
        self.target.mkdir(parents=True)
        custom = "# 本地旧内容\n"
        (self.target / "AGENTS.md").write_text(custom, encoding="utf-8")
        result = self.run_installer("--force", str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.target / "AGENTS.md").read_bytes(),
            (WORKSPACE_SRC / "AGENTS.md").read_bytes(),
        )
        backups = list(self.target.glob("AGENTS.md.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), custom)
        manifest = json.loads((self.target / MANIFEST_NAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest["files"]["AGENTS.md"], sha256(WORKSPACE_SRC / "AGENTS.md"))

    def test_dry_run_does_not_modify_target(self):
        result = self.run_installer("--dry-run", str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.target.exists())
        self.target.mkdir(parents=True)
        custom = "# 本地内容\n"
        (self.target / "AGENTS.md").write_text(custom, encoding="utf-8")
        result = self.run_installer("--dry-run", "--force", str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.target / "AGENTS.md").read_text(encoding="utf-8"), custom)
        self.assertFalse((self.target / MANIFEST_NAME).exists())
        self.assertFalse((self.target / "README.md").exists())
        self.assertIn("[dry-run]", result.stdout)

    def test_default_target_is_under_home_projects(self):
        home = self.tmp / "home"
        home.mkdir()
        result = self.run_installer(home=home)
        self.assertEqual(result.returncode, 0, result.stderr)
        target = home / "projects" / "agent-tasks"
        self.assertEqual(
            (target / "AGENTS.md").read_bytes(),
            (WORKSPACE_SRC / "AGENTS.md").read_bytes(),
        )
        self.assertTrue((target / MANIFEST_NAME).is_file())


if __name__ == "__main__":
    unittest.main()

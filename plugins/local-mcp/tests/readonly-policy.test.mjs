import assert from "node:assert/strict";
import test from "node:test";

import { checkBashCommand, checkToolCall, isSensitivePath } from "../pi/readonly-policy.mjs";

test("敏感路径识别", () => {
  for (const path of [
    ".env",
    ".env.local",
    ".env.production",
    "config/.env",
    ".ssh/id_rsa",
    "~/.ssh/config",
    "certs/server.key",
    "secrets/api.txt",
    "src/credentials/db.json",
    ".git-credentials",
    ".netrc",
    "~/.pi/agent/auth.json",
    "~/.codex/auth.json",
    "~/.codex/config.toml",
    "certs/attestation.key",
    "~/.config/cyolo/env",
    "/etc/shadow",
    "/proc/self/environ",
  ]) {
    assert.equal(isSensitivePath(path), true, path);
  }
  for (const path of [
    ".env.example",
    "src/secrets.ts",
    "src/auth.json",
    "certs/example.key",
    "src/app.py",
    "docs/config.md",
  ]) {
    assert.equal(isSensitivePath(path), false, path);
  }
  for (const path of ["config/.env.sample", "config/.env.template"]) {
    assert.equal(isSensitivePath(path), true, path);
  }
});

test("只读命令白名单允许常用调查命令", () => {
  for (const command of [
    "ls src",
    "cat README.md",
    "head -n 50 src/app.py",
    "tail -n 30 logs/app.log",
    "wc -l src/app.py",
    "rg -n foo src",
    "rg -n 'secrets' src",
    "grep -R -n 'token' src | head -20",
    "find . -name '*.ts'",
    "jq '.name' package.json",
    "sort src/list.txt",
    "git status --short --branch",
    "git log --oneline -5",
    "git diff --no-color HEAD -- src",
    "git blame src/app.py",
    "git branch -a",
    "git branch --show-current",
    "git tag -l",
    "git remote -v",
    "git stash list",
    "git -C /tmp/repo status",
  ]) {
    assert.deepEqual(checkBashCommand(command), { allowed: true }, command);
  }
});

test("写操作、命令替换和非白名单命令被拒绝", () => {
  for (const command of [
    "",
    "rm -rf /",
    "git commit -m 'x'",
    "git push",
    "git reset --hard",
    "git checkout -- file",
    "git branch new-work",
    "git branch -D main",
    "git tag v1.0.0",
    "git remote add origin x",
    "git stash drop",
    "git -c alias.x=!sh status",
    "ls .env",
    "cat ~/.ssh/id_rsa",
    "grep foo secrets/api.txt",
    "ls .env.local",
    "ls .env*",
    "find . -exec rm {} +",
    "find . -delete",
    "find . -fprint out.txt",
    "rg --pre sh foo",
    "rg -z foo src",
    "sort -o out.txt src/list.txt",
    "uniq src/a.txt out.txt",
    "git diff --output=diff.txt",
    "git diff --ext-diff",
    "git show --output=/tmp/x HEAD",
    "sed -i 's/a/b/' src/app.py",
    "awk '{print $1}' file",
    "tee out.txt",
    "curl http://localhost:3006/mcp",
    "cd /tmp",
    "FOO=bar ls",
    "ls $(pwd)",
    "ls `pwd`",
    "echo $HOME",
    "ls | sh",
    "ls; rm -rf /tmp/x",
    "ls && rm -rf /tmp/x",
    "ls\nrm -rf /tmp/x",
    "ls > /tmp/out",
    "ls < /tmp/in",
    "ls &",
    "/bin/ls",
    "python3 -c 'print(1)'",
    "node -e '1'",
  ]) {
    const result = checkBashCommand(command);
    assert.equal(result.allowed, false, command);
    assert.ok(result.reason, command);
  }
});

test("工具调用检查拦截写工具和敏感路径", () => {
  assert.deepEqual(checkToolCall("edit", { path: "src/app.py" }).allowed, false);
  assert.deepEqual(checkToolCall("write", { path: "src/app.py" }).allowed, false);
  assert.deepEqual(checkToolCall("read", { path: "src/app.py" }), { allowed: true });
  assert.deepEqual(checkToolCall("grep", { pattern: "secrets", path: "src" }), { allowed: true });
  assert.equal(checkToolCall("read", { path: ".env" }).allowed, false);
  assert.equal(checkToolCall("grep", { pattern: "x", path: "secrets" }).allowed, false);
  assert.equal(checkToolCall("grep", { pattern: "x", paths: ["src", ".ssh"] }).allowed, false);
  assert.equal(checkToolCall("ls", { path: "~/.pi/agent" }).allowed, false);
  assert.equal(checkToolCall("bash", { command: "ls src" }).allowed, true);
});

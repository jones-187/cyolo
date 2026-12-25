// 只读调查策略：路径拦截、命令白名单和参数限制。不执行任何命令，只做文本分析。

import { posix } from "node:path";

const SENSITIVE_SEGMENTS = new Set([
  ".ssh",
  ".aws",
  ".gnupg",
  ".docker",
  ".codex",
  "secrets",
  "credentials",
]);

const SENSITIVE_NAMES = new Set([
  ".git-credentials",
  ".netrc",
  "id_rsa",
  "id_dsa",
  "id_ecdsa",
  "id_ed25519",
  "dagu-api-key",
  "admin-password.txt",
  "tokens.json",
  "credentials.json",
  "secrets.json",
]);

const SAFE_ENV_SUFFIXES = [".env.example"];

const PLACEHOLDER_RE =
  /(?:^|[^A-Za-z])(?:fake|example|placeholder|dummy|test|sample|change[_-]?me|redact|your|replace)(?![A-Za-z])/i;

export function isSensitivePath(rawPath) {
  if (typeof rawPath !== "string") return false;
  let text = rawPath.trim();
  if (!text) return false;
  // 去掉常见的行号后缀，例如 .env:12。
  text = text.replace(/:\d+(?::\d+)?$/, "");
  // 识别 git 对象路径，例如 HEAD:.env。
  if (!text.includes("://") && /^[A-Za-z0-9_~^.-]+:/.test(text)) {
    text = text.slice(text.indexOf(":") + 1);
  }
  if (text.startsWith("~")) text = `/home/user${text.slice(1)}`;
  const normalized = posix.normalize(text.replace(/\\/g, "/"));
  const lower = normalized.toLowerCase();
  const segments = lower.split("/").filter(Boolean);
  if (segments.length === 0) return false;
  const base = segments[segments.length - 1];

  if (base === ".env" || base === ".env.local" || base === ".env.production") return true;
  if (base.startsWith(".env.") && !SAFE_ENV_SUFFIXES.includes(base)) return true;
  if (base.startsWith(".env") && /[.*?[\]]/.test(base) && !SAFE_ENV_SUFFIXES.includes(base)) {
    return true;
  }
  if (SENSITIVE_NAMES.has(base)) return true;
  if (
    (base.endsWith(".pem") || base.endsWith(".key") || base.endsWith(".p12") || base.endsWith(".pfx")) &&
    !PLACEHOLDER_RE.test(base)
  ) {
    return true;
  }
  if (segments.some((segment) => SENSITIVE_SEGMENTS.has(segment))) return true;
  if (base === "auth.json" && (lower.startsWith(".pi/") || lower.includes("/.pi/"))) return true;
  if (lower === ".pi/agent" || lower.startsWith(".pi/agent/") || lower.includes("/.pi/agent")) {
    return true;
  }
  if (lower === "/etc/shadow" || lower === "/etc/gshadow" || lower.startsWith("/root/")) {
    return true;
  }
  if (lower.startsWith("/proc/") && lower.endsWith("/environ")) return true;
  if (lower.endsWith("/.config/cyolo/env")) return true;
  return false;
}

export class PolicyError extends Error {}

const ALLOWED_COMMANDS = new Set([
  "ls",
  "cat",
  "head",
  "tail",
  "wc",
  "stat",
  "file",
  "du",
  "df",
  "free",
  "ps",
  "pwd",
  "date",
  "uname",
  "which",
  "sort",
  "uniq",
  "cut",
  "tr",
  "nl",
  "column",
  "jq",
  "basename",
  "dirname",
  "realpath",
  "readlink",
  "rg",
  "grep",
  "find",
  "git",
]);

const FILE_READ_COMMANDS = new Set([
  "ls",
  "cat",
  "head",
  "tail",
  "wc",
  "stat",
  "file",
  "du",
  "jq",
  "sort",
  "uniq",
  "cut",
  "tr",
  "nl",
  "column",
]);

const GIT_READ_SUBCOMMANDS = new Set([
  "status",
  "log",
  "diff",
  "show",
  "blame",
  "grep",
  "rev-parse",
  "describe",
  "shortlog",
  "ls-files",
  "ls-tree",
  "cat-file",
  "show-ref",
  "for-each-ref",
  "branch",
  "remote",
  "tag",
  "stash",
]);

const GIT_BRANCH_FLAGS = new Set([
  "-a",
  "--all",
  "-r",
  "--remotes",
  "-v",
  "-vv",
  "--verbose",
  "-l",
  "--list",
  "--show-current",
  "--color",
  "--no-color",
]);

const GIT_TAG_FLAGS = new Set(["-l", "--list", "-n", "--no-color", "--color"]);
const GIT_REMOTE_FLAGS = new Set(["-v", "--verbose"]);

function tokenizeCommand(command) {
  const tokens = [];
  let i = 0;
  let current = "";
  let quoted = false;
  let inWord = false;

  const pushWord = () => {
    if (!inWord) return;
    tokens.push({ type: "word", value: current, quoted });
    current = "";
    quoted = false;
    inWord = false;
  };

  while (i < command.length) {
    const ch = command[i];
    if (ch === "\n" || ch === "\r" || ch === "\0") {
      throw new PolicyError("不允许换行、回车或空字符");
    }
    if (ch === " " || ch === "\t") {
      pushWord();
      i += 1;
      continue;
    }
    if (ch === "'") {
      inWord = true;
      quoted = true;
      i += 1;
      const end = command.indexOf("'", i);
      if (end < 0) throw new PolicyError("单引号没有闭合");
      current += command.slice(i, end);
      i = end + 1;
      continue;
    }
    if (ch === '"') {
      inWord = true;
      quoted = true;
      i += 1;
      let closed = false;
      while (i < command.length) {
        const c = command[i];
        if (c === '"') {
          i += 1;
          closed = true;
          break;
        }
        if (c === "\n" || c === "\r" || c === "\0") {
          throw new PolicyError("不允许换行、回车或空字符");
        }
        if (c === "$" || c === "`") {
          throw new PolicyError("不允许变量展开或命令替换");
        }
        if (c === "\\") {
          if (i + 1 >= command.length) throw new PolicyError("转义没有结束");
          current += command[i + 1];
          i += 2;
          continue;
        }
        current += c;
        i += 1;
      }
      if (!closed) throw new PolicyError("双引号没有闭合");
      continue;
    }
    if (ch === "$" || ch === "`") {
      throw new PolicyError("不允许变量展开或命令替换");
    }
    if (ch === ">" || ch === "<" || ch === "(" || ch === ")" || ch === "{" || ch === "}") {
      throw new PolicyError("不允许重定向、子 shell 或花括号展开");
    }
    if (ch === ";") {
      throw new PolicyError("不允许分号分隔命令");
    }
    if (ch === "|") {
      pushWord();
      if (command[i + 1] === "|") {
        tokens.push({ type: "op", value: "||" });
        i += 2;
      } else {
        tokens.push({ type: "op", value: "|" });
        i += 1;
      }
      continue;
    }
    if (ch === "&") {
      pushWord();
      if (command[i + 1] === "&") {
        tokens.push({ type: "op", value: "&&" });
        i += 2;
        continue;
      }
      throw new PolicyError("不允许后台执行或单个 &");
    }
    if (ch === "\\") {
      if (i + 1 >= command.length) throw new PolicyError("转义没有结束");
      inWord = true;
      current += command[i + 1];
      i += 2;
      continue;
    }
    inWord = true;
    current += ch;
    i += 1;
  }
  pushWord();
  return tokens;
}

function argMentionsSensitivePath(word) {
  const value = word.value;
  if (!value) return false;
  if (value.includes("=")) {
    const right = value.slice(value.indexOf("=") + 1);
    if (isSensitivePath(right)) return true;
  }
  if (!value.startsWith("-") && isSensitivePath(value)) return true;
  if (!word.quoted && /^\.env/.test(value)) return true;
  if (!word.quoted && /^\.[*?[\]]/.test(value)) return true;
  return false;
}

function validatePositionalPaths(words) {
  for (const word of words) {
    if (argMentionsSensitivePath(word)) {
      throw new PolicyError(`禁止访问敏感路径：${word.value}`);
    }
  }
}

function validateSearchArgs(words, command) {
  let patternProvided = false;
  let pathsOnly = false;
  const positional = [];
  for (let i = 1; i < words.length; i += 1) {
    const word = words[i];
    const value = word.value;
    if (value === "--") {
      positional.push(...words.slice(i + 1));
      break;
    }
    if (value.startsWith("-")) {
      if (value.includes("=")) {
        const right = value.slice(value.indexOf("=") + 1);
        if (isSensitivePath(right)) throw new PolicyError(`禁止访问敏感路径：${right}`);
      }
      if (value === "-e" || value === "--regexp") {
        patternProvided = true;
        i += 1;
        continue;
      }
      if (value.startsWith("--regexp=")) {
        patternProvided = true;
        continue;
      }
      if (value === "-f" || value === "--file") {
        patternProvided = true;
        if (i + 1 < words.length) {
          if (argMentionsSensitivePath(words[i + 1])) {
            throw new PolicyError(`禁止访问敏感路径：${words[i + 1].value}`);
          }
          i += 1;
        }
        continue;
      }
      if (value.startsWith("--file=")) {
        patternProvided = true;
        continue;
      }
      if (command === "rg" && (value === "--files" || value === "--type-list")) {
        pathsOnly = true;
      }
      continue;
    }
    positional.push(word);
  }
  const start = patternProvided || pathsOnly ? 0 : 1;
  validatePositionalPaths(positional.slice(start));
}

function validateFindArgs(words) {
  let sawExpression = false;
  for (let i = 1; i < words.length; i += 1) {
    const word = words[i];
    const value = word.value;
    if (value.startsWith("-") || value === "!" || value === "(" || value === ")") {
      sawExpression = true;
      continue;
    }
    if (!sawExpression && argMentionsSensitivePath(word)) {
      throw new PolicyError(`禁止访问敏感路径：${value}`);
    }
  }
}

function validateJqArgs(words) {
  let sawFilter = false;
  for (const word of words.slice(1)) {
    const value = word.value;
    if (value.startsWith("-")) {
      if (value.includes("=") && isSensitivePath(value.slice(value.indexOf("=") + 1))) {
        throw new PolicyError(`禁止访问敏感路径：${value}`);
      }
      continue;
    }
    if (!sawFilter) {
      sawFilter = true;
      continue;
    }
    if (argMentionsSensitivePath(word)) {
      throw new PolicyError(`禁止访问敏感路径：${value}`);
    }
  }
}

function validateSimpleArgs(words) {
  for (const word of words.slice(1)) {
    if (word.value.startsWith("-")) {
      if (word.value.includes("=") && isSensitivePath(word.value.slice(word.value.indexOf("=") + 1))) {
        throw new PolicyError(`禁止访问敏感路径：${word.value}`);
      }
      continue;
    }
    if (argMentionsSensitivePath(word)) {
      throw new PolicyError(`禁止访问敏感路径：${word.value}`);
    }
  }
}

function rejectLongOutputOptions(words, extra = []) {
  for (const word of words.slice(1)) {
    const value = word.value;
    if (value === "-o" || value.startsWith("--output")) {
      throw new PolicyError("不允许写入输出文件");
    }
    if (extra.some((pattern) => pattern.test(value))) {
      throw new PolicyError(`不允许参数：${value}`);
    }
  }
}

function validateGit(words) {
  const args = words.slice(1);
  let index = 0;
  while (index < args.length && args[index].value.startsWith("-")) {
    const value = args[index].value;
    if (value === "-C") {
      if (index + 1 >= args.length) throw new PolicyError("git -C 缺少路径");
      if (argMentionsSensitivePath(args[index + 1])) {
        throw new PolicyError(`禁止访问敏感路径：${args[index + 1].value}`);
      }
      index += 2;
      continue;
    }
    if (
      value === "--no-pager" ||
      value === "-P" ||
      value === "--no-optional-locks" ||
      value === "--literal-pathspecs"
    ) {
      index += 1;
      continue;
    }
    throw new PolicyError(`git 只允许只读全局参数：${value}`);
  }
  if (index >= args.length) throw new PolicyError("git 需要子命令");
  const subcommand = args[index].value;
  if (!GIT_READ_SUBCOMMANDS.has(subcommand)) {
    throw new PolicyError(`git 子命令不在只读白名单：${subcommand}`);
  }
  const rest = args.slice(index + 1);
  const patternOptions = new Set([
    "-S",
    "-G",
    "-e",
    "--regexp",
    "--grep",
    "--author",
    "--committer",
    "--since",
    "--until",
    "--format",
    "--date",
    "--max-count",
    "--skip",
    "--diff-filter",
  ]);
  let patternRequired = subcommand === "grep";
  let afterDashDash = false;
  for (let index2 = 0; index2 < rest.length; index2 += 1) {
    const word = rest[index2];
    const value = word.value;
    if (
      value.startsWith("--output") ||
      value === "--ext-diff" ||
      value === "--textconv" ||
      value === "--open-files-in-pager" ||
      value === "--upload-pack" ||
      value === "--receive-pack" ||
      value === "--exec-path" ||
      value.startsWith("-O")
    ) {
      throw new PolicyError(`git 参数不允许：${value}`);
    }
    if (afterDashDash) {
      if (argMentionsSensitivePath(word)) {
        throw new PolicyError(`禁止访问敏感路径：${value}`);
      }
      continue;
    }
    if (value === "--") {
      afterDashDash = true;
      continue;
    }
    if (value.startsWith("-")) {
      const optionName = value.includes("=") ? value.slice(0, value.indexOf("=")) : value;
      if (patternOptions.has(optionName)) {
        if (subcommand === "grep" && (value === "-e" || value === "--regexp")) {
          patternRequired = false;
        }
        if (!value.includes("=")) index2 += 1;
        continue;
      }
      if (value.includes("=")) {
        const right = value.slice(value.indexOf("=") + 1);
        if (isSensitivePath(right)) throw new PolicyError(`禁止访问敏感路径：${right}`);
      }
      continue;
    }
    if (patternRequired) {
      patternRequired = false;
      continue;
    }
    if (isSensitivePath(value)) {
      throw new PolicyError(`禁止访问敏感路径：${value}`);
    }
  }
  if (subcommand === "branch") {
    for (const word of rest) {
      const value = word.value;
      if (!value.startsWith("-")) {
        throw new PolicyError("git branch 只允许查看，不允许传分支名");
      }
      if (!GIT_BRANCH_FLAGS.has(value) && !value.startsWith("--sort=") && !value.startsWith("--format=") && !value.startsWith("--contains=")) {
        throw new PolicyError(`git branch 参数不在只读白名单：${value}`);
      }
    }
  } else if (subcommand === "tag") {
    for (const word of rest) {
      const value = word.value;
      if (!value.startsWith("-") || (!GIT_TAG_FLAGS.has(value) && !value.startsWith("--sort=") && !value.startsWith("--format="))) {
        throw new PolicyError(`git tag 参数不在只读白名单：${value}`);
      }
    }
  } else if (subcommand === "remote") {
    for (const word of rest) {
      if (!GIT_REMOTE_FLAGS.has(word.value)) {
        throw new PolicyError("git remote 只允许 -v 查看");
      }
    }
  } else if (subcommand === "stash") {
    const first = rest[0]?.value;
    if (first !== "list" && first !== "show") {
      throw new PolicyError("git stash 只允许 list 或 show");
    }
  }
}

function validateSegment(words) {
  if (words.length === 0) throw new PolicyError("空命令");
  const command = words[0].value;
  if (command.includes("/")) throw new PolicyError("不允许使用带路径的命令名");
  if (command === "cd") throw new PolicyError("不允许 cd");
  if (!ALLOWED_COMMANDS.has(command)) {
    throw new PolicyError(`命令不在只读白名单：${command}`);
  }

  if (command === "git") {
    validateGit(words);
    return;
  }
  if (command === "rg" || command === "grep") {
    validateSearchArgs(words, command);
  } else if (command === "find") {
    validateFindArgs(words);
  } else if (command === "jq") {
    validateJqArgs(words);
  } else {
    validateSimpleArgs(words);
  }
  if (command === "rg") {
    for (const word of words.slice(1)) {
      const value = word.value;
      if (
        value === "-z" ||
        value === "--search-zip" ||
        value === "--pre" ||
        value.startsWith("--pre=") ||
        value === "--hostname-bin" ||
        value.startsWith("--hostname-bin=")
      ) {
        throw new PolicyError(`rg 参数不允许：${value}`);
      }
    }
  }
  if (command === "find") {
    for (const word of words.slice(1)) {
      const value = word.value;
      if (
        value === "-delete" ||
        value.startsWith("-exec") ||
        value.startsWith("-ok") ||
        value.startsWith("-fprint") ||
        value === "-fls" ||
        value === "-fprintf"
      ) {
        throw new PolicyError(`find 参数不允许：${value}`);
      }
    }
  }
  if (command === "sort") {
    rejectLongOutputOptions(words);
  }
  if (command === "uniq") {
    const positional = words.slice(1).filter((word) => !word.value.startsWith("-"));
    if (positional.length > 1) throw new PolicyError("uniq 只允许一个输入文件");
  }
  if (FILE_READ_COMMANDS.has(command)) {
    for (const word of words.slice(1)) {
      if (!word.quoted && /^\.env/.test(word.value)) {
        throw new PolicyError(`禁止访问敏感路径：${word.value}`);
      }
    }
  }
}

export function checkBashCommand(command) {
  try {
    if (typeof command !== "string") throw new PolicyError("命令必须是字符串");
    if (!command.trim()) throw new PolicyError("空命令");
    if (command.length > 8000) throw new PolicyError("命令过长");
    const tokens = tokenizeCommand(command);
    if (tokens.length === 0) throw new PolicyError("空命令");
    const segments = [];
    let current = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const token = tokens[i];
      if (token.type === "op") {
        if (current.length === 0) throw new PolicyError("命令分隔符位置不合法");
        segments.push(current);
        current = [];
        if (i === tokens.length - 1) throw new PolicyError("命令分隔符位置不合法");
      } else {
        current.push(token);
      }
    }
    if (current.length === 0) throw new PolicyError("命令分隔符位置不合法");
    segments.push(current);
    for (const segment of segments) validateSegment(segment);
    return { allowed: true };
  } catch (error) {
    if (error instanceof PolicyError) {
      return { allowed: false, reason: error.message };
    }
    return { allowed: false, reason: "命令检查失败" };
  }
}

const ALLOWED_TOOLS = new Set(["read", "grep", "find", "ls", "bash"]);
const PATH_FIELDS = new Set(["path", "paths", "file", "files", "dir", "dirs", "directory", "target"]);

function scanPathValues(value, key) {
  if (Array.isArray(value)) {
    for (const item of value) {
      const result = scanPathValues(item, key);
      if (result) return result;
    }
    return null;
  }
  if (value && typeof value === "object") {
    for (const [childKey, childValue] of Object.entries(value)) {
      const result = scanPathValues(childValue, childKey);
      if (result) return result;
    }
    return null;
  }
  if (typeof value === "string" && PATH_FIELDS.has(key) && isSensitivePath(value)) {
    return `禁止访问敏感路径：${value}`;
  }
  return null;
}

export function checkToolCall(toolName, input) {
  if (!ALLOWED_TOOLS.has(toolName)) {
    return { allowed: false, reason: `只读模式禁止使用工具：${toolName}` };
  }
  if (toolName === "bash") {
    return checkBashCommand(input?.command);
  }
  const reason = scanPathValues(input ?? {}, "");
  if (reason) return { allowed: false, reason };
  return { allowed: true };
}

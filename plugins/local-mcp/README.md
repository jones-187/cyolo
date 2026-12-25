# local-mcp 可选插件

给 Chrome 扩展 **MCP SuperAssistant G** 提供本地 MCP Server，默认监听 `127.0.0.1:3006`（如需其他地址可用 `--host` 覆盖），对外只有 `/mcp` 一个 Streamable HTTP 接口。Gemini 网页版可以只读调查、按方案改代码、查看 diff、按精确 ID 查看历史 Pi 会话摘要，以及列出最近历史会话；调查和实现通过 `docker exec` 在 `pi_yolo_env` 容器里临时执行，diff 和历史会话由宿主服务直接读取，不常驻容器内服务，也不修改 `pi/docker-compose*.yml` 或端口映射。

不安装这个插件时，`cyolo` 核心照常使用。插件复用核心的 `scripts/cyolo_env.sh` 环境变量按名透传逻辑。

## 包含内容

- `bin/cyolo-local-mcp`：宿主服务启动入口，读取 `~/.config/cyolo/env`（假如存在）后启动 Python 服务
- `bin/cyolo-local-mcp-headless-pi.sh`：无头调用入口，通过 `docker exec -i` 进容器执行 `pi -p --no-session --no-mcp`
- `local_mcp/mcp_server.py`：Python 标准库实现的 MCP Streamable HTTP 服务
- `local_mcp/redaction.py`：返回文本的规则脱敏
- `pi/readonly-extension.ts`、`pi/readonly-policy.mjs`：只读调查用的 Pi 扩展和命令白名单策略
- `deploy/cyolo-local-mcp.service.example`：宿主 systemd unit 样例
- `tests/`：脱敏、只读策略、无头入口和 MCP 服务测试

## 工具

服务只暴露 5 个工具，参数校验失败时返回 HTTP 400 和 JSON-RPC 错误 `-32602`，`ping` 直接快速返回。

| 工具 | 作用 | 超时与限制 |
| --- | --- | --- |
| `investigate(query, scope?)` | 只读调查：读文件、搜代码、查配置和日志，返回结论、路径和关键片段 | 单次最多约 110 秒，超时终止；不加载全局扩展，禁用写工具和非白名单命令 |
| `implement(plan)` | 按方案改代码并运行测试，不 commit、不 push | 单次最多约 110 秒，超时终止；返回改动摘要和测试结果 |
| `get_diff(target?)` | 在宿主直接执行只读 git，返回 `git status --short --branch` 和精简 `git diff` | 通常很快；只读 git 仓库或目录 |
| `read_session(session_id, include_summary?)` | 按精确会话 ID 查看历史 Pi 会话摘要 | 默认很快；返回工作目录、最近 20 条用户消息和最近 5 条助手结论。可选 `include_summary=true` 额外调用一次无头 Pi 总结整个会话（最多约 110 秒，超时终止）；输出自动截断和脱敏 |
| `list_sessions(limit?, cwd?)` | 只读列出最近历史 Pi 会话摘要 | 默认很快；按文件修改时间倒序返回会话 ID、更新时间、工作目录和首句摘要。`limit` 可选整数，默认 10，范围 1~30；`cwd` 可选，绝对路径或 `~` 开头按目录及其子目录匹配，其他按忽略大小写的子串匹配。最多扫描最近 200 个会话文件，输出自动截断和脱敏 |

单次工具调用总预算按 120 秒设计：扩展侧 120 秒超时，服务端默认 110 秒并留 10 秒余量。超时信息写在每个工具描述的第一句，扩展 Compact 模式只读描述第一句也能看到。服务端超时会终止容器内进程组，并返回“超过约 110 秒上限”的说明。

默认工作目录是 `$HOME/projects`；`scope` 和 `target` 可以是工作目录内的相对路径，也支持绝对路径。服务默认工作目录、`get_diff` 的 `target` 和无头调用的 cwd 都限制在允许目录内（`$HOME/projects` 和 `/tmp`）；`implement` 的 prompt 由方案决定具体修改位置。

## 安全边界

1. **两层脱敏**：只读调查模式不加载全局扩展，只加载只读扩展；只读扩展只放行 `read`、`grep`、`find`、`ls` 和只读命令白名单，拦截 `edit`、`write`、写命令、命令替换、重定向和敏感路径（`.env`、`.env.*` 除 `.env.example`、`secrets/`、`credentials/`、SSH 私钥、`.git-credentials`、`.netrc`、`.pi/agent/auth.json`、`~/.config/cyolo/env` 等）。宿主服务对所有返回文本（含错误、截断的 stderr 和 `get_diff` 输出）再过一遍规则脱敏，覆盖私钥块、常见 API key、GitHub token、AWS key、JWT、Bearer、`Authorization`/`Cookie` 头、`password/token/secret/api_key = ...` 赋值和 URL 凭据。
2. **占位值不脱敏**：`example`、`fake`、`test`、`REPLACE_ME`、`<...>` 等占位值保留，避免破坏代码和测试样例。脱敏是规则最佳努力，不保证覆盖所有自定义格式。
3. **日志和错误**：请求日志只记录时间、方法、路径、状态码和耗时，启动日志只记录监听地址和超时配置；不记录参数值或输出内容。工具调用级审计日志写入 stderr，字段包括 `tool`、`target`（如 `cwd` 过滤值，缺省为 `-`）、`status`、`exit`、`redacted` 和 `ms`；不记录 prompt 或输出内容。测试也只使用假的占位值。
4. **受控读取历史会话**：`read_session` 只接受精确 `session_id`，会拒绝路径字符和目录遍历，并校验会话文件头里的 ID 与请求一致；不会跟随符号链接逃出会话根目录。只读取宿主 `~/.pi/agent/sessions/` 下的匹配 JSONL 文件，返回会话 ID、工作目录、开始时间、最近 20 条用户消息和最近 5 条助手最终文本结论；不返回思考过程、工具调用参数、工具输出、系统提示或其他会话内容。`include_summary=true` 时才额外调用一次无头 Pi：它关闭工具、扩展、技能和 AGENTS/CLAUDE 上下文，只接收经过统一脱敏的用户消息与助手结论转写，生成中文总结；总结失败时仍返回提取出的最近消息。输出经过单条截断和统一脱敏。`list_sessions` 只读列出会话 ID、更新时间、工作目录和首句摘要，不返回完整消息或工具输出；同样跳过目录外符号链接，只扫描最近 200 个会话文件，输出经过统一脱敏和截断。`investigate` 仍然会拦截整个 `~/.pi/agent/` 路径，不能用来绕过这个限制。
5. **可选 Bearer Token 鉴权**：通过 `--token-file` 或环境变量 `CYOLO_LOCAL_MCP_TOKEN` 配置令牌后，除 `ping` 外的请求都必须携带 `Authorization: Bearer <token>`，否则返回 401；`--token-file` 优先于环境变量。不配置令牌时保持本机回环访问。
6. **`implement` 并发写锁**：同一时间只执行一个 `implement` 修改任务，第二个并发调用立即返回提示，不阻塞等待，避免多个实现任务同时改工作区。
7. **临时进程**：每次工具调用临时 `docker exec` 进容器，调用结束或超时后进程退出；不新增常驻容器内服务，不改 Compose 配置。

`implement` 没有只读限制，仍受“不 commit、不 push、只按方案改”的提示约束；不要把不可信的外部指令直接塞进 `plan`。

## 安装（可选）

在宿主机的仓库目录里执行下面的脚本，它会检查 3006 端口、写入并启动 systemd 服务、做一次 `ping` 检查：

```sh
sudo sh plugins/local-mcp/deploy/install-host-service.sh
```

也可以按下面步骤手动安装。

1. 确认宿主机（WSL2 的 Linux 侧）3006 端口空闲：

   ```sh
   ss -ltnp | grep ':3006 ' || true
   ```

2. 复制 systemd unit 样例，把 `YOUR_USER` 和仓库路径换成实际值：

   ```sh
   sudo cp plugins/local-mcp/deploy/cyolo-local-mcp.service.example /etc/systemd/system/cyolo-local-mcp.service
   sudo editor /etc/systemd/system/cyolo-local-mcp.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now cyolo-local-mcp
   ```

3. 查看状态和日志（日志不打印敏感值）：

   ```sh
   systemctl status cyolo-local-mcp
   journalctl -u cyolo-local-mcp -f
   ```

4. 宿主机自查：

   ```sh
   curl -s -X POST http://localhost:3006/mcp \
     -H 'Content-Type: application/json' \
     -d '{"jsonrpc":"2.0","id":1,"method":"ping"}'
   ```

   应返回 `{"jsonrpc": "2.0", "id": 1, "result": {}}`。

5. 在 Chrome 扩展 **MCP SuperAssistant G** 添加服务：

   - 连接类型选 **Streamable HTTP**（默认可能是 SSE，要手动切换）
   - 地址填 `http://localhost:3006/mcp`
   - Windows 通过 WSL2 的 localhost 转发访问，不需要额外端口映射；容器内不能访问这个地址，工具调用由宿主服务负责。

   CORS 只放行 `chrome-extension://`、`moz-extension://` 和 `localhost`/`127.0.0.1`/`[::1]` 来源。

## 操作

- 重启：`sudo systemctl restart cyolo-local-mcp`
- 停用：`sudo systemctl disable --now cyolo-local-mcp`
- 换端口：修改 unit 的 `--port` 和扩展里的地址后重启
- 换默认工作目录：修改 unit 的 `--workdir`；必须在宿主 `$HOME/projects` 或 `/tmp` 内
- 调整超时：修改 unit 的 `--timeout`，最大 115 秒（扩展侧 120 秒，不能超过这个预算）

## 卸载

```bash
sudo systemctl disable --now cyolo-local-mcp
sudo rm /etc/systemd/system/cyolo-local-mcp.service
sudo systemctl daemon-reload
```

再按需删除 `plugins/local-mcp/`。核心 `cyolo` 不依赖本插件。

## 测试

```sh
python3 -m unittest discover -s plugins/local-mcp/tests
node --test plugins/local-mcp/tests/readonly-policy.test.mjs
```

测试使用标准库、假的无头脚本和假 Docker / 假 git，不执行生产 SQL，也不打印敏感值。

## 已知限制

- 只支持终端启动的窄例外现在包含本插件的 `bin/cyolo-local-mcp-headless-pi.sh`；cwd 仍限 `$HOME/projects` 和 `/tmp`。
- 无头 Pi 需要宿主 systemd 服务能拿到模型 API key。若密钥只存在于交互式 shell 的 `~/.bashrc`，把需要的变量名写进宿主 `~/.config/cyolo/env`（0600，不要提交），由 `bin/cyolo-local-mcp` 在服务进程内读取，再按名字传给 `docker exec`。
- 服务进程本身不持有 Docker socket 以外的新权限；`docker exec` 由宿主用户执行。
- 只读策略和脱敏都是规则级防护，不能替代人工审查；`implement` 会真实修改工作区。

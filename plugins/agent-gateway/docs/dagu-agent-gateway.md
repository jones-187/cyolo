# Dagu 受限调度网关

宿主机跑 Dagu 管调度和运行历史。外层是 `cyolo-agent-gateway`，只给容器里的 `pi` 提供一次性或周期任务预约、状态和日志查询、停用、取消与删除。容器不挂 Docker socket，也不持有 Dagu API key。

## 已核实环境

- Dagu 版本：`2.31.1`（`dagu version` 输出 `2.31.1`）。
- 二进制安装包：`dagu_2.31.1_linux_amd64.tar.gz`，sha256 `883c77a59b7bf050787b440e1d42ad928cd9dc180b8e64b546c5d8fe33854cfc`，与 GitHub release 页面一致。
- 当前二进制放在 `PATH` 中。系统级 systemd unit 安装后改用 `/usr/local/bin/dagu`。
- Dagu 监听 `127.0.0.1:8080`，只允许本机网关访问。
- 网关监听 `172.18.0.1:8765`，容器通过 `host.docker.internal:8765` 访问。
- 宿主状态目录：本机位于用户 XDG 状态目录下，下文用“状态目录”表示（未设置 `XDG_STATE_HOME` 时位于家目录的 `.local` 目录内）。
- Dagu 数据目录：状态目录/dagu/（`DAGU_HOME`）。
- 网关专用目录：状态目录/cyolo-agent-gateway/（`0700`），容器不挂载。
- 任务自身读写目录：仓库下 `runtime/agent-gateway/`，已被 `.gitignore` 忽略。

## 目录与口令

本插件目录里的 `gateway/config.example.json` 和 `deploy/*.example` 使用占位路径，部署时按宿主实际路径填写，不进仓库。

宿主专用文件，不进仓库、不进日志：

| 路径 | 用途 |
| --- | --- |
| `状态目录/dagu/config.yaml` | Dagu 配置：监听地址、内置认证；网关走 `/start`，不依赖队列限流 |
| `状态目录/dagu/admin-password.txt` | Dagu 管理员初始密码（`0600`） |
| `~/.config/cyolo/env` | 宿主共享环境文件：静态密钥、ITL 密钥和代理当前快照，按注释块分区（`0600`）；`~/.bashrc` 和 Dagu `dotenv` 都读它 |
| `状态目录/cyolo-agent-gateway/config.json` | 网关配置（`0600`） |
| `状态目录/cyolo-agent-gateway/token` | 容器调网关的 Bearer token（`0600`），宿主入口读取后按环境变量透传，不挂载 |
| `状态目录/cyolo-agent-gateway/dagu-api-key` | 网关调 Dagu 的 API key（`0600`，服务账号 `agent-gateway`，只允许 `rest_api`） |
| `状态目录/cyolo-agent-gateway/index.json` | 网关轻量索引与状态机（`0600`） |
| `状态目录/cyolo-agent-gateway/prompts/<id>.txt` | 任务 prompt 文件（`0600`） |

索引和 prompt 放在宿主专用目录，是因为仓库挂载对容器可写。任务内容只通过标准输入送入容器，容器不需要看到这些文件。

## HTTP 接口

除 `/v1/health` 外都要求 `Authorization: Bearer <token>`。只操作固定一次性 DAG `agent-once`、旧 `agent-once-<id>` 或 `agent-cron-<id>` 任务，不接收调用方指定的 DAG 名。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/v1/health` | 存活检查，不返回敏感信息 |
| `POST` | `/v1/tasks` | 创建任务，请求体只允许 `prompt`、可选的 `profile` 和可选的 `schedule` |
| `GET` | `/v1/tasks` | 列表，合并网关索引和 Dagu 运行状态 |
| `GET` | `/v1/tasks/{id}` | 详情 |
| `GET` | `/v1/tasks/{id}/runs` | 查询运行历史，支持 `limit`（1-100，默认 20）和 `cursor`；一次性任务只返回自己的运行 |
| `GET` | `/v1/tasks/{id}/log` | 查询指定运行或最近一次运行的 `stdout` / `stderr`，可用 `?run_id=` 指定历史运行 |
| `DELETE` | `/v1/tasks/{id}` | 删除任务；运行中返回 409，需先取消 |
| `POST` | `/v1/tasks/{id}/disable` | 仅周期任务：调 Dagu `suspend`，状态标 `disabled`；一次性任务返回 409 `not_supported` |
| `POST` | `/v1/tasks/{id}/cancel` | 运行中 `stop`，排队中 `dequeue`；周期任务随后 `suspend`，一次性任务不影响共享 DAG |

`profile` 初版只有 `pi-default`。

- 不传 `schedule`：创建一次性任务。所有一次性任务复用固定 DAG `agent-once`，每次以唯一 `dagRunId` 通过 `POST /v1/dags/agent-once/start`（`singleton: false`）触发；模板用运行环境里的 `DAG_RUN_ID` 从 `prompts/<run_id>.txt` 读取 prompt。任务状态经 `triggered` 进入 `running` / `succeeded` / `failed`。`/start` 直接启动运行，多个一次性运行并行执行，不排队，也不受 Dagu 队列 `max_concurrency` 限制。
- 传 `schedule`：创建周期任务 `agent-cron-<id>`，DAG YAML 带顶层 `schedule` 字段，由 Dagu 调度器按 cron 时间触发。创建时不立即触发，任务状态是 `scheduled`。
- `schedule` 只接受 5 段数字 cron：分钟、小时、日期、月份、星期。支持 `*`、列表、范围和步长；星期范围是 0-6（0 是周日）；不支持 `@daily`、英文月份或星期名。校验失败返回 400。时区使用宿主系统时区。
- 周期任务的 `state` 在 `scheduled`、`disabled`、`cancelled` 之间变化；某次运行失败只反映在 `run_status`，不会停掉调度。
- 一次性任务的 DAG 定义只有 `agent-once` 一个；旧版本创建的 `agent-once-<id>` 任务仍可查询、取消和看日志，但不影响新任务。
- 一次性任务取消只停止或移除本次运行，不会对共享 `agent-once` 执行 `suspend`。
- 删除任务：`DELETE /v1/tasks/{id}`。运行中返回 409 `task_active`，需要先取消并等待运行停止。一次性任务只删除自己的运行记录，共享的 `agent-once` 和其他一次性任务不受影响；旧的 `agent-once-<id>` 会删除自己的运行记录和旧 DAG。周期任务停用调度，删除全部运行记录和 `agent-cron-<id>` DAG。删除同时清理 prompt 文件和任务索引，不可恢复。
- 列表和详情包含 `kind`（`once` 或 `periodic`）、`schedule`（一次性任务为 `null`）、`run_id` 和最近一次的 `run_status`。
- 失败状态是 `failed`，不自动重试。
- `GET /v1/tasks/{id}/runs` 返回 `task_id`、`kind`、`runs` 和 `next_cursor`。每个运行包含 `run_id`、`run_status`、`started_at`、`finished_at`。周期任务按 Dagu 的顺序返回历史运行，最新在前；`limit` 控制每页数量，`next_cursor` 非空时把它作为 `cursor` 查询下一页。一次性任务只有一次运行，接口只返回它自己的那一条，不会带出共享 `agent-once` 的其他运行。
- `GET /v1/tasks/{id}/log` 通过 Dagu API 读取步骤 `wake_pi` 的日志：`stdout` 和 `stderr` 各自最多最后 200 行、最多 2 万字符；`truncated` 标记是否截断。不传 `run_id` 时读取最近一次运行；传 `?run_id=<run_id>` 时读取指定历史运行。一次性任务只能查自己的运行，传其他任务的运行 ID 返回 404 `run_not_found`；周期任务传不存在的运行 ID 也返回 404 `run_not_found`；还没有任何运行时返回 404 `no_run`。

## 安全防线

- Dagu 执行步骤时会清空宿主环境变量，只传递 DAG 和步骤显式声明的变量。模板用顶层 `dotenv` 指向宿主 `~/.config/cyolo/env`，再由无头脚本复用共享黑名单把非黑名单变量按名字传入容器；环境文件的值不写入 DAG YAML。
- 网关创建任务前检查 `dagu_env_file` 存在且可读。Dagu 遇到缺失或格式错误的 dotenv 文件会静默跳过，不能靠它报错。
- Dagu 文档明确说明变量值不做 shell 转义。DAG 模板里不出现 prompt 内容，只出现固定路径和网关生成的 `id`。
- 网关把 prompt 写成 `0600` 文件。Dagu 步骤在宿主机用 `< 文件` 重定向，经 `docker exec -i` 的标准输入送入容器。
- 步骤命令固定调用 `plugins/agent-gateway/bin/cyolo-headless-pi.sh --workdir <允许目录>`，标准输入来自 prompt 文件。
- 无头脚本和 `bin/cyolo` 共用 `scripts/cyolo_env.sh`：按环境变量名透传，排除同一份运行时黑名单。`--env` 只带变量名，值不进入主机进程列表。
- 网关 token 由宿主入口从 `0600` 文件读入 `CYOLO_AGENT_GATEWAY_TOKEN`，和模型 key 一样按环境变量透传进容器，不挂载文件，也不写入容器配置。
- 网关调用 Dagu 用服务账号 key，只开 `rest_api`。容器只拿到网关 token。
- 容器环境继承了 Docker 注入的代理变量，默认会拦截访问宿主机的请求。Skill 示例统一带 `--noproxy '*'`；本地覆盖 compose 里也设置了包含 `host.docker.internal` 和 `172.18.0.1` 的 `NO_PROXY`。
- prompt 经代理环境变量访问模型接口。`HTTP_PROXY`、`HTTPS_PROXY`、`http_proxy`、`https_proxy`、`ALL_PROXY` 当前快照也放在共享环境文件的独立注释块里，模板会把它们传给容器。它们是静态快照；WSL 主机 IP 变化后需要更新，或改用动态 Helper。`NO_PROXY` 不传给容器，由 compose 配置决定。

## 本地挂载规则

- 本地专用的宿主机路径挂载只写 `pi/docker-compose.override.yml`，不提交；跨机器通用挂载才写 `pi/docker-compose.yml`。
- 只挂必要的最小子目录，优先只读。不要挂整个宿主 Dagu 状态目录，因为里面包含管理员密码和 API key，也不要挂 `~/.config/cyolo/env`。
- 网关任务失败原因优先通过 `GET /v1/tasks/{id}/log` 查询，不需要挂载宿主日志目录。
- 如果本机确实需要容器内直接读 Dagu 日志，可在本地 override 只读挂载 `状态目录/dagu/logs`，改完重建容器。
- 其他本地服务同理：只读挂载日志或导出目录，不挂含密钥的状态目录。

## 与 cyolo 的冲突和互斥

- `AGENTS.md` 已写入窄例外：只允许可选插件 `agent-gateway` 用无头 `pi -p --no-session`，cwd 限 `$HOME/projects` 和 `/tmp`。
- `cyolo pi --build` 发现容器里有任何 `pi` 进程都会拒绝，包括网关任务。
- `cyolo clean` 会向全部 `pi` 进程发 SIGTERM，包括网关任务。
- 互斥没有在 `bin/cyolo` 里加检查，只做文档和 Skill 提示；`bin/cyolo` 只改为共用环境变量逻辑并加载可选插件钩子。执行前先看 `/v1/tasks` 有没有 `running`。
- 网关的无头调用绕过 `bin/cyolo` 的版本检查。宿主 Pi 升级后要及时重建容器。

## 部署步骤

1. 安装二进制并启动服务（当前已完成用户目录安装，系统目录和 unit 需要输入密码执行）：

```sh
# 先停掉冒烟用的后台进程，避免端口被占用
pkill -f 'dagu start-all --dagu-home' || true
pkill -f 'gateway/server.py --config' || true

sudo install -m 0755 /path/to/dagu /usr/local/bin/dagu
sudo cp plugins/agent-gateway/deploy/dagu.service.example /etc/systemd/system/dagu.service
sudo cp plugins/agent-gateway/deploy/cyolo-agent-gateway.service.example /etc/systemd/system/cyolo-agent-gateway.service
# unit 里的 YOUR_USER 和仓库路径要换成实际值；%h 由 systemd 解析为 User 的家目录
sudo systemctl daemon-reload
sudo systemctl enable --now dagu cyolo-agent-gateway
```

2. 把 `plugins/agent-gateway/deploy/dagu.service.example` 和 `plugins/agent-gateway/deploy/cyolo-agent-gateway.service.example` 分别复制为：

```text
/etc/systemd/system/dagu.service
/etc/systemd/system/cyolo-agent-gateway.service
```

不启用 linger：系统级 systemd 服务以 `User=jones` 运行，不需要用户级服务。

3. WSL2 开机自启属于运维前提。Windows 重启后 WSL 发行版不会自动运行，需要 Windows 计划任务在登录时拉起 WSL 和 systemd。

4. 本地覆盖配置 `pi/docker-compose.override.yml` 只加了 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL`，重建容器后生效。网关 token 走环境变量透传，不需要挂载，也不需要为了 token 重建容器。

5. 安装 Skill（使用 `npx skills`，复制到全局技能目录）：

```sh
npx skills add ./plugins/agent-gateway/skills/agent-schedule -g
```

## 已验证的接口事实（Dagu 2.31.1）

- 创建 DAG：`POST /api/v1/dags`，请求体 `{"name": "...", "spec": "YAML"}`。
- 停用调度：`POST /api/v1/dags/{fileName}/suspend`，请求体 `{"suspend": true}`。
- 触发：`POST /api/v1/dags/{fileName}/start`，支持 `dagRunId`、`singleton`、`labels`。
- 运行详情：`GET /api/v1/dag-runs/{name}/{runId}`；步骤日志：`.../steps/{step}/log?stream=stdout`。
- 排队取消：`GET /api/v1/dag-runs/{name}/{runId}/dequeue`（接口方法就是 GET）。
- 运行列表：`GET /api/v1/dags/{fileName}/dag-runs`，最新在前，支持 `limit`（1-100，默认 30）和 `cursor`，返回 `dagRuns` 和 `nextCursor`。
- 删除运行：`DELETE /api/v1/dag-runs/{name}/{runId}`，成功返回 204；删除不存在的运行也返回 204。
- 删除 DAG：`DELETE /api/v1/dags/{fileName}`，成功返回 204，不会自动删除该 DAG 的运行记录。
- API 的 DAG 名约束为 `^[a-zA-Z0-9_-]+$`。

## 冒烟记录（2026-12-21）

- 纯标准输入调用：`docker exec -i ... pi -p --no-session < prompt.txt` 输出 `SMOKE_OK`，退出码 0，耗时约 2.6 秒。未使用 `@文件` 兜底。
- 首次调用曾失败：容器默认代理指向不可达的 `172.17.48.1:7890`。补传宿主代理变量后正常，模板已包含这些变量。
- 网关创建任务 `agent-once-b8fe3ca073d9`，状态 `running` → `succeeded`。
- `pi` 在容器内写出 `runtime/agent-gateway/smoke.log`，内容为 `smoke-task-ok`。
- Dagu 运行日志包含 `SMOKE_TASK_OK`；DAG spec 和运行参数里没有 prompt 内容。
- 调 `disable` 返回 `disabled`，Dagu `suspended=true`；再次 `disable` 仍成功。运行历史仍可查，最新状态 `succeeded`。
- 网关没有重新触发接口，尝试 `/v1/tasks/{id}/start` 返回 404。
- 容器内访问网关：健康检查 200，无 token 创建任务返回 401，带 token 列表返回 200。
- 单元测试：`python3 -m unittest discover -s plugins/agent-gateway/tests` 37 项通过。
- 历史运行接口：临时 Dagu 实例验证，周期任务可用 `limit` 和 `cursor` 分页，`?run_id=` 能读取旧运行日志；一次性任务传其他任务运行 ID 返回 404。
- 删除接口：临时 Dagu 实例验证，运行中删除返回 409；一次性任务删除后运行 404，共享 `agent-once` 仍在；周期任务删除后运行和 DAG 都 404。

## 尚未完成

- 系统级 systemd unit 尚未写入 `/etc/systemd/system/`，需要输入 sudo 密码。
- 当前 Dagu 和网关以 `nohup` 后台进程运行，重启后需要 systemd 接管。
- 模板已改为调用 `plugins/agent-gateway/bin/cyolo-headless-pi.sh`；需要 `sudo systemctl restart cyolo-agent-gateway` 后复跑一次冒烟。
- 容器级 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL` 要重建容器后生效；不重建也能用，Skill 自带 `--noproxy '*'` 和默认地址。
- 未在 systemd 环境下重跑一次冒烟。
- 未验证：周期任务真实触发一次、重复创建同名 DAG 的返回码、取消真实运行中任务的端到端效果、WSL2 开机自启。

# Dagu 受限调度网关

宿主机跑 Dagu 管调度和运行历史。外层是 `cyolo-agent-gateway`，只给容器里的 `pi` 提供一次性、延时一次性或周期任务预约、状态和日志查询、停用、取消与删除。容器不挂 Docker socket，也不持有 Dagu API key。

## 已核实环境

- Dagu 版本：`2.31.1`（`dagu version` 输出 `2.31.1`）。
- 二进制安装包：`dagu_2.31.1_linux_amd64.tar.gz`，sha256 `883c77a59b7bf050787b440e1d42ad928cd9dc180b8e64b546c5d8fe33854cfc`，与 GitHub release 页面一致。
- 当前二进制放在 `PATH` 中。系统级 systemd unit 安装后改用 `/usr/local/bin/dagu`。
- Dagu 监听 `127.0.0.1:8080`，只允许本机网关访问。
- 网关监听 `172.18.0.1:8765`，容器通过 `host.docker.internal:8765` 访问。
- 系统级 `dagu.service` 和 `cyolo-agent-gateway.service` 已启用并运行；网关代码改动后重启 `cyolo-agent-gateway.service` 生效。
- 宿主状态目录：本机位于用户 XDG 状态目录下，下文用“状态目录”表示（未设置 `XDG_STATE_HOME` 时位于家目录的 `.local` 目录内）。
- Dagu 数据目录：状态目录/dagu/（`DAGU_HOME`）。
- 网关专用目录：状态目录/cyolo-agent-gateway/（`0700`），容器不挂载。
- 任务专用工作目录：推荐 `$HOME/projects/agent-tasks`（容器内同路径）；其中 `AGENTS.md` 放灵活要求，`runs/` 放运行产物；`pi-default` 的 `cwd`、`host_workdir` 和 `runtime_dir` 指向它。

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
| `工作目录/AGENTS.md` | 专用 Pi 工作目录的通用约定和灵活要求，推荐放在 `$HOME/projects/agent-tasks/AGENTS.md` |

索引和 prompt 放在宿主专用目录，是因为仓库挂载对容器可写。任务内容只通过标准输入送入容器，容器不需要看到这些文件。

## HTTP 接口

除 `/v1/health` 外都要求 `Authorization: Bearer <token>`。只操作立即一次性 DAG `agent-once`、旧 `agent-once-<id>`、延时一次性 DAG `agent-once-<任务 id>` 或周期任务 `agent-cron-<slug>` / `agent-cron-<id>`，不接收调用方指定的 DAG 名。

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/v1/health` | 存活检查，不返回敏感信息 |
| `GET` | `/v1/profiles` | 返回 profile 名称、模板和工作目录，不返回密钥或其他配置 |
| `POST` | `/v1/tasks` | 创建任务，请求体只允许 `prompt`、`profile`、`schedule`、`run_at`、`name`、`slug`、`description`、`workday_only` |
| `GET` | `/v1/tasks` | 列表，合并网关索引和 Dagu 运行状态 |
| `GET` | `/v1/tasks/{id}` | 详情 |
| `PATCH` | `/v1/tasks/{id}` | 修改周期任务的 `prompt`、`name`、`description`、`schedule`、`workday_only` |
| `GET` | `/v1/tasks/{id}/runs` | 查询运行历史，支持 `limit`（1-100，默认 20）和 `cursor`；立即一次性任务只返回自己的运行 |
| `GET` | `/v1/tasks/{id}/log` | 查询指定运行或最近一次运行的 `stdout` / `stderr`，可用 `?run_id=` 指定历史运行 |
| `GET` | `/v1/tasks/{id}/prompt` | 返回任务当前 prompt 原文 `{task_id, prompt}`，不需要任务跑过 |
| `POST` | `/v1/tasks/{id}/run` | 仅周期任务：立即触发一次运行；一次性任务（含延时一次性）返回 409 `not_supported` |
| `DELETE` | `/v1/tasks/{id}` | 删除任务；运行中返回 409，需先取消 |
| `POST` | `/v1/tasks/{id}/disable` | 仅周期任务：调 Dagu `suspend`，状态标 `disabled`；一次性任务（含延时一次性）返回 409 `not_supported` |
| `POST` | `/v1/tasks/{id}/cancel` | 运行中 `stop`，排队中 `dequeue`；周期任务随后 `suspend`；立即一次性任务不影响共享 DAG；延时一次性任务未触发时删除独立 DAG |

`profile` 初版只有 `pi-default`；其 `cwd` 应配置为专用 Pi 工作目录，见下面“专用工作目录与 AGENTS.md”。`GET /v1/profiles` 按名称排序返回 `profiles` 数组，每项只有 `name`、`template`、`cwd`；技能在创建任务前用它找到 `pi-default.cwd`，再读取该目录的 `AGENTS.md`。

- 可选字段 `name`（1-60 字符）、`description`（1-200 字符）和 `slug`（1-20 个小写字母、数字或连字符，不能以连字符开头或结尾）。字段不能包含换行或控制字符；`description` 说明任务用途和原因，会写进 DAG YAML 并显示在 Dagu UI，不能放密钥。
- 周期任务有 `slug` 时 DAG 名是 `agent-cron-<slug>`；每次定时运行沿用同一个 DAG 名，只更换 `run_id`。同一个 `slug` 已被其他周期任务使用时返回 409 `slug_conflict`，需先删除旧任务。没有 `slug` 时 DAG 名是 `agent-cron-<任务 id>`。DAG 的 `description` 写成 `name：description`；没传 `description` 时只写 `name`。立即一次性任务仍共用 `agent-once`，DAG description 固定为 `cyolo 网关一次性任务`，任务名称和描述保存在网关索引里；延时一次性任务有自己的 DAG，description 与周期任务规则相同。
- 列表和详情包含 `name`、`slug`、`description`。旧任务没有这些字段时显示默认名称。
- 不传 `schedule` 也不传 `run_at`：创建立即执行的一次性任务。所有立即一次性任务复用固定 DAG `agent-once`，每次以唯一 `dagRunId` 通过 `POST /v1/dags/agent-once/start`（`singleton: false`）触发；模板用运行环境里的 `DAG_RUN_ID` 从 `prompts/<run_id>.txt` 读取 prompt。任务状态经 `triggered` 进入 `running` / `succeeded` / `failed`。`/start` 直接启动运行，多个一次性运行并行执行，不排队，也不受 Dagu 队列 `max_concurrency` 限制。
- 传 `run_at`：创建延时一次性任务。`run_at` 与 `schedule` 不能同时传；格式是带时区偏移或 `Z` 的 RFC 3339 时间，秒固定为 `00`，且必须晚于当前时间，例如 `2099-12-24T09:15:00+08:00`。每个任务使用独立 DAG `agent-once-<任务 id>`，DAG YAML 的顶层 `schedule` 是只有一个 `at` 条目的列表；Dagu 调度器到点只触发一次并标记已消费。prompt 固定从 `prompts/<任务 id>.txt` 读取。创建后状态是 `scheduled`，触发前没有 `run_id`；触发后网关从该 DAG 的运行记录读取 `run_id` 和状态，任务状态进入 `running` / `succeeded` / `failed`。
- 传 `schedule`：创建周期任务，DAG YAML 带顶层 `schedule` 字段，由 Dagu 调度器按 cron 时间触发。创建时不立即触发，任务状态是 `scheduled`。
- `schedule` 只接受 5 段数字 cron：分钟、小时、日期、月份、星期。支持 `*`、列表、范围和步长；星期范围是 0-6（0 是周日）；不支持 `@daily`、英文月份或星期名。校验失败返回 400。时区使用宿主系统时区。
- 周期任务必须传布尔字段 `workday_only`，缺失或不是布尔值返回 400；一次性任务（含延时一次性）传这个字段返回 400。`true` 表示只在国务院规定的法定工作日运行：DAG 在唤醒 pi 前调用 `bin/cyolo-workday-check`，按中国标准时间判断当天，周末和法定节假日打印跳过原因并 `exit 0`，不启动 pi；调休补班的周末照常运行。脚本缺文件或执行失败时落回继续运行，避免误跳过工作日。`false` 表示按 cron 原样运行，DAG 里不出现判断片段。网关只能跳过、不能补跑，要工作日语义就写每天 cron 再靠 `workday_only` 过滤；cron 写 `1-5` 在调休补班周末不会触发。
- 周期任务的 `state` 在 `scheduled`、`disabled`、`cancelled` 之间变化；某次运行失败只反映在 `run_status`，不会停掉调度。
- `POST /v1/tasks/{id}/run` 立即触发一次周期任务运行，不改变 `schedule`、`state` 或调度开关；调用 Dagu `/start`（`singleton: false`），返回包含新 `run_id` 和 `run_status` 的任务视图。一次性任务（含延时一次性）不支持，返回 409 `not_supported`。手动触发的运行和定时运行一样记录在 `/runs` 和 `/log?run_id=` 里，也同样经过 `workday_only` 判断。
- 修改任务：`PATCH /v1/tasks/{id}`，仅周期任务支持，一次性任务（含延时一次性）返回 409 `not_supported`。请求体只允许 `prompt`、`name`、`description`、`schedule`、`workday_only`，至少提供一个字段；未知字段返回 400，`slug` 和 `profile` 不能改。`prompt` 校验规则同创建，先写临时文件再原子替换 `prompts/<id>.txt`，文件权限保持 `0600`，下次运行生效，任务运行中也可以修改。修改 `name`、`description`、`schedule` 或 `workday_only` 时重新渲染 DAG 定义并调用 Dagu 更新接口；如果任务最近一次运行处于排队或运行中，返回 409 `task_active`。任务处于 `disabled` 或 `cancelled` 时，更新 DAG 后重新设置 `suspend`，保持停用。返回更新后的任务视图，任务 id、`slug`、DAG 名和运行历史不变。
- 立即一次性任务的 DAG 定义只有 `agent-once` 一个；旧版本创建的 `agent-once-<id>` 任务仍可查询、取消和看日志，但不影响新任务。
- DAG 顶层标签：所有 DAG 只带固定低基数标签 `agent-task`，一次性任务（共享 `agent-once` 和各自独立的 `agent-once-<id>`）带 `agent-once`，周期任务带 `agent-periodic`。不把任务 id 写进 DAG 顶层标签，因为 Dagu UI 的标签下拉会列出每个不同取值，逐任务值会把下拉塞满；任务 id 仍在 DAG 名和网关索引里。立即一次性任务启动时不再追加运行级标签，Dagu 会自动把 DAG 标签记在运行上，且立即一次性任务的 `run_id` 就是任务 id。Dagu UI 的 Workflows 页支持按标签过滤，`agent-once` 只看一次性任务，`agent-periodic` 只看周期任务，`!agent-once` 可反选；REST API `GET /api/v1/dags?labels=` 和 `dagu history --labels` 支持同样语法（逗号 AND、`!` 取反、`*`/`?` 通配）。
- Dagu 的 `Active only`（API `active=true`）只返回未 suspend 且带 schedule 或 restart policy 的 DAG。立即一次性任务共享无调度的 `agent-once`，完成后自动不出现在该视图。延时一次性任务进入终态（成功、失败等）后，网关会更新它的 DAG 定义去掉 `at` 调度；运行历史、prompt 和标签保留，DAG 在普通列表和标签筛选中仍可见但不再出现在 `Active only` 视图。该更新失败时任务状态不变，查询结果的 `dagu_error` 会带上失败原因，下次查询会重试。
- 立即一次性任务取消只停止或移除本次运行，不会对共享 `agent-once` 执行 `suspend`。延时一次性任务取消时，如果还没触发，会先 `suspend` 再删除自己的 DAG，避免以后恢复调度或调度器重启时补跑；如果已经触发，会停止或移除本次运行并 `suspend`，保留运行历史。
- 删除任务：`DELETE /v1/tasks/{id}`。运行中返回 409 `task_active`，需要先取消并等待运行停止。立即一次性任务只删除自己的运行记录，共享的 `agent-once` 和其他一次性任务不受影响；旧的 `agent-once-<id>` 会删除自己的运行记录和旧 DAG。延时一次性任务停用调度，删除自己的全部运行记录和独立 DAG。周期任务停用调度，删除全部运行记录和它自己的周期 DAG。删除同时清理 prompt 文件和任务索引，不可恢复。
- 删除周期任务后，如果再用同一个 `slug` 创建新任务，网关会在创建 DAG 后显式设置 `suspend: false`，解除 Dagu 可能保留的同名 DAG 暂停状态。
- 列表和详情包含 `name`、`slug`、`description`、`kind`（`once` 或 `periodic`）、`schedule`、`run_at`、`workday_only`、`run_id` 和最近一次的 `run_status`。`schedule` 只在周期任务有值；`run_at` 只在延时一次性任务有值，立即一次性任务和周期任务为 `null`；`workday_only` 只在周期任务有值，一次性任务和本次改动前创建的旧周期任务为 `null`。
- 延时一次性任务的 DAG description 写成 `name：description`，没传 `description` 时只写 `name`；立即一次性任务的 DAG description 固定为 `cyolo 网关一次性任务`。
- 失败状态是 `failed`，不自动重试。
- `GET /v1/tasks/{id}/runs` 返回 `task_id`、`kind`、`runs` 和 `next_cursor`。每个运行包含 `run_id`、`run_status`、`started_at`、`finished_at`。周期任务和延时一次性任务按 Dagu 的顺序返回历史运行，最新在前；`limit` 控制每页数量，`next_cursor` 非空时把它作为 `cursor` 查询下一页。立即一次性任务只有一次运行，接口只返回它自己的那一条，不会带出共享 `agent-once` 的其他运行。
- `GET /v1/tasks/{id}/log` 通过 Dagu API 读取步骤 `wake_pi` 的日志：`stdout` 和 `stderr` 各自最多最后 200 行、最多 2 万字符；`truncated` 标记是否截断。`wake_pi` 的 `stdout` 开头会打印本次运行的提示词原文，包在 `===== 提示词 =====` 和 `===== 输出 =====` 两行之间，之后是 pi 输出；内容被截断时提示词可能落在被截掉的部分，完整原文可在 Dagu 界面查看该运行日志。不传 `run_id` 时读取最近一次运行；传 `?run_id=<run_id>` 时读取指定历史运行。立即一次性任务只能查自己的运行，传其他任务的运行 ID 返回 404 `run_not_found`；延时一次性任务和周期任务传不存在的运行 ID 也返回 404 `run_not_found`；延时一次性任务还没到时间或还没有任何运行时返回 404 `no_run`。
- `GET /v1/tasks/{id}/prompt` 返回 `{task_id, prompt}`，直接读取宿主状态目录里的 prompt 原文，不需要任务先运行过，也不会读取 Dagu 日志；prompt 文件缺失返回 404 `prompt_missing`。

## 专用工作目录与 AGENTS.md

- 技能是固定的，不要把某个任务的专属要求写死在技能里。长期通用的要求和灵活约定写在工作目录的 `AGENTS.md`；Pi 启动时会读取当前目录及其父目录的 `AGENTS.md`。
- 创建任务前，agent 先调用 `GET /v1/profiles` 取 profile 的 `cwd`，再读取 `<cwd>/AGENTS.md`；任务运行时 Pi 的当前目录就是这个 `cwd`，也会自动读取该目录的 `AGENTS.md`。
- 模板在启动无头 `pi` 前设置任务标识环境变量：`CYOLO_TASK_ID`、`CYOLO_TASK_SLUG`、`CYOLO_TASK_DAG_NAME`、`CYOLO_TASK_RUN_ID`。这些变量经现有环境变量透传逻辑按名字进入容器，值不出现在容器参数里。提示词原文不含任务标识，修改 prompt 也不影响。一次性任务的 `CYOLO_TASK_ID` 和 `CYOLO_TASK_RUN_ID` 取 `$DAG_RUN_ID`，`CYOLO_TASK_SLUG` 为空。
- 推荐单独创建一个专用的 Pi 工作目录，例如 `$HOME/projects/agent-tasks`，不要直接使用业务代码仓库作为预约任务的工作目录。容器挂载了 `$HOME/projects`，宿主和容器看到同一路径。
- 把网关配置里的 `host_workdir`、`profiles.pi-default.cwd` 和 `runtime_dir` 指向这个专用目录；示例见 `gateway/config.example.json`。
- 插件自带的通用默认文件在 `plugins/agent-gateway/workspace/`：`AGENTS.md`、`README.md`、`templates/report.html`。默认文件不提供通知工具；需要通知时请自行实现，建议在 `AGENTS.md` 写清通知方式，配合自己的通知工具发送。用 `plugins/agent-gateway/bin/cyolo-agent-gateway-install-workspace [目标目录]` 安装到专用工作目录，默认目标是 `$HOME/projects/agent-tasks`。
- 安装脚本把受管文件的 sha256 写进工作区 `.agent-gateway-workspace.json`：本地未改的受管文件自动更新；本地改过的文件跳过并提示；`--force` 覆盖前先备份旧文件；`--dry-run` 只显示计划。工作区已有但内容与默认不同的文件，首次安装不会覆盖。
- 任务 prompt、网关索引和 `runs/`、`out/` 不属于工作区默认文件，不通过安装脚本维护；prompt 继续通过网关接口修改，运行原文记录在 `wake_pi` 日志中。
- `AGENTS.md` 放通用输出位置、只读边界、通知方式等约定；单次 prompt 只写当次目标、目标仓库路径和特殊限制。任务要读其他仓库时，在 prompt 里写清楚路径，不要假设当前目录就是代码仓库。
- `AGENTS.md`、prompt 和任务 description 都不要包含密钥、token、密码或生产查询结果。

## 模板更新与已有任务

- 三个 DAG 模板在 `plugins/agent-gateway/gateway/templates/`：`pi-default-cron.yaml.tmpl` 给周期任务，`pi-default.yaml.tmpl` 给立即一次性任务，`pi-default-at.yaml.tmpl` 给延时一次性任务。模板里的 `@@...@@` 占位符由网关渲染时替换，提示词原文不进入模板。
- DAG 定义在创建任务时渲染一次并存入 Dagu。之后修改模板文件，已保存的 DAG 定义不会自动跟着变。
- 立即一次性任务共用 `agent-once`，下次创建立即一次性任务时会用新模板更新这份共享 DAG。延时一次性任务的 DAG 各自独立，只在创建时和终态清理调度时渲染。
- 周期任务的 DAG 各自独立，只在创建时和 `PATCH /v1/tasks/{id}` 修改 `name`、`description`、`schedule` 或 `workday_only` 时重新渲染。修改模板或标签规则后，用 `plugins/agent-gateway/bin/cyolo-agent-gateway-sync-dags [--config <config.json>] [--dry-run]` 按当前模板同步索引里仍存在的所有 DAG：周期任务保留停用状态，已终态或已取消的延时一次性任务保持无调度形态，缺标签的旧 DAG 会补上新标签。单改某个周期任务也可以传当前 `description` 原值调用 `PATCH`。
- 改完模板并重启网关后，建议用临时周期任务跑一轮，确认新模板的内容在真实链路里生效。

## 安全防线

- Dagu 执行步骤时会清空宿主环境变量，只传递 DAG 和步骤显式声明的变量。模板用顶层 `dotenv` 指向宿主 `~/.config/cyolo/env`，再由无头脚本复用共享黑名单把非黑名单变量按名字传入容器；环境文件的值不写入 DAG YAML。
- 网关创建任务前检查 `dagu_env_file` 存在且可读。Dagu 遇到缺失或格式错误的 dotenv 文件会静默跳过，不能靠它报错。
- Dagu 文档明确说明变量值不做 shell 转义。DAG 模板里不出现 prompt 内容，只出现固定路径、网关生成的 `id` 和任务 `description`；`description` 写模板前做单引号 YAML 转义，且不能包含密钥。
- 网关把 prompt 写成 `0600` 文件。Dagu 步骤在宿主机把文件读入 shell 变量，先把原文打印到 `wake_pi` 步骤 `stdout` 日志，再把同一份文本经 `docker exec -i` 的标准输入送入容器。
- 步骤命令固定调用 `plugins/agent-gateway/bin/cyolo-headless-pi.sh --workdir <允许目录>`，标准输入来自读取到的 prompt 文本。开了 `workday_only` 的周期任务在调用无头脚本前先执行同目录的 `bin/cyolo-workday-check`；非工作日打印跳过原因并 `exit 0`，不启动 pi。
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
- `cyolo clean` 会结束全部 `pi` 进程（先发 SIGTERM，超时未退出再发 SIGKILL），包括网关任务。
- 互斥没有在 `bin/cyolo` 里加检查，只做文档和 Skill 提示；`bin/cyolo` 只改为共用环境变量逻辑并加载可选插件钩子。执行前先看 `/v1/tasks` 中各任务的 `run_status` 是否 `running`；周期任务的 `state` 始终是 `scheduled`。
- 网关的无头调用绕过 `bin/cyolo` 的版本检查。宿主 Pi 升级后要及时重建容器。

## 部署步骤

1. 安装二进制并启用 systemd 服务（当前已安装；重装时执行）：

```sh
# 先停掉冒烟用的后台进程，避免端口被占用
pkill -f 'dagu start-all --dagu-home' || true
pkill -f 'gateway/server.py --config' || true

sudo install -m 0755 /path/to/dagu /usr/local/bin/dagu
sudo cp plugins/agent-gateway/deploy/dagu.service.example /etc/systemd/system/dagu.service
sudo cp plugins/agent-gateway/deploy/cyolo-agent-gateway.service.example /etc/systemd/system/cyolo-agent-gateway.service
# unit 里的 YOUR_USER、仓库路径和状态目录要换成实际值；%h 由 systemd 解析为 User 的家目录
sudo systemctl daemon-reload
sudo systemctl enable --now dagu cyolo-agent-gateway
```

不启用 linger：系统级 systemd 服务以 `User=jones` 运行，不需要用户级服务。`dagu.service` 不加载密钥；密钥由 DAG 模板的 `dotenv` 从宿主环境文件读取。

2. WSL2 开机自启属于运维前提。Windows 重启后 WSL 发行版不会自动运行，需要 Windows 计划任务在登录时拉起 WSL 和 systemd。

3. 本地覆盖配置 `pi/docker-compose.override.yml` 只加了 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL`，重建容器后生效。网关 token 走环境变量透传，不需要挂载，也不需要为了 token 重建容器。

4. 安装 Skill（使用 `npx skills`，复制到全局技能目录）：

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
- 一次性 `at` 调度：DAG 顶层 `schedule` 可以是列表，条目写 `at: <RFC 3339 时间>`；Dagu v2.3.10 起支持，当前 v2.31.1 的解析代码允许顶层列表中的 `at` 条目，触发后标记已消费，不会再次触发。
- API 的 DAG 名约束为 `^[a-zA-Z0-9_-]+$`。
- DAG 标签过滤：`GET /api/v1/dags?labels=agent-once` 支持多标签逗号 AND、`!` 取反和 glob；UI Workflows 页有同名标签过滤框，下拉会列出所有标签和标签取值，因此顶层标签只放固定低基数标签。
- `GET /api/v1/dags?active=true` 只返回未 suspend 且有 schedule 或 restart policy 的 DAG。延时一次性任务触发后 `at` 调度仍残留在定义里，仍会被算作 active；用 `PUT /api/v1/dags/{fileName}/spec` 去掉 `schedule` 后不再 active，标签、运行历史和日志仍可查。

## 验证记录（2026-12-21）

- 环境文件：静态变量和代理快照已迁到 `~/.config/cyolo/env`（`0600`）；`bash -n ~/.bashrc` 通过；Dagu `dotenv` 和假 Docker 透传验证通过。
- 服务状态：`dagu.service`、`cyolo-agent-gateway.service` 已启用并 active；Dagu 监听 `127.0.0.1:8080`，网关监听 `172.18.0.1:8765`。
- 端到端任务：`76681daad45f` 使用固定 `agent-once` 成功，`stdout` 为 `OK`；并发创建的 `5d759b6bff06`、`a72cea6edcb8`、`bca55768b301` 都成功，输出分别为 A、B、C，时间重叠，确认并行执行。
- 删除接口：临时 Dagu 实例验证，运行中删除返回 409；一次性任务删除后运行 404，共享 `agent-once` 仍在；周期任务删除后运行和 DAG 都 404。
- 历史运行接口：临时 Dagu 实例验证，周期任务可用 `limit` 和 `cursor` 分页，`?run_id=` 能读取旧运行日志；一次性任务传其他任务运行 ID 返回 404。
- 任务元数据：临时 Dagu 实例验证 `name`、`slug`、`description` 写入周期 DAG 名和 description；有 slug 的周期 DAG 名固定为 `agent-cron-<slug>`，重复 slug 返回 409 `slug_conflict`；40 字符 DAG 名可用，description 单引号和中文正常；一次性任务不覆盖共享 DAG 描述。
- 专用工作目录：`$HOME/projects/agent-tasks` 已创建 `AGENTS.md`，`pi-default` 的 cwd 指向该目录。
- Profile 接口：`GET /v1/profiles` 需要认证；返回 `pi-default` 的模板和工作目录，不返回密钥或其他配置；已验证宿主机网关返回当前专用工作目录。
- 手动触发接口：临时周期任务验证 `POST /v1/tasks/{id}/run` 返回新 `run_id`，任务状态保持 `scheduled`，实际运行成功并可用 `/log?run_id=` 读取；清理后临时任务和 DAG 已删除。
- 暂停状态修复：删除并重建同名 slug 的周期任务后，Dagu `suspended` 为 `false`；当前 `agent-cron-laser-pilot-dirty` 已恢复调度，临时 `suspend-smoke` 验证后已清理。
- 网关调用 Dagu 的删除和运行列表接口已核实：删除 DAG 不会自动删除其运行记录；周期任务删除时先分页收集全部运行并删除。
- 延时一次性真实冒烟（2026-12-23）：任务 `ce4f09ae67be` 设置 `run_at=2026-12-23T06:38:00Z`，到点前状态 `scheduled` 且无运行记录；到点后生成运行 `oneoff-ecdface0cf19-20261223T063800` 并变为 `succeeded`，日志输出 `OK`；06:39 后复查仍只有 1 次运行；删除任务后查询返回 404。
- 单元测试：`python3 -m unittest discover -s plugins/agent-gateway/tests` 83 项通过，包含延时一次性任务的创建、校验、状态刷新、取消、调度清理、标签同步、日志和删除。
- 标签与列表整理（2026-12-24）：顶层标签固定为 `agent-task` + `agent-once` / `agent-periodic`，不再写任务 id；用 `plugins/agent-gateway/bin/cyolo-agent-gateway-sync-dags` 同步了现有 5 个 DAG（6 个 Dagu 中已不存在的旧 DAG 自动跳过）；Dagu UI 按 `agent-once` 筛出 3 条一次性任务，按 `agent-periodic` 筛出 2 条周期任务。
- 延时一次性终态清理：修复 `run_at` 已过期时重渲染被“必须晚于当前时间”拒绝的问题；真实任务 `b20c14d486f5` 完成后网关自动去掉其调度，`Active only` 隐藏，普通列表和标签筛选仍可查，运行历史与日志正常。
- 法定工作日跳过（2026-12-25）：周期任务新增必填字段 `workday_only`，DAG 在唤醒 pi 前调用 `bin/cyolo-workday-check`；节假日表覆盖 2026、2027 年，缺年份按周末规则判断并在日志打警告；单元测试 `python3 -m unittest discover -s plugins/agent-gateway/tests` 103 项通过。真实 cron 到点跳过尚未验证；存量 9 个周期任务需要在重启网关后补 `workday_only` 取值。

## 当前状态与待验证

- 系统级 systemd 已安装并启用；后续修改网关代码后需要执行 `sudo systemctl restart cyolo-agent-gateway.service`。
- 容器 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL` 需要退出容器内所有 `pi` 后重建容器生效；不重建时 Skill 仍使用 `--noproxy '*'` 和默认地址。
- 周期任务的真实 cron 到点自动触发尚未等待验证；已用临时 Dagu 验证手动运行、历史分页和指定运行日志查询。
- WSL2 开机自启需要在 Windows 计划任务中拉起 WSL 和 systemd，尚未验证。

---
name: agent-schedule
description: 通过宿主 cyolo-agent-gateway 预约、查询运行历史和日志、停用、取消或删除一次性、延时一次性或周期 agent 任务，支持专用工作目录 AGENTS.md 约定。当前由 pi-default 模板执行。适用于需要延迟跟进、定时复查或让 agent 定期调查的场景。
---

# 受限调度网关（agent-schedule）

在容器里调用宿主网关，预约一次性、延时一次性或周期 agent 任务。立即执行的一次性任务复用固定 DAG `agent-once`；延时一次性任务用 `agent-once-<id>` 和 Dagu 的一次性 `at` 调度；周期任务用 `agent-cron-<slug>` 或 `agent-cron-<id>`。初版只支持 `pi-default` 模板，禁止自动重试。

## 前置

- 网关地址：`http://host.docker.internal:8765`，也可读环境变量 `CYOLO_AGENT_GATEWAY_URL`。
- Bearer token 由宿主入口按环境变量透传进容器：`CYOLO_AGENT_GATEWAY_TOKEN`，不用手工配置。
- 容器里必须绕过代理，`curl` 一律加 `--noproxy '*'`。
- 不要把 token 写进仓库、日志或回复里。

## 增加通用要求或扩展能力

- 本技能是固定的，只写网关接口和固定约束。需要增加工作的通用提示词或长期要求时，改任务工作目录下的 `AGENTS.md`，不要改本技能。
- 查看工作目录：调用 `GET /v1/profiles` 取目标 profile 的 `cwd`，然后编辑 `<cwd>/AGENTS.md`。
- `AGENTS.md` 放长期通用的约定：输出格式、上下文来源、只读范围、通知方式、禁止事项等。改动在下次任务启动时生效，不需要重装技能。
- 单次任务专属要求写在创建任务的 `prompt` 里；prompt 只写当次目标、目标仓库路径和特殊限制，不要假设当前目录就是业务仓库。
- 只有需要改网关接口或固定能力时，才修改 `plugins/agent-gateway/` 的代码、测试和文档，并重启网关、重新安装技能。
- 推荐单独创建一个专用 Pi 工作目录，例如 `$HOME/projects/agent-tasks`，不要直接拿业务代码仓库当任务工作目录；容器里路径相同。
- 不要在 `AGENTS.md`、`description` 或 prompt 里写密钥、token、密码或生产查询结果。

## 调用示例

```sh
GW="${CYOLO_AGENT_GATEWAY_URL:-http://host.docker.internal:8765}"
TOKEN="${CYOLO_AGENT_GATEWAY_TOKEN:-}"
[ -n "$TOKEN" ] || { echo "缺少 CYOLO_AGENT_GATEWAY_TOKEN" >&2; exit 1; }

# 创建一次性任务：不传 schedule 和 run_at，立即触发一次
curl --noproxy '*' -sS -X POST "$GW/v1/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"profile":"pi-default","name":"报告调查","slug":"report-check","description":"调查报告文件并给出结论","prompt":"按当前目录 AGENTS.md 约定，检查当前工作目录下的报告文件，把结论写到 out/。"}'

# 创建延时一次性任务：传 run_at，按指定时间只运行一次，不传 schedule
# run_at 必须是带时区偏移的 RFC 3339 时间，秒固定为 00，且晚于当前时间
curl --noproxy '*' -sS -X POST "$GW/v1/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"profile":"pi-default","name":"到期复查","description":"到指定时间只检查一次","run_at":"2099-12-24T09:15:00+08:00","prompt":"按当前目录 AGENTS.md 约定，只检查本次目标并写出结论。"}'

# 创建周期任务：schedule 是 5 段 cron，按宿主时区执行；workday_only 必填
# 例：工作日每天 9 点。cron 写每天，workday_only=true 负责跳过周末和法定节假日
# 创建后不立即触发，等下一次 cron 到点
curl --noproxy '*' -sS -X POST "$GW/v1/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"profile":"pi-default","name":"仓库工作日巡检","slug":"repo-workday-check","description":"工作日 9 点检查 cyolo 仓库提交、测试和文档一致性","schedule":"0 9 * * *","workday_only":true,"prompt":"按当前目录 AGENTS.md 约定，只读检查 ~/projects/jones187/cyolo：查看 git 状态和最近提交，运行插件测试，汇报问题。"}'

# 查看可用 profile 和任务工作目录；创建任务前先查，再读取该目录的 AGENTS.md
curl --noproxy '*' -sS "$GW/v1/profiles" -H "Authorization: Bearer $TOKEN"

# 立即执行一次周期任务；不改变调度状态，返回新的 run_id
curl --noproxy '*' -sS -X POST "$GW/v1/tasks/<id>/run" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'

# 列表 / 详情
curl --noproxy '*' -sS "$GW/v1/tasks" -H "Authorization: Bearer $TOKEN"
curl --noproxy '*' -sS "$GW/v1/tasks/<id>" -H "Authorization: Bearer $TOKEN"

# 读取任务当前 prompt 原文；不需要任务跑过，也不需要解析运行日志
curl --noproxy '*' -sS "$GW/v1/tasks/<id>/prompt" -H "Authorization: Bearer $TOKEN"

# 修改周期任务：只传要改的字段；任务排队或运行中只能改 prompt
curl --noproxy '*' -sS -X PATCH "$GW/v1/tasks/<id>" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"prompt":"按当前目录 AGENTS.md 约定，只检查增量变化并通知。"}'

# 查看运行历史：周期任务默认每页 20 条，next_cursor 用于取更早运行
curl --noproxy '*' -sS "$GW/v1/tasks/<id>/runs?limit=20" -H "Authorization: Bearer $TOKEN"

# 查看指定运行的 stdout / stderr；不传 run_id 时看最近一次
curl --noproxy '*' -sS "$GW/v1/tasks/<id>/log?run_id=<run_id>" -H "Authorization: Bearer $TOKEN"
curl --noproxy '*' -sS "$GW/v1/tasks/<id>/log" -H "Authorization: Bearer $TOKEN"

# 只停用周期任务的调度，不打断正在运行的任务；一次性任务不支持 disable
curl --noproxy '*' -sS -X POST "$GW/v1/tasks/<id>/disable" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'

# 取消：排队中移除，运行中停止；周期任务随后停用调度
curl --noproxy '*' -sS -X POST "$GW/v1/tasks/<id>/cancel" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{}'

# 删除任务：运行中先取消并等待停止；删除后不可恢复
curl --noproxy '*' -sS -X DELETE "$GW/v1/tasks/<id>" \
  -H "Authorization: Bearer $TOKEN"
```

## 约束

- `prompt` 只写当次任务要求，不要放密钥。它会被网关写入宿主文件，通过标准输入传给新的 `pi` 进程。
- 可选字段 `name`（1-60 字符）、`description`（1-200 字符）和 `slug`（1-20 个小写字母、数字或连字符，不能以连字符开头或结尾）。`description` 说明用途和原因；周期任务有 `slug` 时 DAG 名固定为 `agent-cron-<slug>`，每次定时运行沿用同一个 DAG 名，只更换 `run_id`。同一 `slug` 已被其他周期任务使用时返回 409 `slug_conflict`。DAG description 是 `name：description`。列表和详情返回这三个字段。
- `schedule` 和 `run_at` 都省略时创建立即执行的一次性任务，立即触发一次；所有立即执行的一次性任务复用固定 DAG `agent-once`，每次运行有独立 `run_id`，prompt 按 `DAG_RUN_ID` 读取。
- 传入 `schedule` 时创建周期任务，格式为 5 段 cron：分钟、小时、日期、月份、星期。只支持数字、`*`、列表、范围和步长，星期范围是 0-6（0 是周日），例如 `0 9 * * 1-5`、`*/15 * * * *`；不支持 `@daily` 或英文星期名。
- 周期任务必须传 `workday_only`（布尔值），创建前先判断任务该不该在法定节假日跑：`true` 表示只在国务院规定的法定工作日运行，周末和法定节假日跳过本次运行、不启动 pi，调休补班的周末照常运行；`false` 表示按 cron 原样运行。判断标准：任务的输入来自用户的工作产出（未提交改动、会话、活跃分支、worktree 等）就传 `true`；检查生产数据或外部系统、或只是自动维护且不打扰用户，就传 `false`。一次性任务（含延时一次性）传这个字段返回 400，周期任务不传也返回 400。
- 网关只能跳过、不能补跑：要真正的工作日语义，`schedule` 写每天（例如 `0 9 * * *`），由 `workday_only` 过滤；写 `1-5` 的任务在调休补班的周末不会触发。未覆盖的年份按周末规则判断，运行日志里会有警告。
- 传入 `run_at` 时创建延时一次性任务，到指定时间由 Dagu 只触发一次。`run_at` 和 `schedule` 不能同时传。`run_at` 必须是带时区偏移或 `Z` 的 RFC 3339 时间，秒固定为 `00`，且晚于当前时间，例如 `2099-12-24T09:15:00+08:00`。延时一次性任务使用独立 DAG `agent-once-<id>`，prompt 固定按任务 id 读取；触发前状态是 `scheduled`，触发后按运行状态变成 `running`、`succeeded` 或 `failed`。列表和详情里的 `kind` 仍为 `once`，`run_at` 保存指定时间，`schedule` 为 `null`。任务进入终态后网关会自动去掉 DAG 的 `at` 调度以让它在 Dagu `Active only` 视图中隐藏，运行历史和标签仍保留。
- 所有 DAG 顶层只带固定标签：`agent-task`，以及 `agent-once`（一次性）或 `agent-periodic`（周期）；可在 Dagu Workflows 页按这些标签过滤。
- 周期任务创建后状态是 `scheduled`，不会立即运行。列表和详情里的 `kind` 是 `once` 或 `periodic`，`schedule` 保存 cron 表达式，`run_at` 对周期任务和立即一次性任务为 `null`，`workday_only` 保存是否只在法定工作日运行（一次性任务为 `null`），`run_id`、`run_status` 表示最近一次运行。
- `POST /v1/tasks/<id>/run` 仅周期任务支持，立即触发一次运行，不改变调度表达式和任务状态；返回任务视图中的新 `run_id` 和 `run_status`。一次性任务（含延时一次性）返回 409 `not_supported`。触发的新运行同样可用 `/runs` 和 `/log?run_id=` 查看。手动触发同样经过 `workday_only` 判断：非工作日会跳过并 `exit 0`，日志里能看到跳过原因。
- 修改周期任务用 `PATCH /v1/tasks/<id>`，请求体只允许 `prompt`、`name`、`description`、`schedule`、`workday_only`，至少提供一个字段；一次性任务（含延时一次性）返回 409 `not_supported`，未知字段返回 400，`slug` 和 `profile` 不能改。`prompt` 只重写任务 prompt 文件，下次运行生效，运行中也可改；改 `name`、`description`、`schedule` 或 `workday_only` 会更新 DAG 定义，任务排队或运行中返回 409 `task_active`。返回更新后的任务视图，任务 id、DAG 名和运行历史不变。
- 周期任务某次运行失败只体现在 `run_status`，不会停掉调度，也不会自动重试。
- `GET /v1/tasks/<id>/runs` 返回运行历史，字段有 `run_id`、`run_status`、`started_at`、`finished_at`，以及 `next_cursor`。默认返回 20 条，`limit` 范围 1 到 100；把 `next_cursor` 作为 `cursor` 查询更早的页面。立即一次性任务只返回它自己的那一次运行；延时一次性任务和周期任务列出该任务 DAG 的全部历史运行，最新在前。
- `GET /v1/tasks/<id>/prompt` 返回 `{task_id, prompt}`，直接读任务当前 prompt 原文；不需要任务运行过，修改 prompt 前可用它核对。prompt 文件缺失返回 404 `prompt_missing`。
- `GET /v1/tasks/<id>/log` 默认返回最近一次运行的 `stdout` 和 `stderr`，也可以用 `?run_id=<run_id>` 查看历史某一次运行。每路最多最后 200 行、最多 2 万字符，可能被截断时看 `truncated` 字段。立即一次性任务只能查自己的运行；延时一次性任务还没到时间时返回 404 `no_run`；未知的运行 ID 返回 404 `run_not_found`。失败原因先看这里，不需要直接读宿主机 Dagu 目录。
- `disable` 只支持周期任务；对一次性任务（含延时一次性）返回 409 `not_supported`。
- 对立即一次性任务执行 `cancel` 只取消这一次运行，不会停用共享的 `agent-once`，不影响其他一次性任务。对延时一次性任务执行 `cancel`，触发前会移除 DAG 让它以后也不会运行；已经触发时会停止或移除本次运行。
- 删除任务用 `DELETE /v1/tasks/<id>`。运行中返回 409 `task_active`，需要先取消并等待停止。立即一次性任务只删除自己的运行记录，不影响其他一次性任务；延时一次性任务删除自己的运行记录和独立 DAG；周期任务会删除调度、全部运行记录和它自己的 DAG。删除后 prompt 和索引也会清理，不可恢复。
- 周期任务进入 `disabled` 或 `cancelled` 后不会再被定时调度；历史仍保留在 Dagu 里。对周期任务执行 `cancel` 会停止当前运行、排队中的运行，并停用调度。

## 运维互斥

`cyolo pi --build` 遇到容器里有任何 `pi` 进程会拒绝更新。`cyolo clean` 会终止容器内全部 `pi` 进程，包括网关预约的任务。执行这两个命令前，先确认网关任务列表里没有 `running` 状态，或等待任务结束。

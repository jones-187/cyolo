---
name: agent-schedule
description: 通过宿主 cyolo-agent-gateway 预约一次性或周期 agent 任务、查询状态、停用或取消任务。当前由 pi-default 模板执行。适用于需要延迟跟进、定时复查或让 agent 定期调查的场景。
---

# 受限调度网关（agent-schedule）

在容器里调用宿主网关，预约一次性或周期 agent 任务。一次性任务复用固定 DAG `agent-once`，周期任务用 `agent-cron-<id>`；初版只支持 `pi-default` 模板，禁止自动重试。

## 前置

- 网关地址：`http://host.docker.internal:8765`，也可读环境变量 `CYOLO_AGENT_GATEWAY_URL`。
- Bearer token 由宿主入口按环境变量透传进容器：`CYOLO_AGENT_GATEWAY_TOKEN`，不用手工配置。
- 容器里必须绕过代理，`curl` 一律加 `--noproxy '*'`。
- 不要把 token 写进仓库、日志或回复里。

## 调用示例

```sh
GW="${CYOLO_AGENT_GATEWAY_URL:-http://host.docker.internal:8765}"
TOKEN="${CYOLO_AGENT_GATEWAY_TOKEN:-}"
[ -n "$TOKEN" ] || { echo "缺少 CYOLO_AGENT_GATEWAY_TOKEN" >&2; exit 1; }

# 创建一次性任务：不传 schedule，立即触发一次
curl --noproxy '*' -sS -X POST "$GW/v1/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"profile":"pi-default","prompt":"读取当前工作目录下的 state.json，调查后把结论写入同一目录的报告文件。"}'

# 创建周期任务：schedule 是 5 段 cron，按宿主时区执行
# 例：工作日每天 9 点。创建后不立即触发，等下一次 cron 到点
curl --noproxy '*' -sS -X POST "$GW/v1/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"profile":"pi-default","schedule":"0 9 * * 1-5","prompt":"检查当前工作目录下的报告文件，有变化时更新摘要。"}'

# 列表 / 详情
curl --noproxy '*' -sS "$GW/v1/tasks" -H "Authorization: Bearer $TOKEN"
curl --noproxy '*' -sS "$GW/v1/tasks/<id>" -H "Authorization: Bearer $TOKEN"

# 查看最近一次运行的 stdout / stderr，失败时先查这个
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

- `prompt` 只写任务要求，不要放密钥。它会被网关写入宿主文件，通过标准输入传给新的 `pi` 进程。
- `schedule` 可省略。省略时创建一次性任务，立即触发一次；所有一次性任务复用固定 DAG `agent-once`，每次运行有独立 `run_id`，prompt 按 `DAG_RUN_ID` 读取。传入 `schedule` 时创建周期任务，格式为 5 段 cron：分钟、小时、日期、月份、星期。只支持数字、`*`、列表、范围和步长，星期范围是 0-6（0 是周日），例如 `0 9 * * 1-5`、`*/15 * * * *`；不支持 `@daily` 或英文星期名。
- 周期任务创建后状态是 `scheduled`，不会立即运行。列表和详情里的 `kind` 是 `once` 或 `periodic`，`schedule` 保存 cron 表达式，`run_id`、`run_status` 表示最近一次运行。
- 周期任务某次运行失败只体现在 `run_status`，不会停掉调度，也不会自动重试。
- `GET /v1/tasks/<id>/log` 返回最近一次运行的 `stdout` 和 `stderr`，每路最多最后 200 行、最多 2 万字符，可能被截断时看 `truncated` 字段。任务还没运行过时返回 404 和 `no_run`。失败原因先看这里，不需要直接读宿主机 Dagu 目录。
- `disable` 只支持周期任务；对一次性任务返回 409 `not_supported`。
- 对一次性任务执行 `cancel` 只取消这一次运行，不会停用共享的 `agent-once`，不影响其他一次性任务。
- 删除任务用 `DELETE /v1/tasks/<id>`。运行中返回 409 `task_active`，需要先取消并等待停止。一次性任务只删除自己的运行记录，不影响其他一次性任务；周期任务会删除调度、全部运行记录和它自己的 DAG。删除后 prompt 和索引也会清理，不可恢复。
- 周期任务进入 `disabled` 或 `cancelled` 后不会再被定时调度；历史仍保留在 Dagu 里。对周期任务执行 `cancel` 会停止当前运行、排队中的运行，并停用调度。

## 运维互斥

`cyolo pi --build` 遇到容器里有任何 `pi` 进程会拒绝更新。`cyolo clean` 会终止容器内全部 `pi` 进程，包括网关预约的任务。执行这两个命令前，先确认网关任务列表里没有 `running` 状态，或等待任务结束。

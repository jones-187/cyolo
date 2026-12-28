# agent-gateway 可选插件

宿主网关和 Dagu 调度，让容器里的 `pi` 通过 HTTP 预约一次性、延时一次性或周期无头任务。不安装这个插件时，`cyolo` 核心照常使用。

插件依赖核心的 `scripts/cyolo_env.sh` 环境变量透传逻辑；网关 token 的读取放在本目录 `bin/cyolo-env.sh`，由核心的可选插件钩子加载。

## 包含内容

- `bin/cyolo-agent-gateway`：网关启动入口
- `bin/cyolo-headless-pi.sh`：无头调用入口，复用 core 的环境变量黑名单和网关 token 透传
- `bin/cyolo-agent-gateway-install-workspace`：安装或更新专用工作目录的默认文件
- `bin/cyolo-agent-gateway-sync-dags`：按当前模板同步已有任务的 DAG 定义（模板或标签规则变化后用，支持 `--dry-run`）
- `bin/cyolo-workday-check`：判断指定日期（默认中国标准时间今天）是否为中国法定工作日，供周期任务的 `workday_only` 跳过判断使用
- `gateway/`：网关源码、固定模板、配置样例和年度法定节假日表 `holidays/<年份>.json`
- `deploy/`：systemd unit 样例、Dagu 配置样例、环境变量样例
- `workspace/`：专用工作目录默认文件（`AGENTS.md`、`README.md`、通知脚本和报告模板）
- `skills/agent-schedule/`：容器内预约任务的 Skill
- `docs/dagu-agent-gateway.md`：接口、安全防线、部署步骤和冒烟记录
- `tests/`：单元测试

## 安装（可选）

1. 按 `docs/dagu-agent-gateway.md` 部署 Dagu 和网关。systemd 样例从本插件目录拷贝：

   ```bash
   sudo cp plugins/agent-gateway/deploy/dagu.service.example /etc/systemd/system/dagu.service
   sudo cp plugins/agent-gateway/deploy/cyolo-agent-gateway.service.example /etc/systemd/system/cyolo-agent-gateway.service
   ```

2. 安装 Skill：

   ```bash
   npx skills add ./plugins/agent-gateway/skills/agent-schedule -g
   ```

3. （可选）创建专用 Pi 工作目录并安装默认文件：

   ```bash
   plugins/agent-gateway/bin/cyolo-agent-gateway-install-workspace ~/projects/agent-tasks
   ```

   默认目标就是 `~/projects/agent-tasks`。脚本不会覆盖已经存在的文件；安装和更新规则见下一节。

4. 本地 `pi/docker-compose.override.yml` 只需要 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL`。网关 token 由宿主入口读入环境变量，再复用核心透传逻辑带进容器，不挂载文件。

## 专用 Pi 工作目录与 AGENTS.md（可选）

Skill 是固定的，只写接口和固定约束，不能承载每个任务的灵活要求。任务有灵活要求时，推荐这样做。

- 推荐单独创建一个专用 Pi 工作目录，例如 `$HOME/projects/agent-tasks`，不要直接使用业务代码仓库。
- 在该目录写一个 `AGENTS.md`，放通用约定和灵活要求：输出格式、只读范围、目标仓库说明、报告保存位置、通知方式、禁止事项等。
- 把网关配置的 `profiles.pi-default.cwd`、`host_workdir` 和 `runtime_dir` 指向这个目录；容器挂载了 `$HOME/projects`，宿主和容器使用同一路径。
- 任务 prompt 只写当次目标、目标仓库路径和特殊限制。当前目录不是业务仓库时，不能在 prompt 里假设当前目录就是目标仓库。
- `AGENTS.md`、任务描述和 prompt 都不要写密钥、token、密码或生产查询结果。
- 创建任务前，Skill 会调用 `GET /v1/profiles` 取 profile 的 `cwd`，再读取该目录的 `AGENTS.md`；任务运行时 Pi 也会自动读取当前目录的 `AGENTS.md`。

### 默认文件维护

`workspace/` 保存通用默认文件：`AGENTS.md`、`README.md`、`templates/report.html`。默认文件不提供通知工具；任务需要通知时请自行实现，建议在 `AGENTS.md` 写清通知方式，配合自己的通知工具发送。
在 `cyolo` 仓库运行 `plugins/agent-gateway/bin/cyolo-agent-gateway-install-workspace [目标目录]` 可以把它们安装到指定工作目录，默认目标是 `~/projects/agent-tasks`。

- 首次安装创建缺失文件，并把文件 sha256 写进目标目录的 `.agent-gateway-workspace.json`。
- 目标目录已有且与默认不同的文件不会被覆盖；与默认相同的文件会登记为受管文件。
- 再次安装时，清单记录且本地没改过的文件自动更新；本地改过的文件跳过并提示冲突。
- `--force` 覆盖前先备份旧文件，`--dry-run` 只显示计划，不修改文件。
- 任务 prompt、网关索引和 `runs/`、`out/` 不属于默认文件，不由安装脚本维护。

示例工作目录约定和完整说明见 `docs/dagu-agent-gateway.md` 的「专用工作目录与 AGENTS.md」。

## 任务名称与描述

创建任务可以传 `name`、`slug` 和 `description`。周期任务会用 `slug` 生成固定的可读 DAG 名，例如 `agent-cron-repo-weekday-check`；同一个 `slug` 已被其他周期任务使用时返回 409 `slug_conflict`。立即一次性任务仍共用 `agent-once`；延时一次性任务传 `run_at`（带时区的 RFC 3339 时间，秒固定为 00），使用独立 DAG `agent-once-<id>`，由 Dagu 到点只运行一次。名称和描述写进周期任务和延时一次性任务 DAG 的 `description`；立即一次性任务只保存在网关索引里。所有 DAG 顶层只带固定低基数标签：`agent-task`，以及 `agent-once`（一次性）或 `agent-periodic`（周期）；不把逐任务 id 写进 DAG 顶层标签，避免 Dagu UI 标签下拉被任务 id 塞满。Dagu UI Workflows 页可按标签过滤（`agent-once`、`agent-periodic`、`!agent-once`）。延时一次性任务进入终态后，网关会自动更新其 DAG 去掉 `at` 调度，保留运行历史、prompt 和标签，使其在 Dagu 的 `Active only`（`active=true`）视图中隐藏；立即一次性任务因共享无调度的 `agent-once`，早已不在 `Active only` 视图中。网关通过 `CYOLO_TASK_ID`、`CYOLO_TASK_SLUG`、`CYOLO_TASK_DAG_NAME`、`CYOLO_TASK_RUN_ID` 四个环境变量向任务传任务标识，定义见 `docs/dagu-agent-gateway.md`。

## 查看失败原因与删除

网关提供 `GET /v1/tasks/{id}/runs` 查看运行历史，提供 `GET /v1/tasks/{id}/log` 查看最近一次或指定 `run_id` 运行的 `stdout` 和 `stderr`。需要读任务当前需求时用 `GET /v1/tasks/{id}/prompt`，不用等任务跑过或解析运行日志。`wake_pi` 的 `stdout` 开头会打印本次运行的提示词原文，之后是 pi 输出。周期任务可用 `POST /v1/tasks/{id}/run` 立即触发一次，不改调度状态；一次性任务（含延时一次性）不支持立即触发。容器里的 agent 用 Skill 就能查，不需要挂载宿主 Dagu 目录。

修改周期任务用 `PATCH /v1/tasks/{id}`，可传 `prompt`、`name`、`description`、`schedule`、`workday_only`，保留任务 ID、DAG 名和运行历史；一次性任务（含延时一次性）不支持修改。任务排队或运行中只能改 `prompt`，改名称、描述、调度或工作日设置返回 409 `task_active`。接口和字段说明见 `docs/dagu-agent-gateway.md`。

周期任务创建时必须传 `workday_only`：`true` 只在国务院规定的法定工作日运行，跳过周末和法定节假日，调休补班的周末照常运行；`false` 按 cron 原样运行。节假日表按年放在 `gateway/holidays/<年份>.json`，只列落在工作日的法定节假日和落在周末的调休补班日，每年国务院公布次年安排后补一份；缺年份时按周末规则判断并在运行日志里打警告。判断逻辑只依赖 python3 标准库。

删除任务用 `DELETE /v1/tasks/{id}`。运行中的任务需要先取消；立即一次性任务只删除本次运行，延时一次性任务和周期任务删除自己的全部运行记录和 DAG，同时清理 prompt 和索引。接口和字段说明见 `docs/dagu-agent-gateway.md`。

本地专用挂载只写 `pi/docker-compose.override.yml`；只读挂载最小目录，不要挂包含密码和 API key 的整个 Dagu 状态目录，也不要挂 `~/.config/cyolo/env`。规则见 `docs/dagu-agent-gateway.md` 的「本地挂载规则」。

## 注意

- 定时任务运行期间，`cyolo pi --build` 会因容器里有 `pi` 进程而拒绝，`cyolo clean` 会终止全部 `pi` 进程。执行前先确认网关任务列表里没有 `running` 的任务。
- 这是 AGENTS.md 里无终端启动的窄例外。

## 卸载

核心 `cyolo` 不依赖本插件，删除插件目录前先停服务即可：

```bash
sudo systemctl disable --now cyolo-agent-gateway dagu
sudo rm /etc/systemd/system/cyolo-agent-gateway.service /etc/systemd/system/dagu.service
sudo systemctl daemon-reload
```

再按需删除宿主状态目录下的 `cyolo-agent-gateway/`、`dagu/`、已安装的 Skill，以及工作区里安装的默认文件和 `.agent-gateway-workspace.json`，最后删除 `plugins/agent-gateway/`。

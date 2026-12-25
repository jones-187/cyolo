# agent-schedule

在 `cyolo` 容器里通过宿主网关预约一次性、延时一次性或周期 agent 任务。立即执行的一次性任务复用固定 DAG `agent-once`，延时一次性任务使用独立 DAG `agent-once-<id>` 和 `run_at` 时间，周期任务使用 `agent-cron-<slug>` 或 `agent-cron-<id>`；支持名称、描述、周期任务立即执行一次、周期任务按中国法定工作日跳过节假日、查询状态、运行历史、日志、停用、取消和删除。当前由 `pi-default` 模板执行；任务灵活要求建议写在专用工作目录的 `AGENTS.md`。创建任务前会先查 `GET /v1/profiles` 找到 profile 的 `cwd`，再读取该目录的 `AGENTS.md`。需要增加工作的长期通用提示词时，改任务工作目录下的 `AGENTS.md`，不要改技能。接口和约束见同目录 `SKILL.md`。

## 安装

在 cyolo 仓库根目录执行：

```sh
npx skills add ./plugins/agent-gateway/skills/agent-schedule -g
```

装完落在 `~/.agents/skills/agent-schedule`。

## 前置

- 宿主网关已启动：`http://host.docker.internal:8765`。
- 宿主入口通过环境变量透传 `CYOLO_AGENT_GATEWAY_TOKEN`；token 文件只留在宿主机，不挂载。
- 调用网关时 curl 一律带 `--noproxy '*'`。

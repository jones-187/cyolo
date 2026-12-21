# agent-schedule

在 `cyolo` 容器里通过宿主网关预约一次性或周期 agent 任务。支持 `agent-once-`、`agent-cron-` 前缀任务，当前由 `pi-default` 模板执行。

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

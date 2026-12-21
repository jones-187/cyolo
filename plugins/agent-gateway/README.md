# agent-gateway 可选插件

宿主网关和 Dagu 调度，让容器里的 `pi` 通过 HTTP 预约一次性或周期无头任务。不安装这个插件时，`cyolo` 核心照常使用。

插件依赖核心的 `scripts/cyolo_env.sh` 环境变量透传逻辑；网关 token 的读取放在本目录 `bin/cyolo-env.sh`，由核心的可选插件钩子加载。

## 包含内容

- `bin/cyolo-agent-gateway`：网关启动入口
- `bin/cyolo-headless-pi.sh`：无头调用入口，复用 core 的环境变量黑名单和网关 token 透传
- `gateway/`：网关源码、固定模板、配置样例
- `deploy/`：systemd unit 样例、Dagu 配置样例、环境变量样例
- `skills/agent-schedule/`：容器内预约任务的 Skill
- `docs/dagu-agent-gateway.md`：接口、安全防线、部署步骤和冒烟记录
- `tests/test_agent_gateway.py`：单元测试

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

3. 本地 `pi/docker-compose.override.yml` 只需要 `NO_PROXY` 和 `CYOLO_AGENT_GATEWAY_URL`。网关 token 由宿主入口读入环境变量，再复用核心透传逻辑带进容器，不挂载文件。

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

再按需删除宿主状态目录下的 `cyolo-agent-gateway/`、`dagu/` 和已安装的 Skill，最后删除 `plugins/agent-gateway/`。

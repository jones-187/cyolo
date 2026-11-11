# Pi Docker YOLO 验收记录

目标仓库：`/home/jones/app/cyolo`，分支 `main`。验证的实现提交：`85884ab`。需求和任务基准提交：`29c22c4`。

## 已验证行为

- 命令入口行为测试：18 项通过，覆盖固定根目录、任意深度子目录、相邻目录边界、参数字面值、分隔符、版本和应急启动、环境黑名单、旧入口及构建保护。
- Shell 语法检查和 Git diff whitespace 检查通过。禅道测试通过公开安装器命令，旧绝对 Node 路径迁移一次，再次安装不重复注册。
- Node 24 bookworm 镜像实际构建成功。容器 Node 为 `v24.21.0`，宿主和容器 Pi 均为 `0.99.1`。
- 从宿主真实项目深层子目录调用 cyolo 版本命令成功。新交互 shell 的包装函数调用项目入口。
- Pi RPC 初始化并返回状态。共享模型、扩展成功加载；没有发送 prompt 或模型请求。
- 当前五个 MCP 完成 initialize 和 tools/list：日志 2 个工具、MySQL 6 个、禅道 3 个、Grafana 测试和生产各 18 个。未调用业务工具，未执行 SQL。
- Grafana 使用全新缓存、无网络、普通用户和 uvx offline 仍返回 `v1.6.2`。五个 MCP 的验证同样强制 uv 离线，不依赖首次包下载。
- Docker 按环境变量名传递合成多行值，内容完整。验证未输出真实变量值。
- 有真实 Pi RPC 进程时执行更新，立即拒绝，未构建或重建。测试进程结束后检查结果为 idle。
- 容器用户为 jones，UID/GID 均为 1000。Java `25.0.2`、Maven `3.9.16` 可用。
- 实际挂载权限符合需求：SSH/Git、Java/Maven、Agent skills、OpenCode、禅道程序只读；项目、临时目录、Pi/Codex配置和Maven缓存读写。
- 新容器启动后旧 Claude/Codex 容器仍连续运行，未被重建。

- modsearch `5.9.1` 实际运行成功，技能和配置可读；包目录及配置目录均只读，仅映射所需包子目录。未发起搜索请求。
- 禅道安装器修复已单独提交到 skills 仓库：`6b4be93`；其他已有修改未纳入提交。

## 剪贴板粘贴（2026-11-11 追加）

以下为容器内粘贴 Windows 截图的实际验证，配置与证据见 `docs/clipboard-paste.md`。

- WSLg 的 Wayland 剪贴板对容器可用：截图后，宿主机与临时容器（只读挂载 `/mnt/wslg`）的 `wl-paste --list-types` 均为 `image/bmp`。
- Pi 自己的 `readClipboardImage` 在临时容器内返回 `mime=image/png`，337289 字节，PNG 魔数正确。
- BMP 转 PNG 单独验了两种格式：24 位未压缩、32 位 `BI_BITFIELDS`，均能转换成功。
- 容器内的 `powershell.exe` 走不通（vsock 报错），X11 剪贴板属主不应答，两条路径均已排除。

未验证：正式容器重建后的实际 `Alt+V`；本次验证在临时容器完成，正式容器仍是旧镜像。

## Standards

标准轴无已证实问题。关于新 uv 缓存会导致首次下载的疑虑，已被断网、空缓存的真实验证排除。镜像工具安装目录与运行时设置一致。modsearch 追加改动也通过标准轴复审。

## Spec

需求轴无已证实缺失、越界或实现错误。禅道字面量 node 是确认的注册契约；安装器先检查 Node 可用性。进程保护覆盖当前 Pi 启动形式，构建前和容器替换前都会检查。modsearch 追加改动也通过需求轴复审。

## 验证范围

这些结果证明容器启动、共享配置和工具加载可用。没有验证生产查询结果、禅道业务写入或模型回答。生产 MySQL 查询继续保留人工确认例外。共享同一配置和会话不提供并发编辑隔离。

首次 Docker Hub 拉取遇到连接中断，使用本机已有镜像使用的 DaoCloud 镜像源下载同一 Node 24 bookworm 镜像并加本地标准标签；未修改 Docker daemon 配置或旧镜像。

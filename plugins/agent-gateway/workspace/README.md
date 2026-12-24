# agent-tasks

Dagu 预约任务的工作目录。容器里 pi 的初始工作目录就是本目录。

## 目录约定

```
templates/              可复用的提示词和报告模板
tasks/<slug>/           周期任务跨运行保留的文件：原始需求、经验文档、自进化脚本；只允许写本任务的这个目录
runs/<时间>-<主题>/      一个任务一个目录
  meta.txt              网关任务 id、创建时间、状态、原始 prompt 路径
  out/                  需要持久化的结论和报告
```

中间文件直接写到 `/tmp`，由系统自己清，不用手工删。

删除一个任务的全部痕迹：

```sh
rm -rf runs/<时间>-<主题> tasks/<slug>
```

（任务目录里只有 `meta.txt` 和 `out/`，不会有中间文件。）

## 任务目录和网关任务对应

- 目录名用“时间-主题”，网关任务 id 是 12 位十六进制，两者靠 `meta.txt` 对应。
- 网关用环境变量传任务标识：`CYOLO_TASK_ID`、`CYOLO_TASK_SLUG`、`CYOLO_TASK_DAG_NAME`、`CYOLO_TASK_RUN_ID`。任务用 `CYOLO_TASK_SLUG` 在 `tasks/<slug>/` 存原始需求和经验。
- 原始 prompt 不在任务目录里存。网关把当前原文存在宿主状态目录的
  `cyolo-agent-gateway/prompts/<id>.txt`，该目录没挂进容器。
  每次运行使用的提示词原文会打印在 Dagu 的 `wake_pi` 步骤日志开头。

## 默认文件维护

`AGENTS.md`、`README.md` 和 `templates/report.html` 的默认版本由
`cyolo` 仓库的 `plugins/agent-gateway/workspace/` 维护。在 `cyolo` 仓库执行安装命令可更新：

```sh
plugins/agent-gateway/bin/cyolo-agent-gateway-install-workspace ~/projects/agent-tasks
```

默认目标就是 `~/projects/agent-tasks`。安装脚本不会覆盖本地改过的文件；本地没改过的文件会自动更新。
需要强制覆盖时加 `--force`，旧文件会先备份。安装记录写在 `.agent-gateway-workspace.json`；
只查看操作可加 `--dry-run`。

## 报告

报告是可选的，只在任务需要产出报告时生成。
需要报告时写成单个 HTML 文件，例如 `runs/<时间>-<主题>/out/report.html`：

- 单文件，CSS 内联，不依赖外部字体、脚本或图片，离线打开也能完整显示。
- 用 `frontend-design` 技能按内容设计；可参考 `templates/report.html` 的结构和样式。
- 写清结论、关键变化、完整数据和说明边界；不放密钥、token 或生产查询结果。

## 通知

默认文件不提供通知工具。需要通知时请自行实现，建议方式是在自己的 `AGENTS.md` 写清通知方式，配合自己的通知工具（例如本机 MCP 工具）发送。

正文写清简短结论和报告路径，不放密钥、token 或生产查询结果。

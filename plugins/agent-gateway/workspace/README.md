# agent-tasks

Dagu 预约任务的工作目录。容器里 pi 的初始工作目录就是本目录。

## 目录约定

```
bin/notify-webhook.sh   企微群机器人推送封装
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

`AGENTS.md`、`README.md`、`bin/notify-webhook.sh` 和 `templates/report.html` 的默认版本由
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
- 需要通知时可以用 `--file` 把报告作为群文件发出去，不用报告时只发摘要。

## 推送

任务需要通知时调用：

```sh
bin/notify-webhook.sh "标题" "正文" [--file <报告文件>]
printf '%s' "$body" | bin/notify-webhook.sh "标题" [--file <报告文件>]
```

脚本按企微群机器人 `markdown` 消息发送，标题自动加 `## ` 前缀，正文里不要重复写标题。
带 `--file` 时先上传文件，再发 markdown 摘要，最后发群文件，一次只附一个文件。
普通文件上限 20MB，文件名保持原文件名。
正文用企微支持的 markdown 子集：

- 小标题：`### 小标题`，`#` 后要有空格。
- 加粗：`**重点**`。
- 行内代码：`` `路径或命令` ``，不能跨行。
- 引用：`> 说明文字`。
- 字体颜色：`<font color="info">绿色</font>`、`comment` 灰色、`warning` 橙红色。
- 链接：`[文字](https://example.com)`。

表格、列表、代码块和图片不在 `markdown` 类型支持范围，用换行、加粗和引用排版。
内容超过 4096 字节时脚本会截断，并追加引用标记。

示例：

```sh
bin/notify-webhook.sh "laser-pilot 仓库新增未提交改动" '新增 **1** 条状态行，当前不干净仓库 <font color="warning">9</font> 个。

**新增状态行**
`wliotweb`：` M version.js`' \
  --file runs/<时间>-repo-cleanliness/out/report.html
```

地址从环境变量读，先看 `DAGU_WEBHOOK_URL`，没有再用 `QY_WEBHOOK_URL`。
值由宿主机 `~/.config/cyolo/env` 提供，只写静态赋值，不做变量引用。

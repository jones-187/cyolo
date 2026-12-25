# cyolo

`cyolo` 启动长期共享的 `pi_yolo_env` 容器。裸命令和 `cyolo pi` 等价。

容器长期运行，多个终端共享同一个 Pi 环境；退出一个终端不会停止容器。入口只支持终端交互执行。

入口只允许从宿主 `$HOST_HOME/projects`、`/tmp` 或本仓库目录启动。任意深度子目录都会把同一个物理路径作为容器 cwd；其他目录会立即报错。

普通启动不会联网构建镜像。首次使用或宿主 Pi 版本变化时运行：

```sh
cyolo pi --build
```

裸 `cyolo --build` 与 `cyolo pi --build` 等价。查看 cyolo 自身的命令和参数用 `cyolo --help` 或 `cyolo help`；只有第一个参数是 `--help` 或 `help` 时才显示 cyolo 帮助，其余位置的 `--help`（如 `cyolo pi --help`）传给 Pi。

版本不一致时，默认停止并提示更新命令。明确的应急启动方式是：

```sh
cyolo pi --allow-version-mismatch
```

`--` 后的参数原样传给 Pi。`--build` 会在构建前检查容器内是否还有 Pi 进程；发现进程或检查失败都会拒绝构建，避免打断任务。普通启动不会自动构建，也不会因 Compose 配置变化替换正在运行的容器。

关掉终端后留下的 Pi 残留会留在容器里。用 `cyolo clean` 查看和清理；`cyolo clean --help` 显示它自己的用法。它列出每个进程的 PID、启动时间、存活时长和内存。终端状态单独一列。`连着` 表示宿主上还有对应的终端。`已断` 表示终端已经关了，是残留。`多个` 表示有多个终端对应，无法确定。看清楚后输入 `yes` 确认。确认后才会结束全部进程。先让进程自行退出，约 5 秒后仍未退出就强制结束。正在执行任务的会话也会一起结束。

关闭终端窗口不会结束容器里的 Pi 进程，它会一直存活并占内存，也会让 `--build` 持续被拒。退出时请在 Pi 里按 Ctrl+D 或输入 `/exit`。相关事实、本期决定和备选方案见 `docs/orphan-pi-sessions.md`。

环境变量按名称自动传给本次 `docker exec`，不把值写入命令行或日志。身份、PATH、HOME、SHLVL、IPC、Pi 会话目录等运行时变量会过滤；多行值保持安全传递。宿主 Git 身份只通过项目配置生效，不修改全局 Git 或 SSH 配置。

镜像构建时准备 Node 24、宿主准确 Pi 版本、PyYAML、sqlglot、PyMySQL、redis、uv/uvx、Grafana MCP、wl-clipboard、sshpass、chromium 和 fonts-noto-cjk；Grafana uv 缓存使用持久 Docker volume。构建期依赖全部走国内源：apt 用阿里云、npm 用 npmmirror、pip 和 uv 用阿里云 PyPI 镜像。宿主传入的代理照常生效，代理按域名分流；国内域名同时写进构建期 `NO_PROXY` 直连，代理不可达时也能构建完整镜像。基础镜像仍是 Docker Hub 的 `node:24-bookworm`，本机已有时不联网，换新机器时才需要拉一次，这一步可以走代理。测试和验证不执行生产 SQL。

容器里可以直接截图 HTML：`HOME=/tmp chromium --headless --no-sandbox --disable-dev-shm-usage --user-data-dir=/tmp/chrome-prof --screenshot=/tmp/a.png --window-size=1280,800 file:///tmp/a.html`。`HOME=/tmp` 和 `--user-data-dir` 避开容器里默认配置目录不可写；生成的文件 Pi 能直接读取；中文字体由 `fonts-noto-cjk` 提供。

挂载关系如下：

| 宿主路径 | 容器路径 | 权限 |
| --- | --- | --- |
| `$HOME/projects` | `$HOME/projects` | 读写 |
| `/tmp` | `/tmp` | 读写 |
| 可选的 Windows 盘符（默认不挂载，见下文） | 相同绝对路径 | 只读 |
| 可选的 `/mnt/wslg`（仅 WSLg 宿主，见下文） | 相同绝对路径 | 只读 |
| cyolo 项目根目录 | 相同绝对路径 | 读写 |
| `$HOME/.pi`、`$HOME/.codex`、`$HOME/.m2` | 相同绝对路径 | 读写 |
| `$HOME/.agents` | 相同绝对路径 | 读写 |
| 宿主 `.agents/skills/modsearch` 软链解析出的包目录 | 相同绝对路径 | 只读 |
| `$HOME/.ssh`、`$HOME/.gitconfig`、`$HOME/.githooks` | 相同绝对路径 | 只读 |
| `$HOME/.sdkman`、`/opt/java`、`/opt/maven` | 相同绝对路径；`/opt` 下是宿主 sdkman 的 current 版本 | 只读 |

整个 `$HOME/.sdkman` 只读挂载是为了在容器内按项目切换 JDK 或 Maven 版本，例如 `source ~/.sdkman/bin/sdkman-init.sh && sdk use java 8.0.362-zulu`，这条命令只改当前 shell 的环境变量，不需要写磁盘。只读权限因此不支持 `sdk install` 和 `sdk default`；后者还会改写宿主 `current` 软链，影响宿主自身的构建。

本地专用挂载统一写 `pi/docker-compose.override.yml`（不提交），只挂必要的最小子目录并优先只读；含密钥的目录必须挂时也限定到最小子目录。例如 `plugins/agent-gateway` 的 Dagu 日志需要直接读取时，只在本地 override 只读挂载 `logs`，规则见 `plugins/agent-gateway/docs/dagu-agent-gateway.md`。

默认不挂载任何 Windows 盘。需要只读访问 Windows 文件时，创建 `pi/docker-compose.override.yml`（不提交），写入：

```yaml
services:
  pi:
    volumes:
      - /mnt/f:/mnt/f:ro
```

需要多块盘就加多行。入口只在创建容器时加载这个文件；它已加入 `.gitignore`，不会提交。改完重建容器。

只读挂载阻止容器内修改和删除，但不会阻止读取，整个磁盘内容对容器可见。额外挂载不改变可启动目录白名单：仍然只能从 `$HOME/projects`、`/tmp` 或本仓库启动。

在 WSL2 + WSLg 的宿主上，容器里的 Pi 还能直接粘贴 Windows 截图，按 `Alt+V` 即可。这需要两件事：镜像里有 `wl-paste`（Dockerfile 已经装上），以及把 WSLg 的 Wayland 服务暴露给容器。`/mnt/wslg` 只有 WSL 宿主才有，所以这组挂载和变量属于本地专用，写进同一个 `pi/docker-compose.override.yml`：

```yaml
services:
  pi:
    volumes:
      - /mnt/wslg:/mnt/wslg:ro
    environment:
      WAYLAND_DISPLAY: wayland-0
      XDG_RUNTIME_DIR: /mnt/wslg/runtime-dir
```

改完重建容器，再在容器里截图、按 `Alt+V`。`XDG_RUNTIME_DIR` 必须指向 `/mnt/wslg/runtime-dir`：容器内的 `/run/user/1000` 里没有 `wayland-0`，指过去会连不上。不用设 `DISPLAY`，读剪贴板不走 X11。

容器内自查一条：

```sh
wl-paste --list-types
```

截图后应列出 `image/bmp`。WSLg 只把 Windows 图片转成 BMP（microsoft/wslg issue #833），Pi 会自己转成 PNG 再发给模型，不用额外处理。完整证据、已知限制和没采用的方案见 `docs/clipboard-paste.md`。

## 可选插件

`plugins/` 下放可选功能，不安装不影响 cyolo 核心。目前有 `plugins/agent-gateway/`：宿主网关、Dagu 调度模板、部署样例、工作区默认文件安装命令和 `agent-schedule` Skill，让容器里的 `pi` 通过 HTTP 预约、查询和删除一次性或周期无头任务。任务灵活要求推荐写在专用工作目录的 `AGENTS.md`。安装、配置和卸载见 `plugins/agent-gateway/README.md`。

还有 `plugins/local-mcp/`：给 Chrome 扩展 MCP SuperAssistant G 用的本地 MCP Server，默认监听宿主 `127.0.0.1:3006` 的 `/mcp`（可用 `--host` 覆盖，可选 Bearer Token 鉴权），提供只读调查、按方案实现、查看 diff、按精确 ID 查看历史会话最近消息和列出最近历史会话五个工具；`read_session` 可选 `include_summary=true` 让无头 Pi 额外生成一次会话总结（默认关闭）。同一时间只允许一个 `implement` 任务；调查和实现临时进容器执行无头 Pi，diff 和历史会话由宿主服务受控读取，不常驻容器、不改 Compose 配置。安装、安全边界和卸载见 `plugins/local-mcp/README.md`。

创建或重建容器之前，入口会用 `docker compose config --format json` 解析挂载，逐个检查读写挂载的宿主目录：`$HOME` 下缺失的目录以宿主用户建好，不可写的直接拒绝创建容器并给出 `sudo chown` 命令；不在 `$HOME` 下的缺失路径不会自动创建，同样拒绝创建容器。判据是宿主用户能不能在目录里建文件，不是属主是否本人（`/tmp` 属主是 root 但可写）。原因是 Docker 在 bind 源路径缺失时会以 root 建一个空目录，容器用户随后写不进去，而且只有需要写该目录的工具有反应——itl-api 的登录 token 就因为写不进 `~/.cache/itl-api` 而失败，`token show` 这类只读命令看起来一切正常。因此入口额外需要宿主有 `python3`。

在 `~/.bashrc` 中加入下面的函数，可以在任意新开的 Bash 终端使用 `cyolo`。函数只调用仓库入口，不复制业务逻辑。

函数里的路径换成你自己的克隆位置。在仓库目录里执行下面这行，它会按当前位置打印出可直接粘贴的函数定义：

```bash
printf 'cyolo() { "%s/bin/cyolo" "$@"; }\n' "$PWD"
```

也可以手写，把路径替换成实际位置：

```bash
cyolo() { "/你的克隆位置/bin/cyolo" "$@"; }
```

保存后运行 `source ~/.bashrc`，或重新打开终端。裸 `cyolo` 和 `cyolo pi` 都会启动 Pi。裸 `cyolo` 的默认行为已经从旧入口改为 Pi，旧 Claude/Codex 入口使用 `cc`、`claude`、`cx` 或 `codex`。

modsearch 使用宿主已有包和配置。构建或首次创建容器时，入口解析 `$HOME/.agents/skills/modsearch` 软链，读取包目录路径并把它以只读方式挂载；容器内的 `/usr/local/bin/modsearch` 指向该包的 `dist/main.js`。`$HOME/.modsearch` 含搜索服务 API key，属于本地专用配置，写在 `pi/docker-compose.override.yml` 只读挂载；配置内容和 secret 不写入镜像、命令行或日志。

共享 `.pi` 配置和会话目录会让多个终端看到同一状态；同时修改同一会话或配置时没有隔离保证。生产 MySQL 查询仍保留 MCP 的人工文字确认，这是无人值守流程中的明确例外。

版本不一致时，更新命令是 `cyolo pi --build`；必要时可用 `cyolo pi --allow-version-mismatch` 应急启动。缺少镜像时也必须先显式构建。`cc`、`claude`、`cx`、`codex` 保留旧入口，并显示停止维护警告。

## 开发者说明

克隆仓库后启用提交前钩子：

```sh
git config --local core.hooksPath .githooks
```

本仓库的 `.githooks/pre-commit` 会先调用全局钩子检查本机路径，再扫描暂存改动里的敏感信息：私钥、常见 token、疑似密钥赋值和敏感文件。命中时只打印文件、行号和类别，不打印具体值。扫描通过后执行 `bash -n bin/cyolo` 和全部测试（核心和插件），未通过则拒绝提交。

Git 不会在 clone 时自动启用仓库钩子，每个新 clone 需要执行一次上面的命令。

跳过密钥扫描：`SKIP_SECRET_CHECK=1 git commit ...`；跳过全局路径检查：`SKIP_LOCAL_PATH_CHECK=1 git commit ...`；跳过语法和测试检查：`SKIP_TEST_CHECK=1 git commit ...`；全部跳过：`git commit --no-verify`。

测试使用标准库和 Docker 边界替身，以下命令与提交钩子一致：

```sh
python3 -m unittest discover -s tests
python3 -m unittest discover -s plugins/agent-gateway/tests
bash -n bin/cyolo
```

真实 Docker 和 Pi 启动检查由人工验证；测试不会执行生产 SQL。

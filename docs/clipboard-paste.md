# 容器内粘贴截图

本文记录一件事：容器里的 Pi 怎么读 Windows 剪贴板里的截图。

记录时的仓库状态：分支 `main`，基准提交 `2acc406`。记录日期 2026-11-11。

## 0. 决定（本期）

**镜像装 `wl-clipboard`；WSLg 的挂载和变量写本地覆盖文件。**

理由：容器里能用的只剩 Wayland 这一条路。它依赖宿主 `/mnt/wslg`，不是所有机器都有，所以配置放 `pi/docker-compose.override.yml`（不提交），镜像里的 `wl-clipboard` 放 `Dockerfile`。

`Alt+V` 因此恢复，不再需要把图片存成文件再传路径。

## 1. Pi 读剪贴板的顺序

代码在 `dist/utils/clipboard-image.js` 的 `readClipboardImage`，按顺序试四条：

1. `wl-paste`（设置了 `WAYLAND_DISPLAY`，或在 WSL 里）
2. `xclip`（X11）
3. `powershell.exe`（只在 WSL 里，用 `[Clipboard]::GetImage()` 取图）
4. 原生剪贴板接口

拿到图后再判断格式：不是 PNG/JPEG/WebP/GIF 的，用 photon 转成 PNG。

容器里前三条的实测结果：

| 路径 | 容器里的情况 |
| --- | --- |
| `wl-paste` | 不装就没有；原来也没挂 `/mnt/wslg`，装了也连不上 |
| `xclip` | 没装 |
| `powershell.exe` | 文件在 `/mnt/c` 下，但执行报 `UtilBindVsockAnyPort:309: socket failed` |

最后一条的意思是：WSL 互操作要经 vsock 找宿主服务，容器里连不上。所以宿主上能用 `Alt+V`，进容器就失效。

## 2. X11 那条路为什么也放弃

容器能连 WSLg 的 X11 套接字（`/tmp/.X11-unix/X0`），握手成功，不用认证。但向剪贴板属主要 `TARGETS` 时：

- 属主 `0x109` 立刻拒绝；
- 属主 `0x200001` 3 秒超时，一个字节不回。

带服务器真实时间戳重试也是同样结果。装 `xclip` 只会让每次粘贴先卡 3 秒再失败，所以没装。

## 3. 采用的做法

镜像里装工具：

```dockerfile
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git openssh-client python3 python3-pip python3-venv sudo jq ripgrep wl-clipboard \
    && rm -rf /var/lib/apt/lists/*
```

本地覆盖文件里暴露 WSLg 的服务：

```yaml
services:
  pi:
    volumes:
      - /mnt/wslg:/mnt/wslg:ro
    environment:
      WAYLAND_DISPLAY: wayland-0
      XDG_RUNTIME_DIR: /mnt/wslg/runtime-dir
```

三点说明：

- `XDG_RUNTIME_DIR` 指 `/mnt/wslg/runtime-dir`。容器内的 `/run/user/1000` 里没有 `wayland-0`，指过去会连不上。
- 不设 `DISPLAY`。读剪贴板走 Wayland，不走 X11。
- `/mnt/wslg` 用只读挂载。读剪贴板只需要连套接字，不需要写。

## 4. 实测结果

2026-11-11，宿主 WSL 实例 `Ubuntu-H`，容器由 `cyolo-pi:latest` 临时启动。

截图在剪贴板里时：

| 位置 | `wl-paste --list-types` |
| --- | --- |
| 宿主机 | `image/bmp` |
| 临时容器（挂了 `/mnt/wslg`） | `image/bmp` |

容器里跑 Pi 自己的 `readClipboardImage`：

```
结果: mime=image/png 字节=337289 头=137,80,78,71,13,10,26,10
```

头 4 字节是 PNG 魔数。说明整条链通了：Windows 剪贴板 → WSLg Weston → 容器 `wl-paste` → Pi 转 PNG。

BMP 转换单独验过两种：24 位未压缩，以及 32 位 `BI_BITFIELDS`（WSLg 用的那种）。两种都能转出 PNG。

## 5. 已知限制

- WSLg 只把 Windows 图片转成 BMP。上游 issue 见 microsoft/wslg#833，2022 年开，至今 open。Pi 侧已能处理，所以不影响使用。
- 换图后剪贴板类型会立刻变化。想确认当前是不是图，跑 `wl-paste --list-types`。
- 改了覆盖文件必须重建容器。容器重建后，容器里已有的 Pi 进程要重启才会带上新环境变量。
- 只有 WSL2 + WSLg 的宿主有 `/mnt/wslg`。其他机器上不要写这组挂载。

## 6. 没采用的方案

| 方案 | 为什么没采用 |
| --- | --- |
| 容器里放假 `xclip`，转去读共享目录里的文件 | Windows 侧还得写脚本把图存进去，多一个要维护的环节 |
| PowerToys Advanced Paste 把图存成文件 | 能用，但仍要传文件路径，没解决"粘贴" |
| `wsl-clip-bridge` 一类宿主侧桥 | 依赖宿主常驻进程和 Wayland 套接字，容器里同样要挂 `/mnt/wslg`，比现方案多一层 |
| Pi 扩展 `pi-wsl-clipboard`、`@guwidoe/pi-clipboard-image` | 都要求 `powershell.exe` 和 `wslpath` 可用，容器里做不到 |

## 7. 自查

进容器后，先截图，再跑：

```sh
wl-paste --list-types
```

出现 `image/bmp` 说明链路通。然后在 Pi 里按 `Alt+V`。

连不上时按顺序查：`ls /mnt/wslg/runtime-dir` 有没有 `wayland-0`、`echo $WAYLAND_DISPLAY $XDG_RUNTIME_DIR` 是不是上面那两个值。

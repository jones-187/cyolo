#!/usr/bin/env bash
set -euo pipefail

die() { printf '安装失败：%s\n' "$*" >&2; exit 1; }

[[ ${EUID:-$(id -u)} -eq 0 ]] || die '请用 sudo 运行这个脚本。'

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
REPO_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/../../.." && pwd -P)
ENTRY="$REPO_DIR/plugins/local-mcp/bin/cyolo-local-mcp"
[[ -x $ENTRY ]] || die "找不到插件启动入口：$ENTRY"

TARGET_USER=${SUDO_USER:-$(stat -c '%U' "$REPO_DIR")}
if [[ -z $TARGET_USER || $TARGET_USER == root ]]; then
    die '无法判断运行服务的普通用户，请用普通用户的 sudo 执行。'
fi
TARGET_HOME=$(getent passwd "$TARGET_USER" | cut -d: -f6)
TARGET_GROUP=$(id -gn "$TARGET_USER")
[[ -n $TARGET_HOME && -d $TARGET_HOME ]] || die "找不到用户 $TARGET_USER 的家目录。"
WORKDIR="$TARGET_HOME/projects"
[[ -d $WORKDIR ]] || die "工作目录不存在：$WORKDIR"
PORT=3006

SERVICE_ACTIVE=0
if systemctl is-active --quiet cyolo-local-mcp 2>/dev/null; then
    SERVICE_ACTIVE=1
fi

if [[ $SERVICE_ACTIVE -eq 0 ]] && command -v ss >/dev/null 2>&1; then
    if ss -ltnH 2>/dev/null | awk '{print $4}' | grep -Eq "[:.]${PORT}$"; then
        printf '端口 %s 已被占用，先停掉占用它的程序再运行本脚本。\n' "$PORT" >&2
        ss -ltnp 2>/dev/null | grep -E "[:.]${PORT}[[:space:]]" >&2 || true
        exit 1
    fi
fi

UNIT_PATH=/etc/systemd/system/cyolo-local-mcp.service
cat > "$UNIT_PATH" <<EOF
[Unit]
Description=cyolo local MCP server for MCP SuperAssistant G
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=$TARGET_USER
Group=$TARGET_GROUP
WorkingDirectory=$REPO_DIR/plugins/local-mcp
Environment="PATH=/usr/local/bin:/usr/bin:/bin"
Environment="HOME=$TARGET_HOME"
ExecStart=$ENTRY --host 0.0.0.0 --port $PORT --workdir $WORKDIR --timeout 110
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable cyolo-local-mcp
systemctl restart cyolo-local-mcp

sleep 1
if systemctl is-active --quiet cyolo-local-mcp; then
    printf '服务已启动：cyolo-local-mcp\n'
else
    printf '服务没有正常启动，查看日志：journalctl -u cyolo-local-mcp -n 80 --no-pager\n' >&2
    systemctl --no-pager --full status cyolo-local-mcp >&2 || true
    exit 1
fi

if command -v curl >/dev/null 2>&1; then
    reply=$(curl -sS --max-time 3 -X POST "http://localhost:${PORT}/mcp" \
        -H 'Content-Type: application/json' \
        -d '{"jsonrpc":"2.0","id":1,"method":"ping"}' || true)
    if [[ $reply == *'"result":{}'* || $reply == *'"result": {}'* ]]; then
        printf 'MCP ping 正常：%s\n' "$reply"
    else
        printf 'MCP ping 没拿到预期结果：%s\n' "${reply:-没有响应}" >&2
        exit 1
    fi
fi

printf '\n接下来在 Chrome 扩展 MCP SuperAssistant G 里：\n'
printf '  连接类型选 Streamable HTTP\n'
printf '  地址填 http://localhost:%s/mcp\n' "$PORT"
printf '查看日志：cd %s && journalctl -u cyolo-local-mcp -f\n' "$REPO_DIR"

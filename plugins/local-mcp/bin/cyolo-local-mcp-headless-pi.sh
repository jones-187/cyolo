#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
REPO_DIR=$(CDPATH= cd -- "$PLUGIN_DIR/../.." && pwd -P)
CONTAINER=pi_yolo_env

# shellcheck source=../../../scripts/cyolo_env.sh
source "$REPO_DIR/scripts/cyolo_env.sh"

die() { printf 'cyolo-local-mcp-headless: %s\n' "$*" >&2; exit 1; }

workdir=
mode=
timeout_sec=110
while (($#)); do
    case $1 in
        --workdir)
            [[ $# -ge 2 ]] || die '--workdir 缺少参数'
            workdir=$2
            shift 2
            ;;
        --mode)
            [[ $# -ge 2 ]] || die '--mode 缺少参数'
            mode=$2
            shift 2
            ;;
        --timeout)
            [[ $# -ge 2 ]] || die '--timeout 缺少参数'
            timeout_sec=$2
            shift 2
            ;;
        *) die "不支持的参数：$1" ;;
    esac
done
[[ -n $workdir ]] || die '必须指定 --workdir'
case $mode in
    investigate|implement|summarize) ;;
    *) die '--mode 只能是 investigate、implement 或 summarize' ;;
esac
[[ $timeout_sec =~ ^[1-9][0-9]*$ ]] || die '--timeout 必须是正整数'

workdir=$(realpath -m -- "$workdir")
projects_root=$(realpath -m -- "$HOME/projects")
if ! cyolo_path_under_root "$workdir" "$projects_root" && ! cyolo_path_under_root "$workdir" /tmp; then
    die "workdir 不在允许范围：$workdir"
fi
[[ -d $workdir ]] || die "workdir 不存在或不是目录：$workdir"

command -v docker >/dev/null || die '找不到 Docker 命令。'

cyolo_load_plugin_env "$REPO_DIR"
cyolo_env_args

readonly_extension="$REPO_DIR/plugins/local-mcp/pi/readonly-extension.ts"
pi_args=(pi -p --no-session --no-mcp)
if [[ $mode == investigate ]]; then
    pi_args+=(--no-extensions -e "$readonly_extension" --tools read,grep,find,ls,bash)
elif [[ $mode == summarize ]]; then
    pi_args+=(--no-extensions --no-tools --no-skills --no-context-files)
fi

exec docker exec -i --user "$(id -un)" --workdir "$workdir" \
    "${CYOLO_ENV_ARGS[@]}" "$CONTAINER" \
    timeout --signal=TERM --kill-after=2 "${timeout_sec}s" "${pi_args[@]}"

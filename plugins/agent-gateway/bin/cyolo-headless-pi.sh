#!/usr/bin/env bash
set -euo pipefail

PLUGIN_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
REPO_DIR=$(CDPATH= cd -- "$PLUGIN_DIR/../.." && pwd -P)
CONTAINER=pi_yolo_env

# shellcheck source=../../../scripts/cyolo_env.sh
source "$REPO_DIR/scripts/cyolo_env.sh"

die() { printf 'cyolo-headless: %s\n' "$*" >&2; exit 1; }

workdir=
while (($#)); do
    case $1 in
        --workdir)
            [[ $# -ge 2 ]] || die '--workdir 缺少参数'
            workdir=$2
            shift 2
            ;;
        *) die "不支持的参数：$1" ;;
    esac
done
[[ -n $workdir ]] || die '必须指定 --workdir'

workdir=$(realpath -m -- "$workdir")
projects_root=$(realpath -m -- "$HOME/projects")
if ! cyolo_path_under_root "$workdir" "$projects_root" && ! cyolo_path_under_root "$workdir" /tmp; then
    die "workdir 不在允许范围：$workdir"
fi

command -v docker >/dev/null || die '找不到 Docker 命令。'

cyolo_load_plugin_env "$REPO_DIR"
cyolo_env_args

exec docker exec -i --user "$(id -un)" --workdir "$workdir" \
    "${CYOLO_ENV_ARGS[@]}" "$CONTAINER" pi -p --no-session

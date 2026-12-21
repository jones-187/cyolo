# 核心共用逻辑：按名字透传宿主环境变量给容器，黑名单排除运行时变量。
# 被 bin/cyolo 和插件里的无头入口引用。

cyolo_env_args() {
    CYOLO_ENV_ARGS=()
    local name
    while IFS= read -r name; do
        case $name in
            HOME|USER|LOGNAME|PATH|PWD|OLDPWD|SHELL|SHLVL|_|HOSTNAME|HOST_HOME|HOST_USER|HOST_UID|HOST_GID|PROJECT_PATH|CYOLO_ROOT|PI_VERSION|MODSEARCH_PACKAGE_DIR|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|CDPATH) continue ;;
            NVM_*|SDKMAN_*|JAVA_HOME|MAVEN_HOME|M2_HOME|NODE_PATH|NODE_OPTIONS|PYTHONHOME|PYTHONPATH|VIRTUAL_ENV|CONDA_PREFIX|LD_PRELOAD|LD_LIBRARY_PATH) continue ;;
            XDG_RUNTIME_DIR|DBUS_SESSION_BUS_ADDRESS|SSH_AUTH_SOCK|DISPLAY|WAYLAND_DISPLAY|TMPDIR|TMP|TEMP) continue ;;
            PI_CODING_AGENT_DIR|PI_CODING_AGENT_SESSION_DIR|UV_CACHE_DIR|UV_TOOL_DIR|UV_TOOL_BIN_DIR|UV_PYTHON|UV_PYTHON_INSTALL_DIR|UV_PYTHON_DOWNLOADS) continue ;;
            GIT_DIR|GIT_WORK_TREE|GIT_INDEX_FILE|GIT_CONFIG_GLOBAL|GIT_CONFIG_SYSTEM|GIT_SSH|GIT_SSH_COMMAND) continue ;;
        esac
        [[ $name =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] && CYOLO_ENV_ARGS+=(--env "$name")
    done < <(compgen -e)
}

# 执行可选插件的环境变量准备脚本；没有插件文件时什么也不做。
cyolo_load_plugin_env() {
    local repo_root=$1 hook
    for hook in "$repo_root"/plugins/*/bin/cyolo-env.sh; do
        if [[ -r $hook ]]; then
            source "$hook"
        fi
    done
}

# 判断路径是否等于根目录或在根目录下；调用前双方都应是 realpath 结果。
cyolo_path_under_root() {
    local path=$1 root=$2
    [[ $path == "$root" || $path == "$root"/* ]]
}

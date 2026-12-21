# agent-gateway 插件的环境变量准备钩子。
# 由核心 cyolo_load_plugin_env 加载：从宿主 0600 文件读 token 到环境，
# 之后 cyolo_env_args 会和其他变量一样只按名字带进容器。

cyolo_load_agent_gateway_token() {
    local state_root=${XDG_STATE_HOME:-$HOME/.local}/state
    local token_file=${CYOLO_AGENT_GATEWAY_TOKEN_FILE:-$state_root/cyolo-agent-gateway/token}
    if [[ -z ${CYOLO_AGENT_GATEWAY_TOKEN:-} && -r $token_file ]]; then
        CYOLO_AGENT_GATEWAY_TOKEN=$(<"$token_file")
        export CYOLO_AGENT_GATEWAY_TOKEN
    fi
    unset CYOLO_AGENT_GATEWAY_TOKEN_FILE
}

cyolo_load_agent_gateway_token

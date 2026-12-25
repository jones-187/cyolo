# local-mcp 插件的环境变量准备钩子。
# 模型 API key 由宿主服务进程从 ~/.config/cyolo/env 读取后按名字透传，
# 这里不需要再向容器注入插件专属变量；保留钩子入口便于以后扩展。

cyolo_load_local_mcp_env() {
    :
}

cyolo_load_local_mcp_env

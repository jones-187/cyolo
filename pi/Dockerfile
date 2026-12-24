FROM node:24-bookworm

ARG HOST_USER=developer
ARG HOST_UID=1000
ARG HOST_GID=1000
ARG HOST_HOME=/home/developer
ARG PI_VERSION

# 构建期依赖全部走国内源：apt 用阿里云，npm 用 npmmirror，pip 和 uv 用阿里云 PyPI 镜像。
# 宿主传入的代理照常生效（代理会按域名分流），但国内域名加入 NO_PROXY 直连：
# 这样代理不可达时构建也不会失败，没有梯子也能构建完整镜像。
# 基础镜像仍是 Docker Hub 的 node:24-bookworm，由 Docker 守护进程拉取；
# 本机已有该镜像时不联网，换新机器时才需要拉一次。
# wl-clipboard 提供 wl-paste，Pi 靠它从 WSLg 的 Wayland 剪贴板读 Windows 截图。
# chromium 是无头截图 HTML 用的浏览器，容器里要加 --no-sandbox --disable-dev-shm-usage；
# fonts-noto-cjk 提供中文字体，缺字体时页面里的中文会渲染成方块。
RUN NO_PROXY="${NO_PROXY:+${NO_PROXY},}aliyun.com,npmmirror.com" \
    && export NO_PROXY no_proxy="$NO_PROXY" \
    && sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl git openssh-client sshpass python3 python3-pip python3-venv sudo jq ripgrep wl-clipboard \
    chromium fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

RUN if getent group "${HOST_GID}" >/dev/null; then \
        previous_group=$(getent group "${HOST_GID}" | cut -d: -f1); \
        if [ "${previous_group}" != "${HOST_USER}" ]; then groupmod -n "${HOST_USER}" "${previous_group}"; fi; \
    else groupadd -g "${HOST_GID}" "${HOST_USER}"; fi \
    && if getent passwd "${HOST_UID}" >/dev/null; then \
        previous_user=$(getent passwd "${HOST_UID}" | cut -d: -f1); \
        if [ "${previous_user}" != "${HOST_USER}" ]; then usermod -l "${HOST_USER}" "${previous_user}"; fi; \
        usermod -d "${HOST_HOME}" -m -g "${HOST_GID}" -s /bin/bash "${HOST_USER}"; \
    else useradd -m -d "${HOST_HOME}" -u "${HOST_UID}" -g "${HOST_GID}" -s /bin/bash "${HOST_USER}"; fi \
    && mkdir -p "${HOST_HOME}/.cache/uv" \
    && chown -R "${HOST_UID}:${HOST_GID}" "${HOST_HOME}" \
    && printf '%s ALL=(ALL) NOPASSWD:ALL\n' "${HOST_USER}" > /etc/sudoers.d/pi-yolo \
    && chmod 0440 /etc/sudoers.d/pi-yolo

ENV UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_PYTHON_DOWNLOADS=never

# 宿主挂载的 mysql-query-diagnostics 技能带 Redis 工具，它在函数内懒加载 import redis，
# 所以镜像里要预先装好，不能依赖宿主的 Python 包。
# 容器 Python 3.11.2 低于 3.11.3，redis 的 Requires-Dist 标记会自动带入 async_timeout。
RUN NO_PROXY="${NO_PROXY:+${NO_PROXY},}aliyun.com,npmmirror.com" \
    && export NO_PROXY no_proxy="$NO_PROXY" \
    && test -n "${PI_VERSION}" \
    && npm install --global --registry=https://registry.npmmirror.com "@earendil-works/pi-coding-agent@${PI_VERSION}" \
    && python3 -m pip install --break-system-packages --index-url https://mirrors.aliyun.com/pypi/simple 'PyYAML>=5.4' 'sqlglot>=24.0' 'PyMySQL>=1.1' 'redis>=5.0' uv \
    && uv tool install --default-index https://mirrors.aliyun.com/pypi/simple --python /usr/bin/python3 mcp-grafana \
    && uvx --offline --default-index https://mirrors.aliyun.com/pypi/simple --python /usr/bin/python3 mcp-grafana --help >/dev/null \
    && git config --system core.quotepath false \
    && git config --system core.editor vim

ARG MODSEARCH_PACKAGE_DIR
RUN test -n "${MODSEARCH_PACKAGE_DIR}" \
    && ln -s "${MODSEARCH_PACKAGE_DIR}/dist/main.js" /usr/local/bin/modsearch

ENV HOME=${HOST_HOME} \
    USER=${HOST_USER} \
    LOGNAME=${HOST_USER} \
    JAVA_HOME=/opt/java \
    MAVEN_HOME=/opt/maven \
    UV_CACHE_DIR=${HOST_HOME}/.cache/uv \
    PATH=/opt/maven/bin:/opt/java/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

USER ${HOST_USER}
WORKDIR /tmp
CMD ["sleep", "infinity"]

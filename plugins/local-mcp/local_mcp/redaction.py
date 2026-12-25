"""工具输出去敏。

只靠规则做最佳努力脱敏：常见密钥格式、鉴权头、敏感赋值和 URL 凭据。
占位值（example、fake、test、REPLACE_ME 等）保留，避免误伤代码和测试样例。
"""

from __future__ import annotations

import re

PLACEHOLDER_RE = re.compile(
    r"(?i)(?:"
    r"(?:^|[^A-Za-z])(?:fake|example|placeholder|dummy|test|sample|"
    r"change[_-]?me|redact|your|replace)(?![A-Za-z])"
    r"|\$\{?[A-Za-z_]"
    r"|<[^>]+>"
    r"|^\*+$"
    r"|^x{4,}$"
    r")"
)

TOKEN_PATTERNS = (
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    (
        "jwt",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}\b"
        ),
    ),
)

PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
)
HEADER_RE = re.compile(
    r"(?im)^([ \t]*(?:Authorization|Proxy-Authorization|Cookie|Set-Cookie)[ \t]*:[ \t]*)(.+)$"
)
BEARER_RE = re.compile(r"(?i)\bBearer\s+([A-Za-z0-9._~+/=-]{8,})\b")
QUOTED_ASSIGN_RE = re.compile(
    r"""(?i)(["']?\b(?:[A-Za-z0-9]+[_-])*(?:key|token|secret|password|passwd)\b["']?)"""
    r"""(\s*[:=]\s*)(['"])([^'"]{8,})\3"""
)
BARE_ASSIGN_RE = re.compile(
    r"""\b((?:[A-Z][A-Z0-9]*_)*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD))\b(\s*=\s*)([^\s'"`]{8,})"""
)
YAML_ASSIGN_RE = re.compile(
    r"""(?m)^([ \t]*(?:- [ \t]*)?)"""
    r"""(["']?\b(?:[A-Za-z0-9]+[_-])*(?:key|token|secret|password|passwd)\b["']?[ \t]*:[ \t]+)"""
    r"""([^\s#'"\[][^#\n]*?)([ \t]*)(#.*)?$"""
)
URL_USERINFO_RE = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)([^@\s/]+)(@)"
)
URL_TOKEN_USER_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]{16,})(@)")


def is_placeholder(value: str) -> bool:
    value = value.strip().strip("'\"")
    if not value:
        return True
    return bool(PLACEHOLDER_RE.search(value))


def redact_text(text: str) -> tuple[str, int]:
    """返回脱敏后的文本和替换次数。"""
    if not text:
        return text, 0
    count = 0

    def replace_private_key(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(0)):
            return match.group(0)
        count += 1
        return "[已脱敏:private_key]"

    result = PRIVATE_KEY_RE.sub(replace_private_key, text)

    def replace_header(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(2)):
            return match.group(0)
        count += 1
        return f"{match.group(1)}[已脱敏:header]"

    result = HEADER_RE.sub(replace_header, result)

    for category, pattern in TOKEN_PATTERNS:
        def replace_token(match: re.Match, category: str = category) -> str:
            nonlocal count
            if is_placeholder(match.group(0)):
                return match.group(0)
            count += 1
            return f"[已脱敏:{category}]"

        result = pattern.sub(replace_token, result)

    def replace_bearer(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(1)):
            return match.group(0)
        count += 1
        prefix = match.group(0)[: match.start(1) - match.start(0)]
        return f"{prefix}[已脱敏:bearer_token]"

    result = BEARER_RE.sub(replace_bearer, result)

    def replace_quoted_assign(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(4)):
            return match.group(0)
        count += 1
        return (
            f"{match.group(1)}{match.group(2)}{match.group(3)}"
            f"[已脱敏:secret_assignment]{match.group(3)}"
        )

    result = QUOTED_ASSIGN_RE.sub(replace_quoted_assign, result)

    def replace_bare_assign(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(3)):
            return match.group(0)
        count += 1
        return f"{match.group(1)}{match.group(2)}[已脱敏:secret_assignment]"

    result = BARE_ASSIGN_RE.sub(replace_bare_assign, result)

    def replace_yaml_assign(match: re.Match) -> str:
        nonlocal count
        value = match.group(3).strip()
        if len(value) < 8 or is_placeholder(value):
            return match.group(0)
        count += 1
        return (
            f"{match.group(1)}{match.group(2)}"
            f"[已脱敏:secret_assignment]{match.group(4)}{match.group(5) or ''}"
        )

    result = YAML_ASSIGN_RE.sub(replace_yaml_assign, result)

    def replace_url_password(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(2)):
            return match.group(0)
        count += 1
        return f"{match.group(1)}[已脱敏:url_password]{match.group(3)}"

    result = URL_USERINFO_RE.sub(replace_url_password, result)

    def replace_url_user(match: re.Match) -> str:
        nonlocal count
        if is_placeholder(match.group(2)):
            return match.group(0)
        count += 1
        return f"{match.group(1)}[已脱敏:url_token]{match.group(3)}"

    result = URL_TOKEN_USER_RE.sub(replace_url_user, result)
    return result, count

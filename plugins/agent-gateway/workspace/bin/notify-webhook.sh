#!/usr/bin/env bash
# 企微群机器人 webhook 封装（markdown 消息，可附带一个文件）。
#
# 用法：
#   notify-webhook.sh <标题> [正文] [--file <路径>]
#   printf '%s' "$body" | notify-webhook.sh <标题> [--file <路径>]
#
# 标题自动作为二级标题（## ）写入；正文按企微 markdown 子集写，
# 语法和示例见 README.md 的「推送」节。
# 带 --file 时先上传文件，再发 markdown 摘要，最后发群文件。普通文件上限 20MB。
#
# 环境变量（按顺序取第一个非空的）：
#   DAGU_WEBHOOK_URL  专用地址。
#   QY_WEBHOOK_URL    已有的企微群机器人地址，复用时可只配这一处。
# 值里带 key，只放宿主机 ~/.config/cyolo/env。
#
# 内容超过企微 markdown 4096 字节上限时截断，并标注“...(截断)”。
set -euo pipefail

url=${DAGU_WEBHOOK_URL:-${QY_WEBHOOK_URL:-}}
if [ -z "$url" ]; then
    echo "缺少环境变量 DAGU_WEBHOOK_URL 或 QY_WEBHOOK_URL" >&2
    exit 1
fi

file_path=""
positional=()
while [ $# -gt 0 ]; do
    case "$1" in
        --file)
            if [ -n "$file_path" ]; then
                echo "一次只能附带一个文件" >&2
                exit 1
            fi
            if [ $# -lt 2 ] || [ -z "$2" ]; then
                echo "--file 需要文件路径" >&2
                exit 1
            fi
            file_path=$2
            shift 2
            ;;
        *)
            positional+=("$1")
            shift
            ;;
    esac
done

if [ ${#positional[@]} -lt 1 ]; then
    echo "用法：notify-webhook.sh <标题> [正文] [--file <路径>]" >&2
    exit 1
fi
if [ ${#positional[@]} -gt 2 ]; then
    echo "参数过多；正文含空格时请加引号或改用标准输入" >&2
    exit 1
fi

title=${positional[0]}
body=${positional[1]:-}
if [ -z "$(printf '%s' "$title" | tr -d '[:space:]')" ]; then
    echo "标题不能为空" >&2
    exit 1
fi
if [ ${#positional[@]} -lt 2 ] && [ ! -t 0 ]; then
    body=$(cat)
fi

if [ -n "$file_path" ]; then
    if [ ! -f "$file_path" ] || [ ! -r "$file_path" ]; then
        echo "附件不存在或不可读：$file_path" >&2
        exit 1
    fi
    file_size=$(wc -c < "$file_path")
    if [ "$file_size" -le 5 ]; then
        echo "附件太小，企微要求大于 5 字节" >&2
        exit 1
    fi
    if [ "$file_size" -gt 20971520 ]; then
        echo "附件超过企微 20MB 上限：$file_path" >&2
        exit 1
    fi
fi

payload=$(python3 - "$title" "$body" <<'PY'
import json
import sys

title, body = sys.argv[1], sys.argv[2]
title = title.replace("\r", " ").replace("\n", " ").strip()
content = f"## {title}" if not body else f"## {title}\n\n{body}"
limit = 4096
raw = content.encode("utf-8")
if len(raw) > limit:
    marker = "\n\n> ...(截断)"
    cut = limit - len(marker.encode("utf-8"))
    content = raw[:cut].decode("utf-8", "ignore") + marker
print(
    json.dumps(
        {"msgtype": "markdown", "markdown": {"content": content}},
        ensure_ascii=False,
    )
)
PY
)

send_payload() {
    local body_json=$1
    local resp code data errcode
    resp=$(curl -sS -m 10 -X POST "$url" \
        -H 'Content-Type: application/json' \
        --data-binary "$body_json" \
        -w $'\n%{http_code}')
    code=${resp##*$'\n'}
    data=${resp%$'\n'*}
    if [ "$code" != "200" ]; then
        echo "webhook HTTP $code: $data" >&2
        return 1
    fi
    errcode=$(printf '%s' "$data" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("errcode", ""))' 2>/dev/null || true)
    if [ "$errcode" != "0" ]; then
        echo "webhook 返回失败: $data" >&2
        return 1
    fi
}

media_id=""
if [ -n "$file_path" ]; then
    upload_url=$(python3 - "$url" <<'PY'
import sys
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

u = urlsplit(sys.argv[1])
if u.path.rstrip("/").endswith("/send"):
    path = u.path.rstrip("/")[: -len("/send")] + "/upload_media"
else:
    path = u.path.rstrip("/") + "/upload_media"
query = dict(parse_qsl(u.query, keep_blank_values=True))
query["type"] = "file"
print(urlunsplit((u.scheme, u.netloc, path, urlencode(query), u.fragment)))
PY
)
    upload_resp=$(curl -sS -m 30 -X POST "$upload_url" \
        -F "media=@$file_path" \
        -w $'\n%{http_code}')
    upload_code=${upload_resp##*$'\n'}
    upload_data=${upload_resp%$'\n'*}
    if [ "$upload_code" != "200" ]; then
        echo "上传附件 HTTP $upload_code: $upload_data" >&2
        exit 1
    fi
    media_id=$(printf '%s' "$upload_data" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("media_id","") if d.get("errcode")==0 else "")' 2>/dev/null || true)
    if [ -z "$media_id" ]; then
        echo "上传附件失败: $upload_data" >&2
        exit 1
    fi
fi

send_payload "$payload"

if [ -n "$media_id" ]; then
    file_payload=$(python3 - "$media_id" <<'PY'
import json
import sys

print(
    json.dumps(
        {"msgtype": "file", "file": {"media_id": sys.argv[1]}},
        ensure_ascii=False,
    )
)
PY
)
    send_payload "$file_payload"
fi

echo "ok"

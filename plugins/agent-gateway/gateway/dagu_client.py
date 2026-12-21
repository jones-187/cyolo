"""Dagu REST API 适配层。

网关只通过 Dagu 的 REST API 读写 DAG 和运行记录，不直接写 Dagu 的 DAG 目录。
初版只提供 REST 实现；CLI 兜底只保留接口位置。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class DaguError(RuntimeError):
    """Dagu API 调用失败。保留 HTTP 状态码和错误码供网关判断。"""

    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class DaguClient:
    """网关依赖的 Dagu 接口。"""

    def create_dag(self, name, spec):
        raise NotImplementedError

    def update_dag(self, name, spec):
        raise NotImplementedError

    def ensure_dag(self, name, spec):
        raise NotImplementedError

    def get_spec(self, name):
        raise NotImplementedError

    def set_suspend(self, name, suspend):
        raise NotImplementedError

    def start_dag(self, name, dag_run_id, labels=None, singleton=True):
        raise NotImplementedError

    def get_run(self, name, run_id):
        raise NotImplementedError

    def list_runs(self, name, limit=20):
        raise NotImplementedError

    def list_runs_page(self, name, limit=20, cursor=None):
        return self.list_runs(name, limit=limit), None

    def stop_run(self, name, run_id):
        raise NotImplementedError

    def dequeue_run(self, name, run_id):
        raise NotImplementedError

    def delete_run(self, name, run_id):
        raise NotImplementedError

    def delete_dag(self, name):
        raise NotImplementedError

    def get_step_log(self, name, run_id, step, stream="stdout", tail=200):
        raise NotImplementedError


class RestDaguClient(DaguClient):
    """通过 Dagu REST API 操作。默认绕过宿主代理直连本机 Dagu。"""

    def __init__(self, base_url, api_key, timeout=15):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        # 显式禁用代理：宿主 HTTP_PROXY 会把 127.0.0.1 请求也带走。
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _request(self, method, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", "replace")
            code = None
            message = raw[:300] or error.reason
            try:
                payload = json.loads(raw)
                code = payload.get("code")
                message = payload.get("message") or message
            except (ValueError, AttributeError):
                pass
            raise DaguError(
                f"Dagu API {method} {path} 返回 {error.code}: {message}",
                error.code,
                code,
            ) from None
        except urllib.error.URLError as error:
            raise DaguError(
                f"无法连接 Dagu API {method} {path}: {error.reason}"
            ) from None

    def create_dag(self, name, spec):
        _, payload = self._request("POST", "/dags", {"name": name, "spec": spec})
        return payload

    def update_dag(self, name, spec):
        _, payload = self._request("PUT", f"/dags/{name}/spec", {"spec": spec})
        return payload

    def ensure_dag(self, name, spec):
        try:
            payload = self.get_spec(name)
        except DaguError as exc:
            if exc.status != 404:
                raise
            self.create_dag(name, spec)
            return "created"
        current = payload.get("spec") if isinstance(payload, dict) else None
        if current == spec:
            return "unchanged"
        self.update_dag(name, spec)
        return "updated"

    def get_spec(self, name):
        _, payload = self._request("GET", f"/dags/{name}/spec")
        return payload

    def set_suspend(self, name, suspend):
        self._request(
            "POST",
            f"/dags/{name}/suspend",
            {"suspend": bool(suspend)},
        )

    def start_dag(self, name, dag_run_id=None, labels=None, singleton=True):
        body = {"singleton": bool(singleton)}
        if dag_run_id is not None:
            body["dagRunId"] = dag_run_id
        if labels:
            body["labels"] = list(labels)
        _, payload = self._request("POST", f"/dags/{name}/start", body)
        return payload.get("dagRunId")

    def get_run(self, name, run_id):
        quoted_run_id = urllib.parse.quote(run_id, safe="")
        _, payload = self._request("GET", f"/dag-runs/{name}/{quoted_run_id}")
        return payload.get("dagRunDetails", payload)

    def list_runs_page(self, name, limit=20, cursor=None):
        params = {"limit": int(limit)}
        if cursor:
            params["cursor"] = cursor
        query = urllib.parse.urlencode(params)
        _, payload = self._request("GET", f"/dags/{name}/dag-runs?{query}")
        runs = payload.get("dagRuns") or []
        return runs, payload.get("nextCursor")

    def list_runs(self, name, limit=20):
        runs, _ = self.list_runs_page(name, limit=limit)
        return runs[:limit]

    def stop_run(self, name, run_id):
        quoted_run_id = urllib.parse.quote(run_id, safe="")
        self._request("POST", f"/dag-runs/{name}/{quoted_run_id}/stop")

    def dequeue_run(self, name, run_id):
        # Dagu 的 dequeue 接口使用 GET。
        quoted_run_id = urllib.parse.quote(run_id, safe="")
        self._request("GET", f"/dag-runs/{name}/{quoted_run_id}/dequeue")

    def delete_run(self, name, run_id):
        # Dagu 删除运行记录返回 204，删除不存在的运行也返回 204。
        quoted_run_id = urllib.parse.quote(run_id, safe="")
        self._request("DELETE", f"/dag-runs/{name}/{quoted_run_id}")

    def delete_dag(self, name):
        # Dagu 删除 DAG 定义返回 204，不会自动删除它的运行记录。
        self._request("DELETE", f"/dags/{name}")

    def get_step_log(self, name, run_id, step, stream="stdout", tail=200):
        query = urllib.parse.urlencode({"stream": stream, "tail": int(tail)})
        quoted_run_id = urllib.parse.quote(run_id, safe="")
        quoted_step = urllib.parse.quote(step, safe="")
        _, payload = self._request(
            "GET",
            f"/dag-runs/{name}/{quoted_run_id}/steps/{quoted_step}/log?{query}",
        )
        if isinstance(payload, dict):
            content = payload.get("content")
            if isinstance(content, str):
                return content
        return ""


class CliDaguClient(DaguClient):
    """CLI 兜底占位。

    初版不启用：Dagu CLI 远程上下文同样走 REST，且没有创建、更新和 suspend 命令。
    保留这个类是为了以后需要本机只读排障时，在适配层内部替换实现。
    """

    def __init__(self, *args, **kwargs):
        raise NotImplementedError("初版不启用 CLI 兜底，请使用 RestDaguClient。")

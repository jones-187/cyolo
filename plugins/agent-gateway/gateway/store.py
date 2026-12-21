"""网关轻量索引。

索引文件只放在宿主专用目录，容器不挂载。写入使用临时文件加原子替换。
"""

from __future__ import annotations

import json
import os
from pathlib import Path


class TaskStore:
    def __init__(self, state_dir):
        self.state_dir = Path(state_dir)
        self.index_path = self.state_dir / "index.json"
        self.tasks = {}
        self._load()

    def _load(self):
        if not self.index_path.is_file():
            return
        raw = self.index_path.read_text(encoding="utf-8")
        if not raw.strip():
            return
        data = json.loads(raw)
        self.tasks = data.get("tasks") or {}

    def save(self):
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": 1, "tasks": self.tasks},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        tmp_path = self.index_path.with_name(self.index_path.name + ".tmp")
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, self.index_path)

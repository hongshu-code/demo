"""今日战报：工具调用次数、生成文件数、估算节省分钟数、模型使用占比。按天存成 JSON。"""
import json
import threading
from datetime import date
from pathlib import Path
from typing import Any, Optional


class DailyStats:
    def __init__(self, folder: Path, minutes_table: Optional[dict[str, float]] = None) -> None:
        self.folder = folder
        self.minutes = dict(minutes_table or {})
        self._lock = threading.Lock()
        self._day = ""
        self._data: dict[str, Any] = {}

    def _path(self, day: str) -> Path:
        return self.folder / f"{day}.json"

    def _ensure_day(self) -> None:
        today = date.today().isoformat()
        if today == self._day:
            return
        self._day = today
        try:
            self._data = json.loads(self._path(today).read_text(encoding="utf-8"))
        except Exception:
            self._data = {}
        for k, v in (("calls", 0), ("ok", 0), ("files", 0), ("minutes", 0.0), ("tools", {}), ("models", {})):
            self._data.setdefault(k, v)

    def _save(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self._path(self._day).write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass

    def record_tool(self, tool: str, ok: bool, files: int = 0, defer_minutes: bool = False) -> None:
        with self._lock:
            self._ensure_day()
            d = self._data
            d["calls"] += 1
            d["tools"][tool] = d["tools"].get(tool, 0) + 1
            if ok and not defer_minutes:
                d["ok"] += 1
                d["minutes"] = round(d["minutes"] + float(self.minutes.get(tool, 0)), 1)
            d["files"] += max(0, int(files))
            self._save()

    def record_minutes(self, tool: str) -> None:
        """异步任务真正成功完成后补记节省分钟数和成功次数。"""
        with self._lock:
            self._ensure_day()
            d = self._data
            d["ok"] += 1
            d["minutes"] = round(d["minutes"] + float(self.minutes.get(tool, 0)), 1)
            self._save()

    def record_files(self, n: int) -> None:
        """后台任务完成时补记生成的文件数。"""
        if n <= 0:
            return
        with self._lock:
            self._ensure_day()
            self._data["files"] += n
            self._save()

    def record_model(self, model_id: str) -> None:
        if not model_id:
            return
        with self._lock:
            self._ensure_day()
            m = self._data["models"]
            m[model_id] = m.get(model_id, 0) + 1
            self._save()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self._ensure_day()
            d = json.loads(json.dumps(self._data, ensure_ascii=False))
        total = sum(d["models"].values()) or 0
        d["model_share"] = (
            sorted(({"id": k, "n": v, "pct": round(v * 100 / total)} for k, v in d["models"].items()), key=lambda x: -x["n"])
            if total
            else []
        )
        top = sorted(d["tools"].items(), key=lambda kv: -kv[1])[:3]
        d["top_tools"] = [{"tool": k, "n": v} for k, v in top]
        d["day"] = self._day
        return d

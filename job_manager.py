"""任务车道（FIFO 排队、单车道串行、可停止）与 WorkBuddy/CodeBuddy CLI 流式执行器。"""
import ast
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("job_manager")

CREATE_NO_WINDOW = 0x08000000
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
DELIVERABLE_PRIORITY = {".py": 1, ".pptx": 1, ".png": 2, ".jpg": 2, ".jpeg": 2, ".webp": 2, ".mp4": 3, ".html": 4, ".pdf": 5, ".docx": 6, ".xlsx": 7}


def inspect_deliverables(files: list[Path]) -> list[dict[str, Any]]:
    """对产出的 .py（AST 语法树）与 .xlsx（表头结构）执行毫秒级本地工程质检。"""
    badges: list[dict[str, Any]] = []
    for p in files:
        if not p.exists() or not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext == ".py":
            try:
                src = p.read_text(encoding="utf-8-sig", errors="replace")
                ast.parse(src, filename=p.name)
                badges.append({"file": p.name, "kind": "py", "ok": True, "badge": "✅ Python AST 语法质检通过"})
            except SyntaxError as exc:
                badges.append({"file": p.name, "kind": "py", "ok": False, "badge": f"⚠️ Python 语法错误（第 {exc.lineno} 行）"})
        elif ext == ".xlsx":
            try:
                import openpyxl

                wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
                ws = wb.active
                first_row = next(ws.iter_rows(values_only=True), ())
                wb.close()
                has_head = any(str(c or "").strip() for c in first_row)
                if has_head:
                    badges.append({"file": p.name, "kind": "xlsx", "ok": True, "badge": "✅ Excel 表头结构质检通过"})
                else:
                    badges.append({"file": p.name, "kind": "xlsx", "ok": False, "badge": "⚠️ Excel 首行表头为空"})
            except Exception:
                badges.append({"file": p.name, "kind": "xlsx", "ok": False, "badge": "⚠️ Excel 文件结构异常"})
    return badges


# =============================================================================== Job & Lane
class Job:
    _seq = 0
    _seq_lock = threading.Lock()

    def __init__(
        self,
        kind: str,
        title: str,
        runner: Callable[["Job"], None],
        card_id: str = "",
        model_id: str = "",
        route_reason: str = "",
        source: str = "voice",
        payload: Optional[dict[str, Any]] = None,
    ) -> None:
        with Job._seq_lock:
            Job._seq += 1
            self.id = f"job{Job._seq}"
        self.kind = kind
        self.title = title
        self.runner = runner
        self.card_id = card_id
        self.model_id = model_id
        self.route_reason = route_reason
        self.source = source
        self.payload = dict(payload or {})
        self.stop_event = threading.Event()
        self.done_event = threading.Event()  # 任务结束（完成/出错/停止/被移出队列）时置位，供“万能兜底”同步等待
        self.status = "queued"  # queued | running | done | error | stopped
        self.stage = "queued"
        self.stage_label = "排队等待中"
        self.progress = 5
        self.live_text = ""
        self.summary = ""
        self.files: list[str] = []
        self.created_ts = time.time()
        self.started_ts = 0.0
        self.ended_ts = 0.0
        self.proc: Optional[subprocess.Popen] = None

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "model_id": self.model_id,
            "route_reason": self.route_reason,
            "status": self.status,
            "stage": self.stage,
            "stage_label": self.stage_label,
            "progress": self.progress,
            "live_text": self.live_text,
            "summary": self.summary,
            "files": [Path(f).name for f in self.files],
            "elapsed": int((self.ended_ts or time.time()) - self.started_ts) if self.started_ts else 0,
            "updated_at": datetime.fromtimestamp(self.ended_ts or self.started_ts or self.created_ts).strftime("%H:%M:%S"),
        }


class Lane:
    """一条串行车道：同一时刻只跑一个任务，其余排队。"""

    def __init__(self, name: str, label: str, on_change: Optional[Callable[[], None]] = None) -> None:
        self.name = name
        self.label = label
        self._on_change = on_change or (lambda: None)
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._queue: deque[Job] = deque()
        self.current: Optional[Job] = None
        self.last: Optional[Job] = None
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"lane-{name}")
        self._thread.start()

    def submit(self, job: Job) -> int:
        """返回排队位置：0 表示马上开始，N 表示前面还有 N 个任务。"""
        with self._cv:
            ahead = len(self._queue) + (1 if self.current is not None else 0)
            self._queue.append(job)
            self._cv.notify()
        self._on_change()
        return ahead

    def stop_current(self) -> Optional[Job]:
        with self._lock:
            job = self.current
        if job is None:
            return None
        job.stop_event.set()
        if job.proc is not None:
            kill_proc_tree(job.proc)
        return job

    def clear_queue(self) -> list[Job]:
        with self._lock:
            dropped = list(self._queue)
            self._queue.clear()
        for j in dropped:
            j.status = "stopped"
            j.stage = "stopped"
            j.stage_label = "已取消排队"
            lock = j.payload.get("lock")
            if lock is not None:
                with lock:
                    j.payload["finished"] = True
            j.done_event.set()
        self._on_change()
        return dropped

    def busy(self) -> bool:
        with self._lock:
            return self.current is not None or bool(self._queue)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "label": self.label,
                "current": self.current.brief() if self.current else None,
                "queued": [j.brief() for j in self._queue],
                "last": self.last.brief() if self.last else None,
            }

    def _loop(self) -> None:
        while True:
            with self._cv:
                while not self._queue:
                    self._cv.wait()
                job = self._queue.popleft()
                self.current = job
            job.status = "running"
            job.stage = "boot"
            job.stage_label = "正在调度执行引擎"
            job.progress = 12
            job.started_ts = time.time()
            self._on_change()
            try:
                job.runner(job)
                if job.status == "running":
                    job.status = "stopped" if job.stop_event.is_set() else "done"
            except Exception as exc:  # noqa: BLE001
                logger.exception("任务 %s 执行异常", job.id)
                job.status = "error"
                job.stage = "error"
                job.stage_label = "执行异常"
                job.summary = f"执行异常：{exc}"
            finally:
                job.ended_ts = time.time()
                if job.status == "done":
                    job.stage = "done"
                    job.stage_label = "已完成"
                    job.progress = 100
                with self._lock:
                    self.current = None
                    self.last = job
                job.done_event.set()
                self._on_change()


# =============================================================================== CLI 工具函数
def find_workbuddy_cli(cfg: dict[str, Any], base_dir: Path) -> Optional[str]:
    custom = (cfg.get("custom_cli_path") or "").strip()
    if custom and Path(custom).exists():
        return custom
    for bundled in (base_dir / "bin" / "codebuddy.exe", base_dir / "bin" / "workbuddy.exe"):
        if bundled.exists():
            return str(bundled)
    for name in cfg.get("workbuddy_cli_candidates", ["codebuddy", "workbuddy"]):
        found = shutil.which(name)
        if found:
            return found
    local_appdata = Path(os.environ.get("LOCALAPPDATA", ""))
    appdata = Path(os.environ.get("APPDATA", ""))
    for path in (
        appdata / "npm" / "codebuddy.cmd",
        appdata / "npm" / "workbuddy.cmd",
        local_appdata / "codebuddy" / "bin" / "codebuddy.exe",
        local_appdata / "Programs" / "codebuddy" / "codebuddy.exe",
        local_appdata / "Programs" / "WorkBuddy" / "workbuddy.exe",
    ):
        if path.exists():
            return str(path)
    return None


def build_child_env(cfg: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["CODEBUDDY_SKIP_GIT_BASH_CHECK"] = "1"
    if not cfg.get("use_system_proxy", False):
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env.pop(k, None)
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
    return env


def kill_proc_tree(proc: subprocess.Popen) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=8,
                creationflags=CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def snapshot_files(dirs: list[Path]) -> dict[Path, float]:
    """记录目录顶层文件的修改时间（交付区 + 桌面），用于发现新成果。"""
    snap: dict[Path, float] = {}
    for d in dirs:
        try:
            for item in d.iterdir():
                if item.is_file() and not item.name.startswith(("~$", ".")) and item.suffix.lower() not in (".tmp", ".lock", ".ini", ".lnk"):
                    snap[item] = item.stat().st_mtime
        except Exception:
            continue
    return snap


def diff_new_files(before: dict[Path, float], after: dict[Path, float]) -> list[Path]:
    return [p for p, mt in after.items() if p not in before or mt > before[p] + 0.1]


def pick_primary_deliverable(files: list[Path]) -> Optional[Path]:
    existing = [p for p in files if p.exists()]
    if not existing:
        return None
    return sorted(existing, key=lambda p: (DELIVERABLE_PRIORITY.get(p.suffix.lower(), 99), -p.stat().st_mtime))[0]


def _format_tool_use(name: str, tool_input: Any) -> str:
    inp = tool_input if isinstance(tool_input, dict) else {}
    target = inp.get("file_path") or inp.get("path") or inp.get("command") or inp.get("skill") or inp.get("prompt") or ""
    target_str = str(target).strip()
    if len(target_str) > 48:
        target_str = target_str[:45] + "..."
    low = (name or "").lower()
    if "image" in low:
        return f"🎨 正在生成图片：{target_str or name}"
    if "read" in low or "glob" in low or "grep" in low:
        return f"📖 正在读取资料：{target_str or name}"
    if "write" in low or "edit" in low or "notebook" in low:
        return f"📝 正在生成/写入文件：{target_str or name}"
    if "bash" in low or "shell" in low or "exec" in low or "powershell" in low:
        return f"⚙️ 正在执行脚本/转换文档：{target_str or name}"
    if "skill" in low:
        return f"🧩 正在调用技能：{target_str or name}"
    if "web" in low or "fetch" in low or "search" in low:
        return f"🌐 正在联网检索：{target_str or name}"
    return f"🛠️ 正在调用工具 {name}：{target_str}" if target_str else f"🛠️ 正在调用工具：{name}"


def parse_stream_line(raw_line: str) -> dict[str, Any]:
    """解析 stream-json 单行。返回 {steps, text_block, delta, thinking_delta, result, stage, stage_label, progress, tool_used}。"""
    out: dict[str, Any] = {
        "steps": [],
        "text_block": None,
        "delta": None,
        "thinking_delta": None,
        "result": None,
        "stage": None,
        "stage_label": None,
        "progress": 0,
        "tool_used": False,
    }
    line = raw_line.strip()
    if not line:
        return out
    try:
        obj = json.loads(line)
    except Exception:
        out["steps"].append(line[:120])
        return out
    if not isinstance(obj, dict):
        return out
    ev_type = (obj.get("type") or "").lower()
    if ev_type in ("system", "init"):
        if (obj.get("subtype") or "init") == "init":
            out["steps"].append("🚀 WorkBuddy 引擎已启动，正在规划任务...")
            out["stage"], out["stage_label"], out["progress"] = "boot", "引擎已启动，正在加载上下文", 20
    elif ev_type == "result":
        res = obj.get("result")
        if isinstance(res, str) and res.strip():
            out["result"] = res.strip()
        out["steps"].append("🏁 执行结束，正在整理交付文件...")
        out["stage"], out["stage_label"], out["progress"] = "finalizing", "正在整理交付文件", 95
    elif ev_type == "stream_event":
        ev = obj.get("event") if isinstance(obj.get("event"), dict) else {}
        et = ev.get("type")
        if et == "content_block_start":
            cb = ev.get("content_block") if isinstance(ev.get("content_block"), dict) else {}
            if cb.get("type") == "tool_use":
                out["steps"].append(_format_tool_use(str(cb.get("name") or "Tool"), cb.get("input")))
                out["stage"], out["stage_label"], out["progress"] = "tool", "正在调用工具执行任务", 68
                out["tool_used"] = True
        elif et == "content_block_delta":
            delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            dt = delta.get("type")
            if dt == "text_delta" and delta.get("text"):
                out["delta"] = str(delta["text"])
                out["stage"], out["stage_label"], out["progress"] = "writing", "正在生成与整理结果", 86
            elif dt == "thinking_delta" and delta.get("thinking"):
                out["thinking_delta"] = str(delta["thinking"])
                out["stage"], out["stage_label"], out["progress"] = "thinking", "正在深度思考与规划步骤", 38
    elif ev_type == "assistant":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        content = msg.get("content")
        if isinstance(content, list):
            texts = []
            for blk in content:
                if not isinstance(blk, dict):
                    continue
                btype = (blk.get("type") or "").lower()
                if btype == "thinking":
                    th = " ".join(str(blk.get("thinking") or "").split())
                    if th:
                        out["steps"].append(f"💭 思考中：{th[:60]}{'...' if len(th) > 60 else ''}")
                        out["stage"], out["stage_label"], out["progress"] = "thinking", "正在深度思考与规划步骤", 40
                elif btype == "tool_use":
                    out["steps"].append(_format_tool_use(str(blk.get("name") or "Tool"), blk.get("input")))
                    out["stage"], out["stage_label"], out["progress"] = "tool", "正在调用工具执行任务", 70
                    out["tool_used"] = True
                elif btype == "text":
                    t = str(blk.get("text") or "").strip()
                    if t:
                        texts.append(t)
                        preview = " ".join(t.split())
                        out["steps"].append(f"✍️ {preview[:70]}{'...' if len(preview) > 70 else ''}")
                        out["stage"], out["stage_label"], out["progress"] = "writing", "正在生成与整理结果", 86
            if texts:
                out["text_block"] = "\n".join(texts)
        elif isinstance(content, str) and content.strip():
            out["text_block"] = content.strip()
            out["stage"], out["stage_label"], out["progress"] = "writing", "正在生成与整理结果", 86
    elif ev_type == "content_block_start":
        cb = obj.get("content_block") if isinstance(obj.get("content_block"), dict) else {}
        if cb.get("type") == "tool_use":
            out["steps"].append(_format_tool_use(str(cb.get("name") or "Tool"), cb.get("input")))
            out["stage"], out["stage_label"], out["progress"] = "tool", "正在调用工具执行任务", 68
            out["tool_used"] = True
    return out


class StreamResult:
    def __init__(self) -> None:
        self.rc = -1
        self.raw_lines: list[str] = []
        self.text_blocks: list[str] = []
        self.delta_text = ""
        self.result_text: Optional[str] = None
        self.timed_out = False
        self.tool_used = False
        self.elapsed = 0.0

    @property
    def full_text(self) -> str:
        """模型输出的完整正文（优先增量拼接，其次文本块，其次 result）。"""
        if self.delta_text.strip():
            return self.delta_text.strip()
        if self.text_blocks:
            return "\n\n".join(self.text_blocks).strip()
        return (self.result_text or "").strip()

    @property
    def summary(self) -> str:
        s = self.result_text or ("\n".join(self.text_blocks[-3:]) if self.text_blocks else "\n".join(self.raw_lines[-8:]))
        return (s or "").strip()

    @property
    def auth_required(self) -> bool:
        """CLI 未登录：codebuddy 会输出 “Authentication required. Please use /login …”。"""
        return any("Authentication required" in ln or "use /login" in ln for ln in self.raw_lines[-30:])


def run_cli_streaming(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str],
    timeout_sec: int,
    job: Job,
    on_step: Callable[[str], None],
    on_delta: Optional[Callable[[str], None]] = None,
    on_tick: Optional[Callable[[], None]] = None,
    on_progress: Optional[Callable[[str, str, int, str], None]] = None,
) -> StreamResult:
    res = StreamResult()
    t0 = time.time()
    job.stage, job.stage_label, job.progress, job.live_text = "boot", "正在启动本地智能体引擎...", 15, ""
    if on_progress:
        on_progress(job.stage, job.stage_label, job.progress, "")
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    job.proc = proc
    done = threading.Event()
    last_prog_ts = 0.0

    def emit_progress(force: bool = False) -> None:
        nonlocal last_prog_ts
        if not on_progress:
            return
        now = time.time()
        if force or now - last_prog_ts >= 0.25:
            last_prog_ts = now
            on_progress(job.stage, job.stage_label, job.progress, job.live_text)

    def watchdog() -> None:
        deadline = time.time() + timeout_sec
        while not done.is_set():
            if job.stop_event.is_set():
                kill_proc_tree(proc)
                return
            if time.time() > deadline:
                res.timed_out = True
                on_step(f"⏱️ 已超过 {timeout_sec} 秒上限，正在中止进程...")
                kill_proc_tree(proc)
                return
            if on_tick:
                try:
                    on_tick()
                except Exception:
                    pass
            done.wait(timeout=1.5)

    wd = threading.Thread(target=watchdog, daemon=True)
    wd.start()
    try:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, b""):
            line = decode_console_line(raw)
            res.raw_lines.append(line.rstrip("\r\n"))
            if len(res.raw_lines) > 120:
                res.raw_lines = res.raw_lines[-120:]
            parsed = parse_stream_line(line)
            if parsed["tool_used"]:
                res.tool_used = True
            stage_changed = False
            if parsed["stage"]:
                if parsed["stage"] != job.stage:
                    stage_changed = True
                    job.stage = parsed["stage"]
                    job.stage_label = parsed["stage_label"] or job.stage_label
                job.progress = max(job.progress, int(parsed["progress"] or 0))
            for st in parsed["steps"]:
                on_step(st)
            if parsed["delta"]:
                res.delta_text += parsed["delta"]
                job.live_text = res.delta_text[-400:]
                if on_delta:
                    on_delta(parsed["delta"])
            if parsed["text_block"]:
                res.text_blocks.append(parsed["text_block"])
                job.live_text = parsed["text_block"][-400:]
            if parsed["result"]:
                res.result_text = parsed["result"]
            if stage_changed or parsed["delta"] or parsed["text_block"]:
                emit_progress(force=stage_changed)
        res.rc = proc.wait()
    finally:
        done.set()
        wd.join(timeout=2.0)
        job.proc = None
        res.elapsed = time.time() - t0
    return res


def decode_console_line(raw: bytes) -> str:
    """CLI 输出是 UTF-8；cmd.exe / 系统报错是本地代码页（中文系统为 GBK）。"""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("mbcs")
        except Exception:
            return raw.decode("utf-8", errors="replace")


def run_with_fallbacks(
    variants: list[tuple[str, list[str]]],
    cwd: Path,
    env: dict[str, str],
    timeout_sec: int,
    job: Job,
    on_step: Callable[[str], None],
    on_delta: Optional[Callable[[str], None]] = None,
    on_tick: Optional[Callable[[], None]] = None,
    on_progress: Optional[Callable[[str, str, int, str], None]] = None,
    on_retry: Optional[Callable[[], None]] = None,
) -> StreamResult:
    """依次尝试多组参数：未调用真实工具前的模型/参数错误（哪怕冷启动超过 10 秒）仍继续自动降级重试。"""
    res = StreamResult()
    for idx, (label, cmd) in enumerate(variants):
        if idx > 0:
            if on_retry:
                on_retry()
            on_step(f"🔄 {label}")
        res = run_cli_streaming(cmd, cwd, env, timeout_sec, job, on_step, on_delta, on_tick, on_progress)
        if res.rc == 0 or job.stop_event.is_set() or res.timed_out or res.auth_required:
            break  # 成功、手动停止、超时或未登录时直接结束
        if res.tool_used and res.elapsed >= 25.0:
            break  # 已真正执行过工具且耗时较长才出错，不再盲目重跑
        tail = " ".join(" ".join(res.raw_lines[-3:]).split())[:120]
        if tail:
            on_step(f"⚠️ 参数组 {idx + 1} 返回码 {res.rc}：{tail}")
    return res

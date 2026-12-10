"""会话存储（增量变更日志 + SSE 推送 + 三方角色/说话编号 + 截断重造）与本地网页工作台 HTTP 服务。"""
import asyncio
import json
import logging
import socket
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

logger = logging.getLogger("web_console")

STATIC_DIR = Path(__file__).resolve().parent / "static"

_ROLE_NAMES = {"user": "👤 用户", "assistant": "🤖 小智", "tool": "🛠️ 工具"}


def _infer_actor_tier(role: str, source: str, kind: str) -> str:
    if role == "user":
        return "user"
    if kind in ("job", "doc") and source != "xiaozhi":
        return "model"
    return "xiaozhi"


def render_markdown(data: dict[str, Any]) -> str:
    """把一份会话存档渲染成老师能直接看的 Markdown。"""
    lines = [f"# {data.get('title') or '小智会话存档'}", "", f"> 存档时间：{data.get('updated') or data.get('created', '')}　共 {len(data.get('messages') or [])} 条", ""]
    for m in data.get("messages") or []:
        extra = m.get("extra") or {}
        if m.get("role") == "user":
            sp = extra.get("speaker_name") or "User1"
            sq = extra.get("speaker_seq")
            who = f"👤 {sp}{f' #{sq:02d}' if sq else ''}"
        elif m.get("actor_tier") == "model" and m.get("model"):
            who = f"⚡ {m.get('model')}"
        else:
            who = "🧠 小智总控"
        label = extra.get("label") or ""
        if m.get("kind") in ("job", "tool", "search", "doc") and label:
            who = f"{who} · {label}"
        lines.append(f"### {who}　`{m.get('created_at', '')}`")
        text = (m.get("text") or extra.get("reply") or "").strip()
        if text:
            lines.append(text)
        for f in m.get("files") or []:
            lines.append(f"- 📎 {f}")
        lines.append("")
    return "\n".join(lines)


class ConversationStore:
    """线程安全、持久化到本地 JSON 的会话存储；每次变更记录版本号，供 SSE 只推送变化的消息。"""

    def __init__(self, history_path: Path, max_messages: int = 200) -> None:
        self._path = history_path
        self._max = max_messages
        self._lock = threading.RLock()
        self._seq = 0
        self._version = 0
        self._reset_version = 0
        self._meta_full_ver = 0
        self._changes: deque[tuple[int, Optional[str]]] = deque(maxlen=3000)
        self._messages: list[dict[str, Any]] = []
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
        self._meta_provider: Optional[Callable[[], dict[str, Any]]] = None
        self._speaker_provider: Optional[Callable[[], dict[str, Any]]] = None
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._dirty = False
        self._archive_dir: Optional[Path] = None
        self._load()

    # ------------------------------------------------------------ 基础
    def set_meta_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._meta_provider = provider

    def set_speaker_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._speaker_provider = provider

    def add_listener(self, fn: Callable[[dict[str, Any]], None]) -> None:
        """新消息写入后回调（例如游戏页、播报模块）。"""
        self._listeners.append(fn)

    def _current_speaker(self) -> dict[str, Any]:
        if self._speaker_provider:
            try:
                sp = self._speaker_provider()
                if isinstance(sp, dict) and sp.get("id"):
                    return sp
            except Exception:
                pass
        return {"id": "user1", "name": "队员1（硬件与总控调度）", "voice_tag": "小智默认音色", "color": "#2563eb"}

    def _recalc_speaker_seq_locked(self) -> None:
        counts: dict[str, int] = {}
        turn = 0
        for m in self._messages:
            extra = m.setdefault("extra", {})
            if "actor_tier" not in m or not m["actor_tier"]:
                m["actor_tier"] = _infer_actor_tier(m.get("role", ""), m.get("source", ""), m.get("kind", "chat"))
            if m.get("role") == "user":
                turn += 1
                sid = str(extra.get("speaker_id") or "user1")
                counts[sid] = counts.get(sid, 0) + 1
                extra.setdefault("speaker_id", sid)
                extra.setdefault("speaker_name", "队员1（硬件与总控调度）")
                extra.setdefault("voice_tag", "小智默认音色")
                extra.setdefault("speaker_color", "#2563eb")
                extra["speaker_seq"] = counts[sid]
                extra["turn_seq"] = turn

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for m in data[-self._max :]:
                    m.setdefault("kind", "chat")
                    m.setdefault("steps", [])
                    m.setdefault("files", [])
                    m.setdefault("extra", {})
                    if m.get("status") == "running":
                        m["status"] = "stopped"
                        m["text"] = (m.get("text") or "") + "\n（服务重启前未完成）"
                    self._messages.append(m)
                self._recalc_speaker_seq_locked()
        except Exception as exc:
            logger.warning("读取历史会话失败，将重置：%s", exc)
            self._messages = []

    def _save_locked(self) -> None:
        try:
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._messages[-self._max :], ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._path)
            self._dirty = False
        except Exception as exc:
            logger.warning("保存历史会话失败：%s", exc)

    def flush(self) -> None:
        with self._lock:
            if self._dirty:
                self._save_locked()

    def _bump_locked(self, msg_id: Optional[str]) -> None:
        self._version += 1
        self._changes.append((self._version, msg_id))
        ver = self._version
        alive = []
        for loop, q in self._subscribers:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(q.put_nowait, ver)
                alive.append((loop, q))
            except Exception:
                pass
        self._subscribers = alive

    def _find_locked(self, msg_id: str) -> Optional[dict[str, Any]]:
        for m in reversed(self._messages):
            if m["id"] == msg_id:
                return m
        return None

    # ------------------------------------------------------------ 订阅
    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        with self._lock:
            self._subscribers.append((loop, q))
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers = [(lp, qq) for lp, qq in self._subscribers if qq is not q]

    # ------------------------------------------------------------ 写入
    def add_message(
        self,
        role: str,
        source: str,
        text: str,
        kind: str = "chat",
        model: str = "",
        route_reason: str = "",
        status: str = "",
        steps: Optional[list[dict[str, str]]] = None,
        files: Optional[list[str]] = None,
        parent_id: str = "",
        extra: Optional[dict[str, Any]] = None,
        actor_tier: str = "",
    ) -> str:
        speaker = self._current_speaker() if role == "user" else None
        with self._lock:
            self._seq += 1
            now = time.time()
            msg_id = f"msg_{int(now * 1000)}_{self._seq}"
            ex = dict(extra or {})
            if role == "user" and speaker:
                ex.setdefault("speaker_id", speaker.get("id", "user1"))
                ex.setdefault("speaker_name", speaker.get("name", "User1"))
                ex.setdefault("voice_tag", speaker.get("voice_tag", "小智默认音色"))
                ex.setdefault("speaker_color", speaker.get("color", "#2563eb"))
            tier = actor_tier or _infer_actor_tier(role, source, kind)
            msg = {
                "id": msg_id,
                "role": role,
                "source": source,
                "actor_tier": tier,
                "kind": kind,
                "text": text,
                "model": model,
                "route_reason": route_reason,
                "status": status,
                "steps": list(steps or []),
                "files": [str(f) for f in (files or [])],
                "parent_id": parent_id,
                "extra": ex,
                "created_at": datetime.now().strftime("%H:%M:%S"),
                "ts": now,
                "started_ts": now if status == "running" else 0,
            }
            self._messages.append(msg)
            if len(self._messages) > self._max:
                overflow = self._messages[: -self._max]
                self._messages = self._messages[-self._max :]
                self._overflow_locked(overflow)
            self._recalc_speaker_seq_locked()
            self._save_locked()
            self._bump_locked(msg_id)
            snapshot = json.loads(json.dumps(msg, ensure_ascii=False))
        for fn in self._listeners:
            try:
                fn(snapshot)
            except Exception:
                pass
        return msg_id

    def update_message(self, msg_id: str, persist: bool = False, **fields: Any) -> bool:
        with self._lock:
            msg = self._find_locked(msg_id)
            if msg is None:
                return False
            for k, v in fields.items():
                if k == "extra" and isinstance(v, dict):
                    msg.setdefault("extra", {}).update(v)
                elif k == "files" and v is not None:
                    msg["files"] = [str(f) for f in v]
                else:
                    msg[k] = v
            if "actor_tier" not in fields:
                msg["actor_tier"] = _infer_actor_tier(msg.get("role", ""), msg.get("source", ""), msg.get("kind", "chat"))
            self._dirty = True
            if persist:
                self._save_locked()
            self._bump_locked(msg_id)
            return True

    def append_text(self, msg_id: str, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            msg = self._find_locked(msg_id)
            if msg is None:
                return
            msg["text"] = (msg.get("text") or "") + chunk
            self._dirty = True
            self._bump_locked(msg_id)

    def append_step(self, msg_id: str, step_text: str) -> None:
        clean = " ".join((step_text or "").split()).strip()
        if not clean:
            return
        with self._lock:
            msg = self._find_locked(msg_id)
            if msg is None:
                return
            steps = msg["steps"]
            if steps and steps[-1]["text"] == clean[:180]:
                return
            steps.append({"time": datetime.now().strftime("%H:%M:%S"), "text": clean[:180]})
            if len(steps) > 60:
                msg["steps"] = steps[-60:]
            self._dirty = True
            self._bump_locked(msg_id)

    def complete_message(
        self, msg_id: str, status: str, text: Optional[str] = None, files: Optional[list[str]] = None, **extra: Any
    ) -> None:
        with self._lock:
            msg = self._find_locked(msg_id)
            if msg is None:
                return
            msg["status"] = status
            if text is not None:
                msg["text"] = text
            if files is not None:
                msg["files"] = [str(f) for f in files]
            if extra:
                msg.setdefault("extra", {}).update(extra)
            msg["ended_ts"] = time.time()
            self._save_locked()
            self._bump_locked(msg_id)

    def notify_meta_changed(self, full: bool = False) -> None:
        with self._lock:
            self._bump_locked(None)
            if full:
                self._meta_full_ver = self._version

    def clear_history(self) -> None:
        with self._lock:
            self._messages = []
            self._save_locked()
            self._bump_locked(None)
            self._reset_version = self._version

    def truncate_from(self, msg_id: str) -> Optional[dict[str, Any]]:
        """删除 msg_id 及其之后的所有消息（供编辑/换模型重造），并触发前端整体同步刷新。"""
        with self._lock:
            idx = next((i for i, m in enumerate(self._messages) if m["id"] == msg_id), -1)
            if idx < 0:
                return None
            target = json.loads(json.dumps(self._messages[idx], ensure_ascii=False))
            self._messages = self._messages[:idx]
            self._recalc_speaker_seq_locked()
            self._save_locked()
            self._bump_locked(None)
            self._reset_version = self._version
            return target

    # ------------------------------------------------------------ 会话存档 / 恢复
    def set_archive_dir(self, folder: Optional[Path]) -> None:
        """设置存档目录（桌面 小智AI/会话存档）。未设置时超出上限的旧消息直接丢弃。"""
        self._archive_dir = Path(folder) if folder else None

    @staticmethod
    def _title_of(msgs: list[dict[str, Any]]) -> str:
        for m in msgs:
            if m.get("role") == "user" and (m.get("text") or "").strip():
                return " ".join(m["text"].split())[:24]
        return "未命名会话"

    @staticmethod
    def _safe_name(text: str) -> str:
        bad = '\\/:*?"<>|\r\n\t'
        return "".join("_" if ch in bad else ch for ch in text).strip(" ._")[:24] or "会话"

    def _write_archive(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
        path.with_suffix(".md").write_text(render_markdown(data), encoding="utf-8")

    def _overflow_locked(self, msgs: list[dict[str, Any]]) -> None:
        """超过 200 条时，最早的消息追加进当天的“自动存档”，而不是直接丢掉。"""
        if not msgs or self._archive_dir is None:
            return
        day = datetime.now().strftime("%Y%m%d")
        path = self._archive_dir / f"{day}_自动存档.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except Exception:
            data = {}
        old = data.get("messages") or []
        data = {
            "title": f"自动存档 {datetime.now():%m-%d}（超出 {self._max} 条的早期消息）",
            "created": data.get("created") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "auto": True,
            "messages": old + json.loads(json.dumps(msgs, ensure_ascii=False)),
        }
        data["count"] = len(data["messages"])
        try:
            self._write_archive(path, data)
        except Exception as exc:
            logger.warning("自动存档失败：%s", exc)

    def archive(self, title: str = "", clear: bool = True) -> Optional[dict[str, Any]]:
        """把当前会话存成一份存档；clear=True 时随后清空（即“存档并开始新会话”）。当前为空则返回 None。"""
        with self._lock:
            msgs = json.loads(json.dumps(self._messages, ensure_ascii=False))
            if self._archive_dir is None or not msgs:
                if clear and msgs:
                    self.clear_history()
                return None
            now = datetime.now()
            t = (title or "").strip() or self._title_of(msgs)
            base = f"{now:%Y%m%d_%H%M%S}_{self._safe_name(t)}"
            path = self._archive_dir / f"{base}.json"
            n = 2
            while path.exists():
                path = self._archive_dir / f"{base}_{n}.json"
                n += 1
            data = {"title": t, "created": now.strftime("%Y-%m-%d %H:%M:%S"), "count": len(msgs), "messages": msgs}
            self._write_archive(path, data)
            if clear:
                self.clear_history()
            return {"id": path.stem, "title": t, "time": now.strftime("%m-%d %H:%M"), "count": len(msgs)}

    def _archive_path(self, archive_id: str) -> Optional[Path]:
        if self._archive_dir is None or not archive_id or any(c in archive_id for c in "/\\:") or ".." in archive_id:
            return None
        p = self._archive_dir / f"{archive_id}.json"
        return p if p.is_file() else None

    def list_archives(self, limit: int = 8) -> list[dict[str, Any]]:
        if self._archive_dir is None or not self._archive_dir.is_dir():
            return []
        files = sorted(self._archive_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[: max(1, limit)]
        out = []
        for p in files:
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                ts = datetime.fromtimestamp(p.stat().st_mtime)
                out.append(
                    {
                        "id": p.stem,
                        "title": d.get("title") or p.stem,
                        "time": ts.strftime("%m-%d %H:%M"),
                        "count": d.get("count") or len(d.get("messages") or []),
                        "auto": bool(d.get("auto")),
                    }
                )
            except Exception:
                continue
        return out

    def restore(self, archive_id: str) -> Optional[dict[str, Any]]:
        """恢复一份存档：先把当前会话自动存档（不丢任何记录），再载入存档内容。"""
        p = self._archive_path(archive_id)
        if p is None:
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
        msgs = data.get("messages") or []
        with self._lock:
            saved = self.archive(clear=False) if self._messages else None
            for m in msgs:
                if m.get("status") in ("running", "queued"):
                    m["status"] = "stopped"
            self._messages = msgs[-self._max :]
            self._recalc_speaker_seq_locked()
            self._save_locked()
            self._bump_locked(None)
            self._reset_version = self._version
        return {"id": archive_id, "title": data.get("title", ""), "count": len(self._messages), "saved_current": saved}

    def export_md(self, archive_id: str) -> Optional[Path]:
        p = self._archive_path(archive_id)
        if p is None:
            return None
        md = p.with_suffix(".md")
        if not md.exists():
            md.write_text(render_markdown(json.loads(p.read_text(encoding="utf-8"))), encoding="utf-8")
        return md

    # ------------------------------------------------------------ 查询
    def get(self, msg_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            m = self._find_locked(msg_id)
            return json.loads(json.dumps(m, ensure_ascii=False)) if m else None

    def find_recent(
        self,
        role: Optional[str] = None,
        source: Optional[str] = None,
        kind: Optional[str] = None,
        within_sec: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        now = time.time()
        with self._lock:
            for m in reversed(self._messages):
                if within_sec is not None and now - m.get("ts", 0) > within_sec:
                    return None
                if role and m.get("role") != role:
                    continue
                if source and m.get("source") != source:
                    continue
                if kind and m.get("kind") != kind:
                    continue
                return dict(m)
        return None

    def last_message(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._messages[-1]) if self._messages else None

    def _meta(self) -> dict[str, Any]:
        try:
            return self._meta_provider() if self._meta_provider else {}
        except Exception as exc:
            logger.warning("meta provider 出错：%s", exc)
            return {}

    def get_state_payload(self) -> dict[str, Any]:
        with self._lock:
            msgs = json.loads(json.dumps(self._messages, ensure_ascii=False))
            ver = self._version
        return {"type": "full", "version": ver, "messages": msgs, "meta": self._meta()}

    def delta_since(self, since: int) -> dict[str, Any]:
        with self._lock:
            ver = self._version
            oldest = self._changes[0][0] if self._changes else ver + 1
            include_static_meta = self._meta_full_ver > since
            if since <= 0 or since < self._reset_version or (since < oldest - 1 and since < ver):
                need_full = True
            else:
                need_full = False
                ids: list[str] = []
                for v, mid in self._changes:
                    if v > since and mid and mid not in ids:
                        ids.append(mid)
                msgs = []
                for mid in ids:
                    m = self._find_locked(mid)
                    if m is not None:
                        msgs.append(json.loads(json.dumps(m, ensure_ascii=False)))
        if need_full:
            return self.get_state_payload()
        meta = self._meta()
        if not include_static_meta and isinstance(meta, dict):
            meta = dict(meta)
            meta.pop("models", None)
            meta.pop("demo_script", None)
        return {"type": "delta", "version": ver, "messages": msgs, "meta": meta}


# =============================================================================== HTTP
def create_web_app(core: Any, token: str) -> Starlette:
    """创建本地工作台 Web 服务（所有 API 校验 Host + 随机令牌）。"""
    store: ConversationStore = core.store

    def _host_ok(request: Request) -> bool:
        host = (request.headers.get("host") or "").split(":")[0].lower()
        return host in ("127.0.0.1", "localhost", "[::1]")

    def _auth(request: Request) -> bool:
        if not _host_ok(request):
            return False
        t = request.headers.get("x-xz-token") or request.query_params.get("token") or ""
        return t == token

    def _deny() -> JSONResponse:
        return JSONResponse({"ok": False, "message": "未授权的请求"}, status_code=403)

    async def _json(request: Request) -> dict[str, Any]:
        try:
            body = await request.json()
            return body if isinstance(body, dict) else {}
        except Exception:
            return {}

    async def homepage(request: Request) -> Response:
        if not _host_ok(request):
            return _deny()
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("__XZ_TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    async def game_page(request: Request) -> Response:
        if not _host_ok(request):
            return _deny()
        html = (STATIC_DIR / "game.html").read_text(encoding="utf-8").replace("__XZ_TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    async def static_file(request: Request) -> Response:
        name = request.path_params.get("name", "")
        candidate = (STATIC_DIR / name).resolve()
        if candidate.parent != STATIC_DIR.resolve() or not candidate.is_file():
            return JSONResponse({"ok": False}, status_code=404)
        return FileResponse(str(candidate), headers={"Cache-Control": "no-store"})

    async def api_health(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        return JSONResponse(core.health())

    async def api_serial_raw(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        serial = getattr(core, "serial", None)
        lines = serial.recent_lines(int(request.query_params.get("n", "80"))) if serial else []
        return JSONResponse({"status": serial.status() if serial else None, "lines": lines})

    async def api_state(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        return JSONResponse(store.get_state_payload())

    async def api_events(request: Request) -> Response:
        if not _auth(request):
            return _deny()
        loop = asyncio.get_running_loop()
        q = store.subscribe(loop)
        try:
            since = int(request.query_params.get("since") or 0)
        except ValueError:
            since = 0

        async def event_gen():
            last = since
            try:
                payload = store.delta_since(last)
                last = payload["version"]
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        await asyncio.wait_for(q.get(), timeout=15.0)
                        await asyncio.sleep(0.08)
                        while not q.empty():
                            q.get_nowait()
                        payload = store.delta_since(last)
                        last = payload["version"]
                        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                store.unsubscribe(q)

        return StreamingResponse(
            event_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )

    async def api_send(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        text = (body.get("task") or body.get("text") or "").strip()
        if not text:
            return JSONResponse({"ok": False, "message": "指令不能为空"}, status_code=400)
        msg = await asyncio.to_thread(core.handle_send, text, (body.get("preferred_model") or "").strip(), "web")
        return JSONResponse({"ok": True, "message": msg})

    async def api_chat_regenerate(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        msg_id = str(body.get("id") or "").strip()
        new_text = str(body.get("text") or "").strip()
        preferred_model = str(body.get("preferred_model") or "").strip()
        if not msg_id:
            return JSONResponse({"ok": False, "message": "缺少消息 ID"}, status_code=400)
        res = await asyncio.to_thread(core.regenerate_from, msg_id, new_text, preferred_model)
        if not res.get("ok"):
            return JSONResponse(res, status_code=404)
        return JSONResponse(res)

    async def api_tool(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        name = request.path_params.get("name", "")
        body = await _json(request)
        args = body.get("args") if isinstance(body.get("args"), dict) else {}
        source = body.get("source") or "voice"
        text = await asyncio.to_thread(core.call_tool, name, args, source)
        return JSONResponse({"ok": True, "text": text})

    async def api_switch_model(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        msg = await asyncio.to_thread(core.call_tool, "switch_workbuddy_model", {"model_name": body.get("model_name", "")}, "web")
        return JSONResponse({"ok": True, "message": msg})

    async def api_stop(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        msg = await asyncio.to_thread(core.call_tool, "stop_workbuddy_task", {}, "web")
        return JSONResponse({"ok": True, "message": msg})

    async def api_emergency(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        await asyncio.to_thread(core.emergency)
        return JSONResponse({"ok": True})

    async def api_clear(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        info = await asyncio.to_thread(store.archive, "", True)
        return JSONResponse({"ok": True, "archived": info})

    async def api_archives(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        return JSONResponse({"ok": True, "archives": store.list_archives(int(request.query_params.get("n", "8")))})

    async def api_archive(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        info = await asyncio.to_thread(store.archive, str(body.get("title") or ""), body.get("clear", True) is not False)
        return JSONResponse({"ok": True, "archived": info})

    async def api_archive_restore(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        info = await asyncio.to_thread(store.restore, str(body.get("id") or ""))
        if info is None:
            return JSONResponse({"ok": False, "message": "存档不存在"}, status_code=404)
        return JSONResponse({"ok": True, **info})

    async def api_archive_export(request: Request) -> Response:
        if not _auth(request):
            return _deny()
        md = store.export_md(request.query_params.get("id", ""))
        if md is None:
            return JSONResponse({"ok": False, "message": "存档不存在"}, status_code=404)
        if request.query_params.get("open") == "1" and hasattr(core, "_open"):
            await asyncio.to_thread(core._open, str(md))
            return JSONResponse({"ok": True, "path": str(md)})
        return FileResponse(str(md), media_type="text/markdown; charset=utf-8")

    async def api_gallery(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        items = await asyncio.to_thread(core.gallery, int(request.query_params.get("n", "9")))
        return JSONResponse({"ok": True, "items": items})

    async def api_classroom(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        args = {"action": str(body.get("action") or ""), "value": str(body.get("value") or "")}
        text = await asyncio.to_thread(core.call_tool, "classroom_tool", args, "web")
        return JSONResponse({"ok": True, "text": text})

    async def api_open(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        ok, message = await asyncio.to_thread(core.open_target_path, (body.get("target") or "").strip())
        return JSONResponse({"ok": ok, "message": message}, status_code=200 if ok else 404)

    async def api_file(request: Request) -> Response:
        if not _auth(request):
            return _deny()
        p = core.resolve_file((request.query_params.get("path") or request.query_params.get("name") or "").strip())
        if p is None:
            return JSONResponse({"ok": False}, status_code=404)
        return FileResponse(str(p))

    async def api_pipe_status(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        core.set_pipe_status(bool(body.get("online")), str(body.get("detail") or ""))
        return JSONResponse({"ok": True})

    async def api_device_event(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        core.device_event(str(body.get("role") or ""), str(body.get("text") or ""))
        return JSONResponse({"ok": True})

    async def api_settings(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        if request.method == "GET":
            data = await asyncio.to_thread(core.get_settings)
            return JSONResponse({"ok": True, **data})
        body = await _json(request)
        res = await asyncio.to_thread(core.apply_settings, body)
        return JSONResponse(res)

    async def api_tts_test(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        res = await asyncio.to_thread(core.test_tts, body)
        return JSONResponse(res)

    async def api_serial_reconnect(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        res = await asyncio.to_thread(core.reconnect_serial, body.get("enabled"), body.get("port"))
        return JSONResponse(res)

    async def api_users_active(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        res = await asyncio.to_thread(core.set_active_user, str(body.get("id") or ""))
        return JSONResponse(res)

    async def api_quiz(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        data = await asyncio.to_thread(core.get_quiz)
        return JSONResponse({"ok": True, "quiz": data})

    async def api_import_quiz(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        res = await asyncio.to_thread(core.import_quiz, body)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def api_import_roster(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        body = await _json(request)
        res = await asyncio.to_thread(core.import_roster, body)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def api_cloud_prompt(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        data = await asyncio.to_thread(core.get_cloud_prompt)
        return JSONResponse(data)

    async def api_sanitize(request: Request) -> JSONResponse:
        if not _auth(request):
            return _deny()
        res = await asyncio.to_thread(core.sanitize_for_share)
        return JSONResponse(res)

    routes = [
        Route("/", homepage),
        Route("/game", game_page),
        Route("/static/{name}", static_file),
        Route("/api/health", api_health),
        Route("/api/serial-raw", api_serial_raw),
        Route("/api/state", api_state),
        Route("/api/events", api_events),
        Route("/api/send", api_send, methods=["POST"]),
        Route("/api/chat/regenerate", api_chat_regenerate, methods=["POST"]),
        Route("/api/tool/{name}", api_tool, methods=["POST"]),
        Route("/api/switch-model", api_switch_model, methods=["POST"]),
        Route("/api/stop", api_stop, methods=["POST"]),
        Route("/api/emergency", api_emergency, methods=["POST"]),
        Route("/api/clear", api_clear, methods=["POST"]),
        Route("/api/archives", api_archives),
        Route("/api/archive", api_archive, methods=["POST"]),
        Route("/api/archive/restore", api_archive_restore, methods=["POST"]),
        Route("/api/archive/export", api_archive_export),
        Route("/api/gallery", api_gallery),
        Route("/api/classroom", api_classroom, methods=["POST"]),
        Route("/api/open-file", api_open, methods=["POST"]),
        Route("/api/file", api_file),
        Route("/api/pipe-status", api_pipe_status, methods=["POST"]),
        Route("/api/device-event", api_device_event, methods=["POST"]),
        Route("/api/settings", api_settings, methods=["GET", "POST"]),
        Route("/api/tts/test", api_tts_test, methods=["POST"]),
        Route("/api/serial/reconnect", api_serial_reconnect, methods=["POST"]),
        Route("/api/users/active", api_users_active, methods=["POST"]),
        Route("/api/quiz", api_quiz),
        Route("/api/import-quiz", api_import_quiz, methods=["POST"]),
        Route("/api/import-roster", api_import_roster, methods=["POST"]),
        Route("/api/cloud-prompt", api_cloud_prompt),
        Route("/api/sanitize", api_sanitize, methods=["POST"]),
    ]
    return Starlette(routes=routes)


def _has_live_listener(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


def _bind_port(port: int) -> Optional[socket.socket]:
    """端口上没有活着的服务时才绑定。SO_REUSEADDR 让重启后残留的 TIME_WAIT 连接不再把端口“占住”."""
    if _has_live_listener(port):
        return None
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return s
    except OSError:
        s.close()
        return None


def find_free_port(preferred_port: int) -> int:
    for port in range(preferred_port, preferred_port + 20):
        s = _bind_port(port)
        if s:
            s.close()
            return port
    return preferred_port


class _PreboundServer(uvicorn.Server):
    """用事先绑定好的套接字运行，保证“检查端口”和“真正监听”是同一个端口。"""

    xz_sockets: Optional[list] = None

    def run(self, sockets=None) -> None:  # type: ignore[override]
        return super().run(sockets=sockets if sockets is not None else self.xz_sockets)


def make_server(app: Starlette, preferred_port: int = 8765) -> tuple[str, uvicorn.Server]:
    sock, port = None, preferred_port
    for p in range(preferred_port, preferred_port + 20):
        sock = _bind_port(p)
        if sock:
            port = p
            break
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False, log_config=None)
    server = _PreboundServer(config)
    server.xz_sockets = [sock] if sock else None
    return f"http://127.0.0.1:{port}", server


def start_web_server(app: Starlette, preferred_port: int = 8765) -> tuple[str, uvicorn.Server]:
    """在守护线程中启动（自测用）；正式运行时 core_service 在主线程运行。"""
    url, server = make_server(app, preferred_port)
    threading.Thread(target=server.run, daemon=True).start()
    return url, server

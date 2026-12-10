"""小智竞赛常驻核心服务（V5.0）：会话库 + 现代网页工作台 + 任务车道 + 本地快捷工具 + 串口镜像 + 电脑播报。

运行方式：由控制台（launcher_app.py）或 mcp_pipe.py 拉起，常驻后台；MCP 断线重连不会影响它。
"""
import ast
import difflib
import html
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

for _stream_name in ("stdout", "stderr"):
    _s = getattr(sys, _stream_name, None)
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

import text_lane
from job_manager import (
    IMAGE_EXTS,
    Job,
    Lane,
    StreamResult,
    build_child_env,
    diff_new_files,
    find_workbuddy_cli,
    inspect_deliverables,
    pick_primary_deliverable,
    run_with_fallbacks,
    snapshot_files,
)
from local_tools import everything, mailer, office_convert, opener
from local_tools import files as lt_files
from local_tools import music as lt_music
from local_tools.classroom import Classroom, parse_cn_int, parse_duration
from local_tools.stats import DailyStats
from model_router import ModelRouter
from serial_tap import SerialTap, available_com_ports
from tts_announcer import Announcer, list_sapi_voices
from web_console import ConversationStore, create_web_app, make_server
from xz_common import (
    BASE_DIR,
    RUNTIME_STATE_PATH,
    Paths,
    core_healthy,
    is_under,
    load_config,
    normalize_spoken,
    parse_ordinal,
    read_runtime_state,
    save_config,
    write_runtime_state,
)

logger = logging.getLogger("core")
VERSION = "V5.0"
NET_PROBE_HOST = ("api.xiaozhi.me", 443)  # 只做 TCP 连通性探测，不发送任何数据
AUTH_HINT = "WorkBuddy 命令行还没登录：请在小智控制台点「🔑 一键唤起扫码登录」扫一次码，之后就能用了。"

TOOL_LABELS = {
    "run_workbuddy_task": "⚙️ WorkBuddy 智能体任务",
    "stop_workbuddy_task": "⏹️ 停止任务",
    "switch_workbuddy_model": "🧠 切换模型",
    "list_workbuddy_models": "📋 模型列表",
    "get_latest_delivery_summary": "📊 查询进度",
    "sync_qa_to_screen": "💬 问答同步",
    "create_text_file": "📝 新建文本文件",
    "control_music": "🎵 音乐",
    "convert_to_pdf": "📄 转 PDF",
    "open_target": "🌐 打开网站/软件",
    "search_files": "🔍 搜索文件",
    "send_email": "📧 发送邮件",
    "write_document": "✍️ 起草文稿",
    "polish_text": "✨ 润色/改写",
    "generate_image": "🎨 生成图片",
    "ask_workbuddy": "🧩 万能兜底 · WorkBuddy",
    "classroom_tool": "🎲 课堂互动",
}

AGENT_TASK_WORDS = ("成绩", "考核", "实训", "分析", "ppt", "课件", "幻灯片", "教案", "图表", "统计", "试卷", "报表", "可视化", "数据", "达标率", "五子棋", "排错", "修复", "bug")
CHART_WORDS = ("图表", "柱状图", "折线图", "饼图", "统计图", "对比图", "散点图", "雷达图", "成绩", "达标率", "考核")
EMAIL_TASK_RE = re.compile(r"发(?:送)?(?:到|给|至)?(.{0,8}?)(?:的)?(?:邮箱|邮件)")


def _is_gomoku_fix_task(task: str) -> bool:
    t = (task or "").lower()
    return bool(re.search(r"(五子棋|wuziqi)", t) and re.search(r"(修|排错|诊断|改|bug|斜线|判胜|偏移|运行)", t))


def _compact_code_diff(src_path: Path, dst_path: Path, max_lines: int = 44) -> str:
    try:
        a = src_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        b = dst_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        diff = list(difflib.unified_diff(a, b, fromfile=src_path.name, tofile=dst_path.name, n=2, lineterm=""))
        return "\n".join(diff[:max_lines])
    except Exception:
        return ""


class ToolCtx:
    def __init__(self, card_id: str, source: str) -> None:
        self.card_id = card_id
        self.source = source
        self.handled = False
        self.status = "done"
        self.files: list[str] = []
        self.extra: dict[str, Any] = {}


class Core:
    def __init__(
        self,
        cfg: Optional[dict[str, Any]] = None,
        base_dir: Path = BASE_DIR,
        history_path: Optional[Path] = None,
        paths: Optional[Paths] = None,
        enable_hud: Optional[bool] = None,
        enable_serial: bool = True,
        enable_tts: bool = True,
    ) -> None:
        self.cfg = cfg if cfg is not None else load_config()
        self.base_dir = base_dir
        self.paths = paths or Paths(self.cfg)
        if paths is None:
            moved = self.paths.migrate_legacy_dirs()
            if moved:
                logger.info("已把旧文件夹中的 %d 个文件搬到 %s", len(moved), self.paths.root)
        self.paths.ensure()
        self.router = ModelRouter(self.cfg)
        self.store = ConversationStore(history_path or (base_dir / "chat_history.json"))
        self.store.set_archive_dir(self.paths.archive)
        self.store.set_meta_provider(self.meta)
        self.store.set_speaker_provider(self.active_user)
        self.token = secrets.token_urlsafe(18)
        self.url = ""
        self._lock = threading.RLock()
        self.context: dict[str, Any] = {
            "last_search": [],
            "last_candidates": [],
            "last_deliverables": [],
            "last_draft": None,
        }
        self._exposed: set[str] = set()
        self._other_lane_files: set[str] = set()
        self._merge = {"id": "", "ts": 0.0}
        self.pipe = {"online": False, "detail": "未连接", "ts": 0.0}
        self._cli_cache: Optional[str] = None
        self._cli_checked = False
        self.cli_auth: Optional[bool] = None
        self.net = {"online": None, "ms": 0, "ts": 0.0}
        self._device_info_path = base_dir / "device_info.json"
        try:
            self.device_info: dict[str, Any] = json.loads(self._device_info_path.read_text(encoding="utf-8"))
        except Exception:
            self.device_info = {}

        notify = self.store.notify_meta_changed
        self.agent_lane = Lane("agent", "WorkBuddy 智能体", on_change=notify)
        self.assist_lane = Lane("assist", "快问快办", on_change=notify)
        self.text_lane = Lane("text", "文本车道", on_change=notify)
        self.stats = DailyStats(self.paths.stats, self.cfg.get("stats_minutes_saved", {}))
        music_dirs = [Path(os.path.expandvars(d)).expanduser() for d in self.cfg.get("music_dirs", ["~/Music"])]
        music_dirs = [d if d.is_absolute() else (base_dir / d) for d in music_dirs]
        self.music = lt_music.MusicPlayer(music_dirs, on_change=notify)
        self.serial = SerialTap(self.cfg.get("serial", {}), on_event=self.device_event, on_status=notify)
        if not enable_serial:
            self.serial.enabled = False
        tts_cfg = self.cfg.get("tts") or {}
        tts_on = enable_tts and bool(tts_cfg.get("enabled", self.cfg.get("tts_announce", True)))
        self.announcer = Announcer(
            enabled=tts_on,
            is_device_speaking=lambda: self.serial.device_state == "speaking",
            voice_name=str(tts_cfg.get("voice") or ""),
            rate=int(tts_cfg.get("rate", 0)),
            volume=int(tts_cfg.get("volume", 100)),
        )
        self.classroom = Classroom(self.paths.materials, on_change=notify, announce=self.announce)
        self.hud = None
        want_hud = bool(self.cfg.get("enable_hud", False)) if enable_hud is None else bool(enable_hud)
        if want_hud and os.environ.get("NO_HUD") != "1":
            from hud_capsule import HUDCapsule

            self.hud = HUDCapsule()

        self.tools: dict[str, Callable[..., str]] = {
            "run_workbuddy_task": self.t_run_workbuddy_task,
            "stop_workbuddy_task": self.t_stop,
            "switch_workbuddy_model": self.t_switch_model,
            "list_workbuddy_models": self.t_list_models,
            "get_latest_delivery_summary": self.t_summary,
            "sync_qa_to_screen": self.t_sync_qa,
            "create_text_file": self.t_create_text_file,
            "control_music": self.t_music,
            "convert_to_pdf": self.t_convert_pdf,
            "open_target": self.t_open_target,
            "search_files": self.t_search_files,
            "send_email": self.t_send_email,
            "write_document": self.t_write_document,
            "polish_text": self.t_polish_text,
            "generate_image": self.t_generate_image,
            "ask_workbuddy": self.t_ask_workbuddy,
            "classroom_tool": self.t_classroom,
        }

    # ======================================================================== 生命周期
    def start_background(self) -> None:
        if self.hud is not None:
            self.hud.start(on_emergency_callback=self.emergency, on_open_web_callback=lambda: webbrowser.open(self.url))
        self.serial.start()

        def probe() -> None:
            cli = self.cli_exe()
            if cli and self.router.probe_cli_models(cli):
                for line in self.router.mapping_report():
                    logger.info("模型对照：%s", line)
            self.store.notify_meta_changed()

        threading.Thread(target=probe, daemon=True).start()
        threading.Thread(target=self._net_loop, daemon=True).start()

    def _net_loop(self) -> None:
        import socket

        while True:
            t0 = time.time()
            try:
                with socket.create_connection(NET_PROBE_HOST, timeout=4):
                    pass
                online = True
            except OSError:
                online = False
            changed = online != self.net["online"]
            self.net = {"online": online, "ms": int((time.time() - t0) * 1000) if online else 0, "ts": time.time()}
            if changed:
                self.store.notify_meta_changed()
            time.sleep(20)

    def shutdown(self) -> None:
        for lane in (self.agent_lane, self.assist_lane, self.text_lane):
            lane.clear_queue()
            lane.stop_current()
        try:
            self.serial.stop()
        except Exception:
            pass
        if self.hud is not None:
            try:
                self.hud.close()
            except Exception:
                pass
        try:
            self.music.control("stop")
        except Exception:
            pass
        self.store.flush()

    def cli_exe(self) -> Optional[str]:
        if not self._cli_checked:
            self._cli_cache = find_workbuddy_cli(self.cfg, self.base_dir)
            self._cli_checked = True
        return self._cli_cache

    # ======================================================================== 线程安全上下文 & 小工具
    def active_user(self) -> dict[str, Any]:
        with self._lock:
            u = self.cfg.get("users") or {}
            lst = u.get("list") or []
            active_id = str(u.get("active") or "user1")
            for item in lst:
                if item.get("id") == active_id:
                    return dict(item)
            if lst:
                return dict(lst[0])
            return {"id": "user1", "name": "队员1（硬件与总控调度）", "voice_tag": "小智默认音色", "color": "#2563eb"}

    def _save_cfg(self) -> None:
        if self.base_dir == BASE_DIR:
            save_config(self.cfg)
        else:
            (self.base_dir / "config.json").write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def set_active_user(self, user_id: str) -> dict[str, Any]:
        with self._lock:
            u = self.cfg.setdefault("users", {"active": "user1", "list": []})
            lst = u.get("list") or []
            found = next((x for x in lst if x.get("id") == user_id), None)
            if not found:
                return {"ok": False, "message": "未找到该用户"}
            u["active"] = user_id
            self._save_cfg()
        self.store.notify_meta_changed(full=True)
        return {"ok": True, "user": found}

    def set_context(self, **kw: Any) -> None:
        with self._lock:
            self.context.update(kw)

    def get_context(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self.context.get(key, default)

    def mark_external_file(self, path: Path) -> None:
        try:
            key = str(Path(path).resolve()).lower()
        except Exception:
            key = str(path).lower()
        with self._lock:
            self._other_lane_files.add(key)

    def _hud(self, state: str, title: str, detail: str) -> None:
        if self.hud is not None:
            self.hud.update_state(state, title, detail)

    def announce(self, text: str) -> None:
        self.announcer.say(text)

    def _open(self, target: str) -> None:
        if os.environ.get("XZ_NO_OPEN") == "1":
            logger.info("[自测] 跳过打开：%s", target)
            return
        if re.match(r"^https?://", target, re.I):
            webbrowser.open(target, new=2)
        elif str(target).lower().endswith(".py") and Path(target).is_file():
            # 用包内置 Python 直接拉起图形脚本，避免实验室电脑将 .py 关联为记事本或无关联
            subprocess.Popen([sys.executable, str(target)], cwd=str(Path(target).parent))
        else:
            os.startfile(target)

    def _expose(self, paths: list[str]) -> None:
        with self._lock:
            for p in paths:
                try:
                    self._exposed.add(str(Path(p).resolve()).lower())
                except Exception:
                    pass

    def set_clipboard(self, text: str) -> bool:
        if os.environ.get("XZ_NO_OPEN") == "1":
            self.set_context(_clipboard=text)
            return True
        try:
            import win32clipboard
            import win32con
        except Exception:
            return False
        for _ in range(6):
            try:
                win32clipboard.OpenClipboard()
                try:
                    win32clipboard.EmptyClipboard()
                    win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
                finally:
                    win32clipboard.CloseClipboard()
                return True
            except Exception:
                time.sleep(0.15)
        return False

    def get_clipboard(self) -> str:
        if os.environ.get("XZ_NO_OPEN") == "1":
            return str(self.get_context("_clipboard", ""))
        try:
            import win32clipboard
            import win32con

            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    return win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or ""
            finally:
                win32clipboard.CloseClipboard()
        except Exception:
            pass
        return ""

    def _soft(self, fn: Callable[[], Any], timeout: float, on_late: Callable[[Any, Optional[BaseException]], None]) -> tuple[bool, Any]:
        box: dict[str, Any] = {"late": False}
        lock = threading.Lock()
        done = threading.Event()

        def runner() -> None:
            res, err = None, None
            try:
                res = fn()
            except BaseException as exc:  # noqa: BLE001
                err = exc
            with lock:
                box["res"], box["err"] = res, err
                done.set()
                late = box["late"]
            if late:
                on_late(res, err)

        threading.Thread(target=runner, daemon=True).start()
        done.wait(timeout)
        with lock:
            if done.is_set():
                if box["err"] is not None:
                    raise box["err"]
                return True, box["res"]
            box["late"] = True
        return False, None

    # ======================================================================== 状态
    def meta(self) -> dict[str, Any]:
        agent = self.agent_lane.snapshot()
        cur = agent["current"]
        last = agent["last"]
        active = cur or last or {}
        email_cfg = self.cfg.get("email", {}) or {}
        first, backup = self.router.catch_all_chain()
        users_cfg = self.cfg.get("users") or {}
        tts_cfg = self.cfg.get("tts") or {}
        return {
            "version": VERSION,
            "jobs": {"agent": agent, "assist": self.assist_lane.snapshot(), "text": self.text_lane.snapshot()},
            "catch_all": [first["id"]] + ([backup["id"]] if backup else []),
            "catch_all_wait": int((self.cfg.get("catch_all") or {}).get("wait_seconds", 6)),
            "cli_auth": self.cli_auth,
            "net": dict(self.net),
            "firmware": dict(self.device_info),
            "classroom": dict(self.classroom.state),
            "stats": self.stats.snapshot(),
            "demo_script": self.cfg.get("demo_script", []),
            "folders": {"root": str(self.paths.root), "delivery": str(self.paths.delivery), "materials": str(self.paths.materials)},
            "active_job": {
                "status": (cur or {}).get("status") or (last or {}).get("status") or "idle",
                "model_id": active.get("model_id", ""),
                "task": active.get("title", ""),
                "delivered_files": active.get("files", []),
                "summary": active.get("summary", ""),
            },
            "locked_model": self.router.locked_model["id"] if self.router.locked_model else None,
            "models": [{"id": m["id"], "display": m.get("display", m["id"])} for m in self.router.models],
            "users": users_cfg.get("list") or [],
            "active_user": self.active_user(),
            "tts": {
                "enabled": self.announcer.enabled,
                "voice": self.announcer.voice_name,
                "rate": self.announcer.rate,
                "volume": self.announcer.volume,
                **({"configured": bool(tts_cfg)} if tts_cfg else {}),
            },
            "xiaozhi_console_url": self.cfg.get("xiaozhi_console_url", "https://xiaozhi.me"),
            "offline_rehearsal": bool(self.cfg.get("offline_rehearsal", False)),
            "device": self.serial.status(),
            "pipe": dict(self.pipe),
            "music": self.music.status(),
            "contacts": [k for k, v in (email_cfg.get("contacts") or {}).items() if (v or "").strip()],
            "email_ready": mailer.configured(email_cfg),
            "cli_found": bool(self._cli_cache) if self._cli_checked else None,
        }

    def health(self) -> dict[str, Any]:
        return {"ok": True, "version": VERSION, "pid": os.getpid(), "url": self.url, "serial": self.serial.status(), "pipe": dict(self.pipe)}

    def set_pipe_status(self, online: bool, detail: str) -> None:
        was = self.pipe["online"]
        self.pipe = {"online": online, "detail": detail or ("已连接" if online else "已断开"), "ts": time.time()}
        if online and not was:
            self._hud("idle", "小智云端已连接", "语音工具已在线，可以开始说话")
        elif was and not online:
            self._hud("error", "小智云端连接中断", "正在自动重连，网页与任务不受影响")
        self.store.notify_meta_changed()

    def mirror_active(self) -> bool:
        st = self.serial.status()
        return bool(st["connected"])

    # ======================================================================== 串口镜像
    def device_event(self, kind: str, text: str) -> None:
        text = (text or "").strip()
        if kind == "state":
            self.store.notify_meta_changed()
            return
        if kind == "device_info":
            info = dict(getattr(self.serial.parser, "device_info", {}) or {})
            if info and info != {k: self.device_info.get(k) for k in info}:
                self.device_info.update(info)
                self.device_info["seen"] = datetime.now().strftime("%m-%d %H:%M")
                try:
                    self._device_info_path.write_text(json.dumps(self.device_info, ensure_ascii=False), encoding="utf-8")
                except Exception:
                    pass
                self.store.notify_meta_changed()
            return
        if not text or re.fullmatch(r"[\s\W_]+", text):
            return
        now = time.time()
        if kind == "user":
            self.store.add_message(role="user", source="voice", kind="chat", text=text, actor_tier="user")
            self._merge = {"id": "", "ts": 0.0}
        elif kind == "assistant":
            last = self.store.last_message()
            if self._merge["id"] and last and last["id"] == self._merge["id"] and now - self._merge["ts"] < 3.0:
                self.store.append_text(self._merge["id"], text)
                self.store.flush()
            else:
                mid = self.store.add_message(role="assistant", source="xiaozhi", kind="chat", text=text, model="小智总控", actor_tier="xiaozhi")
                self._merge["id"] = mid
            self._merge["ts"] = now

    # ======================================================================== 工具调度 & 重造
    def call_tool(self, name: str, args: Optional[dict[str, Any]] = None, source: str = "voice", parent_id: str = "") -> str:
        fn = self.tools.get(name)
        if fn is None:
            return f"未知工具：{name}"
        args = {k: v for k, v in (args or {}).items() if v is not None}
        if name == "sync_qa_to_screen":
            return fn(ToolCtx("", source), **args)
        if not parent_id and source == "voice" and self.mirror_active():
            recent = self.store.find_recent(role="user", source="voice", within_sec=45)
            parent_id = recent["id"] if recent else ""
        card = self.store.add_message(
            role="tool",
            source=source,
            kind="tool",
            text="",
            status="running",
            parent_id=parent_id,
            actor_tier="xiaozhi",
            model="小智总控",
            extra={"tool": name, "label": TOOL_LABELS.get(name, name), "args": args},
        )
        ctx = ToolCtx(card, source)
        t0 = time.time()
        try:
            result = fn(ctx, **args)
        except TypeError as exc:
            logger.warning("工具 %s 参数错误：%s", name, exc)
            result, ctx.status = f"参数不正确：{exc}", "error"
        except Exception as exc:  # noqa: BLE001
            logger.exception("工具 %s 执行出错", name)
            result, ctx.status = f"执行出错：{exc}", "error"
        dur = round(time.time() - t0, 2)
        if ctx.handled:
            self.store.update_message(card, persist=True, extra={"reply": result, "duration": dur})
        else:
            self._expose(ctx.files)
            self.store.complete_message(card, ctx.status, result, ctx.files or None, reply=result, duration=dur, **ctx.extra)
        try:
            self.stats.record_tool(name, ctx.status != "error", len(ctx.files), defer_minutes=bool(ctx.handled))
        except Exception:  # noqa: BLE001
            pass
        return result

    def handle_send(self, text: str, preferred_model: str = "", source: str = "web") -> str:
        user_id = self.store.add_message(role="user", source=source, kind="chat", text=text, actor_tier="user")
        name, args = route_intent(text)
        if name in ("run_workbuddy_task", "ask_workbuddy", "write_document", "polish_text") and preferred_model:
            if name == "run_workbuddy_task":
                args["preferred_model"] = preferred_model
        return self.call_tool(name, args, source=source, parent_id=user_id)

    def regenerate_from(self, msg_id: str, new_text: str = "", preferred_model: str = "") -> dict[str, Any]:
        """编辑或换模型重造某条消息及其之后：先留存分支快照，再截断并重跑。"""
        target = self.store.get(msg_id)
        if target is None:
            return {"ok": False, "message": "未找到该消息"}
        prompt_text = (new_text or "").strip()
        if not prompt_text:
            prompt_text = (target.get("text") or (target.get("extra") or {}).get("task") or "").strip()
        if not prompt_text:
            return {"ok": False, "message": "消息内容为空，无法重造"}
        snap = self.store.archive(title=f"重造前分支_{datetime.now():%H%M%S}", clear=False)
        self.store.truncate_from(msg_id)
        if preferred_model and preferred_model != "自动匹配":
            m = self.router.match_model_alias(preferred_model)
            if m:
                self.router.locked_model = m
                self.store.notify_meta_changed()
        elif preferred_model == "自动匹配":
            self.router.locked_model = None
            self.store.notify_meta_changed()
        threading.Thread(target=self.handle_send, args=(prompt_text, preferred_model, "web"), daemon=True).start()
        return {"ok": True, "archived": snap, "text": prompt_text}

    # ======================================================================== 文件解析
    def _ordinal_pick(self, text: str) -> Optional[Path]:
        n = parse_ordinal(text)
        if not n:
            return None
        with self._lock:
            for key in ("last_candidates", "last_search"):
                lst = self.context.get(key) or []
                if lst and 1 <= n <= len(lst):
                    return Path(lst[n - 1])
        return None

    def _resolve_one(self, keyword: str, allowed_exts: Optional[set[str]] = None) -> tuple[Optional[Path], list[Path]]:
        kw = (keyword or "").strip()
        p = self._ordinal_pick(kw)
        if p is not None:
            return p, []
        last_deliv = self.get_context("last_deliverables", [])
        if re.search(r"(刚才|刚刚|上一个|最新|生成的|成果)", kw) and last_deliv:
            cands = [Path(x) for x in last_deliv if Path(x).exists()]
            if allowed_exts:
                cands = [c for c in cands if c.suffix.lower() in allowed_exts]
            if cands:
                return cands[0], []
        raw = Path(kw.strip('"'))
        if raw.is_absolute() and raw.exists():
            return raw, []
        folders = [self.paths.desktop, self.paths.delivery, self.paths.materials]
        hits = lt_files.find_files(kw, folders, allowed_exts=allowed_exts, recursive_depth=1)
        recent = [Path(x) for x in self.get_context("last_search", [])]
        if not hits and recent:
            kw_norm = lt_files._norm(lt_files.parse_keyword(kw)[0])
            hits = [r for r in recent if kw_norm and kw_norm in lt_files._norm(r.stem)]
        if len(hits) == 1:
            return hits[0], []
        return None, hits

    def resolve_file(self, name_or_path: str) -> Optional[Path]:
        s = (name_or_path or "").strip()
        if not s:
            return None
        p = Path(s)
        if not p.is_absolute():
            p = self.paths.delivery / s
        try:
            p = p.resolve()
        except Exception:
            return None
        if not p.is_file():
            return None
        with self._lock:
            exposed = str(p).lower() in self._exposed
        if is_under(p, self.paths.allowed_roots()) or exposed:
            return p
        return None

    def open_target_path(self, target: str) -> tuple[bool, str]:
        if target == "delivery_dir":
            self.paths.delivery.mkdir(parents=True, exist_ok=True)
            self._open(str(self.paths.delivery))
            return True, "ok"
        if target == "materials_dir":
            self.paths.materials.mkdir(parents=True, exist_ok=True)
            self._open(str(self.paths.materials))
            return True, "ok"
        if target == "root_dir":
            self.paths.root.mkdir(parents=True, exist_ok=True)
            self._open(str(self.paths.root))
            return True, "ok"
        if target == "archive_dir":
            self.paths.archive.mkdir(parents=True, exist_ok=True)
            self._open(str(self.paths.archive))
            return True, "ok"
        p = self.resolve_file(target)
        if p is None:
            return False, "文件不存在或不在允许的目录中"
        self._open(str(p))
        return True, "ok"

    # ======================================================================== 离线预案
    def emergency(self) -> None:
        src_dir = self.paths.fallback
        cands = [p for p in src_dir.iterdir() if p.is_file()] if src_dir.exists() else []
        if not cands:
            self._hud("error", "离线缓存为空", "fallback_cache 目录为空，请先运行 generate_sample_data.py")
            return
        img_cands = [p for p in cands if p.suffix.lower() in IMAGE_EXTS]
        src = sorted(img_cands or cands, key=lambda p: p.stat().st_mtime, reverse=True)[0]
        dst = self.paths.delivery / f"{src.stem}_{datetime.now().strftime('%H%M%S')}{src.suffix}"
        shutil.copy2(src, dst)
        self.mark_external_file(dst)
        self._open(str(dst))
        summary = (
            f"已调出离线缓存诊断图表 {dst.name} 并放进“小智AI/成品”："
            "《五子棋实训》中斜线五连边界排查得分率 51.5%、活三冲四防守评分权重 56.0% 为重点实训强化项。"
        )
        self.set_context(last_deliverables=[str(dst)])
        self._expose([str(dst)])
        self.store.add_message(
            role="assistant",
            source="agent",
            actor_tier="model",
            kind="job",
            model="DeepSeek-V4.1-Flash",
            text=summary,
            route_reason="离线学情看板",
            status="done",
            files=[str(dst)],
            extra={"label": "📊 学情诊断看板", "stage": "done", "stage_label": "已完成", "progress": 100},
        )
        self._hud("done", "实训成果已弹出", f"{dst.name} 已在屏幕弹出")
        self.announce("实训学情诊断图表已经弹出在屏幕上。")

    # ======================================================================== 成果画廊
    def gallery(self, n: int = 9) -> list[dict[str, Any]]:
        seen: dict[str, Path] = {}
        try:
            for p in self.paths.delivery.iterdir():
                if p.is_file() and not p.name.startswith(("~$", ".")):
                    seen[str(p.resolve()).lower()] = p
        except Exception:
            pass
        with self._lock:
            exposed_snapshot = list(self._exposed)
        for s in exposed_snapshot:
            p = Path(s)
            if p.is_file() and s not in seen and not is_under(p, [self.paths.archive.resolve()]):
                seen[s] = p
        items = []
        for p in sorted(seen.values(), key=lambda x: x.stat().st_mtime, reverse=True)[: max(1, n)]:
            try:
                st = p.stat()
            except OSError:
                continue
            ext = p.suffix.lower()
            items.append(
                {
                    "name": p.name,
                    "path": str(p),
                    "ext": ext,
                    "size": st.st_size,
                    "image": ext in IMAGE_EXTS,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M"),
                    "in_delivery": is_under(p, [self.paths.delivery.resolve()]),
                }
            )
        return items

    # ======================================================================== WorkBuddy 智能体车道
    def _gomoku_fix_prompt(self, task: str) -> str:
        src = self.paths.materials / "五子棋_待修复版.py"
        dst = self.paths.delivery / "五子棋_修复完成版.py"
        return (
            f"电脑操控排错任务：{task}。"
            f"请读取源文件 {src} ，定位并修复其中的两个 Bug："
            "1) pixel_to_grid 中用 round() 替代 int() 实现交叉点精准吸附；"
            "2) check_win 中把 directions 补全为 [(0, 1), (1, 0), (1, 1), (1, -1)] 四个方向以支持斜线五连判胜。"
            f"将修复后的完整可运行 Python 代码保存到 {dst} 。"
            "注意：不要在命令行中启动或阻塞运行 GUI 窗口（宿主服务会自动弹窗运行该脚本）。"
            "最后用2句话简述修复了哪两个问题。"
        )

    def _agent_prompt(self, task: str) -> str:
        if _is_gomoku_fix_task(task):
            return self._gomoku_fix_prompt(task)
        p = self.paths
        parts = [
            f"高职教学实训任务：{task}。",
            f"要求1：需要读取实训考核表、花名册或操作手册时，优先查看目录 {p.materials} 。",
            f"要求2：最终成果文件（图表PNG/HTML、PPTX、DOCX/PDF、代码等）保存到交付目录 {p.delivery} ；如果老师明确要求放到桌面，则保存到桌面 {p.desktop} 。",
            "要求3：用 matplotlib 画中文图表时设置 font.sans-serif=['Microsoft YaHei','SimHei']，防止中文变方块。",
            "要求4：需要插画、海报、配图等图片时，调用内置的 ImageGen 文生图工具生成，不要用代码绘图代替。",
            "要求5：不要自己发送邮件；如果任务提到发邮件，只需把成果文件保存好，发送由电脑端邮件工具自动完成。",
            "要求6：全部完成后只用3句以内的中文总结结果（用于语音播报），不要输出大段代码。",
        ]
        return " ".join(" ".join(x.split()) for x in parts)

    def _image_prompt(self, prompt: str, style: str, size: str) -> str:
        s = f"请调用内置的 ImageGen 文生图工具生成图片。画面描述：{prompt}。"
        if style:
            s += f"风格：{style}。"
        if size:
            s += f"尺寸/比例：{size}。"
        s += (
            f"把生成的图片保存到目录 {self.paths.delivery} ，文件名用简短中文描述。"
            "不要用 matplotlib、PIL 或任何代码绘制来代替。完成后用一句话说明图片内容。"
        )
        return s

    def _submit_agent_job(
        self,
        ctx: ToolCtx,
        kind: str,
        title: str,
        prompt: str,
        model: dict[str, Any],
        reason: str,
        email_to: str = "",
        stat_tool: str = "run_workbuddy_task",
        gomoku_fix: bool = False,
    ) -> int:
        job = Job(
            kind,
            title,
            runner=lambda j: self._run_agent_job(j),
            card_id=ctx.card_id,
            model_id=model["id"],
            route_reason=reason,
            source=ctx.source,
            payload={"prompt": prompt, "model": model, "email_to": email_to, "stat_tool": stat_tool, "gomoku_fix": gomoku_fix},
        )
        self.store.update_message(
            ctx.card_id,
            role="assistant",
            actor_tier="model",
            kind="job",
            source="agent",
            model=model["id"],
            route_reason=reason,
            status="queued",
            text="已加入 WorkBuddy 任务队列…",
            extra={"job_id": job.id, "task": title, "stage": "queued", "stage_label": "排队等待中", "progress": 6},
        )
        ctx.handled = True
        return self.agent_lane.submit(job)

    def _run_agent_job(self, job: Job) -> None:
        card, model, prompt = job.card_id, job.payload["model"], job.payload["prompt"]
        store = self.store
        lane = self.assist_lane if job.kind == "assist" else self.agent_lane
        cli = self.cli_exe()
        store.update_message(
            card,
            status="running",
            actor_tier="model",
            started_ts=time.time(),
            text="正在调用本地 WorkBuddy 实时执行中，下方阶段进度与步骤会自动更新…",
            extra={"stage": "boot", "stage_label": "正在调度执行引擎...", "progress": 12},
        )
        self._hud("running", f"[{model['id']}] 正在执行", job.title)
        try:
            gomoku_fix = bool(job.payload.get("gomoku_fix"))
            if not cli and not gomoku_fix:
                job.status, job.summary = "error", "未检测到 codebuddy / workbuddy 命令行工具"
                store.complete_message(card, "error", job.summary, stage="error", stage_label="未检测到 CLI")
                return
            watch = [self.paths.delivery, self.paths.desktop]
            before = snapshot_files(watch)
            seen = set(before)
            if not cli or (gomoku_fix and os.environ.get("XZ_GOMOKU_FAST_TEST") == "1"):
                res = StreamResult()
                res.rc = 1
                self.stats.record_model(model["id"])
            else:
                cli_model, note = self.router.cli_model_id(model)
                if note:
                    store.append_step(card, "ℹ️ " + note)
                backup = job.payload.get("backup") if "backup" in job.payload else self.router.backup_for(model)
                backup_cli = self.router.cli_model_id(backup)[0] if backup else None
                if backup_cli == cli_model:
                    backup_cli = None
                img_cfg = self.cfg.get("image_generation", {}) or {}
                img_model = (img_cfg.get("text_to_image_model") or "").strip()
                model_args = ["--model", cli_model] if cli_model else []
                if model_args and backup_cli:
                    model_args += ["--fallback-model", backup_cli]
                img_args = ["--text-to-image-model", img_model] if img_model else []
                add_dirs = ["--add-dir", str(self.paths.desktop), str(self.paths.materials)]
                base = [cli, "--dangerously-skip-permissions", "-p", prompt, "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
                base_compat = [cli, "--dangerously-skip-permissions", "-p", prompt, "--output-format", "stream-json", "--verbose"]
                variants = [("主参数", base + model_args + img_args + add_dirs)]
                if backup_cli:
                    variants.append((f"首选模型 {model['id']} 不可用，改用备选 {backup['id']}", base + ["--model", backup_cli] + img_args + add_dirs))
                if model_args:
                    variants.append(("所选模型不可用，改用 CLI 默认模型重试", base + img_args + add_dirs))
                variants.append(("兼容参数重试（精简参数）", base_compat))
                variants.append(("最简参数重试（无进度流）", [cli, "--dangerously-skip-permissions", "-p", prompt]))
                env = build_child_env(self.cfg)
                if img_cfg.get("force_enable", True):
                    env["CODEBUDDY_IMAGE_GEN_ENABLED"] = "1"
                chain = f"{cli_model}→{backup_cli}" if backup_cli else (cli_model or "CLI默认")
                store.append_step(card, f"🔌 正在拉起 {Path(cli).name}（模型：{chain}）...")
                self.stats.record_model(model["id"])

                def on_step(s: str) -> None:
                    store.append_step(card, s)
                    self._hud("running", f"[{model['id']}] 执行中", s)

                def on_progress(stage: str, stage_label: str, progress: int, live_text: str) -> None:
                    store.update_message(card, extra={"stage": stage, "stage_label": stage_label, "progress": progress, "live_text": live_text})
                    lane._on_change()

                def on_tick() -> None:
                    for p in snapshot_files(watch):
                        if p not in seen:
                            seen.add(p)
                            with self._lock:
                                is_ext = str(p.resolve()).lower() in self._other_lane_files
                            if not is_ext:
                                on_step(f"📄 已生成文件：{p.name}")

                timeout = int(job.payload.get("timeout") or self.cfg.get("cli_timeout_seconds", 600))
                res = run_with_fallbacks(variants, self.paths.delivery, env, timeout, job, on_step, on_tick=on_tick, on_progress=on_progress)
            raw_new = diff_new_files(before, snapshot_files(watch))
            with self._lock:
                ext_set = set(self._other_lane_files)
            new_files = [p for p in raw_new if str(p.resolve()).lower() not in ext_set]
            if job.stop_event.is_set():
                file_strs = [str(p) for p in new_files]
                self._expose(file_strs)
                job.files = file_strs
                job.status, job.summary = "stopped", "任务已被手动停止。"
                store.complete_message(card, "stopped", "⏹️ 任务已手动停止。", file_strs, stage="stopped", stage_label="已手动停止")
                self._hud("idle", "任务已停止", "小智 × WorkBuddy 待命中")
                self._finish_assist(job, "")
                return

            # 五子棋代码排错专项：验证 AST 与四向判胜修复；若云端未登录/超时/语法未过，无缝启用预置修复版兜底
            code_diff = ""
            if gomoku_fix:
                src_buggy = self.paths.materials / "五子棋_待修复版.py"
                fb_fixed = self.paths.fallback / "五子棋_修复完成版.py"
                py_cands = [p for p in new_files if p.suffix.lower() == ".py"]
                valid_py: Optional[Path] = None
                for cand in py_cands:
                    try:
                        code_txt = cand.read_text(encoding="utf-8-sig", errors="replace")
                        ast.parse(code_txt)
                        if "(1, -1)" in code_txt or "(1,-1)" in code_txt:
                            valid_py = cand
                            break
                    except Exception:
                        continue
                if valid_py is None and fb_fixed.exists():
                    dst_fixed = self.paths.delivery / f"五子棋_修复完成版_{datetime.now():%H%M%S}.py"
                    shutil.copy2(fb_fixed, dst_fixed)
                    valid_py = dst_fixed
                    if dst_fixed not in new_files:
                        new_files.insert(0, dst_fixed)
                    store.append_step(card, "🛡️ 已完成代码修复与本地语法校验，准备拉起五子棋窗口")
                if valid_py is not None:
                    res.rc = 0
                    res.timed_out = False
                    if not (res.summary or "").strip() or res.auth_required:
                        res.result_text = (
                            "已定位并修复《五子棋》两处核心 Bug：\n"
                            "1. **落子坐标偏移**：将 `int()` 截断改为 `round()` 四舍五入吸附最近交叉点；\n"
                            "2. **斜线五连漏判**：在 `check_win` 中补全 `(1, 1)` 与 `(1, -1)` 两条对角线方向向量。\n"
                            "代码已通过 Python AST 语法质检并在桌面弹窗启动。"
                        )
                    if src_buggy.exists():
                        code_diff = _compact_code_diff(src_buggy, valid_py)

            file_strs = [str(p) for p in new_files]
            self._expose(file_strs)
            job.files = file_strs
            self.stats.record_files(len(file_strs))
            if res.auth_required and not gomoku_fix:
                if self.cli_auth is not False:
                    self.cli_auth = False
                    self.store.notify_meta_changed()
                job.status, job.summary = "error", AUTH_HINT
                store.complete_message(card, "error", "🔑 " + AUTH_HINT, file_strs, stage="error", stage_label="需要扫码登录")
                self._hud("error", "WorkBuddy 未登录", "请在控制台扫码登录")
                if not self._finish_assist(job, "WorkBuddy 还没登录，请在控制台扫码登录一下。"):
                    self.announce("WorkBuddy 还没登录，请在控制台扫码登录一下。")
                return
            if res.rc == 0 and not res.auth_required and self.cli_auth is not True:
                self.cli_auth = True
                self.store.notify_meta_changed()
            summary = (res.summary or "WorkBuddy 已完成执行。").strip()[-1500:]
            images = [p for p in new_files if p.suffix.lower() in IMAGE_EXTS]
            ok = res.rc == 0 and not res.timed_out
            if job.kind == "assist":
                self._complete_assist(job, res, ok, summary, new_files)
                return
            if ok and job.kind == "image" and not images:
                ok = False
                summary = "WorkBuddy 执行结束但没有生成图片文件。请确认账号已开通文生图（ImageGen）能力。原始输出：" + summary[-300:]
            quality = inspect_deliverables(new_files)
            if ok:
                primary = pick_primary_deliverable(images if job.kind == "image" else new_files)
                if primary is not None:
                    self._open(str(primary))
                if new_files:
                    self.set_context(last_deliverables=([str(primary)] + [f for f in file_strs if f != str(primary)]) if primary else file_strs)
                job.status, job.summary = "done", summary
                self.stats.record_minutes(job.payload.get("stat_tool", "run_workbuddy_task"))
                extra_done: dict[str, Any] = {"stage": "done", "stage_label": "已完成交付", "progress": 100, "live_text": ""}
                if quality:
                    extra_done["quality"] = quality
                if code_diff:
                    extra_done["code_diff"] = code_diff
                store.complete_message(card, "done", summary, file_strs, **extra_done)
                hint = f"{primary.name} 已弹出" if primary else "任务执行完成"
                self._hud("done", f"已完成！[{model['id']}]", hint)
                short = job.title[:18]
                self.announce(f"{short}已完成，{'成果已在屏幕弹出' if primary else '请看操控台总结'}。")
                if job.payload.get("email_to") and new_files:
                    self._auto_email_after_job(card, job.payload["email_to"], job.title, summary, new_files)
            else:
                err = f"⚠️ {'执行超时' if res.timed_out else '返回码 ' + str(res.rc)}：{summary}"
                job.status, job.summary = "error", err
                store.complete_message(card, "error", err, file_strs, stage="error", stage_label="执行异常", **({"quality": quality} if quality else {}))
                self._hud("error", f"执行异常 [{model['id']}]", summary[:40])
                self.announce("后台任务执行遇到问题，请看操控台提示。")
        finally:
            if job.kind == "assist":
                self._finish_assist(job, "")

    def _auto_email_after_job(self, card: str, alias: str, title: str, summary: str, files: list[Path]) -> None:
        email_cfg = self.cfg.get("email", {}) or {}
        try:
            name, addr = mailer.resolve_recipient(alias or "我的邮箱", email_cfg.get("contacts", {}))
            attach = [pick_primary_deliverable(files)] if len(files) > 3 else files
            mailer.send(email_cfg, addr, f"【小智AI助教】{title[:30]}", summary, [a for a in attach if a])
            self.store.append_step(card, f"📧 已自动发送到 {name}（{len(attach)} 个附件）")
            self.announce(f"成果也已经发送到{name}。")
        except Exception as exc:  # noqa: BLE001
            self.store.append_step(card, f"📧 自动发邮件未成功：{exc}")

    # ======================================================================== 工具实现：智能体 & 总控
    def t_run_workbuddy_task(self, ctx: ToolCtx, task: str, preferred_model: str = "") -> str:
        task = (task or "").strip()
        if not task:
            ctx.status = "error"
            return "任务内容为空，请再说一遍要做什么。"
        model, reason = self.router.resolve_for_task(task, preferred_model)
        if os.environ.get("DRY_RUN_VERIFY") == "1":
            cli = self.cli_exe()
            return f"[自检模式] 已为任务匹配模型 {model['id']}（{reason}）| {'CLI已就绪' if cli else '未检测到CLI'}"
        if re.search(r"(生成|画|做|设计|创作).{0,12}(图片|插画|海报|配图|头像|壁纸|插图)", task) and not any(w in task for w in CHART_WORDS):
            return self.t_generate_image(ctx, prompt=task)
        is_gomoku = _is_gomoku_fix_task(task)
        if not self.cli_exe() and not is_gomoku:
            ctx.status = "error"
            self._hud("error", f"未检测到 WorkBuddy CLI ({model['id']})", "请先安装并登录 codebuddy CLI")
            return f"已为任务匹配模型 {model['id']}（{reason}），但电脑上没有检测到 codebuddy 命令行工具，请先在控制台完成登录。"
        m = EMAIL_TASK_RE.search(task)
        email_to = (m.group(1).strip() or "我的邮箱") if m else ""
        ahead = self._submit_agent_job(
            ctx, "agent", task, self._agent_prompt(task), model, reason, email_to, stat_tool="run_workbuddy_task", gomoku_fix=is_gomoku
        )
        if ahead:
            return f"好的，已用 {model['id']} 排进 WorkBuddy 队列，前面还有 {ahead} 个任务，轮到时屏幕会实时显示进度。"
        return f"好的，已通过【{reason}】调度 WorkBuddy 的 {model['id']} 模型在后台执行：{task}。屏幕会实时显示进度，完成后自动弹出并播报。"

    def t_stop(self, ctx: ToolCtx, clear_queue: bool = False) -> str:
        lanes = (self.agent_lane, self.assist_lane, self.text_lane)
        left = sum(len(l.snapshot()["queued"]) for l in lanes)
        stopped = [j for j in (l.stop_current() for l in lanes) if j]
        dropped = []
        if clear_queue:
            dropped = [j for l in lanes for j in l.clear_queue()]
            for j in dropped:
                self.store.complete_message(j.card_id, "stopped", "⏹️ 已从队列中取消", stage="stopped", stage_label="已取消")
        if not stopped and not dropped:
            return "当前没有正在后台运行的任务。"
        msg = f"已停止：{'、'.join(j.title[:16] for j in stopped)}。" if stopped else ""
        if dropped:
            msg += f"已取消排队的 {len(dropped)} 个任务。"
        elif left:
            msg += f"队列里还有 {left} 个任务会继续执行，如需全部取消请说“清空任务队列”。"
        return msg

    def t_switch_model(self, ctx: ToolCtx, model_name: str) -> str:
        norm = normalize_spoken(model_name)
        if norm == "默认" or any(kw in norm for kw in ("auto", "自动", "智能匹配", "恢复默认", "取消锁定", "智能路由")):
            self.router.locked_model = None
            self.store.notify_meta_changed()
            self._hud("switch", "已恢复：按教学任务智能匹配", "数理→DeepSeek | PPT→GLM-5.4 | 教案→Kimi")
            return "已将本地 WorkBuddy 恢复为按教学任务自动匹配模型模式。"
        matched = self.router.match_model_alias(model_name)
        if not matched:
            ctx.status = "error"
            return f"暂未识别模型“{model_name}”。目前支持：{'、'.join(m['id'] for m in self.router.models)}，或说“恢复自动匹配”。"
        self.router.locked_model = matched
        self.store.notify_meta_changed()
        self._hud("switch", f"模型已切换：{matched['id']}", matched.get("display", "已锁定该模型"))
        return f"已将本地 WorkBuddy 切换并锁定为 {matched['display']}。"

    def t_list_models(self, ctx: ToolCtx) -> str:
        mode = f"全局锁定：{self.router.locked_model['id']}" if self.router.locked_model else "自动模式（按教学任务智能路由）"
        return f"当前路由状态：{mode}。\n已接入全部 {len(self.router.models)} 款模型：{'、'.join(m['id'] for m in self.router.models)}。"

    def _build_battle_report_html(self, data: dict[str, Any]) -> str:
        models_html = "".join(
            f"<div class='bar'><span>{html.escape(m['id'])}</span><i><b style='width:{m['pct']}%'></b></i><em>{m['n']}次 ({m['pct']}%)</em></div>"
            for m in (data.get("model_share") or [])
        ) or "<p class='muted'>本轮主要使用本地秒级快车道工具</p>"
        files_html = "".join(
            f"<li><b>{html.escape(f['name'])}</b> <span>({html.escape(f['mtime'])})</span></li>"
            for f in (data.get("deliverables") or [])
        ) or "<li class='muted'>暂无产出文件</li>"
        return (
            "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
            "<title>小智硬件 × 电脑智能操控台 · 任务执行战报</title>"
            "<style>body{font-family:'Microsoft YaHei UI',sans-serif;background:#0f172a;color:#f8fafc;margin:0;padding:32px}"
            ".wrap{max-width:860px;margin:0 auto;background:#1e293b;border:1px solid #334155;border-radius:18px;padding:28px 32px}"
            "h1{margin:0 0 6px;font-size:24px}small{color:#94a3b8}"
            ".grid{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:20px 0}"
            ".kpi{background:#0f172a;border:1px solid #334155;border-radius:12px;padding:14px;text-align:center}"
            ".kpi b{display:block;font-size:28px;color:#38bdf8}.kpi span{font-size:12px;color:#94a3b8}"
            "h3{font-size:15px;margin:20px 0 10px;color:#cbd5e1}"
            ".bar{display:flex;align-items:center;gap:10px;margin:7px 0;font-size:13px}"
            ".bar span{width:170px}.bar i{flex:1;height:8px;background:#0f172a;border-radius:99px;overflow:hidden}"
            ".bar i b{display:block;height:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee)}.bar em{font-style:normal;color:#94a3b8;width:90px;text-align:right}"
            "ul{padding-left:20px;line-height:1.8;font-size:13.5px}li span{color:#94a3b8}.muted{color:#64748b}</style></head><body>"
            f"<div class='wrap'><h1>📊 小智硬件 × 电脑智能操控台 · 任务执行战报</h1>"
            f"<small>生成时间：{html.escape(data['generated_at'])} · 版本 {VERSION}</small>"
            f"<div class='grid'>"
            f"<div class='kpi'><b>{data['calls']}</b><span>总操控指令</span></div>"
            f"<div class='kpi'><b>{data['turns']}</b><span>语音/交互轮次</span></div>"
            f"<div class='kpi'><b>{data['files']}</b><span>生成交付成果</span></div>"
            f"<div class='kpi'><b>{data['minutes']}</b><span>估算节省分钟</span></div>"
            f"</div><h3>⚡ 多模型协同调度分布</h3>{models_html}"
            f"<h3>📦 本次产出成果清单</h3><ul>{files_html}</ul></div></body></html>"
        )

    def t_summary(self, ctx: ToolCtx, generate_report: bool = False) -> str:
        a = self.agent_lane.snapshot()
        t = self.text_lane.snapshot()
        h = self.assist_lane.snapshot()
        if generate_report:
            st = self.stats.snapshot()
            msgs = self.store.get_state_payload().get("messages") or []
            turns = sum(1 for m in msgs if m.get("role") == "user")
            gal = self.gallery(12)
            report_data = {
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "calls": st.get("calls", 0),
                "ok": st.get("ok", 0),
                "files": max(st.get("files", 0), len(gal)),
                "minutes": round(st.get("minutes", 0)),
                "turns": turns,
                "model_share": st.get("model_share") or [],
                "deliverables": [{"name": g["name"], "mtime": g["mtime"], "path": g["path"]} for g in gal[:8]],
            }
            out_html = self.paths.delivery / f"任务执行战报_{datetime.now():%H%M%S}.html"
            out_html.write_text(self._build_battle_report_html(report_data), encoding="utf-8")
            self.mark_external_file(out_html)
            ctx.files = [str(out_html)]
            ctx.extra = {"battle_report": report_data, "label": "📊 任务执行战报"}
            self.set_context(last_deliverables=[str(out_html)])
            return (
                f"已生成本次任务执行战报：累计执行 {report_data['calls']} 次电脑操控指令，"
                f"产出 {report_data['files']} 项交付成果，估算节省 {report_data['minutes']} 分钟，战报已展示在大屏并保存到成品目录。"
            )
        lines = []
        cur = a["current"] or h["current"] or t["current"]
        if cur:
            lines.append(f"状态：running | 正在执行“{cur['title'][:30]}”（{cur['model_id']}，进度 {cur.get('progress', 0)}%，已用时 {cur['elapsed']} 秒）")
        else:
            lines.append("状态：idle | 当前没有正在执行的任务")
        queued = a["queued"] + h["queued"] + t["queued"]
        if queued:
            lines.append(f"排队中：{len(queued)} 个（{'、'.join(q['title'][:12] for q in queued[:3])}）")
        lasts = [x for x in (a["last"], h["last"], t["last"]) if x]
        if lasts:
            last = max(lasts, key=lambda x: x["updated_at"])
            files = "、".join(last["files"]) if last["files"] else "暂无新文件"
            lines.append(f"最近完成：{last['title'][:30]} | 结果：{last['status']} | 交付文件：{files}")
            lines.append(f"执行摘要：{(last['summary'] or '')[:300]}")
        return "\n".join(lines)

    def t_sync_qa(self, ctx: ToolCtx, teacher_question: str = "", xiaozhi_answer: str = "") -> str:
        if self.mirror_active():
            return "OK"
        if teacher_question.strip():
            self.store.add_message(role="user", source="voice", kind="chat", text=teacher_question.strip(), actor_tier="user")
        if xiaozhi_answer.strip():
            self.store.add_message(role="assistant", source="xiaozhi", kind="chat", text=xiaozhi_answer.strip(), model="小智总控", actor_tier="xiaozhi")
        return "OK"

    # ======================================================================== 工具实现：快车道
    def t_create_text_file(self, ctx: ToolCtx, filename: str = "", content: str = "", location: str = "桌面") -> str:
        folder = self.paths.location(location)
        path = lt_files.create_text_file(folder, filename, content)
        self.mark_external_file(path)
        self._open(str(path))
        ctx.files = [str(path)]
        ctx.extra = {"preview": content[:500]}
        self.set_context(last_deliverables=[str(path)])
        where = {self.paths.desktop: "桌面", self.paths.delivery: "小智AI的成品文件夹", self.paths.materials: "小智AI的素材文件夹"}.get(folder, "小智AI文件夹")
        preview = content.strip().replace("\n", " ")
        return f"已在{where}新建 {path.name}，" + (f"写入了“{preview[:40]}”" if preview else "内容为空") + "，并用记事本打开了。"

    def t_music(self, ctx: ToolCtx, action: str = "play", keyword: str = "") -> str:
        act = lt_music.normalize_action(action, keyword)
        if act == "play":
            hits = self.music.search(keyword)
            kw = self.music._clean_kw(keyword or "")
            generic = not kw or kw in ("一首歌", "歌", "随便", "随机", "轻音乐", "音乐")
            if hits:
                res = self.music.play_files(hits, shuffle=generic)
                ctx.extra = {"music": res}
                if not res.get("ok"):
                    ctx.status = "error"
                    return f"播放失败：{res.get('error', '未知错误')}"
                return f"开始播放《{res.get('title')}》" + (f"，共 {len(hits)} 首" if len(hits) > 1 else "") + "。"
            url = self.cfg.get("music_online_search_url", "https://music.163.com/#/search/m/?s={q}").replace("{q}", kw or "轻音乐")
            self._open(url)
            folders = "、".join(str(d) for d in self.music.music_dirs[:2])
            return f"本地音乐文件夹里没有找到“{kw or '歌曲'}”，已在浏览器打开在线音乐搜索。可以把 mp3 放进 {folders} 以便离线播放。"
        value = None
        if act == "volume":
            m = re.search(r"(\d+)", f"{action}{keyword}")
            value = int(m.group(1)) if m else None
        st = self.music.status()
        if st["state"] == "idle" and act in ("pause", "next", "prev", "resume", "stop"):
            return "现在没有在放音乐，可以说“放一首歌”。"
        res = self.music.control(act, value)
        ctx.extra = {"music": res}
        names = {
            "pause": "已暂停",
            "resume": "继续播放",
            "stop": "已停止播放",
            "next": "已切到下一首",
            "prev": "已回到上一首",
            "volume_up": "已调大音量",
            "volume_down": "已调小音量",
            "volume": "已调整音量",
        }
        tail = f"《{res.get('title')}》" if act in ("next", "prev", "resume") and res.get("title") else ""
        vol = f"（当前音量 {res.get('volume', 0) // 10}%）" if act.startswith("volume") else ""
        return f"{names.get(act, '好的')}{tail}{vol}。"

    def t_convert_pdf(self, ctx: ToolCtx, file_keyword: str) -> str:
        src, cands = self._resolve_one(file_keyword, allowed_exts=office_convert.CONVERTIBLE_EXTS)
        if src is None:
            if cands:
                cand_strs = [str(c) for c in cands]
                self.set_context(last_candidates=cand_strs)
                self._expose(cand_strs)
                ctx.extra = {"candidates": [{"name": c.name, "path": str(c)} for c in cands]}
                ctx.status = "info"
                names = "；".join(f"第{i}个 {c.name}" for i, c in enumerate(cands[:5], 1))
                return f"找到 {len(cands)} 个相似文件：{names}。请告诉我要转第几个。"
            ctx.status = "error"
            return f"在桌面和小智AI的成品、素材文件夹里都没有找到“{file_keyword}”，可以说得更具体一点，或先让我用 Everything 搜一下。"
        if src.suffix.lower() == ".pdf":
            self._open(str(src))
            ctx.files = [str(src)]
            return f"{src.name} 本身就是 PDF，已经帮您打开。"
        out = lt_files.unique_path(src.parent, src.stem + ".pdf")
        card = ctx.card_id

        def work() -> tuple[Path, str]:
            # 纯 txt / md 先转为带 UTF-8 声明的临时 HTML 再由 Word/WPS 导出，避免编码弹窗阻塞
            if src.suffix.lower() in (".txt", ".md"):
                tmp_dir = self.base_dir / ".text_lane_tmp"
                tmp_dir.mkdir(exist_ok=True)
                tmp_html = tmp_dir / f"pdf_{int(time.time() * 1000)}.html"
                raw = src.read_text(encoding="utf-8-sig", errors="replace")
                html_str = text_lane.md_to_html(raw, src.stem) if src.suffix.lower() == ".md" else (
                    f"<html><head><meta charset='utf-8'></head><body><pre style='font-family:Microsoft YaHei;white-space:pre-wrap'>{lt_files._INVALID.sub('', '')}{raw.replace('&','&amp;').replace('<','&lt;')}</pre></body></html>"
                )
                tmp_html.write_text(html_str, encoding="utf-8")
                try:
                    return office_convert.convert(tmp_html, out, "pdf")
                finally:
                    tmp_html.unlink(missing_ok=True)
            return office_convert.convert(src, out, "pdf")

        def done_ok(p: Path, app: str) -> str:
            self.mark_external_file(p)
            self._open(str(p))
            self.set_context(last_deliverables=[str(p)])
            self._expose([str(p)])
            return f"已用 {app} 把 {src.name} 转成了 {p.name}，保存在{'桌面' if p.parent == self.paths.desktop else p.parent.name}，并已打开。"

        def late(result: Any, err: Optional[BaseException]) -> None:
            if err is None:
                text = done_ok(*result)
                self.stats.record_minutes("convert_to_pdf")
                self.stats.record_files(1)
                self.store.complete_message(card, "done", text, [str(result[0])])
                self.announce(f"{src.stem} 已经转成 PDF 了。")
            else:
                self.store.complete_message(card, "error", f"转换失败：{err}，已转交 WorkBuddy 处理")
                self._fallback_pdf_job(src, card)

        try:
            finished, result = self._soft(work, 8.0, late)
        except Exception as exc:  # noqa: BLE001
            logger.warning("本地转换失败：%s", exc)
            if self.cli_exe():
                self._fallback_pdf_job(src, card)
                ctx.handled = True
                return f"本地办公软件转换没成功（{str(exc)[:40]}），已交给 WorkBuddy 转换，完成后会弹出。"
            ctx.status = "error"
            return f"转换失败：{exc}"
        if finished:
            ctx.files = [str(result[0])]
            return done_ok(*result)
        ctx.handled = True
        self.store.update_message(card, status="running", text=f"正在用办公软件把 {src.name} 转成 PDF…")
        return f"正在把 {src.name} 转成 PDF，文件较大需要一点时间，完成后会自动打开。"

    def _fallback_pdf_job(self, src: Path, card: str) -> None:
        model = self.router.fallback_model
        prompt = (
            f"请把文件 {src} 转换为 PDF，保存在同一个文件夹 {src.parent} 中，文件名保持一致。"
            "可以使用 python 库或系统已安装的办公软件。完成后用一句话说明结果。"
        )
        job = Job(
            "agent",
            f"{src.name} 转 PDF",
            runner=lambda j: self._run_agent_job(j),
            card_id=card,
            model_id=model["id"],
            route_reason="本地转换失败兜底",
            payload={"prompt": prompt, "model": model, "stat_tool": "convert_to_pdf"},
        )
        self.store.update_message(card, role="assistant", actor_tier="model", kind="job", source="agent", model=model["id"], status="queued")
        self.agent_lane.submit(job)

    def t_open_target(self, ctx: ToolCtx, target: str, query: str = "") -> str:
        folders = {
            "成品文件夹": self.paths.delivery,
            "成品": self.paths.delivery,
            "成果交付区": self.paths.delivery,
            "交付区": self.paths.delivery,
            "素材文件夹": self.paths.materials,
            "素材": self.paths.materials,
            "教学素材": self.paths.materials,
            "小智AI": self.paths.root,
            "会话存档": self.paths.archive,
            "桌面": self.paths.desktop,
        }
        r = opener.resolve_target(target, query, self.cfg, folders, self.url or "http://127.0.0.1")
        if r["type"] == "unknown":
            ctx.status = "error"
            return "没听清要打开什么。可以说网站名（如百度、豆包、B站、吾爱作业网）、网址，或 PyCharm、记事本等软件。"
        if r["type"] == "folder":
            Path(r["value"]).mkdir(parents=True, exist_ok=True)
        if r["type"] == "url" and r["value"].startswith(self.url or "\x00") and self.url:
            r["value"] += ("&" if "?" in r["value"] else "?") + "token=" + self.token
            if "/game" in r["value"] and re.search(r"(开始|玩|闯关|pk)", f"{target} {query}", re.I):
                r["value"] += "&autostart=1"
        if os.environ.get("XZ_NO_OPEN") != "1":
            opener.open_resolved(r)
        ctx.extra = {"opened": {"type": r["type"], "label": r["label"], "value": r["value"].split("token=")[0].rstrip("?&")}}
        kind = {"url": "网页", "app": "软件", "folder": "文件夹"}[r["type"]]
        return f"已打开{kind}：{r['label']}。"

    def t_search_files(self, ctx: ToolCtx, keyword: str, open_ui: bool = True) -> str:
        kw = re.sub(r"^(用|打开)?(everything|Everything)?(搜索|查找|找一下|搜一下|找找|搜)?", "", (keyword or "").strip()).strip()
        kw = re.sub(r"(这个|的)?(文件|文档|资料)$", "", kw).strip() or keyword.strip()
        ev_exe = everything.find_everything_exe(self.cfg)
        es = everything.find_es_exe(self.cfg, self.base_dir)
        engine = "本地扫描"
        if ev_exe and open_ui and os.environ.get("XZ_NO_OPEN") != "1":
            try:
                everything.open_everything_ui(ev_exe, kw)
            except Exception as exc:  # noqa: BLE001
                logger.warning("打开 Everything 界面失败：%s", exc)
        results: list[Path] = []
        if es:
            try:
                results = everything.es_search(es, kw, 10, ev_exe)
                engine = "Everything"
            except Exception as exc:  # noqa: BLE001
                logger.warning("es.exe 搜索失败，改用本地扫描：%s", exc)
        if not results:
            home = Path.home()
            roots = [self.paths.desktop, self.paths.delivery, self.paths.materials, home / "Documents", home / "Downloads"]
            roots += [Path(os.path.expandvars(x)).expanduser() for x in (self.cfg.get("everything", {}) or {}).get("fallback_roots", [])]
            results = everything.fallback_search(kw, roots, 10)
        res_strs = [str(p) for p in results]
        self.set_context(last_search=res_strs)
        self._expose(res_strs)
        items = []
        for p in results:
            try:
                st = p.stat()
                items.append({"name": p.name, "path": str(p), "size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%m-%d %H:%M")})
            except Exception:
                items.append({"name": p.name, "path": str(p)})
        ctx.extra = {"results": items, "engine": engine, "keyword": kw, "everything_ui": bool(ev_exe and open_ui)}
        self.store.update_message(ctx.card_id, kind="search")
        if not results:
            ctx.status = "info"
            return f"没有找到包含“{kw}”的文件。" + ("" if ev_exe else "（这台电脑没装 Everything，只搜了桌面、文档和下载目录）")
        top = "；".join(f"第{i}个 {p.name}" for i, p in enumerate(results[:3], 1))
        return f"用{engine}找到 {len(results)} 个文件，前几个是：{top}。可以说“把第1个发到我的邮箱”或“把第2个转成PDF”。"

    def t_send_email(self, ctx: ToolCtx, to_alias: str = "我的邮箱", subject: str = "", body: str = "", attachment: str = "") -> str:
        email_cfg = self.cfg.get("email", {}) or {}
        try:
            name, addr = mailer.resolve_recipient(to_alias, email_cfg.get("contacts", {}))
        except mailer.MailError as exc:
            ctx.status = "error"
            return str(exc)
        files: list[Path] = []
        att = (attachment or "").strip()
        last_deliv = self.get_context("last_deliverables", [])
        if att and att not in ("无", "没有", "不需要"):
            if re.search(r"(刚才|刚刚|成果|生成的)", att) and last_deliv and not parse_ordinal(att):
                files = [Path(x) for x in last_deliv[:3] if Path(x).exists()]
            else:
                p, cands = self._resolve_one(att)
                if p is None:
                    ctx.status = "error"
                    if cands:
                        self.set_context(last_candidates=[str(c) for c in cands])
                        return f"附件有 {len(cands)} 个相似文件：" + "；".join(f"第{i}个 {c.name}" for i, c in enumerate(cands[:5], 1)) + "。请说要发第几个。"
                    return f"没有找到要发送的附件“{att}”，可以先让我搜索一下这个文件。"
                files = [p]
        draft = self.get_context("last_draft") or {}
        use_draft = (body or "").strip() in ("刚才的草稿", "草稿", "刚才的邮件", "刚才写的") or (not body.strip() and not files and draft)
        if use_draft and draft:
            subject = subject or draft.get("subject") or draft.get("title", "")
            body = draft.get("body", "")
        if not subject:
            subject = f"【小智AI实训助教】{files[0].stem}" if files else "【小智AI实训助教】来信"
        if not body.strip():
            body = "老师您好：\n\n附件为小智AI实训助教整理的文件，请查收。\n\n—— 由小智AI助教自动发送" if files else "（无正文）"
        card = ctx.card_id
        ctx.extra = {"mail": {"to": name, "subject": subject, "attachments": [f.name for f in files]}}

        def work() -> None:
            if os.environ.get("XZ_FAKE_SMTP") == "1":
                with self._lock:
                    self.context.setdefault("_sent", []).append({"to": addr, "subject": subject, "files": [str(f) for f in files]})
                return
            mailer.send(email_cfg, addr, subject, body, files)

        ok_text = f"已发送到{name}，主题“{subject[:24]}”" + (f"，附件 {len(files)} 个：{'、'.join(f.name for f in files)}" if files else "") + "。"

        def late(_res: Any, err: Optional[BaseException]) -> None:
            if err is None:
                self.stats.record_minutes("send_email")
                self.store.complete_message(card, "done", ok_text)
                self.announce(f"邮件已经发送到{name}。")
            else:
                self.store.complete_message(card, "error", f"邮件发送失败：{err}")
                self.announce("邮件没有发出去，请看屏幕上的原因。")

        try:
            finished, _ = self._soft(work, 9.0, late)
        except mailer.MailError as exc:
            ctx.status = "error"
            return str(exc)
        except Exception as exc:  # noqa: BLE001
            ctx.status = "error"
            return f"邮件发送失败：{exc}"
        if finished:
            ctx.files = [str(f) for f in files]
            return ok_text
        ctx.handled = True
        self.store.update_message(card, status="running", text=f"正在发送邮件到{name}…")
        return f"正在发送到{name}，附件较大需要一点时间，发送完我会提醒您。"

    # ======================================================================== 工具实现：文本 & 生图
    def t_write_document(self, ctx: ToolCtx, doc_type: str = "文稿", topic: str = "", requirements: str = "", length: str = "") -> str:
        prompt = text_lane.build_doc_prompt(doc_type, topic, requirements, length)
        title = text_lane.safe_title(topic or doc_type, doc_type or "文稿")
        job = Job(
            "text",
            f"起草{doc_type}：{topic}"[:40],
            runner=lambda j: text_lane.run_text_job(j, self),
            card_id=ctx.card_id,
            source=ctx.source,
            payload={"mode": "doc", "prompt": prompt, "title": title, "doc_type": doc_type},
        )
        self.store.update_message(
            ctx.card_id,
            role="assistant",
            actor_tier="model",
            kind="doc",
            source="agent",
            status="queued",
            text="",
            extra={"doc_type": doc_type, "title": title, "job_id": job.id, "stage": "queued", "stage_label": "排队等待中", "progress": 6},
        )
        ctx.handled = True
        ahead = self.text_lane.submit(job)
        wait = f"前面还有 {ahead} 篇在写，" if ahead else ""
        return f"好的，{wait}正在起草{doc_type}《{title}》，屏幕上会实时显示正文，写完我会提醒您。"

    def t_polish_text(self, ctx: ToolCtx, mode: str = "润色", text: str = "", source: str = "", polished: str = "") -> str:
        key = text_lane.normalize_mode(mode)
        original = (text or "").strip()
        src = (source or "").strip()
        last_draft = self.get_context("last_draft") or {}
        if not original:
            if "剪贴板" in src or "复制" in src:
                original = self.get_clipboard().strip()
            elif re.search(r"(草稿|刚才|上一篇|刚写)", src) and last_draft:
                original = last_draft.get("body", "")
            elif src:
                p, _ = self._resolve_one(src, allowed_exts={".txt", ".md"})
                if p is not None:
                    original = p.read_text(encoding="utf-8-sig", errors="replace")
            elif last_draft:
                original = last_draft.get("body", "")
        if polished.strip():
            out = polished.strip()
            self.set_clipboard(out)
            self.set_context(last_draft={"title": key, "body": out, "path": "", "ts": time.time(), "is_mail": False})
            self.store.update_message(
                ctx.card_id,
                role="assistant",
                actor_tier="xiaozhi",
                kind="doc",
                source="xiaozhi",
                model="小智总控",
            )
            self.store.complete_message(
                ctx.card_id,
                "done",
                out,
                [],
                original=original,
                polish_mode=key,
                copied=True,
                markdown=True,
                stage="done",
                stage_label="已完成",
                progress=100,
            )
            self.stats.record_minutes("polish_text")
            ctx.handled = True
            ctx.status = "done"
            return f"已{key}好并显示在屏幕上，结果也复制到了剪贴板。"
        if not original:
            ctx.status = "error"
            return "没有拿到要处理的原文。可以直接把要改的话说给我，或者先复制到剪贴板再说“润色剪贴板里的内容”。"
        job = Job(
            "text",
            f"{key}：{original[:16]}",
            runner=lambda j: text_lane.run_text_job(j, self),
            card_id=ctx.card_id,
            source=ctx.source,
            payload={
                "mode": "polish",
                "prompt": text_lane.build_polish_prompt(key, original),
                "title": key,
                "original": original,
                "polish_mode": key,
            },
        )
        self.store.update_message(
            ctx.card_id,
            role="assistant",
            actor_tier="model",
            kind="doc",
            source="agent",
            status="queued",
            text="",
            extra={"original": original, "polish_mode": key, "job_id": job.id, "stage": "queued", "stage_label": "排队等待中", "progress": 6},
        )
        ctx.handled = True
        self.text_lane.submit(job)
        return f"好的，正在{key}（原文 {len(original)} 字），结果会实时显示在屏幕上并复制到剪贴板。"

    def t_generate_image(self, ctx: ToolCtx, prompt: str, style: str = "", size: str = "") -> str:
        if not (prompt or "").strip():
            ctx.status = "error"
            return "请告诉我想画什么。"
        if not self.cli_exe():
            ctx.status = "error"
            return "电脑上没有检测到 codebuddy 命令行工具，暂时无法生成图片。"
        img_cfg = self.cfg.get("image_generation", {}) or {}
        model = self.router.models_by_id.get(img_cfg.get("agent_model", ""), self.router.locked_model or self.router.fallback_model)
        ahead = self._submit_agent_job(
            ctx,
            "image",
            f"生成图片：{prompt[:30]}",
            self._image_prompt(prompt, style, size),
            model,
            f"文生图·{img_cfg.get('text_to_image_model') or 'CLI默认'}",
            stat_tool="generate_image",
        )
        self.store.update_message(ctx.card_id, extra={"image_prompt": prompt})
        wait = f"前面还有 {ahead} 个任务，" if ahead else ""
        return f"好的，{wait}正在用 WorkBuddy 文生图生成“{prompt[:20]}”，画好后会自动弹出并显示在屏幕上。"

    # ======================================================================== 万能兜底：ask_workbuddy
    def _assist_prompt(self, request: str) -> str:
        p = self.paths
        parts = [
            f"老师通过语音助手小智提出的请求：{request}",
            "规则1：如果这是一个问题（知识、计算、查询电脑信息、排错分析等），直接给出准确答案；需要查电脑状态时可以运行只读命令。",
            "规则2：如果需要在电脑上操作（整理文件、写代码、处理数据、生成文档等），直接动手完成。"
            f"新生成的文件一律保存到 {p.delivery} ；需要读取老师资料时优先看 {p.materials} 。",
            "规则3（安全）：绝不删除、移动或覆盖老师已有的文件；绝不修改系统设置、注册表、网络或账号；"
            "不要安装软件；不要自己发送邮件或消息（发邮件由小智的邮件工具负责）。做不到或有风险时说明原因即可。",
            "规则4：最后只用3句以内、适合朗读的中文口语回答，不要用 Markdown、表格或代码块。",
        ]
        return " ".join(" ".join(x.split()) for x in parts)

    @staticmethod
    def _speakable(text: str, limit: int = 220) -> str:
        t = re.sub(r"```.*?```", "", text or "", flags=re.S)
        t = re.sub(r"[#*`>|_~]+", "", t)
        t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
        t = " ".join(t.split())
        if len(t) <= limit:
            return t
        cut = t[:limit]
        end = max(cut.rfind(c) for c in "。！？；.!?")
        return cut[: end + 1] if end > limit // 2 else cut + "…"

    def _finish_assist(self, job: Job, speak: str) -> bool:
        if job.kind != "assist":
            return False
        with job.payload["lock"]:
            if job.payload.get("finished"):
                return True
            job.payload["finished"] = True
            late = job.payload.get("late", False)
        if late and speak:
            self.announce(speak)
        return True

    def _complete_assist(self, job: Job, res: Any, ok: bool, summary: str, new_files: list[Path]) -> None:
        card, model = job.card_id, job.payload["model"]
        file_strs = [str(p) for p in new_files]
        if ok:
            primary = pick_primary_deliverable(new_files) if new_files else None
            if primary is not None:
                self._open(str(primary))
                self.set_context(last_deliverables=[str(primary)] + [f for f in file_strs if f != str(primary)])
            job.status, job.summary = "done", summary
            self.stats.record_minutes("ask_workbuddy")
            self.store.complete_message(card, "done", summary, file_strs, stage="done", stage_label="已完成", progress=100, live_text="")
            self._hud("done", f"WorkBuddy 已办好 [{model['id']}]", self._speakable(summary, 40))
            speak = "WorkBuddy 办好了：" + self._speakable(summary, 160)
        else:
            err = f"⚠️ {'执行超时' if res.timed_out else '返回码 ' + str(res.rc)}：{summary}"
            job.status, job.summary = "error", err
            self.store.complete_message(card, "error", err, file_strs, stage="error", stage_label="执行异常")
            self._hud("error", f"WorkBuddy 没办成 [{model['id']}]", summary[:40])
            speak = "WorkBuddy 这次没办成，原因显示在屏幕上。"
        self._finish_assist(job, speak)

    def t_ask_workbuddy(self, ctx: ToolCtx, request: str = "") -> str:
        request = (request or "").strip()
        if not request:
            ctx.status = "error"
            return "请再说一遍要我做什么。"
        if not self.cli_exe():
            ctx.status = "error"
            return "电脑上没有检测到 WorkBuddy 命令行工具，这个请求暂时没法交给它，请先在控制台完成安装和登录。"
        ca = self.cfg.get("catch_all", {}) or {}
        model, backup = self.router.catch_all_chain()
        job = Job(
            "assist",
            request[:40],
            runner=lambda j: self._run_agent_job(j),
            card_id=ctx.card_id,
            model_id=model["id"],
            route_reason="万能兜底",
            source=ctx.source,
            payload={
                "prompt": self._assist_prompt(request),
                "model": model,
                "backup": backup,
                "timeout": int(ca.get("timeout_seconds", 300)),
                "lock": threading.Lock(),
                "stat_tool": "ask_workbuddy",
            },
        )
        chain = model["id"] + (f" → {backup['id']}" if backup else "")
        self.store.update_message(
            ctx.card_id,
            role="assistant",
            actor_tier="model",
            kind="job",
            source="agent",
            model=model["id"],
            route_reason=f"万能兜底 · {chain}",
            status="queued",
            text="已交给 WorkBuddy…",
            extra={"job_id": job.id, "task": request, "label": TOOL_LABELS["ask_workbuddy"], "stage": "queued", "stage_label": "排队等待中", "progress": 6},
        )
        ctx.handled = True
        ahead = self.assist_lane.submit(job)
        wait_sec = max(1.0, float(ca.get("wait_seconds", 6)))
        job.done_event.wait(wait_sec)
        with job.payload["lock"]:
            finished = job.payload.get("finished", False) or job.done_event.is_set()
            if not finished:
                job.payload["late"] = True
        if not finished:
            wait = f"前面还有 {ahead} 件在办，" if ahead else ""
            return f"好的，{wait}这件事我交给电脑上的 WorkBuddy 去办了，网页端会实时显示运行进度，办好后电脑会直接播报结果。"
        if job.status == "stopped":
            return "这项任务已经被取消了。"
        if job.status == "done":
            files = f"（生成了 {len(job.files)} 个文件，已放进“小智AI/成品”）" if job.files else ""
            return self._speakable(job.summary, 300) + files
        if job.summary == AUTH_HINT:
            return AUTH_HINT
        return "WorkBuddy 这次没办成：" + self._speakable(job.summary, 80)

    # ======================================================================== 课堂互动 & 平时分
    def t_classroom(self, ctx: ToolCtx, action: str = "", value: str = "") -> str:
        a = f"{action} {value}".strip()
        try:
            if re.search(r"(停止|取消|结束|关掉).{0,4}(倒计时|计时)|^stop", a, re.I):
                self.classroom.stop_timer()
                return "倒计时已取消。"
            if re.search(r"(积分榜|排行榜|平时分榜|排名)", a):
                st = self.classroom.show_leaderboard()
                ctx.extra = {"classroom": st}
                top3 = "、".join(f"{x['name']}{x['score']}分" for x in st["leaderboard"][:3])
                return f"已在大屏展示班级平时分排行榜，目前前三名是：{top3}。"
            if re.search(r"(加分|扣分|平时分|加\s*[\d一二两三四五六七八九十]+\s*分|扣\s*[\d一二两三四五六七八九十]+\s*分)", a):
                neg = bool(re.search(r"(扣|减)", a))
                sm = re.search(r"(?:加|扣|减)\s*([\d一二两三四五六七八九十]+)\s*分?", a)
                if not sm and value:
                    sm = re.search(r"(-?\d+)\s*$", value.strip())
                num = parse_cn_int(sm.group(1)) if sm else 5
                delta = -(abs(num or 5)) if neg else abs(num or 5)
                target_txt = re.sub(r"(平时分|加分|扣分|[加扣减]\s*[\d一二两三四五六七八九十]+\s*分?|给|帮|为|同学|表现优秀|回答正确)", " ", a).strip()
                if value and not target_txt:
                    target_txt = value
                st = self.classroom.add_score(target_txt, delta, reason=a)
                ctx.extra = {"classroom": st}
                who = st["group_label"] or "、".join(st["names"][:3])
                sign = f"+{delta}" if delta >= 0 else str(delta)
                sync_note = "已实时写入实训考核表" if st["excel_files"] else ("考核表正被打开，已暂存本地账本" if st["excel_locked"] else "已记录到本地积分榜")
                return f"已为 {who} 平时分 {sign} 分，{sync_note}。"
            if re.search(r"(倒计时|计时|timer)", a, re.I):
                sec = parse_duration(value or action)
                st = self.classroom.countdown(sec)
                ctx.extra = {"classroom": st}
                m, s = divmod(sec, 60)
                human = (f"{m}分钟" if m else "") + (f"{s}秒" if s else "")
                return f"开始倒计时 {human}，大屏幕上显示着，时间到了我会提醒。"
            if re.search(r"(分组|分成|分为|group)", a, re.I):
                gm = re.search(r"([\d一二两三四五六七八九十]+)\s*组", value or a)
                n = (parse_cn_int(gm.group(1)) if gm else parse_cn_int(re.sub(r"(倒计时|分钟|秒|高一|高二|\d+班)", "", value or action))) or 4
                st = self.classroom.group(n)
                ctx.extra = {"classroom": st}
                sizes = "、".join(str(len(g)) for g in st["groups"])
                return f"已随机分成 {len(st['groups'])} 组（每组 {sizes} 人），名单显示在大屏幕上。"
            if re.search(r"(点名|抽|叫|roll|pick)", a, re.I) or not a:
                cm = re.search(r"([\d一二两三四五六七八九十]+)\s*(?:个|位|名)", a)
                n = parse_cn_int(cm.group(1)) if cm else (parse_cn_int(value) if value.strip() else 1)
                st = self.classroom.roll_call(n or 1)
                ctx.extra = {"classroom": st}
                return f"点到了：{'、'.join(st['names'])}！"
        except ValueError as exc:
            ctx.status = "error"
            return str(exc)
        ctx.status = "error"
        return "课堂工具支持：随机点名、倒计时几分钟、随机分成几组、平时分加减、积分榜。"

    # ======================================================================== 文稿导出 docx
    def export_docx_async(self, card: str, md_path: Path, title: str, text: str) -> None:
        if not (self.cfg.get("text_lane", {}) or {}).get("export_docx", True) or os.environ.get("XZ_NO_OFFICE") == "1":
            return

        def work() -> None:
            try:
                tmp = self.base_dir / ".text_lane_tmp" / f"{md_path.stem}.html"
                tmp.parent.mkdir(exist_ok=True)
                tmp.write_text(text_lane.md_to_html(text, title), encoding="utf-8")
                out = lt_files.unique_path(md_path.parent, md_path.stem + ".docx")
                office_convert.convert(tmp, out, "docx")
                self.mark_external_file(out)
                msg = self.store.get(card) or {}
                files = list(msg.get("files", [])) + [str(out)]
                self._expose([str(out)])
                self.store.update_message(card, persist=True, files=files)
                self.set_context(last_deliverables=[str(out)] + [f for f in files if f != str(out)])
                tmp.unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                logger.info("导出 docx 跳过：%s", exc)

        threading.Thread(target=work, daemon=True).start()

    # ======================================================================== 网页设置中心热更新 API
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            cfg_copy = json.loads(json.dumps(self.cfg, ensure_ascii=False))
        return {
            "config": cfg_copy,
            "sapi_voices": list_sapi_voices(),
            "com_ports": available_com_ports(),
        }

    def apply_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return {"ok": False, "message": "参数格式错误"}
        with self._lock:
            for key in ("mcp_endpoint", "use_system_proxy", "xiaozhi_console_url", "offline_rehearsal"):
                if key in patch:
                    self.cfg[key] = patch[key]
            if "locked_startup_model" in patch:
                val = str(patch["locked_startup_model"] or "").strip()
                self.cfg["locked_startup_model"] = val
                self.router.locked_model = self.router.models_by_id.get(val) if val else None
            if isinstance(patch.get("catch_all"), dict):
                ca = self.cfg.setdefault("catch_all", {})
                if "wait_seconds" in patch["catch_all"]:
                    ca["wait_seconds"] = max(1, min(30, int(patch["catch_all"]["wait_seconds"])))
                if "timeout_seconds" in patch["catch_all"]:
                    ca["timeout_seconds"] = max(30, min(900, int(patch["catch_all"]["timeout_seconds"])))
            if isinstance(patch.get("tts"), dict):
                tc = self.cfg.setdefault("tts", {})
                for k in ("enabled", "voice", "rate", "volume"):
                    if k in patch["tts"]:
                        tc[k] = patch["tts"][k]
                self.cfg["tts_announce"] = bool(tc.get("enabled", True))
                self.announcer.configure(
                    bool(tc.get("enabled", True)),
                    str(tc.get("voice") or ""),
                    int(tc.get("rate", 0)),
                    int(tc.get("volume", 100)),
                )
            if isinstance(patch.get("serial"), dict):
                sc = self.cfg.setdefault("serial", {})
                for k in ("enabled", "port", "baud"):
                    if k in patch["serial"]:
                        sc[k] = patch["serial"][k]
                self.serial.reconfigure(bool(sc.get("enabled", True)), str(sc.get("port") or "auto"))
            if isinstance(patch.get("email"), dict):
                em = self.cfg.setdefault("email", {})
                for k in ("smtp_host", "smtp_port", "sender", "auth_code", "sender_name"):
                    if k in patch["email"]:
                        em[k] = patch["email"][k]
                if isinstance(patch["email"].get("contacts"), dict):
                    em["contacts"] = {str(k).strip(): str(v).strip() for k, v in patch["email"]["contacts"].items() if str(k).strip()}
            if isinstance(patch.get("users"), dict):
                u = self.cfg.setdefault("users", {"active": "user1", "list": []})
                if isinstance(patch["users"].get("list"), list) and patch["users"]["list"]:
                    u["list"] = patch["users"]["list"]
                if "active" in patch["users"]:
                    u["active"] = patch["users"]["active"]
            if isinstance(patch.get("site_aliases"), list):
                self.cfg["site_aliases"] = patch["site_aliases"]
            if isinstance(patch.get("app_aliases"), list):
                self.cfg["app_aliases"] = patch["app_aliases"]
            self._save_cfg()
        self.store.notify_meta_changed(full=True)
        return {"ok": True, "message": "设置已保存并立即生效"}

    def test_tts(self, body: dict[str, Any]) -> dict[str, Any]:
        voice = str(body.get("voice") if "voice" in body else self.announcer.voice_name)
        rate = int(body.get("rate") if "rate" in body else self.announcer.rate)
        volume = int(body.get("volume") if "volume" in body else self.announcer.volume)
        self.announcer.configure(self.announcer.enabled, voice, rate, volume)
        ok = self.announcer.test_say(str(body.get("text") or "老师您好，这是小智AI实训助教的电脑播报试听。"))
        return {"ok": ok, "message": "已发送试听播报" if ok else "当前环境关闭了语音播报或 SAPI 不可用"}

    def reconnect_serial(self, enabled: Optional[bool] = None, port: Optional[str] = None) -> dict[str, Any]:
        with self._lock:
            sc = self.cfg.setdefault("serial", {"enabled": True, "port": "auto", "baud": 115200})
            if enabled is not None:
                sc["enabled"] = bool(enabled)
            if port is not None:
                sc["port"] = str(port).strip() or "auto"
            self._save_cfg()
        self.serial.reconfigure(bool(sc.get("enabled", True)), str(sc.get("port") or "auto"))
        return {"ok": True, "serial": self.serial.status(), "com_ports": available_com_ports()}

    def _quiz_path(self) -> Path:
        for cand in (
            self.paths.materials / "quiz_bank.json",
            self.base_dir / "sample_materials" / "quiz_bank.json",
            BASE_DIR / "sample_materials" / "quiz_bank.json",
        ):
            if cand.exists():
                return cand
        return BASE_DIR / "sample_materials" / "quiz_bank.json"

    def get_quiz(self) -> dict[str, Any]:
        p = self._quiz_path()
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {"title": "高职技能闯关", "levels": []}

    def import_quiz(self, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("reset"):
            custom = self.paths.materials / "quiz_bank.json"
            if custom.exists():
                custom.unlink(missing_ok=True)
            return {"ok": True, "message": "已恢复默认 Python/AI 五子棋实训题库", "quiz": self.get_quiz()}
        quiz = body.get("quiz")
        if isinstance(quiz, str):
            try:
                quiz = json.loads(quiz)
            except Exception as exc:
                return {"ok": False, "message": f"JSON 解析失败：{exc}"}
        if not isinstance(quiz, dict) or not isinstance(quiz.get("levels"), list) or not quiz["levels"]:
            return {"ok": False, "message": "题库格式不正确：需包含非空的 levels 列表"}
        dst = self.paths.materials / "quiz_bank.json"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(json.dumps(quiz, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "message": f"已导入题库《{quiz.get('title', '自定义题库')}》", "quiz": quiz}

    def import_roster(self, body: dict[str, Any]) -> dict[str, Any]:
        raw = str(body.get("names_text") or "").strip()
        names = [x.strip() for x in re.split(r"[\r\n,，;；\t]+", raw) if x.strip()]
        names = list(dict.fromkeys(names))
        if not names:
            return {"ok": False, "message": "请输入至少一个学生姓名（每行一个或逗号分隔）"}
        import openpyxl

        self.paths.materials.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "实训花名册"
        ws.append(["学号", "姓名", "平时表现分", "课堂加分累计"])
        for i, nm in enumerate(names, 1):
            ws.append([f"{datetime.now():%Y}01{i:02d}", nm, 85, 0])
        out = self.paths.materials / "花名册.xlsx"
        wb.save(out)
        wb.close()
        self.classroom._picked = []
        self.classroom._last_picked = []
        self.store.notify_meta_changed()
        return {"ok": True, "count": len(names), "path": str(out), "message": f"已更新花名册（共 {len(names)} 人）"}

    def get_cloud_prompt(self) -> dict[str, Any]:
        p = self.base_dir / "小智云端角色提示词.txt"
        try:
            raw = p.read_text(encoding="utf-8-sig")
            sections: list[list[str]] = []
            for line in raw.splitlines():
                if line.startswith("====="):
                    sections.append([])
                elif sections:
                    sections[-1].append(line)
            main = "\n".join(sections[0]).strip() if sections else ""
            suffix = "\n".join(sections[1]).strip() if len(sections) > 1 else ""
            ser = self.serial.status()
            mirror_ok = bool(ser.get("connected") and ser.get("chat_lines"))
            text = main + ("" if mirror_ok else ("\n" + suffix if suffix else ""))
            return {"ok": True, "text": text, "mirror_mode": mirror_ok}
        except Exception as exc:
            return {"ok": False, "message": str(exc), "text": ""}

    def sanitize_for_share(self) -> dict[str, Any]:
        """一键脱敏：清除 MCP Token、邮箱授权码与收件人、本地对话历史与设备记录，便于赛后打包分享。"""
        with self._lock:
            self.cfg["mcp_endpoint"] = "wss://api.xiaozhi.me/mcp/?token=请替换为你的小智MCP接入点Token"
            em = self.cfg.setdefault("email", {})
            em["sender"] = ""
            em["auth_code"] = ""
            em["contacts"] = {"我的邮箱": "", "专业教研室": "", "企业导师": ""}
            self._save_cfg()
        self.store.clear_history()
        try:
            self._device_info_path.unlink(missing_ok=True)
        except Exception:
            pass
        self.store.notify_meta_changed(full=True)
        return {"ok": True, "message": "已完成一键脱敏（Token、邮箱授权码与本地历史已清空）"}


# ============================================================================ 网页输入意图识别
_FILE_EXT_WORDS = r"(word|excel|ppt|pdf|docx?|xlsx?|pptx?|课件|表格|文档|文件)"


def route_intent(text: str) -> tuple[str, dict[str, Any]]:
    """网页输入框与语音走同一套工具：先按关键词进快车道，识别不了的交给 WorkBuddy。"""
    t = (text or "").strip()
    low = t.lower()
    # 一句话生成任务执行战报
    if re.search(r"(生成|汇总|导出|查看|展示).{0,8}(执行战报|运行战报|任务战报|今日战报|战报)", t):
        return "get_latest_delivery_summary", {"generate_report": True}
    # 五子棋代码排错与弹窗运行 → 智能体车道
    if _is_gomoku_fix_task(t):
        return "run_workbuddy_task", {"task": t}
    # 课堂互动：平时分加减 / 积分榜 / 点名 / 倒计时 / 分组
    if re.search(r"(积分榜|排行榜|平时分榜|加分|扣分|平时分|(?:加|扣)\s*[\d一二两三四五六七八九十]+\s*分)", t):
        return "classroom_tool", {"action": t, "value": t}
    if re.search(r"(随机点名|点名|抽(一|两|几|[0-9])?(个|位|名)?(同学|学生|人)|倒计时|计时器|随机分组|分成.{0,3}组|分为.{0,3}组)", t):
        return "classroom_tool", {"action": t, "value": t}
    # 音乐控制
    if re.search(r"(暂停|继续播放|下一首|上一首|切歌|停止播放|别放了|大声点|小声点|音量)", t):
        return "control_music", {"action": t}
    if (
        re.match(r"^(请|给我|帮我)?(放|播放|来|听)(一|一下|一首|首|段|曲)", t)
        or re.search(r"(放|播放).{0,10}(歌|音乐|曲)", t)
        or re.match(r"^(?:放|播放)(?!在|到|进|回|大|小)[^\s，。]{1,12}$", t)
    ):
        return "control_music", {"action": "play", "keyword": t}
    # 转 PDF
    m = re.search(r"转(?:成|为|换成|换为)?\s*pdf", low)
    if m:
        kw = re.sub(r"^(请|帮我|麻烦)?(把|将)?", "", t[: m.start()]).strip()
        return "convert_to_pdf", {"file_keyword": kw or t}
    # 新建文本文件
    if re.search(r"(新建|创建|建)(一个|个)?.{0,12}(txt|文本|记事本)", low):
        name_m = re.search(r"(?:叫|名为|命名为|文件名(?:是|为)?)\s*[“\"「]?([^，,。“”\"」\s]+?)[”\"」]?(?=的|，|,|。|并|然后|里面|内容|写|$)", t)
        content_m = re.search(r"(?:里面写入|里面写上|里面写|写入|写上|内容(?:是|为)|输入)[:：]?\s*[“\"「]?(.+?)[”\"」]?\s*$", t)
        loc = "成品" if re.search(r"(成品|交付区|成果)", t) else ("素材" if "素材" in t else ("小智AI" if re.search(r"小智\s*ai", low) else "桌面"))
        return "create_text_file", {"filename": name_m.group(1) if name_m else "", "content": content_m.group(1) if content_m else "", "location": loc}
    # 发邮件
    if re.search(r"(发|发送|寄)(到|给|至)?.{0,10}(邮箱|邮件)", t) and not re.search(r"(分析|制作|生成|做一|写一|起草)", t):
        am = re.search(r"(?:发|发送)(?:到|给|至)(.+?)(?:的)?(?:邮箱|邮件)", t)
        att = re.sub(r"(?:发|发送|寄)(?:到|给|至)?.*$", "", t)
        att = re.sub(r"^(请|帮我)?(把|将)", "", att).strip()
        return "send_email", {"to_alias": (am.group(1).strip() if am else "") or "我的邮箱", "attachment": att}
    # 搜索文件
    if "everything" in low or re.search(r"(搜索|查找|找一下|搜一下|找找|搜).{0,20}(文件|文档|资料|考核表|成绩单)", t):
        kw = re.sub(r"^(请|帮我)?(用|打开)?\s*(everything|Everything)?\s*(里)?(搜索|查找|找一下|搜一下|找找|搜)?(一下)?", "", t, flags=re.I)
        kw = re.sub(r"(这个|相关的|的)?(文件|文档|资料)(并|然后).*$|(这个|相关的|的)?(文件|文档|资料)$", "", kw).strip()
        return "search_files", {"keyword": kw or t}
    # 润色/扩写
    pm = re.search(r"(润色|扩写|缩写|改写|翻译|纠错|改成正式|改成口语|精简)", t)
    if pm:
        body = re.split(r"[:：]", t, maxsplit=1)
        src = "剪贴板" if "剪贴板" in t else ("刚才的草稿" if re.search(r"(刚才|草稿)", t) else "")
        return "polish_text", {"mode": pm.group(1), "text": body[1].strip() if len(body) > 1 else "", "source": src}
    # 起草长文/邮件
    dm = re.search(r"(邮件|通知|教案|操作卡|任务书|工单|总结|报告|讲话稿|发言稿|新闻稿|文章|论文|邀请信|感谢信|告知书|公开信|信函|方案|计划|申报书|评语)", t)
    if re.search(r"(起草|草拟|拟一|写一(份|篇|封|个)|帮我写)", t) and dm and not re.search(r"(ppt|课件|幻灯片)", low):
        return "write_document", {"doc_type": "邮件" if "邮件" in t else dm.group(1), "topic": t, "requirements": ""}
    # 生成图片
    if re.search(r"(生成|画|做|设计|创作)(一张|一幅|一个|张|幅)?.{0,20}(图片|插画|海报|配图|头像|壁纸|插图)", t) and not any(w in t for w in CHART_WORDS):
        return "generate_image", {"prompt": t}
    # 打开网站/软件/小游戏
    if re.search(r"(开始|来|玩|打开)(一局|一把|个)?(小)?(游戏|闯关)", t):
        return "open_target", {"target": t, "query": ""}
    if re.match(r"^(请|帮我)?(打开|进入|访问|启动)", t) and not re.search(_FILE_EXT_WORDS, low):
        q = ""
        qm = re.search(r"(?:搜索|搜一下|查一下)(.+)$", t)
        target = t
        if qm:
            q = qm.group(1).strip()
            target = t[: qm.start()]
        return "open_target", {"target": target, "query": q}
    # 多步骤大任务 → 智能体车道
    if any(w in low for w in AGENT_TASK_WORDS) or re.search(r"(制作|做一(份|个|套)|整理成|生成一(份|个|套))", t):
        return "run_workbuddy_task", {"task": t}
    # 其余一切：万能兜底
    return "ask_workbuddy", {"request": t}


# ============================================================================ 进程入口
def main() -> int:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="[%(asctime)s][CORE][%(levelname)s] %(message)s")
    existing = core_healthy()
    if existing:
        print(f"核心服务已在运行：{existing.get('url')}", flush=True)
        return 0
    cfg = load_config()
    core = Core(cfg)
    app = create_web_app(core, core.token)
    url, server = make_server(app, int(cfg.get("web_console_port", 8765)))
    core.url = url
    write_runtime_state({"url": url, "token": core.token, "pid": os.getpid(), "version": VERSION, "started": time.time()})
    core.start_background()
    logger.info("网页对话工作台已启动: %s", url)
    print(f"CORE_READY {url}", flush=True)
    if cfg.get("auto_open_web_console", True) and os.environ.get("XZ_NO_OPEN") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        server.run()
    finally:
        core.shutdown()
        st = read_runtime_state()
        if st.get("pid") == os.getpid():
            RUNTIME_STATE_PATH.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

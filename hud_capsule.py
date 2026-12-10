import ctypes
import gc
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

_py_dir = Path(sys.executable).resolve().parent
if (_py_dir / "tcl" / "tcl8.6").exists():
    os.environ.setdefault("TCL_LIBRARY", str(_py_dir / "tcl" / "tcl8.6"))
    os.environ.setdefault("TK_LIBRARY", str(_py_dir / "tcl" / "tk8.6"))

import tkinter as tk

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass


STATE_COLORS = {
    "idle": ("#10b981", "🟢"),
    "switch": ("#a855f7", "🧠"),
    "running": ("#3b82f6", "⚙️"),
    "done": ("#22c55e", "✅"),
    "error": ("#ef4444", "⚠️"),
}


def _truncate_text(text: str, limit: int = 36) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1] + "…"


class HUDCapsule:
    """屏幕右上角无边框半透明悬浮状态胶囊。"""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple] = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._on_emergency: Optional[Callable[[], None]] = None
        self._on_open_web: Optional[Callable[[], None]] = None
        self._state = "idle"
        self._base_title = "小智 × WorkBuddy 待命中"
        self._detail = "默认路由：按任务加权智能匹配"
        self._run_started_at: Optional[float] = None
        self._root: Optional[tk.Tk] = None

    def start(
        self,
        on_emergency_callback: Optional[Callable[[], None]] = None,
        on_open_web_callback: Optional[Callable[[], None]] = None,
    ) -> None:
        """在后台守护线程中启动悬浮窗主循环。"""
        if self._thread and self._thread.is_alive():
            return
        self._on_emergency = on_emergency_callback
        self._on_open_web = on_open_web_callback
        self._thread = threading.Thread(target=self._run_ui, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def update_state(self, state: str, title: str, detail: str) -> None:
        """线程安全地刷新状态胶囊内容。"""
        self._queue.put(("update", state, title, detail))

    def close(self) -> None:
        """关闭状态胶囊。"""
        self._queue.put(("close",))

    def _trigger_emergency(self, _event=None) -> None:
        if self._on_emergency is None:
            return
        threading.Thread(target=self._on_emergency, daemon=True).start()

    def _trigger_open_web(self, _event=None) -> None:
        if self._on_open_web is None:
            return
        threading.Thread(target=self._on_open_web, daemon=True).start()

    def _run_ui(self) -> None:
        root = tk.Tk()
        self._root = root
        root.title("Xiaozhi WorkBuddy HUD")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.93)
        root.configure(bg="#0f172a")

        width, height = 456, 84
        screen_w = root.winfo_screenwidth()
        x = max(0, screen_w - width - 24)
        y = 24
        root.geometry(f"{width}x{height}+{x}+{y}")

        accent_bar = tk.Frame(root, bg=STATE_COLORS["idle"][0], width=5)
        accent_bar.pack(side="left", fill="y")

        body = tk.Frame(root, bg="#0f172a", padx=12, pady=8)
        body.pack(side="left", fill="both", expand=True)

        header = tk.Frame(body, bg="#0f172a")
        header.pack(fill="x")

        title_lbl = tk.Label(
            header,
            text=f"{STATE_COLORS['idle'][1]} {self._base_title}",
            fg="#f8fafc",
            bg="#0f172a",
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        )
        title_lbl.pack(side="left", fill="x", expand=True)

        btn_emergency = tk.Label(
            header,
            text="断网兜底",
            fg="#cbd5e1",
            bg="#1e293b",
            font=("Microsoft YaHei UI", 8),
            padx=7,
            pady=2,
            cursor="hand2",
        )
        btn_emergency.pack(side="right", padx=(5, 0))
        btn_emergency.bind("<Button-1>", self._trigger_emergency)

        btn_web = tk.Label(
            header,
            text="对话台",
            fg="#ffffff",
            bg="#1d4ed8",
            font=("Microsoft YaHei UI", 8),
            padx=7,
            pady=2,
            cursor="hand2",
        )
        btn_web.pack(side="right", padx=(5, 0))
        btn_web.bind("<Button-1>", self._trigger_open_web)

        detail_lbl = tk.Label(
            body,
            text=self._detail,
            fg="#94a3b8",
            bg="#0f172a",
            font=("Microsoft YaHei UI", 9),
            anchor="w",
        )
        detail_lbl.pack(fill="x", pady=(6, 0))

        drag_pos = {"x": 0, "y": 0}

        def start_drag(event):
            drag_pos["x"] = event.x
            drag_pos["y"] = event.y

        def do_drag(event):
            nx = root.winfo_x() + (event.x - drag_pos["x"])
            ny = root.winfo_y() + (event.y - drag_pos["y"])
            root.geometry(f"+{nx}+{ny}")

        for widget in (root, body, header, title_lbl, detail_lbl):
            widget.bind("<ButtonPress-1>", start_drag)
            widget.bind("<B1-Motion>", do_drag)

        root.bind("<Control-Alt-F9>", self._trigger_emergency)

        def poll() -> None:
            should_close = False
            while not self._queue.empty():
                item = self._queue.get_nowait()
                if item[0] == "close":
                    should_close = True
                    break
                if item[0] == "update":
                    _, new_state, new_title, new_detail = item
                    self._state = new_state if new_state in STATE_COLORS else "idle"
                    self._base_title = new_title
                    self._detail = _truncate_text(new_detail)
                    if self._state == "running":
                        self._run_started_at = time.time()
                    else:
                        self._run_started_at = None

            if should_close:
                root.quit()
                return

            color, icon = STATE_COLORS.get(self._state, STATE_COLORS["idle"])
            accent_bar.configure(bg=color)
            if self._state == "running" and self._run_started_at is not None:
                elapsed = int(time.time() - self._run_started_at)
                title_lbl.configure(text=f"{icon} {self._base_title} ({elapsed}s)")
            else:
                title_lbl.configure(text=f"{icon} {self._base_title}")
            detail_lbl.configure(text=self._detail)
            root.after(180, poll)

        self._ready.set()
        root.after(100, poll)
        try:
            root.mainloop()
        finally:
            self._root = None
            try:
                root.destroy()
            except Exception:
                pass
            del root, accent_bar, body, header, title_lbl, btn_emergency, detail_lbl
            gc.collect()


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "--demo"
    hud = HUDCapsule()

    def demo_emergency():
        if mode != "--test-exit":
            png_path = Path(__file__).resolve().parent / "fallback_cache" / "24级软件1班Python实训学情诊断图.png"
            if png_path.exists():
                try:
                    os.startfile(str(png_path))
                except Exception:
                    pass
        hud.update_state("done", "断网兜底已触发", "已从备用缓存弹出学情诊断图表")

    hud.start(on_emergency_callback=demo_emergency)

    if mode == "--test-exit":
        steps = [
            ("idle", "小智 × WorkBuddy 待命中", "默认路由：按任务加权智能匹配"),
            ("switch", "模型已切换：GLM-5.3-Flash", "智谱极速模型已锁定"),
            ("running", "[DeepSeek-V4.1-Flash] 正在执行", "Python 实训考核数据分析与图表生成"),
            ("done", "已完成！成果已交付至桌面", "24级软件1班Python实训学情诊断图.png 已弹出"),
        ]
        for st, title, detail in steps:
            hud.update_state(st, title, detail)
            time.sleep(0.3)
        hud.close()
        if hud._thread:
            hud._thread.join(timeout=2.0)
        return 0

    hud.update_state("idle", "小智 × WorkBuddy 待命中", "按住拖拽可移动，点击右上角[断网兜底]测试兜底")
    time.sleep(2.5)
    hud.update_state("switch", "模型已切换：GLM-5.3-Flash", "智谱高速模型已就绪")
    time.sleep(2.5)
    hud.update_state("running", "[DeepSeek-V4.1-Flash] 正在执行", "Python 实训考核数据分析与可视化图表生成...")
    time.sleep(3.5)
    hud.update_state("done", "已完成！成果已存入 小智AI/成品", "请查看桌面弹窗（或点击[断网兜底]测试）")
    try:
        while hud._thread and hud._thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        hud.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

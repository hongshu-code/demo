"""小智 ESP32-S3-BOX × WorkBuddy 竞赛控制台 V5.0

优先使用本机 Edge/Chrome `--app` 模式渲染高分屏现代 4 步向导窗口（无浏览器则自动兜底 Per-Monitor V2 高 DPI Tkinter）；
支持 CodeBuddy 扫码登录校验通过后自动关闭弹出的命令行欢迎窗口。
"""
import asyncio
import ctypes
import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import deque
from pathlib import Path
from typing import Any, Optional

_py_dir = Path(sys.executable).resolve().parent
if (_py_dir / "tcl" / "tcl8.6").exists():
    os.environ.setdefault("TCL_LIBRARY", str(_py_dir / "tcl" / "tcl8.6"))
    os.environ.setdefault("TK_LIBRARY", str(_py_dir / "tcl" / "tk8.6"))

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # Per-Monitor V2 高分屏适配
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PROMPT_FILE = BASE_DIR / "小智云端角色提示词.txt"
CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
CREATE_NEW_CONSOLE = 0x00000010 if sys.platform == "win32" else 0

from xz_common import Paths, core_healthy, load_config, read_runtime_state, save_config  # noqa: E402


def load_cloud_prompt() -> tuple[str, str]:
    raw = PROMPT_FILE.read_text(encoding="utf-8-sig")
    sections: list[list[str]] = []
    for line in raw.splitlines():
        if line.startswith("====="):
            sections.append([])
        elif sections:
            sections[-1].append(line)
    main = "\n".join(sections[0]).strip() if sections else ""
    if not main:
        raise OSError("提示词文件里没有找到“=====【主提示词】”这一节")
    suffix = "\n".join(sections[1]).strip() if len(sections) > 1 else ""
    return main, ("\n" + suffix if suffix else "")


def find_app_browser() -> Optional[str]:
    """查找支持 --app 独立窗口模式的 Edge / Chrome。"""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    lad = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(lad) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(lad) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    for name in ("msedge.exe", "msedge", "chrome.exe", "chrome"):
        w = shutil.which(name)
        if w:
            return w
    return None


def _kill_tree(proc: Optional[subprocess.Popen]) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=6,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


class LauncherBackend:
    """启动器核心控制：环境核验、CodeBuddy 扫码与自动关窗、配置保存、服务启停与日志采集。"""

    def __init__(self) -> None:
        self.cfg: dict[str, Any] = load_config()
        self.logs: "deque[str]" = deque(maxlen=400)
        self.log_lock = threading.Lock()
        self.service_proc: Optional[subprocess.Popen] = None
        self.core_proc: Optional[subprocess.Popen] = None
        self.core_adopted = False
        self.login_proc: Optional[subprocess.Popen] = None
        self.login_verified = False
        self.login_probing = False
        self.login_auto_closed = False
        self.last_health: Optional[dict[str, Any]] = None
        self._stop_flag = threading.Event()
        self._prepare_materials_once()
        if self._login_dir_exists():
            threading.Thread(target=self.test_cli_connectivity, daemon=True).start()

    def append_log(self, line: str) -> None:
        clean = (line or "").rstrip("\r\n")
        if not clean:
            return
        with self.log_lock:
            self.logs.append(clean)

    def find_cli(self) -> Optional[str]:
        custom = (self.cfg.get("custom_cli_path") or "").strip()
        if custom and Path(custom).exists():
            return custom
        for bundled in (BASE_DIR / "bin" / "codebuddy.exe", BASE_DIR / "bin" / "workbuddy.exe"):
            if bundled.exists():
                return str(bundled)
        for name in self.cfg.get("workbuddy_cli_candidates", ["codebuddy", "workbuddy"]):
            found = shutil.which(name)
            if found:
                return found
        return None

    def _login_dir_exists(self) -> bool:
        home = Path.home()
        for d in (home / ".codebuddy", home / ".workbuddy"):
            if d.exists() and any(d.iterdir()):
                return True
        return False

    def _materials_ready(self) -> bool:
        p = Paths(self.cfg)
        return (p.materials / "24级软件1班Python实训考核表.xlsx").exists() and (p.materials / "五子棋实训操作手册.docx").exists()

    def _prepare_materials_once(self) -> None:
        if not self._materials_ready():
            threading.Thread(target=self.regen_materials, daemon=True).start()

    def regen_materials(self) -> dict[str, Any]:
        try:
            import generate_sample_data

            generate_sample_data.main()
            self.append_log("[素材] 已在桌面“小智AI/素材”生成高职 Python/五子棋实训素材与诊断图表")
            return {"ok": True}
        except Exception as exc:
            self.append_log(f"[素材异常] {exc}")
            return {"ok": False, "message": str(exc)}

    def _cli_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["CODEBUDDY_SKIP_GIT_BASH_CHECK"] = "1"
        if not self.cfg.get("use_system_proxy", False):
            for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                env.pop(k, None)
            env["NO_PROXY"] = "*"
        return env

    def _probe_cli_once(self, timeout: int = 20) -> tuple[bool, str]:
        cli_exe = self.find_cli()
        if not cli_exe:
            return False, "未检测到 codebuddy.exe"
        try:
            proc = subprocess.run(
                [cli_exe, "--dangerously-skip-permissions", "-p", "只回复OK", "--tools", "", "--no-session-persistence"],
                cwd=str(BASE_DIR),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=self._cli_env(),
                creationflags=CREATE_NO_WINDOW,
            )
            out = (proc.stdout or proc.stderr or "").strip()
            if proc.returncode == 0 and out and "Authentication required" not in out:
                return True, out[:60]
            return False, out[:120] or f"返回码 {proc.returncode}"
        except Exception as exc:
            return False, str(exc)

    def test_cli_connectivity(self) -> dict[str, Any]:
        self.login_probing = True
        try:
            ok, msg = self._probe_cli_once(timeout=25)
            self.login_verified = ok
            if ok:
                self.append_log(f"[连通测试通过] {msg}")
                return {"ok": True, "message": f"🟢 AI 连通测试通过：{msg}"}
            self.append_log(f"[连通测试未通过] {msg}")
            return {"ok": False, "message": f"⚠️ 尚未完成登录或网络异常：{msg}"}
        finally:
            self.login_probing = False

    def launch_login_wizard(self) -> dict[str, Any]:
        cli_exe = self.find_cli()
        if not cli_exe:
            return {"ok": False, "message": "未找到 bin\\codebuddy.exe"}
        if self.login_proc is not None and self.login_proc.poll() is None:
            _kill_tree(self.login_proc)
        login_bat = BASE_DIR / "_login_wizard_tmp.bat"
        bat_text = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "echo ============================================================\r\n"
            "echo   CodeBuddy 扫码登录向导（登录成功后本窗口会自动关闭）\r\n"
            "echo   1. 若出现站点菜单，按【回车】选第1项 Chinese Site\r\n"
            "echo   2. 在浏览器用微信/腾讯云扫码确认\r\n"
            "echo ============================================================\r\n"
            "echo.\r\n"
            f'"{cli_exe}"\r\n'
        )
        login_bat.write_bytes(bat_text.encode("utf-8"))
        proc = subprocess.Popen(
            ["cmd.exe", "/c", str(login_bat)],
            cwd=str(BASE_DIR),
            creationflags=CREATE_NEW_CONSOLE,
        )
        self.login_proc = proc
        self.login_auto_closed = False

        def monitor() -> None:
            t_start = time.time()
            time.sleep(4.0)
            while not self._stop_flag.is_set() and proc.poll() is None and time.time() - t_start < 300:
                if self._login_dir_exists():
                    ok, _msg = self._probe_cli_once(timeout=18)
                    if ok:
                        self.login_verified = True
                        self.login_auto_closed = True
                        _kill_tree(proc)
                        self.append_log("[CodeBuddy 登录] 已验证登录成功并自动关闭命令行欢迎窗口")
                        try:
                            login_bat.unlink(missing_ok=True)
                        except Exception:
                            pass
                        return
                time.sleep(3.0)

        threading.Thread(target=monitor, daemon=True).start()
        return {"ok": True}

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        self.cfg["mcp_endpoint"] = str(data.get("mcp_endpoint") or "").strip()
        self.cfg["offline_rehearsal"] = bool(data.get("offline_rehearsal", False))
        self.cfg["locked_startup_model"] = str(data.get("locked_startup_model") or "").strip()
        if isinstance(data.get("email"), dict):
            em = self.cfg.setdefault("email", {})
            for k in ("smtp_host", "smtp_port", "sender", "auth_code"):
                if k in data["email"]:
                    em[k] = data["email"][k]
            if isinstance(data["email"].get("contacts"), dict):
                contacts = dict(em.get("contacts") or {})
                for k, v in data["email"]["contacts"].items():
                    if k:
                        contacts[k] = v
                em["contacts"] = contacts
        save_config(self.cfg)
        return {"ok": True}

    def copy_cloud_prompt(self) -> dict[str, Any]:
        try:
            main, sync_rule = load_cloud_prompt()
        except OSError as exc:
            return {"ok": False, "message": str(exc)}
        ser = (self.last_health or {}).get("serial") or {}
        mirror_ok = bool(ser.get("connected") and ser.get("chat_lines"))
        return {"ok": True, "text": main + ("" if mirror_ok else sync_rule), "mirror_mode": mirror_ok}

    def start_service(self) -> dict[str, Any]:
        self.cfg = load_config()
        offline = bool(self.cfg.get("offline_rehearsal", False))
        ep = (self.cfg.get("mcp_endpoint") or "").strip()
        if not offline and (not ep or "请替换为" in ep):
            return {"ok": False, "message": "请先在第 ③ 步填写有效的小智 MCP 接入点，或勾选“离线排练模式”"}
        if self.core_proc is not None and self.core_proc.poll() is None:
            return {"ok": True}

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        def popen(args: list[str]) -> subprocess.Popen:
            return subprocess.Popen(
                args,
                cwd=str(BASE_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
                creationflags=CREATE_NO_WINDOW,
            )

        def pump(proc: subprocess.Popen, name: str, on_exit=None) -> None:
            def run() -> None:
                assert proc.stdout is not None
                for line in proc.stdout:
                    self.append_log(line)
                rc = proc.wait()
                self.append_log(f"========== {name} 已退出 (code={rc}) ==========")
                if on_exit:
                    on_exit()

            threading.Thread(target=run, daemon=True).start()

        self.append_log("========== 正在启动小智竞赛语音服务（V5.0） ==========")

        def boot() -> None:
            if core_healthy() is None:
                self.core_proc = popen([sys.executable, str(BASE_DIR / "core_service.py")])
                pump(self.core_proc, "核心服务")
                for _ in range(40):
                    if core_healthy() is not None:
                        break
                    time.sleep(0.5)
            else:
                self.append_log("[启动] 检测到核心服务已在运行，直接复用。")
                self.core_adopted = True
            if not offline:
                proc = popen([sys.executable, str(BASE_DIR / "mcp_pipe.py"), str(BASE_DIR / "mcp_bridge.py")])
                self.service_proc = proc
                pump(proc, "语音管道", lambda: self.stop_service() if self.service_proc is proc else None)
            else:
                self.append_log("[排练模式] 已启动本地工作台，跳过小智云端连接。")

        threading.Thread(target=boot, daemon=True).start()
        return {"ok": True}

    def stop_service(self) -> dict[str, Any]:
        pipe, core = self.service_proc, self.core_proc
        self.service_proc = None
        self.core_proc = None
        _kill_tree(pipe)
        _kill_tree(core)
        adopted, self.core_adopted = self.core_adopted, False
        if core is None and adopted:
            st = read_runtime_state()
            pid = st.get("pid")
            if pid and core_healthy() is not None:
                try:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=6, creationflags=CREATE_NO_WINDOW)
                except Exception:
                    pass
        return {"ok": True}

    def open_web(self) -> dict[str, Any]:
        url = read_runtime_state().get("url") if core_healthy() else None
        if not url:
            url = f"http://127.0.0.1:{int(self.cfg.get('web_console_port', 8765))}"
        webbrowser.open(url)
        return {"ok": True, "url": url}

    def open_dir(self, kind: str) -> dict[str, Any]:
        p = Paths(self.cfg)
        target = p.materials if kind == "materials" else p.root
        target.mkdir(parents=True, exist_ok=True)
        os.startfile(str(target))
        return {"ok": True}

    def state_snapshot(self) -> dict[str, Any]:
        self.last_health = core_healthy(timeout=0.8)
        ep = (self.cfg.get("mcp_endpoint") or "").strip()
        config_ready = bool(self.cfg.get("offline_rehearsal")) or (bool(ep) and "请替换为" not in ep and ep.startswith("ws"))
        running = (
            (self.service_proc is not None and self.service_proc.poll() is None)
            or (self.core_proc is not None and self.core_proc.poll() is None)
        )
        with self.log_lock:
            logs = list(self.logs)
        return {
            "ok": True,
            "python_ver": f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
            "cli_path": self.find_cli(),
            "materials_dir": str(Paths(self.cfg).materials),
            "materials_ready": self._materials_ready(),
            "login_dir_exists": self._login_dir_exists(),
            "login_verified": self.login_verified,
            "login_probing": self.login_probing,
            "login_auto_closed": self.login_auto_closed,
            "config_ready": config_ready,
            "config": self.cfg,
            "service_running": running,
            "health": self.last_health,
            "logs": logs,
        }

    def cleanup(self) -> None:
        self._stop_flag.set()
        self.stop_service()
        _kill_tree(self.login_proc)
        tmp_bat = BASE_DIR / "_login_wizard_tmp.bat"
        if tmp_bat.exists():
            try:
                tmp_bat.unlink()
            except Exception:
                pass


# ============================================================================== Edge --app 启动模式
def _run_edge_launcher(test_exit: bool = False) -> int:
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route
    from web_console import make_server

    backend = LauncherBackend()
    token = secrets.token_urlsafe(16)
    shutdown_ev = threading.Event()
    hb = {"ts": 0.0, "seen": False}

    def _ok_req(req: Request) -> bool:
        host = (req.headers.get("host") or "").split(":")[0].lower()
        t = req.headers.get("x-xz-token") or req.query_params.get("token") or ""
        return host in ("127.0.0.1", "localhost", "[::1]") and t == token

    async def _json(req: Request) -> dict[str, Any]:
        try:
            d = await req.json()
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    async def home(req: Request) -> HTMLResponse:
        html = (BASE_DIR / "static" / "launcher.html").read_text(encoding="utf-8").replace("__XZ_TOKEN__", token)
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    async def api_state(req: Request) -> JSONResponse:
        if not _ok_req(req):
            return JSONResponse({"ok": False}, status_code=403)
        return JSONResponse(backend.state_snapshot())

    async def api_post(req: Request) -> JSONResponse:
        if not _ok_req(req):
            return JSONResponse({"ok": False}, status_code=403)
        act = req.path_params.get("act", "")
        body = await _json(req)
        if act == "regen-materials":
            return JSONResponse(await asyncio.to_thread(backend.regen_materials))
        if act == "login":
            return JSONResponse(backend.launch_login_wizard())
        if act == "test-cli":
            return JSONResponse(await asyncio.to_thread(backend.test_cli_connectivity))
        if act == "save-config":
            return JSONResponse(backend.save_settings(body))
        if act == "start":
            return JSONResponse(backend.start_service())
        if act == "stop":
            return JSONResponse(backend.stop_service())
        if act == "open-web":
            return JSONResponse(backend.open_web())
        if act == "open-dir":
            return JSONResponse(backend.open_dir(str(body.get("kind") or "root")))
        if act == "heartbeat":
            hb["ts"], hb["seen"] = time.time(), True
            return JSONResponse({"ok": True})
        if act == "shutdown":
            shutdown_ev.set()
            return JSONResponse({"ok": True})
        return JSONResponse({"ok": False, "message": "unknown"}, status_code=404)

    async def api_prompt(req: Request) -> JSONResponse:
        if not _ok_req(req):
            return JSONResponse({"ok": False}, status_code=403)
        return JSONResponse(backend.copy_cloud_prompt())

    app = Starlette(
        routes=[
            Route("/", home),
            Route("/api/launcher/state", api_state),
            Route("/api/launcher/cloud-prompt", api_prompt),
            Route("/api/launcher/{act}", api_post, methods=["POST"]),
        ]
    )
    url, server = make_server(app, preferred_port=18810)
    threading.Thread(target=server.run, daemon=True).start()

    try:
        # 等待本地 HTTP 就绪
        for _ in range(30):
            try:
                with urllib.request.urlopen(f"{url}/api/launcher/state?token={token}", timeout=1) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.15)

        if test_exit:
            st = backend.state_snapshot()
            assert st["ok"] and st["python_ver"]
            return 0

        browser = find_app_browser()
        assert browser is not None
        profile_dir = BASE_DIR / ".launcher_profile"
        profile_dir.mkdir(exist_ok=True)
        app_url = f"{url}/?token={token}"
        proc = subprocess.Popen(
            [
                browser,
                f"--app={app_url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1020,740",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            creationflags=CREATE_NO_WINDOW,
        )
        t0 = time.time()
        while not shutdown_ev.is_set():
            time.sleep(0.5)
            if hb["seen"] and time.time() - hb["ts"] > 5.0:
                break
            if not hb["seen"] and proc.poll() is not None and time.time() - t0 > 12.0:
                break
        return 0
    finally:
        server.should_exit = True
        backend.cleanup()


# ============================================================================== Tkinter 高 DPI 兜底模式
def _run_tk_launcher(test_exit: bool = False) -> int:
    import tkinter as tk
    from tkinter import messagebox, ttk

    backend = LauncherBackend()
    root = tk.Tk()
    root.title("小智硬件 × 电脑智能操控控制台 V5.0")
    root.configure(bg="#f1f5f9")
    root.minsize(820, 640)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"880x680+{max(0, (sw - 880)//2)}+{max(0, (sh - 680)//2 - 20)}")

    step = tk.IntVar(value=1)
    unlocked = [1]

    header = tk.Frame(root, bg="#0b1220", padx=20, pady=12)
    header.pack(fill="x")
    tk.Label(header, text="🎙️ 小智硬件 × 电脑智能操控控制台 V5.0（逐级向导）", fg="#fff", bg="#0b1220", font=("Microsoft YaHei UI", 13, "bold")).pack(side="left")

    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=14, pady=12)
    frames = [tk.Frame(nb, bg="#fff", padx=18, pady=16) for _ in range(4)]
    titles = ["① 环境与素材", "② CodeBuddy 登录", "③ 接入点与配置", "④ 启动服务"]
    for i, f in enumerate(frames):
        nb.add(f, text=titles[i])

    # Tab 1
    env_var = tk.StringVar(value="正在核验环境与高职实训素材...")
    tk.Label(frames[0], textvariable=env_var, bg="#fff", font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=8)
    tk.Button(frames[0], text="🔄 重新生成高职实训素材", command=lambda: threading.Thread(target=backend.regen_materials, daemon=True).start()).pack(anchor="w", pady=6)
    tk.Button(frames[0], text="确认无误，进入第 ② 步 →", bg="#2563eb", fg="#fff", relief="flat", padx=14, pady=6, command=lambda: (unlocked.__setitem__(0, max(unlocked[0], 2)), nb.select(1))).pack(anchor="e", side="bottom")

    # Tab 2
    login_var = tk.StringVar(value="等待检测...")
    tk.Label(frames[1], textvariable=login_var, bg="#fff", font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=8)
    tk.Button(frames[1], text="🔑 一键唤起扫码登录（成功自动关窗）", bg="#2563eb", fg="#fff", relief="flat", padx=12, pady=6, command=backend.launch_login_wizard).pack(anchor="w", pady=4)
    tk.Button(frames[1], text="🧪 验证 AI 连通性", command=lambda: threading.Thread(target=backend.test_cli_connectivity, daemon=True).start()).pack(anchor="w", pady=4)
    tk.Button(frames[1], text="确认并进入第 ③ 步 →", bg="#2563eb", fg="#fff", relief="flat", padx=14, pady=6, command=lambda: (unlocked.__setitem__(0, max(unlocked[0], 3)), nb.select(2))).pack(anchor="e", side="bottom")

    # Tab 3
    ep_var = tk.StringVar(value=backend.cfg.get("mcp_endpoint", ""))
    tk.Label(frames[2], text="小智 MCP 接入点（wss://...）：", bg="#fff").pack(anchor="w")
    tk.Entry(frames[2], textvariable=ep_var, width=76).pack(fill="x", pady=6)
    off_var = tk.BooleanVar(value=bool(backend.cfg.get("offline_rehearsal", False)))
    tk.Checkbutton(frames[2], text="离线排练模式（暂不连云端，仅启动本地网页工作台）", variable=off_var, bg="#fff").pack(anchor="w", pady=4)

    def save3() -> None:
        backend.save_settings({"mcp_endpoint": ep_var.get().strip(), "offline_rehearsal": off_var.get()})
        unlocked[0] = max(unlocked[0], 4)
        nb.select(3)

    tk.Button(frames[2], text="💾 保存并进入第 ④ 步 →", bg="#16a34a", fg="#fff", relief="flat", padx=14, pady=6, command=save3).pack(anchor="e", side="bottom")

    # Tab 4
    ctrl_row = tk.Frame(frames[3], bg="#fff")
    ctrl_row.pack(fill="x", pady=6)
    tk.Button(ctrl_row, text="🚀 启动竞赛语音服务", bg="#16a34a", fg="#fff", relief="flat", padx=12, pady=6, command=backend.start_service).pack(side="left", padx=(0, 8))
    tk.Button(ctrl_row, text="⏹️ 停止服务", bg="#ef4444", fg="#fff", relief="flat", padx=12, pady=6, command=backend.stop_service).pack(side="left", padx=(0, 8))
    tk.Button(ctrl_row, text="🌐 打开网页工作台", bg="#2563eb", fg="#fff", relief="flat", padx=12, pady=6, command=backend.open_web).pack(side="left")
    log_box = tk.Text(frames[3], bg="#0b1220", fg="#e2e8f0", font=("Consolas", 9), height=16)
    log_box.pack(fill="both", expand=True, pady=(8, 0))

    def on_tab(_e=None) -> None:
        idx = nb.index(nb.select()) + 1
        if idx > unlocked[0]:
            nb.select(unlocked[0] - 1)
        step.set(nb.index(nb.select()) + 1)

    nb.bind("<<NotebookTabChanged>>", on_tab)

    def tick() -> None:
        st = backend.state_snapshot()
        env_var.set(f"{st['python_ver']} | CLI: {'就绪' if st['cli_path'] else '缺失'} | 实训素材: {'就绪' if st['materials_ready'] else '生成中'}")
        login_var.set("🟢 已通过连通验证" if st["login_verified"] else ("⏳ 验证中..." if st["login_probing"] else "🟡 请扫码登录或验证连通性"))
        log_box.delete("1.0", "end")
        log_box.insert("end", "\n".join(st["logs"][-120:]))
        log_box.see("end")
        root.after(1500, tick)

    root.protocol("WM_DELETE_WINDOW", lambda: (backend.cleanup(), root.destroy()))
    root.after(200, tick)
    if test_exit:
        root.after(600, lambda: (backend.cleanup(), root.destroy()))
    root.mainloop()
    return 0


def main() -> int:
    test_exit = "--test-exit" in sys.argv[1:]
    force_tk = "--tk" in sys.argv[1:]
    if not force_tk and (test_exit or find_app_browser() is not None):
        return _run_edge_launcher(test_exit=test_exit)
    return _run_tk_launcher(test_exit=test_exit)


if __name__ == "__main__":
    raise SystemExit(main())

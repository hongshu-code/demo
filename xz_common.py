"""公共配置、路径与运行态文件（core / bridge / pipe / launcher 共用）。"""
import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
RUNTIME_STATE_PATH = BASE_DIR / "runtime_state.json"

_CFG_LOCK = threading.Lock()


def load_config() -> dict[str, Any]:
    with _CFG_LOCK:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save_config(cfg: dict[str, Any]) -> None:
    with _CFG_LOCK:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def desktop_dir() -> Path:
    """优先读取注册表中的真实桌面路径（桌面被重定向到 D 盘/OneDrive 时也正确）。"""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "Desktop")
            p = Path(os.path.expandvars(raw))
            if p.exists():
                return p
    except Exception:
        pass
    return Path.home() / "Desktop"


def expand_user_path(raw: str, default: str) -> Path:
    s = (raw or default).strip()
    if s.startswith("~/Desktop") or s.startswith("~\\Desktop"):
        return desktop_dir() / s[len("~/Desktop") :].lstrip("/\\")
    return Path(os.path.expandvars(s)).expanduser()


class Paths:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.desktop = desktop_dir()
        self.materials = expand_user_path(cfg.get("materials_dir", ""), "~/Desktop/小智AI/素材")
        self.delivery = expand_user_path(cfg.get("delivery_dir", ""), "~/Desktop/小智AI/成品")
        self.fallback = (BASE_DIR / cfg.get("fallback_cache_dir", "./fallback_cache")).resolve()

    @property
    def root(self) -> Path:
        """“小智AI”总文件夹 = 成品文件夹的上一级。"""
        return self.delivery.parent

    @property
    def archive(self) -> Path:
        return self.root / "会话存档"

    @property
    def stats(self) -> Path:
        return self.archive / "_统计"

    def ensure(self) -> None:
        for d in (self.materials, self.delivery, self.fallback):
            d.mkdir(parents=True, exist_ok=True)

    def location(self, name: str) -> Path:
        n = (name or "").strip()
        if any(k in n for k in ("交付", "成果", "成品")):
            return self.delivery
        if any(k in n for k in ("素材", "原始")):
            return self.materials
        if re.search(r"小智\s*ai", n, re.I):
            return self.root
        return self.desktop

    def migrate_legacy_dirs(self) -> list[str]:
        """把 V4 之前的桌面文件夹（教学原始素材 / AI教学成果交付区）里的文件搬进 小智AI/素材|成品。
        同名文件不覆盖（留在旧文件夹）；旧文件夹搬空后才删除。返回已搬动的文件名。"""
        moved: list[str] = []
        for old_name, new_dir in (("教学原始素材", self.materials), ("AI教学成果交付区", self.delivery)):
            old = self.desktop / old_name
            if not old.is_dir() or old.resolve() == new_dir.resolve():
                continue
            new_dir.mkdir(parents=True, exist_ok=True)
            for item in list(old.iterdir()):
                dst = new_dir / item.name
                if dst.exists():
                    continue
                try:
                    shutil.move(str(item), str(dst))
                    moved.append(item.name)
                except Exception:
                    continue
            try:
                if not any(old.iterdir()):
                    old.rmdir()
            except Exception:
                pass
        return moved

    def allowed_roots(self) -> list[Path]:
        return [self.desktop.resolve(), self.delivery.resolve(), self.materials.resolve()]


def is_under(path: Path, roots: list[Path]) -> bool:
    try:
        rp = path.resolve()
    except Exception:
        return False
    for r in roots:
        try:
            rp.relative_to(r)
            return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------- runtime state
def write_runtime_state(data: dict[str, Any]) -> None:
    RUNTIME_STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def read_runtime_state() -> dict[str, Any]:
    try:
        return json.loads(RUNTIME_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def core_endpoint() -> tuple[str, str]:
    """返回 (core_url, token)，环境变量优先（自测用）。"""
    url = os.environ.get("XZ_CORE_URL", "").strip()
    token = os.environ.get("XZ_CORE_TOKEN", "").strip()
    if url and token:
        return url.rstrip("/"), token
    st = read_runtime_state()
    return (st.get("url") or "").rstrip("/"), st.get("token") or ""


def core_healthy(timeout: float = 1.5) -> Optional[dict[str, Any]]:
    import urllib.request

    url, token = core_endpoint()
    if not url:
        return None
    try:
        req = urllib.request.Request(f"{url}/api/health", headers={"X-XZ-Token": token})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if data.get("ok") else None
    except Exception:
        return None


def post_core(path: str, payload: dict[str, Any], timeout: float = 3.0) -> Optional[dict[str, Any]]:
    import urllib.request

    url, token = core_endpoint()
    if not url:
        return None
    try:
        req = urllib.request.Request(
            f"{url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-XZ-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


# ---------------------------------------------------------------- 中文口语解析小工具
_CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def cn_to_int(s: str) -> Optional[int]:
    s = (s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if all(ch in _CN_NUM for ch in s):
        if s == "十":
            return 10
        if s.startswith("十"):
            return 10 + _CN_NUM.get(s[1:], 0)
        if "十" in s:
            a, _, b = s.partition("十")
            return _CN_NUM.get(a, 1) * 10 + (_CN_NUM.get(b, 0) if b else 0)
        if len(s) == 1:
            return _CN_NUM[s]
    return None


def parse_ordinal(text: str) -> Optional[int]:
    """“第2个 / 第二个 / 2号 / 第十个” -> 2 / 2 / 2 / 10（1 起始）。"""
    m = re.search(r"第\s*([0-9]+|[零一二两三四五六七八九十]+)\s*(个|条|项|首|份|张)?", text or "")
    if not m:
        m = re.search(r"^\s*([0-9]+)\s*(号|个)?\s*$", text or "")
    if not m:
        return None
    return cn_to_int(m.group(1))


def normalize_spoken(text: str) -> str:
    s = (text or "").strip().lower()
    s = s.replace("点", ".")
    for ch in (" ", "-", "_", "模型", "版", "的", "请", "把", "切换成", "切换到", "换成", "用"):
        s = s.replace(ch, "")
    return s

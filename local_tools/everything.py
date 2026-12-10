"""文件搜索：优先调用本地 Everything（界面 + es.exe 取结果），没装时退回 Python 限时扫描常用目录。"""
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

CREATE_NO_WINDOW = 0x08000000


def find_everything_exe(cfg: dict[str, Any]) -> Optional[str]:
    custom = (cfg.get("everything", {}) or {}).get("exe_path", "")
    cands = [custom] if custom else []
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""), os.environ.get("LOCALAPPDATA", "")):
        if base:
            cands += [os.path.join(base, "Everything", "Everything.exe"), os.path.join(base, "Everything 1.5a", "Everything64.exe")]
    for c in cands:
        if c and Path(c).exists():
            return c
    return shutil.which("Everything.exe") or shutil.which("Everything")


def find_es_exe(cfg: dict[str, Any], base_dir: Path) -> Optional[str]:
    custom = (cfg.get("everything", {}) or {}).get("es_path", "")
    cands = [custom, str(base_dir / "bin" / "es.exe")]
    ev = find_everything_exe(cfg)
    if ev:
        cands.append(str(Path(ev).parent / "es.exe"))
    for c in cands:
        if c and Path(c).exists():
            return c
    return shutil.which("es.exe") or shutil.which("es")


def open_everything_ui(exe: str, keyword: str) -> None:
    subprocess.Popen([exe, "-search", keyword], close_fds=True)


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def es_search(es: str, keyword: str, limit: int = 10, everything_exe: Optional[str] = None) -> list[Path]:
    def run() -> subprocess.CompletedProcess:
        return subprocess.run(
            [es, "/a-d", "-sort", "date-modified-descending", "-n", str(limit * 3), keyword],
            capture_output=True,
            timeout=6,
            stdin=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

    proc = run()
    if proc.returncode != 0 and everything_exe:
        # Everything 未运行：后台启动后重试一次
        subprocess.Popen([everything_exe, "-startup"], close_fds=True)
        time.sleep(2.0)
        proc = run()
    if proc.returncode != 0:
        raise RuntimeError(f"es.exe 返回码 {proc.returncode}：{_decode(proc.stderr or b'')[:80]}")
    paths = []
    for line in _decode(proc.stdout or b"").splitlines():
        line = line.strip()
        if not line:
            continue
        p = Path(line)
        low = line.lower()
        if "\\$recycle.bin\\" in low or "\\appdata\\local\\temp\\" in low:
            continue
        paths.append(p)
        if len(paths) >= limit:
            break
    return paths


def fallback_search(keyword: str, roots: list[Path], limit: int = 10, time_budget: float = 3.0, max_depth: int = 4) -> list[Path]:
    kw = (keyword or "").lower().replace(" ", "")
    tokens = [t for t in (keyword or "").lower().split() if t] or [kw]
    deadline = time.time() + time_budget
    hits: list[tuple[float, Path]] = []
    seen: set[str] = set()

    def walk(folder: Path, depth: int) -> None:
        if time.time() > deadline:
            return
        try:
            entries = list(os.scandir(folder))
        except Exception:
            return
        for e in entries:
            if time.time() > deadline:
                return
            try:
                name = e.name.lower()
                if e.is_dir(follow_symlinks=False):
                    if depth < max_depth and not name.startswith((".", "$", "node_modules", "__pycache__")):
                        walk(Path(e.path), depth + 1)
                    continue
                if all(t in name.replace(" ", "") for t in tokens):
                    key = e.path.lower()
                    if key not in seen:
                        seen.add(key)
                        hits.append((e.stat().st_mtime, Path(e.path)))
            except Exception:
                continue

    for r in roots:
        if r.exists():
            walk(r, 0)
    hits.sort(key=lambda t: -t[0])
    return [p for _, p in hits[:limit]]

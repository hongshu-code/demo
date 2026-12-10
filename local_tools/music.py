"""本地音乐播放：Windows MCI（winmm.mciSendStringW），零第三方依赖，可暂停/继续/切歌/调音量。"""
import ctypes
import logging
import os
import queue
import random
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("music")

AUDIO_EXTS = {".mp3", ".wav", ".wma", ".m4a", ".aac", ".flac", ".mid", ".midi"}
ALIAS = "xzmusic"


class MciBackend:
    def __init__(self) -> None:
        self._winmm = ctypes.WinDLL("winmm")
        self._send = self._winmm.mciSendStringW
        self._send.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        self._send.restype = ctypes.c_uint

    def cmd(self, command: str) -> str:
        buf = ctypes.create_unicode_buffer(256)
        err = self._send(command, buf, 255, None)
        if err:
            ebuf = ctypes.create_unicode_buffer(256)
            try:
                self._winmm.mciGetErrorStringW(err, ebuf, 255)
            except Exception:
                pass
            raise RuntimeError(f"MCI 错误 {err}: {ebuf.value}")
        return buf.value

    def open(self, path: str) -> None:
        try:
            self.cmd(f"close {ALIAS}")
        except Exception:
            pass
        ext = Path(path).suffix.lower()
        dev = "sequencer" if ext in (".mid", ".midi") else "mpegvideo"
        try:
            self.cmd(f'open "{path}" type {dev} alias {ALIAS}')
        except Exception:
            if ext == ".wav":
                self.cmd(f'open "{path}" type waveaudio alias {ALIAS}')
            else:
                raise

    def play(self) -> None:
        self.cmd(f"play {ALIAS}")

    def pause(self) -> None:
        self.cmd(f"pause {ALIAS}")

    def resume(self) -> None:
        try:
            self.cmd(f"resume {ALIAS}")
        except Exception:
            self.cmd(f"play {ALIAS}")

    def stop(self) -> None:
        for c in (f"stop {ALIAS}", f"close {ALIAS}"):
            try:
                self.cmd(c)
            except Exception:
                pass

    def mode(self) -> str:
        try:
            return self.cmd(f"status {ALIAS} mode")
        except Exception:
            return "not ready"

    def set_volume(self, vol_0_1000: int) -> None:
        try:
            self.cmd(f"setaudio {ALIAS} volume to {max(0, min(1000, vol_0_1000))}")
        except Exception:
            pass  # waveaudio 设备不支持 setaudio，忽略


class MusicPlayer:
    """所有 MCI 调用都在同一个后台线程执行（MCI 对线程敏感）。"""

    def __init__(self, music_dirs: list[Path], on_change: Optional[Callable[[], None]] = None, backend: Any = None) -> None:
        self.music_dirs = music_dirs
        self._on_change = on_change or (lambda: None)
        self._backend = backend
        self._q: "queue.Queue[tuple[str, Any, threading.Event, dict]]" = queue.Queue()
        self.playlist: list[Path] = []
        self.index = -1
        self.state = "idle"  # idle | playing | paused
        self.volume = 700
        self._thread = threading.Thread(target=self._loop, daemon=True, name="music")
        self._thread.start()

    # -------------------------------------------------------------- 曲库
    def library(self) -> list[Path]:
        files: list[Path] = []
        for d in self.music_dirs:
            if not d.exists():
                continue
            for root, _dirs, names in os.walk(d):
                for n in names:
                    if Path(n).suffix.lower() in AUDIO_EXTS:
                        files.append(Path(root) / n)
                if len(files) > 3000:
                    break
        return files

    @staticmethod
    def _clean_kw(keyword: str) -> str:
        kw = (keyword or "").strip()
        kw = re.sub(r"^(给我|帮我)?(放|播放|来|听)(一首|首|一下|一曲)?", "", kw)
        kw = re.sub(r"(的歌|这首歌|歌曲|音乐|吧|一下)$", "", kw)
        return kw.strip(" 《》\"'")

    def search(self, keyword: str) -> list[Path]:
        lib = self.library()
        kw = self._clean_kw(keyword)
        if not kw or kw in ("一首歌", "歌", "随便", "随机", "轻音乐", "音乐"):
            return sorted(lib, key=lambda p: p.name)
        low = kw.lower().replace(" ", "")
        hits = [p for p in lib if low in p.stem.lower().replace(" ", "") or low in str(p.parent.name).lower()]
        if not hits:
            chars = set(low)
            scored = []
            for p in lib:
                name = p.stem.lower()
                ratio = sum(1 for ch in chars if ch in name) / max(len(chars), 1)
                if ratio >= 0.6:
                    scored.append((ratio, p))
            hits = [p for _, p in sorted(scored, key=lambda t: -t[0])]
        return hits

    # -------------------------------------------------------------- 对外 API（线程安全，阻塞等待结果）
    def _call(self, action: str, arg: Any = None, timeout: float = 5.0) -> dict:
        ev = threading.Event()
        result: dict = {}
        self._q.put((action, arg, ev, result))
        ev.wait(timeout)
        return result

    def play_files(self, files: list[Path], shuffle: bool = False) -> dict:
        files = list(files)
        if shuffle:
            random.shuffle(files)
        return self._call("play_list", files)

    def control(self, action: str, value: Optional[int] = None) -> dict:
        return self._call(action, value)

    def status(self) -> dict[str, Any]:
        cur = self.playlist[self.index] if 0 <= self.index < len(self.playlist) else None
        return {
            "state": self.state,
            "title": cur.stem if cur else "",
            "path": str(cur) if cur else "",
            "volume": self.volume,
            "count": len(self.playlist),
            "index": self.index,
        }

    # -------------------------------------------------------------- 线程主循环
    def _backend_get(self):
        if self._backend is None:
            self._backend = MciBackend()
        return self._backend

    def _start_current(self) -> None:
        be = self._backend_get()
        cur = self.playlist[self.index]
        be.open(str(cur))
        be.set_volume(self.volume)
        be.play()
        self.state = "playing"

    def _loop(self) -> None:
        while True:
            try:
                action, arg, ev, result = self._q.get(timeout=1.0)
            except queue.Empty:
                # 自动播放下一首
                if self.state == "playing" and self._backend is not None:
                    try:
                        if self._backend.mode() == "stopped" and self.playlist:
                            self.index = (self.index + 1) % len(self.playlist)
                            self._start_current()
                            self._on_change()
                    except Exception as exc:
                        logger.warning("自动切歌失败：%s", exc)
                        self.state = "idle"
                        self._on_change()
                continue
            try:
                be = self._backend_get()
                if action == "play_list":
                    self.playlist = list(arg or [])
                    self.index = 0
                    if self.playlist:
                        self._start_current()
                elif action == "pause" and self.state == "playing":
                    be.pause()
                    self.state = "paused"
                elif action in ("resume", "play") and self.state == "paused":
                    be.resume()
                    self.state = "playing"
                elif action == "stop":
                    be.stop()
                    self.state = "idle"
                elif action in ("next", "prev") and self.playlist:
                    step = 1 if action == "next" else -1
                    self.index = (self.index + step) % len(self.playlist)
                    self._start_current()
                elif action in ("volume_up", "volume_down", "volume"):
                    if action == "volume_up":
                        self.volume = min(1000, self.volume + 200)
                    elif action == "volume_down":
                        self.volume = max(0, self.volume - 200)
                    elif arg is not None:
                        self.volume = max(0, min(1000, int(arg) * 10 if int(arg) <= 100 else int(arg)))
                    be.set_volume(self.volume)
                result.update(ok=True, **self.status())
            except Exception as exc:
                logger.warning("音乐操作 %s 失败：%s", action, exc)
                result.update(ok=False, error=str(exc), **self.status())
            finally:
                ev.set()
                self._on_change()


ACTION_WORDS = [
    ("pause", ("暂停", "停一下", "先停")),
    ("stop", ("停止", "关掉", "关闭音乐", "别放了", "不听了")),
    ("next", ("下一首", "换一首", "切歌", "下一曲")),
    ("prev", ("上一首", "上一曲")),
    ("resume", ("继续", "接着放", "恢复")),
    ("volume_up", ("大声", "调大", "音量加", "响一点")),
    ("volume_down", ("小声", "调小", "音量减", "轻一点")),
]


def normalize_action(action: str, keyword: str = "") -> str:
    a = (action or "").strip().lower()
    if a in {"pause", "resume", "stop", "next", "prev", "volume_up", "volume_down", "volume"}:
        return a
    # 云端模型常把“下一首/暂停”塞进 keyword、action 仍填 play，这里再看一眼关键词
    text = keyword if a == "play" else f"{action}{keyword}"
    if re.search(r"音量\s*(调到|到|设为)?\s*\d+", text):
        return "volume"
    for key, words in ACTION_WORDS:
        if any(w in text for w in words):
            return key
    return "play"

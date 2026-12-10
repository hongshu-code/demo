"""电脑音箱播报（Windows SAPI，离线中文语音）。支持动态切换音色、语速、音量与试听。"""
import logging
import os
import queue
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("tts")

_ZH_KEYS = ("Chinese", "Huihui", "Kangkang", "Yaoyao", "Yunxi", "Xiaoxiao", "中文")


def list_sapi_voices() -> list[dict[str, Any]]:
    """枚举本机可用的 Windows SAPI 语音列表。"""
    if os.environ.get("NO_TTS") == "1":
        return []
    result: list[dict[str, Any]] = []

    def _probe() -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            try:
                voice = win32com.client.Dispatch("SAPI.SpVoice")
                voices = voice.GetVoices()
                for i in range(voices.Count):
                    desc = str(voices.Item(i).GetDescription() or "").strip()
                    if desc:
                        zh = any(k.lower() in desc.lower() for k in _ZH_KEYS)
                        result.append({"id": desc, "name": desc, "zh": zh})
            finally:
                pythoncom.CoUninitialize()
        except Exception as exc:  # noqa: BLE001
            logger.debug("枚举 SAPI 语音失败：%s", exc)

    t = threading.Thread(target=_probe, daemon=True)
    t.start()
    t.join(timeout=3.0)
    result.sort(key=lambda x: (0 if x["zh"] else 1, x["name"]))
    return result


class Announcer:
    def __init__(
        self,
        enabled: bool = True,
        is_device_speaking: Optional[Callable[[], bool]] = None,
        voice_name: str = "",
        rate: int = 0,
        volume: int = 100,
    ) -> None:
        self._no_tts = os.environ.get("NO_TTS") == "1"
        self.enabled = bool(enabled) and not self._no_tts
        self._is_speaking = is_device_speaking or (lambda: False)
        self.voice_name = (voice_name or "").strip()
        self.rate = max(-5, min(5, int(rate or 0)))
        self.volume = max(0, min(100, int(volume if volume is not None else 100)))
        self._q: "queue.Queue[str]" = queue.Queue()
        self.spoken: list[str] = []  # 自测时查看
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._sapi_broken = False
        if self.enabled:
            self._ensure_thread()

    def _ensure_thread(self) -> None:
        if self._no_tts or self._sapi_broken:
            return
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, daemon=True, name="tts")
                self._thread.start()

    def configure(self, enabled: bool, voice_name: str = "", rate: int = 0, volume: int = 100) -> None:
        with self._lock:
            self.enabled = bool(enabled) and not self._no_tts and not self._sapi_broken
            self.voice_name = (voice_name or "").strip()
            self.rate = max(-5, min(5, int(rate or 0)))
            self.volume = max(0, min(100, int(volume if volume is not None else 100)))
        if self.enabled:
            self._ensure_thread()

    def say(self, text: str) -> None:
        text = " ".join((text or "").split())
        if not text:
            return
        self.spoken.append(text)
        if self.enabled and not self._no_tts and not self._sapi_broken:
            self._ensure_thread()
            self._q.put(text[:200])

    def test_say(self, text: str = "老师您好，我是小智AI助教，当前播报音色已就绪。") -> bool:
        """设置页试听音色：即使平时关闭自动播报也能试听。"""
        clean = " ".join((text or "").split())[:200]
        if not clean:
            return False
        self.spoken.append(clean)
        if self._no_tts or self._sapi_broken:
            return False
        self._ensure_thread()
        self._q.put(clean)
        return True

    def _apply_voice_settings(self, voice: Any) -> None:
        with self._lock:
            want_name = self.voice_name
            rate = self.rate
            vol = self.volume
        try:
            voice.Rate = rate
            voice.Volume = vol
            voices = voice.GetVoices()
            chosen = None
            if want_name:
                for i in range(voices.Count):
                    v = voices.Item(i)
                    if want_name.lower() in str(v.GetDescription() or "").lower():
                        chosen = v
                        break
            if chosen is None:
                for i in range(voices.Count):
                    v = voices.Item(i)
                    desc = str(v.GetDescription() or "")
                    if any(k.lower() in desc.lower() for k in _ZH_KEYS):
                        chosen = v
                        break
            if chosen is not None:
                voice.Voice = chosen
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            self._apply_voice_settings(voice)
        except Exception as exc:  # noqa: BLE001
            logger.warning("SAPI 语音不可用，播报已关闭：%s", exc)
            self._sapi_broken = True
            self.enabled = False
            return
        while True:
            text = self._q.get()
            deadline = time.time() + 15
            while self._is_speaking() and time.time() < deadline:
                time.sleep(0.3)  # 小智正在说话时先等它说完
            try:
                self._apply_voice_settings(voice)
                voice.Speak(text)
            except Exception as exc:  # noqa: BLE001
                logger.warning("播报失败：%s", exc)

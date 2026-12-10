"""USB 串口旁路：读取 ESP32-S3-BOX（小智固件）的日志，把“老师说 / 小智说 / 设备状态”实时同步到网页。

固件在识别到老师说话时打印  I (12345) Application: >> 你好小智
在播报每一句回复时打印        I (12350) Application: << 你好呀，有什么可以帮你？
状态切换时打印                I (12360) Application: STATE: speaking

不需要改固件。优先用 pyserial（若已安装），否则用内置的 Win32 串口实现（零依赖）。
打开串口时会先把 DTR/RTS 置为无效，避免一插上就把盒子复位。
"""
import codecs
import ctypes
import logging
import re
import threading
import time
from collections import deque
from ctypes import wintypes
from typing import Any, Callable, Optional

logger = logging.getLogger("serial_tap")

ESPRESSIF_VID = "303A"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
CHAT_RE = re.compile(r"^[IWEDV] \(\d+\) [\w\-\.]+: (>>|<<) ?(.*)$")
STATE_RE = re.compile(r"^[IWEDV] \(\d+\) [\w\-\.]+: .*?(?:STATE:\s*|State:?\s*(?:\w+\s*)?->\s*|state changed.*?to\s+)([A-Za-z_]+)\s*$", re.I)

STATE_MAP = {
    "listening": "listening",
    "speaking": "speaking",
    "idle": "idle",
    "connecting": "connecting",
    "starting": "starting",
    "activating": "activating",
    "upgrading": "upgrading",
    "wifi_configuring": "configuring",
    "configuring": "configuring",
}


class SerialLineParser:
    """把串口字节流切成行并识别聊天/状态事件。纯逻辑，便于自测。"""

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buf = ""
        self.recent: "deque[str]" = deque(maxlen=200)  # 最近原始行（现场排查格式用）
        self.device_info: dict[str, str] = {}  # 开机日志里解析出的固件信息：version / sku / idf / built

    def feed_bytes(self, data: bytes) -> list[tuple[str, str]]:
        self._buf += self._decoder.decode(data)
        events = []
        while True:
            idx = self._buf.find("\n")
            if idx < 0:
                break
            line, self._buf = self._buf[:idx], self._buf[idx + 1 :]
            clean = ANSI_RE.sub("", line).strip("\r\n \x00")
            if clean:
                self.recent.append(time.strftime("%H:%M:%S ") + clean[:300])
                info = self.parse_device_info(clean)
                if info:
                    self.device_info.update(info)
                    events.append(("device_info", ""))
            ev = self.parse_line(line)
            if ev:
                events.append(ev)
        if len(self._buf) > 8192:  # 没有换行的垃圾数据
            self._buf = self._buf[-1024:]
        return events

    @staticmethod
    def parse_device_info(clean: str) -> dict[str, str]:
        """I (98) app_init: App version:      2.5.2 / I (199) Board: UUID=... SKU=esp-box-3 / ESP-IDF: v6.1"""
        for key, rx in (("version", r"App version:\s*(\S+)"), ("idf", r"ESP-IDF:\s*(\S+)"),
                        ("built", r"Compile time:\s*(.+)$"), ("sku", r"\bSKU=([\w\-\.]+)")):
            m = re.search(rx, clean)
            if m:
                return {key: m.group(1).strip()}
        return {}

    @staticmethod
    def parse_line(line: str) -> Optional[tuple[str, str]]:
        clean = ANSI_RE.sub("", line).strip("\r\n \x00")
        if not clean:
            return None
        m = CHAT_RE.match(clean)
        if m:
            text = m.group(2).strip()
            if not text:
                return None
            return ("user" if m.group(1) == ">>" else "assistant", text)
        m = STATE_RE.match(clean)
        if m:
            st = m.group(1).lower()
            return ("state", STATE_MAP.get(st, st))
        return None


# ============================================================================== 串口后端
class _DCB(ctypes.Structure):
    _fields_ = [
        ("DCBlength", wintypes.DWORD),
        ("BaudRate", wintypes.DWORD),
        ("fBinary", wintypes.DWORD, 1),
        ("fParity", wintypes.DWORD, 1),
        ("fOutxCtsFlow", wintypes.DWORD, 1),
        ("fOutxDsrFlow", wintypes.DWORD, 1),
        ("fDtrControl", wintypes.DWORD, 2),
        ("fDsrSensitivity", wintypes.DWORD, 1),
        ("fTXContinueOnXoff", wintypes.DWORD, 1),
        ("fOutX", wintypes.DWORD, 1),
        ("fInX", wintypes.DWORD, 1),
        ("fErrorChar", wintypes.DWORD, 1),
        ("fNull", wintypes.DWORD, 1),
        ("fRtsControl", wintypes.DWORD, 2),
        ("fAbortOnError", wintypes.DWORD, 1),
        ("fDummy2", wintypes.DWORD, 17),
        ("wReserved", wintypes.WORD),
        ("XonLim", wintypes.WORD),
        ("XoffLim", wintypes.WORD),
        ("ByteSize", wintypes.BYTE),
        ("Parity", wintypes.BYTE),
        ("StopBits", wintypes.BYTE),
        ("XonChar", ctypes.c_char),
        ("XoffChar", ctypes.c_char),
        ("ErrorChar", ctypes.c_char),
        ("EofChar", ctypes.c_char),
        ("EvtChar", ctypes.c_char),
        ("wReserved1", wintypes.WORD),
    ]


class _COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", wintypes.DWORD),
        ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
        ("ReadTotalTimeoutConstant", wintypes.DWORD),
        ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
        ("WriteTotalTimeoutConstant", wintypes.DWORD),
    ]


class Win32Serial:
    """最小化只读串口实现（CreateFile + ReadFile），DTR/RTS 始终关闭。"""

    backend = "win32"

    def __init__(self, port: str, baud: int) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32 = k32
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.ReadFile.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
        k32.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DCB)]
        k32.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DCB)]
        k32.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.POINTER(_COMMTIMEOUTS)]
        k32.EscapeCommFunction.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        path = port if port.startswith("\\\\.\\") else f"\\\\.\\{port}"
        h = k32.CreateFileW(path, 0x80000000 | 0x40000000, 0, None, 3, 0, None)
        if h in (None, wintypes.HANDLE(-1).value):
            raise OSError(f"无法打开 {port}（错误码 {ctypes.get_last_error()}，可能被其他串口工具占用）")
        self._h = h
        dcb = _DCB()
        dcb.DCBlength = ctypes.sizeof(_DCB)
        if not k32.GetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise OSError(f"GetCommState 失败：{ctypes.get_last_error()}")
        dcb.BaudRate = baud
        dcb.ByteSize = 8
        dcb.Parity = 0
        dcb.StopBits = 0
        dcb.fBinary = 1
        dcb.fParity = 0
        dcb.fOutxCtsFlow = 0
        dcb.fOutxDsrFlow = 0
        # 关键：ESP32-S3 内置 USB-Serial/JTAG 上，SetCommState 把 RTS 置为有效会真正复位芯片
        # （2026-12-10 在 ESP32-S3-BOX-3 / 固件 2.5.2 上实测；EscapeCommFunction(SETRTS) 反而不会传到芯片）。
        # 所以这里必须一次性把 DTR、RTS 都设为 DISABLE，任何时候都不要启用 RTS，否则一连串口盒子就重启。
        dcb.fDtrControl = 0  # DTR_CONTROL_DISABLE
        dcb.fRtsControl = 0  # RTS_CONTROL_DISABLE
        dcb.fDsrSensitivity = 0
        dcb.fOutX = 0
        dcb.fInX = 0
        dcb.fAbortOnError = 0
        if not k32.SetCommState(h, ctypes.byref(dcb)):
            self.close()
            raise OSError(f"SetCommState 失败：{ctypes.get_last_error()}")
        k32.EscapeCommFunction(h, 6)  # CLRDTR
        k32.EscapeCommFunction(h, 4)  # CLRRTS
        to = _COMMTIMEOUTS(0xFFFFFFFF, 0xFFFFFFFF, 300, 0, 0)  # 有数据立即返回，否则最多等 300ms
        k32.SetCommTimeouts(h, ctypes.byref(to))

    def read(self, n: int = 4096) -> bytes:
        buf = ctypes.create_string_buffer(n)
        got = wintypes.DWORD(0)
        if not self._k32.ReadFile(self._h, buf, n, ctypes.byref(got), None):
            raise OSError(f"串口读取失败（错误码 {ctypes.get_last_error()}），可能已拔出")
        return buf.raw[: got.value]

    def close(self) -> None:
        h, self._h = getattr(self, "_h", None), None
        if h:
            self._k32.CloseHandle(h)


class PySerialPort:
    backend = "pyserial"

    def __init__(self, port: str, baud: int) -> None:
        import serial  # type: ignore

        s = serial.Serial()
        s.port = port
        s.baudrate = baud
        s.timeout = 0.3
        s.dtr = False
        s.rts = False
        s.open()
        self._s = s

    def read(self, n: int = 4096) -> bytes:
        return self._s.read(min(n, max(1, self._s.in_waiting or 1)))

    def close(self) -> None:
        try:
            self._s.close()
        except Exception:
            pass


def _open_port(port: str, baud: int):
    try:
        import serial  # noqa: F401  type: ignore

        return PySerialPort(port, baud)
    except ImportError:
        return Win32Serial(port, baud)


# ============================================================================== 端口识别
def present_com_ports() -> list[str]:
    ports = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            i = 0
            while True:
                try:
                    _name, val, _t = winreg.EnumValue(key, i)
                    ports.append(str(val))
                    i += 1
                except OSError:
                    break
    except Exception:
        pass
    return ports


def espressif_ports() -> list[str]:
    """通过 USB 设备注册表找到 Espressif（VID 303A）设备对应的 COM 口。"""
    found: list[str] = []
    try:
        import serial.tools.list_ports  # type: ignore

        for p in serial.tools.list_ports.comports():
            if p.vid == 0x303A:
                found.append(p.device)
        if found:
            return found
    except Exception:
        pass
    try:
        import winreg

        present = set(present_com_ports())
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\USB") as usb:
            i = 0
            while True:
                try:
                    dev = winreg.EnumKey(usb, i)
                    i += 1
                except OSError:
                    break
                if not dev.upper().startswith(f"VID_{ESPRESSIF_VID}"):
                    continue
                with winreg.OpenKey(usb, dev) as dk:
                    j = 0
                    while True:
                        try:
                            inst = winreg.EnumKey(dk, j)
                            j += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(dk, inst + r"\Device Parameters") as pk:
                                port, _ = winreg.QueryValueEx(pk, "PortName")
                                if port in present and port not in found:
                                    found.append(port)
                        except OSError:
                            continue
    except Exception:
        pass
    return found


def available_com_ports() -> dict[str, Any]:
    """返回本机可用串口列表及识别到的乐鑫设备端口。"""
    ports = present_com_ports()
    esp = espressif_ports()
    for p in esp:
        if p not in ports:
            ports.append(p)
    return {"ports": ports, "espressif": esp}


# ============================================================================== 后台线程
class SerialTap:
    def __init__(
        self,
        cfg: dict[str, Any],
        on_event: Callable[[str, str], None],
        on_status: Optional[Callable[[], None]] = None,
    ) -> None:
        self.cfg = cfg or {}
        self.enabled = bool(self.cfg.get("enabled", True))
        self.baud = int(self.cfg.get("baud", 115200))
        self.want_port = str(self.cfg.get("port", "auto") or "auto")
        self._on_event = on_event
        self._on_status = on_status or (lambda: None)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.connected = False
        self.port = ""
        self.backend = ""
        self.error = ""
        self.last_line_ts = 0.0
        self.device_state = "unknown"
        self.parser: Optional[SerialLineParser] = None
        self.chat_lines = 0
        self._dev_lock = threading.Lock()
        self._dev: Any = None

    def start(self) -> None:
        if not self.enabled or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="serial-tap")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._dev_lock:
            dev = self._dev
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass

    def reconfigure(self, enabled: bool, port: str = "auto") -> None:
        """热更新串口开关和端口号，并触发立即重连或断开。"""
        self.enabled = bool(enabled)
        self.want_port = str(port or "auto").strip() or "auto"
        with self._dev_lock:
            dev = self._dev
        if dev is not None:
            try:
                dev.close()
            except Exception:
                pass
        if not self.enabled:
            self._set(connected=False, port="", error="串口镜像已关闭")
            return
        if not (self._thread and self._thread.is_alive()):
            self.start()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "connected": self.connected,
            "port": self.port,
            "backend": self.backend,
            "error": self.error,
            "device_state": self.device_state,
            "last_line_ago": int(time.time() - self.last_line_ts) if self.last_line_ts else None,
            "chat_lines": self.chat_lines,
        }

    def recent_lines(self, n: int = 80) -> list[str]:
        if not self.parser:
            return []
        return list(self.parser.recent)[-n:]

    def _set(self, **kw: Any) -> None:
        changed = any(getattr(self, k) != v for k, v in kw.items())
        for k, v in kw.items():
            setattr(self, k, v)
        if changed:
            self._on_status()

    def _resolve_port(self) -> Optional[str]:
        if self.want_port.lower() != "auto":
            return self.want_port
        ports = espressif_ports()
        return ports[0] if ports else None

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.enabled:
                self._set(connected=False, port="", error="串口镜像已关闭")
                self._stop.wait(1.0)
                continue
            port = self._resolve_port()
            if not port:
                self._set(connected=False, port="", error="未检测到 USB 连接的小智设备")
                self._stop.wait(3.0)
                continue
            try:
                dev = _open_port(port, self.baud)
            except Exception as exc:  # noqa: BLE001
                self._set(connected=False, port=port, error=str(exc)[:120])
                self._stop.wait(3.0)
                continue
            with self._dev_lock:
                self._dev = dev
            logger.info("串口旁路已连接 %s（%s）", port, dev.backend)
            self._set(connected=True, port=port, backend=dev.backend, error="")
            parser = self.parser = SerialLineParser()
            try:
                while not self._stop.is_set() and self.enabled:
                    data = dev.read(4096)
                    if not data:
                        continue
                    self.last_line_ts = time.time()
                    for kind, text in parser.feed_bytes(data):
                        if kind in ("user", "assistant"):
                            self.chat_lines += 1
                        if kind == "state":
                            self._set(device_state=text)
                        try:
                            self._on_event(kind, text)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("处理串口事件失败：%s", exc)
            except Exception as exc:  # noqa: BLE001
                if self.enabled and not self._stop.is_set():
                    logger.warning("串口断开：%s", exc)
                    self._set(connected=False, error=str(exc)[:120])
            finally:
                with self._dev_lock:
                    self._dev = None
                dev.close()
            self._stop.wait(0.8 if not self.enabled else 3.0)

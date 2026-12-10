import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import time

import websockets

from xz_common import core_healthy, post_core

logging.basicConfig(
    stream=sys.stderr,
    level=logging.INFO,
    format="[%(asctime)s][PIPE][%(levelname)s] %(message)s",
)
logger = logging.getLogger("mcp_pipe")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CREATE_NO_WINDOW = 0x08000000


def ensure_core_running() -> Optional[subprocess.Popen]:
    """核心服务（网页/任务/HUD）不在线时拉起它；返回本进程拉起的子进程句柄（已在线则返回 None）。"""
    if core_healthy():
        logger.info("检测到核心服务已在运行，直接复用。")
        return None
    logger.info("核心服务未运行，正在启动 core_service.py ...")
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    kw: dict = {"cwd": str(BASE_DIR), "env": env}
    if sys.platform == "win32":
        kw["creationflags"] = CREATE_NO_WINDOW
    proc = subprocess.Popen([sys.executable, str(BASE_DIR / "core_service.py")], **kw)
    for _ in range(60):
        if core_healthy():
            logger.info("核心服务已就绪。")
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.5)
    logger.warning("核心服务启动超时，语音工具会提示“核心服务没有响应”。")
    return proc


async def report_status(online: bool, detail: str) -> None:
    await asyncio.to_thread(post_core, "/api/pipe-status", {"online": online, "detail": detail}, 2.0)


def resolve_config_settings() -> tuple[str, bool]:
    env_ep = (os.environ.get("MCP_ENDPOINT") or "").strip()
    cfg: dict = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    endpoint = env_ep or (cfg.get("mcp_endpoint") or "").strip()
    use_proxy = bool(cfg.get("use_system_proxy", False))
    return endpoint, use_proxy


async def pipe_stdio_to_ws(endpoint: str, target_script: str, use_system_proxy: bool = False) -> None:
    proxy_arg = True if use_system_proxy else None
    logger.info("正在连接小智 MCP WebSocket 接入点（直连模式=%s）...", not use_system_proxy)

    async with websockets.connect(
        endpoint,
        proxy=proxy_arg,
        ping_interval=20,
        ping_timeout=20,
    ) as ws:
        logger.info("WebSocket 连接成功！正在启动 MCP 工具桥（网页与任务由常驻核心服务负责，不受重连影响）...")

        child_env = os.environ.copy()
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            target_script,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            cwd=str(BASE_DIR),
        )

        async def forward_stderr() -> None:
            assert proc.stderr is not None
            while True:
                line = await proc.stderr.readline()
                if not line:
                    break
                sys.stderr.write(line.decode("utf-8", errors="replace"))
                sys.stderr.flush()

        stderr_task = asyncio.create_task(forward_stderr())

        try:
            logger.info("小智设备现在可以语音调用本地 WorkBuddy 工具了。")
            await report_status(True, "小智云端已连接")

            async def ws_to_proc() -> None:
                assert proc.stdin is not None
                async for message in ws:
                    if isinstance(message, bytes):
                        text = message.decode("utf-8", errors="replace")
                    else:
                        text = message
                    payload = (text.rstrip("\r\n") + "\n").encode("utf-8")
                    proc.stdin.write(payload)
                    await proc.stdin.drain()

            async def proc_to_ws() -> None:
                assert proc.stdout is not None
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        logger.warning("本地 MCP 子进程 stdout 已关闭。")
                        break
                    text = line.decode("utf-8", errors="replace").strip()
                    if text:
                        await ws.send(text)

            t1 = asyncio.create_task(ws_to_proc())
            t2 = asyncio.create_task(proc_to_ws())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                exc = t.exception()
                if exc:
                    raise exc
        finally:
            stderr_task.cancel()
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()


async def run_with_reconnect(endpoint: str, target_script: str, use_system_proxy: bool = False) -> None:
    backoff = 1
    while True:
        try:
            await pipe_stdio_to_ws(endpoint, target_script, use_system_proxy=use_system_proxy)
            backoff = 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("连接断开或出错（%s），%d 秒后自动重连...", exc, backoff)
            await report_status(False, f"断线重连中：{str(exc)[:60]}")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


def main() -> int:
    target = sys.argv[1] if len(sys.argv) > 1 else str(BASE_DIR / "mcp_bridge.py")
    if Path(target).name == "competition_router.py":
        target = str(BASE_DIR / "mcp_bridge.py")
    endpoint, use_system_proxy = resolve_config_settings()
    if not endpoint or "请替换为" in endpoint:
        sys.stderr.write(
            "\n[提示] 尚未配置有效的小智 MCP 接入点！\n"
            "请打开【小智竞赛控制台.exe】在第③步粘贴 xiaozhi.me 复制的地址（wss://api.xiaozhi.me/mcp/?token=...），\n"
            f"或直接编辑 {CONFIG_PATH} 的 \"mcp_endpoint\" 字段后重新启动。\n\n"
        )
        return 1

    core_proc = ensure_core_running()
    try:
        asyncio.run(run_with_reconnect(endpoint, target, use_system_proxy=use_system_proxy))
    except KeyboardInterrupt:
        logger.info("收到退出指令，正在安全关闭。")
    finally:
        post_core("/api/pipe-status", {"online": False, "detail": "语音管道已退出"}, 1.5)
        if core_proc is not None and core_proc.poll() is None:
            core_proc.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

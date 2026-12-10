"""兼容入口（V3 及以前的启动脚本调用的是本文件）。

V4 起：常驻逻辑在 core_service.py，MCP 工具定义在 mcp_bridge.py。直接运行本文件等同于运行 mcp_bridge.py。
"""
import runpy
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).resolve().parent / "mcp_bridge.py"), run_name="__main__")

@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem V4：mcp_pipe 会先检查常驻核心 core_service.py，没开就自动拉起，再接入小智云端
"%~dp0runtime\python\python.exe" "%~dp0mcp_pipe.py" "%~dp0mcp_bridge.py"
pause

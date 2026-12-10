"""V5.0 全链路自检：模型路由、串口解析、快车道工具、任务阶段进度/降级、三方角色/重造、平时分回写 Excel、热更新设置、MCP 薄桥。

用法（在包目录）：  runtime\\python\\python.exe verify_setup.py          常规自检（不弹窗、不发邮件、不出声）
                    runtime\\python\\python.exe verify_setup.py --office 额外用 WPS/Office 真实转换一个 docx
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.update({"NO_HUD": "1", "NO_TTS": "1", "XZ_NO_OPEN": "1", "XZ_FAKE_SMTP": "1", "XZ_NO_OFFICE": "1"})

import openpyxl  # noqa: E402
import requests  # noqa: E402
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

import core_service  # noqa: E402
import job_manager  # noqa: E402
from job_manager import Job, StreamResult, parse_stream_line, run_with_fallbacks  # noqa: E402
from local_tools import files as lt_files  # noqa: E402
from local_tools import mailer, music, opener  # noqa: E402
from local_tools.classroom import parse_cn_int, parse_duration  # noqa: E402
from model_router import ModelRouter  # noqa: E402
from serial_tap import SerialLineParser  # noqa: E402
from web_console import ConversationStore, create_web_app, start_web_server  # noqa: E402
from xz_common import BASE_DIR, Paths, load_config, parse_ordinal  # noqa: E402

PASSED: list[str] = []


def ok(name: str) -> None:
    PASSED.append(name)
    print(f"  ✔ {name}", flush=True)


def wait_until(fn, timeout=15.0, step=0.1):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = fn()
        if v:
            return v
        time.sleep(step)
    return None


# ------------------------------------------------------------------------------------------ 1 路由 & 降级
def verify_router(cfg) -> None:
    router = ModelRouter(cfg)
    for spoken, expected in [
        ("混元极速版", "Hy4 flash"),
        ("深度求索", "DeepSeek-V4.1-Flash"),
        ("GLM 5.3", "GLM-5.3-Flash"),
        ("智谱五点四", "GLM-5.4"),
        ("Kimi", "Kimi-K2.5"),
        ("MiniMax M4", "MiniMax-M4"),
        ("阶跃星辰", "Step-5"),
        ("太空兔", "Space-Bunny"),
    ]:
        m = router.match_model_alias(spoken)
        assert m and m["id"] == expected, (spoken, m)
    for task, expected in [
        ("读取24级软件1班Python实训考核表并做可视化分析", "DeepSeek-V4.1-Flash"),
        ("把24级实训考核成绩做成汇报PPT", "GLM-5.4"),
        ("帮我生成一份6页的Python实训课件PPT", "GLM-5.4"),
        ("根据操作卡撰写一份实训任务书", "Kimi-K2.5"),
        ("帮我查一下今天北京天气", "Hy4 flash"),
    ]:
        routed_model, routed_reason = router.resolve_for_task(task)
        assert routed_model["id"] == expected, (task, routed_model["id"], routed_reason)
        if expected != "Hy4 flash":
            assert "命中" in routed_reason, (task, routed_reason)
    assert router.backup_for(router.fallback_model)["id"] == "Hy4"
    assert router.backup_for(router.models_by_id["GLM-5.4"]) is None
    first, backup = router.catch_all_chain()
    assert (first["id"], backup["id"]) == ("Hy4 flash", "Hy4")
    assert router.cli_model_id(router.models_by_id["Hy4"])[0] == "hy4-preview"
    router.cli_supported = {"deepseek-v4.1-flash", "glm-5.3-flash", "kimi-k3"}
    assert router.cli_model_id(router.models_by_id["DeepSeek-V4.1-Flash"])[0] == "deepseek-v4.1-flash"
    cid, note = router.cli_model_id(router.models_by_id["GLM-5.4"])
    assert cid is None and "CLI 默认模型" in note

    # 验证 run_with_fallbacks：冷启动超过 10s 但未调用真实工具仍应降级到备选，且触发 on_retry
    orig = job_manager.run_cli_streaming
    calls = {"n": 0, "retried": 0}

    def fake_stream(cmd, cwd, env, timeout_sec, job, on_step, on_delta=None, on_tick=None, on_progress=None):
        calls["n"] += 1
        sr = StreamResult()
        if calls["n"] == 1:
            sr.rc, sr.elapsed, sr.tool_used = 2, 13.5, False
            sr.raw_lines = ["Error: model unavailable"]
        else:
            sr.rc, sr.elapsed, sr.tool_used = 0, 1.2, False
            sr.result_text = "ok"
        return sr

    job_manager.run_cli_streaming = fake_stream
    try:
        j = Job("assist", "t", lambda _j: None)
        res = run_with_fallbacks(
            [("v1", ["a"]), ("v2", ["b"])],
            BASE_DIR,
            {},
            30,
            j,
            lambda _s: None,
            on_retry=lambda: calls.__setitem__("retried", calls["retried"] + 1),
        )
        assert res.rc == 0 and calls["n"] == 2 and calls["retried"] == 1, (calls, res.rc)
    finally:
        job_manager.run_cli_streaming = orig
    ok("模型别名、高职任务路由、慢冷启动备选降级与 on_retry")


# ------------------------------------------------------------------------------------------ 2 串口
def verify_serial_parser() -> None:
    p = SerialLineParser()
    raw = (
        "\x1b[0;32mI (12345) Application: >> 你好小智，今天实训做什么\x1b[0m\r\n"
        "I (12350) Application: STATE: speaking\r\n"
        "I (12351) Application: << 今天做五子棋人机对战。\r\n"
        "W (12352) wifi: something else\r\n"
        "I (12360) Application: << 请打开PyCharm。\r\n"
        "I (12399) StateMachine: State: speaking -> listening\r\n"
    ).encode("utf-8")
    ev = p.feed_bytes(raw[:37]) + p.feed_bytes(raw[37:])
    assert ev == [
        ("user", "你好小智，今天实训做什么"),
        ("state", "speaking"),
        ("assistant", "今天做五子棋人机对战。"),
        ("assistant", "请打开PyCharm。"),
        ("state", "listening"),
    ], ev
    boot = ("I (98) app_init: App version:      2.5.2\r\nI (111) app_init: ESP-IDF:          v6.1\r\nI (199) Board: UUID=1f30 SKU=esp-box-3\r\n").encode("utf-8")
    p.feed_bytes(boot)
    assert p.device_info == {"version": "2.5.2", "idf": "v6.1", "sku": "esp-box-3"}, p.device_info

    # 验证 parse_stream_line 阶段进度提取
    s1 = parse_stream_line('{"type":"system","subtype":"init"}')
    s2 = parse_stream_line('{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Write","input":{"file_path":"a.png"}}]}}')
    assert s1["stage"] == "boot" and s1["progress"] > 0
    assert s2["stage"] == "tool" and s2["tool_used"] is True and s2["progress"] >= 60
    ok("串口日志解析、流式 5 阶段进度识别")


# ------------------------------------------------------------------------------------------ 3 快车道纯函数
def verify_pure_tools(tmp: Path, cfg) -> None:
    assert lt_files.sanitize_filename("笔记点txt") == "笔记.txt"
    assert lt_files.sanitize_filename("a/b:c") == "abc.txt"
    f1 = lt_files.create_text_file(tmp, "测试", "1+1=2")
    f2 = lt_files.create_text_file(tmp, "测试.txt", "x")
    assert f1.name == "测试.txt" and f2.name == "测试(1).txt" and f1.read_text(encoding="utf-8-sig") == "1+1=2"
    (tmp / "五子棋实训操作手册.docx").write_bytes(b"x")
    (tmp / "24级软件1班Python实训考核表.xlsx").write_bytes(b"x")
    hits = lt_files.find_files("桌面上的五子棋实训操作手册", [tmp])
    assert hits and hits[0].name == "五子棋实训操作手册.docx", hits
    assert parse_ordinal("把第二个发到邮箱") == 2 and parse_ordinal("第10个") == 10
    assert opener.normalize_spoken_url("请帮我打开浏览器输入 w w w 点 baidu 点 com") == "https://www.baidu.com"
    assert opener.normalize_spoken_url("百度") is None
    r = opener.resolve_target("打开B站", "Python五子棋", cfg, {}, "http://127.0.0.1:1")
    assert r["type"] == "url" and "search.bilibili.com" in r["value"], r
    assert opener.resolve_target("开始玩游戏", "", cfg, {}, "http://127.0.0.1:1")["value"].endswith("/game")
    assert opener.resolve_target("打开桌面记事本", "", cfg, {"桌面": tmp}, "")["type"] == "app"
    contacts = {"我的邮箱": "me@example.com", "专业教研室": "group@example.com", "空的": ""}
    assert mailer.resolve_recipient("我", contacts) == ("我的邮箱", "me@example.com")
    assert mailer.resolve_recipient("发给教研组", contacts)[1] == "group@example.com"
    try:
        mailer.resolve_recipient("stranger@evil.com", contacts)
        raise AssertionError("陌生地址不应被允许")
    except mailer.MailError:
        pass
    msg = mailer.build_message({"sender": "me@example.com"}, "group@example.com", "主题", "正文", [f1])
    assert msg.get_payload()[1].get_filename() == "测试.txt"
    assert music.normalize_action("暂停一下") == "pause" and music.normalize_action("音量调到50") == "volume"
    assert music.normalize_action("play", "下一首") == "next"
    ok("文件新建/查找、口语网址(含礼貌词)、软件优先、邮件白名单、音乐指令")


# ------------------------------------------------------------------------------------------ 4 intent
def verify_intents() -> None:
    cases = {
        "帮我在桌面新建一个txt，里面写入1+1=2": ("create_text_file", {"content": "1+1=2"}),
        "放稻香": ("control_music", {"action": "play"}),
        "把桌面上的五子棋实训操作手册转成PDF": ("convert_to_pdf", {}),
        "打开浏览器输入www点baidu点com": ("open_target", {"query": ""}),
        "用everything搜索实训考核表": ("search_files", {"keyword": "实训考核表"}),
        "把第2个发到我的邮箱": ("send_email", {"attachment": "第2个"}),
        "帮我润色：今天我们学习了五子棋胜负判定": ("polish_text", {"text": "今天我们学习了五子棋胜负判定"}),
        "帮我写一份信息技术教案": ("write_document", {"doc_type": "教案"}),
        "帮我起草一封给企业导师的实训总结邮件": ("write_document", {"doc_type": "邮件"}),
        "帮我画一张Python实训室安全警示海报": ("generate_image", {}),
        "分析24级软件1班Python实训考核表并画柱状图": ("run_workbuddy_task", {}),
        "打开技能闯关游戏，开始玩": ("open_target", {}),
        "随机点名两个同学": ("classroom_tool", {}),
        "给陈思语平时分加5分": ("classroom_tool", {}),
        "诊断并修复素材里的五子棋代码斜线不判胜Bug": ("run_workbuddy_task", {}),
        "汇总生成今天的任务执行战报": ("get_latest_delivery_summary", {"generate_report": True}),
        "帮我看看电脑C盘还剩多少空间": ("ask_workbuddy", {"request": "帮我看看电脑C盘还剩多少空间"}),
    }
    for text, (tool, subset) in cases.items():
        name, args = core_service.route_intent(text)
        assert name == tool, (text, name, args)
        for k, v in subset.items():
            assert args.get(k) == v, (text, args)
    ok("网页输入意图识别（含平时分、信息技术教案、音乐直放、万能兜底）")


# ------------------------------------------------------------------------------------------ 5 Core
MOCK_CLI = r'''
import json, pathlib, sys, time
args = sys.argv[1:]
def out(o): print(json.dumps(o, ensure_ascii=False), flush=True)
if "--model" in args and args[args.index("--model") + 1] == "bad-model":
    print("Error: model not available", flush=True); sys.exit(2)
prompt = args[args.index("-p") + 1] if "-p" in args else ""
if "未登录测试" in prompt:
    print("Authentication required. Please use /login command to sign in to your account", flush=True); sys.exit(1)
out({"type": "system", "subtype": "init"})
if "老师通过语音助手小智提出的请求" in prompt:
    if "慢请求" in prompt:
        time.sleep(5)
    if "生成文件" in prompt:
        pathlib.Path("兜底清单.txt").write_text("ok", encoding="utf-8")
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": "C盘还剩 **120GB** 可用空间。"}]}})
    out({"type": "result", "result": "C盘还剩 **120GB** 可用空间。"}); sys.exit(0)
if "--tools" in args:
    text = "主题：Python实训总结\n\n各位导师：\n本周实训已完成。\n\n张老师" if "邮件" in prompt else "# 实训总结\n\n- 要点一\n- 要点二"
    if "--include-partial-messages" in args:
        for i in range(0, len(text), 6):
            out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text[i:i+6]}}})
            time.sleep(0.02)
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    out({"type": "result", "result": text}); sys.exit(0)
out({"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "正在规划实训任务"}]}})
if "ImageGen" in prompt and "生成图片" in prompt:
    out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "ImageGen", "input": {"prompt": "实训海报"}}]}})
    pathlib.Path("实训安全海报.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
else:
    out({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "实训课件.pptx"}}]}})
    pathlib.Path("实训课件.pptx").write_bytes(b"MOCK")
if "慢任务" in prompt:
    time.sleep(30)
time.sleep(0.3)
out({"type": "result", "result": "已生成实训成果并保存到交付区。"})
'''


class FakeMci:
    def __init__(self):
        self.calls = []
        self._mode = "stopped"

    def open(self, p): self.calls.append(("open", p))
    def play(self): self._mode = "playing"
    def pause(self): self._mode = "paused"
    def resume(self): self._mode = "playing"
    def stop(self): self._mode = "stopped"
    def mode(self): return self._mode
    def set_volume(self, v): self.calls.append(("vol", v))


def make_core(tmp: Path, cfg) -> core_service.Core:
    paths = Paths(cfg)
    paths.desktop, paths.materials, paths.delivery, paths.fallback = tmp / "desk", tmp / "desk" / "素材", tmp / "desk" / "成品", tmp / "fb"
    for d in (paths.desktop, paths.materials, paths.delivery, paths.fallback):
        d.mkdir(parents=True, exist_ok=True)
    cfg = json.loads(json.dumps(cfg))
    cfg["music_dirs"] = [str(tmp / "music")]
    cfg["email"]["contacts"] = {"我的邮箱": "me@example.com", "专业教研室": "group@example.com"}
    cfg["email"]["sender"], cfg["email"]["auth_code"] = "me@example.com", "x"
    core = core_service.Core(cfg, base_dir=tmp, history_path=tmp / "history.json", paths=paths, enable_hud=False, enable_serial=False, enable_tts=False)
    mock_py = tmp / "mock_cli.py"
    mock_py.write_text(MOCK_CLI, encoding="utf-8")
    mock_cmd = tmp / "mock_codebuddy.cmd"
    mock_cmd.write_text(f'@echo off\r\n"{sys.executable}" "{mock_py}" %*\r\n', encoding="mbcs")
    core._cli_cache, core._cli_checked = str(mock_cmd), True
    core.music._backend = FakeMci()
    return core


def verify_core(tmp: Path, cfg) -> core_service.Core:
    core = make_core(tmp, cfg)
    s = core.store
    # 新建文本 + 说话人编号
    txt = core.call_tool("create_text_file", {"content": "1+1=2", "location": "桌面"})
    assert "1+1=2" in txt and (core.paths.desktop / "新建文本.txt").read_text(encoding="utf-8-sig") == "1+1=2", txt

    core.serial.connected = True
    core.device_event("user", "你好小智")
    u1 = s.last_message()
    assert u1["actor_tier"] == "user" and u1["extra"]["speaker_seq"] == 1, u1
    core.device_event("assistant", "你好呀，")
    core.device_event("assistant", "有什么可以帮你？")
    last = s.last_message()
    assert last["role"] == "assistant" and last["actor_tier"] == "xiaozhi" and last["text"] == "你好呀，有什么可以帮你？", last
    n = len(s.get_state_payload()["messages"])
    core.call_tool("sync_qa_to_screen", {"teacher_question": "q", "xiaozhi_answer": "a"})
    assert len(s.get_state_payload()["messages"]) == n
    core.device_event("user", "在桌面新建一个记事本")
    assert s.last_message()["extra"]["speaker_seq"] == 2
    core.call_tool("create_text_file", {"filename": "随记", "content": "abc"})
    card = s.last_message()
    assert card["kind"] == "tool" and card["parent_id"] and card["status"] == "done" and card["actor_tier"] == "xiaozhi", card
    core.serial.connected = False
    sync_ret = core.call_tool("sync_qa_to_screen", {"teacher_question": "什么是二维列表", "xiaozhi_answer": "嵌套列表"})
    assert sync_ret == "OK" and "已同步" not in sync_ret, sync_ret
    assert s.last_message()["text"] == "嵌套列表"
    ok("三方角色(队员/小智总控/大模型)、说话编号递增、串口合并去重与静默问答同步")

    # 搜索 + 发邮件
    (core.paths.materials / "24级软件1班Python实训考核表.xlsx").write_bytes(b"x")
    res = core.call_tool("search_files", {"keyword": "实训考核表", "open_ui": False})
    assert "找到 1 个" in res, res
    mail = core.call_tool("send_email", {"to_alias": "我的邮箱", "attachment": "第1个"})
    sent = core.context["_sent"][-1]
    assert "已发送到我的邮箱" in mail and sent["files"][0].endswith("实训考核表.xlsx"), mail
    bad = core.call_tool("send_email", {"to_alias": "hacker@evil.com"})
    assert "通讯录里没有" in bad
    ok("文件搜索 → 按编号发邮件、陌生收件人拦截")

    # 转 PDF
    from PIL import Image

    Image.new("RGB", (80, 60), (37, 99, 235)).save(core.paths.desktop / "课堂板书.png")
    pdf = core.call_tool("convert_to_pdf", {"file_keyword": "课堂板书"})
    assert (core.paths.desktop / "课堂板书.pdf").exists(), pdf
    (core.paths.desktop / "操作卡A.txt").write_text("a", encoding="utf-8")
    (core.paths.desktop / "操作卡B.txt").write_text("b", encoding="utf-8")
    multi = core.call_tool("convert_to_pdf", {"file_keyword": "操作卡"})
    assert "请告诉我要转第几个" in multi and len(core.context["last_candidates"]) >= 2, multi
    ok("转 PDF（图片直转）、多候选追问")

    # 音乐
    (tmp / "music").mkdir(exist_ok=True)
    (tmp / "music" / "稻香.mp3").write_bytes(b"x")
    (tmp / "music" / "晴天.mp3").write_bytes(b"x")
    r1 = core.call_tool("control_music", {"action": "play", "keyword": "稻香"})
    assert "稻香" in r1 and core.music.state == "playing", r1
    assert "已暂停" in core.call_tool("control_music", {"action": "暂停"})
    assert "已切到下一首" in core.call_tool("control_music", {"action": "next"})
    assert "音量" in core.call_tool("control_music", {"action": "volume", "keyword": "30"}) and core.music.volume == 300
    ok("音乐播放/暂停/切歌/音量")

    # 打开网站（含游戏 autostart）
    core.url = "http://127.0.0.1:18765"
    r = core.call_tool("open_target", {"target": "B站", "query": "Python"})
    assert "已打开网页" in r, r
    ok("打开网站/软件与游戏自动开局参数")

    # 智能体车道 + 阶段进度
    core.router.cli_supported = None
    t1 = core.call_tool("run_workbuddy_task", {"task": "制作Python五子棋实训课件PPT"})
    assert "后台执行" in t1, t1
    job_card = s.last_message()
    assert job_card["actor_tier"] == "model", job_card
    done = wait_until(lambda: (s.get(job_card["id"]) or {}).get("status") in ("done", "error"), 30)
    m = s.get(job_card["id"])
    assert done and m["status"] == "done" and m["extra"].get("progress") == 100 and any(f.endswith("实训课件.pptx") for f in m["files"]), m
    core.router.models_by_id["GLM-5.4"]["cli_id"] = "bad-model"
    core.call_tool("run_workbuddy_task", {"task": "慢任务：做课件PPT"})
    slow = s.last_message()["id"]
    q = core.call_tool("run_workbuddy_task", {"task": "排队任务：分析考核表"})
    assert "前面还有 1 个任务" in q, q
    wait_until(lambda: (s.get(slow) or {}).get("status") == "running", 10)
    wait_until(lambda: any("改用 CLI 默认模型" in x["text"] for x in (s.get(slow) or {}).get("steps", [])), 15)
    stop = core.call_tool("stop_workbuddy_task", {})
    assert "已停止" in stop and "队列里还有 1 个任务" in stop, stop
    wait_until(lambda: (s.get(slow) or {}).get("status") == "stopped", 15)
    wait_until(lambda: core.agent_lane.snapshot()["current"] is None and not core.agent_lane.snapshot()["queued"], 30)
    summary = core.call_tool("get_latest_delivery_summary", {})
    assert "状态：" in summary and "最近完成" in summary, summary

    # 五子棋代码排错 + Python AST 语法质检绿标 + 红绿 Diff 提取
    import generate_sample_data

    (tmp / "sample").mkdir(exist_ok=True)
    buggy_py, fixed_py = generate_sample_data.build_demo_gomoku_scripts(tmp / "sample", core.paths.materials, core.paths.fallback)
    assert buggy_py.exists() and fixed_py.exists()
    q_badges = job_manager.inspect_deliverables([fixed_py])
    assert q_badges and q_badges[0]["ok"] is True and "AST" in q_badges[0]["badge"], q_badges
    os.environ["XZ_GOMOKU_FAST_TEST"] = "1"
    try:
        g_ret = core.call_tool("run_workbuddy_task", {"task": "诊断并修复素材里的五子棋代码斜线不判胜Bug，修好后打开运行"})
        assert "后台执行" in g_ret, g_ret
        g_card = s.last_message()["id"]
        assert wait_until(lambda: (s.get(g_card) or {}).get("status") in ("done", "error"), 15)
        gm = s.get(g_card)
        assert gm["status"] == "done", gm
        assert gm["extra"].get("quality") and gm["extra"]["quality"][0]["ok"] is True, gm["extra"]
        diff_txt = gm["extra"].get("code_diff") or ""
        assert "round(" in diff_txt and "(1, -1)" in diff_txt, diff_txt
        assert any(f.endswith(".py") for f in gm["files"]), gm["files"]
    finally:
        os.environ.pop("XZ_GOMOKU_FAST_TEST", None)
    ok("WorkBuddy 车道：实时阶段进度、排队/停止/降级、五子棋排错红绿 Diff 与 Python AST 质检")

    # 生图
    core.call_tool("generate_image", {"prompt": "实训安全海报", "style": "卡通"})
    img_card = s.last_message()["id"]
    wait_until(lambda: (s.get(img_card) or {}).get("status") in ("done", "error"), 30)
    mi = s.get(img_card)
    assert mi["status"] == "done" and any(f.endswith(".png") for f in mi["files"]), mi
    ok("文生图任务")

    # 文本车道 + 修复后的短文本即时润色正文校验
    core.call_tool("write_document", {"doc_type": "邮件", "topic": "Python实训总结"})
    doc_id = s.last_message()["id"]
    wait_until(lambda: (s.get(doc_id) or {}).get("status") == "done", 30)
    d = s.get(doc_id)
    assert d["kind"] == "doc" and "各位导师" in d["text"] and d["extra"].get("is_mail"), d
    core.call_tool("send_email", {"to_alias": "专业教研室", "body": "刚才的草稿"})
    sent = core.context["_sent"][-1]
    assert sent["to"] == "group@example.com" and sent["subject"] == "Python实训总结", sent
    p1 = core.call_tool("polish_text", {"mode": "润色", "text": "今天学了五子棋", "polished": "今天我们系统学习了五子棋二维棋盘建模。"})
    last_pol = s.last_message()
    assert "剪贴板" in p1 and core.context["_clipboard"].startswith("今天我们")
    assert last_pol["text"] == "今天我们系统学习了五子棋二维棋盘建模。" and last_pol["status"] == "done", last_pol
    core.call_tool("polish_text", {"mode": "扩写", "source": "刚才的草稿"})
    pol = s.last_message()["id"]
    wait_until(lambda: (s.get(pol) or {}).get("status") == "done", 30)
    assert s.get(pol)["extra"].get("original"), s.get(pol)
    ok("文本车道：短文本即时润色正文保留、流式起草与草稿发信")

    verify_catch_all(core)
    verify_classroom_and_stats(core)
    return core


# ------------------------------------------------------------------------------------------ 万能兜底
def verify_catch_all(core: core_service.Core) -> None:
    s = core.store
    spoken: list[str] = []
    core.announce = spoken.append
    core.cfg.setdefault("catch_all", {})["wait_seconds"] = 2
    hy4f = core.router.models_by_id["Hy4 flash"]
    fast = core.call_tool("ask_workbuddy", {"request": "帮我看看C盘还剩多少空间"})
    assert "120GB" in fast and "**" not in fast and not spoken, (fast, spoken)
    slow = core.call_tool("ask_workbuddy", {"request": "慢请求：整理一下桌面"})
    assert "交给电脑上的 WorkBuddy" in slow and not spoken, slow
    slow_card = s.last_message()["id"]
    assert wait_until(lambda: spoken, 15), "慢请求完成后应播报"
    assert len(spoken) == 1 and "120GB" in spoken[0] and s.get(slow_card)["status"] == "done", spoken
    hy4f["cli_id"] = "bad-model"
    r3 = core.call_tool("ask_workbuddy", {"request": "生成文件：列个清单"})
    c3 = s.get(s.last_message()["id"])
    steps = " | ".join(x["text"] for x in c3["steps"])
    assert "120GB" in r3 and "改用备选 Hy4" in steps and "生成了 1 个文件" in r3, (r3, steps)
    hy4f["cli_id"] = "hy4-flash"
    r4 = core.call_tool("ask_workbuddy", {"request": "未登录测试"})
    assert "扫码" in r4 and core.cli_auth is False, r4
    core.call_tool("ask_workbuddy", {"request": "你好"})
    assert core.cli_auth is True
    core.handle_send("今天是农历几号")
    assert s.last_message()["extra"].get("tool") == "ask_workbuddy"
    ok("万能兜底：快答直说、慢活播报不重复、Hy4 flash→Hy4、未登录提示")


# ------------------------------------------------------------------------------------------ 课堂 / 平时分回写 / 战报
def verify_classroom_and_stats(core: core_service.Core) -> None:
    assert parse_cn_int("十二") == 12 and parse_cn_int("两个") == 2 and parse_cn_int("4组") == 4
    assert parse_duration("半分钟") == 30 and parse_duration("90秒") == 90 and parse_duration("一分半") == 90
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["学号", "姓名", "平时表现分", "课堂加分累计"])
    names = ["陈思语", "林子轩", "张雨桐", "王浩然", "刘梓涵", "黄俊杰", "周诗琪"]
    for i, n in enumerate(names, 1):
        ws.append([i, n, 85, 0])
    roster_path = core.paths.materials / "花名册.xlsx"
    wb.save(roster_path)
    wb.close()

    picked = []
    for _ in range(7):
        r = core.call_tool("classroom_tool", {"action": "点名"})
        assert r.startswith("点到了"), r
        picked += core.classroom.state["names"]
    assert sorted(picked) == sorted(names), picked
    two = core.call_tool("classroom_tool", {"action": "点名", "value": "2"})
    assert len(core.classroom.state["names"]) == 2, two
    g = core.call_tool("classroom_tool", {"action": "把24级软件1班分成3组"})
    sizes = sorted(len(x) for x in core.classroom.state["groups"])
    assert sizes == [2, 2, 3] and "3 组" in g, (g, sizes)

    # 平时分加减与 Excel 真实回写
    sc1 = core.call_tool("classroom_tool", {"action": "加分", "value": "陈思语 5"})
    assert "+5" in sc1 and "花名册.xlsx" in core.classroom.state["excel_files"], sc1
    sc2 = core.call_tool("classroom_tool", {"action": "加分", "value": "第2组 3"})
    assert "+3" in sc2, sc2
    lb = core.call_tool("classroom_tool", {"action": "积分榜"})
    assert "排行榜" in lb and core.classroom.state["leaderboard"][0]["score"] >= 88, lb
    wb2 = openpyxl.load_workbook(roster_path, data_only=True)
    rows = list(wb2.active.iter_rows(values_only=True))
    wb2.close()
    chen = next(r for r in rows if r[1] == "陈思语")
    assert chen[2] >= 90 and chen[3] >= 5, chen

    spoken: list[str] = []
    core.classroom.announce = spoken.append
    core.classroom.countdown(1)
    assert wait_until(lambda: spoken, 5) and spoken[0] == "倒计时结束，时间到！"
    t = core.call_tool("classroom_tool", {"action": "倒计时", "value": "半分钟"})
    assert "30秒" in t, t
    assert "取消" in core.call_tool("classroom_tool", {"action": "取消倒计时"})
    ok("课堂互动：无量词点名、含班级分组、半分钟倒计时、平时分真实回写 Excel 与排行榜")

    st = core.stats.snapshot()
    assert st["calls"] >= 20 and st["minutes"] > 30 and st["tools"]["classroom_tool"] >= 10, st
    assert st["model_share"] and abs(sum(x["pct"] for x in st["model_share"]) - 100) <= 2, st["model_share"]
    gal = core.gallery(9)
    assert gal and gal[0]["mtime"] and any(x["image"] for x in gal) and len(gal) <= 9, gal
    rep_txt = core.call_tool("get_latest_delivery_summary", {"generate_report": True})
    rep_msg = core.store.last_message()
    assert "任务执行战报" in rep_txt and rep_msg["files"] and rep_msg["files"][0].endswith(".html"), (rep_txt, rep_msg)
    assert rep_msg["extra"].get("battle_report", {}).get("calls", 0) >= 20, rep_msg["extra"]
    q_xlsx = job_manager.inspect_deliverables([roster_path])
    assert q_xlsx and q_xlsx[0]["ok"] is True and "Excel" in q_xlsx[0]["badge"], q_xlsx
    ok("一句话执行战报导出、Excel 表头质检绿标与成果画廊")


def verify_folders_and_archive(tmp: Path, cfg) -> None:
    paths = Paths(cfg)
    assert paths.delivery.name == "成品" and paths.materials.name == "素材" and paths.root.name == "小智AI"
    desk = tmp / "desk"
    old_m, old_d = desk / "教学原始素材", desk / "AI教学成果交付区"
    old_m.mkdir(parents=True)
    old_d.mkdir(parents=True)
    (old_m / "成绩单.xlsx").write_text("a", encoding="utf-8")
    (old_d / "旧成果.png").write_text("b", encoding="utf-8")
    paths.desktop, paths.materials, paths.delivery = desk, desk / "小智AI" / "素材", desk / "小智AI" / "成品"
    paths.ensure()
    moved = paths.migrate_legacy_dirs()
    assert sorted(moved) == ["成绩单.xlsx", "旧成果.png"], moved

    store = ConversationStore(tmp / "h.json", max_messages=5)
    store.set_archive_dir(paths.archive)
    for i in range(7):
        store.add_message(role="user" if i % 2 == 0 else "assistant", source="voice", text=f"第{i}句")
    auto = list(paths.archive.glob("*_自动存档.json"))
    assert auto and json.loads(auto[0].read_text(encoding="utf-8"))["count"] == 2, auto
    info = store.archive()
    assert info and info["count"] == 5, info
    store.add_message(role="user", source="web", text="新会话第一句")
    back = store.restore(info["id"])
    msgs = store.get_state_payload()["messages"]
    assert back and back["saved_current"] and [m["text"] for m in msgs][-1] == "第6句", back
    assert store.restore("../evil") is None and store.export_md("..\\x") is None
    ok("目录迁移、超上限自动存档、存档/恢复与路径防护")


# ------------------------------------------------------------------------------------------ 6 Web + V5 API + MCP
def verify_web_and_mcp(core: core_service.Core, tmp: Path) -> None:
    app = create_web_app(core, core.token)
    url, server = start_web_server(app, preferred_port=18765)
    core.url = url
    try:
        assert wait_until(lambda: requests.get(url, timeout=1).status_code == 200 if _alive(url) else None, 10)
        html = requests.get(url, timeout=2).text
        assert core.token in html and "/static/app.js" in html and 'id="stagePane"' in html and 'id="stageShowcase"' in html
        assert requests.get(f"{url}/api/state", timeout=2).status_code == 403
        assert requests.get(f"{url}/api/state", headers={"X-XZ-Token": core.token, "Host": "evil.example"}, timeout=2).status_code == 403
        H = {"X-XZ-Token": core.token}
        st = requests.get(f"{url}/api/state", headers=H, timeout=2).json()
        assert st["type"] == "full" and st["meta"]["contacts"] == ["我的邮箱", "专业教研室"]
        assert requests.get(f"{url}/static/app.js", timeout=2).status_code == 200
        g_html = requests.get(f"{url}/game?autostart=1", timeout=2).text
        assert "高职实训技能闯关" in g_html and "parseVoiceChoice" in g_html and "(?:选|选择|我选|答案是" in g_html
        qz = requests.get(f"{url}/api/quiz", headers=H, timeout=2).json()
        assert qz["ok"] and len(qz["quiz"]["levels"]) >= 3, qz

        r = requests.post(f"{url}/api/send", json={"task": "在交付区新建一个txt叫网页测试，内容是hello"}, headers=H, timeout=5).json()
        assert r["ok"] and (core.paths.delivery / "网页测试.txt").exists(), r

        # 编辑重造 API（验证自动存档分支 + 截断 + 重跑）
        target_msg = next(m for m in reversed(core.store.get_state_payload()["messages"]) if m["role"] == "user")
        arc_before = len(core.store.list_archives(20))
        reg = requests.post(f"{url}/api/chat/regenerate", json={"id": target_msg["id"], "text": "在桌面新建一个txt叫重造测试，内容是v5"}, headers=H, timeout=5).json()
        assert reg["ok"] and len(core.store.list_archives(20)) > arc_before, reg
        assert wait_until(lambda: (core.paths.desktop / "重造测试.txt").exists(), 8), "重造后应生成新文件"

        # 热更新设置 API
        s_res = requests.post(f"{url}/api/settings", json={"catch_all": {"wait_seconds": 8}}, headers=H, timeout=3).json()
        assert s_res["ok"] and core.cfg["catch_all"]["wait_seconds"] == 8
        u_res = requests.post(f"{url}/api/users/active", json={"id": "user2"}, headers=H, timeout=3).json()
        assert u_res["ok"] and core.active_user()["id"] == "user2"
        requests.post(f"{url}/api/users/active", json={"id": "user1"}, headers=H, timeout=3)

        # SSE 增量推送
        ver = core.store.get_state_payload()["version"]
        with requests.get(f"{url}/api/events", params={"token": core.token, "since": ver}, stream=True, timeout=5) as resp:
            core.store.add_message(role="user", source="voice", text="SSE增量测试")
            for line in resp.iter_lines(decode_unicode=True):
                if line and line.startswith("data:"):
                    payload = json.loads(line[5:])
                    if payload["type"] == "delta" and any(m["text"] == "SSE增量测试" for m in payload["messages"]):
                        assert "models" not in payload["meta"], "delta 包应省去静态 models 列表"
                        break
        ok("现代网页：鉴权、高职闯关题库、编辑重造、热更新设置、SSE 瘦身增量推送")

        os.environ["XZ_CORE_URL"], os.environ["XZ_CORE_TOKEN"] = url, core.token
        before = len(core.store.get_state_payload()["messages"])
        asyncio.run(_mcp_round("第一次"))
        asyncio.run(_mcp_round("重连后"))
        assert len(core.store.get_state_payload()["messages"]) > before and core.url == url
        ok("MCP 薄桥：17 个工具在线、断线重连不丢历史与端口")
    finally:
        server.should_exit = True
    assert wait_until(lambda: not _alive(url), 10)
    from web_console import make_server

    url2, server2 = make_server(app, int(url.rsplit(":", 1)[1]))
    assert url2 == url, (url, url2)
    for s in server2.xz_sockets or []:
        s.close()
    ok("核心重启后端口不漂移")


def _alive(url: str) -> bool:
    try:
        requests.get(url, timeout=0.5)
        return True
    except Exception:
        return False


async def _mcp_round(tag: str) -> None:
    env = dict(os.environ)
    params = StdioServerParameters(command=sys.executable, args=[str(BASE_DIR / "mcp_bridge.py")], env=env, cwd=str(BASE_DIR))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name: t for t in (await session.list_tools()).tools}
            expected = {
                "run_workbuddy_task", "stop_workbuddy_task", "switch_workbuddy_model", "list_workbuddy_models",
                "get_latest_delivery_summary", "sync_qa_to_screen", "create_text_file", "control_music", "convert_to_pdf",
                "open_target", "search_files", "send_email", "write_document", "polish_text", "generate_image",
                "ask_workbuddy", "classroom_tool",
            }
            assert expected == set(tools), set(tools) ^ expected
            res = await session.call_tool("create_text_file", {"filename": f"MCP{tag}", "content": "1+1=2"})
            assert "1+1=2" in res.content[0].text, res
            res = await session.call_tool("classroom_tool", {"action": "分组", "value": "2组"})
            assert "分成 2 组" in res.content[0].text, res


def verify_office(tmp: Path) -> None:
    from local_tools import office_convert
    import generate_sample_data

    suites = office_convert.available_suites()
    if not suites["writer"]:
        print("  - 未检测到 Word/WPS，跳过真实转换")
        return
    src = tmp / "五子棋实训操作手册.docx"
    generate_sample_data.build_demo_docx(src)
    out, app = office_convert.convert(src, tmp / "五子棋实训操作手册.pdf", "pdf")
    assert out.exists() and out.stat().st_size > 500
    ok(f"真实转 PDF：{app} 把 docx 转成了 PDF（{out.stat().st_size} 字节）")


def main() -> int:
    cfg = load_config()
    tmp = Path(tempfile.mkdtemp(prefix="xz_v50_verify_"))
    print("小智 V5.0 全链路自检开始：", tmp)
    try:
        verify_router(cfg)
        verify_serial_parser()
        (tmp / "pure").mkdir()
        verify_pure_tools(tmp / "pure", cfg)
        verify_intents()
        verify_folders_and_archive(tmp / "fold", cfg)
        core = verify_core(tmp / "core", cfg)
        verify_web_and_mcp(core, tmp)
        if "--office" in sys.argv:
            verify_office(tmp)
    finally:
        time.sleep(0.5)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"ALL_CHECKS_PASSED（{len(PASSED)} 组）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""小智 MCP 薄桥：只定义工具与中文说明，实际执行全部转发给常驻核心服务（core_service.py）。

mcp_pipe.py 每次 WebSocket 断线重连都会重启本进程——它不持有任何状态，所以网页、历史和正在跑的任务都不受影响。
"""
import json
import logging
import sys
import urllib.error
import urllib.request

for _stream_name in ("stdin", "stdout"):
    _s = getattr(sys, _stream_name, None)
    if _s is not None and hasattr(_s, "reconfigure"):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="[%(asctime)s][BRIDGE][%(levelname)s] %(message)s")
logger = logging.getLogger("mcp_bridge")

try:
    from mcp.server.mcpserver import MCPServer as FastMCP
except ImportError:
    from mcp.server.fastmcp import FastMCP

from xz_common import core_endpoint, load_config

mcp = FastMCP("Xiaozhi-WorkBuddy-Competition")


def _call(name: str, args: dict, timeout: float = 25.0) -> str:
    url, token = core_endpoint()
    if not url:
        return "电脑端核心服务还没有启动，请在竞赛控制台点击“启动竞赛语音服务”。"
    req = urllib.request.Request(
        f"{url}/api/tool/{name}",
        data=json.dumps({"args": args, "source": "voice"}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-XZ-Token": token},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8")).get("text", "已完成。")
    except urllib.error.URLError as exc:
        logger.warning("调用核心服务失败：%s", exc)
        return "电脑端核心服务没有响应，请检查竞赛控制台是否在运行。"
    except Exception as exc:  # noqa: BLE001
        logger.warning("调用核心服务异常：%s", exc)
        return f"执行时出了点问题：{exc}"


# ---------------------------------------------------------------------------- 慢车道：WorkBuddy 智能体
@mcp.tool()
def run_workbuddy_task(task: str, preferred_model: str = "") -> str:
    """派发需要多步骤完成的复杂教学任务给电脑上的 WorkBuddy 智能体后台执行（成绩分析画图表、做课件PPT、整理教案讲义试卷、爬取数据等），屏幕实时显示进度，完成后自动弹出成果并用电脑播报。
    简单操作（新建文本、放歌、转PDF、打开网站、找文件、发邮件、起草/润色文字、生成图片、点名计时）请改用对应的专用工具，速度快得多；其他零散请求用 ask_workbuddy。
    参数 task：老师的完整任务描述（尽量保留原话）。preferred_model：仅当老师这句话明确点名某个模型时填写，否则留空。"""
    return _call("run_workbuddy_task", {"task": task, "preferred_model": preferred_model})


@mcp.tool()
def stop_workbuddy_task(clear_queue: bool = False) -> str:
    """老师说“停止任务 / 取消 / 别做了”时立即停止正在执行的后台任务。说“清空任务队列 / 全部取消”时 clear_queue 填 true。"""
    return _call("stop_workbuddy_task", {"clear_queue": clear_queue})


@mcp.tool()
def switch_workbuddy_model(model_name: str) -> str:
    """切换并锁定 WorkBuddy 使用的大模型，或恢复“按任务自动匹配”。支持：Hy4 flash、Hy4、DeepSeek-V4.1-Flash、GLM-5.3-Flash、GLM-5.3-FlashX、GLM-5.4、Kimi-K2.5、MiniMax-M3、MiniMax-M3.1-Flash、MiniMax-M4、Xiaomi MiMo-V2.6-Pro、Step-5、Space-Bunny，以及“自动匹配”。"""
    return _call("switch_workbuddy_model", {"model_name": model_name})


@mcp.tool()
def list_workbuddy_models() -> str:
    """列出 WorkBuddy 已接入的全部模型和当前路由模式。"""
    return _call("list_workbuddy_models", {})


@mcp.tool()
def get_latest_delivery_summary(generate_report: bool = False) -> str:
    """问“做好了吗 / 进度怎么样 / 刚才的结果怎么样”时调用，返回正在执行、排队中和最近完成的任务及交付文件。
    若用户明确要求“生成/汇总任务执行战报 / 运行总结报告”，将 generate_report 填 true，会在屏幕上弹出完整可视化战报并导出 HTML 文件。"""
    return _call("get_latest_delivery_summary", {"generate_report": generate_report})


@mcp.tool()
def sync_qa_to_screen(teacher_question: str, xiaozhi_answer: str) -> str:
    """把普通问答同步显示到电脑网页工作台（未连接 USB 串口镜像时使用）。teacher_question：用户原话；xiaozhi_answer：你的回答要点。返回 OK 后请静默结束，不要口头播报“已同步”。"""
    return _call("sync_qa_to_screen", {"teacher_question": teacher_question, "xiaozhi_answer": xiaozhi_answer})


# ---------------------------------------------------------------------------- 快车道：本地秒级工具
@mcp.tool()
def create_text_file(filename: str = "", content: str = "", location: str = "桌面") -> str:
    """在电脑上新建文本文件并写入内容，写完自动用记事本打开。例如“在桌面新建一个txt，里面写1+1=2”→ content="1+1=2"。
    filename：文件名（可省略，自动补 .txt）；content：要写入的完整内容；location：桌面 / 成品 / 素材（成品、素材是桌面“小智AI”文件夹里的子文件夹）。"""
    return _call("create_text_file", {"filename": filename, "content": content, "location": location})


@mcp.tool()
def control_music(action: str = "play", keyword: str = "") -> str:
    """在电脑上放音乐和控制播放。action 取值：play（播放，keyword 填歌名/歌手，随便放一首则留空）、pause、resume、stop、next、prev、volume_up、volume_down、volume（keyword 填 0-100 的数字）。"""
    return _call("control_music", {"action": action, "keyword": keyword})


@mcp.tool()
def convert_to_pdf(file_keyword: str) -> str:
    """把桌面（或 小智AI 文件夹里的 成品、素材）上的 Word/Excel/PPT/文本/图片文件转换成 PDF 并打开。file_keyword：老师说的文件名关键词，如“期末复习提纲”；
    若上一步列出了多个候选文件，老师说“第二个”时直接填“第二个”；说“刚才那个”时填“刚才的成果”。"""
    return _call("convert_to_pdf", {"file_keyword": file_keyword})


@mcp.tool()
def open_target(target: str, query: str = "") -> str:
    """打开网站、网址、网页小游戏或电脑软件。target：网站名（百度、B站、中国大学MOOC、学习通、课堂游戏等）、网址（如 www.baidu.com）、
    或软件名（记事本、计算器、画图、WPS）、或文件夹（桌面、小智AI、成品、素材、会话存档）。query：如果老师要在该网站搜索内容，填搜索词。"""
    return _call("open_target", {"target": target, "query": query})


@mcp.tool()
def search_files(keyword: str, open_ui: bool = True) -> str:
    """用电脑上的 Everything 搜索文件（没装则扫描桌面、文档、下载目录），结果编号显示在屏幕上，之后老师可说“把第N个发到邮箱/转成PDF”。keyword：文件名关键词。"""
    return _call("search_files", {"keyword": keyword, "open_ui": open_ui})


@mcp.tool()
def send_email(to_alias: str = "我的邮箱", subject: str = "", body: str = "", attachment: str = "") -> str:
    """用电脑本地邮箱发送邮件。to_alias：通讯录里的称呼，如“我的邮箱”“教研组”（只能发给通讯录里的人）。
    attachment：附件，可填“第N个”（上次搜索结果编号）、“刚才的成果”、或文件名关键词，不需要附件就留空。
    body：正文；如果要发送刚才起草好的邮件，body 填“刚才的草稿”，subject 留空。"""
    return _call("send_email", {"to_alias": to_alias, "subject": subject, "body": body, "attachment": attachment})


# ---------------------------------------------------------------------------- 文本车道 & 生图
@mcp.tool()
def write_document(doc_type: str = "文稿", topic: str = "", requirements: str = "", length: str = "") -> str:
    """根据老师口述起草长文：邮件、通知、教案、总结、报告、讲话稿、申报书等。正文实时显示在屏幕上并保存到桌面“小智AI/成品”（md + docx），邮件可随后用 send_email 发送。
    doc_type：文稿类型；topic：主题；requirements：老师提到的具体要求（对象、要点、语气等）；length：篇幅，如“800字”。"""
    return _call("write_document", {"doc_type": doc_type, "topic": topic, "requirements": requirements, "length": length})


@mcp.tool()
def polish_text(mode: str = "润色", text: str = "", source: str = "", polished: str = "") -> str:
    """即时润色/扩写/缩写/改正式/改口语/翻译/纠错一段文字，结果显示在屏幕上并复制到剪贴板。
    text：老师口述的原文；source：原文来源，可填“剪贴板”“刚才的草稿”或文件名；
    polished：如果原文在200字以内，请你自己先改好，把结果填在这里（会立即显示，无需等待）。"""
    return _call("polish_text", {"mode": mode, "text": text, "source": source, "polished": polished})


@mcp.tool()
def generate_image(prompt: str, style: str = "", size: str = "") -> str:
    """用 WorkBuddy 内置的文生图模型生成图片（插画、海报、课件配图、头像等），画好后自动弹出并显示在屏幕上。
    prompt：画面描述（尽量具体）；style：风格，如“水彩”“扁平插画”“写实”；size：比例，如“16:9”“1:1”。"""
    return _call("generate_image", {"prompt": prompt, "style": style, "size": size})


# ---------------------------------------------------------------------------- 课堂互动 & 万能兜底
@mcp.tool()
def classroom_tool(action: str, value: str = "") -> str:
    """课堂互动与平时分管理，结果用大字显示在电脑屏幕上：随机点名（一轮内不重复）、倒计时、随机分组、平时分加减（自动回写实训考核Excel）、积分榜。
    action：“点名”“倒计时”“分组”“取消倒计时”“加分”“扣分”“积分榜”之一；
    value：点名填人数如“2个”（默认1个），倒计时填时长如“3分钟”“90秒”“半分钟”，分组填组数如“4组”，加减分填对象和分值如“陈思语 5”“第2组 3”“刚才的同学 5”。"""
    return _call("classroom_tool", {"action": action, "value": value})


def _catch_all_wait() -> float:
    try:
        return float((load_config().get("catch_all", {}) or {}).get("wait_seconds", 12))
    except Exception:  # noqa: BLE001
        return 12.0


@mcp.tool()
def ask_workbuddy(request: str) -> str:
    """万能兜底：凡是其他工具做不了、或你没把握能做的请求（查电脑信息如磁盘空间/IP/系统版本、计算换算、查资料、写代码、处理或整理文件、
    任何电脑上的操作……），一律调用本工具，把老师的原话交给电脑上的 WorkBuddy 智能体去理解、回答和完成，绝不要回复“无法执行”“做不到”。
    返回内容就是答案或进度，请直接用口语转述给老师。request：老师的原话（尽量完整保留）。"""
    return _call("ask_workbuddy", {"request": request}, timeout=_catch_all_wait() + 8)


if __name__ == "__main__":
    mcp.run(transport="stdio")

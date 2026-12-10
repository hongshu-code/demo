"""文本车道：口述草拟长文/实训工单/邮件、润色扩写。调用 CLI 纯文本模式（禁用所有工具），正文边生成边推到网页。"""
import html
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from job_manager import Job, build_child_env, run_with_fallbacks

POLISH_MODES = {
    "润色": "在不改变原意的前提下润色，使语言更通顺、专业、得体",
    "扩写": "在保持原意和风格的基础上扩写，补充细节、论据和例子，篇幅扩充到原文的2到3倍",
    "缩写": "压缩精简为原文三分之一左右的篇幅，保留核心信息",
    "正式": "改写成正式的公文/书面语风格",
    "口语": "改写成亲切自然的口语风格，适合课堂讲解",
    "翻译": "翻译成地道的英文（若原文是英文则翻译成中文）",
    "纠错": "只修正错别字、标点和语病，其他保持不变",
}


def normalize_mode(mode: str) -> str:
    m = (mode or "").strip()
    for key in POLISH_MODES:
        if key in m:
            return key
    if any(k in m for k in ("英文", "英语", "translate")):
        return "翻译"
    if any(k in m for k in ("书面", "公文")):
        return "正式"
    if any(k in m for k in ("精简", "压缩", "简短")):
        return "缩写"
    if any(k in m for k in ("丰富", "展开", "详细")):
        return "扩写"
    return "润色"


def build_doc_prompt(doc_type: str, topic: str, requirements: str, length: str) -> str:
    dt = doc_type.strip() or "文稿"
    parts = [
        "你是一位专业的技术文档与项目文稿写作助手。",
        f"请直接写一篇{dt}。主题：{topic.strip() or '（未说明，请根据类型合理拟定）'}。",
    ]
    if requirements.strip():
        parts.append(f"具体要求：{requirements.strip()}。")
    if length.strip():
        parts.append(f"篇幅：约{length.strip()}。")
    if "邮件" in dt or "信" in dt:
        parts.append("第一行必须写“主题：xxx”，空一行后写正文，正文包含称呼、正文与落款，落款用“项目实训团队”占位。")
    else:
        parts.append("使用 Markdown 排版：一级标题写题目，合理使用二级标题、列表和加粗。")
    parts.append("只输出正文本身，不要任何解释、前言或“好的”，不要调用任何工具，不要创建文件。")
    return "".join(parts)


def build_polish_prompt(mode: str, text: str) -> str:
    key = normalize_mode(mode)
    return (
        f"请对下面这段文字进行“{key}”：{POLISH_MODES[key]}。"
        "只输出处理后的文字本身，不要解释，不要加引号，不要调用任何工具。\n\n原文：\n" + text.strip()
    )


def text_cli_variants(cli: str, prompt: str, cli_model: Optional[str]) -> list[tuple[str, list[str]]]:
    model_args = ["--model", cli_model] if cli_model else []
    full = [
        cli,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
        "--no-session-persistence",
        *model_args,
    ]
    v2 = [cli, "-p", prompt, "--output-format", "stream-json", "--verbose", *model_args]
    v3 = [cli, "-p", prompt, "--output-format", "stream-json", "--verbose"]
    v4 = [cli, "-p", prompt]
    variants = [("流式纯文本模式", full), ("兼容参数重试（关闭增量输出）", v2)]
    if model_args:
        variants.append(("模型不可用，改用 CLI 默认模型重试", v3))
    variants.append(("最简参数重试", v4))
    return variants


def parse_email_draft(text: str) -> tuple[str, str]:
    t = (text or "").strip()
    m = re.match(r"^\s*(?:#+\s*)?(?:\*\*)?(?:邮件)?主题(?:\*\*)?\s*[:：]\s*(.+?)\s*(?:\n|$)", t)
    if m:
        return m.group(1).strip(" *"), t[m.end() :].strip()
    first = t.splitlines()[0].lstrip("# ").strip() if t else ""
    return (first[:40] or "邮件"), t


def safe_title(s: str, default: str = "文稿") -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t#*]', "", s or "").strip()
    return s[:24] or default


def md_to_html(md: str, title: str) -> str:
    """极简 Markdown → HTML（用于交给 Word/WPS 另存为 docx）。"""
    out = [
        f"<html><head><meta charset='utf-8'><title>{html.escape(title)}</title>",
        "<style>body{font-family:'Microsoft YaHei',SimSun;font-size:12pt;line-height:1.7}"
        "table{border-collapse:collapse}td,th{border:1px solid #999;padding:4px 8px}</style></head><body>",
    ]
    in_list = None
    table_rows: list[list[str]] = []

    def inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
        return s

    def flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            rows = [r for r in table_rows if not all(re.fullmatch(r":?-{2,}:?", c.strip()) for c in r)]
            out.append("<table>" + "".join("<tr>" + "".join(f"<td>{inline(c.strip())}</td>" for c in r) + "</tr>" for r in rows) + "</table>")
            table_rows = []

    for line in md.splitlines():
        s = line.rstrip()
        if s.strip().startswith("|") and s.strip().endswith("|"):
            table_rows.append(s.strip().strip("|").split("|"))
            continue
        flush_table()
        m = re.match(r"^(#{1,6})\s+(.*)", s)
        lm = re.match(r"^\s*([-*+]|\d+[.)])\s+(.*)", s)
        if lm:
            tag = "ol" if lm.group(1)[0].isdigit() else "ul"
            if in_list != tag:
                if in_list:
                    out.append(f"</{in_list}>")
                out.append(f"<{tag}>")
                in_list = tag
            out.append(f"<li>{inline(lm.group(2))}</li>")
            continue
        if in_list:
            out.append(f"</{in_list}>")
            in_list = None
        if m:
            lv = len(m.group(1))
            out.append(f"<h{lv}>{inline(m.group(2))}</h{lv}>")
        elif s.strip():
            out.append(f"<p>{inline(s)}</p>")
    flush_table()
    if in_list:
        out.append(f"</{in_list}>")
    out.append("</body></html>")
    return "\n".join(out)


def run_text_job(job: Job, core: Any) -> None:
    """job.payload: {mode: doc|polish, prompt, title, doc_type, original}"""
    p = job.payload
    store = core.store
    cli = core.cli_exe()
    card = job.card_id
    if not cli:
        job.status = "error"
        job.summary = "未检测到 CodeBuddy 命令行工具，无法生成文本"
        store.complete_message(card, "error", job.summary)
        return
    model = core.router.model_for_lane("polish" if p["mode"] == "polish" else "document")
    cli_model, note = core.router.cli_model_id(model)
    job.model_id = model["id"]
    core.stats.record_model(model["id"])
    store.update_message(
        card,
        model=model["id"],
        actor_tier="model",
        status="running",
        text="",
        extra={"stage": "boot", "stage_label": f"正在用 {model['id']} 构思…", "progress": 15},
    )
    if note:
        store.append_step(card, "ℹ️ " + note)
    store.append_step(card, f"✍️ 正在用 {model['id']} 生成…")

    tmp_cwd = core.base_dir / ".text_lane_tmp"
    tmp_cwd.mkdir(exist_ok=True)

    def on_delta(chunk: str) -> None:
        store.append_text(card, chunk)

    def on_progress(stage: str, stage_label: str, progress: int, _live: str) -> None:
        store.update_message(card, extra={"stage": stage, "stage_label": stage_label, "progress": progress})
        core.text_lane._on_change()

    def on_retry() -> None:
        store.update_message(card, text="", extra={"stage": "boot", "stage_label": "切换参数重试中…", "progress": 15})

    res = run_with_fallbacks(
        text_cli_variants(cli, p["prompt"], cli_model),
        tmp_cwd,
        build_child_env(core.cfg),
        int(core.cfg.get("text_lane", {}).get("timeout_seconds", 300)),
        job,
        on_step=lambda s: store.append_step(card, s) if not s.startswith("✍️") else None,
        on_delta=on_delta,
        on_progress=on_progress,
        on_retry=on_retry,
    )
    if job.stop_event.is_set():
        job.status = "stopped"
        job.summary = "已手动停止"
        store.complete_message(card, "stopped", res.full_text or "⏹️ 已停止", stage="stopped", stage_label="已手动停止")
        return
    if res.auth_required:
        if core.cli_auth is not False:
            core.cli_auth = False
            store.notify_meta_changed()
        job.status = "error"
        job.summary = "WorkBuddy 命令行还没登录：请在小智控制台点「🔑 一键唤起扫码登录」扫一次码，之后就能用了。"
        store.complete_message(card, "error", "🔑 " + job.summary, stage="error", stage_label="需要扫码登录")
        core.announce("WorkBuddy 还没登录，请在控制台扫码登录一下。")
        return
    if res.rc == 0 and core.cli_auth is not True:
        core.cli_auth = True
        store.notify_meta_changed()
    text = res.full_text
    if res.rc != 0 or not text:
        job.status = "error"
        job.summary = "生成失败：" + (res.summary[-200:] or f"返回码 {res.rc}")
        store.complete_message(card, "error", job.summary, stage="error", stage_label="生成失败")
        core.announce("文本生成没有成功，请看屏幕上的提示。")
        return

    title = safe_title(p.get("title") or "文稿")
    stamp = datetime.now().strftime("%H%M%S")
    files: list[str] = []
    extra: dict[str, Any] = {"markdown": True, "chars": len(text), "stage": "done", "stage_label": "已完成", "progress": 100}
    if p["mode"] == "doc":
        is_mail = "邮件" in p.get("doc_type", "") or "信" in p.get("doc_type", "")
        md_path = core.paths.delivery / f"{title}_{stamp}.md"
        md_path.write_text(text, encoding="utf-8-sig")
        if hasattr(core, "mark_external_file"):
            core.mark_external_file(md_path)
        files.append(str(md_path))
        core._expose(files)
        core.stats.record_files(len(files))
        core.stats.record_minutes("write_document")
        draft = {"title": title, "body": text, "path": str(md_path), "ts": time.time(), "is_mail": is_mail}
        if is_mail:
            subj, body = parse_email_draft(text)
            draft.update(subject=subj, body=body)
            extra.update(is_mail=True, subject=subj)
        core.set_context(last_draft=draft, last_deliverables=[str(md_path)])
        job.files = files
        job.summary = f"{p.get('doc_type') or '文稿'}已起草完成，共 {len(text)} 字"
        store.complete_message(card, "done", text, files, **extra)
        core.export_docx_async(card, md_path, title, text)
        core.announce(f"{p.get('doc_type') or '文稿'}已经起草好了，一共{len(text)}字，已经显示在屏幕上。")
    else:
        core.set_clipboard(text)
        core.stats.record_minutes("polish_text")
        core.set_context(last_draft={"title": title, "body": text, "path": "", "ts": time.time(), "is_mail": False})
        extra.update(original=p.get("original", ""), polish_mode=p.get("polish_mode", ""), copied=True)
        job.summary = f"{p.get('polish_mode', '润色')}完成，结果已复制到剪贴板"
        store.complete_message(card, "done", text, [], **extra)
        core.announce(f"{p.get('polish_mode', '润色')}好了，结果已经复制到剪贴板。")

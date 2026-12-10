"""本地 SMTP 发信（QQ/163 邮箱 + 授权码）。收件人只能是 config 通讯录里登记过的别名，防止语音误发。"""
import mimetypes
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from typing import Any

MAX_ATTACH_BYTES = 20 * 1024 * 1024
_SELF_WORDS = ("我", "自己", "本人", "我的")


class MailError(Exception):
    pass


def configured(email_cfg: dict[str, Any]) -> bool:
    return bool((email_cfg.get("sender") or "").strip() and (email_cfg.get("auth_code") or "").strip())


def resolve_recipient(alias: str, contacts: dict[str, str]) -> tuple[str, str]:
    """返回 (称呼, 邮箱地址)。只认通讯录，不认临时说出来的陌生地址。"""
    valid = {k: v.strip() for k, v in (contacts or {}).items() if (v or "").strip()}
    if not valid:
        raise MailError("通讯录还是空的，请先在控制台的“邮箱设置”里填写收件人")
    a = (alias or "").strip()
    a = re.sub(r"^(发到|发给|发送到|发送给|给)", "", a)
    a = re.sub(r"(的邮箱|邮箱|那里|那儿)$", "", a) or a
    if a in valid:
        return a, valid[a]
    for name, addr in valid.items():
        if a and addr.lower() == a.lower():
            return name, addr
    for name, addr in valid.items():
        short = name.replace("的邮箱", "").replace("邮箱", "")
        if a and (a in name or (short and short in a)):
            return name, addr
    if "教研" in a:
        for name, addr in valid.items():
            if "教研" in name:
                return name, addr
    if not a or any(a == w or a.startswith(w) for w in _SELF_WORDS):
        for name, addr in valid.items():
            if "我" in name:
                return name, addr
    raise MailError(f"通讯录里没有“{alias}”。目前可以发给：{'、'.join(valid)}")


def build_message(email_cfg: dict[str, Any], to_addr: str, subject: str, body: str, attachments: list[Path]) -> EmailMessage:
    msg = EmailMessage()
    sender = email_cfg["sender"].strip()
    msg["From"] = formataddr((email_cfg.get("sender_name") or "小智AI助教", sender))
    msg["To"] = to_addr
    msg["Subject"] = subject or "来自小智AI助教的邮件"
    msg.set_content(body or "（无正文）")
    total = 0
    for p in attachments:
        size = p.stat().st_size
        total += size
        if total > MAX_ATTACH_BYTES:
            raise MailError(f"附件总大小超过 20MB（{p.name}），邮箱服务器会拒收，请改用网盘链接")
        ctype, _ = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
    return msg


def send(email_cfg: dict[str, Any], to_addr: str, subject: str, body: str, attachments: list[Path]) -> None:
    if not configured(email_cfg):
        raise MailError("还没有配置发件邮箱和授权码，请在控制台的“邮箱设置”里填写")
    msg = build_message(email_cfg, to_addr, subject, body, attachments)
    host = (email_cfg.get("smtp_host") or "smtp.qq.com").strip()
    port = int(email_cfg.get("smtp_port") or 465)
    ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=25) as s:
                s.login(email_cfg["sender"].strip(), email_cfg["auth_code"].strip())
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=25) as s:
                s.starttls(context=ctx)
                s.login(email_cfg["sender"].strip(), email_cfg["auth_code"].strip())
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("邮箱登录失败：请确认填写的是 SMTP 授权码（不是邮箱登录密码）") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"发送失败：{exc}") from exc

"""打开网址 / 白名单软件 / 常用文件夹。只允许 http(s) 网址和 config 里登记过的软件。"""
import os
import re
import subprocess
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any, Optional

_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,}(?::\d+)?(?:/[^\s]*)?$", re.I)


def normalize_spoken_url(text: str) -> Optional[str]:
    """把“w w w 点 baidu 点 com”“百度点com”之类的口语网址规范成 https://... ；识别不了返回 None。"""
    s = (text or "").strip()
    if not s:
        return None
    m = re.search(r"https?://[^\s，。]+", s, re.I)
    if m:
        return m.group(0)
    t = s.lower()
    for a, b in (("点", "."), ("。", "."), ("斜杠", "/"), ("冒号", ":"), ("杠", "-"), ("下划线", "_")):
        t = t.replace(a, b)
    t = re.sub(r"[\s，,]", "", t)
    t = re.sub(r"^(?:请|麻烦|帮我|给我|用|在|去|打开|进入|访问|输入|网址|网站|浏览器)+", "", t)
    t = re.sub(r"^w{3}(?=[a-z0-9])", "www.", t)
    if _DOMAIN_RE.match(t):
        return "https://" + t
    return None


def _match_alias(text: str, entries: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], int]:
    """返回 (命中的条目, 命中的别名长度)；取最长命中，避免“小游戏”误配到“游戏”。"""
    low = (text or "").lower().replace(" ", "")
    best = None
    best_len = 0
    for e in entries:
        for name in e.get("names", []):
            n = name.lower().replace(" ", "")
            if n and n in low and len(n) > best_len:
                best, best_len = e, len(n)
    return best, best_len


def resolve_target(
    target: str,
    query: str,
    cfg: dict[str, Any],
    folders: dict[str, Path],
    local_base_url: str,
) -> dict[str, Any]:
    """返回 {type: url|app|folder, value, label}；无法识别时 type=unknown。"""
    raw = (target or "").strip()
    q = (query or "").strip()
    app, app_len = _match_alias(raw, cfg.get("app_aliases", []))
    site, site_len = _match_alias(raw, cfg.get("site_aliases", []))
    # 1) 文件夹（如“打开桌面记事本”优先匹配软件，不误开桌面文件夹）
    for name, path in folders.items():
        if name in raw and len(raw) <= len(name) + 6:
            if app and app["names"][0] not in name:
                break
            return {"type": "folder", "value": str(path), "label": name}
    # 2) 口语网址（“打开浏览器输入 www 点 baidu 点 com”）
    url = normalize_spoken_url(raw)
    if url:
        return {"type": "url", "value": url, "label": url}
    # 3) 白名单软件
    if app and app_len >= site_len and not any(k in raw for k in ("网站", "网址", "官网", "网页")):
        return {"type": "app", "value": app.get("cmd", ""), "label": app["names"][0]}
    # 4) 网站别名
    if site:
        url = site.get("url", "")
        if q and site.get("search_url"):
            url = site["search_url"].replace("{q}", urllib.parse.quote(q))
        if url.startswith("/"):
            url = local_base_url.rstrip("/") + url
        return {"type": "url", "value": url, "label": site["names"][0]}
    # 5) 只说了“搜索 XX”
    if q or raw:
        text = q or re.sub(r"^(打开|浏览器|搜索|搜一下|查一下)+", "", raw)
        if text:
            tpl = cfg.get("default_search_url", "https://www.baidu.com/s?wd={q}")
            return {"type": "url", "value": tpl.replace("{q}", urllib.parse.quote(text)), "label": f"搜索“{text}”"}
    return {"type": "unknown", "value": "", "label": raw}


def open_resolved(r: dict[str, Any]) -> None:
    kind = r.get("type")
    value = r.get("value", "")
    if kind == "url":
        if not re.match(r"^https?://", value, re.I):
            raise ValueError("只允许打开 http/https 网址")
        webbrowser.open(value, new=2)
    elif kind == "folder":
        os.startfile(value)
    elif kind == "app":
        expanded = os.path.expandvars(value)
        if os.path.isabs(expanded) and not Path(expanded).exists():
            raise FileNotFoundError(f"没有找到软件：{expanded}")
        if expanded.lower() in ("pycharm64.exe", "pycharm.exe", "pycharm"):
            import glob
            import shutil

            if not shutil.which(expanded):
                found_pycharm = None
                for base in (os.environ.get("ProgramFiles", ""), os.environ.get("LOCALAPPDATA", "") + r"\Programs"):
                    if not base:
                        continue
                    hits = sorted(glob.glob(os.path.join(base, "JetBrains", "PyCharm*", "bin", "pycharm64.exe")), reverse=True)
                    hits += sorted(glob.glob(os.path.join(base, "PyCharm*", "bin", "pycharm64.exe")), reverse=True)
                    if hits:
                        found_pycharm = hits[0]
                        break
                if found_pycharm:
                    expanded = found_pycharm
        try:
            os.startfile(expanded)
        except OSError:
            subprocess.Popen([expanded], close_fds=True)
    else:
        raise ValueError("没有识别出要打开的网站或软件")

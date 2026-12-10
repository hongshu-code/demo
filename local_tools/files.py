"""文本文件新建 + 文件模糊查找（用于“把桌面上的XX文件转成PDF / 发邮箱”）。"""
import difflib
import os
import re
from pathlib import Path
from typing import Optional

TEXT_EXTS = {".txt", ".md", ".csv", ".json", ".html", ".htm", ".py", ".log"}
_INVALID = re.compile(r'[\\/:*?"<>|\r\n\t]')


def sanitize_filename(name: str, default_stem: str = "新建文本") -> str:
    name = _INVALID.sub("", (name or "").strip()).strip(" .")
    name = re.sub(r"^(一个|名为|叫做|叫|文件名为?|文件名是)", "", name).strip()
    for spoken, ext in (("点txt", ".txt"), ("点md", ".md"), ("txt文件", ".txt"), ("文本文件", ""), ("文本文档", "")):
        if name.lower().endswith(spoken):
            name = name[: -len(spoken)] + ext
    if not name:
        name = default_stem
    stem, ext = os.path.splitext(name)
    if ext.lower() not in TEXT_EXTS:
        stem, ext = name, ".txt"
    return (stem[:60] or default_stem) + ext.lower()


def unique_path(folder: Path, filename: str) -> Path:
    target = folder / filename
    if not target.exists():
        return target
    stem, ext = os.path.splitext(filename)
    for i in range(1, 200):
        cand = folder / f"{stem}({i}){ext}"
        if not cand.exists():
            return cand
    return folder / f"{stem}_{os.getpid()}{ext}"


def create_text_file(folder: Path, filename: str, content: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = unique_path(folder, sanitize_filename(filename))
    # utf-8-sig：老版本记事本也能正确识别中文
    target.write_text(content or "", encoding="utf-8-sig")
    return target


# ------------------------------------------------------------------ 模糊查找
_STOP_WORDS = ("桌面上的", "桌面上", "桌面", "交付区", "素材区", "成品里的", "素材里的", "小智AI", "成品", "素材", "里面的", "里的", "那个", "这个", "文件", "文档", "一下", "帮我", "把", "的")
_EXT_WORDS = {
    "word": (".doc", ".docx"),
    "表格": (".xls", ".xlsx", ".csv"),
    "excel": (".xls", ".xlsx"),
    "ppt": (".ppt", ".pptx"),
    "课件": (".ppt", ".pptx"),
    "幻灯片": (".ppt", ".pptx"),
    "图片": (".png", ".jpg", ".jpeg"),
    "pdf": (".pdf",),
    "txt": (".txt",),
}


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-·。，,.()（）【】\[\]]", "", (s or "").lower())


def parse_keyword(keyword: str) -> tuple[str, tuple[str, ...]]:
    """返回 (清洗后的关键词, 期望扩展名)。"""
    kw = (keyword or "").strip()
    exts: tuple[str, ...] = ()
    low = kw.lower()
    for word, e in _EXT_WORDS.items():
        if word in low:
            exts = exts + e
    m = re.search(r"\.(docx?|xlsx?|pptx?|txt|md|csv|png|jpe?g|pdf)\b", low)
    if m:
        exts = ("." + m.group(1),)
        kw = kw[: m.start()] + kw[m.end() :]
    for w in _STOP_WORDS:
        kw = kw.replace(w, "")
    for w in _EXT_WORDS:
        kw = re.sub(re.escape(w), "", kw, flags=re.IGNORECASE)
    return kw.strip(), exts


def score_name(keyword_norm: str, name: str) -> float:
    stem_norm = _norm(Path(name).stem)
    if not keyword_norm:
        return 0.0
    if stem_norm == keyword_norm:
        return 1.0
    if keyword_norm in stem_norm:
        return 0.8 + 0.1 * len(keyword_norm) / max(len(stem_norm), 1)
    if stem_norm and stem_norm in keyword_norm:
        return 0.7
    chars_hit = sum(1 for ch in set(keyword_norm) if ch in stem_norm) / max(len(set(keyword_norm)), 1)
    ratio = difflib.SequenceMatcher(None, keyword_norm, stem_norm).ratio()
    return max(ratio * 0.8, chars_hit * 0.6)


def find_files(
    keyword: str,
    folders: list[Path],
    allowed_exts: Optional[set[str]] = None,
    limit: int = 8,
    min_score: float = 0.45,
    recursive_depth: int = 1,
) -> list[Path]:
    kw, wanted_exts = parse_keyword(keyword)
    kw_norm = _norm(kw)
    scored: list[tuple[float, float, Path]] = []
    seen: set[str] = set()

    def walk(folder: Path, depth: int) -> None:
        try:
            entries = list(os.scandir(folder))
        except Exception:
            return
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth < recursive_depth and not e.name.startswith((".", "$")):
                        walk(Path(e.path), depth + 1)
                    continue
                p = Path(e.path)
                ext = p.suffix.lower()
                if p.name.startswith("~$") or ext in (".lnk", ".ini", ".tmp"):
                    continue
                if allowed_exts and ext not in allowed_exts:
                    continue
                if wanted_exts and ext not in wanted_exts:
                    continue
                key = str(p).lower()
                if key in seen:
                    continue
                seen.add(key)
                s = score_name(kw_norm, p.name) if kw_norm else 0.5
                if s >= min_score:
                    scored.append((s, e.stat().st_mtime, p))
            except Exception:
                continue

    for f in folders:
        if f.exists():
            walk(f, 0)
    scored.sort(key=lambda t: (-t[0], -t[1]))
    top = [p for _, _, p in scored[:limit]]
    # 若第一名明显领先，只返回第一名，避免无谓追问
    if len(scored) >= 2 and scored[0][0] >= 0.95 and scored[1][0] < 0.95:
        return top[:1]
    return top

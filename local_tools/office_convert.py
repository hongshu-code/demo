"""Office / WPS COM 文档转换：转 PDF、HTML→DOCX。优先 MS Office，没有就用 WPS。

安全措施：如果检测到老师已经打开了同一个办公软件里的其他文档，转换完成后不会退出该软件，避免误关老师的文件。
"""
import logging
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger("office_convert")

WRITER_EXTS = {".doc", ".docx", ".rtf", ".txt", ".md", ".html", ".htm", ".wps", ".odt"}
SHEET_EXTS = {".xls", ".xlsx", ".csv", ".et", ".ods"}
SLIDE_EXTS = {".ppt", ".pptx", ".dps", ".odp"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"}
CONVERTIBLE_EXTS = WRITER_EXTS | SHEET_EXTS | SLIDE_EXTS | IMAGE_EXTS

PROGIDS = {
    "writer": ["Word.Application", "KWps.Application", "wps.Application"],
    "sheet": ["Excel.Application", "KET.Application", "et.Application"],
    "slide": ["PowerPoint.Application", "KWPP.Application", "wpp.Application"],
}

_COM_LOCK = threading.Lock()  # 同一时间只跑一个办公软件转换，避免抢占


def progid_available(progid: str) -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + "\\CLSID"):
            return True
    except Exception:
        return False


def available_suites() -> dict[str, list[str]]:
    return {fam: [p for p in ids if progid_available(p)] for fam, ids in PROGIDS.items()}


def family_of(path: Path) -> Optional[str]:
    ext = path.suffix.lower()
    if ext in WRITER_EXTS:
        return "writer"
    if ext in SHEET_EXTS:
        return "sheet"
    if ext in SLIDE_EXTS:
        return "slide"
    if ext in IMAGE_EXTS:
        return "image"
    return None


def _dispatch(progid: str):
    import win32com.client

    try:
        return win32com.client.DispatchEx(progid)
    except Exception:
        return win32com.client.Dispatch(progid)


def _count(collection) -> int:
    try:
        return int(collection.Count)
    except Exception:
        return 0


def _try_calls(*calls) -> None:
    last: Optional[Exception] = None
    for fn in calls:
        try:
            fn()
            return
        except Exception as exc:  # noqa: BLE001
            last = exc
    if last:
        raise last


def _is_zip(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(2) == b"PK"
    except OSError:
        return False


def _convert_writer(app, src: Path, out: Path, file_format: int) -> None:
    had = _count(app.Documents)
    try:
        app.Visible = False
    except Exception:
        pass
    try:
        app.DisplayAlerts = 0
    except Exception:
        pass
    doc = app.Documents.Open(str(src), False, True)
    try:
        if file_format == 17:
            _try_calls(
                lambda: doc.ExportAsFixedFormat(str(out), 17),
                lambda: doc.SaveAs2(str(out), 17),
                lambda: doc.SaveAs(str(out), 17),
            )
        else:
            # 12 = wdFormatXMLDocument（真正的 docx）。WPS 把 16“默认格式”当成老 .doc，
            # 所以先用 12，并检查文件头必须是 zip（PK），否则换下一种写法。
            def save(method: str, fmt: int) -> None:
                getattr(doc, method)(str(out), fmt)
                if not _is_zip(out):
                    raise RuntimeError(f"{method}({fmt}) 输出的不是 docx")

            _try_calls(
                lambda: save("SaveAs2", 12),
                lambda: save("SaveAs", 12),
                lambda: save("SaveAs2", file_format),
                lambda: save("SaveAs", file_format),
            )
    finally:
        try:
            doc.Close(False)
        except Exception:
            pass
        if had == 0:
            try:
                app.Quit()
            except Exception:
                pass


def _convert_sheet(app, src: Path, out: Path) -> None:
    had = _count(app.Workbooks)
    try:
        app.Visible = False
        app.DisplayAlerts = False
    except Exception:
        pass
    wb = app.Workbooks.Open(str(src), 0, True)
    try:
        _try_calls(lambda: wb.ExportAsFixedFormat(0, str(out)), lambda: wb.SaveAs(str(out), 57))
    finally:
        try:
            wb.Close(False)
        except Exception:
            pass
        if had == 0:
            try:
                app.Quit()
            except Exception:
                pass


def _convert_slide(app, src: Path, out: Path) -> None:
    had = _count(app.Presentations)
    pres = app.Presentations.Open(str(src), True, False, False)
    try:
        _try_calls(lambda: pres.SaveAs(str(out), 32), lambda: pres.ExportAsFixedFormat(str(out), 2))
    finally:
        try:
            pres.Close()
        except Exception:
            pass
        if had == 0:
            try:
                app.Quit()
            except Exception:
                pass


def _image_to_pdf(src: Path, out: Path) -> None:
    from PIL import Image

    with Image.open(src) as im:
        im.convert("RGB").save(out, "PDF", resolution=150.0)


def _ok(out: Path, t0: float) -> bool:
    try:
        return out.exists() and out.stat().st_size > 0 and out.stat().st_mtime >= t0 - 2
    except Exception:
        return False


def convert(src: Path, out: Path, target: str = "pdf") -> tuple[Path, str]:
    """把 src 转成 out。target: pdf | docx。返回 (输出路径, 使用的软件)。失败抛异常。"""
    src = src.resolve()
    out = out.resolve()
    fam = family_of(src)
    if fam is None:
        raise ValueError(f"暂不支持 {src.suffix} 格式")
    t0 = time.time()
    if fam == "image":
        if target != "pdf":
            raise ValueError("图片只能转 PDF")
        _image_to_pdf(src, out)
        return out, "Pillow"

    import pythoncom

    errors: list[str] = []
    with _COM_LOCK:
        pythoncom.CoInitialize()
        try:
            for progid in PROGIDS[fam]:
                if not progid_available(progid):
                    continue
                try:
                    app = _dispatch(progid)
                    if fam == "writer":
                        _convert_writer(app, src, out, 17 if target == "pdf" else 16)
                    elif fam == "sheet":
                        _convert_sheet(app, src, out)
                    else:
                        _convert_slide(app, src, out)
                    if _ok(out, t0):
                        return out, progid.split(".")[0]
                    errors.append(f"{progid}: 未生成文件")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{progid}: {exc}")
                    logger.warning("%s 转换失败：%s", progid, exc)
        finally:
            pythoncom.CoUninitialize()
    if not errors:
        raise RuntimeError("这台电脑没有检测到 Word/WPS 等办公软件")
    raise RuntimeError("；".join(errors)[:300])

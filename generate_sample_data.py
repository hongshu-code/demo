import json
import random
import shutil
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

BASE_DIR = Path(__file__).resolve().parent


def _load_dirs() -> tuple[Path, Path]:
    from xz_common import Paths, load_config

    p = Paths(load_config())
    p.migrate_legacy_dirs()  # 旧版桌面文件夹 → 小智AI/素材|成品
    return p.materials, p.delivery


DEMO_EXCEL_NAME = "24级软件1班Python实训考核表.xlsx"
DEMO_DOCX_NAME = "五子棋实训操作手册.docx"
DEMO_FALLBACK_PNG = "24级软件1班Python实训学情诊断图.png"
DEMO_BUGGY_PY = "五子棋_待修复版.py"
DEMO_FIXED_PY = "五子棋_修复完成版.py"
DEMO_MUSIC_NAME = "课间轻音乐（示例）.wav"
DEMO_QUIZ_NAME = "quiz_bank.json"

LEGACY_TEMPLATE_FILES = (
    ("sample_materials", "高一2班期中成绩单.xlsx"),
    ("sample_materials", "期末复习提纲.docx"),
    ("fallback_cache", "高一2班期中学情诊断图表.png"),
)


def build_demo_docx(out_path: Path) -> None:
    """用标准库拼一个高职《五子棋小游戏实现与人机对战》实训操作手册 .docx，供演示转 PDF 与资料阅读。"""
    import zipfile
    from xml.sax.saxutils import escape

    paras = [
        ("h", "五子棋小游戏实现与人机对战（Python 实训操作卡）"),
        ("p", "一、实验目的：1. 掌握 15×15 二维棋盘建模；2. 掌握横/竖/斜四个方向五连胜负判定；3. 实现基于评分函数的人机对弈落子。"),
        ("p", "二、实验环境与重难点：Windows 10+ / PyCharm + Python 3.10 + pygame。重点为二维棋盘与胜负判定，难点为 AI 生成代码的报错定位与调试。"),
        ("p", "三、任务 0（环境准备）：桌面新建课程文件夹并在 PyCharm 中打开，新建 wuziqi.py，终端执行 pip install pygame -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com。"),
        ("p", "四、任务 1（双人五子棋基础版）：使用结构化提示词生成 15×15 交叉点吸附棋盘与双人轮流落子逻辑，全选清空编辑器后粘贴保存运行；重点排查坐标偏移与斜线五连漏判，完成【作业 1~3】截图。"),
        ("p", "五、任务 2（人机对战版）：引入启发式评分函数（优先堵住玩家连子，其次延长己方连子），增加“双人/人机”模式切换，完成【作业 4~6】截图并说明 AI 选点逻辑。"),
        ("p", "六、任务 3（悔棋与音效增强）：新增悔棋按钮（双人撤1手、人机撤2手）、落子提示音、最后一手红点高亮与胜局计数，完成【作业 7~8】并提交至吾爱作业网。"),
    ]
    body = []
    for kind, text in paras:
        size = '<w:rPr><w:b/><w:sz w:val="34"/></w:rPr>' if kind == "h" else ""
        body.append(f'<w:p><w:r>{size}<w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>')
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        + "".join(body)
        + "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("word/document.xml", document)


def build_demo_music(out_path: Path, seconds: float = 24.0, rate: int = 22050) -> None:
    """合成一段原创的五声音阶小曲（无版权问题），保证离线也能演示“放一首歌”。"""
    import wave

    import numpy as np

    rng = np.random.default_rng(7)
    scale = [261.63, 293.66, 329.63, 392.00, 440.00, 523.25, 587.33, 659.25]
    beat = 0.375
    n_notes = int(seconds / beat)
    melody_idx = [3]
    for _ in range(n_notes - 1):
        step = rng.choice([-2, -1, 1, 2, 0], p=[0.15, 0.3, 0.3, 0.15, 0.1])
        melody_idx.append(int(min(len(scale) - 1, max(0, melody_idx[-1] + step))))
    t_note = np.linspace(0, beat, int(rate * beat), endpoint=False)
    env = np.minimum(1.0, t_note / 0.02) * np.exp(-3.2 * t_note)
    chunks = []
    for i, idx in enumerate(melody_idx):
        f = scale[idx]
        bass = scale[[0, 3, 4, 3][(i // 4) % 4]] / 2
        tone = 0.55 * np.sin(2 * np.pi * f * t_note) + 0.18 * np.sin(2 * np.pi * 2 * f * t_note)
        tone += 0.25 * np.sin(2 * np.pi * bass * t_note) * (1 if i % 2 == 0 else 0.6)
        chunks.append(tone * env)
    audio = np.concatenate(chunks)
    fade = int(rate * 1.5)
    audio[-fade:] *= np.linspace(1, 0, fade)
    pcm = (audio / np.max(np.abs(audio)) * 0.6 * 32767).astype(np.int16)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def build_sample_scores() -> tuple[pd.DataFrame, pd.DataFrame]:
    random.seed(2026)
    students = [
        "陈思语", "林子轩", "张雨桐", "王浩然", "刘梓涵", "黄俊杰",
        "周诗琪", "吴宇航", "徐欣怡", "孙泽宇", "马嘉诚", "朱若汐",
        "胡明轩", "郭可欣", "何文博", "高梓萱", "罗天宇", "郑婉清",
        "梁浩宇", "谢雨泽", "宋语嫣", "唐晨曦", "许哲瀚", "韩思琪",
        "冯宇轩", "邓依诺", "曹子涵", "彭俊熙", "曾欣妍", "肖博文",
        "田梦瑶", "董瑞泽", "袁梓豪", "潘思彤", "蒋宇辰", "蔡欣怡",
    ]
    rows = []
    for idx, name in enumerate(students, start=1):
        base = 76 + (idx % 7 - 3) * 4
        env_setup = max(62, min(99, int(random.gauss(base + 10, 6))))
        board_draw = max(58, min(98, int(random.gauss(base + 4, 8))))
        win_check = max(40, min(97, int(random.gauss(base - 8, 12))))
        ai_debug = max(44, min(98, int(random.gauss(base - 5, 11))))
        ai_minimax = max(38, min(96, int(random.gauss(base - 10, 13))))
        usual = 85
        total = round((env_setup * 0.15 + board_draw * 0.2 + win_check * 0.25 + ai_debug * 0.2 + ai_minimax * 0.2) * 0.8 + usual * 0.2, 1)
        rows.append(
            {
                "学号": f"202403{idx:02d}",
                "姓名": name,
                "环境与PyCharm配置": env_setup,
                "二维棋盘绘制": board_draw,
                "五子连珠胜负判定": win_check,
                "AI报错定位与修复": ai_debug,
                "人机评分落子算法": ai_minimax,
                "平时表现分": usual,
                "课堂加分累计": 0,
                "综合总评": total,
            }
        )
    df_scores = pd.DataFrame(rows)

    kp_rows = [
        {"实训模块": "任务1 · 胜负判定", "核心技能点": "斜线五连边界越界排查", "达标率(%)": 51.5, "教学改进建议": "强调四方向向量与 0<=r<15 越界保护"},
        {"实训模块": "任务2 · 人机对战", "核心技能点": "活三冲四防守权重评分", "达标率(%)": 56.0, "教学改进建议": "拆解攻防评分表，补充先手截堵案例"},
        {"实训模块": "任务1 · 棋盘交互", "核心技能点": "鼠标像素坐标吸附交叉点", "达标率(%)": 62.5, "教学改进建议": "用 round((x-margin)/cell) 替代 int()"},
        {"实训模块": "任务3 · 悔棋增强", "核心技能点": "人机双步回退与栈结构", "达标率(%)": 67.0, "教学改进建议": "演示 history 栈对悔棋+红点标记的复用"},
        {"实训模块": "任务1 · AI调试", "核心技能点": "Traceback 报错定位提示词", "达标率(%)": 73.5, "教学改进建议": "规范“完整报错+现象+代码段”提问模板"},
        {"实训模块": "任务0 · 环境准备", "核心技能点": "PyCharm 镜像源安装 pygame", "达标率(%)": 92.0, "教学改进建议": "已基本达标，注意保留 --trusted-host"},
    ]
    df_kp = pd.DataFrame(kp_rows)
    return df_scores, df_kp


def generate_fallback_chart(df_scores: pd.DataFrame, df_kp: pd.DataFrame, out_png: Path) -> None:
    modules = ["环境与PyCharm配置", "二维棋盘绘制", "五子连珠胜负判定", "AI报错定位与修复", "人机评分落子算法"]
    short_labels = ["环境配置", "棋盘绘制", "胜负判定", "AI排错", "人机算法"]
    averages = [df_scores[m].mean() for m in modules]
    pass_rates = [(df_scores[m] >= 60).mean() * 100 for m in modules]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.8, 5.9), dpi=160)
    fig.patch.set_facecolor("#ffffff")

    x = range(len(modules))
    width = 0.36
    bars1 = ax1.bar([i - width / 2 for i in x], averages, width=width, color="#2563eb", label="实训平均分")
    bars2 = ax1.bar([i + width / 2 for i in x], pass_rates, width=width, color="#10b981", label="技能达标率 (%)")

    for bar in bars1:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.0, f"{h:.1f}", ha="center", va="bottom", fontsize=9)
    for bar in bars2:
        h = bar.get_height()
        ax1.text(bar.get_x() + bar.get_width() / 2, h + 1.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=9)

    ax1.set_xticks(list(x))
    ax1.set_xticklabels(short_labels, fontsize=10)
    ax1.set_ylim(0, 112)
    ax1.set_title("24级软件1班《五子棋Python实训》模块均分与达标率", fontsize=11.5, fontweight="bold", pad=12)
    ax1.grid(axis="y", linestyle="--", alpha=0.35)
    ax1.legend(loc="upper right", frameon=True)

    df_sorted = df_kp.sort_values("达标率(%)", ascending=True)
    colors = ["#ef4444" if v < 60 else "#f59e0b" if v < 75 else "#22c55e" for v in df_sorted["达标率(%)"]]
    hbars = ax2.barh(df_sorted["核心技能点"], df_sorted["达标率(%)"], color=colors, height=0.56)
    for bar in hbars:
        w = bar.get_width()
        ax2.text(w + 1.2, bar.get_y() + bar.get_height() / 2, f"{w:.1f}%", va="center", fontsize=9)

    ax2.set_xlim(0, 105)
    ax2.set_title("实训核心技能点达标率诊断（红色为重点实训强化项）", fontsize=11.5, fontweight="bold", pad=12)
    ax2.grid(axis="x", linestyle="--", alpha=0.35)

    fig.suptitle("高职 Python/AI 编程实训学情诊断看板（小智 × WorkBuddy）", fontsize=14, fontweight="bold", y=0.98)
    plt.tight_layout(rect=[0, 0, 1, 0.94])
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png)
    plt.close(fig)


_GOMOKU_TEMPLATE = '''"""五子棋人机/双人对战（纯标准库 Tkinter 版，免安装第三方依赖）。"""
import ctypes
import os
import sys
from pathlib import Path

_py_dir = Path(sys.executable).resolve().parent
if (_py_dir / "tcl" / "tcl8.6").exists():
    os.environ.setdefault("TCL_LIBRARY", str(_py_dir / "tcl" / "tcl8.6"))
    os.environ.setdefault("TK_LIBRARY", str(_py_dir / "tcl" / "tk8.6"))

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

BOARD_SIZE = 15
CELL = 34
MARGIN = 36
CANVAS_PX = MARGIN * 2 + CELL * (BOARD_SIZE - 1)


def pixel_to_grid(x: int, y: int) -> tuple[int, int]:
__SNAP_IMPL__


def check_win(board: list[list[int]], r: int, c: int, color: int) -> bool:
__WIN_IMPL__
    for dr, dc in directions:
        cnt = 1
        for sign in (1, -1):
            nr, nc = r + dr * sign, c + dc * sign
            while 0 <= nr < BOARD_SIZE and 0 <= nc < BOARD_SIZE and board[nr][nc] == color:
                cnt += 1
                nr += dr * sign
                nc += dc * sign
        if cnt >= 5:
            return True
    return False


def ai_pick_move(board: list[list[int]]) -> tuple[int, int]:
    """轻量启发式评分：优先堵住黑棋连子，其次延长白棋连子。"""
    best_score = -1
    best_pos = (BOARD_SIZE // 2, BOARD_SIZE // 2)
    dirs = [(0, 1), (1, 0), (1, 1), (1, -1)]
    for r in range(BOARD_SIZE):
        for c in range(BOARD_SIZE):
            if board[r][c] != 0:
                continue
            center_bias = 14 - (abs(r - 7) + abs(c - 7))
            score = center_bias
            for color, weight in ((1, 12), (2, 13)):
                for dr, dc in dirs:
                    line = 0
                    for sign in (1, -1):
                        nr, nc = r + dr * sign, c + dc * sign
                        while 0 <= nr < BOARD_SIZE and 0 <= nc < BOARD_SIZE and board[nr][nc] == color:
                            line += 1
                            nr += dr * sign
                            nc += dc * sign
                    if line >= 4:
                        score += 100000 * weight
                    elif line == 3:
                        score += 4000 * weight
                    elif line == 2:
                        score += 300 * weight
                    elif line == 1:
                        score += 30 * weight
            if score > best_score:
                best_score = score
                best_pos = (r, c)
    return best_pos


def run_self_test() -> int:
    b = [[0] * BOARD_SIZE for _ in range(BOARD_SIZE)]
    for i in range(5):
        b[2 + i][2 + i] = 1
    _ = check_win(b, 4, 4, 1)
    _ = pixel_to_grid(MARGIN + int(CELL * 2.8), MARGIN + int(CELL * 3.7))
    return 0


def main() -> int:
    if "--test-exit" in sys.argv[1:]:
        return run_self_test()
    import tkinter as tk

    root = tk.Tk()
    root.title("__WIN_TITLE__")
    root.configure(bg="#0f172a")
    root.resizable(False, False)

    top = tk.Frame(root, bg="#0f172a", padx=14, pady=10)
    top.pack(fill="x")
    banner = tk.Label(top, text="__BANNER_TEXT__", fg="__BANNER_FG__", bg="#0f172a", font=("Microsoft YaHei UI", 10, "bold"))
    banner.pack(side="left")

    state = {"board": [[0] * BOARD_SIZE for _ in range(BOARD_SIZE)], "history": [], "turn": 1, "over": False, "pve": False}
    status_var = tk.StringVar(value="当前模式：双人验棋（黑棋先手，可快速测试斜线五连）")

    canvas = tk.Canvas(root, width=CANVAS_PX, height=CANVAS_PX, bg="#deb887", highlightthickness=0)
    canvas.pack(padx=16, pady=(2, 10))

    def redraw() -> None:
        canvas.delete("all")
        for i in range(BOARD_SIZE):
            p = MARGIN + i * CELL
            canvas.create_line(MARGIN, p, CANVAS_PX - MARGIN, p, fill="#5c4033")
            canvas.create_line(p, MARGIN, p, CANVAS_PX - MARGIN, fill="#5c4033")
        for sr, sc in ((3, 3), (3, 11), (7, 7), (11, 3), (11, 11)):
            x, y = MARGIN + sc * CELL, MARGIN + sr * CELL
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#3b2f2f", outline="")
        for r, c, col in state["history"]:
            x, y = MARGIN + c * CELL, MARGIN + r * CELL
            fill = "#111827" if col == 1 else "#f8fafc"
            outline = "#000000" if col == 1 else "#94a3b8"
            canvas.create_oval(x - 14, y - 14, x + 14, y + 14, fill=fill, outline=outline, width=1.5)
        if state["history"]:
            lr, lc, _ = state["history"][-1]
            lx, ly = MARGIN + lc * CELL, MARGIN + lr * CELL
            canvas.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill="#ef4444", outline="")

    def place(r: int, c: int, col: int) -> bool:
        if not (0 <= r < BOARD_SIZE and 0 <= c < BOARD_SIZE) or state["board"][r][c] != 0:
            return False
        state["board"][r][c] = col
        state["history"].append((r, c, col))
        if check_win(state["board"], r, c, col):
            state["over"] = True
            who = "黑棋" if col == 1 else "白棋"
            status_var.set(f"🎉 {who}连成五子获胜！（按 R 或点重新开始再来一局）")
        return True

    def on_click(event) -> None:
        if state["over"]:
            return
        r, c = pixel_to_grid(event.x, event.y)
        if not place(r, c, state["turn"]):
            return
        redraw()
        if state["over"]:
            return
        if state["pve"]:
            ar, ac = ai_pick_move(state["board"])
            place(ar, ac, 2)
            redraw()
        else:
            state["turn"] = 2 if state["turn"] == 1 else 1
            status_var.set(f"轮到：{'黑棋' if state['turn'] == 1 else '白棋'}落子")

    def reset(_e=None) -> None:
        state["board"] = [[0] * BOARD_SIZE for _ in range(BOARD_SIZE)]
        state["history"].clear()
        state["turn"] = 1
        state["over"] = False
        status_var.set("已重置棋盘 · " + ("人机对战模式" if state["pve"] else "双人验棋模式"))
        redraw()

    def undo() -> None:
        steps = 2 if state["pve"] and len(state["history"]) >= 2 else (1 if state["history"] else 0)
        for _ in range(steps):
            r, c, col = state["history"].pop()
            state["board"][r][c] = 0
            state["turn"] = col
        state["over"] = False
        redraw()

    def toggle_mode() -> None:
        state["pve"] = not state["pve"]
        mode_btn.configure(text="模式：人机对战" if state["pve"] else "模式：双人验棋")
        reset()

    ctrl = tk.Frame(root, bg="#0f172a", padx=16, pady=8)
    ctrl.pack(fill="x")
    tk.Label(ctrl, textvariable=status_var, fg="#e2e8f0", bg="#0f172a", font=("Microsoft YaHei UI", 9)).pack(side="left")
    tk.Button(ctrl, text="重新开始(R)", command=reset, bg="#2563eb", fg="#fff", relief="flat", padx=10).pack(side="right", padx=4)
    tk.Button(ctrl, text="悔棋", command=undo, bg="#334155", fg="#fff", relief="flat", padx=10).pack(side="right", padx=4)
    mode_btn = tk.Button(ctrl, text="模式：双人验棋", command=toggle_mode, bg="#0d9488", fg="#fff", relief="flat", padx=10)
    mode_btn.pack(side="right", padx=4)

    canvas.bind("<Button-1>", on_click)
    root.bind("<r>", reset)
    root.bind("<R>", reset)
    redraw()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_demo_gomoku_scripts(sample_dir: Path, materials_dir: Path, fallback_dir: Path) -> tuple[Path, Path]:
    """生成待修复版五子棋（含坐标偏移与斜线漏判 2 个经典 Bug）与标准修复兜底版。"""
    buggy_code = (
        _GOMOKU_TEMPLATE.replace(
            "__SNAP_IMPL__",
            "    # BUG 1：直接用 int() 截断而非 round() 四舍五入，点击交叉点右下方会向左上偏移一格\n"
            "    col = int((x - MARGIN) / CELL)\n"
            "    row = int((y - MARGIN) / CELL)\n"
            "    return row, col",
        )
        .replace(
            "__WIN_IMPL__",
            "    # BUG 2：仅检查了横、竖两个方向，漏掉了 (1, 1) 与 (1, -1) 两条斜线方向，斜连五子不判胜\n"
            "    directions = [(0, 1), (1, 0)]",
        )
        .replace("__WIN_TITLE__", "五子棋实训作业（待排错版：斜线五连不判胜 + 落子偏移）")
        .replace("__BANNER_TEXT__", "⚠️ 待排错版本：1.斜线连五颗不判胜  2.鼠标落子坐标偏移")
        .replace("__BANNER_FG__", "#fbbf24")
    )
    fixed_code = (
        _GOMOKU_TEMPLATE.replace(
            "__SNAP_IMPL__",
            "    # FIXED 1：使用 round() 四舍五入精准吸附最近的棋盘交叉点\n"
            "    col = round((x - MARGIN) / CELL)\n"
            "    row = round((y - MARGIN) / CELL)\n"
            "    return row, col",
        )
        .replace(
            "__WIN_IMPL__",
            "    # FIXED 2：补全横 (0,1)、竖 (1,0)、主对角 (1,1)、副对角 (1,-1) 全部四个方向\n"
            "    directions = [(0, 1), (1, 0), (1, 1), (1, -1)]",
        )
        .replace("__WIN_TITLE__", "五子棋对战（AI已修复：精准吸附 + 横竖斜四向判胜）")
        .replace("__BANNER_TEXT__", "✅ AI 已修复版：四舍五入精准吸附 + 横竖斜四向五连判胜")
        .replace("__BANNER_FG__", "#4ade80")
    )
    sample_buggy = sample_dir / DEMO_BUGGY_PY
    desk_buggy = materials_dir / DEMO_BUGGY_PY
    fb_fixed = fallback_dir / DEMO_FIXED_PY
    sample_buggy.write_text(buggy_code, encoding="utf-8")
    desk_buggy.write_text(buggy_code, encoding="utf-8")
    fb_fixed.write_text(fixed_code, encoding="utf-8")
    return desk_buggy, fb_fixed


def ensure_quiz_bank(out_path: Path) -> None:
    if out_path.exists():
        return
    default_bank = {
        "title": "高职 Python / AI 辅助编程实训技能闯关",
        "subtitle": "结合《五子棋小游戏实现与人机对战》实训项目",
        "levels": [
            {
                "id": 1,
                "name": "第一关 · Python 基础",
                "questions": [
                    {
                        "id": "py1",
                        "q": "PyCharm 终端使用阿里云镜像安装 pygame 时，哪个参数用于信任镜像域名？",
                        "options": ["A. --trusted-host", "B. --no-cache", "C. --upgrade", "D. --user"],
                        "ans": "A",
                        "explain": "需搭配 --trusted-host mirrors.aliyun.com 避免 SSL 拦截。",
                    }
                ],
            }
        ],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(default_bank, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    sample_dir = BASE_DIR / "sample_materials"
    fallback_dir = BASE_DIR / "fallback_cache"
    sample_dir.mkdir(parents=True, exist_ok=True)
    fallback_dir.mkdir(parents=True, exist_ok=True)

    for folder_name, fname in LEGACY_TEMPLATE_FILES:
        old_p = BASE_DIR / folder_name / fname
        if old_p.exists():
            try:
                old_p.unlink()
            except OSError:
                pass

    sample_excel = sample_dir / DEMO_EXCEL_NAME
    fallback_png = fallback_dir / DEMO_FALLBACK_PNG

    df_scores, df_kp = build_sample_scores()
    with pd.ExcelWriter(sample_excel, engine="openpyxl") as writer:
        df_scores.to_excel(writer, sheet_name="实训技能考核", index=False)
        df_kp.to_excel(writer, sheet_name="实训薄弱点诊断", index=False)

    generate_fallback_chart(df_scores, df_kp, fallback_png)

    materials_dir, delivery_dir = _load_dirs()
    materials_dir.mkdir(parents=True, exist_ok=True)
    delivery_dir.mkdir(parents=True, exist_ok=True)
    for old_mat in ("高一2班期中成绩单.xlsx", "期末复习提纲.docx"):
        (materials_dir / old_mat).unlink(missing_ok=True)

    desktop_excel = materials_dir / DEMO_EXCEL_NAME
    shutil.copy2(sample_excel, desktop_excel)

    sample_docx = sample_dir / DEMO_DOCX_NAME
    build_demo_docx(sample_docx)
    shutil.copy2(sample_docx, materials_dir / DEMO_DOCX_NAME)

    roster = materials_dir / "花名册.xlsx"
    if not roster.exists():
        roster_df = df_scores[["学号", "姓名", "平时表现分", "课堂加分累计"]].copy()
        with pd.ExcelWriter(roster, engine="openpyxl") as writer:
            roster_df.to_excel(writer, sheet_name="24级软件1班", index=False)

    ensure_quiz_bank(sample_dir / DEMO_QUIZ_NAME)
    desk_buggy, fb_fixed = build_demo_gomoku_scripts(sample_dir, materials_dir, fallback_dir)

    music_file = sample_dir / "music" / DEMO_MUSIC_NAME
    if not music_file.exists():
        build_demo_music(music_file)

    print(f"GENERATED_DOCX: {materials_dir / DEMO_DOCX_NAME}")
    print(f"GENERATED_GOMOKU_BUGGY: {desk_buggy}")
    print(f"GENERATED_GOMOKU_FIXED: {fb_fixed}")
    print(f"GENERATED_MUSIC: {music_file}")
    print(f"GENERATED_EXCEL: {sample_excel} ({sample_excel.stat().st_size} bytes)")
    print(f"GENERATED_FALLBACK: {fallback_png} ({fallback_png.stat().st_size} bytes)")
    print(f"DESKTOP_READY: {desktop_excel}")
    print(f"ROSTER_READY: {roster}")
    print(f"DELIVERY_DIR_READY: {delivery_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

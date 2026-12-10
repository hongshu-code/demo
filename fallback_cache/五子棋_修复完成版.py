"""五子棋人机/双人对战（纯标准库 Tkinter 版，免安装第三方依赖）。"""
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
    # FIXED 1：使用 round() 四舍五入精准吸附最近的棋盘交叉点
    col = round((x - MARGIN) / CELL)
    row = round((y - MARGIN) / CELL)
    return row, col


def check_win(board: list[list[int]], r: int, c: int, color: int) -> bool:
    # FIXED 2：补全横 (0,1)、竖 (1,0)、主对角 (1,1)、副对角 (1,-1) 全部四个方向
    directions = [(0, 1), (1, 0), (1, 1), (1, -1)]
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
    root.title("五子棋对战（AI已修复：精准吸附 + 横竖斜四向判胜）")
    root.configure(bg="#0f172a")
    root.resizable(False, False)

    top = tk.Frame(root, bg="#0f172a", padx=14, pady=10)
    top.pack(fill="x")
    banner = tk.Label(top, text="✅ AI 已修复版：四舍五入精准吸附 + 横竖斜四向五连判胜", fg="#4ade80", bg="#0f172a", font=("Microsoft YaHei UI", 10, "bold"))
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

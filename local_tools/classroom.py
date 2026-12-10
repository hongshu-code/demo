"""课堂互动小工具：随机点名（一轮内不重复）、倒计时、随机分组、平时分实时加减与 Excel 回写、积分榜。

名单来源（按顺序）：素材文件夹里的 花名册.xlsx / 名单.xlsx → 任意含“姓名”列的 xlsx（如实训考核表）→ 花名册.txt（一行一个）。
"""
import json
import random
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "俩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
DEFAULT_BASE_SCORE = 85


def parse_cn_int(text: str) -> Optional[int]:
    """“3” “三” “十二” “二十” “两” → 整数。"""
    t = (text or "").strip()
    m = re.search(r"\d+", t)
    if m:
        return int(m.group())
    m = re.search(r"[零一二两俩三四五六七八九十]+", t)
    if not m:
        return None
    s = m.group()
    if "十" in s:
        a, _, b = s.partition("十")
        return (CN_NUM.get(a, 1) if a else 1) * 10 + (CN_NUM.get(b, 0) if b else 0)
    return CN_NUM.get(s[0])


def parse_duration(text: str) -> int:
    """“3分钟” “90秒” “一分半” “半分钟” “5” → 秒数（默认按分钟）。"""
    t = (text or "").replace(" ", "")
    total = 0
    if "半小时" in t or "半个钟头" in t:
        total += 1800
    if "半分钟" in t or "半分" in t:
        total += 30
    m = re.search(r"([\d零一二两三四五六七八九十]+)\s*(分钟|分)", t)
    if m:
        total += (parse_cn_int(m.group(1)) or 0) * 60
        if re.search(r"(分钟|分)半", t):
            total += 30
    s = re.search(r"([\d零一二两三四五六七八九十]+)\s*秒", t)
    if s:
        total += parse_cn_int(s.group(1)) or 0
    if not total:
        n = parse_cn_int(t)
        total = (n or 1) * 60
    return max(5, min(total, 3600))


def _names_from_xlsx(path: Path) -> list[str]:
    try:
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return []
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            col = None
            names: list[str] = []
            for row in rows:
                cells = ["" if c is None else str(c).strip() for c in row]
                if col is None:
                    for i, c in enumerate(cells):
                        if c in ("姓名", "名字", "学生姓名", "学生"):
                            col = i
                            break
                    continue
                if col < len(cells) and cells[col] and cells[col] not in names:
                    names.append(cells[col])
            if names:
                return names
    finally:
        wb.close()
    return []


def _base_scores_from_xlsx(path: Path) -> dict[str, float]:
    """从 Excel 中读取已有的平时表现分作为初始基线。"""
    scores: dict[str, float] = {}
    try:
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception:
        return scores
    try:
        for ws in wb.worksheets:
            rows = ws.iter_rows(values_only=True)
            name_col, score_col = None, None
            for row in rows:
                cells = ["" if c is None else str(c).strip() for c in row]
                if name_col is None:
                    for i, c in enumerate(cells):
                        if c in ("姓名", "名字", "学生姓名", "学生"):
                            name_col = i
                        if c in ("平时表现分", "平时分", "课堂表现分", "积分"):
                            score_col = i
                    continue
                if name_col < len(cells) and cells[name_col]:
                    nm = cells[name_col]
                    val = DEFAULT_BASE_SCORE
                    if score_col is not None and score_col < len(cells) and cells[score_col]:
                        try:
                            val = float(cells[score_col])
                        except ValueError:
                            val = DEFAULT_BASE_SCORE
                    scores[nm] = val
            if scores:
                return scores
    finally:
        wb.close()
    return scores


def load_roster(materials: Path) -> tuple[list[str], str]:
    """返回 (名单, 来源文件名)。"""
    if not materials.is_dir():
        return [], ""
    preferred = [materials / n for n in ("花名册.xlsx", "名单.xlsx", "学生名单.xlsx")]
    others = sorted(
        (p for p in materials.glob("*.xlsx") if p not in preferred and not p.name.startswith("~$")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for p in [x for x in preferred if x.exists()] + others:
        names = _names_from_xlsx(p)
        if names:
            return names, p.name
    txt = materials / "花名册.txt"
    if txt.exists():
        names = [ln.strip() for ln in txt.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
        return list(dict.fromkeys(names)), txt.name
    return [], ""


class Classroom:
    def __init__(
        self,
        materials: Path,
        on_change: Callable[[], None],
        announce: Callable[[str], None],
        rng: Optional[random.Random] = None,
    ) -> None:
        self.materials = materials
        self.on_change = on_change
        self.announce = announce
        self.rng = rng or random.Random()
        self._picked: list[str] = []
        self._last_picked: list[str] = []
        self._last_groups: list[list[str]] = []
        self._roster_key: tuple = ()
        self._timer_seq = 0
        self._score_lock = threading.Lock()
        self.state: dict[str, Any] = {}  # 推给网页的大字展示内容

    @property
    def _ledger_path(self) -> Path:
        return self.materials.parent / "会话存档" / "_平时分账本.json"

    def _load_ledger(self) -> dict[str, Any]:
        try:
            data = json.loads(self._ledger_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("students", {})
                data.setdefault("logs", [])
                return data
        except Exception:
            pass
        return {"students": {}, "logs": []}

    def _save_ledger(self, data: dict[str, Any]) -> None:
        try:
            self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._ledger_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._ledger_path)
        except Exception:
            pass

    def _target_excels(self) -> list[Path]:
        if not self.materials.is_dir():
            return []
        hits: list[Path] = []
        for p in sorted(self.materials.glob("*.xlsx")):
            if p.name.startswith("~$"):
                continue
            if p.name in ("花名册.xlsx", "名单.xlsx", "学生名单.xlsx") or any(k in p.name for k in ("考核", "成绩")):
                hits.append(p)
        return hits

    def _sync_score_to_excels(self, new_totals: dict[str, int], bonus_map: dict[str, int]) -> tuple[list[str], bool]:
        """把最新平时分与累计加分写回桌面素材中的花名册与实训考核表。返回 (成功写回文件名列表, 是否有文件被占用锁住)。"""
        synced: list[str] = []
        locked = False
        try:
            import openpyxl
        except Exception:
            return synced, False
        for path in self._target_excels():
            try:
                wb = openpyxl.load_workbook(path)
                changed = False
                for ws in wb.worksheets:
                    header_row = None
                    name_col = None
                    score_col = None
                    bonus_col = None
                    for r_idx in range(1, min(ws.max_row, 8) + 1):
                        row_vals = [str(ws.cell(r_idx, c).value or "").strip() for c in range(1, ws.max_column + 1)]
                        for c_idx, val in enumerate(row_vals, 1):
                            if val in ("姓名", "名字", "学生姓名", "学生"):
                                name_col = c_idx
                            elif val in ("平时表现分", "平时分", "课堂表现分", "积分"):
                                score_col = c_idx
                            elif val in ("课堂加分累计", "加分累计", "加分"):
                                bonus_col = c_idx
                        if name_col is not None:
                            header_row = r_idx
                            break
                    if header_row is None or name_col is None:
                        continue
                    if score_col is None:
                        score_col = ws.max_column + 1
                        ws.cell(header_row, score_col, "平时表现分")
                    if bonus_col is None:
                        bonus_col = ws.max_column + 1
                        ws.cell(header_row, bonus_col, "课堂加分累计")
                    for r_idx in range(header_row + 1, ws.max_row + 1):
                        nm = str(ws.cell(r_idx, name_col).value or "").strip()
                        if nm in new_totals:
                            ws.cell(r_idx, score_col, new_totals[nm])
                            ws.cell(r_idx, bonus_col, bonus_map.get(nm, 0))
                            changed = True
                if changed:
                    wb.save(path)
                    synced.append(path.name)
                wb.close()
            except PermissionError:
                locked = True
            except Exception:
                continue
        return synced, locked

    def get_leaderboard(self, top_n: int = 10) -> list[dict[str, Any]]:
        names, _ = load_roster(self.materials)
        ledger = self._load_ledger()
        stu = ledger.get("students", {})
        base_map: dict[str, float] = {}
        for p in self._target_excels():
            bm = _base_scores_from_xlsx(p)
            for k, v in bm.items():
                base_map.setdefault(k, v)
        board: list[dict[str, Any]] = []
        pool = list(dict.fromkeys(list(names) + list(stu.keys())))
        for nm in pool:
            rec = stu.get(nm) or {}
            if "total" in rec:
                total = int(round(rec["total"]))
                bonus = int(rec.get("bonus", 0))
            else:
                bonus = int(rec.get("bonus", 0))
                total = int(round(base_map.get(nm, DEFAULT_BASE_SCORE)))
            board.append({"name": nm, "score": total, "bonus": bonus})
        board.sort(key=lambda x: (-x["score"], -x["bonus"], x["name"]))
        return board[: max(1, top_n)]

    # ------------------------------------------------------------ 点名
    def roll_call(self, count: int = 1) -> dict[str, Any]:
        names, src = load_roster(self.materials)
        if not names:
            raise ValueError("素材文件夹里没有找到名单：请放一个“花名册.xlsx”（第一行写“姓名”），或含姓名列的考核表。")
        key = (src, tuple(names))
        if key != self._roster_key:
            self._roster_key, self._picked = key, []
        count = max(1, min(count, len(names)))
        chosen: list[str] = []
        for _ in range(count):
            left = [n for n in names if n not in self._picked]
            if not left:  # 一轮点完，开始新一轮
                self._picked = []
                left = [n for n in names if n not in chosen]
            name = self.rng.choice(left)
            self._picked.append(name)
            chosen.append(name)
        self._last_picked = list(chosen)
        self.state = {
            "type": "roll",
            "names": chosen,
            "pool": names,
            "round_left": len(names) - len(self._picked),
            "round_done": len(self._picked),
            "round_total": len(names),
            "source": src,
            "ts": time.time(),
        }
        self.on_change()
        return self.state

    # ------------------------------------------------------------ 平时分加减 & 积分榜
    def add_score(self, target: str = "", delta: int = 5, reason: str = "") -> dict[str, Any]:
        names, src = load_roster(self.materials)
        if not names:
            raise ValueError("素材文件夹里没有找到名单，无法记录平时分。")
        tgt = (target or "").strip()
        targets: list[str] = []
        grp_label = ""
        gm = re.search(r"第?\s*([\d一二两三四五六七八九十]+)\s*组", tgt)
        if gm and self._last_groups:
            gidx = parse_cn_int(gm.group(1))
            if gidx and 1 <= gidx <= len(self._last_groups):
                targets = list(self._last_groups[gidx - 1])
                grp_label = f"第 {gidx} 组"
        if not targets:
            for nm in names:
                if nm in tgt and nm not in targets:
                    targets.append(nm)
        if not targets and (not tgt or re.search(r"(刚才|刚刚|当前|这位|他|她|同学)", tgt)):
            targets = [n for n in self._last_picked if n in names]
        if not targets:
            raise ValueError(f"没有在名单里找到“{tgt or '目标学生'}”，可以先点名或直接说出学生姓名。")

        with self._score_lock:
            ledger = self._load_ledger()
            stu = ledger.setdefault("students", {})
            base_map: dict[str, float] = {}
            for p in self._target_excels():
                bm = _base_scores_from_xlsx(p)
                for k, v in bm.items():
                    base_map.setdefault(k, v)
            totals_for_target: dict[str, int] = {}
            sync_totals: dict[str, int] = {}
            sync_bonus: dict[str, int] = {}
            for nm in targets:
                rec = stu.get(nm)
                if rec is None:
                    cur_total = int(round(base_map.get(nm, DEFAULT_BASE_SCORE)))
                    cur_bonus = 0
                else:
                    cur_total = int(round(rec.get("total", base_map.get(nm, DEFAULT_BASE_SCORE))))
                    cur_bonus = int(rec.get("bonus", 0))
                cur_total = max(0, min(150, cur_total + int(delta)))
                cur_bonus += int(delta)
                stu[nm] = {"total": cur_total, "bonus": cur_bonus}
                totals_for_target[nm] = cur_total
                sync_totals[nm] = cur_total
                sync_bonus[nm] = cur_bonus
            ledger.setdefault("logs", []).append(
                {
                    "time": datetime.now().strftime("%m-%d %H:%M"),
                    "names": targets,
                    "delta": int(delta),
                    "reason": reason or grp_label,
                }
            )
            ledger["logs"] = ledger["logs"][-100:]
            self._save_ledger(ledger)
            synced, locked = self._sync_score_to_excels(sync_totals, sync_bonus)

        board = self.get_leaderboard(8)
        self.state = {
            "type": "score",
            "names": targets,
            "group_label": grp_label,
            "delta": int(delta),
            "totals": totals_for_target,
            "leaderboard": board,
            "excel_files": synced,
            "excel_locked": locked,
            "reason": reason,
            "source": src,
            "ts": time.time(),
        }
        self.on_change()
        return self.state

    def show_leaderboard(self, top_n: int = 10) -> dict[str, Any]:
        names, src = load_roster(self.materials)
        if not names:
            raise ValueError("素材文件夹里没有找到名单，暂无平时分榜。")
        board = self.get_leaderboard(top_n)
        self.state = {
            "type": "leaderboard",
            "leaderboard": board,
            "source": src,
            "total_students": len(names),
            "ts": time.time(),
        }
        self.on_change()
        return self.state

    # ------------------------------------------------------------ 倒计时
    def countdown(self, seconds: int) -> dict[str, Any]:
        self._timer_seq += 1
        seq = self._timer_seq
        end = time.time() + seconds
        self.state = {"type": "timer", "seconds": seconds, "end_ts": end, "ts": time.time()}
        self.on_change()

        def ring() -> None:
            time.sleep(max(0.0, end - time.time()))
            if seq != self._timer_seq:
                return  # 已被新的倒计时或“停止”取代
            self.state = {"type": "timer_done", "seconds": seconds, "ts": time.time()}
            self.on_change()
            self.announce("倒计时结束，时间到！")

        threading.Thread(target=ring, daemon=True).start()
        return self.state

    def stop_timer(self) -> None:
        self._timer_seq += 1
        self.state = {}
        self.on_change()

    # ------------------------------------------------------------ 分组
    def group(self, n_groups: int) -> dict[str, Any]:
        names, src = load_roster(self.materials)
        if not names:
            raise ValueError("素材文件夹里没有找到名单，无法分组。")
        n_groups = max(2, min(n_groups, len(names)))
        pool = list(names)
        self.rng.shuffle(pool)
        groups = [pool[i::n_groups] for i in range(n_groups)]
        self._last_groups = [list(g) for g in groups]
        self.state = {"type": "groups", "groups": groups, "source": src, "ts": time.time()}
        self.on_change()
        return self.state

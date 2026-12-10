"""13 款模型的语音别名匹配、按教学任务自动路由，以及与 CodeBuddy CLI 实际模型 ID 的对照。"""
import re
import subprocess
from typing import Any, Optional

from xz_common import normalize_spoken

CREATE_NO_WINDOW = 0x08000000

# 核心产出形态词权重更高，避免“把考核成绩做成PPT”因先命中素材词“成绩”而派错模型
_HIGH_WEIGHT_KEYWORDS: dict[str, int] = {
    "ppt": 4,
    "课件": 4,
    "幻灯片": 4,
    "演示文稿": 4,
    "视频": 4,
    "音频": 4,
    "微课": 4,
    "配音": 4,
    "海报": 3,
    "插画": 3,
    "柱状图": 3,
    "折线图": 3,
    "饼图": 3,
    "对比图": 3,
    "数据分析": 3,
    "可视化": 2,
    "教案": 3,
    "操作卡": 3,
    "任务书": 3,
    "工单": 3,
    "实训手册": 3,
    "试卷": 3,
    "汇总报告": 3,
}


class ModelRouter:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.models: list[dict[str, Any]] = config.get("models", [])
        self.models_by_id = {m["id"]: m for m in self.models}
        self.rules: list[dict[str, Any]] = config.get("task_routing_rules", [])
        fallback_id = config.get("fallback_default_model", "GLM-5.3-Flash")
        self.fallback_model = self.models_by_id.get(fallback_id) or self.models[0]
        # 通用任务/万能兜底的备选模型：首选（如 Hy4 flash）不可用或过载时自动换它（如 Hy4）
        backup_id = (config.get("fallback_backup_model") or "").strip()
        self.backup_model: Optional[dict[str, Any]] = self.models_by_id.get(backup_id) if backup_id else None
        startup_locked_id = (config.get("locked_startup_model") or "").strip()
        self.locked_model: Optional[dict[str, Any]] = (
            self.models_by_id.get(startup_locked_id) if startup_locked_id else None
        )
        self.cli_supported: Optional[set[str]] = None  # None = 未探测

    # ------------------------------------------------------------ 语音别名
    def match_model_alias(self, spoken_text: str) -> Optional[dict[str, Any]]:
        if not spoken_text:
            return None
        norm_input = normalize_spoken(spoken_text)
        if not norm_input:
            return None
        for m in self.models:
            for alias in [m["id"], *m.get("aliases", [])]:
                norm_alias = normalize_spoken(alias)
                if norm_alias and (norm_input == norm_alias or norm_alias in norm_input):
                    return m
        return None

    def auto_route_task(self, task: str) -> tuple[dict[str, Any], str]:
        task_lower = (task or "").lower()
        best_rule: Optional[dict[str, Any]] = None
        best_score = 0
        best_hits: list[str] = []
        for rule in self.rules:
            score = 0
            hits: list[str] = []
            seen_kw: set[str] = set()
            for kw in rule.get("keywords", []):
                kl = kw.lower().strip()
                if kl and kl not in seen_kw and kl in task_lower:
                    seen_kw.add(kl)
                    w = _HIGH_WEIGHT_KEYWORDS.get(kl, 1)
                    score += w
                    hits.append(kw)
            if score > best_score:
                best_score = score
                best_rule = rule
                best_hits = hits
        if best_rule is not None:
            cat = best_rule.get("category", "智能匹配")
            reason = f"{cat}（命中 {'/'.join(best_hits[:3])}）"
            return self.models_by_id.get(best_rule["model_id"], self.fallback_model), reason
        return self.fallback_model, "通用极速响应"

    def resolve_for_task(self, task: str, preferred_model: str = "") -> tuple[dict[str, Any], str]:
        if (preferred_model or "").strip():
            matched = self.match_model_alias(preferred_model)
            if matched:
                return matched, "语音单次指定"
        if self.locked_model is not None:
            return self.locked_model, "语音全局锁定"
        return self.auto_route_task(task)

    def backup_for(self, model: dict[str, Any]) -> Optional[dict[str, Any]]:
        """只有默认模型（通用任务）配了备选；专项模型和老师点名的模型不自动换。"""
        if self.backup_model is not None and model is self.fallback_model and self.backup_model is not model:
            return self.backup_model
        return None

    def catch_all_chain(self) -> tuple[dict[str, Any], Optional[dict[str, Any]]]:
        """万能兜底用的 (首选, 备选)，来自 config.catch_all.models；老师锁定模型时用锁定的。"""
        if self.locked_model is not None:
            return self.locked_model, None
        ids = (self.config.get("catch_all", {}) or {}).get("models") or []
        chain = [self.models_by_id[i] for i in ids if i in self.models_by_id]
        if not chain:
            return self.fallback_model, self.backup_for(self.fallback_model)
        return chain[0], (chain[1] if len(chain) > 1 else None)

    def model_for_lane(self, lane_key: str) -> dict[str, Any]:
        """文本车道等固定场景的默认模型（锁定模型优先）。"""
        if self.locked_model is not None:
            return self.locked_model
        mid = (self.config.get("text_lane", {}) or {}).get(lane_key) or ""
        return self.models_by_id.get(mid, self.fallback_model)

    # ------------------------------------------------------------ CLI 模型对照
    def probe_cli_models(self, cli_exe: Optional[str]) -> Optional[set[str]]:
        """解析 `codebuddy --help` 中的 “Currently supported: (...)” 列表。"""
        if not cli_exe:
            return None
        try:
            out = subprocess.run(
                [cli_exe, "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=40,
                stdin=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            ).stdout
        except Exception:
            return None
        m = re.search(r"Currently supported:\s*\(([^)]*)\)", out or "")
        if not m:
            return None
        self.cli_supported = {x.strip().lower() for x in m.group(1).split(",") if x.strip()}
        return self.cli_supported

    def cli_model_id(self, model: dict[str, Any]) -> tuple[Optional[str], str]:
        """返回 (传给 --model 的 ID 或 None, 说明)。None 表示使用 CLI 默认模型。"""
        explicit = (model.get("cli_id") or "").strip()
        if explicit:
            return explicit, ""
        guess = re.sub(r"\s+", "-", model["id"].strip()).lower()
        if self.cli_supported is None:
            return model["id"], ""  # 未探测时保持旧行为
        if guess in self.cli_supported:
            return guess, ""
        return None, f"{model['id']} 未在当前 CLI 的模型列表中，本次使用 CLI 默认模型（可在 config.json 为该模型填写 cli_id）"

    def mapping_report(self) -> list[str]:
        lines = []
        for m in self.models:
            cid, note = self.cli_model_id(m)
            lines.append(f"{m['id']:<24} -> {cid or '(CLI默认)'}{'  ' + note if note and not cid else ''}")
        return lines

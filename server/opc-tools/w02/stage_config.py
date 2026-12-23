# -*- coding: utf-8 -*-
"""Hot-swappable stage configuration & Skill zip registry for W02 (Py3.6+ stdlib)."""

import json
import os
import threading
from typing import Any, Dict, Optional, Tuple

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_ASSETS_DIR = os.path.join(_BASE_DIR, "w02_assets")
_DEFAULT_CONFIG_FILE = os.path.join(_DEFAULT_ASSETS_DIR, "stage_config.json")
_DEFAULT_SKILLS_DIR = os.path.join(_DEFAULT_ASSETS_DIR, "skills")

# Strict whitelist of allowed zip filenames per stage (prevents path traversal)
SKILL_ZIPS = {
    "1": "opc-s2-stage1-lifeline.zip",
    "2": "opc-s2-stage2-scale.zip",
    "3": "opc-s2-stage3-ceiling.zip",
}

_DEFAULT_CONFIG = {
    "version": "2026-12-23",
    "recommended_tools": {
        "domestic": ["豆包工作台云电脑", "腾讯 WorkBuddy / CodeBuddy"],
        "international": ["Antigravity", "Claude Code", "Codex", "Cursor"],
    },
    "stages": {
        "1": {
            "num": 1,
            "short_label": "第 1 档",
            "expect_tag": "预期1～2",
            "official_name": "预期1～2｜找需求切入点，检查初版商业模式",
            "title": "找需求切入点，检查初版商业模式",
            "subtitle": "副业年 3–10 万 / 全职个体年 15–50 万 · 14 天首单保命账",
            "skill_name": "Skill 1",
            "skill_version": "V1.8",
            "zip_name": "opc-s2-stage1-lifeline.zip",
            "unlock_hint": "",
            "pending_skill_tip": "第 1 档 Skill 压缩包即将开放，放置后即刻可下载",
            "guide_url": "https://scn56ft587i4.feishu.cn/wiki/I1Y6wcJ6ai5reYkpZDaci4VwnCc",
            "guide_password": "",
            "pacing_note": "若你在第 1 站定下的终局预期本就是阶段 1–2（副业或轻全职个体），现在已达成第 2 站主线通关；如预期为阶段 3–4 及以上，可立即领取刚解锁的 Skill 2 继续推进。",
        },
        "2": {
            "num": 2,
            "short_label": "第 2 档",
            "expect_tag": "预期3～4",
            "official_name": "预期3～4｜竞品KSF和规模放量分析",
            "title": "竞品KSF和规模放量分析",
            "subtitle": "工作室年 50–150 万 / 小规模标准化年 150–500 万 · 轻合伙人放量算账",
            "skill_name": "Skill 2",
            "skill_version": "V2.5",
            "zip_name": "opc-s2-stage2-scale.zip",
            "unlock_hint": "提交第 1 档作业后立即解锁",
            "pending_skill_tip": "第 2 档 Skill 压缩包即将开放，放置后即刻可下载",
            "guide_url": "https://scn56ft587i4.feishu.cn/wiki/SHZhw6UUlizHKCkurvOcLqwUnFe",
            "guide_password": "",
            "pacing_note": "若你的终局预期落在阶段 3–4（年 50–500 万工作室或轻合伙人标准化模式），现在已达成第 2 站主线通关；如预期为阶段 5+，可继续领取刚解锁的 Skill 3 推演终局天花板。",
        },
        "3": {
            "num": 3,
            "short_label": "第 3 档",
            "expect_tag": "预期5+",
            "official_name": "预期5+｜市场终局和天花板分析",
            "title": "市场终局和天花板分析",
            "subtitle": "体系化增长年 500 万–1 亿+ · 市场与 AI 双变化、壁垒与双天花板",
            "skill_name": "Skill 3",
            "skill_version": "V2.4",
            "zip_name": "opc-s2-stage3-ceiling.zip",
            "unlock_hint": "提交第 2 档作业后立即解锁",
            "pending_skill_tip": "第 3 档 Skill 压缩包即将开放，放置后即刻可下载",
            "guide_url": "https://scn56ft587i4.feishu.cn/wiki/FZSWw9c0EiNIiUkMko9cy7B8nCf",
            "guide_password": "",
            "pacing_note": "恭喜通关！你的第 2 站三档完整预判、五步法图与核心取舍已全部同步归档至船员总表、进度跟踪表与个人飞书文档。",
        },
    },
}

_cfg_lock = threading.Lock()
_cfg_cache = {"path": "", "mtime": -1.0, "data": None}  # type: Dict[str, Any]


def get_config_file_path() -> str:
    env = (os.environ.get("W02_STAGE_CONFIG_FILE") or "").strip()
    return env or _DEFAULT_CONFIG_FILE


def get_skills_dir() -> str:
    env = (os.environ.get("W02_SKILLS_DIR") or "").strip()
    return env or _DEFAULT_SKILLS_DIR


def load_raw_stage_config() -> Dict[str, Any]:
    """Load stage_config.json with mtime-based hot reload (zero restart needed)."""
    path = get_config_file_path()
    with _cfg_lock:
        if os.path.isfile(path):
            try:
                mtime = os.path.getmtime(path)
                if _cfg_cache["path"] == path and _cfg_cache["mtime"] == mtime and _cfg_cache["data"] is not None:
                    return _cfg_cache["data"]
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict) and isinstance(loaded.get("stages"), dict):
                    _cfg_cache["path"] = path
                    _cfg_cache["mtime"] = mtime
                    _cfg_cache["data"] = loaded
                    return loaded
            except Exception:
                pass
        return _DEFAULT_CONFIG


def resolve_skill_zip(stage: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Resolve whitelisted skill zip path safely. Returns (abs_path, filename, error_msg)."""
    st = str(stage or "").strip()
    if st not in SKILL_ZIPS:
        return None, None, "无效的 stage 参数（仅支持 1 / 2 / 3）"
    raw_cfg = load_raw_stage_config()
    st_cfg = (raw_cfg.get("stages") or {}).get(st) or _DEFAULT_CONFIG["stages"][st]
    # Enforce whitelist filename so config edits cannot cause path traversal
    fname = SKILL_ZIPS[st]
    skills_dir = os.path.realpath(get_skills_dir())
    target = os.path.realpath(os.path.join(skills_dir, fname))
    if not (target == os.path.join(skills_dir, fname) and target.startswith(skills_dir + os.sep)):
        return None, fname, "非法路径访问"
    if not os.path.isfile(target):
        tip = st_cfg.get("pending_skill_tip") or ("第 %s 档 Skill 压缩包即将开放，放置后即刻可下载" % st)
        return None, fname, tip
    return target, fname, None


def get_public_config() -> Dict[str, Any]:
    """Build live /opc/api/w02/config response including real-time skill_ready status."""
    raw = load_raw_stage_config()
    stages_out = {}  # type: Dict[str, Dict[str, Any]]
    raw_stages = raw.get("stages") or {}
    for st in ("1", "2", "3"):
        base = dict(_DEFAULT_CONFIG["stages"][st])
        override = raw_stages.get(st)
        if isinstance(override, dict):
            base.update(override)
        base["num"] = int(st)
        base["zip_name"] = SKILL_ZIPS[st]
        fpath, _, _ = resolve_skill_zip(st)
        base["skill_ready"] = bool(fpath)
        base["skill_size_bytes"] = os.path.getsize(fpath) if fpath else 0
        stages_out[st] = base

    return {
        "ok": True,
        "version": str(raw.get("version") or _DEFAULT_CONFIG["version"]),
        "recommended_tools": raw.get("recommended_tools") or _DEFAULT_CONFIG["recommended_tools"],
        "stages": stages_out,
    }

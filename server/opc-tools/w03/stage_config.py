# -*- coding: utf-8 -*-
"""Hot-swappable configuration & official asset whitelist for W03 (Py3.6+ stdlib)."""

import hashlib
import json
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_ASSETS_DIR = os.path.join(_BASE_DIR, "w03_assets")
_DEFAULT_FILES_DIR = os.path.join(_DEFAULT_ASSETS_DIR, "files")
_DEFAULT_SCHEMA_FILE = os.path.join(_DEFAULT_ASSETS_DIR, "schema_config.json")

DOUBAO_WORKBENCH_URL = "https://www.doubao.com/download/desktop"
WORKBUDDY_OFFICIAL_URL = "https://www.workbuddy.cn/"

# Strict 4-asset whitelist (Skill 4 is STRICTLY FORBIDDEN and NEVER listed here)
OFFICIAL_ASSETS = {
    "skill1": {
        "key": "skill1",
        "filename": "找需求_Skill1_画清用户模型与更新假设.zip",
        "label": "Skill 1（画清用户模型与更新假设 .zip）",
        "short_label": "Skill 1 (.zip)",
        "unlock_min": 1,
        "free_download": True,
        "content_type": "application/zip",
        "expected_size": 33771,
        "expected_sha256": "696226afca11481f80f5958afe17f7d3a8528dcbc12b574a63dfb83e56cc5260",
    },
    "skill2": {
        "key": "skill2",
        "filename": "找需求_Skill2_找种子用户与访谈计划.zip",
        "label": "Skill 2（找种子用户与访谈计划 .zip）",
        "short_label": "Skill 2 (.zip)",
        "unlock_min": 2,
        "free_download": False,
        "content_type": "application/zip",
        "expected_size": 46461,
        "expected_sha256": "f50a7157448f1d26f620984e60251839a362872005b0d5c36a4e6c786462351e",
    },
    "skill3": {
        "key": "skill3",
        "filename": "找需求_Skill3_单场访谈分析报告与迭代.zip",
        "label": "Skill 3（单场用户访谈分析 .zip）",
        "short_label": "Skill 3 (.zip)",
        "unlock_min": 3,
        "free_download": False,
        "content_type": "application/zip",
        "expected_size": 56141,
        "expected_sha256": "ac930fec3c2b00b9525ec70f80ca84ebf1b4677c6e829dd77bcf699e5896fdf8",
    },
    "template": {
        "key": "template",
        "filename": "第3关通关模板_用户自主分析与需求推演.md",
        "label": "第 3 关通关模板（用户自主分析与需求推演 .md）",
        "short_label": "第 3 关通关模板 (.md)",
        "unlock_min": 3,
        "free_download": False,
        "content_type": "text/markdown; charset=utf-8",
        "expected_size": 15606,
        "expected_sha256": "7bd7bdd71c12516dc46a5594794c61b38188943f6bb31efcd25a93aebcaf1d29",
    },
}  # type: Dict[str, Dict[str, Any]]

SURVEY_TIERS = [
    {
        "value": "拿到预付费",
        "label": "拿到预付费",
        "desc": "已有用户为最小方案或试水服务付款",
    },
    {
        "value": "锁定共创",
        "label": "锁定共创",
        "desc": "已有核心用户约好时间或发来资料一起试跑",
    },
    {
        "value": "继续深入沟通推进试水",
        "label": "继续深入沟通推进试水",
        "desc": "已筛清人群与真卡点，正推进试跑或收款",
    },
    {
        "value": "及时止损换向",
        "label": "及时止损换向",
        "desc": "凭一手真实反馈确认原方向不划算，果断换切口或换向",
    },
]  # type: List[Dict[str, str]]

VALID_SURVEY_TIERS = frozenset(item["value"] for item in SURVEY_TIERS)

STAGES_SPEC = {
    "1": {
        "num": 1,
        "code": "W03-1",
        "node_option": "W03-1 用户模型",
        "card_title": "W03-1｜画清用户模型",
        "title": "画清用户模型与更新假设",
        "subtitle": "把第 2 关 1～3 份 .md 报告交给 Skill 1，拆清用户 5 层心智与纯需求假设",
        "step_guide": "① 跑完 Skill 1 拿到完整《用户模型报告 .md》与一句话 → ② 先把「完整《用户模型报告 .md》+ 一句话」发微信大群 → ③ 回到本页提交，立刻自动解锁 Skill 2",
        "unlock_hint": "",
        "min_summary_chars": 30,
        "min_md_chars": 100,
        "assets": ["skill1"],
        "unlocks_assets": ["skill2"],
        "report_label": "用户模型报告（.md）",
        "summary_label": "小作业 1 一句话总结",
        "summary_hint": "建议 120–240 字，写清你的核心目标用户分层、关键需求假设与下一步验证重点",
        "group_check_label": "我已先将完整《用户模型报告 .md》和一句话发到实战营微信大群",
        "file_slug": "用户模型",
    },
    "2": {
        "num": 2,
        "code": "W03-2",
        "node_option": "W03-2 渠道与访谈计划",
        "card_title": "W03-2｜渠道与访谈计划",
        "title": "找种子用户渠道与访谈计划",
        "subtitle": "出完计划即可交作业，不用等聊完第 1 场！交完立刻一次解锁 Skill 3 + 第 3 关通关模板",
        "step_guide": "① 跑完 Skill 2 出完渠道与访谈框架就能交（不用等聊完第 1 场！）→ ② 报告末尾已自动帮你写好可直接复制的一句话，直接发大群并贴到下面提交即可解锁 Skill 3 + 第 3 关通关模板",
        "unlock_hint": "提交节点 1（W03-1 用户模型）后立即自动解锁",
        "min_summary_chars": 20,
        "min_md_chars": 100,
        "assets": ["skill2"],
        "unlocks_assets": ["skill3", "template"],
        "report_label": "《渠道与访谈计划 .md》",
        "summary_label": "小作业 2 一句话",
        "summary_hint": "报告末尾已自动帮你写好可直接复制的一句话，直接发大群并贴到下面提交即可解锁",
        "group_check_label": "我已先将这句话发到实战营微信大群",
        "file_slug": "渠道与访谈计划",
    },
    "3": {
        "num": 3,
        "code": "W03-3",
        "node_option": "W03-3 需求推演终稿",
        "card_title": "W03-3｜需求推演终稿",
        "title": "用户需求推演报告终稿",
        "subtitle": "不卡死聊多少场，拿到真实反馈后先让 AI 按通关模板起草初稿、自己理解手改定稿（也可直接亲手填写），提交后由老师逐份人工审阅发证",
        "step_guide": "① 不卡死聊多少场，拿到清晰真实反馈后，先把多份访谈报告 + 通关模板发任意 AI 起草初稿，自己逐行理解手改定稿（也可直接亲手填写）→ ② 先把第五步 4 要素完整总结话发微信大群 → ③ 回到本页提交最终大作业，等待老师人工审阅发证",
        "unlock_hint": "提交节点 2（W03-2 渠道与访谈计划）后一次解锁 Skill 3 + 通关模板",
        "min_summary_chars": 50,
        "min_md_chars": 150,
        "assets": ["skill3", "template"],
        "unlocks_assets": [],
        "report_label": "《用户需求推演报告 .md》",
        "summary_label": "第五步 4 要素完整总结话",
        "summary_hint": "建议 150–260 字，包含：① 需求假设验证、② 核心风险解除、③ 瞄准场景与用户、④ 本次调研档位",
        "group_check_label": "我已先将 4 要素完整总结话发到实战营微信大群",
        "file_slug": "需求推演终稿",
    },
}  # type: Dict[str, Dict[str, Any]]

_schema_lock = threading.Lock()
_schema_cache = {"path": "", "mtime": -1.0, "data": None}  # type: Dict[str, Any]


def get_files_dir() -> str:
    env = (os.environ.get("W03_ASSETS_DIR") or "").strip()
    return env or _DEFAULT_FILES_DIR


def get_schema_file_path() -> str:
    env = (os.environ.get("W03_SCHEMA_CONFIG_FILE") or "").strip()
    return env or _DEFAULT_SCHEMA_FILE


def load_schema_config() -> Dict[str, Any]:
    path = get_schema_file_path()
    loaded = {}  # type: Dict[str, Any]
    with _schema_lock:
        if os.path.isfile(path):
            try:
                mtime = os.path.getmtime(path)
                if _schema_cache["path"] == path and _schema_cache["mtime"] == mtime and _schema_cache["data"] is not None:
                    loaded = dict(_schema_cache["data"])
                else:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        _schema_cache["path"] = path
                        _schema_cache["mtime"] = mtime
                        _schema_cache["data"] = data
                        loaded = dict(data)
            except Exception:
                loaded = {}

    app_token = (os.environ.get("W03_FEISHU_APP_TOKEN") or loaded.get("app_token") or "QgYdb1dN4ae7kIsq4RvcZ0I9np7").strip()
    master_table_id = (os.environ.get("W03_FEISHU_MASTER_TABLE_ID") or loaded.get("master_table_id") or "tblvPBcPTZXR0ulX").strip()
    detail_table_id = (os.environ.get("W03_FEISHU_DETAIL_TABLE_ID") or loaded.get("detail_table_id") or "").strip()

    loaded["app_token"] = app_token
    loaded["master_table_id"] = master_table_id
    loaded["detail_table_id"] = detail_table_id
    loaded.setdefault("detail_table_name", "第3关找需求作业提交明细表")
    loaded.setdefault("detail_fields", {})
    loaded.setdefault("master_fields", {})
    return loaded


def resolve_asset(key: str) -> Tuple[Optional[str], Optional[Dict[str, Any]], Optional[str]]:
    """Resolve whitelisted official asset by key. Unknown keys (incl. skill4) ALWAYS fail with 'not_found'."""
    k = str(key or "").strip().lower()
    if k not in OFFICIAL_ASSETS:
        return None, None, "not_found"
    spec = dict(OFFICIAL_ASSETS[k])
    fname = spec["filename"]
    files_dir = os.path.realpath(get_files_dir())
    target = os.path.realpath(os.path.join(files_dir, fname))
    if not (target == os.path.join(files_dir, fname) and target.startswith(files_dir + os.sep)):
        return None, spec, "invalid_path"
    if not os.path.isfile(target):
        return None, spec, "file_missing"
    return target, spec, None


def compute_file_sha256(fpath: str) -> str:
    h = hashlib.sha256()
    with open(fpath, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_template_text() -> Dict[str, Any]:
    fpath, spec, err = resolve_asset("template")
    if err or not fpath or not spec:
        raise RuntimeError("第 3 关通关模板文件不可用：%s" % (err or "missing"))
    with open(fpath, "rb") as f:
        raw = f.read()
    return {
        "ok": True,
        "key": "template",
        "filename": spec["filename"],
        "size_bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "content": raw.decode("utf-8"),
    }


def build_asset_descriptor(key: str, unlocked_max: int) -> Dict[str, Any]:
    spec = OFFICIAL_ASSETS[key]
    fpath, _, _ = resolve_asset(key)
    unlocked = bool(spec.get("free_download")) or int(unlocked_max) >= int(spec["unlock_min"])
    return {
        "key": key,
        "filename": spec["filename"],
        "label": spec["label"],
        "short_label": spec["short_label"],
        "unlock_min": spec["unlock_min"],
        "free_download": bool(spec.get("free_download")),
        "unlocked": unlocked,
        "ready": bool(fpath),
        "size_bytes": os.path.getsize(fpath) if fpath else 0,
        "download_url": "/opc/api/w03/asset?key=%s" % key,
        "supports_copy_text": key == "template",
        "supports_preview": key == "template",
    }


def get_unlocked_assets(unlocked_max: int) -> List[Dict[str, Any]]:
    out = []  # type: List[Dict[str, Any]]
    for k in ("skill1", "skill2", "skill3", "template"):
        desc = build_asset_descriptor(k, unlocked_max)
        if desc["unlocked"]:
            out.append(desc)
    return out


def get_public_config() -> Dict[str, Any]:
    top_asset = build_asset_descriptor("skill1", unlocked_max=1)
    stages_out = {}  # type: Dict[str, Any]
    for k in ("1", "2", "3"):
        st = dict(STAGES_SPEC[k])
        st["asset_specs"] = [build_asset_descriptor(ak, unlocked_max=3) for ak in st["assets"]]
        stages_out[k] = st
    return {
        "ok": True,
        "version": "2027-01-01",
        "top_asset": top_asset,
        "stages": stages_out,
        "survey_tiers": list(SURVEY_TIERS),
        "recommended_tools": {
            "domestic": [
                {"name": "豆包工作台云电脑", "url": DOUBAO_WORKBENCH_URL},
                {"name": "腾讯 WorkBuddy", "url": WORKBUDDY_OFFICIAL_URL},
            ],
            "international": ["Antigravity", "Claude Code", "Codex", "Cursor"],
            "start_prompt": "学习这个技能",
        },
    }

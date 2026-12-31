# -*- coding: utf-8 -*-
"""W03 Station 3 (找需求) business service: names, dual-source status, history, and dual-write submit.

Pure Python 3.6+ standard library.
"""

import base64
import datetime
import hashlib
import json
import os
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

import config
from w02 import feishu_api
from w03 import feishu_sync, stage_config

MAX_MD_BYTES = 5 * 1024 * 1024
MAX_IMG_BYTES = 20 * 1024 * 1024
MAX_DETAIL_BODY_CHARS = 15000
CONSISTENCY_GRACE_SECONDS = 120.0

NAMES_TTL = float(os.environ.get("W03_NAMES_TTL", "120"))
STATUS_TTL = float(os.environ.get("W03_STATUS_TTL", "20"))

_NAMES_LOCK = threading.Lock()
_NAMES_CACHE = {"data": None, "ts": 0.0}  # type: Dict[str, Any]
_STATUS_GUARD = threading.Lock()
_STATUS_CACHE = {}  # type: Dict[str, Dict[str, Any]]
_STATUS_LOCKS = {}  # type: Dict[str, threading.Lock]
_STORE_LOCK = threading.RLock()

_CLIENT_LOCK = threading.Lock()
_client = None  # type: Optional[Any]


def _bj_now_dt() -> datetime.datetime:
    return datetime.datetime.utcnow() + datetime.timedelta(hours=8)


def _bj_now_str() -> str:
    return _bj_now_dt().strftime("%Y-%m-%d %H:%M:%S")


def _bj_ts_ms_to_str(ts_ms: Any) -> str:
    try:
        v = float(ts_ms)
        if v <= 0:
            return ""
        if v > 1e12:
            v = v / 1000.0
        dt = datetime.datetime.utcfromtimestamp(v) + datetime.timedelta(hours=8)
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ts_ms or "")


def get_data_dir() -> str:
    env_dir = (os.environ.get("W03_DATA_DIR") or "").strip()
    if env_dir:
        return env_dir
    return os.path.join(str(config.DATA_DIR), "w03")


def _user_store_path(name: str) -> str:
    norm = (name or "").strip().encode("utf-8")
    digest = hashlib.sha256(norm).hexdigest()[:24]
    return os.path.join(get_data_dir(), "users", digest + ".json")


def load_local_user_state(name: str) -> Optional[Dict[str, Any]]:
    path = _user_store_path(name)
    with _STORE_LOCK:
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("name") == (name or "").strip():
                return data
        except Exception:
            return None
    return None


def save_local_user_state(name: str, state: Dict[str, Any]) -> None:
    path = _user_store_path(name)
    parent = os.path.dirname(path)
    with _STORE_LOCK:
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:6])
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def delete_local_user_state(name: str) -> bool:
    path = _user_store_path(name)
    with _STORE_LOCK:
        if os.path.isfile(path):
            os.remove(path)
            invalidate_status_cache(name)
            return True
    return False


def set_client(mock_client: Optional[Any]) -> None:
    global _client
    with _CLIENT_LOCK:
        _client = mock_client
    invalidate_all_caches()


def get_client() -> Any:
    global _client
    with _CLIENT_LOCK:
        if _client is not None:
            return _client
        app_id = os.environ.get("W03_FEISHU_APP_ID", "").strip() or os.environ.get("W02_FEISHU_APP_ID", "").strip() or config.FEISHU_APP_ID
        app_secret = os.environ.get("W03_FEISHU_APP_SECRET", "").strip() or os.environ.get("W02_FEISHU_APP_SECRET", "").strip() or config.FEISHU_APP_SECRET
        if not (app_id and app_secret):
            raise RuntimeError("飞书应用凭据未配置（请检查 FEISHU_APP_ID / FEISHU_APP_SECRET）")
        _client = feishu_api.FeishuClient(app_id, app_secret)
        return _client


def is_ready() -> Tuple[bool, Optional[str]]:
    if _client is not None:
        return True, None
    app_id = os.environ.get("W03_FEISHU_APP_ID", "").strip() or os.environ.get("W02_FEISHU_APP_ID", "").strip() or config.FEISHU_APP_ID
    app_secret = os.environ.get("W03_FEISHU_APP_SECRET", "").strip() or os.environ.get("W02_FEISHU_APP_SECRET", "").strip() or config.FEISHU_APP_SECRET
    if app_id and app_secret:
        return True, None
    return False, "飞书应用凭据未配置（FEISHU_APP_ID / FEISHU_APP_SECRET）"


def _status_lock(name: str) -> threading.Lock:
    with _STATUS_GUARD:
        return _STATUS_LOCKS.setdefault(name, threading.Lock())


def invalidate_status_cache(name: Optional[str] = None) -> None:
    with _STATUS_GUARD:
        if name is None:
            _STATUS_CACHE.clear()
        else:
            _STATUS_CACHE.pop((name or "").strip(), None)


def invalidate_all_caches() -> None:
    with _NAMES_LOCK:
        _NAMES_CACHE["data"] = None
        _NAMES_CACHE["ts"] = 0.0
    invalidate_status_cache(None)


def visible_len(text: str) -> int:
    return len(re.sub(r"[`*_>#\s]+", "", text or ""))


def sniff_image(data: bytes) -> Optional[str]:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _image_mime(data: bytes) -> str:
    ext = sniff_image(data)
    if ext == ".png":
        return "image/png"
    if ext == ".jpg":
        return "image/jpeg"
    if ext == ".gif":
        return "image/gif"
    if ext == ".webp":
        return "image/webp"
    return "application/octet-stream"


def _safe_filename(name: Optional[str], default: str, max_len: int = 120) -> str:
    base = (name or "").replace("\\", "/").split("/")[-1].strip()
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", base).strip(" .")
    if not base:
        base = default
    if len(base) > max_len:
        root, ext = os.path.splitext(base)
        base = root[: max(1, max_len - len(ext))] + ext
    return base


def _safe_image_filename(name: Optional[str], ext: str) -> str:
    default_name = "W03-1-用户模型图" + ext
    safe = _safe_filename(name, default_name)
    stem, cur_ext = os.path.splitext(safe)
    cur_lower = cur_ext.lower()
    if cur_lower == ".jpeg" and ext == ".jpg":
        return safe
    if cur_lower != ext:
        return (stem or "W03-1-用户模型图") + ext
    return safe


def list_names() -> List[str]:
    with _NAMES_LOCK:
        now = time.time()
        if NAMES_TTL > 0 and _NAMES_CACHE["data"] is not None and now - _NAMES_CACHE["ts"] < NAMES_TTL:
            return list(_NAMES_CACHE["data"])
        c = get_client()
        names = feishu_sync.list_master_names(c)
        if NAMES_TTL > 0 and names:
            _NAMES_CACHE["data"] = names
            _NAMES_CACHE["ts"] = time.time()
        return list(names)


def find_master_member(name: str) -> Optional[Dict[str, Any]]:
    c = get_client()
    return feishu_sync.find_master_member(c, name)


def _compute_unlocked_max(nodes: Dict[str, Dict[str, Any]]) -> int:
    unlocked = 1
    n1 = bool((nodes.get("1") or {}).get("submitted"))
    n2 = bool((nodes.get("2") or {}).get("submitted"))
    if n1:
        unlocked = 2
    if n2:
        unlocked = 3
    return unlocked


def _parse_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in ("true", "1", "yes", "on")


def _parse_int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except Exception:
        return default


def _first_attachment_info(val: Any) -> Tuple[str, str]:
    if isinstance(val, list) and val:
        first = val[0]
        if isinstance(first, dict):
            return str(first.get("file_token") or ""), str(first.get("name") or "")
    return "", ""


def _parse_detail_row(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    f = rec.get("fields") or {}
    node_opt = feishu_sync.cell_text(f.get("提交节点"))
    node_num = feishu_sync.OPTION_TO_NODE.get(node_opt)
    if not node_num:
        return None
    ts_raw = f.get("提交时间")
    try:
        ts_ms = int(float(ts_raw)) if ts_raw is not None else 0
    except Exception:
        ts_ms = 0
    md_tok, md_name = _first_attachment_info(f.get("完整报告md"))
    img_tok, img_name = _first_attachment_info(f.get("用户模型图"))
    return {
        "record_id": str(rec.get("record_id") or ""),
        "submission_id": feishu_sync.cell_text(f.get("提交ID")),
        "node": node_num,
        "node_option": node_opt,
        "version": max(1, _parse_int(f.get("提交版次"), 1)),
        "is_latest": _parse_bool(f.get("是否最新版本")),
        "submitted_ts_ms": ts_ms,
        "submitted_at": _bj_ts_ms_to_str(ts_ms),
        "summary": feishu_sync.cell_text(f.get("一句话/4要素总结")),
        "report_text": feishu_sync.cell_text(f.get("完整报告正文")),
        "md_file_token": md_tok,
        "report_name": md_name,
        "img_file_token": img_tok,
        "image_name": img_name,
        "has_image": bool(img_tok),
        "survey_tier": feishu_sync.cell_text(f.get("调研档位")),
        "posted_in_group": _parse_bool(f.get("是否已发大群")),
        "review_status": feishu_sync.cell_text(f.get("审核状态")),
    }


def _build_nodes_from_sources(
    master_fields: Dict[str, Any],
    detail_rows: List[Dict[str, Any]],
    local_state: Optional[Dict[str, Any]],
    include_recent_local: bool,
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    parsed_rows = []  # type: List[Dict[str, Any]]
    for rec in detail_rows:
        p = _parse_detail_row(rec)
        if p:
            parsed_rows.append(p)
    parsed_rows.sort(key=lambda x: (x.get("submitted_ts_ms", 0), x.get("version", 0)), reverse=True)

    nodes_out = {}  # type: Dict[str, Dict[str, Any]]
    for node_num in (1, 2, 3):
        key = str(node_num)
        node_rows = [r for r in parsed_rows if r["node"] == node_num]
        latest = node_rows[0] if node_rows else None
        master_status_val = feishu_sync.cell_text(master_fields.get(feishu_sync.MASTER_NODE_STATUS_FIELD[node_num]))
        master_submitted = master_status_val == "已提交"

        if node_num == 1:
            m_summary = feishu_sync.cell_text(master_fields.get("W03-1-一句话"))
            m_md_tok, m_md_name = _first_attachment_info(master_fields.get("W03-1-完整报告md"))
            m_img_tok, m_img_name = _first_attachment_info(master_fields.get("W03-1-用户模型图"))
            m_tier = ""
        elif node_num == 2:
            m_summary = feishu_sync.cell_text(master_fields.get("W03-2-一句话"))
            m_md_tok, m_md_name = _first_attachment_info(master_fields.get("W03-2-渠道访谈计划md"))
            m_img_tok, m_img_name = "", ""
            m_tier = ""
        else:
            m_summary = feishu_sync.cell_text(master_fields.get("W03-3-4要素总结"))
            m_md_tok, m_md_name = _first_attachment_info(master_fields.get("W03-3-需求推演终稿md"))
            m_img_tok, m_img_name = "", ""
            m_tier = feishu_sync.cell_text(master_fields.get("W03-调研档位"))

        submitted = bool(master_submitted or latest is not None)
        version_count = len(node_rows) if node_rows else (1 if master_submitted else 0)
        entry = {
            "node": node_num,
            "submitted": submitted,
            "status_label": "已提交" if submitted else "未提交",
            "submission_id": latest["submission_id"] if latest else "",
            "version": latest["version"] if latest else version_count,
            "version_count": version_count,
            "submitted_at": (latest["submitted_at"] if latest else _bj_ts_ms_to_str(master_fields.get("W03-最新提交时间"))) if submitted else "",
            "summary": (latest["summary"] if latest and latest.get("summary") else m_summary) if submitted else "",
            "report_name": (latest["report_name"] if latest and latest.get("report_name") else m_md_name) if submitted else "",
            "md_file_token": (latest["md_file_token"] if latest and latest.get("md_file_token") else m_md_tok) if submitted else "",
            "has_image": bool((latest and latest.get("has_image")) or m_img_tok) if node_num == 1 else False,
            "img_file_token": (latest["img_file_token"] if latest and latest.get("img_file_token") else m_img_tok) if node_num == 1 else "",
            "image_name": (latest["image_name"] if latest and latest.get("image_name") else m_img_name) if node_num == 1 else "",
            "survey_tier": (latest["survey_tier"] if latest and latest.get("survey_tier") else m_tier) if node_num == 3 else "",
            "posted_in_group": latest["posted_in_group"] if latest else False,
            "review_status": (latest["review_status"] if latest else ("待老师审阅" if node_num == 3 else "自动解锁小作业")) if submitted else "",
        }  # type: Dict[str, Any]

        # Eventual consistency protection immediately after submit
        if include_recent_local and local_state:
            loc_node = (local_state.get("nodes") or {}).get(key)
            if isinstance(loc_node, dict) and loc_node.get("submitted"):
                loc_ver = int(loc_node.get("version") or 1)
                if (not entry["submitted"]) or (loc_ver > int(entry["version"] or 0)):
                    entry.update({
                        "submitted": True,
                        "status_label": "已提交",
                        "submission_id": loc_node.get("submission_id") or entry["submission_id"],
                        "version": max(loc_ver, int(entry["version"] or 0)),
                        "version_count": max(loc_ver, int(entry["version_count"] or 0)),
                        "submitted_at": loc_node.get("submitted_at") or entry["submitted_at"],
                        "summary": loc_node.get("summary") or entry["summary"],
                        "report_name": loc_node.get("report_name") or entry["report_name"],
                        "md_file_token": loc_node.get("md_file_token") or entry["md_file_token"],
                        "has_image": bool(loc_node.get("has_image") or entry["has_image"]) if node_num == 1 else False,
                        "img_file_token": loc_node.get("img_file_token") or entry["img_file_token"] if node_num == 1 else "",
                        "image_name": loc_node.get("image_name") or entry["image_name"] if node_num == 1 else "",
                        "survey_tier": loc_node.get("survey_tier") or entry["survey_tier"] if node_num == 3 else "",
                        "posted_in_group": bool(loc_node.get("posted_in_group")),
                        "review_status": loc_node.get("review_status") or entry["review_status"],
                    })

        nodes_out[key] = entry

    return nodes_out, parsed_rows


def _build_status_from_local(name: str, local_state: Dict[str, Any], degraded_reason: str) -> Dict[str, Any]:
    nodes_out = {}  # type: Dict[str, Dict[str, Any]]
    loc_nodes = local_state.get("nodes") or {}
    for node_num in (1, 2, 3):
        key = str(node_num)
        ln = loc_nodes.get(key) or {}
        sub = bool(ln.get("submitted"))
        nodes_out[key] = {
            "node": node_num,
            "submitted": sub,
            "status_label": "已提交" if sub else "未提交",
            "submission_id": ln.get("submission_id") or "",
            "version": int(ln.get("version") or 0),
            "version_count": int(ln.get("version_count") or ln.get("version") or 0),
            "submitted_at": ln.get("submitted_at") or "",
            "summary": ln.get("summary") or "",
            "report_name": ln.get("report_name") or "",
            "has_image": bool(ln.get("has_image")) if node_num == 1 else False,
            "image_name": ln.get("image_name") or "" if node_num == 1 else "",
            "survey_tier": ln.get("survey_tier") or "" if node_num == 3 else "",
            "posted_in_group": bool(ln.get("posted_in_group")),
            "review_status": ln.get("review_status") or "",
        }
    unlocked_max = _compute_unlocked_max(nodes_out)
    return {
        "ok": True,
        "name": name,
        "record_id": local_state.get("master_record_id") or "",
        "unlockedMax": unlocked_max,
        "completed": [n for n in (1, 2, 3) if nodes_out[str(n)]["submitted"]],
        "nodes": nodes_out,
        "unlocked_assets": stage_config.get_unlocked_assets(unlocked_max),
        "degraded": True,
        "degraded_reason": degraded_reason[:160],
    }


def _strip_internal_tokens(nodes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    clean = {}  # type: Dict[str, Dict[str, Any]]
    for k, v in nodes.items():
        clean[k] = {
            "node": v["node"],
            "submitted": v["submitted"],
            "status_label": v["status_label"],
            "submission_id": v.get("submission_id", ""),
            "version": v.get("version", 0),
            "version_count": v.get("version_count", 0),
            "submitted_at": v.get("submitted_at", ""),
            "summary": v.get("summary", ""),
            "report_name": v.get("report_name", ""),
            "has_image": bool(v.get("has_image")),
            "image_name": v.get("image_name", ""),
            "survey_tier": v.get("survey_tier", ""),
            "posted_in_group": bool(v.get("posted_in_group")),
            "review_status": v.get("review_status", ""),
        }
    return clean


def get_status(name: str, force: bool = False, reconcile: bool = False) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "昵称为空"}
    if not force and not reconcile and STATUS_TTL > 0:
        with _STATUS_GUARD:
            hit = _STATUS_CACHE.get(name)
        if hit and time.time() - hit["ts"] < STATUS_TTL:
            out = dict(hit["data"])
            out["unlocked_assets"] = stage_config.get_unlocked_assets(out.get("unlockedMax", 1))
            return out

    lock = _status_lock(name)
    with lock:
        if not force and not reconcile and STATUS_TTL > 0:
            with _STATUS_GUARD:
                hit = _STATUS_CACHE.get(name)
            if hit and time.time() - hit["ts"] < STATUS_TTL:
                out = dict(hit["data"])
                out["unlocked_assets"] = stage_config.get_unlocked_assets(out.get("unlockedMax", 1))
                return out

        local_state = load_local_user_state(name)
        c = get_client()
        try:
            master_rec = feishu_sync.find_master_member(c, name)
            if not master_rec:
                return {"ok": False, "error": "未在《船员总表》中找到昵称「%s」，请核对群昵称后重试" % name}
            detail_rows = feishu_sync.list_detail_records_for_user(c, name)
            include_recent = bool(
                (not reconcile)
                and local_state
                and (time.time() - float(local_state.get("last_write_ts") or 0.0)) < CONSISTENCY_GRACE_SECONDS
            )
            nodes_full, _ = _build_nodes_from_sources(
                master_rec.get("fields") or {},
                detail_rows,
                local_state,
                include_recent_local=include_recent,
            )
            # If both Feishu tables authoritatively show zero submissions, purge stale local cache
            if (not include_recent) and local_state and not any(nodes_full[str(n)]["submitted"] for n in (1, 2, 3)):
                delete_local_user_state(name)
            unlocked_max = _compute_unlocked_max(nodes_full)
            nodes_public = _strip_internal_tokens(nodes_full)
            result = {
                "ok": True,
                "name": name,
                "record_id": str(master_rec.get("record_id") or ""),
                "unlockedMax": unlocked_max,
                "completed": [n for n in (1, 2, 3) if nodes_public[str(n)]["submitted"]],
                "nodes": nodes_public,
                "unlocked_assets": stage_config.get_unlocked_assets(unlocked_max),
                "degraded": False,
            }
            if STATUS_TTL > 0:
                with _STATUS_GUARD:
                    _STATUS_CACHE[name] = {"data": result, "ts": time.time()}
            return dict(result)
        except Exception as exc:
            if local_state:
                return _build_status_from_local(name, local_state, str(exc))
            return {"ok": False, "error": "查询第 3 关进度失败：%s" % str(exc)[:180]}


def get_history(name: str) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "昵称为空"}
    local_state = load_local_user_state(name)
    c = get_client()
    feishu_ok = False
    master_fields = {}  # type: Dict[str, Any]
    detail_rows = []  # type: List[Dict[str, Any]]
    err_msg = ""
    try:
        master_rec = feishu_sync.find_master_member(c, name)
        if not master_rec:
            return {"ok": False, "error": "未在《船员总表》中找到昵称「%s」" % name}
        master_fields = master_rec.get("fields") or {}
        detail_rows = feishu_sync.list_detail_records_for_user(c, name)
        feishu_ok = True
    except Exception as exc:
        err_msg = str(exc)

    if not feishu_ok:
        if not local_state:
            return {"ok": False, "error": "读取第 3 关历史记录失败：%s" % err_msg[:180]}
        loc_nodes = local_state.get("nodes") or {}
        out_nodes = {}  # type: Dict[str, Dict[str, Any]]
        for n in (1, 2, 3):
            k = str(n)
            ln = loc_nodes.get(k) or {}
            out_nodes[k] = {
                "node": n,
                "submitted": bool(ln.get("submitted")),
                "submission_id": ln.get("submission_id") or "",
                "version": int(ln.get("version") or 0),
                "version_count": int(ln.get("version_count") or ln.get("version") or 0),
                "submitted_at": ln.get("submitted_at") or "",
                "summary": ln.get("summary") or "",
                "report_name": ln.get("report_name") or "",
                "report_text": ln.get("report_text") or "",
                "has_report": bool(ln.get("report_text")),
                "has_image": bool(ln.get("image_data_url") or ln.get("has_image")) if n == 1 else False,
                "image": ln.get("image_data_url") or "" if n == 1 else "",
                "image_name": ln.get("image_name") or "" if n == 1 else "",
                "survey_tier": ln.get("survey_tier") or "" if n == 3 else "",
                "posted_in_group": bool(ln.get("posted_in_group")),
                "review_status": ln.get("review_status") or "",
            }
        return {
            "ok": True,
            "name": name,
            "nodes": out_nodes,
            "timeline": list(local_state.get("timeline") or []),
            "degraded": True,
        }

    include_recent = bool(
        local_state and (time.time() - float(local_state.get("last_write_ts") or 0.0)) < CONSISTENCY_GRACE_SECONDS
    )
    nodes_full, parsed_rows = _build_nodes_from_sources(
        master_fields,
        detail_rows,
        local_state,
        include_recent_local=include_recent,
    )
    loc_nodes = (local_state or {}).get("nodes") or {}

    out_nodes = {}  # type: Dict[str, Dict[str, Any]]
    for n in (1, 2, 3):
        k = str(n)
        nf = nodes_full[k]
        ln = loc_nodes.get(k) or {}
        latest_row = next((r for r in parsed_rows if r["node"] == n), None)

        report_text = ""
        if ln.get("submission_id") and ln.get("submission_id") == nf.get("submission_id") and ln.get("report_text"):
            report_text = str(ln["report_text"])
        elif latest_row and latest_row.get("report_text"):
            report_text = str(latest_row["report_text"])
            if "[全文见附件]" in report_text and nf.get("md_file_token"):
                try:
                    raw_md = c.download_media(nf["md_file_token"])
                    report_text = raw_md.decode("utf-8-sig", "replace")
                except Exception:
                    pass
        elif nf.get("submitted") and nf.get("md_file_token"):
            try:
                raw_md = c.download_media(nf["md_file_token"])
                report_text = raw_md.decode("utf-8-sig", "replace")
            except Exception:
                report_text = str(ln.get("report_text") or "")

        img_data_url = ""
        if n == 1 and nf.get("has_image"):
            if ln.get("image_data_url") and (
                not nf.get("img_file_token") or ln.get("img_file_token") == nf.get("img_file_token")
            ):
                img_data_url = str(ln["image_data_url"])
            elif nf.get("img_file_token"):
                try:
                    raw_img = c.download_media(nf["img_file_token"])
                    img_data_url = "data:%s;base64,%s" % (
                        _image_mime(raw_img),
                        base64.b64encode(raw_img).decode("ascii"),
                    )
                except Exception:
                    img_data_url = str(ln.get("image_data_url") or "")

        out_nodes[k] = {
            "node": n,
            "submitted": bool(nf["submitted"]),
            "submission_id": nf.get("submission_id") or "",
            "version": int(nf.get("version") or 0),
            "version_count": int(nf.get("version_count") or 0),
            "submitted_at": nf.get("submitted_at") or "",
            "summary": nf.get("summary") or "",
            "report_name": nf.get("report_name") or ("W03-%d-报告.md" % n if nf["submitted"] else ""),
            "report_text": report_text,
            "has_report": bool(report_text),
            "has_image": bool(img_data_url or nf.get("has_image")) if n == 1 else False,
            "image": img_data_url if n == 1 else "",
            "image_name": nf.get("image_name") or "" if n == 1 else "",
            "survey_tier": nf.get("survey_tier") or "" if n == 3 else "",
            "posted_in_group": bool(nf.get("posted_in_group")),
            "review_status": nf.get("review_status") or "",
        }

    timeline = []  # type: List[Dict[str, Any]]
    seen_ids = set()
    for r in parsed_rows:
        sid = r.get("submission_id") or r.get("record_id")
        if sid:
            seen_ids.add(sid)
        timeline.append(
            {
                "submission_id": r.get("submission_id") or "",
                "node": r["node"],
                "node_option": r["node_option"],
                "version": r["version"],
                "is_latest": r["is_latest"],
                "submitted_at": r["submitted_at"],
                "summary": r["summary"],
                "report_name": r["report_name"],
                "survey_tier": r["survey_tier"],
                "review_status": r["review_status"],
                "posted_in_group": r["posted_in_group"],
            }
        )
    if include_recent and local_state:
        for t in local_state.get("timeline") or []:
            sid = t.get("submission_id")
            if sid and sid not in seen_ids:
                timeline.insert(0, t)

    return {
        "ok": True,
        "name": name,
        "nodes": out_nodes,
        "timeline": timeline,
        "degraded": False,
    }


def submit(
    name: str,
    node: Any,
    summary: str,
    md_bytes: Optional[bytes] = None,
    md_name: Optional[str] = None,
    md_text: Optional[str] = None,
    img_bytes: Optional[bytes] = None,
    img_name: Optional[str] = None,
    survey_tier: str = "",
    posted_in_group: bool = False,
) -> Dict[str, Any]:
    c = get_client()
    name = (name or "").strip()
    summary = (summary or "").strip()
    survey_tier = (survey_tier or "").strip()

    if not name:
        return {"ok": False, "status_code": 400, "error": "昵称不能为空"}
    try:
        node_int = int(node)
    except (TypeError, ValueError):
        return {"ok": False, "status_code": 400, "error": "node 必须是 1 / 2 / 3"}
    if node_int not in (1, 2, 3):
        return {"ok": False, "status_code": 400, "error": "无效的节点编号（仅支持 1 / 2 / 3）"}

    spec = stage_config.STAGES_SPEC[str(node_int)]

    # Validate summary
    if not summary:
        return {"ok": False, "status_code": 400, "error": "请填写「%s」" % spec["summary_label"]}
    if visible_len(summary) < int(spec["min_summary_chars"]):
        return {
            "ok": False,
            "status_code": 400,
            "error": "「%s」字数不足（至少 %d 个可见字）" % (spec["summary_label"], spec["min_summary_chars"]),
        }

    # Validate survey_tier for Node 3 (strict whitelist)
    if node_int == 3:
        if not survey_tier:
            return {"ok": False, "status_code": 400, "error": "请选择「本次需求调研做到什么档位」（必填 4 选 1）"}
        if survey_tier not in stage_config.VALID_SURVEY_TIERS:
            return {
                "ok": False,
                "status_code": 400,
                "error": "调研档位无效，必须为以下 4 项之一：%s" % " / ".join(sorted(stage_config.VALID_SURVEY_TIERS)),
            }
    else:
        survey_tier = ""

    # Validate .md input (either uploaded file or pasted markdown text)
    date_tag = _bj_now_dt().strftime("%Y%m%d")
    safe_user = re.sub(r'[\\/:*?"<>|\s]+', "", name)[:24] or "crew"
    default_md_filename = "W03-%d_%s_%s_%s.md" % (node_int, spec["file_slug"], safe_user, date_tag)

    final_md_bytes = b""
    final_md_name = ""
    final_md_text = ""

    if md_bytes is not None and len(md_bytes) > 0:
        if len(md_bytes) > MAX_MD_BYTES:
            return {"ok": False, "status_code": 400, "error": "完整报告文件过大（上限 5MB）"}
        if md_name and not re.search(r"\.(md|markdown)$", md_name.strip(), re.I):
            return {"ok": False, "status_code": 400, "error": "完整报告仅支持 .md / .markdown 文件"}
        decoded = md_bytes.decode("utf-8-sig", "replace").strip()
        if not decoded:
            return {"ok": False, "status_code": 400, "error": "上传的 .md 文件内容为空"}
        final_md_bytes = md_bytes
        final_md_name = _safe_filename(md_name, default_md_filename)
        if not re.search(r"\.(md|markdown)$", final_md_name, re.I):
            final_md_name += ".md"
        final_md_text = decoded
    elif md_text is not None and md_text.strip():
        cleaned_text = md_text.strip()
        if len(cleaned_text) < int(spec["min_md_chars"]):
            return {
                "ok": False,
                "status_code": 400,
                "error": "粘贴的报告正文太短（节点 %d 至少 %d 字）" % (node_int, spec["min_md_chars"]),
            }
        encoded = cleaned_text.encode("utf-8")
        if len(encoded) > MAX_MD_BYTES:
            return {"ok": False, "status_code": 400, "error": "粘贴的报告正文过大（上限 5MB）"}
        final_md_bytes = encoded
        final_md_name = _safe_filename(default_md_filename, default_md_filename)
        final_md_text = cleaned_text
    else:
        return {"ok": False, "status_code": 400, "error": "请上传 .md 报告文件，或切换到「直接粘贴 Markdown 全文」填写报告"}

    # Validate optional image (Node 1 only)
    final_img_bytes = None  # type: Optional[bytes]
    final_img_name = ""
    img_ext = None
    if node_int == 1 and img_bytes is not None and len(img_bytes) > 0:
        if len(img_bytes) > MAX_IMG_BYTES:
            return {"ok": False, "status_code": 400, "error": "用户模型图过大（上限 20MB）"}
        img_ext = sniff_image(img_bytes)
        if not img_ext:
            return {"ok": False, "status_code": 400, "error": "用户模型图格式不支持（仅支持 PNG / JPG / WebP / GIF）"}
        final_img_bytes = img_bytes
        final_img_name = _safe_image_filename(img_name, img_ext)

    # Check member exists & sequential unlock guard
    try:
        master_rec = feishu_sync.find_master_member(c, name)
    except Exception as exc:
        return {"ok": False, "status_code": 502, "error": "查询船员总表失败，请稍后重试：%s" % str(exc)[:160]}
    if not master_rec or not master_rec.get("record_id"):
        return {"ok": False, "status_code": 404, "error": "未在《船员总表》中找到昵称「%s」，请先核对群昵称" % name}
    master_rid = str(master_rec["record_id"])
    master_fields = master_rec.get("fields") or {}

    try:
        existing_detail_rows = feishu_sync.list_detail_records_for_user(c, name)
    except Exception as exc:
        return {"ok": False, "status_code": 502, "error": "查询第 3 关作业明细表失败，请稍后重试：%s" % str(exc)[:160]}

    local_state = load_local_user_state(name)
    include_recent = bool(
        local_state and (time.time() - float(local_state.get("last_write_ts") or 0.0)) < CONSISTENCY_GRACE_SECONDS
    )
    current_nodes, parsed_rows = _build_nodes_from_sources(
        master_fields,
        existing_detail_rows,
        local_state,
        include_recent_local=include_recent,
    )
    cur_unlocked = _compute_unlocked_max(current_nodes)
    if node_int > cur_unlocked:
        return {
            "ok": False,
            "status_code": 403,
            "error": "请先提交节点 %d（%s）解锁后再提交节点 %d" % (node_int - 1, feishu_sync.NODE_OPTION_NAMES[node_int - 1], node_int),
        }

    # Compute next version and identify previous latest rows of this node
    same_node_rows = [r for r in parsed_rows if r["node"] == node_int]
    feishu_max_ver = max([r["version"] for r in same_node_rows] or [0])
    local_prev_ver = int(((local_state or {}).get("nodes") or {}).get(str(node_int), {}).get("version") or 0)
    next_version = max(feishu_max_ver, local_prev_ver) + 1
    prev_latest_rids = [r["record_id"] for r in same_node_rows if r.get("is_latest") and r.get("record_id")]

    # Upload attachments ONCE and reuse file_token in both Detail Table and Master Table
    try:
        md_token = feishu_sync.upload_attachment_once(
            c,
            final_md_bytes,
            final_md_name,
            content_type="text/markdown",
        )
        img_token = ""
        if final_img_bytes is not None:
            img_token = feishu_sync.upload_attachment_once(
                c,
                final_img_bytes,
                final_img_name,
                content_type=_image_mime(final_img_bytes),
            )
    except Exception as exc:
        return {"ok": False, "status_code": 502, "error": "上传飞书附件失败，本次未写入：%s" % str(exc)[:180]}

    now_ts_ms = int(time.time() * 1000)
    bj_dt = _bj_now_dt()
    submission_id = "W03-%s-%s" % (bj_dt.strftime("%Y%m%d%H%M%S"), uuid.uuid4().hex[:4])
    submitted_at_str = bj_dt.strftime("%Y-%m-%d %H:%M")

    # Truncate detail table plain-text body to 15,000 chars with tail marker
    if len(final_md_text) > MAX_DETAIL_BODY_CHARS:
        detail_body_text = final_md_text[:MAX_DETAIL_BODY_CHARS] + "\n\n[全文见附件]"
    else:
        detail_body_text = final_md_text

    # P0 RULE: Node 3 review status is STRICTLY "待老师审阅" (NEVER "已通过发证"!)
    review_status = "待老师审阅" if node_int == 3 else "自动解锁小作业"
    node_option = feishu_sync.NODE_OPTION_NAMES[node_int]

    detail_fields = {
        "提交ID": submission_id,
        "微信名（群昵称）": name,
        "船员编号/记录ID": master_rid,
        "提交节点": node_option,
        "提交时间": now_ts_ms,
        "提交版次": next_version,
        "是否最新版本": True,
        "完整报告md": [{"file_token": md_token}],
        "完整报告正文": detail_body_text,
        "一句话/4要素总结": summary,
        "是否已发大群": bool(posted_in_group),
        "审核状态": review_status,
    }  # type: Dict[str, Any]
    if img_token:
        detail_fields["用户模型图"] = [{"file_token": img_token}]
    if node_int == 3:
        detail_fields["调研档位"] = survey_tier

    # Step 1: APPEND to Detail Table
    try:
        detail_rid = feishu_sync.create_detail_record(c, node_int, detail_fields)
    except Exception as exc:
        return {"ok": False, "status_code": 502, "error": "写入飞书第 3 关明细表失败：%s" % str(exc)[:180]}

    # Step 2: Best-effort mark older versions of same (user, node) as 是否最新版本=False
    old_ver_warnings = feishu_sync.mark_detail_records_not_latest(c, prev_latest_rids)

    # Step 3: Strictly PUT-update ONLY whitelisted W03 fine-grained columns on Master Table
    # (NEVER writes fldPuIdShn / W03 找需求!)
    master_put_fields = {
        feishu_sync.MASTER_NODE_STATUS_FIELD[node_int]: "已提交",
        "W03-最新提交时间": now_ts_ms,
    }  # type: Dict[str, Any]
    if node_int == 1:
        master_put_fields["W03-1-完整报告md"] = [{"file_token": md_token}]
        master_put_fields["W03-1-一句话"] = summary
        # Preserve existing image on re-submit when no new image uploaded!
        if img_token:
            master_put_fields["W03-1-用户模型图"] = [{"file_token": img_token}]
    elif node_int == 2:
        master_put_fields["W03-2-渠道访谈计划md"] = [{"file_token": md_token}]
        master_put_fields["W03-2-一句话"] = summary
    else:
        master_put_fields["W03-调研档位"] = survey_tier
        master_put_fields["W03-3-需求推演终稿md"] = [{"file_token": md_token}]
        master_put_fields["W03-3-4要素总结"] = summary

    try:
        feishu_sync.update_master_w03_fields(c, master_rid, master_put_fields)
    except Exception as exc:
        return {
            "ok": False,
            "status_code": 502,
            "error": "明细表已写入（%s），但同步《船员总表》失败：%s；请重新提交以确保总表同步"
            % (submission_id, str(exc)[:180]),
        }

    # Step 4: Persist local state cache (preserves unlocks against transient Feishu jitter)
    new_local = dict(local_state or {})
    new_local["name"] = name
    new_local["master_record_id"] = master_rid
    new_local["updated_at"] = _bj_now_str()
    new_local["last_write_ts"] = time.time()
    loc_nodes = dict(new_local.get("nodes") or {})
    prev_loc_node = dict(loc_nodes.get(str(node_int)) or {})

    # Preserve existing node 1 image in local cache when re-submitting without new image
    if node_int == 1:
        if final_img_bytes is not None:
            saved_img_data_url = "data:%s;base64,%s" % (
                _image_mime(final_img_bytes),
                base64.b64encode(final_img_bytes).decode("ascii"),
            )
            saved_img_token = img_token
            saved_img_name = final_img_name
            saved_has_img = True
        else:
            saved_img_data_url = prev_loc_node.get("image_data_url") or ""
            saved_img_token = prev_loc_node.get("img_file_token") or current_nodes["1"].get("img_file_token") or ""
            saved_img_name = prev_loc_node.get("image_name") or current_nodes["1"].get("image_name") or ""
            saved_has_img = bool(saved_img_data_url or saved_img_token or current_nodes["1"].get("has_image"))
    else:
        saved_img_data_url = ""
        saved_img_token = ""
        saved_img_name = ""
        saved_has_img = False

    loc_nodes[str(node_int)] = {
        "node": node_int,
        "submitted": True,
        "submission_id": submission_id,
        "version": next_version,
        "version_count": next_version,
        "submitted_at": submitted_at_str,
        "submitted_ts_ms": now_ts_ms,
        "summary": summary,
        "report_name": final_md_name,
        "report_text": final_md_text,
        "md_file_token": md_token,
        "has_image": saved_has_img,
        "image_data_url": saved_img_data_url,
        "img_file_token": saved_img_token,
        "image_name": saved_img_name,
        "survey_tier": survey_tier,
        "posted_in_group": bool(posted_in_group),
        "review_status": review_status,
    }
    new_local["nodes"] = loc_nodes

    loc_timeline = list(new_local.get("timeline") or [])
    for item in loc_timeline:
        if item.get("node") == node_int:
            item["is_latest"] = False
    loc_timeline.insert(
        0,
        {
            "submission_id": submission_id,
            "node": node_int,
            "node_option": node_option,
            "version": next_version,
            "is_latest": True,
            "submitted_at": submitted_at_str,
            "summary": summary,
            "report_name": final_md_name,
            "survey_tier": survey_tier,
            "review_status": review_status,
            "posted_in_group": bool(posted_in_group),
        },
    )
    new_local["timeline"] = loc_timeline[:100]
    save_local_user_state(name, new_local)
    invalidate_status_cache(name)

    # Recompute unlockedMax & newly unlocked assets
    current_nodes[str(node_int)]["submitted"] = True
    new_unlocked_max = max(cur_unlocked, _compute_unlocked_max(current_nodes))

    newly_unlocked_keys = []  # type: List[str]
    if node_int == 1:
        newly_unlocked_keys = ["skill2"]
    elif node_int == 2:
        newly_unlocked_keys = ["skill3", "template"]

    newly_unlocked_assets = [
        stage_config.build_asset_descriptor(k, new_unlocked_max) for k in newly_unlocked_keys
    ]

    if node_int == 1:
        msg = "小作业 1 提交成功！已为你自动解锁 Skill 2（找种子用户与访谈计划）"
    elif node_int == 2:
        msg = "小作业 2 提交成功！已为你一次性解锁「Skill 3 + 第 3 关通关模板」"
    else:
        msg = "第 3 关通关大作业已提交成功！老师将逐份人工审阅后为你亲自颁发第 3 关【探需者】证书"

    resp = {
        "ok": True,
        "submission_id": submission_id,
        "version": next_version,
        "node": node_int,
        "node_option": node_option,
        "submitted_at": submitted_at_str,
        "unlockedMax": new_unlocked_max,
        "newly_unlocked_assets": newly_unlocked_assets,
        "unlocked_assets": stage_config.get_unlocked_assets(new_unlocked_max),
        "review_status": review_status,
        "survey_tier": survey_tier,
        "feishu_sync": {
            "detail_record_id": detail_rid,
            "master_record_id": master_rid,
            "master_updated": True,
            "master_w03_main_untouched": True,
            "md_file_token": md_token,
            "img_file_token": img_token,
            "old_version_warnings": old_ver_warnings,
        },
        "message": msg,
    }  # type: Dict[str, Any]

    if node_int == 2:
        try:
            resp["template_markdown"] = stage_config.read_template_text()["content"]
        except Exception:
            resp["template_markdown"] = ""

    return resp

# -*- coding: utf-8 -*-
"""W02 Feishu business service: names, status, expect sync, lazy history, and 3-piece submit.

Strict invariants:
  1) ONLY update (PUT) existing Bitable records, NEVER insert (POST).
  2) On submit:
     - Step 1: write personal Feishu docx (W02 -> 模块N -> 一句话 + 图 + md 附件);
     - Step 2: upload five-step image + .md file to Bitable media store and PUT-update
       船员总表 (tblvPBcPTZXR0ulX) for the current module's 3 columns (idempotent overwrite);
     - Step 3: PUT-update 实战船员 进度跟踪 (tbl7e2OzKaxug2dw) W02-模块N cell.
     Any error in Step 1/2/3 is surfaced explicitly without silent swallowing.
  3) Isolated temp directory per submit; cleaned up in finally.
  4) History cache ONLY stores results when all downloaded modules succeeded (zero errors).
"""

import base64
import concurrent.futures
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional, Tuple

from w02 import feishu_api, stage_config

APP = "QgYdb1dN4ae7kIsq4RvcZ0I9np7"
TABLE = "tbl7e2OzKaxug2dw"  # 实战船员 进度跟踪
MASTER_TABLE = "tblvPBcPTZXR0ulX"  # 船员总表
FIELD_NAME = "微信名（群昵称）"
MODULE_FIELDS = {
    1: "W02-模块1-找口子与6张保命牌",
    2: "W02-模块2-全职放量与轻合伙人",
    3: "W02-模块3-市场与AI双变化及双天花板",
}
MASTER_MODULE_FIELDS = {
    1: {
        "summary": "W02-模块1-一句话",
        "image": "W02-模块1-五步法图",
        "report": "W02-模块1-完整报告md",
    },
    2: {
        "summary": "W02-模块2-一句话",
        "image": "W02-模块2-五步法图",
        "report": "W02-模块2-完整报告md",
    },
    3: {
        "summary": "W02-模块3-一句话",
        "image": "W02-模块3-五步法图",
        "report": "W02-模块3-完整报告md",
    },
}
FIELD_EXPECT = "预期档位"
SPACE_ID = "7711215800908008441"
CREW_NODE_TOKEN = "FcYgwBsxYi8qjlkY4bzcuudrnHh"
ANCHOR = "六关进度"

MIN_SUMMARY_CHARS = 20
MAX_MD_BYTES = 5 * 1024 * 1024
MAX_IMG_BYTES = 20 * 1024 * 1024

NAMES_TTL = float(os.environ.get("W02_NAMES_TTL", os.environ.get("W02_RECORDS_TTL", "120")))
STATUS_TTL = float(os.environ.get("W02_STATUS_TTL", os.environ.get("W02_RECORDS_TTL", "30")))
HISTORY_TTL = float(os.environ.get("W02_HISTORY_TTL", "60"))
HISTORY_MAX = int(os.environ.get("W02_HISTORY_MAX", "8"))

_NAMES_CACHE = {"data": None, "ts": 0.0}  # type: Dict[str, Any]
_NAMES_LOCK = threading.Lock()
_STATUS_CACHE = {}  # type: Dict[str, Dict[str, Any]]
_STATUS_LOCKS = {}  # type: Dict[str, threading.Lock]
_STATUS_GUARD = threading.Lock()
_HISTORY_CACHE = {}  # type: Dict[str, Dict[str, Any]]
_HISTORY_GUARD = threading.Lock()

_CLIENT_LOCK = threading.Lock()
_client = None  # type: Optional[Any]


def set_client(mock_client: Optional[Any]) -> None:
    """Inject a mock Feishu client (for unit tests) or reset to default (None)."""
    global _client
    with _CLIENT_LOCK:
        _client = mock_client
    invalidate_records_cache()


def get_client() -> Any:
    global _client
    with _CLIENT_LOCK:
        if _client is not None:
            return _client
        app_id, app_secret = feishu_api.get_credentials()
        if not (app_id and app_secret):
            raise RuntimeError("飞书应用凭据未配置（请检查 FEISHU_APP_ID / FEISHU_APP_SECRET）")
        _client = feishu_api.FeishuClient(app_id, app_secret)
        return _client


def is_ready() -> Tuple[bool, Optional[str]]:
    if _client is not None:
        return True, None
    app_id, app_secret = feishu_api.get_credentials()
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


def invalidate_history_cache(name: Optional[str] = None) -> None:
    with _HISTORY_GUARD:
        if name is None:
            _HISTORY_CACHE.clear()
        else:
            _HISTORY_CACHE.pop((name or "").strip(), None)


def invalidate_records_cache() -> None:
    with _NAMES_LOCK:
        _NAMES_CACHE["data"] = None
        _NAMES_CACHE["ts"] = 0.0
    invalidate_status_cache(None)
    invalidate_history_cache(None)


def _field_text(v: Any) -> str:
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, list):
        return "".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in v).strip()
    return str(v or "").strip()


def _search_records(c: Any, field_names: List[str], name: Optional[str] = None) -> List[Dict[str, Any]]:
    body = {"field_names": list(field_names)}  # type: Dict[str, Any]
    if name is not None:
        body["filter"] = {
            "conjunction": "and",
            "conditions": [
                {
                    "field_name": FIELD_NAME,
                    "operator": "is",
                    "value": [name],
                }
            ],
        }
    out = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (APP, TABLE)
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        _, d = c.req("POST", path, body)
        if d.get("code") != 0:
            raise RuntimeError("查询进度表失败 %s %s" % (d.get("code"), d.get("msg")))
        data = d.get("data") or {}
        out.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return out


def _name_of(fields: Dict[str, Any]) -> str:
    return _field_text(fields.get(FIELD_NAME))


def find_record(c: Any, name: str) -> Optional[Dict[str, Any]]:
    want = (name or "").strip()
    if not want:
        return None
    fields = [FIELD_NAME] + list(MODULE_FIELDS.values()) + [FIELD_EXPECT]
    for r in _search_records(c, fields, name=want):
        if _name_of(r.get("fields", {})) == want:
            return r
    return None


def _modules_of(fields: Dict[str, Any]) -> Dict[int, str]:
    return {i: _field_text(fields.get(f)) for i, f in MODULE_FIELDS.items()}


def _unlock_level(modules: Dict[int, str]) -> int:
    unlocked = 1
    for i in (1, 2):
        if modules.get(i):
            unlocked = i + 1
        else:
            break
    return unlocked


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


def _safe_image_filename(name: Optional[str], module: int, ext: str) -> str:
    default_name = "W02-模块%d-五步法图%s" % (module, ext)
    safe = _safe_filename(name, default_name)
    stem, cur_ext = os.path.splitext(safe)
    cur_lower = cur_ext.lower()
    if cur_lower == ".jpeg" and ext == ".jpg":
        return safe
    if cur_lower != ext:
        return (stem or ("W02-模块%d-五步法图" % module)) + ext
    return safe


def list_names() -> List[str]:
    with _NAMES_LOCK:
        now = time.time()
        if NAMES_TTL > 0 and _NAMES_CACHE["data"] is not None and now - _NAMES_CACHE["ts"] < NAMES_TTL:
            return list(_NAMES_CACHE["data"])
        c = get_client()
        items = _search_records(c, [FIELD_NAME])
        names = sorted(filter(None, (_name_of(r.get("fields", {})) for r in items)))
        if NAMES_TTL > 0:
            _NAMES_CACHE["data"] = names
            _NAMES_CACHE["ts"] = time.time()
        return list(names)


def get_status(name: str) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "昵称为空"}
    with _STATUS_GUARD:
        hit = _STATUS_CACHE.get(name)
    if STATUS_TTL > 0 and hit and time.time() - hit["ts"] < STATUS_TTL:
        out = dict(hit["data"])
        out["unlocked_guides"] = stage_config.get_unlocked_guides(out.get("unlockedMax", 1))
        return out
    lock = _status_lock(name)
    with lock:
        with _STATUS_GUARD:
            hit = _STATUS_CACHE.get(name)
        if STATUS_TTL > 0 and hit and time.time() - hit["ts"] < STATUS_TTL:
            out = dict(hit["data"])
            out["unlocked_guides"] = stage_config.get_unlocked_guides(out.get("unlockedMax", 1))
            return out
        c = get_client()
        r = find_record(c, name)
        if not r:
            return {"ok": False, "error": "未找到昵称「%s」，请从下拉列表选择或检查昵称" % name}
        modules = _modules_of(r.get("fields", {}))
        unlocked_max = _unlock_level(modules)
        result = {
            "ok": True,
            "name": name,
            "record_id": r.get("record_id"),
            "modules": modules,
            "expect": _field_text(r.get("fields", {}).get(FIELD_EXPECT)),
            "unlockedMax": unlocked_max,
            "passed": all(modules[i] for i in (1, 2, 3)),
            "completed": [i for i in (1, 2, 3) if modules[i]],
        }
        if STATUS_TTL > 0:
            with _STATUS_GUARD:
                _STATUS_CACHE[name] = {"data": result, "ts": time.time()}
        out = dict(result)
        out["unlocked_guides"] = stage_config.get_unlocked_guides(unlocked_max)
        return out


def normalize_expect(value: str) -> Optional[str]:
    text = (value or "").strip()
    m = re.match(r"^([1-4])\s*(?:→|->|–|—|-)\s*(3|4|5\+?|5)$", text)
    if not m:
        return None
    lo, up = m.group(1), m.group(2)
    lo_i = int(lo)
    up_i = 5 if up.startswith("5") else int(up)
    if lo_i > up_i:
        return None
    return "%s→%s" % (lo, up)


def set_expect(name: str, value: str) -> Dict[str, Any]:
    name = (name or "").strip()
    val = normalize_expect(value)
    if not name:
        return {"ok": False, "error": "昵称为空"}
    if not val:
        return {"ok": False, "error": "预期档位格式无效（应为 1→4、2→5+ 这类）"}
    c = get_client()
    r = find_record(c, name)
    if not r:
        return {"ok": False, "error": "未找到昵称「%s」的进度表记录" % name}
    rid = r.get("record_id")
    # 船员总表仅有自由组队字段（预期下限/预期上限/精确预期），无「预期档位」列；
    # 此处仅更新进度跟踪表（tbl7e2OzKaxug2dw），严禁误改船员总表公开墙字段。
    _, d = c.req(
        "PUT",
        "/bitable/v1/apps/%s/tables/%s/records/%s" % (APP, TABLE, rid),
        {"fields": {FIELD_EXPECT: val}},
    )
    if d.get("code") != 0:
        return {"ok": False, "error": "写入预期档位失败 %s %s" % (d.get("code"), d.get("msg"))}
    invalidate_status_cache(name)
    return {"ok": True, "name": name, "expect": val}


def _section_end(bts: List[Any], start_idx: int, total: int) -> int:
    for j in range(start_idx + 1, total):
        if bts[j] in (3, 4):
            return j
    return total


def _find_w02(c: Any, obj: str) -> Tuple[str, Optional[int], Optional[int]]:
    root_id, kids, texts, bts, _ = feishu_api.snap_doc(c, obj)
    for i, t in enumerate(texts):
        if bts[i] in (3, 4) and ("W02" in t or "做预判" in t):
            return root_id, i, _section_end(bts, i, len(kids))
    return root_id, None, None


def _ensure_w02_h2(c: Any, obj: str) -> int:
    root_id, w02_idx, _ = _find_w02(c, obj)
    if w02_idx is not None:
        return w02_idx
    root_id, kids, texts, bts, _ = feishu_api.snap_doc(c, obj)
    insert_at = None  # type: Optional[int]
    for i, t in enumerate(texts):
        if bts[i] in (3, 4) and "W01" in t:
            insert_at = _section_end(bts, i, len(kids))
            break
    if insert_at is None:
        for i, t in enumerate(texts):
            if bts[i] == 3 and ANCHOR in t:
                insert_at = i + 1
                break
    if insert_at is None:
        insert_at = len(kids)
    _, d = c.req(
        "POST",
        "/docx/v1/documents/%s/blocks/%s/children?document_revision_id=-1" % (obj, root_id),
        {
            "children": [feishu_api.make_block({"type": "h2", "content": "W02 做预判"})],
            "index": insert_at,
        },
    )
    if d.get("code") != 0:
        raise RuntimeError("创建 W02 标题失败 %s %s" % (d.get("code"), d.get("msg")))
    return insert_at


_MODULE_H3_RE = r"^\s*模块\s*%d(?!\d)"


def _module_h3_idx(c: Any, obj: str, module: int) -> Optional[int]:
    root_id, w02_idx, sec_end = _find_w02(c, obj)
    if w02_idx is None or sec_end is None:
        return None
    _, _, texts, bts, _ = feishu_api.snap_doc(c, obj)
    pat = re.compile(_MODULE_H3_RE % module)
    for i in range(w02_idx + 1, sec_end):
        if bts[i] == 5 and pat.match(texts[i] or ""):
            return i
    return None


def _ensure_module_h3(c: Any, obj: str, module: int) -> int:
    idx = _module_h3_idx(c, obj, module)
    if idx is not None:
        return idx
    root_id, w02_idx, sec_end = _find_w02(c, obj)
    if w02_idx is None or sec_end is None:
        raise RuntimeError("W02 标题不存在")
    _, _, texts, bts, _ = feishu_api.snap_doc(c, obj)
    mods = []  # type: List[Tuple[int, int]]
    for i in range(w02_idx + 1, sec_end):
        if bts[i] == 5:
            mm = re.match(r"^\s*模块\s*([123])(?!\d)", texts[i] or "")
            if mm:
                mods.append((int(mm.group(1)), i))
    mods.sort()
    insert_at = sec_end
    for num, i in mods:
        if num > module:
            insert_at = i
            break
    _, d = c.req(
        "POST",
        "/docx/v1/documents/%s/blocks/%s/children?document_revision_id=-1" % (obj, root_id),
        {
            "children": [feishu_api.make_block({"type": "h3", "content": "模块%d" % module})],
            "index": insert_at,
        },
    )
    if d.get("code") != 0:
        raise RuntimeError("创建模块%d标题失败 %s %s" % (module, d.get("code"), d.get("msg")))
    return insert_at


def _read_doc_modules(c: Any, name: str) -> Tuple[Optional[str], Dict[int, Dict[str, Any]]]:
    obj = feishu_api.find_member_doc(c, SPACE_ID, CREW_NODE_TOKEN, name)
    if not obj:
        return None, {}
    _, kids, texts, bts, by_id = feishu_api.snap_doc(c, obj)
    w02 = None
    for i, t in enumerate(texts):
        if bts[i] in (3, 4) and ("W02" in t or "做预判" in t):
            w02 = i
            break
    if w02 is None:
        return obj, {}
    sec_end = _section_end(bts, w02, len(kids))
    mods = {}  # type: Dict[int, int]
    for i in range(w02 + 1, sec_end):
        if bts[i] == 5:
            m = re.match(r"^\s*模块\s*([123])(?!\d)", texts[i] or "")
            if m:
                mods[int(m.group(1))] = i
    out = {}  # type: Dict[int, Dict[str, Any]]
    for num, idx in mods.items():
        end = sec_end
        for j in range(idx + 1, sec_end):
            if bts[j] in (3, 4, 5):
                end = j
                break
        info = {"image_token": None, "file_token": None, "file_name": ""}  # type: Dict[str, Any]
        for j in range(idx + 1, end):
            b = by_id.get(kids[j]) or {}
            bt = b.get("block_type")
            if bt == 27:
                tok = (b.get("image") or {}).get("token")
                if tok:
                    info["image_token"] = tok
            elif bt in (23, 33):
                cands = [b]
                for cid in (b.get("children") or []):
                    cb = by_id.get(cid)
                    if cb:
                        cands.append(cb)
                for cb in cands:
                    finfo = cb.get("file") or {}
                    if finfo.get("token"):
                        info["file_token"] = finfo["token"]
                        if finfo.get("name"):
                            info["file_name"] = finfo["name"]
        if info["image_token"] or info["file_token"]:
            out[num] = info
    return obj, out


def get_history(name: str) -> Dict[str, Any]:
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "昵称为空"}
    with _HISTORY_GUARD:
        hit = _HISTORY_CACHE.get(name)
    if HISTORY_TTL > 0 and hit and time.time() - hit["ts"] < HISTORY_TTL:
        return dict(hit["data"])
    c = get_client()
    try:
        obj, mods = _read_doc_modules(c, name)
    except Exception as e:
        return {"ok": False, "error": "读取个人飞书文档失败：%s" % str(e)[:160]}
    if not obj:
        return {"ok": False, "error": "找不到你的个人飞书文档"}

    def _fetch_one(num: int) -> Tuple[str, Dict[str, Any]]:
        info = mods.get(num) or {}
        entry = {"hasImage": False, "hasReport": False}  # type: Dict[str, Any]
        if info.get("image_token"):
            try:
                data = c.download_media(info["image_token"])
                entry["image"] = "data:%s;base64,%s" % (
                    _image_mime(data),
                    base64.b64encode(data).decode("ascii"),
                )
                entry["hasImage"] = True
            except Exception as e:
                entry["imageError"] = str(e)[:120] or "下载超时"
        if info.get("file_token"):
            try:
                data = c.download_media(info["file_token"])
                entry["reportText"] = data.decode("utf-8-sig", "replace")
                entry["reportName"] = info.get("file_name") or ("W02-模块%d-报告.md" % num)
                entry["reportSize"] = len(data)
                entry["hasReport"] = True
            except Exception as e:
                entry["reportError"] = str(e)[:120] or "下载超时"
        return str(num), entry

    modules = {}  # type: Dict[str, Dict[str, Any]]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for key, entry in pool.map(_fetch_one, (1, 2, 3)):
            modules[key] = entry

    result = {"ok": True, "name": name, "modules": modules}
    has_error = any(m.get("imageError") or m.get("reportError") for m in modules.values())
    if HISTORY_TTL > 0 and not has_error:
        with _HISTORY_GUARD:
            _HISTORY_CACHE[name] = {"data": result, "ts": time.time()}
            if len(_HISTORY_CACHE) > HISTORY_MAX:
                oldest = sorted(_HISTORY_CACHE.items(), key=lambda kv: kv[1]["ts"])[
                    : len(_HISTORY_CACHE) - HISTORY_MAX
                ]
                for k, _ in oldest:
                    _HISTORY_CACHE.pop(k, None)
    return dict(result)


def _write_module_blocks(
    c: Any,
    obj: str,
    module: int,
    summary: str,
    img_path: str,
    md_path: str,
) -> Dict[str, str]:
    mod_idx = _module_h3_idx(c, obj, module)
    if mod_idx is None:
        raise RuntimeError("模块%d标题不存在" % module)
    _, _, sec_end = _find_w02(c, obj)
    if sec_end is None:
        raise RuntimeError("W02 标题不存在")
    root_id, _, _, bts, _ = feishu_api.snap_doc(c, obj)
    content_end = sec_end
    for j in range(mod_idx + 1, sec_end):
        if bts[j] in (3, 4, 5):
            content_end = j
            break
    for i in range(content_end - 1, mod_idx, -1):
        _, d = c.req(
            "DELETE",
            "/docx/v1/documents/%s/blocks/%s/children/batch_delete" % (obj, root_id),
            {"start_index": i, "end_index": i + 1},
        )
        if d.get("code") != 0:
            raise RuntimeError("清理旧内容失败 %s %s" % (d.get("code"), d.get("msg")))
    cursor = mod_idx + 1
    _, d = c.req(
        "POST",
        "/docx/v1/documents/%s/blocks/%s/children?document_revision_id=-1" % (obj, root_id),
        {
            "children": [
                feishu_api.make_block({"type": "text", "content": "提交作业一句话：" + summary.strip()})
            ],
            "index": cursor,
        },
    )
    if d.get("code") != 0:
        raise RuntimeError("写入一句话失败 %s %s" % (d.get("code"), d.get("msg")))
    cursor += 1
    if not img_path or not md_path:
        raise RuntimeError("缺少图片或附件临时文件")
    code, _ = feishu_api.insert_image_block(c, obj, root_id, cursor, img_path)
    if code != 0:
        raise RuntimeError("插入五步法图片失败 code=%s" % code)
    cursor += 1
    code, _ = feishu_api.insert_file_block(c, obj, root_id, cursor, md_path)
    if code != 0:
        raise RuntimeError("插入 md 附件失败 code=%s" % code)
    return {"image": "ok", "attachment": "ok"}


def sync_master_module(
    c: Any,
    name: str,
    module: int,
    summary: str,
    md_bytes: bytes,
    md_filename: str,
    img_bytes: bytes,
    img_filename: str,
) -> Dict[str, Any]:
    """Upload image & md attachments to Bitable media store and PUT-update 船员总表 3 columns."""
    if module not in MASTER_MODULE_FIELDS:
        raise RuntimeError("无效档位 %r" % (module,))
    master_rid = feishu_api.find_master_record_id(
        c,
        name,
        app_token=APP,
        table_id=MASTER_TABLE,
        name_field=FIELD_NAME,
    )
    if not master_rid:
        raise RuntimeError("船员总表中未找到昵称「%s」的记录，无法同步" % name)

    img_token = feishu_api.upload_bitable_media(
        c,
        img_bytes,
        img_filename,
        parent_node=APP,
        content_type=_image_mime(img_bytes),
    )
    md_token = feishu_api.upload_bitable_media(
        c,
        md_bytes,
        md_filename,
        parent_node=APP,
        content_type="text/markdown",
    )
    fmap = MASTER_MODULE_FIELDS[module]
    payload_fields = {
        fmap["summary"]: (summary or "").strip(),
        fmap["image"]: [{"file_token": img_token}],
        fmap["report"]: [{"file_token": md_token}],
    }
    feishu_api.update_master_record(
        c,
        master_rid,
        payload_fields,
        app_token=APP,
        table_id=MASTER_TABLE,
    )
    return {
        "table_id": MASTER_TABLE,
        "record_id": master_rid,
        "fields": dict(fmap),
        "summary": "ok",
        "image_token": img_token,
        "report_token": md_token,
        "error": None,
    }


def submit(
    name: str,
    module: Any,
    summary: str,
    md_bytes: Optional[bytes],
    md_name: Optional[str],
    img_bytes: Optional[bytes],
    img_name: Optional[str],
) -> Dict[str, Any]:
    c = get_client()
    name = (name or "").strip()
    summary = (summary or "").strip()

    if not name:
        return {"ok": False, "error": "昵称不能为空"}
    r = find_record(c, name)
    if not r:
        return {"ok": False, "error": "未找到昵称「%s」，请先从下拉列表选择" % name}
    try:
        mod_int = int(module)
    except (TypeError, ValueError):
        return {"ok": False, "error": "module 必须是 1/2/3"}
    if mod_int not in MODULE_FIELDS:
        return {"ok": False, "error": "无效档位 %r" % (module,)}
    rid = r.get("record_id")
    field = MODULE_FIELDS[mod_int]
    modules = _modules_of(r.get("fields", {}))

    if not summary:
        return {"ok": False, "error": "交作业一段话不能为空"}
    if visible_len(summary) < MIN_SUMMARY_CHARS:
        return {"ok": False, "error": "交作业一段话太短（至少 %d 字）" % MIN_SUMMARY_CHARS}
    if mod_int > 1 and not modules[mod_int - 1]:
        return {"ok": False, "error": "请先提交第 %d 档作业，解锁后再提交第 %d 档" % (mod_int - 1, mod_int)}
    if not md_bytes:
        return {"ok": False, "error": "缺少完整分析报告（.md 文件）"}
    if len(md_bytes) > MAX_MD_BYTES:
        return {"ok": False, "error": "完整分析报告过大（上限 5MB）"}
    if not re.search(r"\.(md|markdown)$", md_name or "", re.I):
        return {"ok": False, "error": "完整报告需为 .md / .markdown 文件"}
    if not img_bytes:
        return {"ok": False, "error": "缺少商业模式五步法框图片"}
    if len(img_bytes) > MAX_IMG_BYTES:
        return {"ok": False, "error": "五步法图片过大（上限 20MB）"}
    img_ext = sniff_image(img_bytes)
    if not img_ext:
        return {"ok": False, "error": "图片格式不支持（仅支持 PNG / JPG / WebP / GIF）"}

    safe_md_name = _safe_filename(md_name, "W02-模块%d-完整报告.md" % mod_int)
    safe_img_name = _safe_image_filename(img_name, mod_int, img_ext)

    tmpdir = tempfile.mkdtemp(prefix="w02_%d_%s_" % (os.getpid(), uuid.uuid4().hex[:8]))
    try:
        md_path = os.path.join(tmpdir, safe_md_name)
        img_path = os.path.join(tmpdir, "five_step" + img_ext)
        with open(md_path, "wb") as f:
            f.write(md_bytes)
        with open(img_path, "wb") as f:
            f.write(img_bytes)

        # Step 1: Write personal Feishu doc FIRST
        try:
            obj = feishu_api.find_member_doc(c, SPACE_ID, CREW_NODE_TOKEN, name)
            if not obj:
                return {
                    "ok": False,
                    "error": "找不到你的个人飞书文档（昵称需与知识库成员节点一致），本次未写入，请联系运营",
                }
            _ensure_w02_h2(c, obj)
            _ensure_module_h3(c, obj, mod_int)
            _write_module_blocks(c, obj, mod_int, summary, img_path, md_path)
        except Exception as e:
            return {
                "ok": False,
                "error": "写入个人飞书文档失败：%s；船员总表与进度跟踪表未更新，请稍后重试" % str(e)[:200],
            }

        # Step 2: Upload media & PUT-update 船员总表 (tblvPBcPTZXR0ulX) current module's 3 columns
        try:
            master_res = sync_master_module(
                c,
                name,
                mod_int,
                summary,
                md_bytes,
                safe_md_name,
                img_bytes,
                safe_img_name,
            )
        except Exception as e:
            return {
                "ok": False,
                "error": "个人文档已更新，但同步船员总表失败：%s；进度跟踪表未更新，请重试提交" % str(e)[:200],
            }

        # Step 3: Update 实战船员 进度跟踪 (tbl7e2OzKaxug2dw) strictly via PUT
        try:
            feishu_api.update_bitable_record(
                c,
                APP,
                TABLE,
                str(rid),
                {field: summary},
                label="进度跟踪表",
            )
        except Exception as e:
            return {
                "ok": False,
                "error": "个人文档与船员总表已更新，但同步进度跟踪表失败：%s；请重试提交" % str(e)[:200],
            }
        invalidate_status_cache(name)
        invalidate_history_cache(name)

        modules[mod_int] = summary
        unlocked_max = _unlock_level(modules)
        return {
            "ok": True,
            "name": name,
            "module": mod_int,
            "field": field,
            "unlockedMax": unlocked_max,
            "unlocked_guides": stage_config.get_unlocked_guides(unlocked_max),
            "passed": all(modules[i] for i in (1, 2, 3)),
            "doc": {"summary": "ok", "image": "ok", "attachment": "ok", "error": None},
            "master": master_res,
            "tracking": {
                "table_id": TABLE,
                "record_id": str(rid),
                "field": field,
                "status": "ok",
                "error": None,
            },
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

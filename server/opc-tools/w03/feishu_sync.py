# -*- coding: utf-8 -*-
"""Feishu Bitable fine-grained sync layer for W03 (Py3.6+ stdlib).

STRICT P0 INVARIANTS:
  1) NEVER write to `船员总表` (tblvPBcPTZXR0ulX) main pass column `W03 找需求` (`fldPuIdShn`)
     or `W01 找方向` (`fldahRzpHu`), `W02 做预判` (`fldgE56icI`), or legacy `W02-额外加次`.
  2) NEVER write to `实战船员 进度跟踪` (tbl7e2OzKaxug2dw).
  3) Detail table `审核状态` for Node 3 MUST ALWAYS be `"待老师审阅"` (NEVER `"已通过发证"`).
  4) Every Feishu HTTP call validates HTTP status AND business `code == 0`, with bounded
     3x exponential backoff retry (300ms / 800ms / 1500ms) on transient errors such as
     `1254607 Data not ready`. Errors are NEVER silently swallowed.
  5) Master table reads ALWAYS use `field_names` projection.
  6) Attachments are uploaded ONCE via `upload_all` and the returned `file_token` is reused
     across BOTH detail table and master table.
"""

import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from w02 import feishu_api
from w03 import stage_config

FIELD_NAME = "微信名（群昵称）"

# P0 HARD GUARD: Absolutely forbidden on 船员总表 (tblvPBcPTZXR0ulX)
FORBIDDEN_MASTER_FIELD_IDS = frozenset([
    "fldPuIdShn",  # W03 找需求 (triggers formula fld6jrgLaH / fldXC2uNYE!)
    "fldahRzpHu",  # W01 找方向
    "fldgE56icI",  # W02 做预判
    "fldMVDxRV2",  # legacy duplicate W02-额外加次
    "fldV0pRioA",  # legacy duplicate W02-额外加次
])

FORBIDDEN_MASTER_FIELD_NAMES = frozenset([
    "W03 找需求",
    "W01 找方向",
    "W02 做预判",
    "W02-额外加次",
    "当前阶段进度数",
    "当前所处阶段",
])

# Strict 12-column whitelist on 船员总表 (PRD 5.2)
MASTER_W03_FIELDS = (
    "W03-1 用户模型",
    "W03-2 渠道与访谈计划",
    "W03-3 需求推演终稿",
    "W03-最新提交时间",
    "W03-调研档位",
    "W03-1-完整报告md",
    "W03-1-用户模型图",
    "W03-1-一句话",
    "W03-2-渠道访谈计划md",
    "W03-2-一句话",
    "W03-3-需求推演终稿md",
    "W03-3-4要素总结",
)
ALLOWED_MASTER_W03_FIELD_NAMES = frozenset(MASTER_W03_FIELDS)

NODE_OPTION_NAMES = {
    1: "W03-1 用户模型",
    2: "W03-2 渠道与访谈计划",
    3: "W03-3 需求推演终稿",
}

OPTION_TO_NODE = {v: k for k, v in NODE_OPTION_NAMES.items()}

MASTER_NODE_STATUS_FIELD = {
    1: "W03-1 用户模型",
    2: "W03-2 渠道与访谈计划",
    3: "W03-3 需求推演终稿",
}

RETRY_DELAYS = (0.3, 0.8, 1.5)
TRANSIENT_FEISHU_CODES = frozenset([1254607, 1254290, 99991400])


def cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        parts = []  # type: List[str]
        for item in v:
            if isinstance(item, dict):
                if "text" in item:
                    parts.append(str(item.get("text") or ""))
                elif "name" in item:
                    parts.append(str(item.get("name") or ""))
            else:
                parts.append(str(item))
        return "".join(parts).strip()
    if isinstance(v, dict):
        if "text" in v:
            return str(v.get("text") or "").strip()
        if "name" in v:
            return str(v.get("name") or "").strip()
    return str(v).strip()


def assert_safe_master_payload(fields: Dict[str, Any]) -> None:
    """Hard P0 runtime barrier preventing writes to any forbidden/non-whitelisted master column."""
    if not isinstance(fields, dict) or not fields:
        raise RuntimeError("P0_GUARD: master update payload must be a non-empty dict")
    for k in fields.keys():
        ks = str(k).strip()
        if ks in FORBIDDEN_MASTER_FIELD_IDS or ks in FORBIDDEN_MASTER_FIELD_NAMES:
            raise RuntimeError("P0_GUARD: forbidden write to protected master field %r" % (ks,))
        if ks not in ALLOWED_MASTER_W03_FIELD_NAMES:
            raise RuntimeError("P0_GUARD: master field %r is not in W03 whitelist" % (ks,))


def assert_safe_detail_payload(node: int, fields: Dict[str, Any]) -> None:
    """Hard P0 runtime barrier preventing automatic certification on detail table."""
    review_status = str(fields.get("审核状态") or "").strip()
    if review_status == "已通过发证":
        raise RuntimeError("P0_GUARD: automatic certification ('已通过发证') is strictly forbidden")
    if int(node) == 3 and review_status != "待老师审阅":
        raise RuntimeError("P0_GUARD: node 3 review status MUST be '待老师审阅', got %r" % (review_status,))


def req_with_retry(
    client: Any,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    timeout: int = 30,
    label: str = "飞书接口",
) -> Dict[str, Any]:
    """Call Feishu OpenAPI with HTTP + code==0 checks and 3x backoff retry on transient errors."""
    last_status = -1
    last_data = {}  # type: Dict[str, Any]
    for attempt in range(len(RETRY_DELAYS) + 1):
        status, data = client.req(method, path, body=body, timeout=timeout)
        last_status = status
        last_data = data if isinstance(data, dict) else {"code": -1, "msg": str(data)[:180]}
        code = last_data.get("code")
        if status in (200, 201) and code == 0:
            return last_data
        transient = (
            code in TRANSIENT_FEISHU_CODES
            or status in (-1, 429, 500, 502, 503, 504)
        )
        if transient and attempt < len(RETRY_DELAYS):
            time.sleep(RETRY_DELAYS[attempt])
            continue
        raise RuntimeError(
            "%s失败 http=%s code=%s msg=%s"
            % (label, last_status, code, str(last_data.get("msg", ""))[:180])
        )
    raise RuntimeError(
        "%s重试耗尽 http=%s code=%s msg=%s"
        % (label, last_status, last_data.get("code"), str(last_data.get("msg", ""))[:180])
    )


def get_table_coords() -> Tuple[str, str, str]:
    cfg = stage_config.load_schema_config()
    app_token = str(cfg.get("app_token") or "QgYdb1dN4ae7kIsq4RvcZ0I9np7").strip()
    master_tid = str(cfg.get("master_table_id") or "tblvPBcPTZXR0ulX").strip()
    detail_tid = str(cfg.get("detail_table_id") or "").strip()
    return app_token, master_tid, detail_tid


def resolve_detail_table_id(client: Any) -> str:
    app_token, _, detail_tid = get_table_coords()
    if detail_tid:
        return detail_tid
    cfg = stage_config.load_schema_config()
    wanted_name = str(cfg.get("detail_table_name") or "第3关找需求作业提交明细表").strip()
    d = req_with_retry(
        client,
        "GET",
        "/bitable/v1/apps/%s/tables?page_size=100" % urllib.parse.quote(app_token, safe=""),
        label="查询多维表列表",
    )
    for tbl in (d.get("data") or {}).get("items") or []:
        if (tbl.get("name") or "").strip() == wanted_name and tbl.get("table_id"):
            return str(tbl["table_id"])
    raise RuntimeError("未找到明细表「%s」，请先执行 setup_feishu_schema.py" % wanted_name)


def list_master_names(client: Any) -> List[str]:
    """Query 船员总表 nicknames via projected records/search."""
    app_token, master_tid, _ = get_table_coords()
    body = {"field_names": [FIELD_NAME]}
    out = []  # type: List[str]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(master_tid, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = req_with_retry(client, "POST", path, body=body, label="查询船员总表名单")
        data = d.get("data") or {}
        for rec in data.get("items") or []:
            nm = cell_text((rec.get("fields") or {}).get(FIELD_NAME))
            if nm:
                out.append(nm)
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return sorted(set(out))


def find_master_member(client: Any, name: str) -> Optional[Dict[str, Any]]:
    """Find a crew member on 船员总表 using field_names projection (ONLY nickname + 12 W03 cols)."""
    want = (name or "").strip()
    if not want:
        return None
    app_token, master_tid, _ = get_table_coords()
    proj = [FIELD_NAME] + list(MASTER_W03_FIELDS)
    body = {
        "field_names": proj,
        "filter": {
            "conjunction": "and",
            "conditions": [
                {
                    "field_name": FIELD_NAME,
                    "operator": "is",
                    "value": [want],
                }
            ],
        },
    }
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=100" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(master_tid, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = req_with_retry(client, "POST", path, body=body, label="查询船员总表记录")
        data = d.get("data") or {}
        for rec in data.get("items") or []:
            if cell_text((rec.get("fields") or {}).get(FIELD_NAME)) == want:
                return rec
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return None


def list_detail_records_for_user(client: Any, name: str) -> List[Dict[str, Any]]:
    """Query all W03 detail rows for a single crew member."""
    want = (name or "").strip()
    if not want:
        return []
    app_token, _, _ = get_table_coords()
    detail_tid = resolve_detail_table_id(client)
    body = {
        "filter": {
            "conjunction": "and",
            "conditions": [
                {
                    "field_name": FIELD_NAME,
                    "operator": "is",
                    "value": [want],
                }
            ],
        }
    }
    out = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(detail_tid, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = req_with_retry(client, "POST", path, body=body, label="查询第3关作业明细表")
        data = d.get("data") or {}
        for rec in data.get("items") or []:
            if cell_text((rec.get("fields") or {}).get(FIELD_NAME)) == want:
                out.append(rec)
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return out


def upload_attachment_once(
    client: Any,
    file_bytes: bytes,
    filename: str,
    content_type: str = "",
) -> str:
    """Upload media ONCE to Bitable store (parent_type=bitable_file) for reuse in both tables."""
    app_token, _, _ = get_table_coords()
    return feishu_api.upload_bitable_media(
        client,
        file_bytes,
        filename,
        parent_node=app_token,
        content_type=content_type,
    )


def create_detail_record(client: Any, node: int, fields: Dict[str, Any]) -> str:
    """APPEND one record to `第3关找需求作业提交明细表` (never overwrites history)."""
    assert_safe_detail_payload(node, fields)
    app_token, _, _ = get_table_coords()
    detail_tid = resolve_detail_table_id(client)
    path = "/bitable/v1/apps/%s/tables/%s/records" % (
        urllib.parse.quote(app_token, safe=""),
        urllib.parse.quote(detail_tid, safe=""),
    )
    d = req_with_retry(client, "POST", path, body={"fields": fields}, label="写入第3关作业明细表")
    rec = (d.get("data") or {}).get("record") or {}
    rid = str(rec.get("record_id") or "")
    if not rid:
        raise RuntimeError("写入第3关作业明细表未返回 record_id")
    return rid


def mark_detail_records_not_latest(client: Any, record_ids: List[str]) -> List[str]:
    """Best-effort mark older versions of same (user, node) as 是否最新版本=False."""
    if not record_ids:
        return []
    app_token, _, _ = get_table_coords()
    detail_tid = resolve_detail_table_id(client)
    warnings = []  # type: List[str]
    for rid in record_ids:
        rid_s = str(rid or "").strip()
        if not rid_s:
            continue
        path = "/bitable/v1/apps/%s/tables/%s/records/%s" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(detail_tid, safe=""),
            urllib.parse.quote(rid_s, safe=""),
        )
        try:
            req_with_retry(
                client,
                "PUT",
                path,
                body={"fields": {"是否最新版本": False}},
                label="更新历史版次标记",
            )
        except Exception as exc:
            warnings.append("%s:%s" % (rid_s, str(exc)[:100]))
    return warnings


def update_master_w03_fields(client: Any, master_record_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    """Strictly PUT-update ONLY whitelisted W03 fine-grained columns on `船员总表`."""
    assert_safe_master_payload(fields)
    rid = (master_record_id or "").strip()
    if not rid:
        raise RuntimeError("更新船员总表失败：缺少 record_id")
    app_token, master_tid, _ = get_table_coords()
    path = "/bitable/v1/apps/%s/tables/%s/records/%s" % (
        urllib.parse.quote(app_token, safe=""),
        urllib.parse.quote(master_tid, safe=""),
        urllib.parse.quote(rid, safe=""),
    )
    d = req_with_retry(client, "PUT", path, body={"fields": fields}, label="更新船员总表W03列")
    return (d.get("data") or {}).get("record") or {"record_id": rid}

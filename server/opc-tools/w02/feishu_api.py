# -*- coding: utf-8 -*-
"""Self-contained Feishu Open API client & Docx/Media helpers for W02 homework.

Pure Python 3.6+ standard library. Never reads or stores plaintext secret files
inside the Git repository; reuses config.FEISHU_APP_ID / config.FEISHU_APP_SECRET
(with optional W02_FEISHU_APP_ID / W02_FEISHU_APP_SECRET overrides).
"""

import io
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

import config

FEISHU_BASE = "https://open.feishu.cn/open-apis"
DEFAULT_BITABLE_APP = "QgYdb1dN4ae7kIsq4RvcZ0I9np7"
MASTER_TABLE_ID = "tblvPBcPTZXR0ulX"
DOC_TITLE_TEMPLATE = "实战船员：{name}的成长记录"
TEXT_KEYS = (
    "text",
    "heading1",
    "heading2",
    "heading3",
    "heading4",
    "heading5",
    "bullet",
    "ordered",
    "quote",
)
BLOCK_TYPES = {
    "text": 2,
    "h2": 4,
    "h3": 5,
    "h4": 6,
    "bullet": 12,
    "ordered": 13,
    "quote": 15,
}
_BLOCK_FIELD_KEYS = {
    "text": "text",
    "h2": "heading2",
    "h3": "heading3",
    "h4": "heading4",
    "bullet": "bullet",
    "ordered": "ordered",
    "quote": "quote",
}


def block_text(block: Dict[str, Any]) -> str:
    """Extract plain text from a Feishu docx block."""
    if not isinstance(block, dict):
        return ""
    for k in TEXT_KEYS:
        v = block.get(k)
        if isinstance(v, dict) and v.get("elements") is not None:
            parts = []
            for e in (v.get("elements") or []):
                if isinstance(e, dict):
                    tr = e.get("text_run")
                    if isinstance(tr, dict):
                        parts.append(str(tr.get("content", "")))
            return "".join(parts)
    return ""


def make_block(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Build a Feishu docx block payload dict from {type, content}."""
    t = spec.get("type", "text")
    if t == "divider":
        return {"block_type": 22, "divider": {}}
    if t not in BLOCK_TYPES:
        raise ValueError("未知块类型 %r" % (t,))
    key = _BLOCK_FIELD_KEYS[t]
    return {
        "block_type": BLOCK_TYPES[t],
        key: {"elements": [{"text_run": {"content": spec.get("content", "")}}]},
    }


def build_multipart(
    fields: Dict[str, str],
    files: Dict[str, Tuple[str, bytes, str]],
) -> Tuple[bytes, str]:
    """Build multipart/form-data body & Content-Type header using stdlib only."""
    boundary = "----w02" + uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(
            (
                "--%s\r\n"
                'Content-Disposition: form-data; name="%s"\r\n\r\n'
                "%s\r\n" % (boundary, k, v)
            ).encode("utf-8")
        )
    for k, (fn, data, ctype) in files.items():
        safe_fn = (fn or "file").replace('"', "_").replace("\r", "").replace("\n", "")
        buf.write(
            (
                "--%s\r\n"
                'Content-Disposition: form-data; name="%s"; filename="%s"\r\n'
                "Content-Type: %s\r\n\r\n" % (boundary, k, safe_fn, ctype)
            ).encode("utf-8")
        )
        buf.write(data)
        buf.write(b"\r\n")
    buf.write(("--%s--\r\n" % boundary).encode("utf-8"))
    return buf.getvalue(), "multipart/form-data; boundary=" + boundary


class FeishuClient(object):
    """Thread-safe Feishu Open API client with automatic token refresh."""

    def __init__(self, app_id: str, app_secret: str) -> None:
        self.app_id = (app_id or "").strip()
        self.app_secret = (app_secret or "").strip()
        self.token = ""
        self._expires_at = 0.0
        self._lock = threading.Lock()
        self.ctx = ssl.create_default_context()

    def is_configured(self) -> bool:
        return bool(self.app_id and self.app_secret)

    def _raw_req(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        token: str = "",
        timeout: int = 30,
    ) -> Tuple[int, Dict[str, Any]]:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if data is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(FEISHU_BASE + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"code": -1, "msg": "HTTP %s: %s" % (e.code, raw[:180])}
        except Exception as e:
            return -1, {"code": -2, "msg": str(e)[:200]}

    def login(self, force: bool = False) -> str:
        with self._lock:
            now = time.time()
            if not force and self.token and now < self._expires_at - 120:
                return self.token
            if not self.is_configured():
                raise RuntimeError("飞书应用凭据未配置（FEISHU_APP_ID / FEISHU_APP_SECRET）")
            _, d = self._raw_req(
                "POST",
                "/auth/v3/tenant_access_token/internal",
                {"app_id": self.app_id, "app_secret": self.app_secret},
                token="",
                timeout=15,
            )
            if d.get("code") != 0 or not d.get("tenant_access_token"):
                raise RuntimeError(
                    "飞书鉴权失败 code=%s msg=%s" % (d.get("code"), str(d.get("msg", ""))[:120])
                )
            self.token = str(d["tenant_access_token"])
            self._expires_at = now + int(d.get("expire", 7200))
            return self.token

    def req(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        retry: bool = True,
        timeout: int = 30,
    ) -> Tuple[int, Dict[str, Any]]:
        tok = self.login(force=False)
        status, d = self._raw_req(method, path, body=body, token=tok, timeout=timeout)
        if isinstance(d, dict) and d.get("code") in (99991663, 99991661, 99991664) and retry:
            tok = self.login(force=True)
            status, d = self._raw_req(method, path, body=body, token=tok, timeout=timeout)
        return status, d

    def upload_media(
        self,
        parent_type: str,
        parent_node: str,
        file_name: str,
        file_bytes: bytes,
        content_type: str = "application/octet-stream",
        timeout: int = 60,
    ) -> str:
        tok = self.login(force=False)
        body, ct = build_multipart(
            {
                "parent_type": parent_type,
                "parent_node": parent_node,
                "file_name": file_name,
                "size": str(len(file_bytes)),
            },
            {"file": (file_name, file_bytes, content_type)},
        )
        for attempt in range(2):
            req = urllib.request.Request(
                FEISHU_BASE + "/drive/v1/medias/upload_all",
                data=body,
                method="POST",
                headers={"Authorization": "Bearer " + tok, "Content-Type": ct},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                    up = json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                raw = e.read().decode("utf-8", "replace")
                try:
                    up = json.loads(raw)
                except Exception:
                    raise RuntimeError("上传素材 HTTP %s: %s" % (e.code, raw[:160]))
            if up.get("code") in (99991663, 99991661, 99991664) and attempt == 0:
                tok = self.login(force=True)
                continue
            if up.get("code") != 0:
                raise RuntimeError("上传素材失败 %s %s" % (up.get("code"), up.get("msg")))
            file_token = (up.get("data") or {}).get("file_token")
            if not file_token:
                raise RuntimeError("上传素材未返回 file_token")
            return str(file_token)
        raise RuntimeError("上传素材鉴权重试失败")

    def download_media(self, file_token: str, attempts: int = 3, timeout: int = 60) -> bytes:
        """Download Feishu drive media by file_token with retry and chunked reading."""
        url = FEISHU_BASE + "/drive/v1/medias/%s/download" % urllib.parse.quote(str(file_token), safe="")
        last_err = None  # type: Optional[Exception]
        for i in range(attempts):
            try:
                tok = self.login(force=(i > 0))
                req = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": "Bearer " + tok,
                        "Connection": "close",
                    },
                )
                with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                    chunks = []
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        chunks.append(chunk)
                data = b"".join(chunks)
                if data:
                    return data
                last_err = RuntimeError("下载返回空数据")
            except Exception as e:
                last_err = e
            if i < attempts - 1:
                time.sleep(1.0 * (i + 1))
        raise last_err if last_err is not None else RuntimeError("下载素材失败")


def get_credentials() -> Tuple[str, str]:
    app_id = os.environ.get("W02_FEISHU_APP_ID", "").strip() or config.FEISHU_APP_ID
    app_secret = os.environ.get("W02_FEISHU_APP_SECRET", "").strip() or config.FEISHU_APP_SECRET
    return app_id, app_secret


def list_wiki_children(client: Any, space_id: str, parent_node_token: str) -> List[Dict[str, Any]]:
    page_token = ""
    total = []  # type: List[Dict[str, Any]]
    while True:
        path = "/wiki/v2/spaces/%s/nodes?parent_node_token=%s&page_size=50" % (
            urllib.parse.quote(space_id, safe=""),
            urllib.parse.quote(parent_node_token, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        _, d = client.req("GET", path)
        if d.get("code") != 0:
            raise RuntimeError("读取知识库成员节点失败 %s %s" % (d.get("code"), d.get("msg")))
        data = d.get("data") or {}
        total.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return total


def find_member_doc(client: Any, space_id: str, crew_node_token: str, name: str) -> Optional[str]:
    """Find member's growth record docx obj_token by exact title, then fuzzy fallback."""
    roots = list_wiki_children(client, space_id, crew_node_token)
    target = DOC_TITLE_TEMPLATE.format(name=name)
    for it in roots:
        if it.get("title") == target and it.get("obj_token"):
            return str(it.get("obj_token"))
    for it in roots:
        t = it.get("title") or ""
        if "成长记录" in t and name in t and it.get("obj_token"):
            return str(it.get("obj_token"))
    return None


def read_doc_blocks(client: Any, obj_token: str) -> List[Dict[str, Any]]:
    """Read all blocks of a Feishu docx (with pagination support)."""
    items = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/docx/v1/documents/%s/blocks?page_size=500" % urllib.parse.quote(obj_token, safe="")
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        _, d = client.req("GET", path)
        if d.get("code") != 0:
            raise RuntimeError("读取文档块失败 %s %s" % (d.get("code"), d.get("msg")))
        data = d.get("data") or {}
        items.extend(data.get("items") or [])
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return items


def snap_doc(client: Any, obj_token: str) -> Tuple[str, List[str], List[str], List[Any], Dict[str, Dict[str, Any]]]:
    """Return (root_id, root_children_ids, texts, block_types, blocks_by_id)."""
    items = read_doc_blocks(client, obj_token)
    root = next((b for b in items if b.get("block_type") == 1), None)
    root_id = str((root or {}).get("block_id") or obj_token)
    kids = list((root or {}).get("children") or [])
    by_id = {str(b.get("block_id")): b for b in items if b.get("block_id")}
    texts = [block_text(by_id.get(bid, {})) for bid in kids]
    bts = [by_id.get(bid, {}).get("block_type") for bid in kids]
    return root_id, kids, texts, bts, by_id


def _mime_for_image_ext(path: str) -> str:
    ext = os.path.splitext(path or "")[1].lower()
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    return "image/png"


def _mime_for_bitable_filename(filename: str) -> str:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".png":
        return "image/png"
    if ext in (".jpg", ".jpeg"):
        return "image/jpeg"
    if ext == ".webp":
        return "image/webp"
    if ext == ".gif":
        return "image/gif"
    if ext in (".md", ".markdown"):
        return "text/markdown"
    return "application/octet-stream"


def _bitable_field_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, list):
        return "".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in v).strip()
    return str(v).strip()


def upload_bitable_media(
    client: Any,
    file_bytes: bytes,
    filename: str,
    parent_node: str = DEFAULT_BITABLE_APP,
    content_type: str = "",
    timeout: int = 60,
) -> str:
    """Upload bytes to Feishu Bitable media store (parent_type=bitable_file) and return file_token."""
    if not file_bytes:
        raise RuntimeError("上传多维表附件失败：文件内容为空")
    safe_name = (filename or "attachment").replace("\\", "/").split("/")[-1]
    safe_name = safe_name.replace('"', "_").replace("\r", "").replace("\n", "").strip() or "attachment"
    ctype = (content_type or "").strip() or _mime_for_bitable_filename(safe_name)
    return client.upload_media(
        "bitable_file",
        parent_node,
        safe_name,
        file_bytes,
        content_type=ctype,
        timeout=timeout,
    )


def find_bitable_record_by_field(
    client: Any,
    app_token: str,
    table_id: str,
    field_name: str,
    field_value: str,
    return_fields: Optional[List[str]] = None,
    label: str = "多维表",
) -> Optional[Dict[str, Any]]:
    """Find a single Bitable record by exact field value via records/search."""
    want = (field_value or "").strip()
    if not want:
        return None
    fields_to_get = list(return_fields) if return_fields else [field_name]
    if field_name not in fields_to_get:
        fields_to_get.append(field_name)
    body = {
        "field_names": fields_to_get,
        "filter": {
            "conjunction": "and",
            "conditions": [
                {
                    "field_name": field_name,
                    "operator": "is",
                    "value": [want],
                }
            ],
        },
    }  # type: Dict[str, Any]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/records/search?page_size=500" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(table_id, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        _, d = client.req("POST", path, body)
        if d.get("code") != 0:
            raise RuntimeError("查询%s失败 %s %s" % (label, d.get("code"), d.get("msg")))
        data = d.get("data") or {}
        for rec in data.get("items") or []:
            if _bitable_field_text((rec.get("fields") or {}).get(field_name)) == want:
                return rec
        if not data.get("has_more"):
            break
        page_token = data.get("page_token") or ""
        if not page_token:
            break
    return None


def find_master_record_id(
    client: Any,
    name: str,
    app_token: str = DEFAULT_BITABLE_APP,
    table_id: str = MASTER_TABLE_ID,
    name_field: str = "微信名（群昵称）",
) -> Optional[str]:
    """Lookup crew member's record_id on 船员总表 (tblvPBcPTZXR0ulX) by exact nickname."""
    rec = find_bitable_record_by_field(
        client,
        app_token,
        table_id,
        name_field,
        name,
        return_fields=[name_field],
        label="船员总表",
    )
    if not rec or not rec.get("record_id"):
        return None
    return str(rec["record_id"])


def update_bitable_record(
    client: Any,
    app_token: str,
    table_id: str,
    record_id: str,
    fields: Dict[str, Any],
    label: str = "多维表",
) -> Dict[str, Any]:
    """Strictly PUT-update an existing Bitable record (NEVER insert via POST)."""
    rid = (record_id or "").strip()
    if not rid:
        raise RuntimeError("更新%s失败：缺少 record_id（禁止新增记录）" % label)
    path = "/bitable/v1/apps/%s/tables/%s/records/%s" % (
        urllib.parse.quote(app_token, safe=""),
        urllib.parse.quote(table_id, safe=""),
        urllib.parse.quote(rid, safe=""),
    )
    _, d = client.req("PUT", path, {"fields": fields})
    if d.get("code") != 0:
        raise RuntimeError("更新%s失败 %s %s" % (label, d.get("code"), d.get("msg")))
    return (d.get("data") or {}).get("record") or {"record_id": rid}


def update_master_record(
    client: Any,
    record_id: str,
    fields: Dict[str, Any],
    app_token: str = DEFAULT_BITABLE_APP,
    table_id: str = MASTER_TABLE_ID,
) -> Dict[str, Any]:
    """Strictly PUT-update an existing record on 船员总表 (tblvPBcPTZXR0ulX)."""
    return update_bitable_record(
        client,
        app_token,
        table_id,
        record_id,
        fields,
        label="船员总表",
    )


def insert_image_block(
    client: Any,
    obj_token: str,
    root_id: str,
    index: int,
    img_path: str,
) -> Tuple[int, Optional[str]]:
    """3-step Feishu docx image insertion with rollback on upload/bind failure."""
    _, d = client.req(
        "POST",
        "/docx/v1/documents/%s/blocks/%s/children?document_revision_id=-1" % (obj_token, root_id),
        {"children": [{"block_type": 27, "image": {}}], "index": index},
    )
    if d.get("code") != 0:
        return int(d.get("code") or -1), None
    children = (d.get("data") or {}).get("children") or [{}]
    blk_id = children[0].get("block_id")
    if not blk_id:
        return -1, None
    try:
        with open(img_path, "rb") as f:
            data = f.read()
        fn = os.path.basename(img_path)
        file_token = client.upload_media(
            "docx_image",
            blk_id,
            fn,
            data,
            content_type=_mime_for_image_ext(img_path),
        )
        _, d2 = client.req(
            "PATCH",
            "/docx/v1/documents/%s/blocks/%s" % (obj_token, blk_id),
            {"replace_image": {"token": file_token}},
        )
        if d2.get("code") != 0:
            raise RuntimeError("绑定图片素材失败 %s %s" % (d2.get("code"), d2.get("msg")))
        return 0, str(blk_id)
    except Exception:
        client.req(
            "DELETE",
            "/docx/v1/documents/%s/blocks/%s/children/batch_delete" % (obj_token, root_id),
            {"start_index": index, "end_index": index + 1},
        )
        raise


def insert_file_block(
    client: Any,
    obj_token: str,
    root_id: str,
    index: int,
    file_path: str,
) -> Tuple[int, Optional[str]]:
    """3-step Feishu docx file attachment insertion with rollback on upload/bind failure."""
    with open(file_path, "rb") as f:
        data = f.read()
    fn = os.path.basename(file_path)
    _, d = client.req(
        "POST",
        "/docx/v1/documents/%s/blocks/%s/children?document_revision_id=-1" % (obj_token, root_id),
        {"children": [{"block_type": 23, "file": {"token": ""}}], "index": index},
    )
    if d.get("code") != 0:
        return int(d.get("code") or -1), None
    view = ((d.get("data") or {}).get("children") or [{}])[0]
    kids = view.get("children") or []
    file_id = kids[0] if kids else view.get("block_id")
    if not file_id:
        return -1, None
    try:
        file_token = client.upload_media(
            "docx_file",
            str(file_id),
            fn,
            data,
            content_type="application/octet-stream",
        )
        _, d2 = client.req(
            "PATCH",
            "/docx/v1/documents/%s/blocks/%s" % (obj_token, file_id),
            {"replace_file": {"token": file_token}},
        )
        if d2.get("code") != 0:
            raise RuntimeError("绑定附件失败 %s %s" % (d2.get("code"), d2.get("msg")))
        return 0, str(file_id)
    except Exception:
        client.req(
            "DELETE",
            "/docx/v1/documents/%s/blocks/%s/children/batch_delete" % (obj_token, root_id),
            {"start_index": index, "end_index": index + 1},
        )
        raise

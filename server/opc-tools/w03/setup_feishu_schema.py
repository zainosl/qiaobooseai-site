#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Idempotent Feishu Bitable schema setup for W03 (Py3.6+ stdlib only).

Creates/verifies inside app_token = QgYdb1dN4ae7kIsq4RvcZ0I9np7:
  1) Detail table `第3关找需求作业提交明细表` (15 fields per PRD 5.1) +
     filtered view `待老师审阅·终稿队列`.
  2) 12 fine-grained W03 columns on `船员总表` (tblvPBcPTZXR0ulX) per PRD 5.2.

STRICT P0 GUARD:
  NEVER touches `fldPuIdShn` (`W03 找需求`), `fldahRzpHu` (`W01 找方向`),
  `fldgE56icI` (`W02 做预判`), or duplicate legacy `W02-额外加次` columns.
"""

import argparse
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

FEISHU_BASE = "https://open.feishu.cn/open-apis"
APP_TOKEN = "QgYdb1dN4ae7kIsq4RvcZ0I9np7"
MASTER_TABLE_ID = "tblvPBcPTZXR0ulX"
DETAIL_TABLE_NAME = "第3关找需求作业提交明细表"
REVIEW_VIEW_NAME = "待老师审阅·终稿队列"

PROTECTED_MASTER_FIELD_IDS = set(["fldPuIdShn", "fldahRzpHu", "fldgE56icI", "fldMVDxRV2", "fldV0pRioA"])
PROTECTED_MASTER_FIELD_NAMES = set(["W03 找需求", "W01 找方向", "W02 做预判", "W02-额外加次"])

DETAIL_FIELD_SPECS = [
    {"field_name": "提交ID", "type": 1},
    {"field_name": "微信名（群昵称）", "type": 1},
    {"field_name": "船员编号/记录ID", "type": 1},
    {
        "field_name": "提交节点",
        "type": 3,
        "property": {
            "options": [
                {"name": "W03-1 用户模型"},
                {"name": "W03-2 渠道与访谈计划"},
                {"name": "W03-3 需求推演终稿"},
            ]
        },
    },
    {
        "field_name": "提交时间",
        "type": 5,
        "property": {"date_formatter": "yyyy/MM/dd HH:mm"},
    },
    {
        "field_name": "提交版次",
        "type": 2,
        "property": {"formatter": "0"},
    },
    {"field_name": "是否最新版本", "type": 7},
    {"field_name": "完整报告md", "type": 17},
    {"field_name": "完整报告正文", "type": 1},
    {"field_name": "用户模型图", "type": 17},
    {"field_name": "一句话/4要素总结", "type": 1},
    {
        "field_name": "调研档位",
        "type": 3,
        "property": {
            "options": [
                {"name": "拿到预付费"},
                {"name": "锁定共创"},
                {"name": "继续深入沟通推进试水"},
                {"name": "及时止损换向"},
            ]
        },
    },
    {"field_name": "是否已发大群", "type": 7},
    {
        "field_name": "审核状态",
        "type": 3,
        "property": {
            "options": [
                {"name": "待老师审阅"},
                {"name": "需补充打磨"},
                {"name": "已通过发证"},
                {"name": "自动解锁小作业"},
            ]
        },
    },
    {"field_name": "老师审阅备注", "type": 1},
]  # type: List[Dict[str, Any]]

MASTER_W03_FIELD_SPECS = [
    {
        "field_name": "W03-1 用户模型",
        "type": 3,
        "property": {"options": [{"name": "未提交"}, {"name": "已提交"}]},
    },
    {
        "field_name": "W03-2 渠道与访谈计划",
        "type": 3,
        "property": {"options": [{"name": "未提交"}, {"name": "已提交"}]},
    },
    {
        "field_name": "W03-3 需求推演终稿",
        "type": 3,
        "property": {"options": [{"name": "未提交"}, {"name": "已提交"}]},
    },
    {
        "field_name": "W03-最新提交时间",
        "type": 5,
        "property": {"date_formatter": "yyyy/MM/dd HH:mm"},
    },
    {
        "field_name": "W03-调研档位",
        "type": 3,
        "property": {
            "options": [
                {"name": "拿到预付费"},
                {"name": "锁定共创"},
                {"name": "继续深入沟通推进试水"},
                {"name": "及时止损换向"},
            ]
        },
    },
    {"field_name": "W03-1-完整报告md", "type": 17},
    {"field_name": "W03-1-用户模型图", "type": 17},
    {"field_name": "W03-1-一句话", "type": 1},
    {"field_name": "W03-2-渠道访谈计划md", "type": 17},
    {"field_name": "W03-2-一句话", "type": 1},
    {"field_name": "W03-3-需求推演终稿md", "type": 17},
    {"field_name": "W03-3-4要素总结", "type": 1},
]  # type: List[Dict[str, Any]]


def _load_env_file(path: str) -> None:
    if not path or not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f.read().splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


class SchemaClient(object):
    def __init__(self, app_id: str, app_secret: str) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.ctx = ssl.create_default_context()
        self.token = ""

    def _raw(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        token: str = "",
        timeout: int = 45,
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
                return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"code": e.code, "msg": raw[:240]}
        except Exception as e:
            return -1, {"code": -2, "msg": str(e)[:240]}

    def login(self) -> str:
        status, d = self._raw(
            "POST",
            "/auth/v3/tenant_access_token/internal",
            {"app_id": self.app_id, "app_secret": self.app_secret},
        )
        if status != 200 or d.get("code") != 0 or not d.get("tenant_access_token"):
            raise RuntimeError("Feishu auth failed: http=%s code=%s msg=%s" % (status, d.get("code"), d.get("msg")))
        self.token = str(d["tenant_access_token"])
        return self.token

    def req(
        self,
        method: str,
        path: str,
        body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if not self.token:
            self.login()
        delays = (0.3, 0.8, 1.5)
        last = {}  # type: Dict[str, Any]
        for attempt in range(len(delays) + 1):
            status, d = self._raw(method, path, body=body, token=self.token)
            last = d
            code = d.get("code")
            if status in (200, 201) and code == 0:
                return d
            if code in (99991663, 99991661, 99991664) and attempt == 0:
                self.login()
                continue
            if (code == 1254607 or status in (429, 500, 502, 503, 504)) and attempt < len(delays):
                time.sleep(delays[attempt])
                continue
            raise RuntimeError(
                "Feishu API error %s %s: http=%s code=%s msg=%s"
                % (method, path, status, code, d.get("msg"))
            )
        raise RuntimeError("Feishu API failed after retries: %r" % (last,))


def list_tables(c: SchemaClient, app_token: str) -> List[Dict[str, Any]]:
    out = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables?page_size=100" % urllib.parse.quote(app_token, safe="")
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = c.req("GET", path)
        data = d.get("data") or {}
        out.extend(data.get("items") or [])
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return out


def list_fields(c: SchemaClient, app_token: str, table_id: str) -> List[Dict[str, Any]]:
    out = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/fields?page_size=200" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(table_id, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = c.req("GET", path)
        data = d.get("data") or {}
        out.extend(data.get("items") or [])
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return out


def list_views(c: SchemaClient, app_token: str, table_id: str) -> List[Dict[str, Any]]:
    out = []  # type: List[Dict[str, Any]]
    page_token = ""
    while True:
        path = "/bitable/v1/apps/%s/tables/%s/views?page_size=100" % (
            urllib.parse.quote(app_token, safe=""),
            urllib.parse.quote(table_id, safe=""),
        )
        if page_token:
            path += "&page_token=" + urllib.parse.quote(page_token, safe="")
        d = c.req("GET", path)
        data = d.get("data") or {}
        out.extend(data.get("items") or [])
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return out


def ensure_detail_table_and_views(c: SchemaClient, app_token: str) -> Dict[str, Any]:
    tables = list_tables(c, app_token)
    detail_table_id = ""
    created_table = False
    for t in tables:
        if (t.get("name") or "").strip() == DETAIL_TABLE_NAME:
            detail_table_id = str(t.get("table_id") or "")
            break

    if not detail_table_id:
        res = c.req(
            "POST",
            "/bitable/v1/apps/%s/tables" % urllib.parse.quote(app_token, safe=""),
            {
                "table": {
                    "name": DETAIL_TABLE_NAME,
                    "default_view_name": "全部提交明细",
                    "fields": DETAIL_FIELD_SPECS,
                }
            },
        )
        detail_table_id = str((res.get("data") or {}).get("table_id") or "")
        if not detail_table_id:
            raise RuntimeError("Create detail table returned no table_id")
        created_table = True
        time.sleep(0.6)

    # Verify all 15 fields exist (create any missing ones idempotently)
    existing_fields = list_fields(c, app_token, detail_table_id)
    by_name = {}  # type: Dict[str, Dict[str, Any]]
    for f in existing_fields:
        fn = (f.get("field_name") or "").strip()
        if fn and fn not in by_name:
            by_name[fn] = f

    created_fields = []  # type: List[str]
    for spec in DETAIL_FIELD_SPECS:
        fn = spec["field_name"]
        if fn in by_name:
            continue
        res = c.req(
            "POST",
            "/bitable/v1/apps/%s/tables/%s/fields"
            % (urllib.parse.quote(app_token, safe=""), urllib.parse.quote(detail_table_id, safe="")),
            spec,
        )
        fld = (res.get("data") or {}).get("field") or {}
        by_name[fn] = fld
        created_fields.append(fn)

    # Refresh full field metadata to capture option IDs accurately
    existing_fields = list_fields(c, app_token, detail_table_id)
    by_name = {(f.get("field_name") or "").strip(): f for f in existing_fields if f.get("field_name")}

    # Ensure filtered view `待老师审阅·终稿队列`
    views = list_views(c, app_token, detail_table_id)
    default_view_id = ""
    review_view_id = ""
    for v in views:
        vname = (v.get("view_name") or "").strip()
        vid = str(v.get("view_id") or "")
        if vname == REVIEW_VIEW_NAME:
            review_view_id = vid
        elif not default_view_id:
            default_view_id = vid

    view_created = False
    view_filter_applied = False
    view_filter_note = ""
    if not review_view_id:
        vres = c.req(
            "POST",
            "/bitable/v1/apps/%s/tables/%s/views"
            % (urllib.parse.quote(app_token, safe=""), urllib.parse.quote(detail_table_id, safe="")),
            {"view_name": REVIEW_VIEW_NAME, "view_type": "grid"},
        )
        review_view_id = str(((vres.get("data") or {}).get("view") or {}).get("view_id") or "")
        view_created = bool(review_view_id)

    if review_view_id:
        # Attempt to configure filter_info on the review view
        def _opt_id(field_name: str, opt_name: str) -> str:
            fld = by_name.get(field_name) or {}
            opts = ((fld.get("property") or {}).get("options") or [])
            for o in opts:
                if (o.get("name") or "").strip() == opt_name:
                    return str(o.get("id") or "")
            return ""

        f_node = str((by_name.get("提交节点") or {}).get("field_id") or "")
        f_latest = str((by_name.get("是否最新版本") or {}).get("field_id") or "")
        f_review = str((by_name.get("审核状态") or {}).get("field_id") or "")
        opt_node3 = _opt_id("提交节点", "W03-3 需求推演终稿")
        opt_pending = _opt_id("审核状态", "待老师审阅")
        if f_node and f_latest and f_review and opt_node3 and opt_pending:
            filter_body = {
                "property": {
                    "filter_info": {
                        "conjunction": "and",
                        "conditions": [
                            {
                                "field_id": f_node,
                                "operator": "is",
                                "value": json.dumps([opt_node3], ensure_ascii=False),
                            },
                            {
                                "field_id": f_latest,
                                "operator": "is",
                                "value": "true",
                            },
                            {
                                "field_id": f_review,
                                "operator": "is",
                                "value": json.dumps([opt_pending], ensure_ascii=False),
                            },
                        ],
                    }
                }
            }
            try:
                c.req(
                    "PATCH",
                    "/bitable/v1/apps/%s/tables/%s/views/%s"
                    % (
                        urllib.parse.quote(app_token, safe=""),
                        urllib.parse.quote(detail_table_id, safe=""),
                        urllib.parse.quote(review_view_id, safe=""),
                    ),
                    filter_body,
                )
                view_filter_applied = True
            except Exception as exc:
                view_filter_note = str(exc)

    detail_field_map = {}  # type: Dict[str, str]
    detail_fields_list = []  # type: List[Dict[str, Any]]
    for spec in DETAIL_FIELD_SPECS:
        fn = spec["field_name"]
        fld = by_name.get(fn) or {}
        fid = str(fld.get("field_id") or "")
        detail_field_map[fn] = fid
        detail_fields_list.append(
            {
                "field_name": fn,
                "field_id": fid,
                "type": fld.get("type", spec["type"]),
                "ui_type": fld.get("ui_type", ""),
            }
        )

    return {
        "table_id": detail_table_id,
        "table_name": DETAIL_TABLE_NAME,
        "created_table": created_table,
        "created_fields": created_fields,
        "default_view_id": default_view_id,
        "review_view_id": review_view_id,
        "review_view_name": REVIEW_VIEW_NAME,
        "review_view_created": view_created,
        "review_view_filter_applied": view_filter_applied,
        "review_view_filter_note": view_filter_note,
        "field_ids": detail_field_map,
        "fields": detail_fields_list,
    }


def ensure_master_w03_fields(c: SchemaClient, app_token: str, master_table_id: str) -> Dict[str, Any]:
    existing_fields = list_fields(c, app_token, master_table_id)
    by_name = {}  # type: Dict[str, Dict[str, Any]]
    for f in existing_fields:
        fn = (f.get("field_name") or "").strip()
        if fn and fn not in by_name:
            by_name[fn] = f

    created = []  # type: List[str]
    reused = []  # type: List[str]
    for spec in MASTER_W03_FIELD_SPECS:
        fn = spec["field_name"]
        if fn in PROTECTED_MASTER_FIELD_NAMES:
            raise RuntimeError("Refusing to touch protected master field: %s" % fn)
        if fn in by_name:
            reused.append(fn)
            continue
        res = c.req(
            "POST",
            "/bitable/v1/apps/%s/tables/%s/fields"
            % (urllib.parse.quote(app_token, safe=""), urllib.parse.quote(master_table_id, safe="")),
            spec,
        )
        fld = (res.get("data") or {}).get("field") or {}
        fid = str(fld.get("field_id") or "")
        if fid in PROTECTED_MASTER_FIELD_IDS:
            raise RuntimeError("Unexpected protected field_id returned: %s" % fid)
        by_name[fn] = fld
        created.append(fn)

    # Re-fetch to verify final field list and types
    refreshed = list_fields(c, app_token, master_table_id)
    ref_by_name = {}  # type: Dict[str, Dict[str, Any]]
    for f in refreshed:
        fn = (f.get("field_name") or "").strip()
        if fn and fn not in ref_by_name:
            ref_by_name[fn] = f

    master_field_map = {}  # type: Dict[str, str]
    master_fields_list = []  # type: List[Dict[str, Any]]
    for spec in MASTER_W03_FIELD_SPECS:
        fn = spec["field_name"]
        fld = ref_by_name.get(fn) or {}
        fid = str(fld.get("field_id") or "")
        master_field_map[fn] = fid
        master_fields_list.append(
            {
                "field_name": fn,
                "field_id": fid,
                "type": fld.get("type", spec["type"]),
                "ui_type": fld.get("ui_type", ""),
            }
        )

    return {
        "table_id": master_table_id,
        "created_fields": created,
        "reused_fields": reused,
        "field_ids": master_field_map,
        "fields": master_fields_list,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Idempotent Feishu W03 schema setup")
    parser.add_argument("--env-file", default="", help="Optional .env file with FEISHU_APP_ID / FEISHU_APP_SECRET")
    parser.add_argument("--out-json", default="", help="Optional output path for schema_config.json")
    args = parser.parse_args()

    if args.env_file:
        _load_env_file(args.env_file)
    app_id = (os.environ.get("W03_FEISHU_APP_ID") or os.environ.get("FEISHU_APP_ID") or "").strip()
    app_secret = (os.environ.get("W03_FEISHU_APP_SECRET") or os.environ.get("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        sys.stderr.write("ERROR: FEISHU_APP_ID / FEISHU_APP_SECRET not set.\n")
        return 2

    client = SchemaClient(app_id, app_secret)
    client.login()

    detail_info = ensure_detail_table_and_views(client, APP_TOKEN)
    master_info = ensure_master_w03_fields(client, APP_TOKEN, MASTER_TABLE_ID)

    schema = {
        "app_token": APP_TOKEN,
        "master_table_id": MASTER_TABLE_ID,
        "detail_table_id": detail_info["table_id"],
        "detail_table_name": DETAIL_TABLE_NAME,
        "detail_default_view_id": detail_info["default_view_id"],
        "detail_review_view_id": detail_info["review_view_id"],
        "detail_review_view_name": REVIEW_VIEW_NAME,
        "detail_fields": detail_info["field_ids"],
        "master_fields": master_info["field_ids"],
        "protected_master_field_ids": sorted(PROTECTED_MASTER_FIELD_IDS),
        "protected_master_field_names": sorted(PROTECTED_MASTER_FIELD_NAMES),
    }

    if args.out_json:
        parent = os.path.dirname(os.path.abspath(args.out_json))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(args.out_json, "w", encoding="utf-8") as f:
            json.dump(schema, f, ensure_ascii=False, indent=2)
            f.write("\n")

    report = {
        "ok": True,
        "app_token": APP_TOKEN,
        "detail_table": detail_info,
        "master_table": master_info,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

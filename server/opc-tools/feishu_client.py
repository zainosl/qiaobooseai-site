#!/usr/bin/env python3
"""Feishu Open API client for 实战船员跟踪总表 (roster sync, unlock sync, detail & master backfill)."""

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import config
import db

_TOKEN_LOCK = threading.Lock()
_CACHED_TOKEN = ""
_CACHED_EXPIRES_AT = 0.0
_MASTER_FIELDS_ENSURED = False
_DETAIL_TABLE_ID = ""


def _cell_to_text(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, (int, float, bool)):
        return str(val)
    if isinstance(val, dict):
        if "text" in val:
            return str(val["text"]).strip()
        if "link" in val:
            return str(val["link"]).strip()
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        parts: List[str] = []
        for item in val:
            t = _cell_to_text(item)
            if t:
                parts.append(t)
        return "".join(parts).strip()
    return str(val).strip()


def is_configured() -> bool:
    return bool(config.FEISHU_APP_ID and config.FEISHU_APP_SECRET and config.FEISHU_MASTER_APP_TOKEN)


def _feishu_req(
    path: str,
    method: str = "GET",
    body: Optional[Dict[str, Any]] = None,
    token: str = "",
    timeout: int = 18,
) -> Dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(config.FEISHU_BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
            parsed["_http_status"] = e.code
            return parsed
        except Exception:
            return {"code": e.code, "msg": raw[:300]}


def get_tenant_token() -> str:
    global _CACHED_TOKEN, _CACHED_EXPIRES_AT
    if not is_configured():
        raise RuntimeError("feishu_not_configured")
    with _TOKEN_LOCK:
        now = time.time()
        if _CACHED_TOKEN and now < _CACHED_EXPIRES_AT - 120:
            return _CACHED_TOKEN
        res = _feishu_req(
            "/auth/v3/tenant_access_token/internal",
            method="POST",
            body={"app_id": config.FEISHU_APP_ID, "app_secret": config.FEISHU_APP_SECRET},
            timeout=12,
        )
        if res.get("code") != 0 or not res.get("tenant_access_token"):
            raise RuntimeError(f"feishu_auth_failed:{res.get('code')}:{res.get('msg')}")
        _CACHED_TOKEN = str(res["tenant_access_token"])
        _CACHED_EXPIRES_AT = now + int(res.get("expire", 7200))
        return _CACHED_TOKEN


def sync_roster_from_feishu(force: bool = False) -> Tuple[int, Optional[str]]:
    """Sync 实战船员跟踪总表 (tblvPBcPTZXR0ulX) into local SQLite roster_cache."""
    if not is_configured():
        if config.FEISHU_ALLOW_DEV_ROSTER and not db.list_roster():
            dev_items = [
                {"nickname": "乔不不斯", "record_id": "rec_dev_00", "batch_label": "讲师标杆", "w01_status": "标杆(已发VIP券)", "w02_status": "达标(已发证)", "feishu_unlock_raw": "VIP无限", "feishu_extra_raw": ""},
                {"nickname": "宋长生", "record_id": "rec_dev_15", "batch_label": "实战1群", "w01_status": "达标(已发证)", "w02_status": "未交", "feishu_unlock_raw": "", "feishu_extra_raw": ""},
                {"nickname": "李柏昱", "record_id": "rec_dev_01", "batch_label": "实战1群", "w01_status": "达标(已发证)", "w02_status": "已交工具1", "feishu_unlock_raw": "已解锁工具2+3", "feishu_extra_raw": ""},
            ]
            return db.replace_roster_cache(dev_items), None
        return len(db.list_roster()), "feishu_not_configured"

    if not force and db.roster_cache_age() < config.ROSTER_CACHE_TTL_SECONDS and db.list_roster():
        return len(db.list_roster()), None

    try:
        token = get_tenant_token()
        items: List[Dict[str, str]] = []
        page_token = ""
        app = urllib.parse.quote(config.FEISHU_MASTER_APP_TOKEN, safe="")
        tid = urllib.parse.quote(config.FEISHU_MASTER_TABLE_ID, safe="")
        for _ in range(10):
            qs = "?page_size=500" + (f"&page_token={urllib.parse.quote(page_token, safe='')}" if page_token else "")
            res = _feishu_req(f"/bitable/v1/apps/{app}/tables/{tid}/records{qs}", method="GET", token=token, timeout=18)
            if res.get("code") != 0:
                return len(db.list_roster()), f"feishu_roster_err:{res.get('code')}:{res.get('msg')}"
            data = res.get("data") or {}
            for rec in data.get("items") or []:
                f = rec.get("fields") or {}
                nick = _cell_to_text(f.get("微信名（群昵称）")) or _cell_to_text(f.get("微信名")) or _cell_to_text(f.get("姓名"))
                if not nick:
                    continue
                items.append(
                    {
                        "nickname": nick,
                        "record_id": str(rec.get("record_id") or ""),
                        "batch_label": _cell_to_text(f.get("批次/身份")),
                        "w01_status": _cell_to_text(f.get("W01 找方向")),
                        "w02_status": _cell_to_text(f.get("W02 做预判")),
                        "feishu_unlock_raw": _cell_to_text(f.get("W02-工具解锁")),
                        "feishu_extra_raw": _cell_to_text(f.get("W02-额外加次")),
                    }
                )
            if not data.get("has_more") or not data.get("page_token"):
                break
            page_token = str(data["page_token"])

        if items:
            db.replace_roster_cache(items)
        return len(items), None
    except Exception as exc:
        return len(db.list_roster()), str(exc)


def ensure_master_tracking_fields(token: str) -> None:
    """Ensure lightweight W02 tracking columns exist on 实战船员跟踪总表 (never touches W02 做预判)."""
    global _MASTER_FIELDS_ENSURED
    if _MASTER_FIELDS_ENSURED:
        return
    app = urllib.parse.quote(config.FEISHU_MASTER_APP_TOKEN, safe="")
    tid = urllib.parse.quote(config.FEISHU_MASTER_TABLE_ID, safe="")
    listed = _feishu_req(f"/bitable/v1/apps/{app}/tables/{tid}/fields?page_size=200", method="GET", token=token)
    if listed.get("code") != 0:
        return
    existing = {item.get("field_name") for item in (listed.get("data") or {}).get("items") or []}
    wanted = [
        ("W02-AI工具进度", 1),
        ("W02-最新预判报告", 15),
        ("W02-工具解锁", 1),
        ("W02-额外加次", 1),
    ]
    for fname, ftype in wanted:
        if fname in existing:
            continue
        _feishu_req(
            f"/bitable/v1/apps/{app}/tables/{tid}/fields",
            method="POST",
            token=token,
            body={"field_name": fname, "type": ftype},
        )
    _MASTER_FIELDS_ENSURED = True


def ensure_detail_table(token: str) -> str:
    """Find or create the W02_AI工具运行明细 sub-table inside the same Feishu Bitable."""
    global _DETAIL_TABLE_ID
    if _DETAIL_TABLE_ID:
        return _DETAIL_TABLE_ID
    if config.FEISHU_DETAIL_TABLE_ID:
        _DETAIL_TABLE_ID = config.FEISHU_DETAIL_TABLE_ID
        return _DETAIL_TABLE_ID
    cached = db.get_meta("feishu_detail_table_id", "")
    if cached:
        _DETAIL_TABLE_ID = cached
        return _DETAIL_TABLE_ID

    app = urllib.parse.quote(config.FEISHU_MASTER_APP_TOKEN, safe="")
    listed = _feishu_req(f"/bitable/v1/apps/{app}/tables?page_size=100", method="GET", token=token)
    if listed.get("code") == 0:
        for tbl in (listed.get("data") or {}).get("items") or []:
            if (tbl.get("name") or "").strip() == config.FEISHU_DETAIL_TABLE_NAME:
                _DETAIL_TABLE_ID = str(tbl.get("table_id") or "")
                if _DETAIL_TABLE_ID:
                    db.set_meta("feishu_detail_table_id", _DETAIL_TABLE_ID)
                    return _DETAIL_TABLE_ID

    # Create detail table cleanly
    created = _feishu_req(
        f"/bitable/v1/apps/{app}/tables",
        method="POST",
        token=token,
        body={
            "table": {
                "name": config.FEISHU_DETAIL_TABLE_NAME,
                "default_view_name": "全部运行明细",
                "fields": [
                    {"field_name": "运行ID", "type": 1},
                    {"field_name": "微信名（群昵称）", "type": 1},
                    {"field_name": "工具名称", "type": 1},
                    {"field_name": "运行状态", "type": 1},
                    {"field_name": "运行时间", "type": 1},
                    {"field_name": "耗时(秒)", "type": 2},
                    {"field_name": "Token消耗", "type": 2},
                    {"field_name": "LLM费用(USD)", "type": 2},
                    {"field_name": "估算总费(CNY)", "type": 2},
                    {"field_name": "信号与结论摘要", "type": 1},
                    {"field_name": "报告永久链接", "type": 15},
                    {"field_name": "输入摘要", "type": 1},
                    {"field_name": "Dify运行ID", "type": 1},
                ],
            }
        },
    )
    if created.get("code") == 0 and (created.get("data") or {}).get("table_id"):
        _DETAIL_TABLE_ID = str(created["data"]["table_id"])
        db.set_meta("feishu_detail_table_id", _DETAIL_TABLE_ID)
        return _DETAIL_TABLE_ID
    raise RuntimeError(f"create_detail_table_failed:{created.get('code')}:{created.get('msg')}")


def sync_job_to_feishu(job_id: str) -> Tuple[bool, str]:
    """Backfill completed job to both detail sub-table and master student row."""
    job = db.get_job(job_id)
    if not job:
        return False, "job_not_found"
    if not is_configured():
        db.update_job(job_id, feishu_synced=0, feishu_sync_error="feishu_not_configured")
        return False, "feishu_not_configured"

    errors: List[str] = []
    try:
        token = get_tenant_token()
        app = urllib.parse.quote(config.FEISHU_MASTER_APP_TOKEN, safe="")
        tool_spec = config.TOOLS_SPEC.get(job["tool_key"], {})
        tool_name = tool_spec.get("short_name", job["tool_key"])
        report_url = f"{config.PUBLIC_BASE_URL}/r/{job['job_id']}"

        try:
            summary = json.loads(job.get("summary_json") or "{}")
        except Exception:
            summary = {}
        try:
            inputs = json.loads(job.get("inputs_json") or "{}")
        except Exception:
            inputs = {}

        primary_input = ""
        for v in inputs.values():
            if isinstance(v, str) and v.strip():
                primary_input = v.strip()[:300]
                break

        usd = float(job.get("total_price_usd") or 0.0)
        est_cny = round(usd * config.USD_CNY_RATE + config.SEARCH_API_COST_CNY.get(job["tool_key"], 0.0), 2)
        verdict_txt = " | ".join(x for x in [summary.get("light", ""), summary.get("verdict", "")] if x)[:500]

        # 1. Insert full detail row into W02_AI工具运行明细
        try:
            detail_tid = ensure_detail_table(token)
            detail_fields = {
                "运行ID": job["job_id"],
                "微信名（群昵称）": job["nickname"],
                "工具名称": tool_name,
                "运行状态": "成功" if job["status"] == "succeeded" else job["status"],
                "运行时间": job.get("finished_at") or job.get("created_at"),
                "耗时(秒)": round(float(job.get("elapsed_seconds") or 0.0), 1),
                "Token消耗": int(job.get("total_tokens") or 0),
                "LLM费用(USD)": round(usd, 4),
                "估算总费(CNY)": est_cny,
                "信号与结论摘要": verdict_txt,
                "报告永久链接": {"text": f"查看 {tool_name} 报告", "link": report_url},
                "输入摘要": primary_input,
                "Dify运行ID": job.get("dify_run_id") or "",
            }
            res_det = _feishu_req(
                f"/bitable/v1/apps/{app}/tables/{urllib.parse.quote(detail_tid, safe='')}/records",
                method="POST",
                token=token,
                body={"fields": detail_fields},
            )
            if res_det.get("code") != 0:
                errors.append(f"detail_write:{res_det.get('code')}:{res_det.get('msg')}")
        except Exception as exc:
            errors.append(f"detail_exc:{exc}")

        # 2. Update master student row (PUT only, never overwrites W02 做预判)
        record_id = job.get("feishu_record_id") or ""
        if not record_id:
            member = db.find_roster_member(job["nickname"])
            if member:
                record_id = member.get("record_id", "")
        if record_id and not record_id.startswith("rec_dev_"):
            try:
                ensure_master_tracking_fields(token)
                done_tools = db.get_succeeded_tools_for_user(job["nickname"])
                label_map = {"tool1": "工具1✅", "tool2": "工具2✅", "tool3": "工具3✅"}
                progress_str = " · ".join(label_map.get(t, t) for t in done_tools)
                ts_short = (job.get("finished_at") or job.get("created_at") or "")[5:16]
                if ts_short:
                    progress_str = f"{progress_str} ({ts_short})"
                master_tid = urllib.parse.quote(config.FEISHU_MASTER_TABLE_ID, safe="")
                res_put = _feishu_req(
                    f"/bitable/v1/apps/{app}/tables/{master_tid}/records/{urllib.parse.quote(record_id, safe='')}",
                    method="PUT",
                    token=token,
                    body={
                        "fields": {
                            "W02-AI工具进度": progress_str,
                            "W02-最新预判报告": {"text": f"查看 {tool_name} 完整报告", "link": report_url},
                        }
                    },
                )
                if res_put.get("code") != 0:
                    errors.append(f"master_put:{res_put.get('code')}:{res_put.get('msg')}")
            except Exception as exc:
                errors.append(f"master_exc:{exc}")

    except Exception as exc:
        errors.append(str(exc))

    ok = len(errors) == 0
    err_str = "; ".join(errors)[:500]
    db.update_job(job_id, feishu_synced=1 if ok else 0, feishu_sync_error=err_str)
    return ok, err_str


def push_unlock_to_master(nickname: str, unlocked: bool) -> Optional[str]:
    """Mirror admin unlock click back into Feishu Master Table W02-工具解锁 column."""
    if not is_configured():
        return None
    member = db.find_roster_member(nickname)
    if not member or not member.get("record_id") or member["record_id"].startswith("rec_dev_"):
        return None
    try:
        token = get_tenant_token()
        ensure_master_tracking_fields(token)
        app = urllib.parse.quote(config.FEISHU_MASTER_APP_TOKEN, safe="")
        master_tid = urllib.parse.quote(config.FEISHU_MASTER_TABLE_ID, safe="")
        rid = urllib.parse.quote(member["record_id"], safe="")
        val = "已交工具1作业(解锁工具2+3)" if unlocked else ""
        res = _feishu_req(
            f"/bitable/v1/apps/{app}/tables/{master_tid}/records/{rid}",
            method="PUT",
            token=token,
            body={"fields": {"W02-工具解锁": val}},
        )
        if res.get("code") != 0:
            return f"feishu_unlock_put:{res.get('code')}:{res.get('msg')}"
        return None
    except Exception as exc:
        return str(exc)


def test_feishu_connectivity() -> Dict[str, Any]:
    t0 = time.time()
    if not is_configured():
        return {"ok": False, "ms": 0, "detail": "未配置 FEISHU_APP_ID / FEISHU_APP_SECRET"}
    try:
        get_tenant_token()
        return {"ok": True, "ms": round((time.time() - t0) * 1000), "detail": "open.feishu.cn 认证成功"}
    except Exception as exc:
        return {"ok": False, "ms": round((time.time() - t0) * 1000), "detail": str(exc)}

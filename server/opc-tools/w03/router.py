# -*- coding: utf-8 -*-
"""HTTP route dispatcher for /opc/api/w03/* (and /opc-api/w03/*) mounted on server.py.

Reuses w02.auth device-binding cookies (w02_sid, Path=/opc/) & bindings.json so
crew members already bound on /opc/w02/ are automatically recognized on /opc/w03/.
"""

import json
import os
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import config
from w02 import auth as w02_auth
from w02 import router as w02_router
from w03 import service, stage_config

MAX_SUBMIT_BODY = int(os.environ.get("W03_MAX_BODY", str(50 * 1024 * 1024)))
_NOINDEX_HDRS = {"X-Robots-Tag": "noindex, nofollow"}


def match_w03_subpath(path: str) -> Optional[str]:
    """If path starts with /opc/api/w03 or /opc-api/w03, return normalized subpath."""
    for prefix in ("/opc/api/w03", "/opc-api/w03"):
        if path == prefix:
            return "/"
        if path.startswith(prefix + "/"):
            return path[len(prefix):]
    return None


def _is_https_request(handler: Any) -> bool:
    proto = (handler.headers.get("X-Forwarded-Proto") or "").strip().lower()
    if proto == "https":
        return True
    host = (handler.headers.get("Host") or "").strip().lower()
    if host.startswith("127.0.0.1") or host.startswith("localhost"):
        return False
    return config.PUBLIC_BASE_URL.startswith("https://")


def _auth_identity(handler: Any) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    openid = w02_auth.openid_from_cookie(handler.headers.get("Cookie") or "")
    return openid, (w02_auth.bound_identity(openid) if openid else None)


def _send_json(handler: Any, status: int, payload: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
    hdrs = dict(_NOINDEX_HDRS)
    if extra_headers:
        hdrs.update(extra_headers)
    handler._send_json(status, payload, extra_headers=hdrs)


def _send_attachment(handler: Any, data: bytes, filename: str, content_type: str) -> None:
    ascii_fallback = "w03_asset" + (os.path.splitext(filename)[1] or ".bin")
    quoted = urllib.parse.quote(filename)
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Robots-Tag", "noindex, nofollow")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header(
        "Content-Disposition",
        'attachment; filename="%s"; filename*=UTF-8\'\'%s' % (ascii_fallback, quoted),
    )
    for k, v in handler._cors_headers().items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(data)


def _require_service_ready(handler: Any) -> bool:
    ready, err = service.is_ready()
    if not ready:
        _send_json(handler, 503, {"ok": False, "error": "后端飞书服务未就绪：%s" % (err or "missing_config")})
        return False
    return True


def _read_json_small(handler: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    try:
        length = int(handler.headers.get("Content-Length") or "0")
    except ValueError:
        return None, "无效的 Content-Length"
    if length < 0 or length > 1024 * 1024:
        return None, "请求体过大"
    raw = handler.rfile.read(length) if length > 0 else b"{}"
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return None, "无效的 JSON 请求体"
    if not isinstance(parsed, dict):
        return None, "JSON 必须为对象"
    return parsed, None


def _resolve_request_name(handler: Any, qs: Dict[str, List[str]]) -> Tuple[Optional[str], Optional[int], Optional[str]]:
    """Resolve authenticated student name; returns (name, http_err_status, err_msg)."""
    _, bound = _auth_identity(handler)
    if bound and bound.get("name"):
        return str(bound["name"]), None, None
    mode = w02_auth.get_auth_mode()
    if mode in ("wechat", "device"):
        return None, 401, "请先选择并绑定你的微信群昵称"
    name = (qs.get("name") or [""])[0].strip()
    if not name:
        return None, 400, "缺少 name 参数"
    return name, None, None


def _check_unlock_for_key(handler: Any, qs: Dict[str, List[str]], unlock_min: int) -> Tuple[bool, int, str]:
    """Check whether current caller has unlocked >= unlock_min. Unbound callers get 403 for locked assets."""
    if unlock_min <= 1:
        return True, 200, ""
    _, bound = _auth_identity(handler)
    if bound and bound.get("name"):
        name = str(bound["name"])
    elif w02_auth.get_auth_mode() == "dev" and (qs.get("name") or [""])[0].strip():
        name = (qs.get("name") or [""])[0].strip()
    else:
        return False, 403, "该资料尚未解锁：请先绑定微信群昵称并完成前置节点作业提交"
    ready, err = service.is_ready()
    if not ready:
        return False, 503, "后端飞书服务未就绪：%s" % (err or "missing_config")
    st = service.get_status(name)
    if not st.get("ok"):
        return False, 403, st.get("error") or "无法校验解锁状态"
    unlocked_max = int(st.get("unlockedMax") or 1)
    if unlocked_max < unlock_min:
        prev = unlock_min - 1
        return False, 403, "尚未解锁：请先提交节点 %d 作业后再下载该资料" % prev
    return True, 200, ""


def handle_get(handler: Any, subpath: str, qs: Dict[str, List[str]]) -> None:
    try:
        if subpath == "/health":
            ready, err = service.is_ready()
            schema = stage_config.load_schema_config()
            if not ready:
                _send_json(
                    handler,
                    503,
                    {
                        "ok": False,
                        "service": "qiaoboose-w03-homework",
                        "auth_mode": w02_auth.get_auth_mode(),
                        "error": err or "not_ready",
                    },
                )
                return
            _send_json(
                handler,
                200,
                {
                    "ok": True,
                    "service": "qiaoboose-w03-homework",
                    "auth_mode": w02_auth.get_auth_mode(),
                    "detail_table_id": schema.get("detail_table_id") or "",
                },
            )
            return

        if subpath == "/config":
            _send_json(handler, 200, stage_config.get_public_config())
            return

        if subpath == "/me":
            mode = w02_auth.get_auth_mode()
            openid, bound = _auth_identity(handler)
            cookie = None
            if not openid and mode == "device":
                openid = w02_auth.new_identity("dev")
                cookie = w02_auth.session_cookie(openid, secure=_is_https_request(handler))
                bound = None
            out = {
                "ok": True,
                "auth_mode": mode,
                "authenticated": bool(openid),
                "bound": bool(bound),
                "in_wechat": w02_auth.in_wechat(handler.headers.get("User-Agent") or ""),
            }  # type: Dict[str, Any]
            if bound:
                out["name"] = bound.get("name")
                out["record_id"] = bound.get("record_id")
                out["bound_at"] = bound.get("bound_at")
            _send_json(handler, 200, out, extra_headers={"Set-Cookie": cookie} if cookie else None)
            return

        if subpath == "/names":
            if not _require_service_ready(handler):
                return
            _send_json(handler, 200, {"ok": True, "names": service.list_names()})
            return

        if subpath == "/status":
            if not _require_service_ready(handler):
                return
            name, err_code, err_msg = _resolve_request_name(handler, qs)
            if err_code or not name:
                _send_json(handler, err_code or 401, {"ok": False, "error": err_msg or "请先绑定身份"})
                return
            force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "TRUE")
            reconcile = (qs.get("reconcile") or ["0"])[0] in ("1", "true", "TRUE")
            st = service.get_status(name, force=force, reconcile=reconcile)
            _send_json(handler, 200 if st.get("ok") else 404, st)
            return

        if subpath == "/history":
            if not _require_service_ready(handler):
                return
            name, err_code, err_msg = _resolve_request_name(handler, qs)
            if err_code or not name:
                _send_json(handler, err_code or 401, {"ok": False, "error": err_msg or "请先绑定身份"})
                return
            hist = service.get_history(name)
            _send_json(handler, 200 if hist.get("ok") else 502, hist)
            return

        if subpath == "/asset":
            key = (qs.get("key") or [""])[0].strip().lower()
            fpath, spec, err = stage_config.resolve_asset(key)
            if err == "not_found" or not spec:
                _send_json(handler, 404, {"ok": False, "error": "请求的资料不存在"})
                return
            if err or not fpath:
                _send_json(handler, 404, {"ok": False, "error": "资料文件暂不可用：%s" % (err or "missing")})
                return
            # Free download for skill1 (no login or unlock required!)
            if not spec.get("free_download"):
                allowed, code, msg = _check_unlock_for_key(handler, qs, int(spec["unlock_min"]))
                if not allowed:
                    _send_json(handler, code, {"ok": False, "key": key, "locked": True, "error": msg})
                    return
            with open(fpath, "rb") as f:
                data = f.read()
            _send_attachment(handler, data, spec["filename"], spec["content_type"])
            return

        if subpath == "/template-text":
            allowed, code, msg = _check_unlock_for_key(handler, qs, 3)
            if not allowed:
                _send_json(handler, code, {"ok": False, "locked": True, "error": msg})
                return
            _send_json(handler, 200, stage_config.read_template_text())
            return

        _send_json(handler, 404, {"ok": False, "error": "not_found"})
    except Exception as e:
        _send_json(handler, 500, {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:180])})


def handle_post(handler: Any, subpath: str) -> None:
    try:
        if subpath == "/bind":
            if not _require_service_ready(handler):
                handler.close_connection = True
                return
            openid, bound = _auth_identity(handler)
            extra_hdrs = None  # type: Optional[Dict[str, str]]
            if not openid:
                if w02_auth.get_auth_mode() == "device":
                    openid = w02_auth.new_identity("dev")
                    extra_hdrs = {"Set-Cookie": w02_auth.session_cookie(openid, secure=_is_https_request(handler))}
                else:
                    _send_json(handler, 401, {"ok": False, "error": "请先完成身份授权后再绑定"})
                    return
            if bound:
                _send_json(
                    handler,
                    409,
                    {
                        "ok": False,
                        "error": "当前设备已绑定船员「%s」，个人无法修改；如需变更请联系运营" % bound["name"],
                    },
                )
                return
            body, err = _read_json_small(handler)
            if err or body is None:
                _send_json(handler, 400, {"ok": False, "error": err or "请求体无效"})
                return
            code = str(body.get("code") or "").strip().upper()
            via = "direct"
            if code:
                info = w02_auth.consume_code(code)
                if not info:
                    _send_json(handler, 400, {"ok": False, "error": "绑定码无效或已被使用，请联系运营重新获取"})
                    return
                name = str(info.get("name") or "").strip()
                via = "code"
            else:
                name = str(body.get("name") or "").strip()
            if not name:
                _send_json(handler, 400, {"ok": False, "error": "请选择或填写飞书名单中的微信群昵称"})
                return
            rec = service.find_master_member(name)
            if not rec or not rec.get("record_id"):
                _send_json(
                    handler,
                    404,
                    {"ok": False, "error": "未在《船员总表》中找到昵称「%s」，请从名单中选择或核对后重试" % name},
                )
                return
            ok, _, msg = w02_auth.bind(openid, str(rec["record_id"]), name, via=via)
            if not ok:
                _send_json(handler, 409, {"ok": False, "error": msg or "绑定失败"})
                return
            _send_json(
                handler,
                200,
                {
                    "ok": True,
                    "bound": True,
                    "name": name,
                    "record_id": str(rec["record_id"]),
                    "devices": len(w02_auth.devices_of(str(rec["record_id"]))),
                    "status": service.get_status(name, force=True),
                },
                extra_headers=extra_hdrs,
            )
            return

        if subpath == "/submit":
            if not _require_service_ready(handler):
                handler.close_connection = True
                return
            _, bound = _auth_identity(handler)
            if not bound and w02_auth.get_auth_mode() in ("wechat", "device"):
                _send_json(handler, 401, {"ok": False, "error": "请先选择并绑定你的微信群昵称后再提交作业"})
                return
            try:
                length = int(handler.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            ctype = handler.headers.get("Content-Type") or ""
            if length <= 0 or "multipart/form-data" not in ctype.lower():
                _send_json(handler, 400, {"ok": False, "error": "需要 multipart/form-data 请求格式"})
                return
            if length > MAX_SUBMIT_BODY:
                handler.close_connection = True
                _send_json(
                    handler,
                    413,
                    {"ok": False, "error": "上传内容过大（上限 %d MB）" % (MAX_SUBMIT_BODY // (1024 * 1024))},
                )
                return
            raw_body = handler.rfile.read(length)
            if len(raw_body) < length:
                handler.close_connection = True
                _send_json(handler, 400, {"ok": False, "error": "请求体不完整，请重试"})
                return
            parts = w02_router.parse_multipart(raw_body, ctype)
            if bound:
                name = str(bound["name"])
            else:
                name = str(parts.get("name", "")).strip()

            node_raw = str(parts.get("node", "")).strip()
            summary = str(parts.get("summary", "")).strip()
            md_text = str(parts.get("md_text", "")) if not isinstance(parts.get("md_text"), tuple) else ""
            survey_tier = str(parts.get("survey_tier", "")).strip()
            posted_raw = str(parts.get("posted_in_group", "")).strip().lower()
            posted_in_group = posted_raw in ("true", "1", "yes", "on")

            md_file = parts.get("md_file")
            img_file = parts.get("image_file")
            md_bytes, md_name = (md_file[1], md_file[0]) if isinstance(md_file, tuple) else (None, None)
            img_bytes, img_name = (img_file[1], img_file[0]) if isinstance(img_file, tuple) else (None, None)

            result = service.submit(
                name=name,
                node=node_raw,
                summary=summary,
                md_bytes=md_bytes,
                md_name=md_name,
                md_text=md_text,
                img_bytes=img_bytes,
                img_name=img_name,
                survey_tier=survey_tier,
                posted_in_group=posted_in_group,
            )
            http_status = 200 if result.get("ok") else int(result.pop("status_code", 400))
            if "status_code" in result:
                result.pop("status_code", None)
            _send_json(handler, http_status, result)
            return

        _send_json(handler, 404, {"ok": False, "error": "not_found"})
    except Exception as e:
        _send_json(handler, 500, {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:180])})

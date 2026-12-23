# -*- coding: utf-8 -*-
"""HTTP route dispatcher for /opc/api/w02/* (and /opc-api/w02/*) mounted on server.py."""

import json
import os
import re
import urllib.parse
import uuid
from email.parser import BytesParser
from email.policy import default as email_policy
from typing import Any, Dict, List, Optional, Tuple

import config
from w02 import auth, service, stage_config

MAX_SUBMIT_BODY = int(os.environ.get("W02_MAX_BODY", str(50 * 1024 * 1024)))
_NAME_RE = re.compile(r'(?:^|;)\s*name="([^"]*)"', re.I)
_NAME_FALLBACK_RE = re.compile(r"(?:^|;)\s*name=([^;]*)", re.I)
_NOINDEX_HDRS = {"X-Robots-Tag": "noindex, nofollow"}


def parse_multipart(body: bytes, content_type: str) -> Dict[str, Any]:
    """Parse multipart/form-data using Python 3.6+ email stdlib."""
    fake = (
        b"Content-Type: "
        + content_type.encode("latin-1", "replace")
        + b"\r\nMIME-Version: 1.0\r\n\r\n"
        + body
    )
    msg = BytesParser(policy=email_policy).parsebytes(fake)
    out = {}  # type: Dict[str, Any]
    for part in msg.iter_parts():
        cd = part.get("Content-Disposition", "") or ""
        m = _NAME_RE.search(cd)
        if m:
            name = m.group(1)
        else:
            m2 = _NAME_FALLBACK_RE.search(cd)
            name = m2.group(1).strip() if m2 else ""
        if not name:
            continue
        filename = part.get_filename()
        data = part.get_payload(decode=True)
        if filename is not None:
            out[name] = (filename, data or b"")
        else:
            out[name] = (data or b"").decode("utf-8", "replace")
    return out


def match_w02_subpath(path: str) -> Optional[str]:
    """If path starts with /opc/api/w02 or /opc-api/w02, return normalized subpath (e.g. '/health')."""
    for prefix in ("/opc/api/w02", "/opc-api/w02"):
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
    openid = auth.openid_from_cookie(handler.headers.get("Cookie") or "")
    return openid, (auth.bound_identity(openid) if openid else None)


def _send_redirect(handler: Any, location: str, cookie: Optional[str] = None) -> None:
    handler.send_response(302)
    handler.send_header("Location", location)
    handler.send_header("Content-Length", "0")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Robots-Tag", "noindex, nofollow")
    for k, v in handler._cors_headers().items():
        handler.send_header(k, v)
    if cookie:
        handler.send_header("Set-Cookie", cookie)
    handler.end_headers()


def _send_json(handler: Any, status: int, payload: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
    hdrs = dict(_NOINDEX_HDRS)
    if extra_headers:
        hdrs.update(extra_headers)
    handler._send_json(status, payload, extra_headers=hdrs)


def _send_zip(handler: Any, data: bytes, filename: str) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "application/zip")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Robots-Tag", "noindex, nofollow")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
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


def _require_wechat_ready(handler: Any) -> bool:
    mode = auth.get_auth_mode()
    appid, secret, _ = auth.get_wx_config()
    if mode == "wechat" and not (appid and secret):
        _send_json(handler, 503, {"ok": False, "error": "微信授权未配置：请设置 W02_WX_APPID 与 W02_WX_SECRET"})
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


def handle_get(handler: Any, subpath: str, qs: Dict[str, List[str]]) -> None:
    try:
        if subpath == "/health":
            ready, err = service.is_ready()
            if not ready:
                _send_json(
                    handler,
                    503,
                    {
                        "ok": False,
                        "service": "qiaoboose-w02-homework",
                        "auth_mode": auth.get_auth_mode(),
                        "error": err or "not_ready",
                    },
                )
                return
            _send_json(
                handler,
                200,
                {
                    "ok": True,
                    "service": "qiaoboose-w02-homework",
                    "auth_mode": auth.get_auth_mode(),
                },
            )
            return

        if subpath == "/config":
            _send_json(handler, 200, stage_config.get_public_config())
            return

        if subpath == "/me":
            mode = auth.get_auth_mode()
            appid, secret, _ = auth.get_wx_config()
            openid, bound = _auth_identity(handler)
            cookie = None
            if not openid and mode == "device":
                openid = auth.new_identity("dev")
                cookie = auth.session_cookie(openid, secure=_is_https_request(handler))
                bound = None
            out = {
                "ok": True,
                "auth_mode": mode,
                "authenticated": bool(openid),
                "bound": bool(bound),
                "in_wechat": auth.in_wechat(handler.headers.get("User-Agent") or ""),
                "wechat_configured": bool(appid and secret),
            }  # type: Dict[str, Any]
            if bound:
                out["name"] = bound.get("name")
                out["record_id"] = bound.get("record_id")
                out["bound_at"] = bound.get("bound_at")
            _send_json(handler, 200, out, extra_headers={"Set-Cookie": cookie} if cookie else None)
            return

        if subpath == "/auth/start":
            if not _require_wechat_ready(handler):
                return
            mode = auth.get_auth_mode()
            openid, _ = _auth_identity(handler)
            if openid:
                _send_redirect(handler, "/opc/w02/")
                return
            secure = _is_https_request(handler)
            if mode == "device":
                _send_redirect(handler, "/opc/w02/", auth.session_cookie(auth.new_identity("dev"), secure=secure))
                return
            if mode == "dev":
                dev_openid = (qs.get("dev_openid") or [""])[0].strip()
                if not dev_openid or not re.match(r"^[A-Za-z0-9_.:-]{3,64}$", dev_openid):
                    dev_openid = "wx_dev_" + uuid.uuid4().hex[:10]
                _send_redirect(handler, "/opc/w02/", auth.session_cookie(dev_openid, secure=secure))
                return
            proto = (handler.headers.get("X-Forwarded-Proto") or "https").strip()
            _send_redirect(handler, auth.authorize_url(handler.headers.get("Host") or "qiaoboose.com", proto))
            return

        if subpath == "/auth/callback":
            if not _require_wechat_ready(handler):
                return
            code = (qs.get("code") or [""])[0].strip()
            st = (qs.get("state") or [""])[0].strip()
            if not code or not auth.consume_state(st):
                _send_json(handler, 400, {"ok": False, "error": "微信授权参数无效或已过期，请重新进入"})
                return
            try:
                openid = auth.exchange_code(code)
            except Exception as e:
                _send_json(handler, 502, {"ok": False, "error": "换取微信身份失败：%s" % str(e)[:160]})
                return
            if not openid:
                _send_json(handler, 502, {"ok": False, "error": "微信未返回 openid"})
                return
            _send_redirect(handler, "/opc/w02/", auth.session_cookie(openid, secure=_is_https_request(handler)))
            return

        if subpath == "/names":
            if not _require_service_ready(handler):
                return
            _send_json(handler, 200, {"ok": True, "names": service.list_names()})
            return

        if subpath == "/status":
            if not _require_service_ready(handler):
                return
            _, bound = _auth_identity(handler)
            if bound:
                _send_json(handler, 200, service.get_status(bound["name"]))
                return
            if auth.get_auth_mode() in ("wechat", "device"):
                _send_json(handler, 401, {"ok": False, "error": "请先完成首次身份绑定（选择并确认你的船员记录）"})
                return
            name = (qs.get("name") or [""])[0]
            if not name.strip():
                _send_json(handler, 400, {"ok": False, "error": "缺少 name 参数"})
                return
            _send_json(handler, 200, service.get_status(name))
            return

        if subpath == "/history":
            if not _require_service_ready(handler):
                return
            _, bound = _auth_identity(handler)
            if bound:
                _send_json(handler, 200, service.get_history(bound["name"]))
                return
            if auth.get_auth_mode() in ("wechat", "device"):
                _send_json(handler, 401, {"ok": False, "error": "请先完成首次身份绑定（选择并确认你的船员记录）"})
                return
            name = (qs.get("name") or [""])[0]
            if not name.strip():
                _send_json(handler, 400, {"ok": False, "error": "缺少 name 参数"})
                return
            _send_json(handler, 200, service.get_history(name))
            return

        if subpath == "/skill":
            stage = (qs.get("stage") or [""])[0].strip()
            fpath, fname, err = stage_config.resolve_skill_zip(stage)
            if err or not fpath or not fname:
                code = 400 if stage not in stage_config.SKILL_ZIPS else 404
                _send_json(
                    handler,
                    code,
                    {
                        "ok": False,
                        "stage": stage,
                        "skill_ready": False,
                        "error": err or "Skill 压缩包尚未开放",
                    },
                )
                return
            with open(fpath, "rb") as f:
                data = f.read()
            _send_zip(handler, data, fname)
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
                if auth.get_auth_mode() == "device":
                    openid = auth.new_identity("dev")
                    extra_hdrs = {"Set-Cookie": auth.session_cookie(openid, secure=_is_https_request(handler))}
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
            replace_owner = False
            if code:
                info = auth.consume_code(code)
                if not info:
                    _send_json(handler, 400, {"ok": False, "error": "绑定码无效或已被使用，请联系运营重新获取"})
                    return
                name = str(info.get("name") or "").strip()
                replace_owner = True
            else:
                name = str(body.get("name") or "").strip()
            if not name:
                _send_json(handler, 400, {"ok": False, "error": "请选择或填写飞书名单中的昵称"})
                return
            c = service.get_client()
            rec = service.find_record(c, name)
            if not rec:
                _send_json(
                    handler,
                    404,
                    {"ok": False, "error": "未找到昵称「%s」，请从名单中选择或核对后重试" % name},
                )
                return
            ok, _, msg = auth.bind(
                openid,
                str(rec.get("record_id")),
                name,
                via="code" if replace_owner else "direct",
            )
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
                    "record_id": rec.get("record_id"),
                    "devices": len(auth.devices_of(str(rec.get("record_id")))),
                    "status": service.get_status(name),
                },
                extra_headers=extra_hdrs,
            )
            return

        if subpath == "/expect":
            if not _require_service_ready(handler):
                handler.close_connection = True
                return
            _, bound = _auth_identity(handler)
            body, err = _read_json_small(handler)
            if err or body is None:
                _send_json(handler, 400, {"ok": False, "error": err or "请求体无效"})
                return
            if bound:
                name = bound["name"]
            elif auth.get_auth_mode() in ("wechat", "device"):
                _send_json(handler, 401, {"ok": False, "error": "请先完成首次身份绑定（选择并确认你的船员记录）"})
                return
            else:
                name = str(body.get("name") or "").strip()
            result = service.set_expect(name, str(body.get("expect") or ""))
            _send_json(handler, 200 if result.get("ok") else 400, result)
            return

        if subpath == "/submit":
            if not _require_service_ready(handler):
                handler.close_connection = True
                return
            _, bound = _auth_identity(handler)
            if not bound and auth.get_auth_mode() in ("wechat", "device"):
                _send_json(handler, 401, {"ok": False, "error": "请先完成首次身份绑定（选择并确认你的船员记录）"})
                return
            try:
                length = int(handler.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            ctype = handler.headers.get("Content-Type") or ""
            if length <= 0 or "multipart/form-data" not in ctype.lower():
                _send_json(handler, 400, {"ok": False, "error": "需要 multipart/form-data"})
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
            parts = parse_multipart(raw_body, ctype)
            if bound:
                name = bound["name"]
            else:
                name = str(parts.get("name", "")).strip()
            module_raw = str(parts.get("module", "")).strip()
            summary = str(parts.get("summary", "")).strip()
            try:
                module = int(module_raw)
            except ValueError:
                _send_json(handler, 400, {"ok": False, "error": "module 必须是 1/2/3"})
                return
            if module not in (1, 2, 3):
                _send_json(handler, 400, {"ok": False, "error": "module 必须是 1/2/3"})
                return
            md_file = parts.get("md_file")
            img_file = parts.get("image_file")
            md_bytes, md_name = (md_file[1], md_file[0]) if isinstance(md_file, tuple) else (None, None)
            img_bytes, img_name = (img_file[1], img_file[0]) if isinstance(img_file, tuple) else (None, None)
            result = service.submit(name, module, summary, md_bytes, md_name, img_bytes, img_name)
            _send_json(handler, 200 if result.get("ok") else 400, result)
            return

        _send_json(handler, 404, {"ok": False, "error": "not_found"})
    except Exception as e:
        _send_json(handler, 500, {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:180])})

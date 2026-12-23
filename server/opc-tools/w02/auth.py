# -*- coding: utf-8 -*-
"""W02 identity session & multi-device persistent binding store (stdlib, Py3.6+).

Production defaults strictly to W02_AUTH_MODE='device' (NEVER defaults to 'dev').
Data (bindings.json & session_secret) is stored inside persistent DATA_DIR
(default: <OPC_DATA_DIR>/w02, e.g. /var/lib/qiaoboose-opc-tools/w02) so deployments
never wipe bound student devices.
"""

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

import config

SESSION_TTL = 30 * 86400
COOKIE_NAME = "w02_sid"
COOKIE_PATH = "/opc/"

_lock = threading.RLock()
_secret_lock = threading.Lock()
_cached_secret = None  # type: Optional[bytes]
_cached_secret_path = ""
_oauth_states = {}  # type: Dict[str, float]
_state_lock = threading.Lock()


def get_auth_mode() -> str:
    """Return active auth mode: 'device' (default), 'wechat', or 'dev' (explicit only)."""
    mode = (os.environ.get("W02_AUTH_MODE") or "device").strip().lower()
    if mode not in ("device", "wechat", "dev"):
        return "device"
    return mode


def get_wx_config() -> Tuple[str, str, str]:
    appid = (os.environ.get("W02_WX_APPID") or "").strip()
    secret = (os.environ.get("W02_WX_SECRET") or "").strip()
    callback = (os.environ.get("W02_WX_CALLBACK") or "").strip()
    return appid, secret, callback


def get_data_dir() -> str:
    env_dir = (os.environ.get("W02_DATA_DIR") or "").strip()
    if env_dir:
        return env_dir
    return os.path.join(str(config.DATA_DIR), "w02")


def get_bindings_path() -> str:
    env_file = (os.environ.get("W02_BINDINGS_FILE") or "").strip()
    if env_file:
        return env_file
    return os.path.join(get_data_dir(), "bindings.json")


def reset_secret_cache() -> None:
    global _cached_secret, _cached_secret_path
    with _secret_lock:
        _cached_secret = None
        _cached_secret_path = ""


def _get_session_secret() -> bytes:
    """Persist signing secret alongside bindings.json so deploys/restarts keep sessions valid."""
    global _cached_secret, _cached_secret_path
    env = (os.environ.get("W02_SESSION_SECRET") or "").strip()
    if env:
        return env.encode("utf-8")
    bpath = get_bindings_path()
    sec_path = os.path.join(os.path.dirname(bpath), "session_secret")
    with _secret_lock:
        if _cached_secret is not None and _cached_secret_path == sec_path:
            return _cached_secret
        try:
            if os.path.isfile(sec_path):
                with open(sec_path, "r", encoding="ascii") as f:
                    val = f.read().strip()
                if len(val) >= 32:
                    _cached_secret = val.encode("ascii")
                    _cached_secret_path = sec_path
                    return _cached_secret
            secret = uuid.uuid4().hex + uuid.uuid4().hex
            os.makedirs(os.path.dirname(sec_path), exist_ok=True)
            tmp = sec_path + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:6])
            with open(tmp, "w", encoding="ascii") as f:
                f.write(secret)
            try:
                os.chmod(tmp, 0o600)
            except Exception:
                pass
            os.replace(tmp, sec_path)
            _cached_secret = secret.encode("ascii")
            _cached_secret_path = sec_path
            return _cached_secret
        except Exception:
            fallback = (config.SESSION_SECRET or "w02_fallback_secret").encode("utf-8")
            _cached_secret = fallback
            _cached_secret_path = sec_path
            return _cached_secret


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_dec(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sign_session(openid: str) -> str:
    payload = _b64u(openid.encode("utf-8"))
    sig = hmac.new(_get_session_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return payload + "." + sig


def verify_session(sid: str) -> Optional[str]:
    if not sid or "." not in sid:
        return None
    payload, sig = sid.rsplit(".", 1)
    want = hmac.new(_get_session_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, want):
        return None
    try:
        openid = _b64u_dec(payload).decode("utf-8")
    except Exception:
        return None
    return openid or None


def openid_from_cookie(cookie_header: str) -> Optional[str]:
    if not cookie_header:
        return None
    for seg in cookie_header.split(";"):
        k, _, v = seg.strip().partition("=")
        if k == COOKIE_NAME:
            return verify_session(v.strip())
    return None


def session_cookie(openid: str, secure: bool = False) -> str:
    parts = [
        "%s=%s" % (COOKIE_NAME, sign_session(openid)),
        "Path=%s" % COOKIE_PATH,
        "Max-Age=%d" % SESSION_TTL,
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def in_wechat(user_agent: str) -> bool:
    return "MicroMessenger" in (user_agent or "")


def _load() -> Dict[str, Any]:
    with _lock:
        bpath = get_bindings_path()
        if not os.path.isfile(bpath):
            return {"version": 2, "by_openid": {}, "by_record": {}, "codes": {}}
        try:
            with open(bpath, "r", encoding="utf-8") as f:
                d = json.load(f)
            by_openid = d.get("by_openid") or {}
            raw = d.get("by_record") or {}
            by_record = {}  # type: Dict[str, List[str]]
            for rid, v in raw.items():
                if isinstance(v, str):
                    by_record[rid] = [v] if v else []
                elif isinstance(v, list):
                    by_record[rid] = [x for x in v if x]
                else:
                    by_record[rid] = []
            for oid, entry in by_openid.items():
                rid = entry.get("record_id")
                if not rid:
                    continue
                lst = by_record.setdefault(rid, [])
                if oid not in lst:
                    lst.append(oid)
            for rid in list(by_record.keys()):
                by_record[rid] = [x for x in by_record[rid] if x in by_openid]
                if not by_record[rid]:
                    by_record.pop(rid, None)
            return {
                "version": 2,
                "by_openid": by_openid,
                "by_record": by_record,
                "codes": d.get("codes") or {},
            }
        except Exception:
            return {"version": 2, "by_openid": {}, "by_record": {}, "codes": {}}


def _save(data: Dict[str, Any]) -> None:
    with _lock:
        bpath = get_bindings_path()
        parent = os.path.dirname(bpath)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = bpath + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:6])
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, bpath)


def bound_identity(openid: Optional[str]) -> Optional[Dict[str, Any]]:
    if not openid:
        return None
    return _load()["by_openid"].get(openid)


def new_identity(prefix: str = "dev") -> str:
    return "%s_%s" % (prefix, uuid.uuid4().hex[:12])


def devices_of(record_id: Optional[str]) -> List[str]:
    if not record_id:
        return []
    return list(_load()["by_record"].get(record_id) or [])


def bind(
    openid: str,
    record_id: str,
    name: str,
    via: str = "direct",
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    if not openid or not record_id or not name:
        return False, None, "缺少绑定参数"
    with _lock:
        d = _load()
        cur = d["by_openid"].get(openid)
        if cur:
            if cur.get("record_id") == record_id:
                return True, cur, None
            return (
                False,
                None,
                "当前设备已绑定船员「%s」，个人无法修改；如需变更请联系运营" % cur.get("name"),
            )
        entry = {
            "openid": openid,
            "record_id": record_id,
            "name": name,
            "via": via,
            "bound_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        d["by_openid"][openid] = entry
        devices = d["by_record"].setdefault(record_id, [])
        if openid not in devices:
            devices.append(openid)
        _save(d)
        return True, entry, None


def issue_code(record_id: str, name: str) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    with _lock:
        d = _load()
        while True:
            raw_hex = uuid.uuid4().hex[:8]
            code = "".join(alphabet[int(c, 16) % len(alphabet)] for c in raw_hex)
            if code not in d["codes"]:
                break
        d["codes"][code] = {
            "record_id": record_id,
            "name": name,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        _save(d)
        return code


def consume_code(code: str) -> Optional[Dict[str, Any]]:
    code_norm = (code or "").strip().upper()
    if not code_norm:
        return None
    with _lock:
        d = _load()
        entry = d["codes"].pop(code_norm, None)
        if entry:
            _save(d)
        return entry


def list_codes() -> Dict[str, Any]:
    return dict(_load()["codes"])


def unbind(key: str) -> Optional[Dict[str, Any]]:
    with _lock:
        d = _load()
        if key in d["by_openid"]:
            entry = d["by_openid"].pop(key)
            rid = entry.get("record_id")
            lst = [x for x in d["by_record"].get(rid, []) if x != key]
            if lst:
                d["by_record"][rid] = lst
            else:
                d["by_record"].pop(rid, None)
            _save(d)
            return entry
        matched = [k for k, v in d["by_openid"].items() if v.get("name") == key]
        if not matched:
            return None
        first = None
        for k in matched:
            entry = d["by_openid"].pop(k)
            if first is None:
                first = entry
            d["by_record"].pop(entry.get("record_id"), None)
        _save(d)
        return first


def list_bindings() -> List[Dict[str, Any]]:
    return sorted(_load()["by_openid"].values(), key=lambda x: x.get("bound_at", ""))


def _new_state() -> str:
    st = uuid.uuid4().hex
    with _state_lock:
        _oauth_states[st] = time.time()
        now = time.time()
        for k in list(_oauth_states.keys()):
            if now - _oauth_states[k] > 600:
                _oauth_states.pop(k, None)
    return st


def consume_state(st: str) -> bool:
    with _state_lock:
        ts = _oauth_states.pop(st, None)
    return bool(ts and (time.time() - ts) <= 600)


def authorize_url(host: str, proto: str = "https") -> str:
    appid, _, callback = get_wx_config()
    redirect = callback or ("%s://%s/opc/api/w02/auth/callback" % (proto, host))
    state = _new_state()
    qs = urllib.parse.urlencode(
        {
            "appid": appid,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": "snsapi_base",
            "state": state,
        }
    )
    return "https://open.weixin.qq.com/connect/oauth2/authorize?" + qs + "#wechat_redirect"


def exchange_code(code: str) -> str:
    appid, secret, _ = get_wx_config()
    url = "https://api.weixin.qq.com/sns/oauth2/access_token?" + urllib.parse.urlencode(
        {
            "appid": appid,
            "secret": secret,
            "code": code,
            "grant_type": "authorization_code",
        }
    )
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("errcode"):
        raise RuntimeError("微信授权失败 %s %s" % (data.get("errcode"), data.get("errmsg")))
    return str(data.get("openid") or "")

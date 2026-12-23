#!/usr/bin/env python3
"""HTTP API server for Qiaoboose OPC Station 2 AI Tools (port 127.0.0.1:8792)."""

import base64
import csv
import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Dict, List, Optional, Tuple

import config
import db
import dify_runner
import docx_builder
import evidence_collector
import feishu_client
import provider_balances
import query_splitter
import report_parser
import team_wall
from w02 import router as w02_router
from w02 import service as w02_service

COOKIE_NAME = "qb_opc_session"
TEAM_WALL_COOKIE_NAME = "qb_opc_team_wall"
SESSION_TTL_SECONDS = 14 * 24 * 3600
MAX_JSON_BODY = 12 * 1024 * 1024  # 12 MB (for docx export with Mermaid PNGs)
STATIC_OPC_DIR = Path(__file__).resolve().parents[2] / "opc"
SERVE_STATIC_LOCAL = os.environ.get("OPC_SERVE_STATIC", "0") in ("1", "true", "TRUE")


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _b64url_enc(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_dec(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sign_session(nickname: str, is_admin: bool) -> str:
    payload = {
        "n": nickname,
        "a": 1 if is_admin else 0,
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    body = _b64url_enc(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(config.SESSION_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_enc(sig)}"


def verify_session(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    parts = token.split(".", 1)
    if len(parts) != 2:
        return None
    body, sig_b64 = parts
    expected = _b64url_enc(
        hmac.new(config.SESSION_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected):
        return None
    try:
        data = json.loads(_b64url_dec(body).decode("utf-8"))
    except Exception:
        return None
    if int(data.get("exp") or 0) < int(time.time()):
        return None
    nick = str(data.get("n") or "").strip()
    if not nick:
        return None
    return {"nickname": nick, "is_admin": bool(data.get("a"))}


_ACCESS_CODE_STRIP_CHARS = " \t\r\n\v\f\u3000\u00a0"


def normalize_access_code(value: Any) -> str:
    """Normalize camp access code: strip ASCII/full-width/NBSP edge whitespace and lowercase."""
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    return str(value).strip(_ACCESS_CODE_STRIP_CHARS).lower()


def verify_access_code(provided: Any, expected: Optional[str] = None) -> bool:
    """Case-insensitive, edge-whitespace-tolerant, constant-time camp access code comparison."""
    provided_norm = normalize_access_code(provided)
    expected_norm = normalize_access_code(config.ACCESS_CODE if expected is None else expected)
    if not provided_norm or not expected_norm:
        return False
    return hmac.compare_digest(provided_norm, expected_norm)


def _decode_header_value(raw: Optional[str]) -> str:
    """Recover UTF-8 header bytes decoded as latin-1 by BaseHTTPRequestHandler."""
    s = raw or ""
    if not s:
        return ""
    try:
        return s.encode("latin-1").decode("utf-8")
    except Exception:
        return s


def _access_code_fingerprint() -> str:
    return hashlib.sha256(f"tw_v1:{normalize_access_code(config.ACCESS_CODE)}".encode("utf-8")).hexdigest()[:16]


def sign_team_wall_session() -> str:
    payload = {
        "scope": "team_wall",
        "fp": _access_code_fingerprint(),
        "exp": int(time.time()) + SESSION_TTL_SECONDS,
    }
    body = _b64url_enc(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(config.SESSION_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_enc(sig)}"


def verify_team_wall_session(token: str) -> bool:
    if not token or "." not in token or not normalize_access_code(config.ACCESS_CODE):
        return False
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
    body, sig_b64 = parts
    expected = _b64url_enc(
        hmac.new(config.SESSION_SECRET.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig_b64, expected):
        return False
    try:
        data = json.loads(_b64url_dec(body).decode("utf-8"))
    except Exception:
        return False
    if data.get("scope") != "team_wall":
        return False
    if int(data.get("exp") or 0) < int(time.time()):
        return False
    return hmac.compare_digest(str(data.get("fp") or ""), _access_code_fingerprint())


def _sanitize_job_public(job: Dict[str, Any], include_report: bool = False) -> Dict[str, Any]:
    """Return job object with zero cost/billing fields for student/public permalink views."""
    try:
        summary = json.loads(job.get("summary_json") or "{}")
    except Exception:
        summary = {}
    try:
        nodes = json.loads(job.get("nodes_json") or "[]")
    except Exception:
        nodes = []
    out: Dict[str, Any] = {
        "job_id": job["job_id"],
        "nickname": job["nickname"],
        "tool_key": job["tool_key"],
        "tool_title": config.TOOLS_SPEC.get(job["tool_key"], {}).get("title", job["tool_key"]),
        "tool_short_name": config.TOOLS_SPEC.get(job["tool_key"], {}).get("short_name", job["tool_key"]),
        "status": job["status"],
        "progress_stage": job.get("progress_stage", ""),
        "progress_pct": int(job.get("progress_pct") or 0),
        "nodes": nodes,
        "summary": summary,
        "has_handoff": bool(job.get("handoff_pack")),
        "elapsed_seconds": round(float(job.get("elapsed_seconds") or 0.0), 1),
        "error_message": job.get("error_message", ""),
        "feishu_synced": bool(job.get("feishu_synced")),
        "created_at": job.get("created_at", ""),
        "finished_at": job.get("finished_at", ""),
        "permalink": f"{config.PUBLIC_BASE_URL}/r/{job['job_id']}",
    }
    if include_report:
        cleaned_md = report_parser.clean_report_markdown(job.get("report_md", ""))
        handoff = job.get("handoff_pack") or report_parser.extract_handoff_pack(job["tool_key"], cleaned_md)
        out["report_md"] = cleaned_md
        out["handoff_pack"] = handoff
        out["has_handoff"] = bool(handoff)
        if cleaned_md and (
            not summary.get("one_line_summary")
            or (not summary.get("has_handoff") and handoff)
            or "upload.dify.ai" in job.get("report_md", "")
        ):
            out["summary"] = report_parser.extract_summary(job["tool_key"], cleaned_md)
    return out


class OpcToolsHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        ts = db.bj_now()
        print(f"[{ts}] {self.address_string()} {fmt % args}", flush=True)

    def _cors_headers(self) -> Dict[str, str]:
        origin = (self.headers.get("Origin") or "").strip()
        if origin and origin in config.ALLOWED_ORIGINS:
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Headers": "Content-Type, X-Admin-Secret, X-OPC-Access-Code, X-Access-Code, Authorization",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            }
        return {}

    def _send_json(self, status: int, payload: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in self._cors_headers().items():
            self.send_header(k, v)
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        filename: Optional[str] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if filename:
            quoted = urllib.parse.quote(filename)
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quoted}")
        for k, v in self._cors_headers().items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None, "invalid_content_length"
        if length < 0 or length > MAX_JSON_BODY:
            return None, "body_too_large"
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return None, "invalid_json"
        if not isinstance(parsed, dict):
            return None, "json_object_required"
        return parsed, None

    def _get_session(self) -> Optional[Dict[str, Any]]:
        cookie_hdr = self.headers.get("Cookie") or ""
        if cookie_hdr:
            c = SimpleCookie()
            try:
                c.load(cookie_hdr)
                if COOKIE_NAME in c:
                    sess = verify_session(c[COOKIE_NAME].value)
                    if sess:
                        return sess
            except Exception:
                pass
        return None

    def _require_admin(self) -> Optional[Dict[str, Any]]:
        sess = self._get_session()
        if sess and sess.get("is_admin"):
            return sess
        hdr_secret = (self.headers.get("X-Admin-Secret") or "").strip()
        if config.ADMIN_SECRET and hdr_secret and hmac.compare_digest(hdr_secret, config.ADMIN_SECRET):
            return {"nickname": "乔不不斯", "is_admin": True}
        self._send_json(403, {"ok": False, "error": "仅限讲师/老板管理账号访问"})
        return None

    def _make_set_cookie(self, token: str, clear: bool = False, cookie_name: str = COOKIE_NAME) -> str:
        is_https = (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" or config.PUBLIC_BASE_URL.startswith("https://")
        # In local HTTP dev on 127.0.0.1, omit Secure so browser accepts cookie
        host = (self.headers.get("Host") or "").lower()
        if host.startswith("127.0.0.1") or host.startswith("localhost"):
            is_https = False
        max_age = 0 if clear else SESSION_TTL_SECONDS
        parts = [
            f"{cookie_name}={'' if clear else token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        if is_https:
            parts.append("Secure")
        return "; ".join(parts)

    def _verify_team_wall_auth(self, body: Optional[Dict[str, Any]] = None) -> bool:
        """Verify camp passcode via HttpOnly signed cookie, header, or POST JSON access_code."""
        # 1. Dedicated team-wall signed cookie
        cookie_hdr = self.headers.get("Cookie") or ""
        if cookie_hdr:
            c = SimpleCookie()
            try:
                c.load(cookie_hdr)
                if TEAM_WALL_COOKIE_NAME in c and verify_team_wall_session(c[TEAM_WALL_COOKIE_NAME].value):
                    return True
            except Exception:
                pass
        # 2. Existing /opc/ authenticated session cookie
        if self._get_session() is not None:
            return True
        # 3. Direct access code via header (or POST body)
        candidates: List[Any] = []
        for hdr in ("X-OPC-Access-Code", "X-Access-Code"):
            v = _decode_header_value(self.headers.get(hdr))
            if v:
                candidates.append(v)
        auth_hdr = _decode_header_value(self.headers.get("Authorization")).strip()
        if auth_hdr.lower().startswith("bearer "):
            tok = auth_hdr[7:]
            if tok:
                candidates.append(tok)
        if isinstance(body, dict) and "access_code" in body:
            candidates.append(body.get("access_code"))
        for cand in candidates:
            if verify_access_code(cand):
                return True
        return False

    def _try_serve_local_static(self, path: str) -> bool:
        if not SERVE_STATIC_LOCAL:
            return False
        if path in ("/", "/opc", "/opc/") or re.fullmatch(r"/opc/r/r_[a-f0-9]+/?", path):
            idx = STATIC_OPC_DIR / "index.html"
            if idx.is_file():
                self._send_bytes(200, idx.read_bytes(), "text/html; charset=utf-8")
                return True
        if path.startswith("/opc/"):
            rel = path[len("/opc/"):].strip("/")
            if ".." not in rel:
                target = STATIC_OPC_DIR / rel
                if target.is_dir():
                    target = target / "index.html"
                if target.is_file():
                    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                        ctype += "; charset=utf-8"
                    self._send_bytes(200, target.read_bytes(), ctype)
                    return True
        return False

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for k, v in self._cors_headers().items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        w02_sub = w02_router.match_w02_subpath(path)
        if w02_sub is not None:
            w02_router.handle_get(self, w02_sub, qs)
            return

        if path in ("/opc/api/team-wall/data", "/opc-api/team-wall/data"):
            self._handle_team_wall_get_data(qs)
            return

        if path == "/opc-api/health":
            self._send_json(200, {
                "ok": True,
                "service": "qiaoboose-opc-tools",
                "roster_count": len(db.list_roster()),
                "mock_mode": config.DIFY_MOCK_MODE,
                "time_bj": db.bj_now(),
            })
            return

        if path == "/opc-api/config":
            self._send_json(200, {
                "ok": True,
                "default_quota": config.DEFAULT_QUOTA_PER_TOOL,
                "evidence_stage_limit": config.EVIDENCE_STAGE_LIMIT,
                "tools": [config.TOOLS_SPEC["tool1"], config.TOOLS_SPEC["tool2"], config.TOOLS_SPEC["tool3"]],
                "unlock_rule_text": "每人每工具默认限 1 次；工具 2 和工具 3 需在提交工具 1 作业并由助教解锁后开放。",
                "mock_mode": config.DIFY_MOCK_MODE,
            })
            return

        if path == "/opc-api/me":
            sess = self._get_session()
            if not sess:
                self._send_json(200, {"ok": True, "authenticated": False})
                return
            force = qs.get("refresh", ["0"])[0] in ("1", "true")
            feishu_client.sync_roster_from_feishu(force=force)
            ent = db.compute_entitlements(sess["nickname"], is_admin=sess["is_admin"])
            self._send_json(200, {
                "ok": True,
                "authenticated": True,
                "is_admin": sess["is_admin"],
                "entitlements": ent,
            })
            return

        if path == "/opc-api/jobs":
            sess = self._get_session()
            if not sess:
                self._send_json(401, {"ok": False, "error": "请先登录"})
                return
            rows = db.list_jobs_for_user(sess["nickname"])
            jobs_out = [_sanitize_job_public(r, include_report=False) for r in rows]
            # Find latest handoff packs from succeeded tool1 and tool2
            latest_handoffs: Dict[str, Dict[str, str]] = {}
            for r in rows:
                if r["status"] == "succeeded":
                    tk = r["tool_key"]
                    hp = r.get("handoff_pack") or ""
                    if not hp and tk in ("tool1", "tool2"):
                        full_j = db.get_job(r["job_id"])
                        if full_j and full_j.get("report_md"):
                            hp = report_parser.extract_handoff_pack(tk, full_j["report_md"])
                    if hp and tk not in latest_handoffs:
                        latest_handoffs[tk] = {
                            "job_id": r["job_id"],
                            "created_at": r["created_at"],
                            "handoff_pack": hp,
                        }
            self._send_json(200, {"ok": True, "jobs": jobs_out, "latest_handoffs": latest_handoffs})
            return

        # Job detail / permalink view
        m_job = re.fullmatch(r"/opc-api/(?:jobs|reports)/(r_[a-f0-9]+)", path)
        if m_job:
            job_id = m_job.group(1)
            job = db.get_job(job_id)
            if not job:
                self._send_json(404, {"ok": False, "error": "未找到该报告记录"})
                return
            # Report permalinks are shareable via unguessable job_id (used in Feishu Bitable);
            # never leak cost/admin fields here.
            self._send_json(200, {"ok": True, "job": _sanitize_job_public(job, include_report=True)})
            return

        # Direct Markdown download
        m_md = re.fullmatch(r"/opc-api/reports/(r_[a-f0-9]+)/markdown", path)
        if m_md:
            job = db.get_job(m_md.group(1))
            if not job or not job.get("report_md"):
                self._send_json(404, {"ok": False, "error": "报告尚未生成或不存在"})
                return
            fname = f"{job['nickname']}_{config.TOOLS_SPEC[job['tool_key']]['short_name']}_{job['job_id']}.md"
            cleaned_md = report_parser.clean_report_markdown(job["report_md"])
            self._send_bytes(200, cleaned_md.encode("utf-8"), "text/markdown; charset=utf-8", filename=fname)
            return

        # Direct Word (.docx) download (without browser Mermaid PNGs)
        m_docx = re.fullmatch(r"/opc-api/reports/(r_[a-f0-9]+)/docx", path)
        if m_docx:
            self._handle_docx_export(m_docx.group(1), mermaid_pngs=[])
            return

        # ---- Owner / Admin-only Endpoints (strictly 403 for students) ----
        if path == "/opc-api/admin/overview":
            if not self._require_admin():
                return
            force = qs.get("refresh", ["0"])[0] in ("1", "true")
            roster_count, roster_err = feishu_client.sync_roster_from_feishu(force=force)
            analytics = db.get_cost_analytics()
            recent_jobs = db.list_recent_jobs_all(limit=100)
            roster_rows = db.list_roster()

            # Enrich each roster student with live entitlements & spend
            spend_map = {u["nickname"]: u for u in analytics["by_user"]}
            students = []
            for rr in roster_rows:
                nick = rr["nickname"]
                ent = db.compute_entitlements(nick, is_admin=False)
                ov = db.get_override(nick)
                sp = spend_map.get(nick, {})
                students.append({
                    "nickname": nick,
                    "batch_label": rr.get("batch_label", ""),
                    "w01_status": rr.get("w01_status", ""),
                    "w02_status": rr.get("w02_status", ""),
                    "feishu_unlock_raw": rr.get("feishu_unlock_raw", ""),
                    "t2_t3_unlocked": ent["t2_t3_unlocked"],
                    "unlock_reason": ent["unlock_reason"],
                    "unlimited": ent["unlimited"],
                    "tools": ent["tools"],
                    "override": ov,
                    "total_runs": sp.get("runs", 0),
                    "total_cny": sp.get("total_cny", 0.0),
                })

            # Format recent jobs with cost fields (admin only!)
            rate = config.USD_CNY_RATE
            jobs_admin = []
            for j in recent_jobs:
                usd = float(j.get("total_price_usd") or 0.0)
                tk = j["tool_key"]
                el = float(j.get("elapsed_seconds") or 0.0)
                tok = int(j.get("total_tokens") or 0)
                search_cny = config.SEARCH_API_COST_CNY.get(tk, 0.0) if (j["status"] == "succeeded" or el > 5.0 or tok > 0) else 0.0
                total_cny = round(usd * rate + search_cny, 2)
                try:
                    summ = json.loads(j.get("summary_json") or "{}")
                except Exception:
                    summ = {}
                jobs_admin.append({
                    "job_id": j["job_id"],
                    "nickname": j["nickname"],
                    "tool_key": tk,
                    "tool_short_name": config.TOOLS_SPEC.get(tk, {}).get("short_name", tk),
                    "status": j["status"],
                    "light": summ.get("light", ""),
                    "elapsed_seconds": round(el, 1),
                    "total_tokens": tok,
                    "llm_cost_usd": round(usd, 4),
                    "total_cost_cny": total_cny,
                    "feishu_synced": bool(j.get("feishu_synced")),
                    "feishu_sync_error": j.get("feishu_sync_error", ""),
                    "error_message": j.get("error_message", ""),
                    "created_at": j.get("created_at", ""),
                    "permalink": f"{config.PUBLIC_BASE_URL}/r/{j['job_id']}",
                })

            self._send_json(200, {
                "ok": True,
                "roster_count": roster_count,
                "roster_error": roster_err or "",
                "balances": provider_balances.get_all_balances(force=force),
                "analytics": analytics,
                "students": students,
                "recent_jobs": jobs_admin,
                "config_summary": {
                    "dify_api_base": config.DIFY_API_BASE,
                    "mock_mode": config.DIFY_MOCK_MODE,
                    "default_quota": config.DEFAULT_QUOTA_PER_TOOL,
                    "usd_cny_rate": config.USD_CNY_RATE,
                    "search_cost_cny": config.SEARCH_API_COST_CNY,
                    "provider_unit_cost": config.PROVIDER_UNIT_COST,
                    "feishu_configured": feishu_client.is_configured(),
                },
            })
            return

        if path == "/opc-api/admin/balances":
            if not self._require_admin():
                return
            force = qs.get("refresh", ["1"])[0] in ("1", "true")
            self._send_json(200, {"ok": True, "balances": provider_balances.get_all_balances(force=force)})
            return

        if path == "/opc-api/admin/export-costs.csv":
            if not self._require_admin():
                return
            rows = db.list_recent_jobs_all(limit=2000)
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow([
                "运行ID", "船员昵称", "工具", "状态", "运行时间", "耗时(秒)",
                "Token消耗", "LLM费用(USD)", "LLM费用(CNY)", "采数估算(CNY)", "合计费用(CNY)",
                "飞书已同步", "报告链接",
            ])
            rate = config.USD_CNY_RATE
            for j in rows:
                tk = j["tool_key"]
                usd = float(j.get("total_price_usd") or 0.0)
                el = float(j.get("elapsed_seconds") or 0.0)
                tok = int(j.get("total_tokens") or 0)
                llm_cny = round(usd * rate, 2)
                s_cny = config.SEARCH_API_COST_CNY.get(tk, 0.0) if (j["status"] == "succeeded" or el > 5.0 or tok > 0) else 0.0
                writer.writerow([
                    j["job_id"], j["nickname"], config.TOOLS_SPEC.get(tk, {}).get("short_name", tk),
                    j["status"], j["created_at"], round(el, 1), tok, round(usd, 4),
                    llm_cny, s_cny, round(llm_cny + s_cny, 2),
                    "是" if j.get("feishu_synced") else "否",
                    f"{config.PUBLIC_BASE_URL}/r/{j['job_id']}",
                ])
            csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
            self._send_bytes(200, csv_bytes, "text/csv; charset=utf-8", filename=f"opc_tools_costs_{db.bj_now()[:10]}.csv")
            return

        if path == "/opc-api/admin/test-connectivity":
            if not self._require_admin():
                return
            self._send_json(200, {
                "ok": True,
                "dify": dify_runner.test_dify_connectivity(),
                "feishu": feishu_client.test_feishu_connectivity(),
            })
            return

        if self._try_serve_local_static(path):
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        w02_sub = w02_router.match_w02_subpath(path)
        if w02_sub is not None:
            w02_router.handle_post(self, w02_sub)
            return

        if path in ("/opc/api/evidence-pack", "/opc-api/evidence-pack"):
            self._handle_evidence_pack()
            return

        if path in ("/opc/api/team-wall/auth", "/opc-api/team-wall/auth"):
            self._handle_team_wall_auth()
            return

        if path in ("/opc/api/team-wall/logout", "/opc-api/team-wall/logout"):
            self._send_json(
                200,
                {"ok": True},
                extra_headers={
                    "Set-Cookie": self._make_set_cookie("", clear=True, cookie_name=TEAM_WALL_COOKIE_NAME),
                    "X-Robots-Tag": "noindex, nofollow",
                },
            )
            return

        if path in ("/opc/api/team-wall/teams", "/opc-api/team-wall/teams"):
            self._handle_team_wall_create_team()
            return

        if path in ("/opc/api/team-wall/profile", "/opc-api/team-wall/profile"):
            self._handle_team_wall_submit_profile()
            return

        if path == "/opc-api/auth/logout":
            self._send_json(200, {"ok": True}, extra_headers={"Set-Cookie": self._make_set_cookie("", clear=True)})
            return

        body, err = self._read_json_body()
        if err or body is None:
            self._send_json(400, {"ok": False, "error": err or "invalid_body"})
            return

        if path == "/opc-api/auth/login":
            mode = str(body.get("mode") or "student").strip()
            nickname = str(body.get("nickname") or "").strip()

            if mode == "admin":
                secret = str(body.get("admin_secret") or "").strip()
                if not config.ADMIN_SECRET:
                    self._send_json(503, {"ok": False, "error": "服务器尚未配置讲师管理密钥 OPC_ADMIN_SECRET"})
                    return
                if not hmac.compare_digest(secret, config.ADMIN_SECRET):
                    self._send_json(403, {"ok": False, "error": "讲师/老板管理口令不正确"})
                    return
                admin_nick = nickname or "乔不不斯"
                feishu_client.sync_roster_from_feishu(force=False)
                token = sign_session(admin_nick, is_admin=True)
                ent = db.compute_entitlements(admin_nick, is_admin=True)
                self._send_json(
                    200,
                    {"ok": True, "is_admin": True, "entitlements": ent},
                    extra_headers={"Set-Cookie": self._make_set_cookie(token)},
                )
                return

            # Student login: verify access code + Feishu roster whitelist
            if not nickname:
                self._send_json(400, {"ok": False, "error": "请输入你在实战群里的微信名（群昵称）"})
                return
            if not verify_access_code(body.get("access_code")):
                self._send_json(403, {"ok": False, "error": "营期通行口令不正确，请查看实战群公告"})
                return

            feishu_client.sync_roster_from_feishu(force=False)
            member = db.find_roster_member(nickname)
            if not member and db.roster_cache_age() > 20:
                feishu_client.sync_roster_from_feishu(force=True)
                member = db.find_roster_member(nickname)

            if not member:
                self._send_json(
                    403,
                    {
                        "ok": False,
                        "error": f"未在《实战船员跟踪总表》中找到「{nickname}」。请核对是否与群昵称完全一致（不含多余空格），或联系助教把你加入总表。",
                    },
                )
                return

            canonical_nick = member["nickname"]
            token = sign_session(canonical_nick, is_admin=False)
            ent = db.compute_entitlements(canonical_nick, is_admin=False)
            self._send_json(
                200,
                {"ok": True, "is_admin": False, "entitlements": ent},
                extra_headers={"Set-Cookie": self._make_set_cookie(token)},
            )
            return

        if path == "/opc-api/jobs":
            sess = self._get_session()
            if not sess:
                self._send_json(401, {"ok": False, "error": "请先登录后再运行工具"})
                return
            tool_key = str(body.get("tool_key") or "").strip()
            if tool_key not in config.TOOLS_SPEC:
                self._send_json(400, {"ok": False, "error": "无效的工具编号"})
                return
            spec = config.TOOLS_SPEC[tool_key]
            p_field = spec["primary_field"]
            s_field = spec["secondary_field"]
            raw_inputs = body.get("inputs") if isinstance(body.get("inputs"), dict) else body
            p_val = str(raw_inputs.get(p_field["name"]) or "").strip()
            s_val = str(raw_inputs.get(s_field["name"]) or "").strip()

            if not p_val:
                self._send_json(400, {"ok": False, "error": f"请先填写：{p_field['label']}"})
                return
            if len(p_val) > p_field["max_length"]:
                self._send_json(400, {"ok": False, "error": f"主输入内容超出 {p_field['max_length']} 字上限，请精简后再提交"})
                return
            if len(s_val) > s_field["max_length"]:
                s_val = s_val[: s_field["max_length"]]

            # Refresh Feishu roster before gating Tool 2/3 so newly unlocked students work immediately
            if spec["requires_unlock"] and not sess["is_admin"]:
                feishu_client.sync_roster_from_feishu(force=True)

            inputs = {p_field["name"]: p_val, s_field["name"]: s_val}
            job, err_msg = db.create_job_atomic(
                sess["nickname"], tool_key, inputs, is_admin=sess["is_admin"]
            )
            if err_msg or not job:
                self._send_json(403, {"ok": False, "error": err_msg or "无法创建任务"})
                return

            dify_runner.enqueue_job(job["job_id"])
            ent = db.compute_entitlements(sess["nickname"], is_admin=sess["is_admin"])
            self._send_json(200, {
                "ok": True,
                "job": _sanitize_job_public(job, include_report=False),
                "entitlements": ent,
            })
            return

        # Word (.docx) export with browser-rendered Mermaid PNGs
        m_docx = re.fullmatch(r"/opc-api/reports/(r_[a-f0-9]+)/docx", path)
        if m_docx:
            pngs = body.get("mermaid_pngs") if isinstance(body.get("mermaid_pngs"), list) else []
            self._handle_docx_export(m_docx.group(1), mermaid_pngs=[str(x) for x in pngs[:8]])
            return

        # ---- Admin POST endpoints ----
        if path == "/opc-api/admin/override":
            if not self._require_admin():
                return
            nick = str(body.get("nickname") or "").strip()
            if not nick:
                self._send_json(400, {"ok": False, "error": "缺少船员昵称"})
                return
            action = str(body.get("action") or "").strip()
            cur = db.get_override(nick)
            feishu_warn = None

            if action == "unlock_t2_t3":
                ov = db.upsert_override(nick, unlock_t2_t3=1, note="助教确认已交工具1作业，解锁工具2+3")
                feishu_warn = feishu_client.push_unlock_to_master(nick, True)
            elif action == "lock_t2_t3":
                ov = db.upsert_override(nick, unlock_t2_t3=0, note="恢复锁定工具2+3")
                feishu_warn = feishu_client.push_unlock_to_master(nick, False)
            elif action in ("add_tool1", "add_tool2", "add_tool3"):
                field = "extra_" + action.replace("add_", "")
                ov = db.upsert_override(nick, **{field: int(cur.get(field, 0)) + 1})
            elif action == "toggle_unlimited":
                ov = db.upsert_override(nick, unlimited=0 if cur.get("unlimited") else 1)
            else:
                ov = db.upsert_override(
                    nick,
                    unlock_t2_t3=body.get("unlock_t2_t3"),
                    extra_tool1=body.get("extra_tool1"),
                    extra_tool2=body.get("extra_tool2"),
                    extra_tool3=body.get("extra_tool3"),
                    unlimited=body.get("unlimited"),
                    note=body.get("note"),
                )
            self._send_json(200, {
                "ok": True,
                "override": ov,
                "entitlements": db.compute_entitlements(nick, is_admin=False),
                "feishu_warning": feishu_warn or "",
            })
            return

        if path == "/opc-api/admin/llm-budget":
            if not self._require_admin():
                return
            try:
                bal = float(body.get("balance_usd"))
            except (TypeError, ValueError):
                self._send_json(400, {"ok": False, "error": "请输入有效的美元余额数字"})
                return
            note = str(body.get("note") or "").strip()
            card = provider_balances.set_llm_budget(bal, note=note)
            self._send_json(200, {"ok": True, "card": card})
            return

        if path == "/opc-api/admin/sync-roster":
            if not self._require_admin():
                return
            count, sync_err = feishu_client.sync_roster_from_feishu(force=True)
            self._send_json(200, {"ok": not bool(sync_err), "roster_count": count, "error": sync_err or ""})
            return

        m_retry = re.fullmatch(r"/opc-api/admin/retry-feishu/(r_[a-f0-9]+)", path)
        if m_retry:
            if not self._require_admin():
                return
            ok, msg = feishu_client.sync_job_to_feishu(m_retry.group(1))
            self._send_json(200, {"ok": ok, "error": msg})
            return

        self._send_json(404, {"ok": False, "error": "not_found"})

    def _send_evidence_error(
        self,
        status: int,
        error_code: str,
        message: str,
        quota: Optional[Dict[str, Any]] = None,
        stage: int = 1,
    ) -> None:
        limit = max(1, int(config.EVIDENCE_STAGE_LIMIT))
        st = stage if stage in (1, 2, 3) else 1
        q_obj = quota if quota is not None else {
            "stage": st,
            "limit": limit,
            "used": 0,
            "remaining": limit,
            "charged": False,
        }
        if q_obj.get("unlimited"):
            used_val = int(q_obj.get("used") or 0)
            q_out: Dict[str, Any] = {
                "stage": int(q_obj.get("stage", st)),
                "limit": None,
                "used": used_val,
                "remaining": None,
                "charged": False,
                "unlimited": True,
                "display_text": str(q_obj.get("display_text") or ("不限次（白名单，累计已用 %d 次）" % used_val)),
            }
        else:
            raw_lim = q_obj.get("limit")
            raw_rem = q_obj.get("remaining")
            q_out = {
                "stage": int(q_obj.get("stage", st)),
                "limit": int(raw_lim) if raw_lim is not None else limit,
                "used": int(q_obj.get("used") or 0),
                "remaining": int(raw_rem) if raw_rem is not None else limit,
                "charged": False,
            }
        self._send_json(status, {
            "ok": False,
            "error_code": error_code,
            "message": message,
            "quota": q_out,
        })

    @staticmethod
    def _parse_str_list(raw: Any, max_len_each: int = 60) -> Tuple[Optional[List[str]], Optional[str]]:
        if raw is None:
            return [], None
        if isinstance(raw, str):
            parts = re.split(r"[，,、\n\r;；]+", raw)
        elif isinstance(raw, list):
            parts = []
            for x in raw:
                if isinstance(x, (str, int, float)) and not isinstance(x, bool):
                    parts.append(str(x))
                elif x is None:
                    continue
                else:
                    return None, "列表元素必须为文本"
        else:
            return None, "参数必须为字符串数组或逗号分隔文本"
        out: List[str] = []
        seen = set()
        for p in parts:
            s = p.strip()[:max_len_each]
            if not s or s in seen:
                continue
            seen.add(s)
            out.append(s)
        return out, None

    def _handle_evidence_pack(self) -> None:
        stage = 1
        canonical_nick = ""
        try:
            body, err = self._read_json_body()
            if err or body is None:
                self._send_evidence_error(400, "INVALID_PARAMS", "请求格式不正确，请提交 UTF-8 编码的 JSON 对象。", stage=1)
                return

            # Validate stage first so error quota reflects requested stage when valid
            raw_stage = body.get("stage")
            if isinstance(raw_stage, bool):
                self._send_evidence_error(400, "INVALID_PARAMS", "档位 stage 仅支持 1（预期 1–2）、2（预期 3–4）或 3（上限 5+）。", stage=1)
                return
            if isinstance(raw_stage, int) and raw_stage in (1, 2, 3):
                stage = raw_stage
            elif isinstance(raw_stage, str) and raw_stage.strip() in ("1", "2", "3"):
                stage = int(raw_stage.strip())
            else:
                self._send_evidence_error(400, "INVALID_PARAMS", "档位 stage 必填，且仅支持 1（预期 1–2）、2（预期 3–4）或 3（上限 5+）。", stage=1)
                return

            nickname = str(body.get("nickname") or "").strip() if not isinstance(body.get("nickname"), (dict, list, bool)) else ""
            if not nickname:
                self._send_evidence_error(400, "INVALID_PARAMS", "请先填写你在实战群里的微信群昵称。", stage=stage)
                return

            # Auth check: camp access_code (before query validation / Feishu / upstream calls)
            if not verify_access_code(body.get("access_code")):
                self._send_evidence_error(401, "INVALID_AUTH", "营期口令不正确，请核对实战群公告后重试（本次不扣次）。", stage=stage)
                return

            raw_stage1 = body.get("stage1_text")
            if raw_stage1 is not None and not isinstance(raw_stage1, str):
                self._send_evidence_error(400, "INVALID_PARAMS", "stage1_text 必须为文本。", stage=stage)
                return
            raw_topic = body.get("topic")
            if raw_topic is not None and not isinstance(raw_topic, str):
                self._send_evidence_error(400, "INVALID_PARAMS", "topic 必须为文本。", stage=stage)
                return
            stage1_text = (raw_stage1 or "").strip()[:query_splitter.MAX_STAGE1_CHARS]
            if not stage1_text and raw_topic:
                stage1_text = raw_topic.strip()[:query_splitter.MAX_STAGE1_CHARS]

            keywords, kw_err = self._parse_str_list(body.get("keywords"), max_len_each=60)
            if kw_err is not None or keywords is None:
                self._send_evidence_error(400, "INVALID_PARAMS", "关键词 keywords 格式不正确，请填写 1–6 个关键词。", stage=stage)
                return
            if len(keywords) > 6:
                self._send_evidence_error(400, "INVALID_PARAMS", "检索关键词最多支持 6 个，请精简后再试。", stage=stage)
                return
            if not stage1_text and len(keywords) < 1:
                self._send_evidence_error(
                    400,
                    "INVALID_PARAMS",
                    "请粘贴第 1 课《找方向》产出的 3 段话完整版，或在高级区手动填写 1–6 个检索关键词。",
                    stage=stage,
                )
                return

            competitors, comp_err = self._parse_str_list(body.get("competitors"), max_len_each=60)
            if comp_err is not None or competitors is None:
                self._send_evidence_error(400, "INVALID_PARAMS", "指定竞品 competitors 格式不正确。", stage=stage)
                return
            competitors = competitors[:5]

            raw_region = body.get("region")
            raw_focus = body.get("focus")
            if raw_region is not None and not isinstance(raw_region, str):
                self._send_evidence_error(400, "INVALID_PARAMS", "地域 region 必须为文本。", stage=stage)
                return
            if raw_focus is not None and not isinstance(raw_focus, str):
                self._send_evidence_error(400, "INVALID_PARAMS", "补充聚焦 focus 必须为文本。", stage=stage)
                return
            region = (raw_region or "").strip()[:60]
            focus = (raw_focus or "").strip()[:300]

            # Auth check: 68-person Feishu roster whitelist
            feishu_client.sync_roster_from_feishu(force=False)
            member = db.find_roster_member(nickname)
            if not member and db.roster_cache_age() > 20:
                feishu_client.sync_roster_from_feishu(force=True)
                member = db.find_roster_member(nickname)
            if not member:
                self._send_evidence_error(
                    401,
                    "INVALID_AUTH",
                    "未在《实战船员跟踪总表》中找到你的微信群昵称，请核对是否与群昵称完全一致（不含多余空格），或联系助教确认名单。",
                    stage=stage,
                )
                return

            canonical_nick = member["nickname"]

            # Pre-flight per-stage quota check (whitelisted instructor/test accounts bypass cap)
            cur_quota = db.get_evidence_quota(canonical_nick, stage)
            if (not cur_quota.get("unlimited")) and cur_quota["remaining"] <= 0:
                self._send_evidence_error(
                    429,
                    "QUOTA_EXCEEDED",
                    "你在第 %d 档的 %d 次调研证据包额度已用完，本次未扣次。如需补充调研可联系助教，或改用网页 AI 自带联网搜索。"
                    % (stage, cur_quota["limit"]),
                    quota=cur_quota,
                    stage=stage,
                )
                return

            # Resolve search keywords & deterministic Wave 2 plan: auto_split, hybrid, or manual
            track_entity = ""
            archetype = "general_vertical"
            wave2_queries: Dict[str, Any] = {}

            if stage1_text and not keywords:
                query_source = "auto_split"
                split_res = query_splitter.split_stage1_text(stage1_text, stage=stage)
                keywords = (split_res.get("keywords") or [])[:6]
                if not keywords:
                    self._send_evidence_error(
                        400,
                        "INVALID_PARAMS",
                        "未能从这段内容中提取出具体业务检索词，请补充你的主选业务方向，或展开下方高级区手动填写 1–6 个关键词（本次未扣次）。",
                        quota=cur_quota,
                        stage=stage,
                    )
                    return
                if not competitors:
                    competitors = (split_res.get("competitors") or [])[:5]
                if not region:
                    region = str(split_res.get("region") or "").strip()[:60]
                if not focus:
                    focus = str(split_res.get("focus") or "").strip()[:300]
                track_entity = str(split_res.get("track_entity") or "").strip()
                archetype = str(split_res.get("archetype") or "general_vertical").strip()
                wave2_queries = split_res.get("wave2_queries") or query_splitter.build_wave2_queries(
                    stage=stage,
                    track_entity=track_entity,
                    secondary_entity=str(split_res.get("secondary_entity") or ""),
                    keywords=keywords,
                    audience=str(split_res.get("audience") or ""),
                    offer=str(split_res.get("offer") or ""),
                    archetype=archetype,
                    is_low_ticket_2c=bool(split_res.get("is_low_ticket_2c")),
                )
            elif stage1_text and keywords:
                query_source = "hybrid"
                split_res = query_splitter.split_stage1_text(stage1_text, stage=stage)
                if not competitors:
                    competitors = (split_res.get("competitors") or [])[:5]
                if not region:
                    region = str(split_res.get("region") or "").strip()[:60]
                if not focus:
                    focus = str(split_res.get("focus") or "").strip()[:300]
                track_entity = str(split_res.get("track_entity") or "").strip()
                archetype = str(split_res.get("archetype") or "general_vertical").strip()
                wave2_queries = query_splitter.build_wave2_queries(
                    stage=stage,
                    track_entity=track_entity,
                    secondary_entity=str(split_res.get("secondary_entity") or ""),
                    keywords=keywords,
                    audience=str(split_res.get("audience") or ""),
                    offer=str(split_res.get("offer") or ""),
                    archetype=archetype,
                    is_low_ticket_2c=bool(split_res.get("is_low_ticket_2c")),
                )
            else:
                query_source = "manual"
                manual_meta = query_splitter.analyze_manual_keywords(
                    stage=stage,
                    keywords=keywords,
                    focus=focus,
                    competitors=competitors,
                )
                track_entity = str(manual_meta.get("track_entity") or "").strip()
                archetype = str(manual_meta.get("archetype") or "general_vertical").strip()
                wave2_queries = manual_meta["wave2_queries"]

            # Run multi-channel collection with graceful single-channel degradation
            request_id = evidence_collector.generate_request_id()
            collected = evidence_collector.collect_evidence_pack(
                stage=stage,
                keywords=keywords,
                competitors=competitors,
                region=region,
                focus=focus,
                query_source=query_source,
                track_entity=track_entity,
            )
            stats = collected["stats"]
            items = collected["items"]
            evidence_md = collected["evidence_md"]
            elapsed = float(collected.get("elapsed_seconds") or 0.0)
            queries_used = collected.get("queries_used")
            if not isinstance(queries_used, dict):
                queries_used = evidence_collector.build_queries_used(
                    stage=stage,
                    keywords=keywords,
                    competitors=competitors,
                    region=region,
                    focus=focus,
                    track_entity=track_entity,
                )

            extracted_query = {
                "source": query_source,
                "keywords": keywords,
                "competitors": competitors,
                "region": region,
                "focus": focus,
                "queries_used": queries_used,
                "track_entity": track_entity,
                "archetype": archetype,
            }

            if int(stats.get("total_kept") or 0) < 1:
                _, fail_quota = db.record_evidence_run_atomic(
                    request_id=request_id,
                    nickname=canonical_nick,
                    stage=stage,
                    status="failed",
                    charge=False,
                    keywords=keywords,
                    competitors=competitors,
                    region=region,
                    focus=focus,
                    stats=stats,
                    error_code="UPSTREAM_FAILED",
                    elapsed_seconds=elapsed,
                )
                self._send_evidence_error(
                    502,
                    "UPSTREAM_FAILED",
                    "当前外部检索通道暂时没有返回有效证据，本次不扣除额度，请更换更通用的关键词或稍后重试。",
                    quota=fail_quota,
                    stage=stage,
                )
                return

            allowed, charged_quota = db.record_evidence_run_atomic(
                request_id=request_id,
                nickname=canonical_nick,
                stage=stage,
                status="succeeded",
                charge=True,
                keywords=keywords,
                competitors=competitors,
                region=region,
                focus=focus,
                stats=stats,
                error_code="",
                elapsed_seconds=elapsed,
            )
            if not allowed:
                self._send_evidence_error(
                    429,
                    "QUOTA_EXCEEDED",
                    "你在第 %d 档的 %d 次调研证据包额度已用完，本次未扣次。" % (stage, charged_quota["limit"]),
                    quota=charged_quota,
                    stage=stage,
                )
                return

            self._send_json(200, {
                "ok": True,
                "request_id": request_id,
                "stage": stage,
                "evidence_md": evidence_md,
                "items": items,
                "stats": stats,
                "quota": charged_quota,
                "extracted_query": extracted_query,
                "wave2_queries": wave2_queries,
            })
        except Exception as exc:
            # Never expose secrets, balances, internal paths, or stack traces to clients
            print("[%s] [evidence-pack] internal_error=%s" % (db.bj_now(), type(exc).__name__), flush=True)
            safe_quota = db.get_evidence_quota(canonical_nick, stage) if canonical_nick else None
            self._send_evidence_error(
                500,
                "INTERNAL_ERROR",
                "服务器处理本次调研请求时出现临时异常，本次不扣除额度，请稍后重试。",
                quota=safe_quota,
                stage=stage,
            )

    def _handle_team_wall_auth(self) -> None:
        hdrs = {"X-Robots-Tag": "noindex, nofollow"}
        body, err = self._read_json_body()
        if err or body is None:
            self._send_json(400, {"ok": False, "error_code": "INVALID_BODY", "error": "请求格式不正确"}, extra_headers=hdrs)
            return
        if not verify_access_code(body.get("access_code")):
            self._send_json(
                401,
                {"ok": False, "error_code": "UNAUTHORIZED", "error": "营期口令不正确，请核对实战群公告后重试"},
                extra_headers=hdrs,
            )
            return
        tok = sign_team_wall_session()
        hdrs["Set-Cookie"] = self._make_set_cookie(tok, cookie_name=TEAM_WALL_COOKIE_NAME)
        self._send_json(200, {"ok": True, "authenticated": True}, extra_headers=hdrs)

    def _handle_team_wall_get_data(self, qs: Dict[str, List[str]]) -> None:
        hdrs = {"X-Robots-Tag": "noindex, nofollow"}
        if not self._verify_team_wall_auth():
            self._send_json(
                401,
                {"ok": False, "error_code": "UNAUTHORIZED", "error": "请先输入正确的营期口令"},
                extra_headers=hdrs,
            )
            return
        force = qs.get("refresh", ["0"])[0] in ("1", "true", "TRUE")
        try:
            data = team_wall.get_team_wall_data(force_refresh=force)
            self._send_json(200, {"ok": True, **data}, extra_headers=hdrs)
        except Exception as exc:
            print("[%s] [team-wall/data] error=%s" % (db.bj_now(), type(exc).__name__), flush=True)
            self._send_json(
                502,
                {"ok": False, "error_code": "SYNC_FAILED", "error": "飞书实时同步暂时失败，请稍后点「刷新同步」重试"},
                extra_headers=hdrs,
            )

    def _handle_team_wall_create_team(self) -> None:
        hdrs = {"X-Robots-Tag": "noindex, nofollow"}
        body, err = self._read_json_body()
        if err or body is None:
            self._send_json(400, {"ok": False, "error_code": "INVALID_BODY", "error": "请求格式不正确"}, extra_headers=hdrs)
            return
        if not self._verify_team_wall_auth(body):
            self._send_json(
                401,
                {"ok": False, "error_code": "UNAUTHORIZED", "error": "营期口令未验证或已失效，请重新输入口令"},
                extra_headers=hdrs,
            )
            return
        try:
            result = team_wall.create_team(body)
            self._send_json(200, {"ok": True, **result}, extra_headers=hdrs)
        except team_wall.TeamWallValidationError as exc:
            self._send_json(400, {"ok": False, "error_code": "VALIDATION_ERROR", "error": str(exc)}, extra_headers=hdrs)
        except Exception as exc:
            print("[%s] [team-wall/teams] error=%s" % (db.bj_now(), type(exc).__name__), flush=True)
            self._send_json(
                502,
                {"ok": False, "error_code": "WRITE_FAILED", "error": "写入飞书招募表失败，请稍后重试"},
                extra_headers=hdrs,
            )

    def _handle_team_wall_submit_profile(self) -> None:
        hdrs = {"X-Robots-Tag": "noindex, nofollow"}
        body, err = self._read_json_body()
        if err or body is None:
            self._send_json(400, {"ok": False, "error_code": "INVALID_BODY", "error": "请求格式不正确"}, extra_headers=hdrs)
            return
        if not self._verify_team_wall_auth(body):
            self._send_json(
                401,
                {"ok": False, "error_code": "UNAUTHORIZED", "error": "营期口令未验证或已失效，请重新输入口令"},
                extra_headers=hdrs,
            )
            return
        try:
            result = team_wall.submit_profile(body)
            self._send_json(200, {"ok": True, **result}, extra_headers=hdrs)
        except team_wall.TeamWallValidationError as exc:
            self._send_json(400, {"ok": False, "error_code": "VALIDATION_ERROR", "error": str(exc)}, extra_headers=hdrs)
        except Exception as exc:
            print("[%s] [team-wall/profile] error=%s" % (db.bj_now(), type(exc).__name__), flush=True)
            self._send_json(
                502,
                {"ok": False, "error_code": "WRITE_FAILED", "error": "写入飞书简介补充表失败，请稍后重试"},
                extra_headers=hdrs,
            )

    def _handle_docx_export(self, job_id: str, mermaid_pngs: list) -> None:
        job = db.get_job(job_id)
        if not job or not job.get("report_md"):
            self._send_json(404, {"ok": False, "error": "报告尚未生成或不存在"})
            return
        spec = config.TOOLS_SPEC.get(job["tool_key"], {})
        title = f"{spec.get('title', job['tool_key'])} · {job['nickname']}"
        meta_rows = [
            ("船员昵称", job["nickname"]),
            ("运行工具", spec.get("short_name", job["tool_key"])),
            ("生成时间", job.get("finished_at") or job.get("created_at")),
            ("永久回看链接", f"{config.PUBLIC_BASE_URL}/r/{job['job_id']}"),
        ]
        cleaned_md = report_parser.clean_report_markdown(job["report_md"])
        docx_bytes = docx_builder.markdown_to_docx(
            cleaned_md, title=title, meta_rows=meta_rows, mermaid_pngs=mermaid_pngs
        )
        fname = f"{job['nickname']}_{spec.get('short_name', job['tool_key'])}_{job['job_id']}.docx"
        self._send_bytes(
            200,
            docx_bytes,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=fname,
        )


def main() -> None:
    db.init_db()
    recovered = db.recover_interrupted_jobs()
    if recovered:
        print(f"[startup] recovered {recovered} interrupted jobs (marked failed, quota refunded)", flush=True)
    srv = ThreadingHTTPServer((config.HOST, config.PORT), OpcToolsHandler)

    def _bg_roster_sync() -> None:
        count, err = feishu_client.sync_roster_from_feishu(force=True)
        print(f"[startup] roster synced={count}, err={err or 'none'}, mock={config.DIFY_MOCK_MODE}", flush=True)
        try:
            w02_names = w02_service.list_names()
            print(f"[startup] w02 names warmed={len(w02_names)}", flush=True)
        except Exception as w02_err:
            print(f"[startup] w02 names warm skipped={type(w02_err).__name__}", flush=True)

    threading.Thread(target=_bg_roster_sync, daemon=True).start()
    print(f"[startup] Qiaoboose OPC Tools listening on http://{config.HOST}:{config.PORT}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

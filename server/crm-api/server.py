#!/usr/bin/env python3
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import collections
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from socketserver import ThreadingMixIn
from urllib.parse import unquote, urlparse


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


DATA_DIR = Path(os.environ.get("CRM_DATA_DIR", "/var/lib/qiaoboose-crm"))
DATA_FILE = DATA_DIR / "customers.json"
TODO_FILE = DATA_DIR / "todo.json"
BACKUP_DIR = DATA_DIR / "backups"
DISCOVERY_LOG = Path(os.environ.get("DISCOVERY_LOG_PATH", "/var/log/nginx/qiaoboose-discovery.log"))
EVENTS_LOG = Path(os.environ.get("EVENTS_LOG_PATH", "/var/log/nginx/qiaoboose-events.log"))
TOKEN = os.environ.get("CRM_API_TOKEN", "")
WECHAT_INTENT_EVENTS = {"open_wechat_modal", "copy_wechat_id", "diag_copy_wechat_id", "diag_copy_wechat_remark"}


ISO_TS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?(Z|[+-]\d{2}:?\d{2})?$"
)


def parse_iso_ts(raw):
    if not raw or not isinstance(raw, str):
        return None
    m = ISO_TS_RE.match(raw.strip())
    if not m:
        return None
    year, month, day, hour, minute, second = [int(x) for x in m.groups()[:6]]
    tz_raw = m.group(7)
    tz = timezone.utc
    if tz_raw and tz_raw != "Z":
        sign = 1 if tz_raw[0] == "+" else -1
        clean = tz_raw[1:].replace(":", "")
        tz = timezone(timedelta(minutes=sign * (int(clean[:2]) * 60 + int(clean[2:4]))))
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=tz)
    except ValueError:
        return None


def safe_exists(path):
    try:
        return path.exists()
    except OSError:
        return False


def read_seo_metrics():
    now = datetime.now(timezone.utc)
    cut7 = now - timedelta(days=7)
    cut30 = now - timedelta(days=30)
    cut14 = now - timedelta(days=14)

    def make_bucket():
        return {
            "pageViews": 0,
            "sources": collections.Counter(),
            "topPages": collections.Counter(),
            "crawlers": collections.Counter(),
            "events": collections.Counter(),
            "wechatIntents": 0,
            "wechatIntentBySource": collections.Counter(),
            "wechatIntentByLanding": collections.Counter(),
            "diagStartsBySource": collections.Counter(),
        }

    buckets = {"last7d": make_bucket(), "last30d": make_bucket(), "all": make_bucket()}
    daily = {}
    warnings = []

    def target_buckets(ts):
        out = [buckets["all"]]
        if ts is not None:
            if ts >= cut30:
                out.append(buckets["last30d"])
            if ts >= cut7:
                out.append(buckets["last7d"])
        return out

    def day_slot(ts):
        if ts is None or ts < cut14:
            return None
        key = ts.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
        if key not in daily:
            daily[key] = {"pageViews": 0, "wechatIntents": 0, "diagStarts": 0, "crawlerHits": 0}
        return daily[key]

    disc_exists = safe_exists(DISCOVERY_LOG)
    if disc_exists:
        try:
            with DISCOVERY_LOG.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    bot = str(rec.get("bot") or "browser-or-other")
                    if bot == "verification":
                        continue
                    ts = parse_iso_ts(rec.get("time"))
                    slot = day_slot(ts)
                    if bot != "browser-or-other":
                        for b in target_buckets(ts):
                            b["crawlers"][bot] += 1
                        if slot is not None:
                            slot["crawlerHits"] += 1
                        continue
                    if str(rec.get("status", "")) != "200":
                        continue
                    path = str(rec.get("path") or "/")
                    if path.endswith("/index.html"):
                        path = path[:-10] or "/"
                    if not (path.endswith("/") or path.endswith(".html")):
                        continue
                    src = str(rec.get("source") or "direct-or-other")
                    for b in target_buckets(ts):
                        b["pageViews"] += 1
                        b["sources"][src] += 1
                        b["topPages"][path] += 1
                    if slot is not None:
                        slot["pageViews"] += 1
        except Exception as exc:
            warnings.append(f"discovery_log:{type(exc).__name__}:{exc}")

    events_exists = safe_exists(EVENTS_LOG)
    if events_exists:
        try:
            with EVENTS_LOG.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        rec = json.loads(line)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    bot = str(rec.get("bot") or "browser-or-other")
                    if bot != "browser-or-other":
                        continue
                    ev = unquote(str(rec.get("event") or "").strip())
                    if not ev or ev == "verify_ping":
                        continue
                    src = unquote(str(rec.get("source") or "direct").strip()) or "direct"
                    land = unquote(str(rec.get("landing") or "/").strip()) or "/"
                    ts = parse_iso_ts(rec.get("time"))
                    slot = day_slot(ts)
                    for b in target_buckets(ts):
                        b["events"][ev] += 1
                        if ev in WECHAT_INTENT_EVENTS:
                            b["wechatIntents"] += 1
                            b["wechatIntentBySource"][src] += 1
                            b["wechatIntentByLanding"][land] += 1
                        elif ev == "diag_start":
                            b["diagStartsBySource"][src] += 1
                    if slot is not None:
                        if ev in WECHAT_INTENT_EVENTS:
                            slot["wechatIntents"] += 1
                        elif ev == "diag_start":
                            slot["diagStarts"] += 1
        except Exception as exc:
            warnings.append(f"events_log:{type(exc).__name__}:{exc}")

    def serialize(b):
        return {
            "pageViews": b["pageViews"],
            "wechatIntents": b["wechatIntents"],
            "sources": dict(b["sources"].most_common(25)),
            "topPages": dict(b["topPages"].most_common(25)),
            "crawlers": dict(b["crawlers"].most_common(20)),
            "events": dict(b["events"].most_common(20)),
            "wechatIntentBySource": dict(b["wechatIntentBySource"].most_common(20)),
            "wechatIntentByLanding": dict(b["wechatIntentByLanding"].most_common(20)),
            "diagStartsBySource": dict(b["diagStartsBySource"].most_common(20)),
        }

    return {
        "ok": True,
        "generatedAt": utc_now(),
        "logsPresent": {
            "discovery": disc_exists,
            "events": events_exists,
        },
        "warnings": warnings,
        "last7d": serialize(buckets["last7d"]),
        "last30d": serialize(buckets["last30d"]),
        "all": serialize(buckets["all"]),
        "daily14d": {k: daily[k] for k in sorted(daily.keys())},
    }


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def read_payload():
    if not DATA_FILE.exists():
        return {"customers": [], "updatedAt": None}
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"customers": [], "updatedAt": None}
    if isinstance(data, list):
        return {"customers": data, "updatedAt": None}
    if isinstance(data, dict):
        customers = data.get("customers")
        return {
            "customers": customers if isinstance(customers, list) else [],
            "updatedAt": data.get("updatedAt"),
        }
    return {"customers": [], "updatedAt": None}


def read_todo_payload():
    if not TODO_FILE.exists():
        return {"tasks": [], "updatedAt": None, "version": 1}
    try:
        data = json.loads(TODO_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"tasks": [], "updatedAt": None, "version": 1}
    if isinstance(data, dict):
        tasks = data.get("tasks")
        return {
            "version": data.get("version") or 1,
            "tasks": tasks if isinstance(tasks, list) else [],
            "updatedAt": data.get("updatedAt"),
        }
    return {"tasks": [], "updatedAt": None, "version": 1}


def write_payload(customers):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if DATA_FILE.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(DATA_FILE, BACKUP_DIR / f"customers-{stamp}.json")

    payload = {"customers": customers, "updatedAt": utc_now()}
    fd, tmp_name = tempfile.mkstemp(prefix="customers-", suffix=".json", dir=str(DATA_DIR))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_name, DATA_FILE)

    backups = sorted(BACKUP_DIR.glob("customers-*.json"))
    for old in backups[:-30]:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return payload


def write_todo_payload(todo):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if TODO_FILE.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(TODO_FILE, BACKUP_DIR / f"todo-{stamp}.json")

    payload = {
        "version": todo.get("version") or 1,
        "tasks": todo["tasks"],
        "updatedAt": utc_now(),
    }
    fd, tmp_name = tempfile.mkstemp(prefix="todo-", suffix=".json", dir=str(DATA_DIR))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_name, TODO_FILE)

    backups = sorted(BACKUP_DIR.glob("todo-*.json"))
    for old in backups[:-30]:
        try:
            old.unlink()
        except FileNotFoundError:
            pass
    return payload


class Handler(BaseHTTPRequestHandler):
    server_version = "QiaobooseCRM/1.0"

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "https://qiaoboose.com")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            return self.json_response({"ok": True, "time": utc_now()})
        if path == "/todo":
            if not self.authorized():
                return self.error_response(401, "unauthorized")
            return self.json_response(read_todo_payload())
        if path == "/seo-metrics":
            if not self.authorized():
                return self.error_response(401, "unauthorized")
            try:
                return self.json_response(read_seo_metrics())
            except Exception as exc:
                return self.error_response(500, f"{type(exc).__name__}: {exc}")
        if path != "/customers":
            return self.error_response(404, "not found")
        if not self.authorized():
            return self.error_response(401, "unauthorized")
        return self.json_response(read_payload())

    def do_PUT(self):
        path = urlparse(self.path).path
        if not self.authorized():
            return self.error_response(401, "unauthorized")
        if path == "/todo":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                body = json.loads(raw.decode("utf-8"))
                tasks = body.get("tasks")
                if not isinstance(tasks, list):
                    raise ValueError("tasks must be a list")
                payload = write_todo_payload(body)
            except Exception as exc:
                return self.error_response(400, str(exc))
            return self.json_response({"ok": True, "count": len(payload["tasks"]), "updatedAt": payload["updatedAt"]})
        if path != "/customers":
            return self.error_response(404, "not found")
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            body = json.loads(raw.decode("utf-8"))
            customers = body.get("customers")
            if not isinstance(customers, list):
                raise ValueError("customers must be a list")
            payload = write_payload(customers)
        except Exception as exc:
            return self.error_response(400, str(exc))
        return self.json_response({"ok": True, "count": len(payload["customers"]), "updatedAt": payload["updatedAt"]})

    def authorized(self):
        if not TOKEN:
            return False
        auth = self.headers.get("Authorization", "")
        return auth == f"Bearer {TOKEN}"

    def json_response(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error_response(self, status, message):
        return self.json_response({"ok": False, "error": message}, status)

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


def main():
    host = os.environ.get("CRM_API_HOST", "127.0.0.1")
    port = int(os.environ.get("CRM_API_PORT", "8790"))
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()

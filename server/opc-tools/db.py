#!/usr/bin/env python3
"""SQLite WAL storage for roster cache, quota/unlock overrides, and async jobs."""

import json
import re
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config

_DB_LOCK = threading.RLock()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def bj_now() -> str:
    # UTC+8 display string
    ts = time.time() + 8 * 3600
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _db_path() -> Path:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return config.DATA_DIR / "opc_tools.db"


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path()), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS roster_cache (
                    nickname TEXT PRIMARY KEY,
                    record_id TEXT NOT NULL DEFAULT '',
                    batch_label TEXT NOT NULL DEFAULT '',
                    w01_status TEXT NOT NULL DEFAULT '',
                    w02_status TEXT NOT NULL DEFAULT '',
                    feishu_unlock_raw TEXT NOT NULL DEFAULT '',
                    feishu_extra_raw TEXT NOT NULL DEFAULT '',
                    synced_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS user_overrides (
                    nickname TEXT PRIMARY KEY,
                    unlock_t2_t3 INTEGER NOT NULL DEFAULT 0,
                    extra_tool1 INTEGER NOT NULL DEFAULT 0,
                    extra_tool2 INTEGER NOT NULL DEFAULT 0,
                    extra_tool3 INTEGER NOT NULL DEFAULT 0,
                    unlimited INTEGER NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    feishu_record_id TEXT NOT NULL DEFAULT '',
                    tool_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    inputs_json TEXT NOT NULL DEFAULT '{}',
                    progress_stage TEXT NOT NULL DEFAULT '任务已提交，等待排队…',
                    progress_pct INTEGER NOT NULL DEFAULT 3,
                    nodes_json TEXT NOT NULL DEFAULT '[]',
                    report_md TEXT NOT NULL DEFAULT '',
                    handoff_pack TEXT NOT NULL DEFAULT '',
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    dify_run_id TEXT NOT NULL DEFAULT '',
                    elapsed_seconds REAL NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    total_price_usd REAL NOT NULL DEFAULT 0,
                    provider_usage_json TEXT NOT NULL DEFAULT '{}',
                    error_message TEXT NOT NULL DEFAULT '',
                    feishu_synced INTEGER NOT NULL DEFAULT 0,
                    feishu_sync_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_nickname_tool ON jobs(nickname, tool_key);
                CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);

                CREATE TABLE IF NOT EXISTS kv_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS evidence_runs (
                    request_id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    stage INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    charged INTEGER NOT NULL DEFAULT 0,
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    competitors_json TEXT NOT NULL DEFAULT '[]',
                    region TEXT NOT NULL DEFAULT '',
                    focus TEXT NOT NULL DEFAULT '',
                    total_raw INTEGER NOT NULL DEFAULT 0,
                    total_kept INTEGER NOT NULL DEFAULT 0,
                    deduped INTEGER NOT NULL DEFAULT 0,
                    ad_filtered INTEGER NOT NULL DEFAULT 0,
                    channels_ok_json TEXT NOT NULL DEFAULT '[]',
                    channels_failed_json TEXT NOT NULL DEFAULT '[]',
                    error_code TEXT NOT NULL DEFAULT '',
                    elapsed_seconds REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_evidence_runs_nick_stage ON evidence_runs(nickname, stage, charged);
                CREATE INDEX IF NOT EXISTS idx_evidence_runs_created ON evidence_runs(created_at DESC);
                """
            )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
        finally:
            conn.close()


def get_meta(key: str, default: str = "") -> str:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT v FROM kv_meta WHERE k=?", (key,)).fetchone()
            return str(row["v"]) if row else default
        finally:
            conn.close()


def set_meta(key: str, value: str) -> None:
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO kv_meta(k, v) VALUES(?, ?)",
                (key, str(value)),
            )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
        finally:
            conn.close()


def replace_roster_cache(items: List[Dict[str, str]]) -> int:
    now_ts = int(time.time())
    with _DB_LOCK:
        conn = get_conn()
        try:
            if items:
                conn.execute("DELETE FROM roster_cache")
                conn.executemany(
                    """
                    INSERT INTO roster_cache(
                        nickname, record_id, batch_label, w01_status, w02_status,
                        feishu_unlock_raw, feishu_extra_raw, synced_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            item["nickname"],
                            item.get("record_id", ""),
                            item.get("batch_label", ""),
                            item.get("w01_status", ""),
                            item.get("w02_status", ""),
                            item.get("feishu_unlock_raw", ""),
                            item.get("feishu_extra_raw", ""),
                            now_ts,
                        )
                        for item in items
                    ],
                )
                conn.execute(
                    "INSERT OR REPLACE INTO kv_meta(k, v) VALUES('roster_synced_at', ?)",
                    (str(now_ts),),
                )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
            return len(items)
        finally:
            conn.close()


def roster_cache_age() -> int:
    raw = get_meta("roster_synced_at", "0")
    try:
        ts = int(raw)
    except ValueError:
        return 10**9
    if ts <= 0:
        return 10**9
    return max(0, int(time.time()) - ts)


def list_roster() -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM roster_cache ORDER BY nickname COLLATE NOCASE ASC"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def find_roster_member(nickname_input: str) -> Optional[Dict[str, Any]]:
    q = (nickname_input or "").strip()
    if not q:
        return None
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM roster_cache WHERE nickname = ?", (q,)
            ).fetchone()
            if row:
                return dict(row)
            row = conn.execute(
                "SELECT * FROM roster_cache WHERE lower(trim(nickname)) = lower(?)",
                (q,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def get_override(nickname: str) -> Dict[str, Any]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT * FROM user_overrides WHERE nickname = ?", (nickname,)
            ).fetchone()
            if row:
                return dict(row)
            return {
                "nickname": nickname,
                "unlock_t2_t3": 0,
                "extra_tool1": 0,
                "extra_tool2": 0,
                "extra_tool3": 0,
                "unlimited": 0,
                "note": "",
                "updated_at": "",
            }
        finally:
            conn.close()


def upsert_override(
    nickname: str,
    unlock_t2_t3: Optional[int] = None,
    extra_tool1: Optional[int] = None,
    extra_tool2: Optional[int] = None,
    extra_tool3: Optional[int] = None,
    unlimited: Optional[int] = None,
    note: Optional[str] = None,
) -> Dict[str, Any]:
    with _DB_LOCK:
        cur = get_override(nickname)
        if unlock_t2_t3 is not None:
            cur["unlock_t2_t3"] = 1 if unlock_t2_t3 else 0
        if extra_tool1 is not None:
            cur["extra_tool1"] = max(0, int(extra_tool1))
        if extra_tool2 is not None:
            cur["extra_tool2"] = max(0, int(extra_tool2))
        if extra_tool3 is not None:
            cur["extra_tool3"] = max(0, int(extra_tool3))
        if unlimited is not None:
            cur["unlimited"] = 1 if unlimited else 0
        if note is not None:
            cur["note"] = str(note)[:300]
        cur["updated_at"] = bj_now()

        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT OR REPLACE INTO user_overrides(
                    nickname, unlock_t2_t3, extra_tool1, extra_tool2, extra_tool3,
                    unlimited, note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    nickname,
                    cur["unlock_t2_t3"],
                    cur["extra_tool1"],
                    cur["extra_tool2"],
                    cur["extra_tool3"],
                    cur["unlimited"],
                    cur["note"],
                    cur["updated_at"],
                ),
            )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
            return cur
        finally:
            conn.close()


def parse_feishu_extra_quota(raw: str) -> Dict[str, int]:
    """
    Parse optional `W02-额外加次` cell in Feishu Bitable.
    Supports:
      - "1" or "+1" -> adds 1 to all three tools
      - "工具1+1, 工具2+2" / "tool1:1 tool2:2" -> per-tool bonus
    """
    res = {"tool1": 0, "tool2": 0, "tool3": 0}
    txt = (raw or "").strip()
    if not txt:
        return res
    if re.fullmatch(r"\+?\d+", txt):
        n = min(50, max(0, int(txt.lstrip("+"))))
        return {"tool1": n, "tool2": n, "tool3": n}
    for key, pat in [
        ("tool1", r"(?:工具\s*1|tool\s*1|t1)\s*[:：+=]?\s*(\d+)"),
        ("tool2", r"(?:工具\s*2|tool\s*2|t2)\s*[:：+=]?\s*(\d+)"),
        ("tool3", r"(?:工具\s*3|tool\s*3|t3)\s*[:：+=]?\s*(\d+)"),
    ]:
        m = re.search(pat, txt, re.IGNORECASE)
        if m:
            res[key] = min(50, max(0, int(m.group(1))))
    return res


def is_feishu_unlocked(roster_row: Optional[Dict[str, Any]]) -> Tuple[bool, str]:
    """Determine if Tool 2 & 3 are unlocked from Feishu Master Table columns."""
    if not roster_row:
        return False, ""
    unlock_col = (roster_row.get("feishu_unlock_raw") or "").strip()
    if unlock_col:
        low = unlock_col.lower()
        if any(k in low for k in ("解锁", "已交", "通过", "放行", "tool2", "工具2", "vip", "无限", "unlock", "yes", "true")):
            return True, f"总表解锁列：{unlock_col}"
    w02 = (roster_row.get("w02_status") or "").strip()
    # Lookup option IDs and unknown states must never grant access.
    if w02 in ("达标(已发证)", "标杆(已发VIP券)", "已交工具1"):
        return True, f"总表 W02 状态：{w02}"
    return False, ""


def compute_entitlements(nickname: str, is_admin: bool = False) -> Dict[str, Any]:
    """Compute exact per-tool quota & unlock status for a user."""
    roster_row = find_roster_member(nickname)
    ov = get_override(nickname)
    unlimited = bool(is_admin or (nickname in config.ADMIN_NICKNAMES) or ov.get("unlimited"))
    if roster_row and any(k in (roster_row.get("feishu_unlock_raw") or "").lower() for k in ("vip无限", "无限次")):
        unlimited = True

    fs_unlocked, fs_reason = is_feishu_unlocked(roster_row)
    t2_t3_unlocked = bool(unlimited or ov.get("unlock_t2_t3") or fs_unlocked)
    unlock_reason = (
        "讲师/助教权限"
        if unlimited
        else ("助教后台已解锁" if ov.get("unlock_t2_t3") else (fs_reason or "需先提交工具 1 作业并由助教解锁"))
    )

    fs_extra = parse_feishu_extra_quota(roster_row.get("feishu_extra_raw", "") if roster_row else "")

    with _DB_LOCK:
        conn = get_conn()
        try:
            usage: Dict[str, int] = {"tool1": 0, "tool2": 0, "tool3": 0}
            active: Dict[str, int] = {"tool1": 0, "tool2": 0, "tool3": 0}
            rows = conn.execute(
                """
                SELECT tool_key, status, COUNT(*) AS cnt
                FROM jobs
                WHERE nickname = ? AND status IN ('queued', 'running', 'succeeded')
                GROUP BY tool_key, status
                """,
                (nickname,),
            ).fetchall()
            for r in rows:
                tk = r["tool_key"]
                if tk in usage:
                    usage[tk] += int(r["cnt"])
                    if r["status"] in ("queued", "running"):
                        active[tk] += int(r["cnt"])
        finally:
            conn.close()

    tools_state: Dict[str, Dict[str, Any]] = {}
    for tk in ("tool1", "tool2", "tool3"):
        extra = int(ov.get(f"extra_{tk}", 0)) + int(fs_extra.get(tk, 0))
        limit = 999 if unlimited else (config.DEFAULT_QUOTA_PER_TOOL + extra)
        used = usage[tk]
        remaining = 999 if unlimited else max(0, limit - used)
        unlocked = True if tk == "tool1" else t2_t3_unlocked
        tools_state[tk] = {
            "unlocked": unlocked,
            "unlock_reason": "默认开放" if tk == "tool1" else unlock_reason,
            "limit": limit,
            "used": used,
            "active": active[tk],
            "remaining": remaining,
            "unlimited": unlimited,
            "can_run": bool(unlocked and (unlimited or remaining > 0) and active[tk] == 0),
        }

    return {
        "nickname": nickname,
        "in_roster": bool(roster_row),
        "record_id": roster_row.get("record_id", "") if roster_row else "",
        "batch_label": roster_row.get("batch_label", "") if roster_row else ("讲师/助教" if unlimited else ""),
        "w02_status": roster_row.get("w02_status", "") if roster_row else "",
        "unlimited": unlimited,
        "t2_t3_unlocked": t2_t3_unlocked,
        "unlock_reason": unlock_reason,
        "tools": tools_state,
    }


def create_job_atomic(
    nickname: str,
    tool_key: str,
    inputs: Dict[str, str],
    is_admin: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Atomically verify unlock + quota and insert a queued job."""
    with _DB_LOCK:
        ent = compute_entitlements(nickname, is_admin=is_admin)
        tstate = ent["tools"].get(tool_key)
        if not tstate:
            return None, "不支持的工具类型"
        if not tstate["unlocked"]:
            return None, "该工具尚未解锁：请先提交工具 1 作业，由助教在总表解锁后再使用工具 2 和工具 3。"
        if tstate["active"] > 0:
            return None, "你当前已有该工具的任务正在云端运行中，请等待本次完成后查看结果。"
        if not tstate["unlimited"] and tstate["remaining"] <= 0:
            return None, f"你的「{config.TOOLS_SPEC[tool_key]['short_name']}」额度已用完（限 {tstate['limit']} 次）。如因方向调整需重跑，请联系助教加次。"

        job_id = "r_" + secrets.token_hex(6)
        now = bj_now()
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO jobs(
                    job_id, nickname, feishu_record_id, tool_key, status,
                    inputs_json, progress_stage, progress_pct, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, '已加入云端队列，正在启动工作流…', 4, ?, ?)
                """,
                (
                    job_id,
                    nickname,
                    ent.get("record_id", ""),
                    tool_key,
                    json.dumps(inputs, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            return dict(row), None
        finally:
            conn.close()


def update_job(job_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = bj_now()
    cols = ", ".join(f"{k}=?" for k in fields.keys())
    vals = list(fields.values()) + [job_id]
    with _DB_LOCK:
        conn = get_conn()
        try:
            conn.execute(f"UPDATE jobs SET {cols} WHERE job_id=?", vals)
            conn.commit()
        finally:
            conn.close()


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def list_jobs_for_user(nickname: str, limit: int = 30) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT job_id, nickname, tool_key, status, progress_stage, progress_pct,
                       summary_json, handoff_pack, elapsed_seconds, total_tokens,
                       total_price_usd, error_message, feishu_synced, created_at, finished_at
                FROM jobs
                WHERE nickname = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (nickname, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def list_recent_jobs_all(limit: int = 80) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT job_id, nickname, tool_key, status, progress_stage, progress_pct,
                       summary_json, elapsed_seconds, total_tokens, total_price_usd,
                       error_message, feishu_synced, feishu_sync_error, created_at, finished_at
                FROM jobs
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_succeeded_tools_for_user(nickname: str) -> List[str]:
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT DISTINCT tool_key FROM jobs WHERE nickname=? AND status='succeeded' ORDER BY tool_key ASC",
                (nickname,),
            ).fetchall()
            return [str(r["tool_key"]) for r in rows]
        finally:
            conn.close()


def recover_interrupted_jobs() -> int:
    """On server restart, mark stale running/queued jobs as failed so quota is never lost."""
    with _DB_LOCK:
        conn = get_conn()
        try:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status='failed',
                    progress_stage='服务重启导致本次中断（不扣额度，请直接重新运行）',
                    error_message='server_restarted_during_run',
                    updated_at=?,
                    finished_at=?
                WHERE status IN ('queued', 'running')
                """,
                (bj_now(), bj_now()),
            )
            # Safe schema migration for existing production SQLite DB
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "provider_usage_json" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN provider_usage_json TEXT NOT NULL DEFAULT '{}'")
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()


def get_cost_analytics() -> Dict[str, Any]:
    """Owner-only cost & usage dashboard aggregation."""
    rate = config.USD_CNY_RATE
    today_prefix = bj_now()[:10]
    with _DB_LOCK:
        conn = get_conn()
        try:
            rows = conn.execute(
                """
                SELECT job_id, nickname, tool_key, status, elapsed_seconds,
                       total_tokens, total_price_usd, provider_usage_json, feishu_synced, created_at, finished_at
                FROM jobs
                ORDER BY created_at DESC
                """
            ).fetchall()
        finally:
            conn.close()

    by_tool: Dict[str, Dict[str, Any]] = {}
    for tk in ("tool1", "tool2", "tool3"):
        bp = config.TOOL_PROVIDER_BLUEPRINT.get(tk, {"llm": 2, "tikhub": 4, "bocha": 2, "tavily": 1})
        by_tool[tk] = {
            "tool_key": tk,
            "name": config.TOOLS_SPEC[tk]["short_name"],
            "blueprint": bp,
            "total_runs": 0,
            "succeeded_runs": 0,
            "failed_runs": 0,
            "running_runs": 0,
            "total_tokens": 0,
            "llm_calls": 0,
            "tikhub_calls": 0,
            "bocha_calls": 0,
            "tavily_calls": 0,
            "llm_cost_usd": 0.0,
            "llm_cost_cny": 0.0,
            "tikhub_cost_cny": 0.0,
            "bocha_cost_cny": 0.0,
            "search_cost_cny": 0.0,
            "total_cost_cny": 0.0,
            "avg_cost_cny": 0.0,
            "avg_elapsed_seconds": 0.0,
            "_elapsed_sum": 0.0,
            "search_unit_cny": config.SEARCH_API_COST_CNY.get(tk, 0.0),
        }

    by_day: Dict[str, Dict[str, Any]] = {}
    by_user: Dict[str, Dict[str, Any]] = {}

    totals = {
        "total_runs": 0,
        "succeeded_runs": 0,
        "failed_runs": 0,
        "running_runs": 0,
        "total_tokens": 0,
        "llm_cost_usd": 0.0,
        "llm_cost_cny": 0.0,
        "search_cost_cny": 0.0,
        "total_cost_cny": 0.0,
        "today_runs": 0,
        "today_cost_cny": 0.0,
        "usd_cny_rate": rate,
    }

    for r in rows:
        tk = r["tool_key"]
        st = r["status"]
        tok = int(r["total_tokens"] or 0)
        usd = float(r["total_price_usd"] or 0.0)
        el = float(r["elapsed_seconds"] or 0.0)
        day = str(r["created_at"] or "")[:10] or "unknown"
        nick = str(r["nickname"] or "")

        llm_cny = usd * rate
        # Parse real recorded per-provider node counts, or fallback to tool blueprint if executed
        try:
            pu = json.loads(r["provider_usage_json"] or "{}") if "provider_usage_json" in r.keys() else {}
        except Exception:
            pu = {}
        did_exec = (st == "succeeded" or el > 5.0 or tok > 0)
        bp = config.TOOL_PROVIDER_BLUEPRINT.get(tk, {"llm": 2, "tikhub": 4, "bocha": 2, "tavily": 1})
        c_llm = int(pu.get("llm") or (bp["llm"] if did_exec else 0))
        c_tik = int(pu.get("tikhub") or (bp["tikhub"] if did_exec else 0))
        c_boc = int(pu.get("bocha") or (bp["bocha"] if did_exec else 0))
        c_tav = int(pu.get("tavily") or (bp["tavily"] if did_exec else 0))

        tik_cny = c_tik * config.PROVIDER_UNIT_COST["tikhub_usd"] * rate
        boc_cny = c_boc * config.PROVIDER_UNIT_COST["bocha_cny"]
        search_cny = (tik_cny + boc_cny) if did_exec else 0.0
        row_total_cny = llm_cny + search_cny

        totals["total_runs"] += 1
        if st == "succeeded":
            totals["succeeded_runs"] += 1
        elif st == "failed":
            totals["failed_runs"] += 1
        else:
            totals["running_runs"] += 1
        totals["total_tokens"] += tok
        totals["llm_cost_usd"] += usd
        totals["llm_cost_cny"] += llm_cny
        totals["search_cost_cny"] += search_cny
        totals["total_cost_cny"] += row_total_cny
        if day == today_prefix:
            totals["today_runs"] += 1
            totals["today_cost_cny"] += row_total_cny

        if tk in by_tool:
            bt = by_tool[tk]
            bt["total_runs"] += 1
            if st == "succeeded":
                bt["succeeded_runs"] += 1
                bt["_elapsed_sum"] += el
            elif st == "failed":
                bt["failed_runs"] += 1
            else:
                bt["running_runs"] += 1
            bt["total_tokens"] += tok
            bt["llm_calls"] += c_llm
            bt["tikhub_calls"] += c_tik
            bt["bocha_calls"] += c_boc
            bt["tavily_calls"] += c_tav
            bt["llm_cost_usd"] += usd
            bt["llm_cost_cny"] += llm_cny
            bt["tikhub_cost_cny"] += tik_cny
            bt["bocha_cost_cny"] += boc_cny
            bt["search_cost_cny"] += search_cny
            bt["total_cost_cny"] += row_total_cny

        d = by_day.setdefault(day, {"date": day, "runs": 0, "succeeded": 0, "tokens": 0, "llm_usd": 0.0, "total_cny": 0.0})
        d["runs"] += 1
        if st == "succeeded":
            d["succeeded"] += 1
        d["tokens"] += tok
        d["llm_usd"] += usd
        d["total_cny"] += row_total_cny

        u = by_user.setdefault(nick, {"nickname": nick, "runs": 0, "succeeded": 0, "tool1": 0, "tool2": 0, "tool3": 0, "tokens": 0, "llm_usd": 0.0, "total_cny": 0.0})
        u["runs"] += 1
        if st == "succeeded":
            u["succeeded"] += 1
            if tk in ("tool1", "tool2", "tool3"):
                u[tk] += 1
        u["tokens"] += tok
        u["llm_usd"] += usd
        u["total_cny"] += row_total_cny

    tool_list = []
    for tk in ("tool1", "tool2", "tool3"):
        bt = by_tool[tk]
        denom = bt["succeeded_runs"] or bt["total_runs"] or 1
        bt["llm_cost_usd"] = round(bt["llm_cost_usd"], 4)
        bt["llm_cost_cny"] = round(bt["llm_cost_cny"], 2)
        bt["tikhub_cost_cny"] = round(bt["tikhub_cost_cny"], 2)
        bt["bocha_cost_cny"] = round(bt["bocha_cost_cny"], 2)
        bt["search_cost_cny"] = round(bt["search_cost_cny"], 2)
        bt["total_cost_cny"] = round(bt["total_cost_cny"], 2)
        bt["avg_cost_cny"] = round(bt["total_cost_cny"] / denom, 2) if bt["total_runs"] else 0.0
        bt["avg_elapsed_seconds"] = round(bt["_elapsed_sum"] / bt["succeeded_runs"], 1) if bt["succeeded_runs"] else 0.0
        bt.pop("_elapsed_sum", None)
        tool_list.append(bt)

    for k in ("llm_cost_usd",):
        totals[k] = round(totals[k], 4)
    for k in ("llm_cost_cny", "search_cost_cny", "total_cost_cny", "today_cost_cny"):
        totals[k] = round(totals[k], 2)
    totals["avg_cost_per_run_cny"] = (
        round(totals["total_cost_cny"] / totals["total_runs"], 2) if totals["total_runs"] else 0.0
    )

    daily_list = sorted(by_day.values(), key=lambda x: x["date"], reverse=True)[:14]
    for d in daily_list:
        d["llm_usd"] = round(d["llm_usd"], 4)
        d["total_cny"] = round(d["total_cny"], 2)

    user_list = sorted(by_user.values(), key=lambda x: (-x["total_cny"], -x["runs"]))
    for u in user_list:
        u["llm_usd"] = round(u["llm_usd"], 4)
        u["total_cny"] = round(u["total_cny"], 2)

    return {
        "totals": totals,
        "by_tool": tool_list,
        "by_day": daily_list,
        "by_user": user_list,
    }


def _evidence_stage_limit() -> int:
    try:
        return max(1, int(config.EVIDENCE_STAGE_LIMIT))
    except Exception:
        return 5


def is_evidence_unlimited(nickname: str) -> bool:
    """Return True if nickname is in the instructor/test unlimited evidence-pack whitelist."""
    nick = (nickname or "").strip()
    if not nick:
        return False
    wl = getattr(config, "EVIDENCE_UNLIMITED_NICKNAMES", None)
    if not wl:
        return False
    nick_low = nick.lower()
    for item in wl:
        s = str(item or "").strip()
        if s and s.lower() == nick_low:
            return True
    return False


def get_evidence_quota(nickname: str, stage: int) -> Dict[str, Any]:
    """Return independent per-stage quota snapshot for POST /opc/api/evidence-pack."""
    st = int(stage) if stage in (1, 2, 3) else 1
    limit = _evidence_stage_limit()
    used = 0
    nick = (nickname or "").strip()
    unlimited = is_evidence_unlimited(nick)
    if nick:
        with _DB_LOCK:
            conn = get_conn()
            try:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM evidence_runs
                    WHERE nickname = ? AND stage = ? AND charged = 1
                    """,
                    (nick, st),
                ).fetchone()
                used = int(row["cnt"]) if row else 0
            finally:
                conn.close()
    if unlimited:
        return {
            "stage": st,
            "limit": None,
            "used": used,
            "remaining": None,
            "charged": False,
            "unlimited": True,
            "display_text": "不限次（白名单，累计已用 %d 次）" % used,
        }
    remaining = max(0, limit - used)
    return {
        "stage": st,
        "limit": limit,
        "used": used,
        "remaining": remaining,
        "charged": False,
    }


def record_evidence_run_atomic(
    request_id: str,
    nickname: str,
    stage: int,
    status: str,
    charge: bool,
    keywords: List[str],
    competitors: List[str],
    region: str = "",
    focus: str = "",
    stats: Optional[Dict[str, Any]] = None,
    error_code: str = "",
    elapsed_seconds: float = 0.0,
) -> Tuple[bool, Dict[str, Any]]:
    """
    Atomically verify per-stage quota and record an evidence-pack run.
    Only charges 1 quota when charge=True (caller enforces ok=True and total_kept >= 1).
    Whitelisted instructor/test nicknames bypass the per-stage cap while still recording usage.
    Returns (allowed, quota_dict). If charge=True and quota is already exhausted for a regular user,
    returns (False, quota_dict_with_charged_false) without charging.
    """
    st = int(stage)
    limit = _evidence_stage_limit()
    unlimited = is_evidence_unlimited(nickname)
    stats_obj = stats or {}
    now = bj_now()

    with _DB_LOCK:
        conn = get_conn()
        try:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM evidence_runs
                WHERE nickname = ? AND stage = ? AND charged = 1
                """,
                (nickname, st),
            ).fetchone()
            used = int(row["cnt"]) if row else 0

            if charge and (not unlimited) and used >= limit:
                return False, {
                    "stage": st,
                    "limit": limit,
                    "used": used,
                    "remaining": 0,
                    "charged": False,
                }

            charged_int = 1 if charge else 0
            conn.execute(
                """
                INSERT INTO evidence_runs(
                    request_id, nickname, stage, status, charged,
                    keywords_json, competitors_json, region, focus,
                    total_raw, total_kept, deduped, ad_filtered,
                    channels_ok_json, channels_failed_json,
                    error_code, elapsed_seconds, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    nickname,
                    st,
                    status,
                    charged_int,
                    json.dumps(keywords or [], ensure_ascii=False),
                    json.dumps(competitors or [], ensure_ascii=False),
                    region or "",
                    focus or "",
                    int(stats_obj.get("total_raw") or 0),
                    int(stats_obj.get("total_kept") or 0),
                    int(stats_obj.get("deduped") or 0),
                    int(stats_obj.get("ad_filtered") or 0),
                    json.dumps(stats_obj.get("channels_ok") or [], ensure_ascii=False),
                    json.dumps(stats_obj.get("channels_failed") or [], ensure_ascii=False),
                    error_code or "",
                    round(float(elapsed_seconds or 0.0), 2),
                    now,
                ),
            )
            conn.commit()
            new_used = used + charged_int
            if unlimited:
                return True, {
                    "stage": st,
                    "limit": None,
                    "used": new_used,
                    "remaining": None,
                    "charged": bool(charge),
                    "unlimited": True,
                    "display_text": "不限次（白名单，累计已用 %d 次）" % new_used,
                }
            return True, {
                "stage": st,
                "limit": limit,
                "used": new_used,
                "remaining": max(0, limit - new_used),
                "charged": bool(charge),
            }
        finally:
            conn.close()

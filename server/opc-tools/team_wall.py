#!/usr/bin/env python3
"""Feishu dual-base sync & API logic for OPC 0-1 Camp Team Wall & Recruiting Hall.

Security & boundary guarantees:
1. Base 1 (船员总表) is STRICTLY READ-ONLY: only GET requests are ever issued.
2. Hardcoded server-side gate: 是否纳入公开墙 == "是".
3. Hardcoded server-side 13-field whitelist: every other column on Base 1 is
   stripped immediately on ingest and never enters the cache or any API response.
4. Base 1 app_token / URL is NEVER returned in any API payload or error message.
5. Base 2 (自由组队招募公开库) is the sole writable base (Table 1 Teams, Table 2 Profiles).
"""

import concurrent.futures
import copy
import datetime
import re
import threading
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import config
import db
import feishu_client

# Built-in Official Host (案主·乔不不斯) identity & aliases
OFFICIAL_HOST_CANONICAL = "乔不不斯（案主）"
OFFICIAL_HOST_BADGE = "案主领队"
OFFICIAL_HOST_SUMMARY = "OPC 0～1 实战营案主 · 发起专题共创与实战小队"
OFFICIAL_HOST_ALIASES: Tuple[str, ...] = (
    "乔不不斯（案主）",
    "乔不不斯(案主)",
    "乔不不斯",
    "案主·乔不不斯",
    "案主乔不不斯",
    "案主-乔不不斯",
    "钟蔚（案主·乔不不斯）",
    "钟蔚(案主·乔不不斯)",
    "钟蔚（案主）",
    "钟蔚(案主)",
    "钟蔚·案主",
)
OFFICIAL_HOST_SEARCH_ALIASES: Tuple[str, ...] = (
    "乔不不斯",
    "案主",
    "钟蔚",
    "案主·乔不不斯",
    "案主乔不不斯",
)
_HOST_NORM_RE = re.compile(r"[\s·•・\-_—–（）()\[\]【】]+")
_TEST_NICKNAME_RE = re.compile(
    r"^(?:test|testing|demo|sample|测试|测试账号|测试船员|测试用户|样例|示例)[\s_\-#0-9]*$",
    re.IGNORECASE,
)


def _normalize_host_key(nick: str) -> str:
    return _HOST_NORM_RE.sub("", (nick or "").strip().lower())


_OFFICIAL_HOST_NORM_KEYS = {_normalize_host_key(alias) for alias in OFFICIAL_HOST_ALIASES}


def is_official_host_nickname(nick: str) -> bool:
    """Return True if nickname matches any recognized official host alias for 乔不不斯（案主）."""
    key = _normalize_host_key(nick)
    return bool(key) and key in _OFFICIAL_HOST_NORM_KEYS


def _is_test_nickname(nick: str) -> bool:
    s = (nick or "").strip()
    return (not s) or bool(_TEST_NICKNAME_RE.match(s))

# Hardcoded Base 1 read-only gate & public whitelist
MASTER_GATE_FIELD = "是否纳入公开墙"
MASTER_GATE_VALUE = "是"
MASTER_PUBLIC_WHITELIST: Tuple[str, ...] = (
    "微信名（群昵称）",
    "方向状态",
    "面向客群",
    "商业模式类型",
    "目标",
    "预期下限",
    "预期上限",
    "精确预期",
    "核心能力",
    "第1关选定方向",
    "方向确认时间",
    "个人背景与能提供",
    "目前卡点与想找队友",
)

# Configurable 6-stage voyage metadata registry (Stages 1-2 enabled now; enable Stages 3-6 via config only)
STAGE_REGISTRY: Tuple[Dict[str, Any], ...] = (
    {
        "stage": 1,
        "code": "W01",
        "title": "找方向",
        "badge": "寻向者",
        "cert_name": "启航证书",
        "theme": "gold",
        "enabled": True,
        "status_fields": ("W01 找方向",),
        "summary_fields": ("第1关选定方向",),
    },
    {
        "stage": 2,
        "code": "W02",
        "title": "做预判",
        "badge": "洞察者",
        "cert_name": "洞察证书",
        "theme": "violet",
        "enabled": True,
        "status_fields": ("W02 做预判",),
        "summary_fields": (
            "W02-模块3-一句话",
            "W02-模块2-一句话",
            "W02-模块1-一句话",
            "W02-一句话",
            "第2关最新进展",
            "第2关一句话",
            "W02一句话",
        ),
    },
    {
        "stage": 3,
        "code": "W03",
        "title": "找需求",
        "badge": "探需者",
        "cert_name": "探需证书",
        "theme": "cyan",
        "enabled": False,
        "status_fields": ("W03 找需求",),
        "summary_fields": ("W03-一句话", "第3关最新进展"),
    },
    {
        "stage": 4,
        "code": "W04",
        "title": "做产品",
        "badge": "造物者",
        "cert_name": "造物证书",
        "theme": "emerald",
        "enabled": False,
        "status_fields": ("W04 做产品",),
        "summary_fields": ("W04-一句话", "第4关最新进展"),
    },
    {
        "stage": 5,
        "code": "W05",
        "title": "跑闭环",
        "badge": "掌舵者",
        "cert_name": "掌舵证书",
        "theme": "indigo",
        "enabled": False,
        "status_fields": ("W05 跑闭环", "W05 成交与交付"),
        "summary_fields": ("W05-一句话", "第5关最新进展"),
    },
    {
        "stage": 6,
        "code": "W06",
        "title": "总通关",
        "badge": "通关王",
        "cert_name": "通关王证书",
        "theme": "obsidian",
        "enabled": False,
        "status_fields": ("W06 总通关", "W06 商业复盘"),
        "summary_fields": ("W06-一句话", "第6关最新进展"),
    },
)

CREW_STAGE_PUBLIC_FIELDS: Tuple[str, ...] = (
    "stages",
    "highest_certified_stage",
    "w01_certified",
    "w02_certified",
    "w01_status",
    "w02_status",
    "w02_summary",
)
CREW_PUBLIC_OUTPUT_KEYS: Tuple[str, ...] = MASTER_PUBLIC_WHITELIST + CREW_STAGE_PUBLIC_FIELDS

_CERT_NEG_RE = re.compile(r"(?:未发证|未颁证|未通关|未达标|待发证|待审核|待补齐|需补齐|未交|未提交|未开始)")
_CERT_POS_RE = re.compile(r"(?:已发证|已颁证|已发VIP|标杆|达标|已通关|通关)")

# Valid Feishu SingleSelect options for Base 2 Table 1 (自由组队招募表)
VALID_AUDIENCES = ("ToB", "ToC")
VALID_MODELS = (
    "咨询诊断与定制服务",
    "课程社群与知识产品",
    "AI工具与工作流产品",
    "内容IP与流量变现",
    "消费体验与实体零售",
)
VALID_EXPECT_PREFS = (
    "1–2档(副业/个体)",
    "3–4档(小成/工作室)",
    "5档+(团队化)",
    "不限",
)
VALID_RECRUIT_STATUSES = ("招募中", "已满员")

# Normalization helpers for common ASCII hyphen variants -> Feishu exact en-dash options
_EXPECT_NORM_MAP = {
    "1-2档(副业/个体)": "1–2档(副业/个体)",
    "1—2档(副业/个体)": "1–2档(副业/个体)",
    "1~2档(副业/个体)": "1–2档(副业/个体)",
    "3-4档(小成/工作室)": "3–4档(小成/工作室)",
    "3—4档(小成/工作室)": "3–4档(小成/工作室)",
    "3~4档(小成/工作室)": "3–4档(小成/工作室)",
    "5档+(团队化)": "5档+(团队化)",
    "不限": "不限",
}

# Field length limits
LIMITS_TEAM = {
    "队名": (2, 40),
    "队长微信群昵称": (1, 40),
    "队伍目的": (4, 300),
    "队伍机制": (4, 300),
    "招募船员偏好": (4, 300),
    "招募正文": (4, 140),
    "已确认成员昵称": (0, 300),
}
LIMITS_PROFILE = {
    "微信群昵称": (1, 40),
    "个人背景与能提供": (0, 300),
    "目前卡点与想找队友": (0, 300),
}

# 《交付边界公约》 forbidden word rules:
# - Unconditional prohibited terms (income guarantees, paid group solicitation, scam/MLM)
_UNCONDITIONAL_FORBIDDEN: Tuple[str, ...] = (
    "包赚",
    "稳赚",
    "保本",
    "躺赚",
    "日入过万",
    "月入过万",
    "月入十万",
    "年入百万保底",
    "暴富",
    "割韭菜",
    "保底变现",
    "保证变现",
    "保证回本",
    "承诺回本",
    "100%变现",
    "有偿代做",
    "收费代做",
    "代写作业",
    "付费进群",
    "付费入队",
    "收费进群",
    "收费进队",
    "收门槛费",
    "交押金",
    "拉人头",
    "返佣分销",
)

# - Context-sensitive terms: allowed when explicitly negated (e.g. "不代做", "官方不进小群托管", "不兜底"),
#   blocked when asserted affirmatively (e.g. "提供代做作业", "官方托管", "官方带队", "助教进小群")
_CONTEXTUAL_FORBIDDEN_RE = re.compile(
    r"(?<![不非无免禁])(?:官方托管|官方带队|官方兜底|助教进小群|老师进小群|代做作业|包过|必过)"
)

_MEMBER_SPLIT_RE = re.compile(r"[，,、;；\r\n]+")

_CACHE_LOCK = threading.Lock()
_CACHE_DATA: Optional[Dict[str, Any]] = None
_CACHE_EXPIRES_AT: float = 0.0

_BJ_TZ = datetime.timezone(datetime.timedelta(hours=8))


class TeamWallValidationError(ValueError):
    """Raised when user-submitted team or profile input fails validation."""


def bj_now_str() -> str:
    return datetime.datetime.now(_BJ_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _parse_time_sortable(val: str) -> float:
    """Parse common Beijing time strings into a sortable numeric timestamp (0.0 if empty/unparseable)."""
    s = (val or "").strip()
    if not s:
        return 0.0
    if s.isdigit():
        num = float(s)
        return num / 1000.0 if num > 1e11 else num
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.datetime.strptime(s[:19], fmt)
            return dt.replace(tzinfo=_BJ_TZ).timestamp()
        except ValueError:
            continue
    return 0.0


def check_forbidden_words(text: str) -> Optional[str]:
    """Return the matched forbidden term if text violates 《交付边界公约》, else None."""
    if not text:
        return None
    compact = re.sub(r"\s+", "", text)
    for word in _UNCONDITIONAL_FORBIDDEN:
        if word in compact:
            return word
    m = _CONTEXTUAL_FORBIDDEN_RE.search(compact)
    if m:
        return m.group(0)
    return None


def split_member_nicknames(raw: str) -> List[str]:
    """Split confirmed member nicknames by comma/Chinese comma/dunhao/semicolon/newline, dedup preserving order."""
    if not raw:
        return []
    out: List[str] = []
    seen = set()
    for part in _MEMBER_SPLIT_RE.split(raw):
        nick = part.strip()
        if not nick:
            continue
        key = nick.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(nick)
    return out


def _normalize_expect_pref(raw: Any) -> str:
    s = str(raw or "").strip()
    return _EXPECT_NORM_MAP.get(s, s)


def _feishu_list_all_records(app_token: str, table_id: str, token: str) -> List[Dict[str, Any]]:
    """Read-only paginated GET of Feishu Bitable records."""
    items: List[Dict[str, Any]] = []
    page_token = ""
    app_q = urllib.parse.quote(app_token, safe="")
    tid_q = urllib.parse.quote(table_id, safe="")
    for _ in range(20):
        qs = "?page_size=500" + (f"&page_token={urllib.parse.quote(page_token, safe='')}" if page_token else "")
        res = feishu_client._feishu_req(
            f"/bitable/v1/apps/{app_q}/tables/{tid_q}/records{qs}",
            method="GET",
            token=token,
            timeout=18,
        )
        if res.get("code") != 0:
            # Never embed raw app_token in error message
            raise RuntimeError(f"feishu_bitable_read_failed:code={res.get('code')}:msg={res.get('msg')}")
        data = res.get("data") or {}
        items.extend(data.get("items") or [])
        if not data.get("has_more") or not data.get("page_token"):
            break
        page_token = str(data["page_token"])
    return items


def get_public_stage_meta() -> List[Dict[str, Any]]:
    """Return safe public metadata for Stages 1-6 (zero internal Feishu column names)."""
    return [
        {
            "stage": int(item["stage"]),
            "code": str(item["code"]),
            "title": str(item["title"]),
            "badge": str(item["badge"]),
            "cert_name": str(item["cert_name"]),
            "theme": str(item["theme"]),
            "enabled": bool(item["enabled"]),
        }
        for item in STAGE_REGISTRY
    ]


def is_stage_certified(status_text: str) -> bool:
    """Return True when a Feishu stage status indicates certificate issued / stage passed."""
    s = (status_text or "").strip()
    if not s:
        return False
    if _CERT_NEG_RE.search(s):
        return False
    return bool(_CERT_POS_RE.search(s))


def _first_nonempty_cell(fields: Dict[str, Any], col_names: Tuple[str, ...]) -> str:
    for col in col_names:
        val = feishu_client._cell_to_text(fields.get(col))
        if val:
            return val
    return ""


def extract_crew_stages(fields: Dict[str, Any]) -> Dict[str, Any]:
    """Extract strictly whitelisted public stage progress & certification status from Base 1 fields."""
    stages: List[Dict[str, Any]] = []
    highest_certified = 0
    stage_by_num: Dict[int, Dict[str, Any]] = {}

    for meta in STAGE_REGISTRY:
        if not meta.get("enabled"):
            continue
        stage_num = int(meta["stage"])
        status = _first_nonempty_cell(fields, meta["status_fields"])
        summary = _first_nonempty_cell(fields, meta["summary_fields"])
        certified = is_stage_certified(status)
        if certified and stage_num > highest_certified:
            highest_certified = stage_num
        entry = {
            "stage": stage_num,
            "title": str(meta["title"]),
            "badge": str(meta["badge"]),
            "certified": certified,
            "status": status,
            "summary": summary,
        }
        stages.append(entry)
        stage_by_num[stage_num] = entry

    s1 = stage_by_num.get(1) or {"certified": False, "status": "", "summary": ""}
    s2 = stage_by_num.get(2) or {"certified": False, "status": "", "summary": ""}
    return {
        "stages": stages,
        "highest_certified_stage": highest_certified,
        "w01_certified": bool(s1["certified"]),
        "w02_certified": bool(s2["certified"]),
        "w01_status": str(s1["status"]),
        "w02_status": str(s2["status"]),
        "w02_summary": str(s2["summary"]),
    }


def sanitize_master_records(raw_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Enforce hardcoded gate (是否纳入公开墙 == '是') and strict public whitelist.

    Every returned dict contains ONLY CREW_PUBLIC_OUTPUT_KEYS (13 base public fields +
    7 whitelisted stage/certification progress fields; 0 private keys ever enter).
    """
    crew: List[Dict[str, Any]] = []
    for rec in raw_items:
        fields = rec.get("fields") or {}
        gate = feishu_client._cell_to_text(fields.get(MASTER_GATE_FIELD))
        if gate != MASTER_GATE_VALUE:
            continue
        nick = feishu_client._cell_to_text(fields.get("微信名（群昵称）"))
        if not nick:
            continue
        # Strictly build a fresh dict containing ONLY whitelisted public keys
        clean: Dict[str, Any] = {col: feishu_client._cell_to_text(fields.get(col)) for col in MASTER_PUBLIC_WHITELIST}
        stage_info = extract_crew_stages(fields)
        clean.update(stage_info)
        # Prevent skip-stage / backfilled certified members (e.g., W02 certified with empty W01 structured fields)
        # from being misclassified as "尚未定方向".
        if (clean["highest_certified_stage"] >= 1 or clean["w02_summary"]) and clean["方向状态"] in ("", "尚未定方向"):
            clean["方向状态"] = "已定方向"
        crew.append(clean)
    return crew


def extract_captain_candidates(
    raw_items: List[Dict[str, Any]],
    crew: List[Dict[str, str]],
    extra_roster_names: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Build full captain/member autocomplete candidates (nicknames + official host flag ONLY).

    Privacy guarantee:
    - Non-public active members from Base 1 (是否纳入公开墙 != '是') expose ONLY their nickname
      and `in_public_wall: False` — zero profile/private fields ever enter this list.
    - Official host `乔不不斯（案主）` is always pinned first so searching '乔不不斯' or '钟蔚'
      matches immediately.
    """
    public_keys = {
        c["微信名（群昵称）"].strip().lower()
        for c in crew
        if c.get("微信名（群昵称）")
    }

    official_entry: Dict[str, Any] = {
        "name": OFFICIAL_HOST_CANONICAL,
        "is_official_host": True,
        "in_public_wall": False,
        "official_badge": OFFICIAL_HOST_BADGE,
        "official_summary": OFFICIAL_HOST_SUMMARY,
        "search_aliases": list(OFFICIAL_HOST_SEARCH_ALIASES),
    }

    seen_keys = {OFFICIAL_HOST_CANONICAL.lower()}
    member_entries: List[Dict[str, Any]] = []

    def _add_candidate(raw_name: str) -> None:
        nick = (raw_name or "").strip()
        if _is_test_nickname(nick):
            return
        if is_official_host_nickname(nick):
            return
        key = nick.lower()
        if key in seen_keys:
            return
        seen_keys.add(key)
        member_entries.append({
            "name": nick,
            "is_official_host": False,
            "in_public_wall": key in public_keys,
            "official_badge": "",
            "official_summary": "",
            "search_aliases": [],
        })

    for rec in raw_items:
        fields = rec.get("fields") or {}
        nick = (
            feishu_client._cell_to_text(fields.get("微信名（群昵称）"))
            or feishu_client._cell_to_text(fields.get("微信名"))
            or feishu_client._cell_to_text(fields.get("姓名"))
        )
        _add_candidate(nick)

    if extra_roster_names:
        for extra_nick in extra_roster_names:
            _add_candidate(extra_nick)

    member_entries.sort(key=lambda item: (0 if item["in_public_wall"] else 1, item["name"].lower()))
    return [official_entry] + member_entries


def extract_latest_profiles(raw_profile_items: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """Pick the latest profile supplement per stripped nickname from Base 2 Table 2."""
    # Map normalized_key -> (sort_ts, seq_idx, {"个人背景与能提供": ..., "目前卡点与想找队友": ..., "补充时间": ...})
    best: Dict[str, Tuple[float, int, Dict[str, str]]] = {}
    for idx, rec in enumerate(raw_profile_items):
        fields = rec.get("fields") or {}
        nick = feishu_client._cell_to_text(fields.get("微信群昵称")).strip()
        if not nick:
            continue
        bg = feishu_client._cell_to_text(fields.get("个人背景与能提供"))
        blocker = feishu_client._cell_to_text(fields.get("目前卡点与想找队友"))
        ts_str = feishu_client._cell_to_text(fields.get("补充时间"))
        ts_val = _parse_time_sortable(ts_str)
        key = nick.lower()
        cand_order = (ts_val, idx)
        prev = best.get(key)
        if prev is None or cand_order >= (prev[0], prev[1]):
            best[key] = (
                ts_val,
                idx,
                {
                    "微信群昵称": nick,
                    "个人背景与能提供": bg,
                    "目前卡点与想找队友": blocker,
                    "补充时间": ts_str,
                },
            )
    return {k: v[2] for k, v in best.items()}


def merge_profiles_into_crew(
    crew: List[Dict[str, Any]],
    latest_profiles: Dict[str, Dict[str, str]],
) -> List[Dict[str, Any]]:
    """Overlay non-empty Table 2 profile fields onto matching Base 1 whitelist crew records.

    Output records strictly preserve ONLY CREW_PUBLIC_OUTPUT_KEYS.
    """
    merged: List[Dict[str, Any]] = []
    for item in crew:
        row: Dict[str, Any] = {col: item.get(col, "") for col in MASTER_PUBLIC_WHITELIST}
        row["stages"] = copy.deepcopy(item.get("stages") or [])
        row["highest_certified_stage"] = int(item.get("highest_certified_stage") or 0)
        row["w01_certified"] = bool(item.get("w01_certified"))
        row["w02_certified"] = bool(item.get("w02_certified"))
        row["w01_status"] = str(item.get("w01_status") or "")
        row["w02_status"] = str(item.get("w02_status") or "")
        row["w02_summary"] = str(item.get("w02_summary") or "")
        nick_key = str(row["微信名（群昵称）"]).strip().lower()
        prof = latest_profiles.get(nick_key)
        if prof:
            if prof.get("个人背景与能提供"):
                row["个人背景与能提供"] = prof["个人背景与能提供"]
            if prof.get("目前卡点与想找队友"):
                row["目前卡点与想找队友"] = prof["目前卡点与想找队友"]
        merged.append(row)
    return merged


def build_crew_lookup(crew: List[Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """Build exact-strip and lowercase lookup maps from sanitized Base 1 crew list."""
    exact: Dict[str, Dict[str, Any]] = {}
    lower: Dict[str, Dict[str, Any]] = {}
    for c in crew:
        n = str(c["微信名（群昵称）"]).strip()
        if not n:
            continue
        exact[n] = c
        lower.setdefault(n.lower(), c)
    return exact, lower


def _build_member_card(
    nick: str,
    role: str,
    exact_map: Dict[str, Dict[str, Any]],
    lower_map: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    clean_nick = nick.strip()
    if is_official_host_nickname(clean_nick):
        return {
            "role": role,
            "name": clean_nick,
            "matched": True,
            "is_official_host": True,
            "official_badge": OFFICIAL_HOST_BADGE,
            "official_summary": OFFICIAL_HOST_SUMMARY,
            "面向客群": "",
            "商业模式类型": "",
            "精确预期": "",
            "核心能力": "",
            "第1关选定方向": "",
            "highest_certified_stage": 0,
            "w01_certified": False,
            "w02_certified": False,
            "w02_summary": "",
            "stages": [],
        }
    hit = exact_map.get(clean_nick) or lower_map.get(clean_nick.lower())
    if hit:
        return {
            "role": role,
            "name": hit["微信名（群昵称）"],
            "matched": True,
            "is_official_host": False,
            "official_badge": "",
            "official_summary": "",
            "面向客群": hit["面向客群"],
            "商业模式类型": hit["商业模式类型"],
            "精确预期": hit["精确预期"],
            "核心能力": hit["核心能力"],
            "第1关选定方向": hit["第1关选定方向"],
            "highest_certified_stage": int(hit.get("highest_certified_stage") or 0),
            "w01_certified": bool(hit.get("w01_certified")),
            "w02_certified": bool(hit.get("w02_certified")),
            "w02_summary": str(hit.get("w02_summary") or ""),
            "stages": copy.deepcopy(hit.get("stages") or []),
        }
    return {
        "role": role,
        "name": clean_nick,
        "matched": False,
        "is_official_host": False,
        "official_badge": "",
        "official_summary": "",
        "面向客群": "",
        "商业模式类型": "",
        "精确预期": "",
        "核心能力": "",
        "第1关选定方向": "",
        "highest_certified_stage": 0,
        "w01_certified": False,
        "w02_certified": False,
        "w02_summary": "",
        "stages": [],
    }


def enrich_team_record(
    rec: Dict[str, Any],
    exact_map: Dict[str, Dict[str, str]],
    lower_map: Dict[str, Dict[str, str]],
) -> Optional[Dict[str, Any]]:
    """Convert a Base 2 Table 1 record into API team object with auto-linked member profiles."""
    fields = rec.get("fields") or {}
    team_name = feishu_client._cell_to_text(fields.get("队名"))
    captain = feishu_client._cell_to_text(fields.get("队长微信群昵称")).strip()
    if not team_name and not captain:
        return None

    confirmed_raw = feishu_client._cell_to_text(fields.get("已确认成员昵称"))
    confirmed_list = split_member_nicknames(confirmed_raw)

    members: List[Dict[str, Any]] = []
    seen_keys = set()
    if captain:
        members.append(_build_member_card(captain, "队长", exact_map, lower_map))
        seen_keys.add(captain.lower())
    for nick in confirmed_list:
        k = nick.lower()
        if k in seen_keys:
            continue
        seen_keys.add(k)
        members.append(_build_member_card(nick, "队员", exact_map, lower_map))

    status = feishu_client._cell_to_text(fields.get("招募状态"))
    if status not in VALID_RECRUIT_STATUSES:
        status = "招募中"

    member_count = max(1, len(members))
    created_at = feishu_client._cell_to_text(fields.get("创建时间"))
    captain_is_official = is_official_host_nickname(captain)
    return {
        "record_id": str(rec.get("record_id") or ""),
        "队名": team_name,
        "队长微信群昵称": captain,
        "is_official_host": captain_is_official,
        "official_badge": OFFICIAL_HOST_BADGE if captain_is_official else "",
        "official_summary": OFFICIAL_HOST_SUMMARY if captain_is_official else "",
        "面向客群": feishu_client._cell_to_text(fields.get("面向客群")),
        "商业模式类型": feishu_client._cell_to_text(fields.get("商业模式类型")),
        "预期偏好": _normalize_expect_pref(feishu_client._cell_to_text(fields.get("预期偏好"))),
        "member_count": member_count,
        "队伍目的": feishu_client._cell_to_text(fields.get("队伍目的")),
        "队伍机制": feishu_client._cell_to_text(fields.get("队伍机制")),
        "招募船员偏好": feishu_client._cell_to_text(fields.get("招募船员偏好")),
        "招募正文": feishu_client._cell_to_text(fields.get("招募正文")),
        "已确认成员昵称": confirmed_raw,
        "招募状态": status,
        "创建时间": created_at,
        "members": members,
    }


def enrich_teams(
    raw_team_items: List[Dict[str, Any]],
    crew: List[Dict[str, str]],
) -> List[Dict[str, Any]]:
    exact_map, lower_map = build_crew_lookup(crew)
    teams: List[Dict[str, Any]] = []
    for rec in raw_team_items:
        item = enrich_team_record(rec, exact_map, lower_map)
        if item:
            teams.append(item)
    # Recruiting first, then newest created_at first
    teams.sort(
        key=lambda t: (
            1 if t["招募状态"] == "已满员" else 0,
            -_parse_time_sortable(t["创建时间"]),
        )
    )
    return teams


def invalidate_cache() -> None:
    global _CACHE_DATA, _CACHE_EXPIRES_AT
    with _CACHE_LOCK:
        _CACHE_DATA = None
        _CACHE_EXPIRES_AT = 0.0


def _fetch_live_payload() -> Dict[str, Any]:
    """Fetch Base 1 (strictly read-only) + Base 2 (teams & profiles) in parallel and assemble sanitized payload."""
    token = feishu_client.get_tenant_token()

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        fut_master = ex.submit(
            _feishu_list_all_records,
            config.TEAM_WALL_MASTER_APP_TOKEN,
            config.TEAM_WALL_MASTER_TABLE_ID,
            token,
        )
        fut_teams = ex.submit(
            _feishu_list_all_records,
            config.TEAM_WALL_PUBLIC_APP_TOKEN,
            config.TEAM_WALL_TEAMS_TABLE_ID,
            token,
        )
        fut_profiles = ex.submit(
            _feishu_list_all_records,
            config.TEAM_WALL_PUBLIC_APP_TOKEN,
            config.TEAM_WALL_PROFILES_TABLE_ID,
            token,
        )
        raw_master = fut_master.result()
        raw_teams = fut_teams.result()
        raw_profiles = fut_profiles.result()

    # Step 1: Hardcoded gate + exact 13-field whitelist on Base 1
    crew_base = sanitize_master_records(raw_master)
    # Step 2: Merge Table 2 latest non-empty profiles onto Base 1 crew
    latest_profiles = extract_latest_profiles(raw_profiles)
    crew = merge_profiles_into_crew(crew_base, latest_profiles)
    # Step 3: Build full autocomplete candidate list (nicknames + official host flag ONLY, 0 private fields)
    extra_roster_names: List[str] = []
    try:
        for rr in db.list_roster():
            rid = str(rr.get("record_id") or "")
            if rid.startswith("rec_dev_"):
                continue
            rn = str(rr.get("nickname") or "").strip()
            if rn:
                extra_roster_names.append(rn)
    except Exception:
        extra_roster_names = []
    captain_candidates = extract_captain_candidates(raw_master, crew, extra_roster_names=extra_roster_names)
    roster_names = [c["name"] for c in captain_candidates]
    # Step 4: Auto-link Table 1 team members against Base 1 whitelist + official host metadata
    teams = enrich_teams(raw_teams, crew)

    return {
        "crew": crew,
        "stage_meta": get_public_stage_meta(),
        "captain_candidates": captain_candidates,
        "roster_names": roster_names,
        "teams": teams,
        "synced_at": bj_now_str(),
        "feishu_team_base_url": config.TEAM_WALL_PUBLIC_BASE_URL,
    }


def get_team_wall_data(force_refresh: bool = False) -> Dict[str, Any]:
    """Return cached or freshly synced Team Wall payload (30-60s TTL)."""
    global _CACHE_DATA, _CACHE_EXPIRES_AT
    now = time.monotonic()
    if not force_refresh:
        with _CACHE_LOCK:
            if _CACHE_DATA is not None and now < _CACHE_EXPIRES_AT:
                out = copy.deepcopy(_CACHE_DATA)
                out["cached"] = True
                return out

    payload = _fetch_live_payload()
    with _CACHE_LOCK:
        _CACHE_DATA = copy.deepcopy(payload)
        _CACHE_EXPIRES_AT = time.monotonic() + config.TEAM_WALL_CACHE_TTL_SECONDS
    out = copy.deepcopy(payload)
    out["cached"] = False
    return out


def validate_team_input(body: Dict[str, Any]) -> Dict[str, str]:
    """Validate and normalize team creation fields for Base 2 Table 1."""
    fields: Dict[str, str] = {}

    for key, (min_len, max_len) in LIMITS_TEAM.items():
        raw = body.get(key)
        if raw is not None and not isinstance(raw, str):
            raise TeamWallValidationError(f"字段「{key}」必须为文本")
        val = (raw or "").strip()
        if min_len > 0 and len(val) < min_len:
            raise TeamWallValidationError(f"请填写「{key}」（至少 {min_len} 个字）")
        if len(val) > max_len:
            raise TeamWallValidationError(f"「{key}」超出 {max_len} 字上限，请精简后再提交")
        hit = check_forbidden_words(val)
        if hit:
            raise TeamWallValidationError(f"「{key}」包含《交付边界公约》禁用词「{hit}」，请修改后再提交")
        fields[key] = val

    audience = str(body.get("面向客群") or "").strip()
    if audience not in VALID_AUDIENCES:
        raise TeamWallValidationError("「面向客群」仅支持 ToB 或 ToC")

    raw_model = body.get("商业模式类型")
    if raw_model is not None and not isinstance(raw_model, str):
        raise TeamWallValidationError("字段「商业模式类型」必须为文本")
    model = (raw_model or "").strip()
    if model and model not in VALID_MODELS:
        raise TeamWallValidationError("「商业模式类型」请选择有效的 5 类通用模式之一，或留空")

    expect_pref = _normalize_expect_pref(body.get("预期偏好"))
    if expect_pref not in VALID_EXPECT_PREFS:
        raise TeamWallValidationError("「预期偏好」请选择有效的预期档位或「不限」")

    fields["面向客群"] = audience
    # Feishu SingleSelect rejects empty string ""; omit the key completely when left blank
    if model:
        fields["商业模式类型"] = model
    fields["预期偏好"] = expect_pref
    fields["招募状态"] = "招募中"
    fields["创建时间"] = bj_now_str()
    return fields


def validate_profile_input(body: Dict[str, Any]) -> Dict[str, str]:
    """Validate and normalize profile supplement fields for Base 2 Table 2."""
    fields: Dict[str, str] = {}
    for key, (min_len, max_len) in LIMITS_PROFILE.items():
        raw = body.get(key)
        if raw is not None and not isinstance(raw, str):
            raise TeamWallValidationError(f"字段「{key}」必须为文本")
        val = (raw or "").strip()
        if min_len > 0 and len(val) < min_len:
            raise TeamWallValidationError(f"请填写「{key}」")
        if len(val) > max_len:
            raise TeamWallValidationError(f"「{key}」超出 {max_len} 字上限，请精简后再提交")
        hit = check_forbidden_words(val)
        if hit:
            raise TeamWallValidationError(f"「{key}」包含《交付边界公约》禁用词「{hit}」，请修改后再提交")
        fields[key] = val

    if not fields["个人背景与能提供"] and not fields["目前卡点与想找队友"]:
        raise TeamWallValidationError("请至少填写「个人背景与能提供」或「目前卡点与想找队友」其中一项")

    fields["补充时间"] = bj_now_str()
    return fields


def create_team(body: Dict[str, Any]) -> Dict[str, Any]:
    """Validate input, write to Base 2 Table 1, invalidate cache, and return enriched team record."""
    fields = validate_team_input(body)
    token = feishu_client.get_tenant_token()
    app_q = urllib.parse.quote(config.TEAM_WALL_PUBLIC_APP_TOKEN, safe="")
    tid_q = urllib.parse.quote(config.TEAM_WALL_TEAMS_TABLE_ID, safe="")

    res = feishu_client._feishu_req(
        f"/bitable/v1/apps/{app_q}/tables/{tid_q}/records",
        method="POST",
        token=token,
        body={"fields": fields},
        timeout=18,
    )
    if res.get("code") != 0:
        raise RuntimeError(f"feishu_team_write_failed:code={res.get('code')}:msg={res.get('msg')}")

    invalidate_cache()
    created_rec = (res.get("data") or {}).get("record") or {"record_id": "", "fields": fields}
    if not created_rec.get("fields"):
        created_rec["fields"] = fields

    # Refresh crew whitelist so returned team has real auto-linked member profiles
    fresh = get_team_wall_data(force_refresh=True)
    exact_map, lower_map = build_crew_lookup(fresh["crew"])
    enriched = enrich_team_record(created_rec, exact_map, lower_map)
    return {
        "team": enriched,
        "synced_at": fresh["synced_at"],
    }


def submit_profile(body: Dict[str, Any]) -> Dict[str, Any]:
    """Validate input, write to Base 2 Table 2, invalidate cache, and return latest profile."""
    fields = validate_profile_input(body)
    token = feishu_client.get_tenant_token()
    app_q = urllib.parse.quote(config.TEAM_WALL_PUBLIC_APP_TOKEN, safe="")
    tid_q = urllib.parse.quote(config.TEAM_WALL_PROFILES_TABLE_ID, safe="")

    res = feishu_client._feishu_req(
        f"/bitable/v1/apps/{app_q}/tables/{tid_q}/records",
        method="POST",
        token=token,
        body={"fields": fields},
        timeout=18,
    )
    if res.get("code") != 0:
        raise RuntimeError(f"feishu_profile_write_failed:code={res.get('code')}:msg={res.get('msg')}")

    invalidate_cache()
    created_rec = (res.get("data") or {}).get("record") or {}
    fresh = get_team_wall_data(force_refresh=True)
    exact_map, lower_map = build_crew_lookup(fresh["crew"])
    nick = fields["微信群昵称"]
    matched = exact_map.get(nick) or lower_map.get(nick.lower())

    return {
        "record_id": str(created_rec.get("record_id") or ""),
        "profile": {
            "微信群昵称": nick,
            "个人背景与能提供": fields["个人背景与能提供"],
            "目前卡点与想找队友": fields["目前卡点与想找队友"],
            "补充时间": fields["补充时间"],
        },
        "matched_in_wall": bool(matched),
        "crew_record": matched,
        "synced_at": fresh["synced_at"],
    }

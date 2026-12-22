#!/usr/bin/env python3
"""Configuration loader for Qiaoboose OPC Station 2 AI Tools backend."""

import os
from pathlib import Path
from typing import Dict, Set


def _load_dotenv_file(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


# Load local .env if present (production uses systemd EnvironmentFile)
_THIS_DIR = Path(__file__).resolve().parent
_load_dotenv_file(_THIS_DIR / ".env")
# Optional fallback for Feishu app credentials already provisioned on ECS
if os.environ.get("OPC_FALLBACK_CLOSED_LOOP_ENV", "1") == "1":
    _load_dotenv_file(Path("/etc/qiaoboose-closed-loop.env"))


def env_str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_int(name: str, default: int) -> int:
    try:
        return int(env_str(name, str(default)))
    except ValueError:
        return default


HOST = env_str("OPC_HOST", "127.0.0.1")
PORT = env_int("OPC_PORT", 8792)
DATA_DIR = Path(env_str("OPC_DATA_DIR", "/var/lib/qiaoboose-opc-tools"))
PUBLIC_BASE_URL = env_str("OPC_PUBLIC_BASE_URL", "https://qiaoboose.com/opc").rstrip("/")
ALLOWED_ORIGINS: Set[str] = {
    x.strip()
    for x in env_str(
        "OPC_ALLOWED_ORIGINS",
        "https://qiaoboose.com,https://www.qiaoboose.com,http://127.0.0.1:8792,http://localhost:8792",
    ).split(",")
    if x.strip()
}

# Auth & Quota Policy
ACCESS_CODE = env_str("OPC_ACCESS_CODE", "opc2026")
ADMIN_SECRET = env_str("OPC_ADMIN_SECRET", "")
SESSION_SECRET = env_str("OPC_SESSION_SECRET", "") or (ADMIN_SECRET + "_opc_sess_v1" if ADMIN_SECRET else "dev_opc_session_secret_change_me")
DEFAULT_QUOTA_PER_TOOL = env_int("OPC_DEFAULT_QUOTA", 1)
EVIDENCE_STAGE_LIMIT = max(1, env_int("OPC_EVIDENCE_STAGE_LIMIT", 5))
EVIDENCE_UNLIMITED_NICKNAMES: Set[str] = {
    x.strip()
    for x in env_str("OPC_UNLIMITED_NICKNAMES", "钟蔚").replace("，", ",").split(",")
    if x.strip()
}
EVIDENCE_CHANNEL_TIMEOUT = max(5, env_int("OPC_EVIDENCE_CHANNEL_TIMEOUT", 20))
EVIDENCE_MAX_ITEMS = max(1, env_int("OPC_EVIDENCE_MAX_ITEMS", 20))
EVIDENCE_MOCK_MODE = env_str("OPC_EVIDENCE_MOCK_MODE", "0") in ("1", "true", "TRUE", "yes")
MAX_CONCURRENT_RUNS = env_int("OPC_MAX_CONCURRENT_RUNS", 4)
ROSTER_CACHE_TTL_SECONDS = env_int("OPC_ROSTER_CACHE_TTL", 120)

ADMIN_NICKNAMES: Set[str] = {
    x.strip()
    for x in env_str("OPC_ADMIN_NICKNAMES", "乔不不斯,钟蔚,姬恒（AI组）,助教").split(",")
    if x.strip()
}

# Dify Workflow API
DIFY_API_BASE = env_str("DIFY_API_BASE", "https://api.dify.ai/v1").rstrip("/")
DIFY_MOCK_MODE = env_str("DIFY_MOCK_MODE", "0") in ("1", "true", "TRUE", "yes")
DIFY_REQUEST_TIMEOUT = env_int("DIFY_REQUEST_TIMEOUT", 480)
DIFY_KEYS: Dict[str, str] = {
    "tool1": env_str("DIFY_TOOL1_API_KEY", ""),
    "tool2": env_str("DIFY_TOOL2_API_KEY", ""),
    "tool3": env_str("DIFY_TOOL3_API_KEY", ""),
}

# Cost accounting (owner-only analytics)
def env_float(name: str, default: float) -> float:
    try:
        return float(env_str(name, str(default)))
    except ValueError:
        return default


USD_CNY_RATE = env_float("OPC_USD_CNY_RATE", 7.25)
SEARCH_API_COST_CNY: Dict[str, float] = {
    "tool1": env_float("OPC_TOOL1_SEARCH_COST_CNY", 0.30),
    "tool2": env_float("OPC_TOOL2_SEARCH_COST_CNY", 0.60),
    "tool3": env_float("OPC_TOOL3_SEARCH_COST_CNY", 0.80),
}

# Upstream provider keys (read-only balance/usage queries & evidence-pack search)
TIKHUB_API_KEY = env_str("TIKHUB_API_KEY", "")
TIKHUB_BASE_URL = env_str("TIKHUB_BASE_URL", "https://api.tikhub.io").rstrip("/")
BOCHA_API_KEY = env_str("BOCHA_API_KEY", "")
TAVILY_API_KEY = env_str("TAVILY_API_KEY", "")

# Optional Layer-1 lightweight LLM query splitter (<=4s timeout; falls back silently to deterministic splitter)
SPLIT_LLM_URL = env_str("OPC_SPLIT_LLM_URL", "")
SPLIT_LLM_KEY = env_str("OPC_SPLIT_LLM_KEY", "")
SPLIT_LLM_MODEL = env_str("OPC_SPLIT_LLM_MODEL", "")
SPLIT_LLM_TIMEOUT = min(4.0, max(1.0, env_float("OPC_SPLIT_LLM_TIMEOUT", 4.0)))

# Exact per-tool upstream call blueprint (from opc_s2_tool1/2/3_dify.yml) & unit reference cost
TOOL_PROVIDER_BLUEPRINT: Dict[str, Dict[str, int]] = {
    "tool1": {"llm": 2, "tikhub": 4, "bocha": 2, "tavily": 1},
    "tool2": {"llm": 2, "tikhub": 7, "bocha": 5, "tavily": 2},
    "tool3": {"llm": 3, "tikhub": 8, "bocha": 4, "tavily": 4},
}
# Unit cost estimates per HTTP call (for breakdown transparency; real balance comes from live APIs)
PROVIDER_UNIT_COST = {
    "tikhub_usd": env_float("OPC_TIKHUB_UNIT_USD", 0.008),   # ~$0.008/req average across XHS/DY/WX/Zhihu
    "bocha_cny": env_float("OPC_BOCHA_UNIT_CNY", 0.036),     # ~¥0.036/req
    "tavily_credit": 1,                                      # 1 credit/search
}

# Feishu Bitable Integration (实战船员跟踪总表)
FEISHU_BASE = "https://open.feishu.cn/open-apis"
FEISHU_APP_ID = env_str("FEISHU_APP_ID", "")
FEISHU_APP_SECRET = env_str("FEISHU_APP_SECRET", "")
FEISHU_MASTER_APP_TOKEN = env_str("FEISHU_MASTER_APP_TOKEN", "QgYdb1dN4ae7kIsq4RvcZ0I9np7")
FEISHU_MASTER_TABLE_ID = env_str("FEISHU_MASTER_TABLE_ID", "tblvPBcPTZXR0ulX")
FEISHU_DETAIL_TABLE_ID = env_str("FEISHU_DETAIL_TABLE_ID", "")
FEISHU_DETAIL_TABLE_NAME = env_str("FEISHU_DETAIL_TABLE_NAME", "W02_AI工具运行明细")
FEISHU_ALLOW_DEV_ROSTER = env_str("FEISHU_ALLOW_DEV_ROSTER", "0") in ("1", "true", "TRUE", "yes")

# Feishu Bitable Integration (自由组队双页可视化版：船员信息墙 + 组队招募大厅)
# 库 1《船员总表》严格只读（服务端白名单 13 字段，严禁任何写操作，严禁下发 token/URL）
TEAM_WALL_MASTER_APP_TOKEN = env_str("OPC_TEAM_WALL_MASTER_APP_TOKEN", "WX0dwJJSviUXwgksZO8caEK1ndb")
TEAM_WALL_MASTER_TABLE_ID = env_str("OPC_TEAM_WALL_MASTER_TABLE_ID", "tblvPBcPTZXR0ulX")
# 库 2《自由组队招募公开库》独立读写库（知识库《OPC 孵化领航舰》→「运营组」：表 1 招募表 + 表 2 简介补充表）
TEAM_WALL_PUBLIC_APP_TOKEN = env_str("OPC_TEAM_WALL_PUBLIC_APP_TOKEN", "Eoylb2MEKadSkqseP81cHSXtnfd")
TEAM_WALL_TEAMS_TABLE_ID = env_str("OPC_TEAM_WALL_TEAMS_TABLE_ID", "tblJskzzgJNCxHuE")
TEAM_WALL_PROFILES_TABLE_ID = env_str("OPC_TEAM_WALL_PROFILES_TABLE_ID", "tbl0EZBMxLlqpnBm")
TEAM_WALL_PUBLIC_BASE_URL = env_str(
    "OPC_TEAM_WALL_PUBLIC_BASE_URL",
    "https://scn56ft587i4.feishu.cn/wiki/Tc0bwOwpHisBuqkrA1scWXhrnWb",
)
TEAM_WALL_CACHE_TTL_SECONDS = min(60, max(30, env_int("OPC_TEAM_WALL_CACHE_TTL", 45)))

# Tool definitions aligned 100% with opc_s2_tool1/2/3_dify.yml
TOOLS_SPEC = {
    "tool1": {
        "key": "tool1",
        "order": 1,
        "badge": "第 1 层排雷",
        "short_name": "工具 1 · 找口子与 6 张保命牌",
        "title": "第 2 站工具 1 · OPC 非共识预判与五步法雷达",
        "subtitle": "对应预期 1–2（生存与第一笔钱）｜约 3 分钟｜5 通道实采 + 商业模式五步法",
        "eta_text": "约 3 分钟",
        "requires_unlock": False,
        "output_var": "tool1_report",
        "primary_field": {
            "name": "student_card",
            "label": "第 1 站《一页方向卡》三段话（商业预期 / 能力与负债 / 硬红线 / 初选方向）",
            "placeholder": "把第 1 站完成的《一页方向卡》三段话整段粘贴在这里…",
            "max_length": 5000,
            "required": True,
            "rows": 8,
        },
        "secondary_field": {
            "name": "extra_note",
            "label": "可选补充（如：每周可用小时、想先测备选 2、目标海外市场等，不填不影响）",
            "placeholder": "例如：目前每周可用 15 小时，优先测备选方向 1…",
            "max_length": 300,
            "required": False,
            "rows": 2,
        },
        "guide_url": "https://scn56ft587i4.feishu.cn/wiki/I1Y6wcJ6ai5reYkpZDaci4VwnCc",
        "next_tool": "tool2",
        "handoff_label": "第六章《工具 2 交接底料包》",
    },
    "tool2": {
        "key": "tool2",
        "order": 2,
        "badge": "第 2 层排雷",
        "short_name": "工具 2 · 竞品 KSF 对账与放量",
        "title": "第 2 站工具 2 · 竞品 KSF 对账与工作室放量预判",
        "subtitle": "对应预期 3–4（稳定月入与放量）｜约 4 分钟｜双波次 13 路深采 + 10 倍放量算账",
        "eta_text": "约 4 分钟",
        "requires_unlock": True,
        "output_var": "tool2_report",
        "primary_field": {
            "name": "tool1_handoff_pack",
            "label": "工具 1 第六章《工具 2 交接底料包》（跑完工具 1 可一键带入，也可手动粘贴）",
            "placeholder": "粘贴工具 1 报告第六章《工具 2 交接底料包》完整内容…",
            "max_length": 8000,
            "required": True,
            "rows": 8,
        },
        "secondary_field": {
            "name": "user_review_note",
            "label": "可选复核补充（如：每周可用小时数、改选备选切口、想重点扒的指定竞品或已有搭子资源）",
            "placeholder": "例如：想重点对标某某博主，每周可投入 20 小时…",
            "max_length": 1200,
            "required": False,
            "rows": 3,
        },
        "guide_url": "https://scn56ft587i4.feishu.cn/wiki/SHZhw6UUlizHKCkurvOcLqwUnFe",
        "next_tool": "tool3",
        "handoff_label": "第六章《工具 3 交接底料包》",
    },
    "tool3": {
        "key": "tool3",
        "order": 3,
        "badge": "第 3 层排雷",
        "short_name": "工具 3 · AB 变化窗口与双天花板",
        "title": "第 2 站工具 3 · AB 变化窗口与双天花板推演",
        "subtitle": "对应上限预期 5+（3–5 年押重注）｜约 4–5 分钟｜双波次 16 路宏观采数 + 双约束算账",
        "eta_text": "约 4–5 分钟",
        "requires_unlock": True,
        "output_var": "tool3_report",
        "primary_field": {
            "name": "tool2_handoff_pack",
            "label": "工具 2 第六章《工具 3 交接底料包》（跑完工具 2 可一键带入，也可手动粘贴）",
            "placeholder": "粘贴工具 2 报告第六章《工具 3 交接底料包》完整内容…",
            "max_length": 10000,
            "required": True,
            "rows": 8,
        },
        "secondary_field": {
            "name": "user_review_note",
            "label": "可选复核补充（如：限定地域、手动校准客单/转化率、团队规模、已有渠道筹码等）",
            "placeholder": "例如：主做长三角与线上全国，客单价拟定 4980 元…",
            "max_length": 1500,
            "required": False,
            "rows": 3,
        },
        "guide_url": "https://scn56ft587i4.feishu.cn/wiki/FZSWw9c0EiNIiUkMko9cy7B8nCf",
        "next_tool": None,
        "handoff_label": None,
    },
}

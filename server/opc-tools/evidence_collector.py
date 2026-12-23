#!/usr/bin/env python3
"""Pure-stdlib, Python 3.6 compatible multi-channel evidence collector for POST /opc/api/evidence-pack."""

import ast
import concurrent.futures
from datetime import datetime, timezone
import json
import os
import re
import secrets
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request

import config
import db

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"

MAX_TOTAL_ITEMS = 36

# Balanced base quota proportions across 5 channels (sums to 36 at default cap=36)
CHANNEL_BASE_QUOTAS: Dict[str, int] = {
    "bocha": 10,
    "xiaohongshu": 8,
    "wechat": 7,
    "douyin": 6,
    "tavily": 5,
}

# Anti-domination hard share caps per channel when >=2 channels are active
CHANNEL_MAX_SHARE: Dict[str, float] = {
    "bocha": 0.40,
    "xiaohongshu": 0.30,
    "wechat": 0.30,
    "douyin": 0.30,
    "tavily": 0.30,
}

STAGE_TITLES: Dict[int, str] = {
    1: "第1档｜预期1-2",
    2: "第2档｜预期3-4",
    3: "第3档｜上限5+",
}

STAGE_ANGLES: Dict[int, Tuple[str, str]] = {
    1: ("避坑 吐槽 真实体验 价格", "需求 痛点 怎么选"),
    2: ("竞品 报价 套餐 商业模式 复盘", "客单价 交付 获客 案例"),
    3: ("行业趋势 AI 替代 市场规模 天花板", "组织 合伙人 转型 增长"),
}

SOURCE_LABELS: Dict[str, str] = {
    "xiaohongshu": "小红书",
    "douyin": "抖音",
    "wechat": "微信",
    "bocha": "博查网页",
    "tavily": "全网深搜",
}

CHANNEL_LABELS: Dict[str, str] = {
    "bocha": "博查网页",
    "tavily": "全网深搜",
    "tikhub_xhs": "小红书",
    "tikhub_douyin": "抖音",
    "tikhub_wechat": "微信",
}

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CONTACT_RE = re.compile(
    r"(?i)(微信|vx|v信|微信号|加我v|加v|扣扣|qq)\s*[:：号是]?\s*[A-Za-z0-9_-]{5,24}"
)
_WHITESPACE_RE = re.compile(r"\s+")
_DATE_RE = re.compile(r"(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})")

_SPAM_EXACT_OR_SHORT: Set[str] = {
    "蹲", "蹲一个", "蹲蹲", "踢我", "踢踢", "求带", "私我", "私信我",
    "已私", "dd", "ddd", "666", "厉害", "学到了", "收藏了", "马住",
    "mark", "插眼", "哈哈", "哈哈哈", "真的吗", "求分享", "想要",
    "怎么买", "怎么联系", "看看", "打卡", "支持", "顶",
}

_AD_PATTERNS = re.compile(
    r"(?i)("
    r"主页看|看我主页|加我免费领|免费送资料|招代理|兼职日结|日入过千|日入过万|"
    r"私信发你|滴滴我|已回关|互粉|互赞|扫码进群|加v领|vx同号|加微领|"
    r"点击下方链接领取|限时免费领取|代理加盟招商|躺赚|无门槛月入|"
    r"源头厂家批发|一件代发加微|免费领课加|领取全套资料请私信|"
    r"加盟热线|免费咨询热线|全国招商|招商电话|客服热线|400-\d{3,4}-\d{3,4}|"
    r"详情请咨询|点击咨询官网|官网入口|百科seo|代写代发|软文推广|霸屏推广|全网推广|"
    r"免费领资料|免费领取资料|加微信领取|私信领取|评论区扣|扣1领取|扣666|诚招代理|诚邀加盟"
    r")"
)

_FRANCHISE_AD_PATTERNS = re.compile(
    r"(?i)("
    r"招商加盟|加盟费|加盟条件|加盟政策|加盟优势|加盟流程|加盟扶持|加盟支持|"
    r"品牌加盟|连锁加盟|整店输出|总部扶持|官网加盟|免费考察|预约考察|加盟哪家好|加盟多少钱"
    r")"
)

_DRIFT_PROXY_PATERNITY_RE = re.compile(
    r"(?i)(代理\s*ip|ip\s*代理|动态\s*ip|静态\s*ip|住宅\s*ip|独享\s*ip|高匿\s*ip|拨号\s*ip|换\s*ip\s*软件|爬虫\s*ip|"
    r"亲子鉴定|dna\s*鉴定|司法鉴定|隐私亲子鉴定|落户鉴定)"
)
_SEED_PROXY_PATERNITY_RE = re.compile(r"(?i)(代理\s*ip|ip\s*代理|住宅\s*ip|爬虫|亲子鉴定|dna|司法鉴定)")

_DRIFT_ONLINE_SCHOOL_SAAS_RE = re.compile(
    r"(?i)(网校系统|网校软件|知识付费系统|知识付费软件|知识付费平台搭建|在线教育系统开发|"
    r"网校搭建报价|小鹅通收费标准|小鹅通一年多少钱|创客匠人收费)"
)
_SEED_ONLINE_SCHOOL_SAAS_RE = re.compile(
    r"(?i)(网校|知识付费系统|知识付费软件|小鹅通|创客匠人|短书|saas|教育系统)"
)

_HASHTAG_RE = re.compile(r"#[^\s#]{1,32}")
_DOUYIN_FACT_RE = re.compile(r"(?:\d|元|块|万|折|坑|骗|退|贵|便宜|体验|报价|收费|成本|利润|转化|复购|获客|交付)")
_SNIPPET_PREFIX_RE = re.compile(r"^(?:(?:赞:\d+(?:/藏:\d+)?/评:\d+｜)|(?:【[^】]{1,40}】))+")
_PORTAL_ROOT_DOMAINS = (
    "sohu.com", "163.com", "toutiao.com", "sina.com.cn", "qq.com",
    "baidu.com", "ifeng.com", "jiameng.com", "3158.cn", "jmw.com.cn",
)
_GENERIC_SITE_TAGS: Set[str] = {
    "知乎", "36氪", "搜狐", "搜狐网", "网易", "今日头条", "头条", "百度",
    "百家号", "腾讯网", "新浪", "凤凰网", "行业一线复盘", "商业复盘",
}

_STOP_BIGRAMS: Set[str] = {
    "帮助", "解决", "问题", "服务", "产品", "公司", "企业", "个人", "用户",
    "客户", "如何", "怎么", "咨询", "方案", "方向", "商业", "模式", "提供",
    "面向", "全国", "上海", "北京", "深圳", "广州", "杭州", "成都", "武汉",
}

_TRACKING_PARAM_PREFIXES = ("utm_", "spm", "share_", "xsec_", "source", "from", "isappinstalled", "vd_source")


def scrub_text(text: Any) -> str:
    """Strip HTML tags, scrub PII (phone/email/WeChat/QQ), prevent raw dict/list leakage, and collapse whitespace."""
    if text is None:
        return ""
    if isinstance(text, dict):
        extracted = (
            text.get("title") or text.get("name") or text.get("text")
            or text.get("content") or text.get("desc") or ""
        )
        if not extracted or isinstance(extracted, (dict, list)):
            return ""
        text = extracted
    elif isinstance(text, list):
        parts = [scrub_text(x) for x in text if isinstance(x, (str, int, float))]
        text = " ".join(p for p in parts if p)
    s = _HTML_TAG_RE.sub(" ", str(text))
    s = _PHONE_RE.sub("[已脱敏手机号]", s)
    s = _EMAIL_RE.sub("[已脱敏邮箱]", s)
    s = _CONTACT_RE.sub(r"\1:[已脱敏账号]", s)
    s = _WHITESPACE_RE.sub(" ", s).strip()
    return s


def _parse_wechat_source(raw_src: Any) -> Tuple[str, str]:
    """Safely parse TikHub WeChat `source` field (dict, JSON/dict string, or plain string) into (title, YYYY-MM-DD)."""
    if raw_src is None or raw_src == "":
        return "", ""
    if isinstance(raw_src, dict):
        title = scrub_text(
            raw_src.get("title") or raw_src.get("name") or raw_src.get("account")
            or raw_src.get("nickname") or raw_src.get("author") or ""
        )
        dt_raw = (
            raw_src.get("dateTime") or raw_src.get("datetime") or raw_src.get("publish_time")
            or raw_src.get("time") or raw_src.get("date") or ""
        )
        return title, normalize_date(dt_raw)
    if isinstance(raw_src, list):
        for item in raw_src:
            t, d = _parse_wechat_source(item)
            if t or d:
                return t, d
        return "", ""
    s = str(raw_src).strip()
    if not s:
        return "", ""
    if s.startswith("{") and s.endswith("}"):
        parsed_dict: Any = None
        try:
            parsed_dict = json.loads(s)
        except Exception:
            try:
                parsed_dict = ast.literal_eval(s)
            except Exception:
                parsed_dict = None
        if isinstance(parsed_dict, dict):
            return _parse_wechat_source(parsed_dict)
        # Never leak raw dict repr into snippet even if malformed
        return "", normalize_date(s)
    return scrub_text(s), ""


def normalize_date(raw: Any) -> str:
    """Convert epoch timestamp (sec/ms) or date string into YYYY-MM-DD, or empty string."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        ts = float(raw)
        if ts > 1e12:
            ts = ts / 1000.0
        if 946684800 <= ts <= 2524608000:
            try:
                return datetime.fromtimestamp(ts + 8 * 3600, tz=timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                return ""
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if s.isdigit():
        try:
            return normalize_date(int(s))
        except Exception:
            return ""
    m = _DATE_RE.search(s)
    if m:
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 2000 <= y <= 2099 and 1 <= mo <= 12 and 1 <= d <= 31:
                return "%04d-%02d-%02d" % (y, mo, d)
        except Exception:
            return ""
    return ""


def normalize_url(url: Any) -> str:
    """Normalize HTTP(S) URL for deduplication (strip tracking query params & fragment)."""
    s = str(url or "").strip()
    if not s:
        return ""
    if s.startswith("http://"):
        s = "https://" + s[7:]
    if not (s.startswith("https://") or s.startswith("http://")):
        return ""
    try:
        parsed = urllib.parse.urlparse(s)
        host = (parsed.netloc or "").lower()
        if not host:
            return ""
        path = parsed.path or ""
        if path != "/" and path.endswith("/"):
            path = path[:-1]
        q_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        kept_q = []
        for k, v in q_pairs:
            kl = k.lower()
            if any(kl.startswith(pref) for pref in _TRACKING_PARAM_PREFIXES):
                continue
            kept_q.append((k, v))
        kept_q.sort()
        query = urllib.parse.urlencode(kept_q)
        return urllib.parse.urlunparse((parsed.scheme.lower(), host, path, "", query, ""))
    except Exception:
        return s


def _clean_public_url(url: Any) -> str:
    s = str(url or "").strip().strip("<>\"'")
    if not s:
        return ""
    s = _WHITESPACE_RE.sub("", s)
    if s.startswith("//"):
        s = "https:" + s
    elif s.startswith("http://"):
        s = "https://" + s[7:]
    if s.startswith("https://") or s.startswith("http://"):
        parsed = urllib.parse.urlparse(s)
        if parsed.netloc:
            return s[:500]
    return ""


def _core_alnum_cjk(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffa-z0-9]", "", (text or "").lower())


def _bigrams(core: str) -> Set[str]:
    if len(core) < 2:
        return {core} if core else set()
    return {core[i:i + 2] for i in range(len(core) - 1)}


def _jaccard_similarity(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a.intersection(b))
    if inter == 0:
        return 0.0
    union = len(a.union(b))
    return float(inter) / float(union) if union else 0.0


def is_ad_or_noise(title: str, snippet: str, allow_franchise: bool = False) -> bool:
    """Return True if an evidence candidate is empty, spam, franchise promo, or obvious ad/traffic-bait."""
    combined = ((title or "") + " " + (snippet or "")).strip()
    if not combined:
        return True
    core = _core_alnum_cjk(combined)
    if len(core) < 8:
        return True
    if core in _SPAM_EXACT_OR_SHORT:
        return True
    if _AD_PATTERNS.search(combined):
        return True
    if (not allow_franchise) and _FRANCHISE_AD_PATTERNS.search(combined):
        return True
    return False


def _is_semantic_drift(combined: str, seed_text: str) -> bool:
    """Block well-known off-topic semantic drift (e.g. proxy IP / paternity test / online-school SaaS)."""
    if not combined:
        return False
    seed = seed_text or ""
    if _DRIFT_PROXY_PATERNITY_RE.search(combined) and not _SEED_PROXY_PATERNITY_RE.search(seed):
        return True
    if _DRIFT_ONLINE_SCHOOL_SAAS_RE.search(combined) and not _SEED_ONLINE_SCHOOL_SAAS_RE.search(seed):
        return True
    return False


def _is_low_info_douyin(source: str, title: str, snippet: str) -> bool:
    """Detect Douyin items that are mostly #hashtags with <25 effective CJK chars and no price/fact signal."""
    if source != "douyin":
        return False
    body = _SNIPPET_PREFIX_RE.sub("", (snippet or "").strip())
    if not body:
        body = title or ""
    no_tags = _HASHTAG_RE.sub(" ", body)
    cjk_chars = re.findall(r"[\u4e00-\u9fff]", no_tags)
    if len(cjk_chars) < 25 and not _DOUYIN_FACT_RE.search(no_tags):
        return True
    return False


def _extract_domain_brand_keys(source: str, url: str, snippet: str) -> Tuple[str, str]:
    """Return (host_cap_key, brand_cap_key) to prevent a single portal/brand from dominating results."""
    host_key = ""
    if source in ("bocha", "tavily") and url:
        try:
            host = (urllib.parse.urlparse(url).netloc or "").lower()
            host = re.sub(r"^(?:www|m|wap)\.", "", host)
            for root in _PORTAL_ROOT_DOMAINS:
                if host == root or host.endswith("." + root):
                    host = root
                    break
            if host:
                host_key = "%s:%s" % (source, host)
        except Exception:
            host_key = ""

    brand_key = ""
    m = re.match(r"^【(?:来源：)?([^】]{2,30})】", (snippet or "").strip())
    if m:
        tag = m.group(1).strip()
        if tag and tag not in _GENERIC_SITE_TAGS:
            brand_key = "%s:%s" % (source, tag.lower())
    return host_key, brand_key


def _http_json(
    method: str,
    url: str,
    headers: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> Dict[str, Any]:
    if params:
        qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        sep = "&" if "?" in url else "?"
        url = "%s%s%s" % (url, sep, qs)
    data = None
    req_headers = {"User-Agent": UA, "Accept": "application/json"}
    req_headers.update(headers)
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method.upper())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}


def _build_topic_tokens(keywords: List[str], competitors: List[str], focus: str) -> Tuple[Set[str], Set[str]]:
    seed = " ".join(keywords + competitors + ([focus] if focus else []))
    cjk_runs = re.findall(r"[\u4e00-\u9fff]{2,}", seed)
    topic_bigrams: Set[str] = set()
    for run in cjk_runs:
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in _STOP_BIGRAMS:
                topic_bigrams.add(bg)
    eng_terms: Set[str] = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9+]{1,}", seed)}
    return topic_bigrams, eng_terms


def _relevance_score(text: str, topic_bigrams: Set[str], eng_terms: Set[str]) -> int:
    if not text:
        return 0
    low = text.lower()
    score = 0
    for bg in topic_bigrams:
        if bg in text:
            score += 2
    for ew in eng_terms:
        if ew in low:
            score += 2
    return score


_STAGE_SUFFIX_STRIP_RE = re.compile(
    r"\s*(?:痛点\s*避坑|收费\s*价格|竞品\s*报价|获客\s*交付|行业趋势\s*AI替代|市场规模\s*天花板)\s*$"
)
_AUTO_FOCUS_LABELS: Set[str] = {
    "起步痛点、买家吐槽与首单报价",
    "同桌竞品报价、获客渠道与交付放量",
    "行业趋势、18个月AI替代与规模天花板",
}


def _strip_stage_suffix(kw: str) -> str:
    s = str(kw or "").strip()
    if not s:
        return ""
    cleaned = _STAGE_SUFFIX_STRIP_RE.sub("", s).strip()
    return cleaned or s


def _extract_clean_user_focus(focus: str) -> str:
    """Return clean user-supplied custom focus only; ignore auto-generated '主方向：...｜聚焦：...' metadata."""
    foc = str(focus or "").strip()
    if not foc:
        return ""
    if foc.startswith("主方向：") or foc.startswith("主方向:") or ("｜聚焦：" in foc) or ("|聚焦:" in foc):
        return ""
    if foc in _AUTO_FOCUS_LABELS:
        return ""
    foc = re.sub(r"^(?:聚焦|补充聚焦)\s*[：:]\s*", "", foc).strip()
    if len(foc) > 20:
        parts = [p.strip() for p in re.split(r"[，,、。；;｜|\s]+", foc) if p.strip()]
        if parts and len(parts[0]) <= 20:
            return parts[0]
        return foc[:20].rstrip(" 的与及和")
    return foc


def _primary_short_kw(keywords: List[str], track_entity: str = "") -> str:
    te = str(track_entity or "").strip()
    if te:
        return te[:24]
    for kw in keywords:
        tok = _strip_stage_suffix(str(kw or "").strip())
        if tok:
            return tok[:24]
    return ""


def _build_channel_queries(
    stage: int,
    keywords: List[str],
    competitors: List[str],
    region: str,
    focus: str,
    track_entity: str = "",
) -> Dict[str, Any]:
    angle1, angle2 = STAGE_ANGLES.get(stage, STAGE_ANGLES[1])
    kw1 = keywords[0] if keywords else ""
    kw2 = keywords[1] if len(keywords) > 1 else ""
    core_entity = (track_entity or "").strip() or _strip_stage_suffix(kw1) or kw1
    kw2_clean = _strip_stage_suffix(kw2) if kw2 else ""
    reg = (region or "").strip()
    user_foc = _extract_clean_user_focus(focus)
    comp_str = " ".join(competitors[:2]).strip()

    # Bocha queries (1-2 clean Chinese web search queries: core entity + stage angle, never focus[:30] pollution)
    q1_parts = [core_entity]
    if reg and reg != "全国" and reg not in core_entity:
        q1_parts.append(reg)
    q1_parts.append(angle1)
    if user_foc and user_foc not in core_entity and user_foc not in angle1:
        q1_parts.append(user_foc)
    bocha_queries = [" ".join(p for p in q1_parts if p)]

    q2_seed = comp_str or (kw2_clean if (kw2_clean and kw2_clean != core_entity) else "")
    if q2_seed:
        q2_parts = [q2_seed]
        if comp_str and core_entity and core_entity not in comp_str:
            q2_parts.append(core_entity)
        q2_parts.append(angle2)
        bocha_queries.append(" ".join(p for p in q2_parts if p))
    else:
        bocha_queries.append(" ".join(p for p in (core_entity, angle2) if p))

    # Social short keyword for Xiaohongshu / Douyin / WeChat
    short_kw = _primary_short_kw(keywords, track_entity=core_entity)
    dy_kw = ("%s %s" % (short_kw, reg)).strip() if (reg and reg != "全国" and reg not in short_kw) else short_kw
    wx_kw = ("%s %s" % (short_kw, competitors[0])).strip() if competitors else short_kw

    # Tavily query (broad/overseas & structured web benchmark, clean without '主方向：' pollution)
    en_angle = {
        1: "pricing reviews pain points",
        2: "competitor pricing business model",
        3: "market trend AI disruption",
    }.get(stage, "pricing reviews pain points")
    tv_parts = [core_entity]
    if kw2_clean and kw2_clean != core_entity:
        tv_parts.append(kw2_clean)
    if comp_str:
        tv_parts.append(comp_str)
    if user_foc and user_foc not in core_entity:
        tv_parts.append(user_foc)
    tv_parts.append(en_angle)
    tavily_query = " ".join(p for p in tv_parts if p)

    return {
        "short_kw": short_kw,
        "dy_kw": dy_kw,
        "wx_kw": wx_kw,
        "bocha_queries": bocha_queries[:2],
        "tavily_query": tavily_query,
    }


def build_queries_used(
    stage: int,
    keywords: List[str],
    competitors: Optional[List[str]] = None,
    region: str = "",
    focus: str = "",
    track_entity: str = "",
) -> Dict[str, Any]:
    """Return transparent per-channel executed query dictionary for response traceability."""
    q = _build_channel_queries(
        stage=stage,
        keywords=keywords,
        competitors=competitors or [],
        region=region,
        focus=focus,
        track_entity=track_entity,
    )
    return {
        "bocha": q["bocha_queries"],
        "tavily": q["tavily_query"],
        "xiaohongshu": q["short_kw"],
        "douyin": q["dy_kw"],
        "wechat": q["wx_kw"],
    }


def _fetch_bocha(
    queries: List[str],
    timeout: int,
    topic_bigrams: Optional[Set[str]] = None,
    eng_terms: Optional[Set[str]] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    if not config.BOCHA_API_KEY:
        return False, []
    headers = {"Authorization": "Bearer %s" % config.BOCHA_API_KEY}
    items: List[Dict[str, Any]] = []
    any_ok = False
    for q in queries[:2]:
        try:
            res = _http_json(
                "POST",
                "https://api.bochaai.com/v1/web-search",
                headers=headers,
                json_body={"query": q, "freshness": "oneYear", "summary": True, "count": 12},
                timeout=timeout,
            )
            any_ok = True
            pages = (((res.get("data") or {}).get("webPages") or {}).get("value")) or []
            for p in pages[:12]:
                if not isinstance(p, dict):
                    continue
                title = scrub_text(p.get("name") or "")
                site = scrub_text(p.get("siteName") or "")
                snip = scrub_text(p.get("summary") or p.get("snippet") or "")
                combined = ("%s %s" % (title, snip)).strip()
                if (topic_bigrams or eng_terms) and _relevance_score(combined, topic_bigrams or set(), eng_terms or set()) == 0:
                    continue
                if site and snip and site not in snip[:24]:
                    snip = "【%s】%s" % (site, snip)
                url = _clean_public_url(p.get("url") or p.get("displayUrl") or "")
                pub = normalize_date(p.get("datePublished") or p.get("dateLastCrawled") or "")
                items.append({
                    "source": "bocha",
                    "title": title,
                    "url": url,
                    "snippet": snip,
                    "published_at": pub,
                    "engagement": 0,
                })
        except Exception:
            continue
    return any_ok, items


def _fetch_tikhub_xhs(short_kw: str, topic_bigrams: Set[str], eng_terms: Set[str], timeout: int) -> Tuple[bool, List[Dict[str, Any]]]:
    if not config.TIKHUB_API_KEY or not short_kw:
        return False, []
    headers = {"Authorization": "Bearer %s" % config.TIKHUB_API_KEY}
    items: List[Dict[str, Any]] = []
    any_ok = False

    # Primary: app_v2/search_images (live-verified in V2.3)
    raw_list: List[Any] = []
    try:
        res = _http_json(
            "GET",
            "%s/api/v1/xiaohongshu/app_v2/search_images" % config.TIKHUB_BASE_URL,
            headers=headers,
            params={"keyword": short_kw, "page": 1},
            timeout=timeout,
        )
        any_ok = True
        data_node = (res.get("data") or {}).get("data") if isinstance(res.get("data"), dict) else {}
        if isinstance(data_node, dict):
            raw_list = data_node.get("items") or data_node.get("noteList") or []
    except Exception:
        raw_list = []

    # Fallback: pgy/get_content_square
    if not raw_list:
        try:
            res2 = _http_json(
                "POST",
                "%s/api/v1/xiaohongshu/pgy/get_content_square" % config.TIKHUB_BASE_URL,
                headers=headers,
                json_body={"biz_type": 1, "page_num": 1, "page_size": 20, "search_word": short_kw},
                timeout=timeout,
            )
            any_ok = True
            data_node2 = (res2.get("data") or {}).get("data") if isinstance(res2.get("data"), dict) else {}
            if isinstance(data_node2, dict):
                raw_list = data_node2.get("noteList") or data_node2.get("items") or []
        except Exception:
            pass

    for entry in raw_list[:20]:
        if not isinstance(entry, dict):
            continue
        ni = entry.get("note_info") or entry.get("noteInfo") or entry
        if not isinstance(ni, dict):
            continue
        si = entry.get("share_info") if isinstance(entry.get("share_info"), dict) else {}
        title = scrub_text(ni.get("title") or "")
        desc = scrub_text(ni.get("desc") or si.get("content") or "")
        combined = ("%s %s" % (title, desc)).strip()
        if not combined:
            continue
        if (topic_bigrams or eng_terms) and _relevance_score(combined, topic_bigrams, eng_terms) == 0:
            continue
        nid = str(
            ni.get("note_id") or ni.get("noteId") or ni.get("id")
            or entry.get("note_id") or entry.get("noteId") or entry.get("id") or ""
        ).strip()
        raw_xhs_link = si.get("link") or si.get("url") or ni.get("note_url") or ni.get("url") or entry.get("url") or ""
        url = ("https://www.xiaohongshu.com/explore/%s" % nid) if nid else _clean_public_url(raw_xhs_link)
        lk = int(ni.get("liked_count") or ni.get("likeNum") or 0)
        fv = int(ni.get("collected_count") or ni.get("favNum") or 0)
        cm = int(ni.get("comments_count") or ni.get("cmtNum") or 0)
        pub = normalize_date(ni.get("time") or ni.get("create_time") or ni.get("publishTime") or "")
        stat_prefix = "赞:%d/藏:%d/评:%d" % (lk, fv, cm)
        snippet = ("%s｜%s" % (stat_prefix, desc)) if desc else ("%s｜%s" % (stat_prefix, title))
        items.append({
            "source": "xiaohongshu",
            "title": title or desc[:40],
            "url": url,
            "snippet": snippet,
            "published_at": pub,
            "engagement": lk + fv * 2 + cm * 3,
        })
    return any_ok, items


def _fetch_tikhub_douyin(
    dy_kw: str,
    timeout: int,
    topic_bigrams: Optional[Set[str]] = None,
    eng_terms: Optional[Set[str]] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    if not config.TIKHUB_API_KEY or not dy_kw:
        return False, []
    headers = {"Authorization": "Bearer %s" % config.TIKHUB_API_KEY}
    items: List[Dict[str, Any]] = []
    try:
        res = _http_json(
            "POST",
            "%s/api/v1/douyin/search/fetch_video_search_v2" % config.TIKHUB_BASE_URL,
            headers=headers,
            json_body={
                "keyword": dy_kw,
                "cursor": 0,
                "sort_type": "0",
                "publish_time": "0",
                "filter_duration": "0",
                "content_type": "0",
            },
            timeout=timeout,
        )
    except Exception:
        return False, []

    bdata = ((res.get("data") or {}).get("business_data")) or []
    for entry in bdata[:15]:
        if not isinstance(entry, dict):
            continue
        inner = entry.get("data") if isinstance(entry.get("data"), dict) else entry
        aw = inner.get("aweme_info") if isinstance(inner.get("aweme_info"), dict) else inner
        if not isinstance(aw, dict):
            continue
        desc = scrub_text(aw.get("desc") or "")
        if not desc:
            continue
        if (topic_bigrams or eng_terms) and _relevance_score(desc, topic_bigrams or set(), eng_terms or set()) == 0:
            continue
        aid = str(aw.get("aweme_id") or aw.get("item_id") or inner.get("aweme_id") or "").strip()
        dy_share = aw.get("share_info") if isinstance(aw.get("share_info"), dict) else {}
        raw_dy_link = aw.get("share_url") or dy_share.get("share_url") or aw.get("url") or ""
        url = ("https://www.douyin.com/video/%s" % aid) if aid else _clean_public_url(raw_dy_link)
        st = aw.get("statistics") if isinstance(aw.get("statistics"), dict) else {}
        digg = int(st.get("digg_count") or 0)
        cmt = int(st.get("comment_count") or 0)
        pub = normalize_date(aw.get("create_time") or "")
        items.append({
            "source": "douyin",
            "title": desc[:42],
            "url": url,
            "snippet": "赞:%d/评:%d｜%s" % (digg, cmt, desc),
            "published_at": pub,
            "engagement": digg + cmt * 3,
        })
    return True, items


def _fetch_tikhub_wechat(
    wx_kw: str,
    timeout: int,
    topic_bigrams: Optional[Set[str]] = None,
    eng_terms: Optional[Set[str]] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    if not config.TIKHUB_API_KEY or not wx_kw:
        return False, []
    headers = {"Authorization": "Bearer %s" % config.TIKHUB_API_KEY}
    items: List[Dict[str, Any]] = []
    try:
        res = _http_json(
            "POST",
            "%s/api/v1/wechat_search/v2/fetch_search" % config.TIKHUB_BASE_URL,
            headers=headers,
            json_body={"keyword": wx_kw, "business_type": "article", "offset": 0},
            timeout=timeout,
        )
    except Exception:
        return False, []

    wx_res = (res.get("data") or {}).get("results") or {}
    groups = wx_res.get("data") if isinstance(wx_res, dict) else []
    for grp in (groups or []):
        if not isinstance(grp, dict):
            continue
        for it in (grp.get("items") or [])[:12]:
            if not isinstance(it, dict):
                continue
            title = scrub_text(it.get("title") or "")
            desc = scrub_text(it.get("desc") or "")
            src_title, src_pub = _parse_wechat_source(it.get("source"))
            combined = ("%s %s" % (title, desc)).strip()
            if (topic_bigrams or eng_terms) and _relevance_score(combined, topic_bigrams or set(), eng_terms or set()) == 0:
                continue
            url = _clean_public_url(
                it.get("doc_url") or it.get("url") or it.get("link")
                or it.get("article_url") or it.get("content_url") or ""
            )
            pub = normalize_date(it.get("publish_time") or it.get("date") or it.get("time") or "") or src_pub
            if src_title and desc:
                snippet = "【来源：%s】%s" % (src_title, desc)
            elif src_title and title:
                snippet = "【来源：%s】%s" % (src_title, title)
            else:
                snippet = desc or title
            items.append({
                "source": "wechat",
                "title": title or desc[:42],
                "url": url,
                "snippet": snippet,
                "published_at": pub,
                "engagement": 0,
            })
            if len(items) >= 15:
                break
        if len(items) >= 15:
            break
    return True, items


def _fetch_tavily(
    query: str,
    timeout: int,
    topic_bigrams: Optional[Set[str]] = None,
    eng_terms: Optional[Set[str]] = None,
) -> Tuple[bool, List[Dict[str, Any]]]:
    if not config.TAVILY_API_KEY or not query:
        return False, []
    headers = {"Authorization": "Bearer %s" % config.TAVILY_API_KEY}
    items: List[Dict[str, Any]] = []
    try:
        res = _http_json(
            "POST",
            "https://api.tavily.com/search",
            headers=headers,
            json_body={
                "query": query,
                "search_depth": "basic",
                "max_results": 10,
                "include_answer": False,
            },
            timeout=timeout,
        )
    except Exception:
        return False, []

    for r in (res.get("results") or [])[:10]:
        if not isinstance(r, dict):
            continue
        title = scrub_text(r.get("title") or "")
        content = scrub_text(r.get("content") or "")
        combined = ("%s %s" % (title, content)).strip()
        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", combined))
        if cjk_count >= 6 and (topic_bigrams or eng_terms):
            if _relevance_score(combined, topic_bigrams or set(), eng_terms or set()) == 0:
                continue
        url = _clean_public_url(r.get("url") or "")
        pub = normalize_date(r.get("published_date") or "")
        items.append({
            "source": "tavily",
            "title": title or content[:42],
            "url": url,
            "snippet": content,
            "published_at": pub,
            "engagement": int(float(r.get("score") or 0.0) * 100),
        })
    return True, items


def _mock_channel_data(stage: int, keywords: List[str], competitors: List[str], region: str) -> Dict[str, Tuple[bool, List[Dict[str, Any]]]]:
    kw = keywords[0] if keywords else "一人公司"
    reg = region or "全国"
    comp = competitors[0] if competitors else "主流同行"
    today = db.bj_now()[:10]
    return {
        "bocha": (True, [
            {
                "source": "bocha",
                "title": "%s 真实客户评价与主流报价区间调研（%s）" % (kw, reg),
                "url": "https://www.zhihu.com/question/mock-bocha-1",
                "snippet": "【知乎】针对 %s 赛道的复盘：用户最在意交付周期透明与可验证案例，低价模板套餐复购率偏低。" % kw,
                "published_at": today,
                "engagement": 50,
            },
            {
                "source": "bocha",
                "title": "%s 与 %s 服务模式对比：踩坑点与续费原因" % (kw, comp),
                "url": "https://36kr.com/p/mock-bocha-2",
                "snippet": "【36氪】行业观察显示单兵交付在月接 12-15 单后容易遇到产能瓶颈，轻合伙人协作成为突破口。",
                "published_at": today,
                "engagement": 40,
            },
        ]),
        "tikhub_xhs": (True, [
            {
                "source": "xiaohongshu",
                "title": "做 %s 踩过的 3 个真实大坑，新手千万别直接交智商税" % kw,
                "url": "https://www.xiaohongshu.com/explore/mockxhs01",
                "snippet": "赞:326/藏:218/评:64｜花了几千块才发现，客户不是要一堆资料，而是要能立刻落地的实操辅导与结果对照。",
                "published_at": today,
                "engagement": 954,
            },
        ]),
        "tikhub_douyin": (True, [
            {
                "source": "douyin",
                "title": "%s 怎么定价才不卷低价？实测 3 套报价方案" % kw,
                "url": "https://www.douyin.com/video/mockdy01",
                "snippet": "赞:812/评:75｜评论区高频反馈：大家更愿意为先体验、后升级的阶梯方案买单。",
                "published_at": today,
                "engagement": 1037,
            },
        ]),
        "tikhub_wechat": (True, [
            {
                "source": "wechat",
                "title": "深度复盘：%s 赛道为什么 80%% 的人卡在第一单" % kw,
                "url": "https://mp.weixin.qq.com/s/mockwx01",
                "snippet": "【行业一线复盘】客群聚焦不清晰与交付过重是两大主因，先用轻量首单验证比盲目扩团队更稳。",
                "published_at": today,
                "engagement": 30,
            },
        ]),
        "tavily": (True, [
            {
                "source": "tavily",
                "title": "Productized %s benchmark: pricing tiers and retention lessons" % kw,
                "url": "https://www.indiehackers.com/post/mock-tavily-1",
                "snippet": "Solo founders report higher margins when bundling diagnostic entry offers with structured implementation sprints.",
                "published_at": today,
                "engagement": 80,
            },
        ]),
    }


def _clean_dedupe_rank(
    raw_items: List[Dict[str, Any]],
    topic_bigrams: Set[str],
    eng_terms: Set[str],
    max_items: int,
    seed_text: str = "",
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """Filter ads/franchise promos/drift, deduplicate URLs/titles/snippets, cap domains, and assign E01..En."""
    total_raw = len(raw_items)
    ad_filtered = 0
    deduped = 0
    allow_franchise = ("加盟" in (seed_text or "")) or ("招商" in (seed_text or ""))

    seen_urls: Set[str] = set()
    seen_fps: Set[str] = set()
    kept_title_bigrams: List[Set[str]] = []
    kept_snippet_bigrams: List[Set[str]] = []
    prelim: List[Dict[str, Any]] = []

    for raw in raw_items:
        source = str(raw.get("source") or "bocha").strip()
        title = scrub_text(raw.get("title") or "")
        snippet = scrub_text(raw.get("snippet") or "")
        url = _clean_public_url(raw.get("url") or "")
        pub = normalize_date(raw.get("published_at") or "")
        engagement = int(raw.get("engagement") or 0)

        combined = ("%s %s" % (title, snippet)).strip()
        if is_ad_or_noise(title, snippet, allow_franchise=allow_franchise) or _is_semantic_drift(combined, seed_text):
            ad_filtered += 1
            continue

        if not title:
            title = snippet[:48]
        if not snippet:
            snippet = title

        norm_u = normalize_url(url)
        if norm_u and norm_u in seen_urls:
            deduped += 1
            continue

        title_core = _core_alnum_cjk(title)
        fp = (title_core or _core_alnum_cjk(snippet))[:32]
        if not fp or fp in seen_fps:
            deduped += 1
            continue

        is_similar_dup = False
        cur_bg = _bigrams(title_core)
        if len(title_core) >= 8:
            for prev_bg in kept_title_bigrams:
                if _jaccard_similarity(cur_bg, prev_bg) >= 0.72:
                    is_similar_dup = True
                    break

        snip_body = _SNIPPET_PREFIX_RE.sub("", snippet).strip()
        snip_core = _core_alnum_cjk(snip_body)[:160]
        cur_snip_bg = _bigrams(snip_core) if len(snip_core) >= 24 else set()
        if (not is_similar_dup) and cur_snip_bg:
            for prev_sbg in kept_snippet_bigrams:
                if _jaccard_similarity(cur_snip_bg, prev_sbg) >= 0.75:
                    is_similar_dup = True
                    break

        if is_similar_dup:
            deduped += 1
            continue

        if norm_u:
            seen_urls.add(norm_u)
        seen_fps.add(fp)
        if len(title_core) >= 8:
            kept_title_bigrams.append(cur_bg)
        if cur_snip_bg:
            kept_snippet_bigrams.append(cur_snip_bg)

        rel = _relevance_score(combined, topic_bigrams, eng_terms)
        is_eng_tavily = (source == "tavily") and (len(re.findall(r"[\u4e00-\u9fff]", combined)) < 6)
        low_info = _is_low_info_douyin(source, title, snippet)
        host_key, brand_key = _extract_domain_brand_keys(source, url, snippet)

        prelim.append({
            "source": source,
            "title": title[:80],
            "url": url,
            "snippet": snippet[:260] + ("…" if len(snippet) > 260 else ""),
            "published_at": pub,
            "_rel": rel,
            "_is_eng_tavily": is_eng_tavily,
            "_low_info": low_info,
            "_host_key": host_key,
            "_brand_key": brand_key,
            "_engagement": engagement,
            "_snip_len": len(snippet),
        })

    # Intercept off-topic (rel == 0) Chinese items when topic tokens exist and same channel has relevant evidence
    has_topic = bool(topic_bigrams or eng_terms)
    source_has_rel: Dict[str, bool] = {}
    for c in prelim:
        if c["_rel"] > 0:
            source_has_rel[c["source"]] = True

    candidates: List[Dict[str, Any]] = []
    for c in prelim:
        if has_topic and c["_rel"] == 0 and (not c["_is_eng_tavily"]):
            if c["_low_info"] or source_has_rel.get(c["source"], False):
                ad_filtered += 1
                continue
        rel_tier = 2 if c["_rel"] > 0 else (1 if c["_is_eng_tavily"] else 0)
        c["_score"] = (
            rel_tier,
            0 if c["_low_info"] else 1,
            1 if c["url"] else 0,
            c["_rel"],
            c["_engagement"],
            c["_snip_len"],
        )
        candidates.append(c)

    # Channel-balanced two-pass selection up to max_items with per-host/per-brand cap (max 2)
    # and anti-domination per-channel quotas (Pass 1: base balanced quotas; Pass 2: backfill up to hard share cap)
    by_source: Dict[str, List[Dict[str, Any]]] = {}
    for c in candidates:
        by_source.setdefault(c["source"], []).append(c)
    for src_list in by_source.values():
        src_list.sort(key=lambda x: x["_score"], reverse=True)

    source_order = ["xiaohongshu", "douyin", "wechat", "bocha", "tavily"]
    for src in list(by_source.keys()):
        if src not in source_order:
            source_order.append(src)

    active_sources = [s for s in source_order if by_source.get(s)]
    cap = max(1, int(max_items))
    scale = float(cap) / float(MAX_TOTAL_ITEMS)

    base_limits: Dict[str, int] = {}
    hard_limits: Dict[str, int] = {}
    for src in source_order:
        base_q = CHANNEL_BASE_QUOTAS.get(src, 6)
        base_limits[src] = max(1, int(round(base_q * scale)))
        if len(active_sources) >= 2 and cap >= 10:
            share = CHANNEL_MAX_SHARE.get(src, 0.30)
            hard_limits[src] = min(cap, max(base_limits[src], int(round(cap * share))))
        else:
            hard_limits[src] = cap

    selected: List[Dict[str, Any]] = []
    idx_map = {s: 0 for s in source_order}
    src_counts: Dict[str, int] = {s: 0 for s in source_order}
    host_counts: Dict[str, int] = {}
    brand_counts: Dict[str, int] = {}
    max_per_host_brand = 2

    def _run_round_robin(limit_map: Dict[str, int]) -> None:
        while len(selected) < cap:
            progressed = False
            for src in source_order:
                if src_counts.get(src, 0) >= limit_map.get(src, cap):
                    continue
                arr = by_source.get(src) or []
                while idx_map[src] < len(arr):
                    cand = arr[idx_map[src]]
                    idx_map[src] += 1
                    hk = cand.get("_host_key") or ""
                    bk = cand.get("_brand_key") or ""
                    if hk and host_counts.get(hk, 0) >= max_per_host_brand:
                        continue
                    if bk and brand_counts.get(bk, 0) >= max_per_host_brand:
                        continue
                    if hk:
                        host_counts[hk] = host_counts.get(hk, 0) + 1
                    if bk:
                        brand_counts[bk] = brand_counts.get(bk, 0) + 1
                    selected.append(cand)
                    src_counts[src] = src_counts.get(src, 0) + 1
                    progressed = True
                    break
                if len(selected) >= cap:
                    break
            if not progressed:
                break

    # Pass 1: balanced base quota round-robin
    _run_round_robin(base_limits)
    # Pass 2: backfill shortfall from remaining high-SNR channels up to anti-domination hard cap
    if len(selected) < cap:
        _run_round_robin(hard_limits)

    items_out: List[Dict[str, Any]] = []
    source_distribution: Dict[str, int] = {}
    for i, item in enumerate(selected, 1):
        src = item["source"]
        source_distribution[src] = source_distribution.get(src, 0) + 1
        items_out.append({
            "id": "E%02d" % i,
            "source": src,
            "title": item["title"],
            "url": item["url"],
            "snippet": item["snippet"],
            "published_at": item["published_at"],
        })

    truncated_by_cap = max(0, len(candidates) - len(items_out))
    return items_out, {
        "total_raw": total_raw,
        "total_kept": len(items_out),
        "deduped": deduped,
        "ad_filtered": ad_filtered,
        "truncated_by_cap": truncated_by_cap,
        "source_distribution": source_distribution,
    }


def format_evidence_markdown(
    stage: int,
    keywords: List[str],
    competitors: List[str],
    region: str,
    focus: str,
    items: List[Dict[str, Any]],
    stats: Dict[str, Any],
    query_source: str = "manual",
) -> str:
    """Format cleaned evidence items into contract-compliant [E01] Markdown."""
    stage_label = STAGE_TITLES.get(stage, "第%d档" % stage)
    kw_text = "、".join(keywords)
    channels_ok_cn = "、".join(CHANNEL_LABELS.get(c, c) for c in (stats.get("channels_ok") or [])) or "无"
    channels_fail = stats.get("channels_failed") or []

    source_counts: Dict[str, int] = {}
    for it in items:
        s = it.get("source") or "bocha"
        source_counts[s] = source_counts.get(s, 0) + 1
    dist_parts = []
    for src in ("xiaohongshu", "douyin", "wechat", "bocha", "tavily"):
        if source_counts.get(src):
            dist_parts.append("%s %d 条" % (SOURCE_LABELS.get(src, src), source_counts[src]))
    for src, cnt in source_counts.items():
        if src not in ("xiaohongshu", "douyin", "wechat", "bocha", "tavily"):
            dist_parts.append("%s %d 条" % (src, cnt))

    kw_label = "自动拆解检索词" if query_source == "auto_split" else (
        "检索关键词（手动+3段话补全）" if query_source == "hybrid" else "检索关键词"
    )
    lines: List[str] = [
        "# 调研证据包（%s）" % stage_label,
        "",
        "- %s：%s" % (kw_label, kw_text),
    ]
    if competitors:
        lines.append("- 指定竞品：%s" % "、".join(competitors))
    if region:
        lines.append("- 地域范围：%s" % region)
    if focus:
        lines.append("- 补充聚焦：%s" % focus)
    trunc_n = int(stats.get("truncated_by_cap") or 0)
    trunc_part = ("，封顶截断 %d 条" % trunc_n) if trunc_n > 0 else ""
    lines.append(
        "- 有效证据：%d 条（已去重与去广告；原始 %d 条，去重 %d 条，过滤广告/低质 %d 条%s）"
        % (
            int(stats.get("total_kept") or 0),
            int(stats.get("total_raw") or 0),
            int(stats.get("deduped") or 0),
            int(stats.get("ad_filtered") or 0),
            trunc_part,
        )
    )
    lines.append("- 覆盖通道：%s" % channels_ok_cn)
    if channels_fail:
        fail_cn = "、".join(CHANNEL_LABELS.get(c, c) for c in channels_fail)
        lines.append("- 降级跳过通道：%s（其余通道已正常补位）" % fail_cn)

    lines.extend([
        "",
        "## 一、检索摘要",
        "- 来源分布：%s" % ("｜".join(dist_parts) if dist_parts else "无"),
        "- 使用说明：后续分析引用事实时请直接标注 `[E01]`、`[E02]` 等编号，并尽量原样保留对应直达链接以便点击核验；未出现在本证据包中的个人情况或推算请标明「学员自述/假设」。",
        "",
        "## 二、标准化证据清单",
        "",
    ])

    for it in items:
        src_cn = SOURCE_LABELS.get(it.get("source", ""), it.get("source", "网页"))
        pub_str = it.get("published_at") or "未标注"
        url_str = it.get("url") or "无原文链接"
        lines.append("### [%s] %s" % (it["id"], it["title"]))
        lines.append("- 来源：%s" % src_cn)
        lines.append("- 时间：%s" % pub_str)
        lines.append("- 链接：%s" % url_str)
        lines.append("- 摘要：%s" % it["snippet"])
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def generate_request_id() -> str:
    date_part = db.bj_now()[:10].replace("-", "")
    return "ep_%s_%s" % (date_part, secrets.token_hex(3))


def collect_evidence_pack(
    stage: int,
    keywords: List[str],
    competitors: Optional[List[str]] = None,
    region: str = "",
    focus: str = "",
    max_items: Optional[int] = None,
    channel_runners: Optional[Dict[str, Callable[[], Tuple[bool, List[Dict[str, Any]]]]]] = None,
    query_source: str = "manual",
    track_entity: str = "",
) -> Dict[str, Any]:
    """
    Collect, clean, deduplicate, and format multi-channel evidence for POST /opc/api/evidence-pack.
    Single-channel failures/timeouts degrade gracefully without failing the whole request.
    """
    t0 = time.time()
    comps = competitors or []
    if max_items is not None:
        cap = max(1, int(max_items))
    else:
        env_raw = os.environ.get("OPC_EVIDENCE_MAX_ITEMS", "").strip()
        if env_raw:
            try:
                cap = max(1, int(env_raw))
            except ValueError:
                cap = MAX_TOTAL_ITEMS
        else:
            cap = MAX_TOTAL_ITEMS
    timeout = config.EVIDENCE_CHANNEL_TIMEOUT
    topic_bigrams, eng_terms = _build_topic_tokens(keywords, comps, focus)
    queries = _build_channel_queries(stage, keywords, comps, region, focus, track_entity=track_entity)
    queries_used: Dict[str, Any] = {
        "bocha": queries["bocha_queries"],
        "tavily": queries["tavily_query"],
        "xiaohongshu": queries["short_kw"],
        "douyin": queries["dy_kw"],
        "wechat": queries["wx_kw"],
    }

    channel_results: Dict[str, Tuple[bool, List[Dict[str, Any]]]] = {}

    if channel_runners is not None:
        runners = channel_runners
    elif config.EVIDENCE_MOCK_MODE:
        channel_results = _mock_channel_data(stage, keywords, comps, region)
        runners = {}
    else:
        runners = {
            "bocha": lambda: _fetch_bocha(queries["bocha_queries"], timeout, topic_bigrams, eng_terms),
            "tavily": lambda: _fetch_tavily(queries["tavily_query"], timeout, topic_bigrams, eng_terms),
            "tikhub_xhs": lambda: _fetch_tikhub_xhs(queries["short_kw"], topic_bigrams, eng_terms, timeout),
            "tikhub_douyin": lambda: _fetch_tikhub_douyin(queries["dy_kw"], timeout, topic_bigrams, eng_terms),
            "tikhub_wechat": lambda: _fetch_tikhub_wechat(queries["wx_kw"], timeout, topic_bigrams, eng_terms),
        }

    if runners:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(runners))) as pool:
            future_map = {pool.submit(fn): name for name, fn in runners.items()}
            overall_timeout = max(5, timeout + 6)
            done, not_done = concurrent.futures.wait(future_map.keys(), timeout=overall_timeout)
            for fut in done:
                cname = future_map[fut]
                try:
                    ok_flag, raw_list = fut.result()
                    channel_results[cname] = (bool(ok_flag), list(raw_list or []))
                except Exception:
                    channel_results[cname] = (False, [])
            for fut in not_done:
                cname = future_map[fut]
                fut.cancel()
                channel_results[cname] = (False, [])

    channel_order = ["bocha", "tavily", "tikhub_xhs", "tikhub_douyin", "tikhub_wechat"]
    for cname in channel_results.keys():
        if cname not in channel_order:
            channel_order.append(cname)

    channels_ok: List[str] = []
    channels_failed: List[str] = []
    raw_items: List[Dict[str, Any]] = []

    for cname in channel_order:
        if cname not in channel_results:
            continue
        ok_flag, c_items = channel_results[cname]
        if ok_flag and c_items:
            channels_ok.append(cname)
            raw_items.extend(c_items)
        else:
            channels_failed.append(cname)

    seed_text = " ".join(keywords + comps + ([focus] if focus else []))
    items, counts = _clean_dedupe_rank(raw_items, topic_bigrams, eng_terms, cap, seed_text=seed_text)
    stats: Dict[str, Any] = {
        "total_raw": counts["total_raw"],
        "total_kept": counts["total_kept"],
        "deduped": counts["deduped"],
        "ad_filtered": counts["ad_filtered"],
        "truncated_by_cap": counts["truncated_by_cap"],
        "max_items_cap": cap,
        "source_distribution": counts["source_distribution"],
        "channels_ok": channels_ok,
        "channels_failed": channels_failed,
    }
    evidence_md = (
        format_evidence_markdown(stage, keywords, comps, region, focus, items, stats, query_source=query_source)
        if items
        else ""
    )
    elapsed = round(time.time() - t0, 2)
    return {
        "items": items,
        "stats": stats,
        "evidence_md": evidence_md,
        "elapsed_seconds": elapsed,
        "queries_used": queries_used,
    }

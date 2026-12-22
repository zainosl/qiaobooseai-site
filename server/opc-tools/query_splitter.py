#!/usr/bin/env python3
"""Two-layer Chinese business query splitter for Lesson 1 3-paragraph student input.

Strict Python 3.6 compatibility & zero third-party pip dependencies:
- Layer 1 (optional): lightweight OpenAI-compatible LLM splitter (<=4s timeout),
  enabled only when OPC_SPLIT_LLM_URL + OPC_SPLIT_LLM_KEY + OPC_SPLIT_LLM_MODEL are configured.
  Any timeout/error falls back silently to Layer 2.
- Layer 2 (primary deterministic engine): parses Lesson 1 Module 1/2/3 & free-text input,
  strips redlines/liabilities/exclusions, eliminates generic drift words (e.g. 一人公司/OPC/陪跑),
  resolves numbered selected directions, extracts concrete domain phrases, region, and competitors,
  and synthesizes 3-5 clean, stage-weighted Chinese search queries (4-16 chars each).
"""

import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.request

import config

MAX_STAGE1_CHARS = 12000

STAGE_FOCUS_LABELS: Dict[int, str] = {
    1: "起步痛点、买家吐槽与首单报价",
    2: "同桌竞品报价、获客渠道与交付放量",
    3: "行业趋势、18个月AI替代与规模天花板",
}

STAGE_SUFFIX_PAIRS: Dict[int, Tuple[str, str]] = {
    1: ("痛点 避坑", "收费 价格"),
    2: ("竞品 报价", "获客 交付"),
    3: ("行业趋势 AI替代", "市场规模 天花板"),
}

# Known Chinese & overseas market regions (ordered longer-first for exact matching)
KNOWN_REGIONS: Tuple[str, ...] = (
    "长三角", "珠三角", "大湾区", "京津冀", "内蒙古", "黑龙江", "东南亚",
    "内蒙", "北京", "上海", "深圳", "广州", "杭州", "成都", "武汉", "南京",
    "苏州", "重庆", "天津", "西安", "长沙", "郑州", "青岛", "厦门", "宁波",
    "东莞", "佛山", "合肥", "福州", "济南", "沈阳", "大连", "昆明", "贵阳",
    "广东", "浙江", "江苏", "山东", "四川", "福建", "河南", "湖北", "湖南",
    "河北", "安徽", "陕西", "辽宁", "云南", "广西", "山西", "江西", "海南",
    "台湾", "香港", "澳门", "海外", "欧美", "欧洲", "北美", "美国", "日本",
    "韩国", "新加坡", "中东", "澳洲", "拉美",
)

# High-drift / banned generic words that must NEVER dominate or pollute search queries
DRIFT_WORDS: Tuple[str, ...] = (
    "一人公司", "超级个体", "自由职业", "OPC", "opc",
    "全流程陪跑指导", "阶段性陪跑", "实战陪跑", "私教陪跑", "阶段陪跑", "陪跑指导", "陪跑顾问", "陪跑",
    "公司法", "工商注册", "审计", "商业模式", "副业", "想做", "变现",
    "第1站", "第2站", "第一站", "第二站", "第1课", "第一课", "第1关", "第一关",
    "模块1", "模块2", "模块3", "模块一", "模块二", "模块三",
    "作品型", "成就型", "生活型", "体验型", "内向立锚", "方向加减",
    "一页方向卡", "方向卡", "现金牛", "放大资产", "储备潜力资产", "储备潜力",
    "核心通用能力", "能力负债", "硬红线", "商业预期", "外部商业预期定位",
    "知识与方法论资产", "个人品牌与内容IP资产", "个人品牌与内容IP", "个人品牌与IP",
    "内容IP资产", "方法论资产", "长期资产", "复利资产", "知识资产", "工作流资产",
    "诊断工具包", "标准化检查表", "方法论产品", "知识产品", "轻咨询",
    "中高客单", "低频次", "重判断", "轻交付", "轻诊断入口", "两小时书面交付",
    "轻诊断", "结构化交付", "中等信任", "可复用模板", "可复用", "短周期",
    "有边界", "能留下作品的产品", "陪伴用户拿结果的产品", "拿结果",
    "人生红点", "内核发动机", "终局预期", "业务终局预期", "目标下限", "目标上限",
    "AI原生精品工作室", "精品工作室", "小规模标准化", "细分头部", "全职个体",
    "工作室", "低成本", "从0到1", "从 0 到 1",
    "首个独立付费闭环待补", "独立付费闭环待补", "付费闭环待补", "付费闭环", "最强储备",
    "机构增值服务化", "增值服务化", "一次性报告", "一次性方案", "线上解读", "满意后付费",
)

# Generic filler phrases that carry zero concrete industry signal on their own
GENERIC_ONLY_PHRASES: Set[str] = {
    "效率问题", "现实问题", "这类问题", "类似问题", "同类问题", "最小闭环",
    "长期坚持", "时间自主", "经济独立", "价值交付", "知识资产化", "经验资产化",
    "经验复利", "商业实战", "专业生态", "共创生态", "结构诊断", "问题发现",
    "判据能力", "判断服务", "乱局诊断", "梳理者", "操盘者", "军师", "顾问",
    "教练", "课程", "咨询", "软件", "工具", "平台", "系统", "内容", "社群",
    "有单", "已提醒", "在进行", "已过此关", "完美第一关", "开始第二关",
    "已完成模块1", "找自己喜欢做擅长做的方向", "持续验证迭代", "选好细分赛道",
    "流程托管", "模糊地带", "高耗模式", "小微经营问题", "落地型操盘者",
    "底层原则和方法", "行动计划", "逐处验收", "可复现的人", "可判断",
    "重选", "各种调整", "跑完啦", "在线", "线上", "线下", "全国", "稳定",
    "结构化方案", "对人洞察", "写作表达", "人机协作工作流", "运营支持公司",
    "内容号做入口", "公开监督", "解决方案", "关键假设清单", "立规则", "造世界",
    "有数据没方向", "把事谈成", "能跑起来", "看不清真问题", "经验散着落不了地",
    "重复劳动多", "数据对不上", "秩序乱", "流程乱", "诊断型", "落地型",
    "体验型", "实战型", "经验复利主编", "主编", "内容号做入口与公开监督",
    "AI工具", "专属AI", "AI工具与", "运营社群能力", "中小组织里秩序乱",
    "个人及行业判断系统", "机制设计与内容生产能力", "知识库与自动化工作流",
    "咨询课程", "有方向",
    # M2 vague problem/capability descriptions & bare template nouns
    "信息乱", "信息多", "判断少", "风险看不清时", "风险看不清", "杂乱现状",
    "杂乱现状根据结果贴合实际落地", "贴合实际落地", "根据结果贴合实际落地",
    "看不清", "理不清", "落不了地", "没方向", "没头绪", "缺判断", "缺方法",
    "缺体系", "无从下手", "一头雾水", "付费闭环", "付费闭环待补", "待补",
    "最强储备", "个人品牌", "个人品牌与IP", "内容IP", "体验课", "知识付费",
    "个人IP", "个人诊断", "诊断", "体检", "规划", "私教", "小班", "培训",
    "方案", "报告", "工具包", "标准件", "方法论", "试错规划", "课程培训",
    "线上诊断", "书面交付", "书面判断", "方向卡", "一页方向卡",
}

# Bare action/carrier terms that lose domain meaning when detached from audience/industry
_TOO_GENERIC_STANDALONE: Set[str] = {
    "体验课", "试错规划", "体验规划", "知识付费", "课程培训", "实战课程",
    "个人IP", "个人诊断", "诊断", "体检", "规划", "咨询", "课程", "培训",
    "私教", "方案", "报告", "工具", "工具包", "服务", "产品", "平台", "系统",
    "社群", "内容", "小班", "指导", "辅导", "梳理", "方法论", "标准件", "工作流",
}

_STAGE_INTENT_TOKENS: Set[str] = {
    "痛点", "避坑", "收费", "价格", "竞品", "报价", "获客", "交付",
    "行业趋势", "AI替代", "市场规模", "天花板",
}

_DATE_TIME_RE = re.compile(r"20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}:\d{2})?")
_EMOJI_TAG_RE = re.compile(r"\[(?:愉快|微笑|握手|加油|玫瑰|拥抱|呲牙|偷笑|赞|强|OK|已脱敏)\]")
_AT_MENTION_RE = re.compile(r"@[^\s，。,；;！？!?]+")
_BOOK_TITLE_RE = re.compile(r"《[^《》]{1,20}》")
_PAREN_ANY_RE = re.compile(r"[（(][^（）()]{1,80}[）)]")
_INLINE_NEG_RE = re.compile(
    r"(?:绝不|坚决不|不做|不接|不碰|不卖|不提供|不靠|不服务|不以|不牺牲|不熬夜|不贩卖|不骗人|不夸大|不割|不噶|拒绝|排除|避开)[^，。；;、\n】）]{1,32}"
)
_CONVERSATIONAL_NOISE_RE = re.compile(
    r"(?:目前只在|不知道|不知如何|不太符合|周末才有空|没按|稍微排了|打算试试|自己都有点懵|"
    r"两个方向|只能选一个|怎么砍|如何变成|落不了地|能拓展到|释放出来|找几个合作|"
    r"让角色自己|腾出手来|拿到了些许|先把家顾好|给老婆孩子|十年后还立得住|看不清真问题|"
    r"有数据没方向|有稿子不知|每次做出来都不一样|从\s*0\s*到\s*1|两根杠杆|不随人走|不随退休|"
    r"让你信服|把事谈|把题定对|动手之前|事情变成|变成可判断|理清的梳理者|理成可执行|"
    r"做入口与公开监督|建立信任与谈判|拿资源|企划负责人|经验复利|从哪儿来|从哪来|再也没有链接|再无链接|"
    r"AI工具与|专属AI|写作表达与|重复劳动多的|解决方案与关键|"
    r"杂乱现状|根据结果|贴合实际|信息乱|信息多|判断少|风险看不清|一次接触讲透|复杂信息文字化|"
    r"把复杂事做成|写成别人看得懂|把散乱材料|理成能拍板|定一票否决|总结经验形成|"
    r"让AI按想法|按想法干活|把AI产出变成|可控交付|付费闭环待补|单次购买后)"
)


def _clean_raw_input(text: str) -> str:
    s = str(text or "")[:MAX_STAGE1_CHARS]
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = _EMOJI_TAG_RE.sub(" ", s)
    s = _AT_MENTION_RE.sub(" ", s)
    s = _DATE_TIME_RE.sub(" ", s)
    for cut_marker in ("【方向一好案例收集】", "♥，案主提示词", "♥,案主提示词"):
        idx = s.find(cut_marker)
        if idx > 80:
            s = s[:idx]
    s = re.sub(r"_+", " ", s)
    return s.strip()


def _extract_and_strip_exclusions(text: str) -> Tuple[str, Set[str]]:
    """Remove redline/liability/negative sections and collect excluded terms."""
    excluded_chunks: List[str] = []

    def _collect(m: Any) -> str:
        chunk = (m.group(1) or m.group(2) or "").strip()
        if chunk:
            excluded_chunks.append(chunk)
        return "。"

    cleaned = re.sub(
        r"(?:我绝不能踩的硬红线|绝不能踩的硬红线|硬红线|红线)[^：:【\n]{0,8}[：:]?\s*(?:【([^】]*)】|([^\n。；;]*))",
        _collect,
        text,
    )
    cleaned = re.sub(
        r"(?:我要避开的能力负债|要避开的能力负债|避开的能力负债|能力负债)[^：:【\n]{0,8}[：:]?\s*(?:【([^】]*)】|([^\n。；;]*))",
        _collect,
        cleaned,
    )

    def _collect_inline(m: Any) -> str:
        excluded_chunks.append(m.group(0))
        return "，"

    cleaned = _INLINE_NEG_RE.sub(_collect_inline, cleaned)

    excluded_terms: Set[str] = set()
    for ch in excluded_chunks:
        for seg in re.split(r"[，,、。；;：:/／|｜\s]+", ch):
            seg = re.sub(
                r"^(?:绝不|坚决不|不做|不接|不碰|不卖|不提供|不靠|不服务|不以|不牺牲|不熬夜|不贩卖|拒绝|排除|避开|依托|无边界|不筛选|过度依赖|无法沉淀和规模化的)",
                "",
                seg,
            ).strip()
            if 2 <= len(seg) <= 12:
                excluded_terms.add(seg)
                for kw in ("代运营", "对赌", "货盘", "分销", "软件研发", "写代码", "苦力外包", "驻场", "情绪调解", "陪聊", "政府类项目"):
                    if kw in seg:
                        excluded_terms.add(kw)
    return cleaned, excluded_terms


def _parse_candidates(text: str) -> Dict[str, str]:
    """Extract numbered candidate directions from Module 3."""
    candidates: Dict[str, str] = {}
    m = re.search(
        r"(?:有意向且(?:有|值得验证)真实需求的方向是|候选方向|备选方向)[：:\s]*([\s\S]{4,1200}?)(?=最终(?:我先)?选择|$)",
        text,
    )
    if not m:
        return candidates
    block = m.group(1).strip()
    parts = re.split(r"(?:^|[\n；;。]|\s*[-–—]\s*)(?=(?:方向\s*)?[1-9]\s*[.、:：])", block)
    for part in parts:
        pm = re.match(r"^\s*(?:方向\s*)?([1-9])\s*[.、:：]\s*(.+)", part.strip(), flags=re.DOTALL)
        if pm:
            num = pm.group(1)
            val = re.sub(r"\s+", " ", pm.group(2)).strip().rstrip("；;。，,- ")
            if val:
                candidates[num] = val
    if len(candidates) <= 1:
        inline_matches = list(re.finditer(r"(?:方向\s*)?([1-9])\s*[.、:：]\s*", block))
        if len(inline_matches) >= 2:
            candidates = {}
            for i, im in enumerate(inline_matches):
                start = im.end()
                end = inline_matches[i + 1].start() if i + 1 < len(inline_matches) else len(block)
                val = re.sub(r"\s+", " ", block[start:end]).strip().rstrip("；;。，,- ")
                if val:
                    candidates[im.group(1)] = val
    return candidates


def _extract_selected_direction(text: str, candidates: Dict[str, str]) -> str:
    """Extract the student's explicitly chosen primary direction and resolve numbered/short refs."""
    selected = ""
    for pat in (
        r"最终(?:我先|先)?选择\s*[【\[]\s*([^】\]]+?)\s*[】\]]",
        r"最终(?:我先|先)?选择[：:]\s*([^\n。；;]+)",
        r"(?:主选方向|锁定方向|选定方向)[：:]\s*(?:【([^】]+)】|([^\n。；;]+))",
    ):
        m = re.search(pat, text)
        if m:
            selected = (m.group(1) or (m.group(2) if m.lastindex and m.lastindex >= 2 else "") or "").strip()
            break
    if not selected:
        return ""

    num_only = re.fullmatch(r"(?:方向\s*)?([1-9])\s*", selected)
    if num_only:
        return candidates.get(num_only.group(1), "")

    selected = re.sub(r"^(?:方向\s*)?[1-9]\s*[：:.、]\s*", "", selected).strip()

    sel_compact = re.sub(r"\s+", "", selected)
    if len(sel_compact) <= 12 and candidates:
        for cand in candidates.values():
            cand_compact = re.sub(r"\s+", "", cand)
            if sel_compact and sel_compact in cand_compact and len(cand_compact) > len(sel_compact):
                return cand
    return selected


def _extract_slot(text: str, patterns: Tuple[str, ...]) -> List[str]:
    out: List[str] = []
    for pat in patterns:
        for m in re.finditer(pat, text):
            val = (m.group(1) or "").strip()
            if val and val not in out:
                out.append(val)
    return out


def _strip_drift_and_noise(phrase: str) -> str:
    s = str(phrase or "").strip()
    s = _PAREN_ANY_RE.sub(" ", s)
    # Strip self-coined project / book / course titles like 《拾光集》 when concrete text remains
    if _BOOK_TITLE_RE.search(s):
        without_book = _BOOK_TITLE_RE.sub(" ", s)
        rem_core = re.sub(r"[【】\[\]「」『』“”\"'()（）\s，,。；;：:、\-—~]", "", without_book)
        if len(rem_core) >= 3:
            s = without_book
    s = re.sub(r"[【】\[\]《》「」『』“”\"'()（）]", " ", s)
    s = re.sub(r"^[①②③④⑤⑥⑦⑧⑨⑩\d]+[、.．:：\s]*", "", s)
    s = re.sub(r"^(?:第[一二三四五六七八1-8]阶段|阶段\s*[1-8]|方向\s*[1-9][：:.、]?)\s*", "", s)
    for dw in sorted(DRIFT_WORDS, key=len, reverse=True):
        if dw in s:
            s = s.replace(dw, " ")
    # Normalize "AI 工作流" -> "AI工作流", "个人 IP" -> "个人IP"
    s = re.sub(r"\b(AI|IP|B2B|B2C|ToB|ToC)\s+([\u4e00-\u9fff])", r"\1\2", s, flags=re.IGNORECASE)
    s = re.sub(r"([\u4e00-\u9fff])\s+(AI|IP)\b", r"\1\2", s, flags=re.IGNORECASE)
    # Strip weak verb/template prefixes & suffixes
    s = re.sub(
        r"^(?:我想|我要|我的|目前|现在|打算|希望|能够|可以|主要|优先|专门|正在|已经跑通的|已经|跑通的|"
        r"个人版|轻量版|标准版|定制版|初级版|进阶版|围绕|聚焦|基于|结合|依托|利用|借助|"
        r"帮人把|把|帮|帮助|针对|面向|关于|如何|怎么|通过|实现|成为|拥有|打造|做好|做|给|"
        r"以.*?为单元的|由.*?长出来的|我自己的|自己)\s*",
        "",
        s,
    )
    s = re.sub(r"^(?:已经跑通的|跑通的)\s*", "", s)
    s = re.sub(
        r"(?:的方向|这一方向|这个方向|这一类现实问题|这类现实问题|这类问题|这一类问题|等现实问题|等问题|"
        r"有真实订单|在学又是趋势|怎么砍|只能选一个|作为接下来.*|并后期进行|后期进行|"
        r"机构增值服务化|增值服务化|服务化|及私教|私教|"
        r"降低运营成本|提升经营效率|提升.*?活跃度|实现.*?交付|帮助企业降低.*|产线)$",
        "",
        s,
    )
    # Collapse repeated adjacent tokens like "AI AI" or "裂变裂变"
    s = re.sub(r"([\u4e00-\u9fff]{2,4})\1+", r"\1", s)
    s = re.sub(r"\b(AI|IP)\s*\1\b", r"\1", s, flags=re.IGNORECASE)
    s = re.sub(r"[\s·•・|｜/／+＋&＆:：]+", " ", s)
    s = s.strip(" ，,。；;：:、-—~")
    s = re.sub(r"(?:\s*[及与和的了])+$", "", s).strip()
    return s


_SAAS_SCHOOL_INTENT_RE = re.compile(r"网校|知识付费系统|知识付费软件|SaaS|软件系统|平台开发|小鹅通|创客匠人")
_CREATOR_IP_CONTEXT_RE = re.compile(r"自媒体|博主|私域|变现|起号|获客|流量|抖音|小红书|公众号|视频号|内容打造|账号")


def _disambiguate_phrase(phrase: str, full_context: str = "") -> str:
    """Prevent search semantic drift on ambiguous Chinese terms (e.g. 个人IP -> 代理IP/亲子鉴定, 知识付费 -> 网校软件)."""
    s = re.sub(r"\s+", " ", str(phrase or "")).strip()
    if not s:
        return ""
    ctx = "%s %s" % (s, full_context or "")

    # 1. Domain + 知识付费 -> Domain + 课程培训 (avoids online-school SaaS software pricing drift)
    if "知识付费" in s and not _SAAS_SCHOOL_INTENT_RE.search(ctx):
        prefix = s.replace("知识付费", "").strip(" 的与及和")
        if len(re.sub(r"\s+", "", prefix)) >= 2:
            s = "%s 课程培训" % prefix
        else:
            return ""

    # 2. Ambiguous 个人IP without creator/marketing context -> 自媒体个人IP (avoids 代理IP / 亲子鉴定 drift)
    if re.search(r"个人\s*IP", s, flags=re.IGNORECASE):
        if not _CREATOR_IP_CONTEXT_RE.search(s):
            s = re.sub(r"个人\s*IP", "自媒体个人IP", s, flags=re.IGNORECASE)
            if "诊断" in s and "账号诊断" not in s and len(s) <= 10:
                s = s.replace("诊断", "账号诊断") if len(s) <= 8 else s

    # 3. Bare 个人诊断 / 个人体检 without domain context -> avoid medical/paternity drift
    compact_now = re.sub(r"\s+", "", s)
    if compact_now in ("个人诊断", "个人体检", "IP诊断", "IP变现", "IP咨询"):
        return ""

    return re.sub(r"\s+", " ", s).strip()


def _compact_len(s: str) -> int:
    return len(re.sub(r"\s+", "", s))


def _contains_excluded(phrase: str, excluded_terms: Set[str]) -> bool:
    compact = re.sub(r"\s+", "", phrase)
    for ex in excluded_terms:
        if len(ex) >= 2 and ex in compact:
            return True
    return False


def _is_meaningful_phrase(phrase: str, excluded_terms: Set[str]) -> bool:
    if not phrase:
        return False
    if _CONVERSATIONAL_NOISE_RE.search(phrase):
        return False
    compact = re.sub(r"\s+", "", phrase)
    if len(compact) < 3 or len(compact) > 18:
        return False
    if compact in GENERIC_ONLY_PHRASES:
        return False
    if _contains_excluded(compact, excluded_terms):
        return False
    if not re.search(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{2,}", compact):
        return False
    # Reject sentences with too many spoken particles
    if len(re.findall(r"[的了呢吗吧呀把让被又都就才很]", compact)) >= 3:
        return False
    return True


def _trim_query(q: str, max_chars: int = 16) -> str:
    """Keep query crisp (4-16 visible chars), trimming cleanly on token boundaries without splitting words."""
    q = re.sub(r"\s+", " ", str(q or "")).strip(" ，,。；;：:、-—及与和的")
    if len(q) <= max_chars:
        return q
    tokens = q.split(" ")
    if len(tokens) > 1:
        acc: List[str] = []
        for tok in tokens:
            cand = " ".join(acc + [tok])
            if len(cand) <= max_chars:
                acc.append(tok)
            else:
                break
        if acc and _compact_len(" ".join(acc)) >= 4:
            return " ".join(acc).rstrip(" 及与和的")
    cut = q[:max_chars].rstrip(" 的和与及在做给为帮对里上")
    return cut if len(cut) >= 3 else q[:max_chars]


def _clean_audience_label(aud_raw: str) -> str:
    """Extract a clean, complete 2-8 char audience noun without mid-word truncation."""
    first = re.split(r"[.、与及和/／]", aud_raw or "")[0]
    aud = _strip_drift_and_noise(first)
    aud = re.sub(r"^(?:有|想|20人以内|多点执业|想试水|中国)", "", aud).strip()
    # Clean verbose role suffixes so we keep the whole crisp noun
    aud = re.sub(r"(?:创始人|负责人|人群|主理人)$", "", aud).strip() or aud
    aud = re.sub(r"入坑新手$", "新手", aud)
    if len(aud) > 8:
        aud = aud[:8].rstrip(" 的与及和")
    return aud


def _clean_action_label(act_raw: str) -> str:
    """Clean concrete service/offer noun phrase without duplicating words."""
    first = re.split(r"[，,。；;]|(?:并(?:且)?(?:后期)?(?:进行|实现|通过))", act_raw or "")[0]
    act = _strip_drift_and_noise(first)
    # Trim verbose administrative endings cleanly
    act = re.sub(r"(?:体系搭建|体系设计)$", "体系", act)
    act = re.sub(r"(?:对照表)$", "", act)
    act = re.sub(r"(?:书面判断)$", "立项评审", act)
    act = re.sub(r"(?:立项前立项评审)$", "科研立项评审", act)
    act = re.sub(r"(?:升级)$", "", act)
    act = re.sub(r"(?:试错体验规划)$", "试错规划", act)
    act = re.sub(r"(?:体验规划)$", "体验课", act)
    act = re.sub(r"(?:全流程指导)$", "开店指导", act)
    act = re.sub(r"([\u4e00-\u9fff]{2,4})\1+", r"\1", act)
    act = act.strip(" ，,。；;：:、及与和的")
    return act


def _decompose_direction_clause(clause: str, excluded_terms: Set[str], full_context: str = "") -> List[str]:
    """Decompose a concrete direction clause like '给<人群>做<核心服务>' into crisp searchable phrases."""
    out: List[str] = []
    raw = _PAREN_ANY_RE.sub(" ", clause or "").strip()
    if not raw:
        return out

    raw = re.split(r"[，,；;]\s*(?:同时对|另外|并且同时|以实际成交)", raw)[0].strip()

    # Pattern 1: 给/面向/帮 <人群> 做/提供/搭建 <事>
    m = re.search(
        r"(?:给|面向|帮|帮助|针对|为)?\s*([^做帮为的，。；;\n]{2,18}?)\s*(?:做|提供|搭建|打造|设计|进行)\s*([^\n。；;]{2,36})",
        raw,
    )
    matched_structured = False
    if m:
        aud_raw = m.group(1)
        act_raw = m.group(2)
        aud_clean = _clean_audience_label(aud_raw)
        act_clean = _disambiguate_phrase(_clean_action_label(act_raw), full_context=full_context)

        # Capture secondary group if "主任与科室科研骨干" -> "科研"
        aud_extra = ""
        aud_parts = re.split(r"[.、与及和/／]", aud_raw)
        if len(aud_parts) >= 2:
            second = _clean_audience_label(aud_parts[1])
            if _is_meaningful_phrase(second, excluded_terms) and second not in aud_clean:
                aud_extra = second

        # Capture tail action if "并后期进行健康方向上的管理" -> "健康管理"
        act_tail = ""
        m_tail = re.search(r"(?:并(?:后期)?进行|后期进行)\s*([^\n。；;，,]{2,16})", act_raw)
        if m_tail:
            t = _disambiguate_phrase(_strip_drift_and_noise(re.sub(r"方向上的", "", m_tail.group(1))), full_context=full_context)
            if _is_meaningful_phrase(t, excluded_terms) and t not in _TOO_GENERIC_STANDALONE:
                act_tail = t

        if _is_meaningful_phrase(aud_clean, excluded_terms) or (aud_clean == "个人IP" and act_clean):
            if act_clean:
                combined = _disambiguate_phrase(_trim_query("%s %s" % (aud_clean, act_clean), 15), full_context=full_context)
                if _is_meaningful_phrase(combined, excluded_terms):
                    out.append(combined)
                    matched_structured = True
                if act_tail and act_tail not in combined:
                    combo2 = _disambiguate_phrase(_trim_query("%s %s" % (aud_clean, act_tail), 15), full_context=full_context)
                    if _is_meaningful_phrase(combo2, excluded_terms):
                        out.append(combo2)
        if _is_meaningful_phrase(act_clean, excluded_terms) and act_clean not in _TOO_GENERIC_STANDALONE:
            out.append(_trim_query(act_clean, 14))
            matched_structured = True
        if aud_extra and _is_meaningful_phrase(act_clean, excluded_terms):
            combo_ex = _disambiguate_phrase(_trim_query("%s %s" % (aud_extra, act_clean), 15), full_context=full_context)
            if _is_meaningful_phrase(combo_ex, excluded_terms):
                out.append(combo_ex)
        if act_tail and _is_meaningful_phrase(act_tail, excluded_terms):
            out.append(_trim_query(act_tail, 14))

    # Pattern 2: direct phrase split ONLY when Pattern 1 did not already cleanly decompose the clause
    if not matched_structured:
        for seg in re.split(r"[，,。；;、·•・|｜/／+＋\n——]+", raw):
            cleaned = _disambiguate_phrase(_strip_drift_and_noise(seg), full_context=full_context)
            if _is_meaningful_phrase(cleaned, excluded_terms) and cleaned not in _TOO_GENERIC_STANDALONE:
                trimmed = _trim_query(cleaned, 14)
                if trimmed and trimmed not in out:
                    out.append(trimmed)

    return out


def _extract_phrases_from_block(block: str, excluded_terms: Set[str], full_context: str = "") -> List[str]:
    out: List[str] = []
    if not block:
        return out
    clean_blk = _PAREN_ANY_RE.sub(" ", block)
    for seg in re.split(r"[，,。；;、|｜/／+＋\n——]+", clean_blk):
        cleaned = _disambiguate_phrase(_strip_drift_and_noise(seg), full_context=full_context)
        if not cleaned:
            continue
        if len(cleaned) > 14:
            sub = _decompose_direction_clause(seg, excluded_terms, full_context=full_context)
            for sp in sub:
                if sp not in out:
                    out.append(sp)
            # Also extract concrete 4-8 char business patterns from long descriptive clauses
            for m_dom in re.finditer(
                r"(?:中小(?:企业|组织)|自媒体个人IP|私域(?:增长|获客|复购|诊断)|老客复购|流程(?:梳理|优化)|数据治理|"
                r"健康(?:调理|管理)|体质辨识|医学科研|科研(?:辅导|立项)|养发(?:连锁|实体店|加盟)|"
                r"连锁招商|社区服务(?:经济)?|物业(?:运营|话题|自媒体)|新媒体(?:宣传|获客)|"
                r"民宿短视频(?:获客)?|AI工作流|教培机构|小型教育机构|"
                r"硬件产品经理|智能硬件|企业资金体检|企业现金流诊断|长者回忆录|老人回忆录|长者口述史)",
                seg,
            ):
                tok = _disambiguate_phrase(m_dom.group(0), full_context=full_context)
                if _is_meaningful_phrase(tok, excluded_terms) and tok not in _TOO_GENERIC_STANDALONE and tok not in out:
                    out.append(tok)
            continue
        if _is_meaningful_phrase(cleaned, excluded_terms) and cleaned not in _TOO_GENERIC_STANDALONE:
            trimmed = _trim_query(cleaned, 14)
            if trimmed and trimmed not in out:
                out.append(trimmed)
    return out


def _extract_region(primary_text: str, fallback_text: str) -> str:
    """Detect concrete geographic/overseas region; prefer primary direction to avoid backup-track bleed."""
    for scope in (primary_text, fallback_text):
        if not scope:
            continue
        for reg in KNOWN_REGIONS:
            if reg in scope:
                if reg == "内蒙":
                    return "内蒙古"
                return reg
    return ""


def _extract_competitors(text: str, excluded_terms: Set[str]) -> List[str]:
    """Extract explicitly named competitors/benchmarks only."""
    comps: List[str] = []
    for pat in (
        r"(?:指定竞品|同桌竞品|对标竞品|竞品|对标账号|对标品牌|对标同行|参考同行)[^：:\n]{0,6}[：:]\s*([^\n。；;]+)",
    ):
        for m in re.finditer(pat, text):
            raw = m.group(1)
            for piece in re.split(r"[，,、/／;；\s]+", raw):
                c = re.sub(r"[【】\[\]《》「」\"']", "", piece).strip()
                if 2 <= len(c) <= 20 and c not in comps and not _contains_excluded(c, excluded_terms):
                    if c not in ("无", "暂无", "未知", "待查", "待定"):
                        comps.append(c)
                        if len(comps) >= 5:
                            return comps
    return comps


def _char_bigrams(s: str) -> Set[str]:
    comp = re.sub(r"\s+", "", s.lower())
    if len(comp) < 2:
        return {comp} if comp else set()
    return {comp[i:i + 2] for i in range(len(comp) - 1)}


def _is_near_dup(candidate: str, kept_list: List[str]) -> bool:
    c_comp = re.sub(r"\s+", "", candidate.lower())
    c_bg = _char_bigrams(c_comp)
    c_toks = candidate.split(" ")
    c_has_stage_suf = len(c_toks) >= 2 and any(t in _STAGE_INTENT_TOKENS for t in c_toks[1:])
    for prev in kept_list:
        p_comp = re.sub(r"\s+", "", prev.lower())
        if c_comp == p_comp:
            return True
        if len(c_comp) >= 4 and (c_comp in p_comp or p_comp in c_comp):
            # Allow distinct stage-suffixed query vs bare core
            if c_has_stage_suf and (" " not in prev or not any(t in prev for t in c_toks[1:] if t in _STAGE_INTENT_TOKENS)):
                continue
            if " " not in candidate and " " not in prev:
                return True
            if abs(len(c_comp) - len(p_comp)) <= 3:
                return True
        p_bg = _char_bigrams(p_comp)
        if c_bg and p_bg:
            inter = len(c_bg.intersection(p_bg))
            union = len(c_bg.union(p_bg))
            if union and (float(inter) / float(union)) >= 0.72:
                if c_has_stage_suf and not any(t in prev for t in c_toks[1:] if t in _STAGE_INTENT_TOKENS):
                    continue
                return True
    return False


def _dedupe_queries(queries: List[str], max_count: int = 5) -> List[str]:
    out: List[str] = []
    for q in queries:
        q = _trim_query(q, 16)
        if _compact_len(q) < 3:
            continue
        if _is_near_dup(q, out):
            continue
        out.append(q)
        if len(out) >= max_count:
            break
    return out


def _short_anchor(phrase: str) -> str:
    """Return a concise 4-10 char anchor from a phrase without chopping Chinese words or leaving bare generic tokens."""
    p = re.sub(r"\s+", " ", (phrase or "").strip())
    if len(p) <= 10:
        return _disambiguate_phrase(p) or p
    toks = p.split(" ")
    if len(toks) >= 2:
        if len(toks[0]) + 1 + len(toks[1]) <= 10:
            combo = "%s %s" % (toks[0], toks[1])
            return _disambiguate_phrase(combo) or combo
        for t in (toks[1], toks[0]):
            if 3 <= len(t) <= 10 and t not in _TOO_GENERIC_STANDALONE:
                return _disambiguate_phrase(t) or t
        for t in (toks[0], toks[1]):
            if 2 <= len(t) <= 10 and t not in _TOO_GENERIC_STANDALONE:
                return _disambiguate_phrase(t) or t
    cut = p[:9].rstrip(" 的和与及体")
    return cut if len(cut) >= 3 else p[:10]


def _extract_concrete_context_hints(selected_dir: str, positive_text: str, excluded_terms: Set[str]) -> List[str]:
    """Extract safe, high-signal domain anchor hints tied to the selected direction (e.g. 硬件PM -> 硬件产品经理)."""
    hints: List[str] = []
    sel = selected_dir or ""
    if ("硬件" in sel) and re.search(r"硬件\s*(?:一线\s*)?PM|硬件产品经理", positive_text, flags=re.IGNORECASE):
        if not _contains_excluded("硬件产品经理", excluded_terms):
            hints.append("硬件产品经理")
    if ("长者" in sel or "老人" in sel) and ("故事" in sel or "口述" in sel or "回忆录" in sel):
        if not _contains_excluded("老人回忆录", excluded_terms):
            hints.append("老人回忆录")
    if ("资金体检" in sel or "财务体检" in sel) and ("企业" in sel):
        if not _contains_excluded("企业现金流诊断", excluded_terms):
            hints.append("企业现金流诊断")
    return hints


def split_stage1_deterministic(stage1_text: str, stage: int = 1) -> Dict[str, Any]:
    """Layer 2: Deterministic pure-stdlib Chinese business query splitter."""
    st = stage if stage in (1, 2, 3) else 1
    cleaned_raw = _clean_raw_input(stage1_text)
    positive_text, excluded_terms = _extract_and_strip_exclusions(cleaned_raw)

    candidates = _parse_candidates(positive_text)
    selected_dir = _extract_selected_direction(positive_text, candidates)

    m2_solve = _extract_slot(positive_text, (r"擅长解决[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m2_role = _extract_slot(positive_text, (r"在用户眼里我是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m2_ability = _extract_slot(positive_text, (r"核心(?:通用)?能力[^：:【\n]{0,18}[：:]?\s*【([^】]+)】",))
    m1_carrier = _extract_slot(positive_text, (r"载体[/／]实现形式是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m1_assets = _extract_slot(positive_text, (r"核心资产是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    start_card = _extract_slot(
        positive_text,
        (r"【起点记录[^】]*】\s*([^\n【]+(?:\n[^\n【]+)*)",),
    )

    primary_phrases: List[str] = []
    if selected_dir:
        primary_phrases.extend(_decompose_direction_clause(selected_dir, excluded_terms, full_context=positive_text))
        primary_phrases.extend(_extract_concrete_context_hints(selected_dir, positive_text, excluded_terms))
    elif candidates.get("1"):
        primary_phrases.extend(_decompose_direction_clause(candidates["1"], excluded_terms, full_context=positive_text))
        primary_phrases.extend(_extract_concrete_context_hints(candidates["1"], positive_text, excluded_terms))

    secondary_phrases: List[str] = []
    # Never pull abstract m1_assets (e.g. 个人品牌与IP) when primary_phrases already anchors the chosen direction
    if len(_dedupe_queries(primary_phrases, max_count=4)) < 2:
        secondary_blocks = (m2_solve + m2_ability) if primary_phrases else (m2_ability + m2_solve + m1_carrier + m1_assets + m2_role)
        for blk in secondary_blocks:
            secondary_phrases.extend(_extract_phrases_from_block(blk, excluded_terms, full_context=positive_text))

    # For cases where Module 2 describes messy flows ("混乱流程"+"中小组织"), synthesize crisp "中小组织 流程梳理"
    if not primary_phrases and any("流程" in b for b in m2_ability + m2_solve):
        if any("中小组织" in b or "中小企业" in b for b in m2_solve):
            secondary_phrases.insert(0, "中小组织 流程梳理")
        else:
            secondary_phrases.insert(0, "企业流程梳理")

    fallback_phrases: List[str] = []
    if not primary_phrases:
        for blk in (start_card or [positive_text]):
            fallback_phrases.extend(_extract_phrases_from_block(blk, excluded_terms, full_context=positive_text))

    ordered_cores = _dedupe_queries(primary_phrases + secondary_phrases + fallback_phrases, max_count=6)

    if not ordered_cores:
        for tok in re.findall(r"[\u4e00-\u9fffA-Za-z]{2,12}", positive_text):
            cleaned_tok = _disambiguate_phrase(_strip_drift_and_noise(tok), full_context=positive_text)
            if _is_meaningful_phrase(cleaned_tok, excluded_terms) and cleaned_tok not in _TOO_GENERIC_STANDALONE:
                ordered_cores.append(cleaned_tok)
                if len(ordered_cores) >= 3:
                    break

    region_fallback = " ".join(start_card) if not selected_dir else ""
    region = _extract_region(selected_dir, region_fallback)
    competitors = _extract_competitors(positive_text, excluded_terms)

    suf1, suf2 = STAGE_SUFFIX_PAIRS.get(st, STAGE_SUFFIX_PAIRS[1])
    final_queries: List[str] = []

    if ordered_cores:
        core1 = ordered_cores[0]
        anchor1 = _short_anchor(core1)
        final_queries.append(core1)

        if len(ordered_cores) >= 2:
            final_queries.append(ordered_cores[1])

        # Keep anchor + stage suffix <= 16 without chopping anchor mid-word
        q_s1 = "%s %s" % (anchor1, suf1)
        if len(q_s1) > 16:
            q_s1 = "%s %s" % (anchor1, suf1.split(" ")[0])
        final_queries.append(_trim_query(q_s1, 16))

        anchor2 = _short_anchor(ordered_cores[1]) if len(ordered_cores) >= 2 else anchor1
        q_s2 = "%s %s" % (anchor2, suf2)
        if len(q_s2) > 16:
            q_s2 = "%s %s" % (anchor2, suf2.split(" ")[0])
        final_queries.append(_trim_query(q_s2, 16))

        if len(ordered_cores) >= 3:
            final_queries.append(ordered_cores[2])

    keywords = _dedupe_queries(final_queries, max_count=5)

    if not keywords:
        raw_fallback = _disambiguate_phrase(_strip_drift_and_noise(positive_text), full_context=positive_text)[:12].strip()
        if raw_fallback:
            keywords = [raw_fallback]

    clean_main = _disambiguate_phrase(_strip_drift_and_noise(selected_dir), full_context=positive_text) if selected_dir else (ordered_cores[0] if ordered_cores else "")
    main_label = _trim_query(clean_main or (ordered_cores[0] if ordered_cores else ""), 26)
    stage_focus = STAGE_FOCUS_LABELS.get(st, STAGE_FOCUS_LABELS[1])
    focus = ("主方向：%s｜聚焦：%s" % (main_label, stage_focus)) if main_label else stage_focus

    return {
        "keywords": keywords[:5],
        "competitors": competitors[:5],
        "region": region,
        "focus": focus[:120],
        "excluded_count": len(excluded_terms),
    }


def _try_llm_split(stage1_text: str, stage: int) -> Optional[Dict[str, Any]]:
    """Layer 1 (optional): <=4s lightweight OpenAI-compatible LLM splitter; silently returns None on failure."""
    url = config.SPLIT_LLM_URL
    key = config.SPLIT_LLM_KEY
    model = config.SPLIT_LLM_MODEL
    if not (url and key and model):
        return None
    if not url.rstrip("/").endswith("/chat/completions"):
        url = url.rstrip("/") + "/chat/completions"

    timeout = min(4.0, max(1.0, float(config.SPLIT_LLM_TIMEOUT)))
    stage_hint = STAGE_FOCUS_LABELS.get(stage, STAGE_FOCUS_LABELS[1])
    sys_prompt = (
        "你是商业调研拆词器。请从用户粘贴的第1课《找方向》3段话中，提取3-5个干净的中文市场搜索短语（每条4-16字）。"
        "硬规则：1.严格锁定用户最终选定的主方向；2.严禁把硬红线/能力负债/不做/排除项里的词放入搜索词；"
        "3.严禁使用泛词（一人公司、OPC、陪跑、副业、变现、商业模式、公司法、工商注册、审计）；"
        "4.仅输出严格JSON：{\"keywords\":[...],\"competitors\":[],\"region\":\"\",\"focus\":\"\"}。"
    )
    user_prompt = "目标档位：第%d档（侧重：%s）\n\n用户原文：\n%s" % (
        stage, stage_hint, _clean_raw_input(stage1_text)[:3500]
    )
    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 260,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": "Bearer %s" % key,
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            return None
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, dict):
            return None
        raw_kws = parsed.get("keywords")
        if not isinstance(raw_kws, list):
            return None
        _, excluded_terms = _extract_and_strip_exclusions(_clean_raw_input(stage1_text))
        clean_kws: List[str] = []
        for k in raw_kws:
            c = _disambiguate_phrase(_strip_drift_and_noise(str(k or "")), full_context=stage1_text)
            if _is_meaningful_phrase(c, excluded_terms) and c not in _TOO_GENERIC_STANDALONE:
                clean_kws.append(_trim_query(c, 16))
        clean_kws = _dedupe_queries(clean_kws, max_count=5)
        if len(clean_kws) < 2:
            return None
        comps = [str(x).strip()[:24] for x in (parsed.get("competitors") or []) if str(x or "").strip()][:5]
        reg = str(parsed.get("region") or "").strip()[:30]
        foc = str(parsed.get("focus") or "").strip()[:120]
        return {
            "keywords": clean_kws,
            "competitors": comps,
            "region": reg,
            "focus": foc or stage_hint,
        }
    except Exception:
        return None


def split_stage1_text(stage1_text: str, stage: int = 1) -> Dict[str, Any]:
    """Split Lesson 1 3-paragraph student input into crisp search parameters (Layer 1 LLM -> Layer 2 deterministic)."""
    llm_res = _try_llm_split(stage1_text, stage)
    if llm_res and llm_res.get("keywords"):
        return llm_res
    return split_stage1_deterministic(stage1_text, stage)

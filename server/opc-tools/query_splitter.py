#!/usr/bin/env python3
"""Deterministic all-industry Chinese business query splitter & Wave 2 planner.

Strict Python 3.6 compatibility & zero third-party pip dependencies:
- Primary engine (deterministic): parses Lesson 1 3-paragraph input, Chinese handoff
  notes, and Markdown-fenced or raw handoff YAML; strips redlines/liabilities/exclusions,
  prices, cycles, rhetoric fluff, and YAML/template keys; preserves business acronyms
  (A+, C+, 3D, ToB, ToC, B2B, B2C, IPD, SaaS, AI, etc.); extracts structured semantic
  slots (track_entity, secondary_entity, audience, offer, archetype, is_low_ticket_2c);
  and deterministically generates both Wave 1 keywords and stage-adaptive wave2_queries.
- Optional Layer-1 LLM fallback (_try_llm_split): ONLY invoked when deterministic
  extraction yields low confidence (<2 valid keywords) and LLM env vars are configured,
  so identical inputs across models stay 100% deterministic with zero extra latency/cost.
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

# High-drift / banned generic words & template/YAML labels that must NEVER pollute search queries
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
    # Handoff / template structural labels
    "工具1交接底料包", "工具2交接底料包", "工具3交接底料包",
    "交接底料包", "交接底料", "接力底料包", "接力底料", "上一档交接",
    "锁定切口", "核心切口", "商业方向", "业务方向", "目标买单人", "目标人群",
    "核心交付", "主力产品", "主推产品", "核心结论", "阶段边界",
)

# Rhetorical / marketing wrapper phrases stripped during handoff purification (longer-first)
_HANDOFF_NOISE_WORDS: Tuple[str, ...] = (
    "单亲测垂类切入", "单一高门槛垂类", "锁定具体兴趣圈", "单点高频业务", "单点高耗业务",
    "机构场景背书", "全线上非同步", "非同步防吃灰", "标准化轻标准件", "轻精装标准件",
    "高门槛垂类", "单垂类切入", "单亲测垂类", "临门决策前", "全额预付", "独立第三方",
    "作业定标", "破零首单", "一票否决", "保密协议", "落地带做", "轻标准件", "标准件",
    "轻精装", "敲门砖", "主力件", "交钥匙", "全线上", "非同步", "个人版", "个人化",
    "高频业务", "高耗业务", "落地包", "场景背书", "自费买单", "防踩坑", "防血亏",
    "防吃灰", "高花销", "低成本", "高预算", "高门槛", "单点", "垂类切入", "切入",
    "避坑", "带做", "标准化", "上门接送", "全套", "单品",
)

# Safe synonym replacements to avoid accidental redline regex triggers on business terms
_SPLITTER_SAFE_REPLACEMENTS: Tuple[Tuple[str, str], ...] = (
    ("资金红线", "资金风控"),
    ("现金流红线", "现金流风控"),
    ("红线排雷", "风控排雷"),
    ("入坑新手体验规划", "入坑试错规划"),
    ("入坑新手试错规划", "入坑试错规划"),
    ("入坑体验规划", "入坑试错规划"),
    ("入坑新手规划", "入坑试错规划"),
    ("试错体验规划", "入坑试错规划"),
    ("新手入坑规划", "入坑试错规划"),
    ("入坑入门规划", "入坑试错规划"),
    ("体验规划", "试错规划"),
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
    "信息乱", "信息多", "判断少", "风险看不清时", "风险看不清", "杂乱现状",
    "杂乱现状根据结果贴合实际落地", "贴合实际落地", "根据结果贴合实际落地",
    "看不清", "理不清", "落不了地", "没方向", "没头绪", "缺判断", "缺方法",
    "缺体系", "无从下手", "一头雾水", "付费闭环", "付费闭环待补", "待补",
    "最强储备", "个人品牌", "个人品牌与IP", "内容IP", "体验课", "知识付费",
    "个人IP", "个人诊断", "诊断", "体检", "规划", "私教", "小班", "培训",
    "方案", "报告", "工具包", "标准件", "方法论", "试错规划", "课程培训",
    "线上诊断", "书面交付", "书面判断", "方向卡", "一页方向卡",
    "yaml", "yml", "fromstage", "fromstage1", "fromstage2", "fromstage3",
    "交接底料", "交接底料包", "锁定切口", "商业方向",
}

# Bare action/carrier terms that lose domain meaning when detached from audience/industry
_TOO_GENERIC_STANDALONE: Set[str] = {
    "体验课", "试错规划", "体验规划", "知识付费", "课程培训", "实战课程",
    "个人IP", "个人诊断", "诊断", "体检", "规划", "咨询", "课程", "培训",
    "私教", "方案", "报告", "工具", "工具包", "服务", "产品", "平台", "系统",
    "社群", "内容", "小班", "指导", "辅导", "梳理", "方法论", "标准件", "工作流",
    "实战小班", "训练小班", "作业小班", "咨询服务", "排雷诊断", "书面诊断",
    "实战营", "工作坊", "居家训练", "评估训练", "转化优化", "详情页优化",
    "告别仪式", "仪式策划", "纪念定制", "训练指导", "康复指导", "入坑试错规划",
}

_STAGE_INTENT_TOKENS: Set[str] = {
    "痛点", "避坑", "收费", "价格", "竞品", "报价", "获客", "交付",
    "行业趋势", "AI替代", "行业趋势AI替代", "市场规模", "天花板",
}

# Complete word prefixes/suffixes safe to strip on word boundaries (never mid-word)
_LEADING_GEO_ADJ_RE = re.compile(
    r"^(?:一二线城市|一二线|新一线|同城|本地|全国|线上|线下|居家|中高端|高端|中小|小微|小型|"
    r"非技术|个人版|企业级|专业|垂直|产后|跨境|少儿|儿童|青少年)"
)
_TRAILING_GENERIC_SUFFIXES: Tuple[str, ...] = (
    "告别仪式策划", "仪式策划", "评估与居家训练", "评估训练", "训练指导", "康复指导",
    "居家训练", "转化优化", "纪念定制", "纪念品定制", "策划定制", "数字化梳理",
    "流程梳理", "课程培训", "试错规划", "体验规划", "咨询服务", "落地服务",
    "整理服务", "综合服务", "全流程", "实战小班", "训练小班", "方法论",
    "工作室", "实战营", "工作坊", "工具包", "服务", "方案", "策划", "定制",
    "指导", "训练", "评估", "优化", "梳理", "咨询", "培训", "课程", "整理",
    "诊断", "管理", "外包", "设计", "规划",
)

_YAML_FENCE_RE = re.compile(r"```(?:yaml|yml)?\s*\n([\s\S]*?)```", re.IGNORECASE)
_YAML_STRUCT_KEY_RE = re.compile(
    r"(?i)\b(?:yaml|yml|from_stage|from\s+stage(?:\s*[123])?|business_direction|target_audience|"
    r"core_offer|time_and_team_mode|stage_boundary_notes|capability_gap_diagnosis|"
    r"core_conclusion_one_liner|open_questions_for_next_stage|handoff_metrics|"
    r"price_ladder|price_ladder_weighted|stage1_text|lower_stage_num|upper_stage_num|"
    r"price_cny|main_price_cny|unit_price_cny|unknown|confirmed_zero|verified|assumed|"
    r"user_stated|null|true|false)\b"
)
_PRICE_UNIT_RE = re.compile(
    r"(?:年营收|月营收|营收|客单价?|预算|定价|收费|年龄)?\s*"
    r"(?:\d+(?:\.\d+)?\s*(?:万字|万元|万|亿|元|块|岁|年|个月|月|周|天|小时|分钟)?\s*[–\-—~至到]\s*)?"
    r"\d+(?:\.\d+)?\s*(?:万字|万元|万|亿|元|块|小时|分钟|天|周|个月|月|年|次|轮|本|份|项|条|人|岁|个|期|场)"
    r"(?:\+|以上|以内|左右|/[人单月年次期])?"
)
_PLUS_TOKEN_RE = re.compile(r"(?<![A-Za-z])([A-Za-z])\+(?![A-Za-z+])")
_PAREN_TACTIC_NOISE_RE = re.compile(
    r"锁定|单亲测|垂类|切入|交钥匙|标准件|轻精装|面向|针对|临门|授信|扩店|采买|验货|方法论|"
    r"实战小班|实战营|工作坊|作业|排雷|独立第三方|独立排雷|机构|背书|买单|高门槛|防血亏|打样|1对多|1对1|一对一|"
    r"一次性报告|线上解读|不碰|增值服务|目标[:：]"
)
_AUDIENCE_ROLE_RE = re.compile(
    r"家庭|老板|卖家|商家|经理|负责人|创始人|家长|妈妈|宝妈|女性|子女|老人|长者|"
    r"新手|学员|患者|医生|店主|企业主|创业者|设计师|工程师|团队|一号位|白领|人群|主理人|企业"
)
_LOW_TICKET_2C_CUE_RE = re.compile(
    r"小众兴趣|兴趣爱好|入坑|试错规划|爱好|体验规划|穿搭|整理收纳|个人咨询|个人规划|"
    r"情感|占卜|减脂|旅行攻略|生活规划|手工体验|乐器入门"
)
_B2B_CUE_RE = re.compile(
    r"企业|老板|工厂|公司|小微|商户|门店|B2B|ToB|卖家|商家|跨境|独立站|亚马逊|"
    r"硬件产品|产品经理|供应链|财税|资金体检|现金流|制造|代理商|渠道商|机构|诊所|医院",
    re.IGNORECASE,
)

_DATE_TIME_RE = re.compile(r"20\d{2}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}:\d{2})?")
_EMOJI_TAG_RE = re.compile(r"\[(?:愉快|微笑|握手|加油|玫瑰|拥抱|呲牙|偷笑|赞|强|OK|已脱敏)\]")
_AT_MENTION_RE = re.compile(r"@[^\s，。,；;！？!?]+")
_BOOK_TITLE_RE = re.compile(r"《[^《》]{1,28}》")
_PAREN_ANY_RE = re.compile(r"[（(][^（）()]{1,90}[）)]")
_INLINE_NEG_RE = re.compile(
    r"(?:绝不|坚决不|不做|不接|不碰|不卖|不提供|不靠|不服务|不以|不牺牲|不熬夜|不贩卖|不骗人|不夸大|不割|不噶|拒绝|排除|避开|砍掉|放弃|不再|剥离|严禁)[^，。；;、\n】）]{1,36}"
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

_SAAS_SCHOOL_INTENT_RE = re.compile(r"网校|知识付费系统|知识付费软件|SaaS|软件系统|平台开发|小鹅通|创客匠人", re.IGNORECASE)
_CREATOR_IP_CONTEXT_RE = re.compile(r"自媒体|博主|私域|变现|起号|获客|流量|抖音|小红书|公众号|视频号|内容打造|账号")


def _protect_special_tokens(s: str) -> str:
    return _PLUS_TOKEN_RE.sub(r"\1__PLUS__", str(s or ""))


def _restore_special_tokens(s: str) -> str:
    return str(s or "").replace("__PLUS__", "+")


def _strip_yaml_quotes(val: str) -> str:
    s = str(val or "").strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        s = s[1:-1]
    return s.strip()


def _extract_yaml_block_from_text(raw_text: str) -> str:
    """Extract handoff YAML block from fenced Markdown or raw YAML text; returns '' if not YAML."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    blocks = _YAML_FENCE_RE.findall(text)
    if blocks:
        for blk in reversed(blocks):
            if any(k in blk for k in ("business_direction", "core_offer", "target_audience", "handoff_metrics", "from_stage")):
                return blk.strip()
    if re.search(r"(?m)^\s*(?:business_direction|core_offer|target_audience)\s*:", text):
        return text
    return ""


def parse_handoff_yaml_text(raw_text: str) -> Dict[str, Any]:
    """Pure-stdlib parser for Skill 1/2 handoff YAML (fenced or bare)."""
    yaml_block = _extract_yaml_block_from_text(raw_text)
    parsed: Dict[str, Any] = {
        "has_yaml": False,
        "from_stage": "",
        "business_direction": "",
        "target_audience": "",
        "core_offer": "",
        "time_and_team_mode": "",
        "stage_boundary_notes": "",
        "capability_gap_diagnosis": "",
        "core_conclusion_one_liner": "",
        "open_questions_for_next_stage": [],
        "handoff_metrics": {},
        "price_ladder": {},
    }
    if not yaml_block:
        return parsed

    cur_section = ""
    cur_list_key = ""
    pl_indent = 4
    found_any = False

    for raw_line in yaml_block.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0:
            cur_list_key = ""
            cur_section = ""
            m_kv = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$", stripped)
            if not m_kv:
                continue
            key, val = m_kv.group(1), m_kv.group(2).strip()
            if key == "handoff_metrics":
                cur_section = "handoff_metrics"
                found_any = True
                continue
            if key == "open_questions_for_next_stage":
                found_any = True
                if val.startswith("[") and val.endswith("]"):
                    inner = val[1:-1].strip()
                    if inner:
                        for part in re.split(r"\s*,\s*", inner):
                            item = _strip_yaml_quotes(part)
                            if item:
                                parsed["open_questions_for_next_stage"].append(item)
                else:
                    cur_list_key = key
                continue
            if key in parsed and isinstance(parsed[key], str):
                found_any = True
                if val and not (val.startswith('"') or val.startswith("'")):
                    val = re.sub(r"\s+#.*$", "", val).strip()
                parsed[key] = _strip_yaml_quotes(val)
        else:
            if cur_list_key == "open_questions_for_next_stage" and stripped.startswith("- "):
                item = _strip_yaml_quotes(stripped[2:].strip())
                if item:
                    parsed["open_questions_for_next_stage"].append(item)
            elif cur_section in ("handoff_metrics", "price_ladder"):
                m_sub = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$", stripped)
                if not m_sub:
                    continue
                sk, sv = m_sub.group(1), m_sub.group(2).strip()
                if sk == "price_ladder" and not sv:
                    cur_section = "price_ladder"
                    pl_indent = indent + 2
                    continue
                if cur_section == "price_ladder" and indent < pl_indent:
                    cur_section = "handoff_metrics"
                if sv and not (sv.startswith('"') or sv.startswith("'") or sv.startswith("[")):
                    sv = re.sub(r"\s+#.*$", "", sv).strip()
                sv_clean = _strip_yaml_quotes(sv)
                if cur_section == "price_ladder":
                    parsed["price_ladder"][sk] = sv_clean
                else:
                    parsed["handoff_metrics"][sk] = sv_clean

    parsed["has_yaml"] = bool(found_any and (parsed["business_direction"] or parsed["core_offer"]))
    return parsed


def _parse_chinese_handoff_labels(text: str) -> Dict[str, str]:
    """Parse structured Chinese handoff labels (e.g. 锁定切口 / 商业方向 / 目标人群 / 核心交付)."""
    out = {"business_direction": "", "target_audience": "", "core_offer": ""}
    if not text:
        return out
    dir_pats = (
        r"(?:锁定切口|核心切口|商业方向|业务方向|核心方向|赛道方向|主选方向|锁定方向|选定方向)\s*[：:]\s*(?:【([^】]+)】|([^\n。；;]+))",
    )
    aud_pats = (
        r"(?:目标买单人|目标人群|目标客户|核心人群|核心客群|买单人|服务人群)\s*[：:]\s*(?:【([^】]+)】|([^\n。；;]+))",
    )
    off_pats = (
        r"(?:核心交付|主力产品|主推产品|核心产品|核心服务|交付形态|收费方案|产品报价)\s*[：:]\s*(?:【([^】]+)】|([^\n。；;]+))",
    )
    for key, pats in (("business_direction", dir_pats), ("target_audience", aud_pats), ("core_offer", off_pats)):
        for pat in pats:
            m = re.search(pat, text)
            if m:
                val = (m.group(1) or (m.group(2) if m.lastindex and m.lastindex >= 2 else "") or "").strip()
                val = re.sub(r"^[\-*•·\s]+", "", val).strip()
                if val:
                    out[key] = val
                    break
    return out


def _estimate_main_offer_price(raw_offer: str, handoff_metrics: Optional[Dict[str, Any]] = None) -> Optional[float]:
    """Estimate main offer price (CNY) for low-ticket 2C classification."""
    hm = handoff_metrics or {}
    for k in ("price_cny", "main_price_cny", "unit_price_cny"):
        val = hm.get(k)
        if val is not None and str(val).strip():
            try:
                num = float(str(val).strip())
                if num > 0:
                    return num
            except ValueError:
                pass
    prices = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:元|块)", str(raw_offer or ""))]
    if prices:
        return max(prices)
    return None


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
    # Replace underscores ONLY when not inside YAML identifier keys (e.g. 【_2__】 -> 【 2 】)
    s = re.sub(r"(?<![A-Za-z])_+|_+(?![A-Za-z])", " ", s)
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
                r"^(?:绝不|坚决不|不做|不接|不碰|不卖|不提供|不靠|不服务|不以|不牺牲|不熬夜|不贩卖|拒绝|排除|避开|砍掉|放弃|不再|剥离|严禁|依托|无边界|不筛选|过度依赖|无法沉淀和规模化的)",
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
        r"(?:主选方向|锁定方向|选定方向|锁定切口|核心切口|商业方向)[：:]\s*(?:【([^】]+)】|([^\n。；;]+))",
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


def _clean_cn_segment(text: str, unwrap_parens: bool = False) -> str:
    """Purify Chinese business phrase: strip prices, cycles, rhetoric fluff, drift words, YAML keys,
    while strictly preserving A+, C+, 3D, ToB, ToC, B2B, B2C, IPD, SaaS, AI, etc."""
    s = str(text or "").strip()
    if not s:
        return ""
    s = _protect_special_tokens(s)
    # Strip book titles when concrete business text remains
    if _BOOK_TITLE_RE.search(s):
        without_book = _BOOK_TITLE_RE.sub(" ", s)
        rem_core = re.sub(r"[【】\[\]「」『』“”\"'()（）\s，,。；;：:、\-—~]", "", without_book)
        if len(rem_core) >= 3:
            s = without_book
    s = _INLINE_NEG_RE.sub("", s)
    if unwrap_parens:
        s = re.sub(r"[（(]([^（）()]{1,48})[）)]", r" \1 ", s)
    else:
        s = _PAREN_ANY_RE.sub(" ", s)
    s = re.sub(r"[【】\[\]《》「」『』“”\"'()（）`]", " ", s)
    # Fold spaces between CJK/digits and strip prices BEFORE stripping numbered list prefixes (prevents '299元' -> '元')
    s = re.sub(r"(?<=[\u4e00-\u9fff0-9])\s+(?=[\u4e00-\u9fff0-9])", "", s)
    s = _PRICE_UNIT_RE.sub("", s)
    s = re.sub(r"^(?:[①②③④⑤⑥⑦⑧⑨⑩]+|\d+[、.．:：\s]+)\s*", "", s)
    s = re.sub(r"^(?:第[一二三四五六七八1-8]阶段|阶段\s*[1-8]|方向\s*[1-9][：:.、]?)\s*", "", s)
    s = re.sub(r"(?:年营收|月营收|客单|预算)?\s*[–\-—~至到]+\s*(?=的|[\u4e00-\u9fff]|$)", "", s)
    s = re.sub(r"[，,、\s]*配[^，。；;]{1,40}$", "", s)
    for dw in sorted(DRIFT_WORDS, key=len, reverse=True):
        if dw in s:
            s = s.replace(dw, " ")
    for nw in _HANDOFF_NOISE_WORDS:
        if nw in s:
            s = s.replace(nw, " ")
    for old_w, new_w in _SPLITTER_SAFE_REPLACEMENTS:
        if old_w in s:
            s = s.replace(old_w, new_w)
    s = re.sub(r"#.*$", "", s)
    s = _YAML_STRUCT_KEY_RE.sub(" ", s)
    # Normalize "AI 工作流" -> "AI工作流", "个人 IP" -> "个人IP"
    s = re.sub(r"\b(AI|IP|PM|B2B|B2C|ToB|ToC|IPD|SaaS|3D)\s+([\u4e00-\u9fff])", r"\1\2", s, flags=re.IGNORECASE)
    s = re.sub(r"([\u4e00-\u9fff])\s+(AI|IP|PM|IPD|SaaS)\b", r"\1\2", s, flags=re.IGNORECASE)
    # Strip weak verb/template prefixes & suffixes
    s = re.sub(
        r"^(?:我想|我要|我的|目前|现在|打算|希望|能够|可以|主要|优先|专门|正在|已经跑通的|已经|跑通的|"
        r"轻量版|标准版|定制版|初级版|进阶版|围绕|聚焦|基于|结合|依托|利用|借助|"
        r"帮人把|把|帮|帮助|针对|面向|关于|如何|怎么|通过|实现|成为|拥有|打造|做好|做|给|"
        r"以.*?为单元的|由.*?长出来的|我自己的|自己)\s*",
        "",
        s,
    )
    s = re.sub(
        r"(?:的方向|这一方向|这个方向|这一类现实问题|这类现实问题|这类问题|这一类问题|等现实问题|等问题|"
        r"有真实订单|在学又是趋势|怎么砍|只能选一个|作为接下来.*|并后期进行|后期进行|"
        r"服务化|及私教|私教|"
        r"降低运营成本|提升经营效率|提升.*?活跃度|实现.*?交付|帮助企业降低.*|产线)$",
        "",
        s,
    )
    s = re.sub(r"([\u4e00-\u9fff]{2,4})\1+", r"\1", s)
    s = re.sub(r"\b(AI|IP)\s*\1\b", r"\1", s, flags=re.IGNORECASE)
    s = re.sub(r"[\s·•・|｜/／+＋&＆:：→]+", " ", s)
    s = _restore_special_tokens(s)
    s = re.sub(r"\s+", " ", s)
    s = s.strip(" ，,。；;：:、-—~+")
    s = re.sub(r"(?:\s*[及与和的了])+$", "", s).strip()
    return s


def _strip_drift_and_noise(phrase: str) -> str:
    return _clean_cn_segment(phrase, unwrap_parens=False)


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

    # 2. Ambiguous 个人IP without creator/marketing context -> 自媒体个人IP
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


def _is_meaningful_phrase(phrase: str, excluded_terms: Set[str], max_compact_len: int = 20) -> bool:
    if not phrase:
        return False
    if _CONVERSATIONAL_NOISE_RE.search(phrase):
        return False
    compact = re.sub(r"\s+", "", phrase)
    low_compact = compact.lower()
    if len(compact) < 3 or len(compact) > max_compact_len:
        return False
    if compact in GENERIC_ONLY_PHRASES or low_compact in GENERIC_ONLY_PHRASES:
        return False
    if _YAML_STRUCT_KEY_RE.fullmatch(phrase.strip()):
        return False
    if _contains_excluded(compact, excluded_terms):
        return False
    if not re.search(r"[\u4e00-\u9fff]{2,}|[A-Za-z]{2,}", compact):
        return False
    if len(re.findall(r"[的了呢吗吧呀把让被又都就才很]", compact)) >= 3:
        return False
    return True


def _trim_cn_phrase_cleanly(phrase: str, max_len: int = 12) -> str:
    """Tighten a Chinese business phrase strictly on semantic boundaries; never chop mid-word."""
    s = re.sub(r"\s+", " ", str(phrase or "")).strip(" 、，,。；;：:-—~的与及和")
    if len(s) <= max_len:
        return s

    # 1. Multi-token space-separated phrase: accumulate whole tokens up to max_len
    if " " in s:
        toks = [t for t in s.split(" ") if t]
        acc: List[str] = []
        for tok in toks:
            cand = " ".join(acc + [tok])
            if len(cand) <= max_len:
                acc.append(tok)
            else:
                break
        if acc and _compact_len(" ".join(acc)) >= 4:
            return " ".join(acc).rstrip(" 的与及和")

    # 2. Split on conjunctions (与/及/和/、/，/,) and keep primary intact segment
    parts = [p.strip(" 、的") for p in re.split(r"(?:与|及|和|、|，|,|\s+)", s) if len(p.strip(" 、的")) >= 3]
    if parts and 3 <= len(parts[0]) <= max_len:
        return parts[0]

    # 3. Strip known complete generic trailing suffixes on word boundaries
    cur = parts[0] if parts else s
    for suf in _TRAILING_GENERIC_SUFFIXES:
        if cur.endswith(suf) and len(cur) - len(suf) >= 4:
            cand = cur[:-len(suf)].strip(" 、的与及和")
            if cand and cand not in _TOO_GENERIC_STANDALONE:
                cur = cand
                if len(cur) <= max_len:
                    return cur

    # 4. Strip leading generic geographic/qualifier prefix on word boundary
    no_lead = _LEADING_GEO_ADJ_RE.sub("", cur).strip(" 、的与及和")
    if len(no_lead) >= 4 and len(no_lead) <= max_len:
        return no_lead

    # 5. Try second pass of trailing suffix stripping after removing leading modifier
    if len(no_lead) >= 4:
        cur2 = no_lead
        for suf in _TRAILING_GENERIC_SUFFIXES:
            if cur2.endswith(suf) and len(cur2) - len(suf) >= 4:
                cand2 = cur2[:-len(suf)].strip(" 、的与及和")
                if cand2 and cand2 not in _TOO_GENERIC_STANDALONE:
                    cur2 = cand2
                    if len(cur2) <= max_len:
                        return cur2
        if len(cur2) < len(cur):
            cur = cur2

    # 6. Last resort: never exceed max_len by much; avoid cutting right before a 1-char orphan
    if len(cur) <= max_len:
        return cur
    return cur[:max_len].rstrip(" 的与及和做给为帮对里上中")


def _compact_anchor(phrase: str, max_len: int = 6) -> str:
    """Produce a crisp, complete 4-6 char semantic anchor for stage suffix composition without chopping words."""
    p = re.sub(r"\s+", " ", str(phrase or "")).strip(" 、，,。；;：:-—~的与及和")
    if not p:
        return ""
    if len(p) <= max_len:
        return _disambiguate_phrase(p) or p

    # Multi-token: prefer domain+acronym fusion or concrete service token over overly broad 2-3 char platform prefix
    if " " in p:
        toks = [t for t in p.split(" ") if t]
        if len(toks) >= 2 and len(toks[0]) <= 3 and ("+" in toks[1]):
            m_plus = re.search(r"[A-Za-z]\+", toks[1])
            if m_plus:
                fused_vis = "%s%s视觉" % (toks[0], m_plus.group(0)) if ("视觉" in toks[1]) else ""
                if fused_vis and len(fused_vis) <= max_len:
                    return fused_vis
                fused = "%s%s" % (toks[0], m_plus.group(0))
                if len(fused) <= max_len:
                    return fused
        for t in toks:
            if 4 <= len(t) <= max_len and t not in _TOO_GENERIC_STANDALONE:
                return _disambiguate_phrase(t) or t
        for t in toks:
            if 3 <= len(t) <= max_len and t not in _TOO_GENERIC_STANDALONE:
                return _disambiguate_phrase(t) or t
        best_tok = max(toks, key=lambda x: (0 if x in _TOO_GENERIC_STANDALONE else 1, len(x)))
        reduced = _compact_anchor(best_tok, max_len=max_len)
        if reduced and reduced not in _TOO_GENERIC_STANDALONE:
            return reduced

    cur = p
    # 1. First split on conjunctions
    parts = [x.strip(" 、的") for x in re.split(r"(?:与|及|和|、)", cur) if len(x.strip(" 、的")) >= 3]
    if parts:
        cur = parts[0]
        if len(cur) <= max_len and cur not in _TOO_GENERIC_STANDALONE:
            return _disambiguate_phrase(cur) or cur

    # 2. Strip complete generic trailing suffixes (keeps e.g. 宠物善终告别仪式策划 -> 宠物善终, 产后盆底肌康复评估 -> 产后盆底肌康复)
    for suf in _TRAILING_GENERIC_SUFFIXES:
        if cur.endswith(suf) and len(cur) - len(suf) >= 4:
            cand = cur[:-len(suf)].strip(" 、的与及和")
            if cand and cand not in _TOO_GENERIC_STANDALONE:
                cur = cand
                if len(cur) <= max_len:
                    return _disambiguate_phrase(cur) or cur

    # 3. Strip leading geographic/qualifier prefix (keeps e.g. 产后盆底肌康复 -> 盆底肌康复, 青少年体态矫正 -> 体态矫正, 跨境亚马逊视觉设计 -> 亚马逊视觉设计)
    no_lead = _LEADING_GEO_ADJ_RE.sub("", cur).strip(" 、的与及和")
    no_lead = re.sub(r"^(?:十年|多年|资深|一线)", "", no_lead).strip(" 、的与及和")
    if len(no_lead) >= 4 and no_lead not in _TOO_GENERIC_STANDALONE:
        cur = no_lead
        if len(cur) <= max_len:
            return _disambiguate_phrase(cur) or cur
        # Second trailing-suffix pass (e.g. 亚马逊视觉设计 -> 亚马逊视觉)
        for suf in _TRAILING_GENERIC_SUFFIXES:
            if cur.endswith(suf) and len(cur) - len(suf) >= 4:
                cand2 = cur[:-len(suf)].strip(" 、的与及和")
                if cand2 and cand2 not in _TOO_GENERIC_STANDALONE:
                    cur = cand2
                    if len(cur) <= max_len:
                        return _disambiguate_phrase(cur) or cur

    # 4. Never hard-chop an indivisible word in half; keep intact up to 10 chars
    return _disambiguate_phrase(cur) or cur


def _trim_query(q: str, max_chars: int = 16) -> str:
    """Keep query crisp on semantic/token boundaries without chopping Chinese words in half."""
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
    return _trim_cn_phrase_cleanly(q, max_len=max_chars)


def _extract_pure_audience(raw_aud: str) -> str:
    """All-industry audience extractor (2-10 chars, complete role noun, zero mid-word truncation)."""
    s = _clean_cn_segment(raw_aud, unwrap_parens=False)
    if not s:
        return ""

    def _clean_aud_piece(piece: str) -> str:
        p = str(piece or "").strip(" 、-的")
        if "的" in p:
            tail = p.split("的")[-1].strip(" 、-")
            if 2 <= len(tail) <= 24:
                p = tail
        p = re.sub(
            r"^(?:(?:一二线城市|一二线|新一线|同城|本地|全国|深圳及珠三角|珠三角|长三角|京津冀|大湾区|"
            r"北京|上海|深圳|广州|杭州|成都|武汉|南京|苏州|重庆|天津|西安|长沙|"
            r"准备投入|准备掏|准备推进|正面临|正犹豫|已准备|已心动|已在做|即将做|正在|面临|有|"
            r"把.*?当家人的|焦虑[^的]{1,16}的|可自主付款的|可自主付款|年营收|月营收|"
            r"20人以内|多点执业|想试水|中国|中高端|高端|跨境)[及与和、\s]*)+",
            "",
            p,
        ).strip(" 、-的及与和")
        p = re.sub(r"(卖家|企业主|创业者|创始人|负责人)老板$", r"\1", p)
        p = re.sub(r"入坑新手$", "新手", p)
        if len(p) > 10:
            p_no_lead = re.sub(r"^(?:跨境|全国|本地|同城|线上|线下|智能|专业)", "", p).strip(" 、-的")
            if 2 <= len(p_no_lead) <= 10:
                p = p_no_lead
            else:
                p = _trim_cn_phrase_cleanly(p, max_len=10)
        return p

    # Split on clause punctuation first, then '、/与/及/和/或' BEFORE stripping '的' modifiers
    clauses = [c.strip() for c in re.split(r"[，,。；;]", s) if c.strip()]
    candidates: List[str] = []
    for cl in clauses:
        sub_parts = [x.strip() for x in re.split(r"[、/／或]", cl) if x.strip()]
        for sp in sub_parts:
            cleaned_sp = _clean_aud_piece(sp)
            if len(cleaned_sp) >= 2:
                candidates.append(cleaned_sp)

    for cand in candidates:
        if _AUDIENCE_ROLE_RE.search(cand):
            return cand
    return candidates[0] if candidates else ""


def _extract_domain_hint_from_audience(aud_clean: str) -> str:
    """Extract a crisp 2-5 char industry/domain prefix from an audience noun (e.g. 亚马逊品牌出海卖家 -> 亚马逊)."""
    a = str(aud_clean or "").strip()
    if not a:
        return ""
    stripped = re.sub(
        r"(?:品牌出海卖家|出海卖家|卖家|商家|老板|企业主|创始人|负责人|经理|家庭|家长|新手|学员|人群|客户|用户|企业)$",
        "",
        a,
    ).strip(" 、的")
    stripped = re.sub(r"^(?:跨境|一二线|中高端|高端|同城|本地)", "", stripped).strip(" 、的")
    if 2 <= len(stripped) <= 6 and stripped not in _TOO_GENERIC_STANDALONE:
        return stripped
    if 2 <= len(a) <= 6 and a not in _TOO_GENERIC_STANDALONE and a not in ("企业", "老板", "人群", "用户", "客户", "家庭", "家长"):
        return a
    return ""


def _extract_pure_delivery_action(raw_offer: str, track_entity: str = "") -> str:
    """All-industry core delivery phrase extractor (3-12 chars, preserves A+ etc.)."""
    s = _clean_cn_segment(raw_offer, unwrap_parens=False)
    if not s:
        return ""
    candidates = [p.strip(" 、的-") for p in re.split(r"[、，,。；;\s]+", s) if p.strip(" 、的-")]
    chosen = ""
    for p in candidates:
        p_clean = _trim_cn_phrase_cleanly(p, max_len=12)
        if 3 <= len(p_clean) <= 12 and p_clean not in _TOO_GENERIC_STANDALONE and p_clean != track_entity:
            if "+" in p_clean or len(p_clean) >= 4:
                chosen = p_clean
                break
            if not chosen:
                chosen = p_clean
    if not chosen and candidates:
        chosen = _trim_cn_phrase_cleanly(candidates[0], max_len=10)
    return chosen


def _extract_pure_track_entity(raw_dir: str, raw_offer: str = "", raw_aud: str = "", full_context: str = "") -> Tuple[str, str]:
    """All-industry semantic slot extraction: returns (track_entity, secondary_entity) with zero mid-word chopping."""
    src = str(raw_dir or "").strip() or str(raw_offer or "").strip()
    if not src:
        return "", ""

    head = re.split(r"(?:——|—)", src)[0].strip()
    src_main = head if len(re.sub(r"\s+", "", head)) >= 4 else src
    if "：" in src_main or ":" in src_main:
        colon_head = re.split(r"[：:]", src_main, maxsplit=1)[0].strip()
        if len(re.sub(r"\s+", "", colon_head)) >= 4 and not re.search(r"方向|切口|目标", colon_head):
            src_main = colon_head

    m_paren = re.search(r"[（(]([^（）()]{2,56})[）)]", src_main)
    outer_raw = _PAREN_ANY_RE.sub("", src_main).strip()

    # Check if outer_raw follows "给/面向/帮 <audience> 做/提供/搭建 <service>"
    aud_prefix_domain = ""
    m_ga = re.search(
        r"^(?:给|面向|帮|帮助|针对|为)\s*([^做帮为，。；;\n]{2,24}?)\s*(?:做|提供|搭建|打造|设计|进行)\s*([^\n。；;]{3,48})",
        outer_raw,
    )
    if m_ga:
        aud_part_raw = m_ga.group(1)
        act_part_raw = m_ga.group(2)
        outer_clean = _clean_cn_segment(act_part_raw, unwrap_parens=False)
        aud_prefix_domain = _extract_pure_audience(aud_part_raw)
    else:
        outer_clean = _clean_cn_segment(outer_raw, unwrap_parens=False)

    outer_clean = re.sub(r"^(?:给|面向|帮|帮助|针对|为)", "", outer_clean).strip(" 、")
    # Strip redundant leading local qualifiers like 同城/本地 when remaining core >= 4 chars
    if re.match(r"^(?:同城|本地)", outer_clean) and len(outer_clean) >= 6:
        outer_clean = re.sub(r"^(?:同城|本地)", "", outer_clean).strip(" 、")
    outer_clean = re.sub(r"(?:服务|落地|方案|模式|方向)$", "", outer_clean).strip(" 、")
    outer_clean = _disambiguate_phrase(outer_clean, full_context=full_context or (src + " " + raw_aud + " " + raw_offer))

    # Split compound "A与B" / "A及B" / "A和B" FIRST so we keep primary service + secondary service cleanly
    secondary_clause = ""
    split_parts = [p.strip(" 、的") for p in re.split(r"(?:与|及|和|、)", outer_clean) if len(p.strip(" 、的")) >= 3]
    if len(split_parts) >= 2:
        p0 = _trim_cn_phrase_cleanly(split_parts[0], max_len=12)
        p1 = _trim_cn_phrase_cleanly(split_parts[1], max_len=10)
        for soft_tail in ("告别仪式策划", "仪式策划", "评估训练", "评估", "策划"):
            if p0.endswith(soft_tail) and len(p0) - len(soft_tail) >= 4:
                cand_p0 = p0[:-len(soft_tail)].strip(" 、的")
                if cand_p0 and cand_p0 not in _TOO_GENERIC_STANDALONE:
                    p0 = cand_p0
                    break
        outer_clean = _trim_cn_phrase_cleanly(p0, max_len=10) if len(p0) > 10 else p0
        if p1 and p1 not in outer_clean and p1 not in _TOO_GENERIC_STANDALONE:
            secondary_clause = p1
    else:
        for soft_tail in ("告别仪式策划", "仪式策划", "评估训练"):
            if outer_clean.endswith(soft_tail) and len(outer_clean) - len(soft_tail) >= 4:
                cand_o = outer_clean[:-len(soft_tail)].strip(" 、的")
                if cand_o and cand_o not in _TOO_GENERIC_STANDALONE:
                    outer_clean = cand_o
                    break
        outer_clean = _trim_cn_phrase_cleanly(outer_clean, max_len=12)

    # Prepend crisp domain hint from audience ONLY when service lacks its own domain anchor
    if aud_prefix_domain:
        aud_hint = _extract_domain_hint_from_audience(aud_prefix_domain)
        has_overlap = bool(aud_hint and any(ch in outer_clean for ch in aud_hint if "\u4e00" <= ch <= "\u9fff"))
        has_own_domain_lead = bool(
            re.match(r"^(?:宠物|青少年|少儿|儿童|产后|长者|老人|企业|跨境|亚马逊|硬件|自媒体|小众)", outer_clean)
        )
        needs_context = bool(
            re.match(r"^(?:[A-Za-z]\+|详情页|主图|视觉|减脂餐|生产流程|流程|数字化|试错|体验|规划|诊断|咨询|课程|培训)", outer_clean)
        )
        if not outer_clean or outer_clean in _TOO_GENERIC_STANDALONE:
            if outer_clean and aud_hint:
                outer_clean = "%s %s" % (aud_hint, outer_clean)
            elif aud_hint:
                outer_clean = aud_hint
            else:
                outer_clean = aud_prefix_domain
        elif (not has_overlap) and (not has_own_domain_lead) and needs_context and aud_hint:
            if len(aud_hint) + 1 + len(outer_clean) <= 13:
                outer_clean = "%s %s" % (aud_hint, outer_clean)
            else:
                outer_clean = "%s %s" % (aud_hint, _trim_cn_phrase_cleanly(outer_clean, max_len=9))

    outer_clean = re.sub(r"\s+", " ", outer_clean).strip(" 、，,的")

    # Extract concrete industry alias or secondary service from parentheses (e.g. 宠物殡葬, A+页面视觉)
    alias_clean = ""
    if m_paren:
        inner_raw = m_paren.group(1).strip()
        if not _PAREN_TACTIC_NOISE_RE.search(inner_raw):
            inner_clean = _clean_cn_segment(inner_raw, unwrap_parens=False)
            raw_inner_parts = [
                _trim_cn_phrase_cleanly(re.sub(r"^(?:面向|针对|给)[^的]{1,12}的", "", p).strip(" 、"), max_len=10)
                for p in re.split(r"(?:与|及|和|、|，|,)", inner_clean)
                if p.strip()
            ]
            scored_cands: List[Tuple[int, str]] = []
            for cand in raw_inner_parts:
                c_len = _compact_len(cand)
                if 3 <= c_len <= 10 and cand not in outer_clean and cand not in _TOO_GENERIC_STANDALONE:
                    score = (3 if "+" in cand else 0) + (1 if c_len >= 4 else 0)
                    scored_cands.append((score, cand))
            if scored_cands:
                scored_cands.sort(key=lambda x: x[0], reverse=True)
                alias_clean = scored_cands[0][1]

    secondary_entity = alias_clean or secondary_clause
    return outer_clean, secondary_entity


def _decompose_direction_clause(clause: str, excluded_terms: Set[str], full_context: str = "") -> List[str]:
    """Decompose a direction clause into crisp searchable phrases without losing >18-char cores or breaking A+."""
    out: List[str] = []
    if not clause or not str(clause).strip():
        return out

    raw = re.split(r"[，,；;]\s*(?:同时对|另外|并且同时|以实际成交)", str(clause).strip())[0].strip()
    track_entity, secondary_entity = _extract_pure_track_entity(raw, full_context=full_context)

    if _is_meaningful_phrase(track_entity, excluded_terms) and track_entity not in _TOO_GENERIC_STANDALONE:
        out.append(_trim_query(track_entity, 14))
    if secondary_entity and _is_meaningful_phrase(secondary_entity, excluded_terms) and secondary_entity not in _TOO_GENERIC_STANDALONE:
        t_sec = _trim_query(secondary_entity, 14)
        if t_sec and t_sec not in out:
            out.append(t_sec)

    # Also capture tail action like "并后期进行健康方向上的管理" -> "健康管理"
    m_tail = re.search(r"(?:并(?:后期)?进行|后期进行)\s*([^\n。；;，,]{2,16})", raw)
    if m_tail:
        t_tail = _disambiguate_phrase(
            _clean_cn_segment(re.sub(r"方向上的", "", m_tail.group(1))),
            full_context=full_context,
        )
        if _is_meaningful_phrase(t_tail, excluded_terms) and t_tail not in _TOO_GENERIC_STANDALONE:
            tt = _trim_query(t_tail, 14)
            if tt and tt not in out:
                out.append(tt)

    if not out:
        protected = _protect_special_tokens(raw)
        for seg in re.split(r"[，,。；;、·•・|｜/／+＋\n——]+", protected):
            seg_restored = _restore_special_tokens(seg)
            cleaned = _disambiguate_phrase(_clean_cn_segment(seg_restored), full_context=full_context)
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
    protected = _protect_special_tokens(clean_blk)
    for seg in re.split(r"[，,。；;、|｜/／+＋\n——]+", protected):
        seg_restored = _restore_special_tokens(seg)
        cleaned = _disambiguate_phrase(_clean_cn_segment(seg_restored), full_context=full_context)
        if not cleaned:
            continue
        if len(cleaned) > 14:
            sub = _decompose_direction_clause(seg_restored, excluded_terms, full_context=full_context)
            for sp in sub:
                if sp not in out:
                    out.append(sp)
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


def _dedupe_queries(queries: List[str], max_count: int = 5, max_len: int = 16) -> List[str]:
    out: List[str] = []
    for q in queries:
        q_clean = re.sub(r"\s+", " ", str(q or "")).strip(" ，,。；;：:、-—及与和的")
        # Preserve stage-3 intent suffixes intact without chopping AI替代 or 天花板
        has_s3 = ("AI替代" in q_clean) or ("天花板" in q_clean)
        q_final = q_clean if (has_s3 and len(q_clean) <= max(max_len, 18)) else _trim_query(q_clean, max_len)
        if _compact_len(q_final) < 3:
            continue
        if _is_near_dup(q_final, out):
            continue
        out.append(q_final)
        if len(out) >= max_count:
            break
    return out


def _compose_stage_query(anchor: str, suffix: str, stage: int) -> str:
    """Compose '<anchor> <suffix>' keeping <=16 chars whenever possible while NEVER dropping AI替代/天花板."""
    if not anchor:
        return ""
    if stage == 3:
        # Target <=16 chars with full suffix (e.g. "行业趋势 AI替代" = 9 chars, "市场规模 天花板" = 8 chars)
        max_anchor = 16 - 1 - len(suffix)  # 6 for suf1, 7 for suf2
        short_a = _compact_anchor(anchor, max_len=max(4, max_anchor))
        cand = "%s %s" % (short_a, suffix)
        if len(cand) <= 16:
            return cand
        # Collapse space inside suffix ("行业趋势AI替代" = 8 chars) to fit 7-char indivisible anchors in 16 chars
        tight_suf = suffix.replace(" ", "")
        cand2 = "%s %s" % (short_a, tight_suf)
        if len(cand2) <= 16:
            return cand2
        # Never drop AI替代 or 天花板 even for unusually long indivisible anchors
        return cand[:18] if len(cand) <= 18 else cand2
    else:
        max_anchor = 16 - 1 - len(suffix)  # 10 for stage 1 & 2 suffixes
        short_a = _compact_anchor(anchor, max_len=min(10, max(4, max_anchor)))
        cand = "%s %s" % (short_a, suffix)
        if len(cand) <= 16:
            return cand
        short_a2 = _compact_anchor(short_a, max_len=6)
        cand2 = "%s %s" % (short_a2, suffix)
        if len(cand2) <= 16:
            return cand2
        return "%s %s" % (short_a2, suffix.split(" ")[0])


def classify_business_archetype(context: str) -> str:
    """All-industry 7-archetype classifier aligned with Skill 3 V2.3 (zero case-hardcoding)."""
    c = str(context or "")
    if re.search(r"课程|培训|知识付费|实战营|小班|教学|考证|训练营|辅导|私教|工作坊", c):
        return "training_education"
    if re.search(r"电商|亚马逊|独立站|淘宝|拼多多|抖音小店|跨境|详情页|主图|视觉|设计|代运营|品牌出海|A\+", c, re.IGNORECASE):
        return "ecommerce_creative"
    if re.search(r"康复|矫正|产后|盆底|体态|脊柱|理疗|中医|营养|减脂|体检|心理|医美|齿科|健康|养生|养老|托育", c):
        if re.search(r"企业|资金|财务|财税|现金流", c):
            return "tob_professional"
        return "health_rehab_local"
    if re.search(r"宠物|殡葬|善终|婚庆|婚礼|家政|收纳|回忆录|故事|摄影|旅游|露营|兴趣|爱好|手办|手作|茶室|咖啡", c):
        return "lifestyle_emotional"
    if re.search(r"AI工作流|工作流|自动化|智能体|软件|SaaS|小程序|系统开发|数据治理|IT", c, re.IGNORECASE):
        return "ai_digital_tool"
    if re.search(r"企业|财务|财税|资金|现金流|法务|合规|供应链|招商|咨询|顾问|B2B|ToB|工厂|制造业|生产流程", c, re.IGNORECASE):
        return "tob_professional"
    return "general_vertical"


def _detect_is_low_ticket_2c(context: str, main_price_cny: Optional[float] = None) -> bool:
    is_b2b = bool(_B2B_CUE_RE.search(context or ""))
    if _LOW_TICKET_2C_CUE_RE.search(context or "") and not is_b2b:
        return True
    if (main_price_cny is not None) and (float(main_price_cny) < 1000.0) and (not is_b2b):
        return True
    return False


def build_wave2_queries(
    stage: int,
    track_entity: str,
    secondary_entity: str = "",
    keywords: Optional[List[str]] = None,
    audience: str = "",
    offer: str = "",
    archetype: str = "",
    is_low_ticket_2c: bool = False,
) -> Dict[str, Any]:
    """Deterministically generate stage-adaptive wave2_queries contract object for stage 1 / 2 / 3."""
    st = stage if stage in (1, 2, 3) else 1
    kws = [str(k or "").strip() for k in (keywords or []) if str(k or "").strip()]

    base = str(track_entity or "").strip()
    if not base and kws:
        for k in kws:
            if not re.search(r"(?:竞品|报价|获客|交付|行业趋势|市场规模|痛点|避坑|收费|价格)", k):
                base = k
                break
        if not base:
            base = kws[0]
    base = re.sub(r"\s*(?:竞品|报价|获客|交付|收费|价格|痛点|避坑|行业趋势|市场规模|AI替代|天花板).*$", "", base).strip()
    base = base.split("、")[0].strip() or "细分专业服务"
    if "知识付费" in base and not _SAAS_SCHOOL_INTENT_RE.search(base):
        base = base.replace("知识付费", "课程培训").strip()

    anchor = _trim_cn_phrase_cleanly(base, max_len=12)
    sec = _trim_cn_phrase_cleanly(secondary_entity, max_len=10) if secondary_entity else ""
    if not sec and len(kws) >= 2:
        cand2 = re.sub(r"\s*(?:行业趋势|AI替代|市场规模|天花板|竞品|报价|获客|交付|痛点|避坑|收费|价格).*$", "", kws[1]).strip()
        if cand2 and cand2 != anchor and cand2 != audience and 3 <= len(cand2) <= 10:
            sec = cand2

    ctx = " ".join([anchor, sec, str(audience or ""), str(offer or ""), " ".join(kws)])
    arch = archetype or classify_business_archetype(ctx)
    pair_expr = "%s OR %s" % (anchor, sec) if (sec and sec not in anchor and anchor not in sec) else anchor

    if st == 1:
        return {
            "stage": 1,
            "schema_version": "1.0",
            "anchor": anchor,
            "archetype": arch,
            "is_low_ticket_2c": bool(is_low_ticket_2c),
            "queries": [],
        }

    if st == 2:
        # Aligned with Skill 2 Wave 2 three dimensions (free alternatives/complaints, benchmark revenue/efficiency, high-ticket/partner delivery)
        if is_low_ticket_2c:
            q1 = "%s 智商税 OR 退费 OR 踩坑 OR 免费替代 免费攻略 付费率 天花板" % pair_expr
        else:
            q1 = "%s 智商税 OR 退费 OR 踩坑 OR 免费替代 买家差评" % pair_expr

        if arch == "training_education":
            q2 = "%s 头部实战营 OR 课程 收费标准 营收 人效 OR cohort course pricing review Maven" % pair_expr
            q3 = "%s 收费标准 高客单套餐 助教 OR 轻合伙人 交付分工 复购率" % pair_expr
        elif arch == "ecommerce_creative":
            q2 = "%s 头部设计工作室 报价 营收 人效 OR ecommerce creative agency pricing retainer review" % pair_expr
            q3 = "%s 报价 高客单套餐 设计师外包 OR 轻合伙人 交付分工 返工率" % pair_expr
        elif arch == "health_rehab_local":
            q2 = "%s 头部连锁 收费标准 门店营收 人效 OR rehab wellness clinic pricing retention" % pair_expr
            q3 = "%s 套餐价格 高客单 康复师 OR 轻合伙人 分润 交付标准化" % pair_expr
        elif arch == "lifestyle_emotional":
            q2 = "%s 头部品牌 套餐价格 营收 兴衰 OR niche lifestyle service pricing review shutdown" % pair_expr
            q3 = "%s 收费标准 高客单定制套餐 异业合作 OR 轻合伙人 交付分工" % pair_expr
        elif arch == "ai_digital_tool":
            q2 = "%s 头部服务商 报价 营收 人效 OR AI workflow automation agency pricing retainer review" % pair_expr
            q3 = "%s 报价 阶梯套餐 交付外包 OR 轻合伙人 分润 运维边界" % pair_expr
        elif arch == "tob_professional":
            q2 = "%s 头部咨询 报价 营收 人效 OR fractional B2B advisory pricing retainer review" % pair_expr
            q3 = "%s 收费标准 高客单 顾问合伙人 交付分工 续费率" % pair_expr
        else:
            q2 = "%s 头部同行 收费标准 营收 人效 OR vertical service benchmark pricing review shutdown" % pair_expr
            q3 = "%s 收费标准 高客单套餐 轻合伙人 交付分工 复购" % pair_expr

        if is_low_ticket_2c and "关停" not in q2:
            q2 = "%s 关停 OR 免费替代" % q2

        queries = [
            {"id": "W2-1", "label": "免费替代、退费差评与竞品吐槽", "query": q1},
            {"id": "W2-2", "label": "海外/国内成熟标杆定价、营收人效与兴衰案例", "query": q2},
            {"id": "W2-3", "label": "高客单套餐设计与轻合伙人交付分工", "query": q3},
        ]
        return {
            "stage": 2,
            "schema_version": "1.0",
            "anchor": anchor,
            "archetype": arch,
            "is_low_ticket_2c": bool(is_low_ticket_2c),
            "queries": queries,
        }

    # st == 3: Aligned with Skill 3 V2.3 seven business archetypes
    if arch == "training_education":
        q1 = "国内 %s 市场规模 增速 统计公报 OR 白皮书 行业淘汰趋势" % pair_expr
        q2 = "%s 免费AI OR 豆包 OR DeepSeek 免费教程 替代冲击 头部AI提效案例" % pair_expr
        q3 = "%s 头部机构 OR 垂直实战营 年营收 500万 OR 2000万 团队人数 人效 毛利率" % pair_expr
    elif arch == "ecommerce_creative":
        q1 = "国内 %s 行业市场规模 增速 跨境白皮书 OR 统计数据 淘汰洗牌" % pair_expr
        q2 = "%s 免费AI作图 OR 即梦 OR Midjourney OR 豆包 替代冲击 头部AI提效案例" % pair_expr
        q3 = "%s 头部设计工作室 OR 服务商 年营收 500万 OR 2000万 团队架构 人效 毛利率" % pair_expr
    elif arch == "health_rehab_local":
        q1 = "国内 %s 市场规模 渗透率 卫健委 OR 行业白皮书 增速 洗牌趋势" % pair_expr
        q2 = "%s 免费AI评估 OR 居家免费视频 OR 豆包 替代冲击 线下复购留存" % pair_expr
        q3 = "%s 头部连锁 OR 工作室 年营收 500万 OR 2000万 门店人效 师资复制 毛利率" % pair_expr
    elif arch == "lifestyle_emotional":
        q1 = "国内 %s 市场规模 增速 消费白皮书 OR 行业报告 头部淘汰趋势" % pair_expr
        q2 = "%s 免费AI工具 OR 豆包 OR DeepSeek 替代冲击 体验不可替代环节" % pair_expr
        q3 = "%s 头部品牌 OR 连锁门店 年营收 500万 OR 2000万 团队架构 人效 毛利率" % pair_expr
    elif arch == "ai_digital_tool":
        q1 = "国内 %s 市场规模 增速 行业白皮书 大厂入局 淘汰洗牌" % pair_expr
        q2 = "%s 免费大模型 OR 扣子 OR 平台内置AI 替代冲击 头部交付提效案例" % pair_expr
        q3 = "%s 头部服务商 OR 轻咨询工作室 年营收 500万 OR 2000万 团队架构 人效 毛利率" % pair_expr
    elif arch == "tob_professional":
        q1 = "国内 %s 市场规模 增速 统计公报 OR 行业白皮书 行业洗牌趋势" % pair_expr
        q2 = "%s 免费AI OR 豆包 OR DeepSeek OR 行业智能体 替代冲击 头部AI提效案例" % pair_expr
        q3 = "%s 头部咨询 OR 专业服务机构 年营收 500万 OR 2000万 团队架构 人效 毛利率" % pair_expr
    else:
        q1 = "国内 %s 市场规模 增速 统计公报 OR 白皮书 头部淘汰趋势" % pair_expr
        q2 = "%s 免费AI OR 豆包 OR DeepSeek 替代冲击 头部AI提效案例" % pair_expr
        q3 = "%s 头部同行 年营收 500万 OR 2000万 团队架构 人效 毛利率" % pair_expr

    queries = [
        {"id": "W2-1", "label": "行业3年市场规模、增速与头部淘汰趋势", "query": q1},
        {"id": "W2-2", "label": "18个月免费AI工具替代冲击与头部AI提效案例", "query": q2},
        {"id": "W2-3", "label": "年营收500万-2000万+头部同行团队架构、人效与毛利壁垒", "query": q3},
    ]
    return {
        "stage": 3,
        "schema_version": "1.0",
        "anchor": anchor,
        "archetype": arch,
        "is_low_ticket_2c": bool(is_low_ticket_2c),
        "queries": queries,
    }


def analyze_manual_keywords(
    stage: int,
    keywords: List[str],
    focus: str = "",
    competitors: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Derive structured track_entity, archetype, and wave2_queries for manual-only keyword requests."""
    st = stage if stage in (1, 2, 3) else 1
    kws = [str(k or "").strip() for k in (keywords or []) if str(k or "").strip()]
    base = ""
    sec = ""
    for k in kws:
        cleaned = re.sub(
            r"\s*(?:痛点|避坑|收费|价格|竞品|报价|获客|交付|行业趋势|市场规模|AI替代|天花板).*$",
            "",
            k,
        ).strip()
        cleaned = _disambiguate_phrase(_clean_cn_segment(cleaned), full_context=" ".join(kws + [focus])) or cleaned
        if cleaned and not base:
            base = _trim_cn_phrase_cleanly(cleaned, max_len=12)
        elif cleaned and cleaned != base and not sec and cleaned not in _TOO_GENERIC_STANDALONE:
            sec = _trim_cn_phrase_cleanly(cleaned, max_len=10)
    if not base and kws:
        base = _trim_cn_phrase_cleanly(kws[0], max_len=12)

    ctx = " ".join(kws + [focus or ""] + list(competitors or []))
    arch = classify_business_archetype(ctx)
    is_low_2c = _detect_is_low_ticket_2c(ctx, main_price_cny=None)
    w2 = build_wave2_queries(
        stage=st,
        track_entity=base,
        secondary_entity=sec,
        keywords=kws,
        archetype=arch,
        is_low_ticket_2c=is_low_2c,
    )
    return {
        "track_entity": base,
        "secondary_entity": sec,
        "archetype": arch,
        "is_low_ticket_2c": is_low_2c,
        "wave2_queries": w2,
    }


def split_stage1_deterministic(stage1_text: str, stage: int = 1) -> Dict[str, Any]:
    """Primary deterministic pure-stdlib Chinese business query splitter & Wave 2 planner."""
    st = stage if stage in (1, 2, 3) else 1
    raw_text = str(stage1_text or "")[:MAX_STAGE1_CHARS]
    yaml_parsed = parse_handoff_yaml_text(raw_text)

    # Strip fenced YAML blocks from free-text body before running Lesson-1 regexes so YAML keys never leak
    non_yaml_text = _YAML_FENCE_RE.sub(" ", raw_text) if yaml_parsed.get("has_yaml") else raw_text
    cleaned_raw = _clean_raw_input(non_yaml_text)
    positive_text, excluded_terms = _extract_and_strip_exclusions(cleaned_raw)

    cn_handoff = _parse_chinese_handoff_labels(positive_text) if not yaml_parsed.get("has_yaml") else {
        "business_direction": "",
        "target_audience": "",
        "core_offer": "",
    }

    candidates = _parse_candidates(positive_text) if not yaml_parsed.get("has_yaml") else {}
    selected_dir = ""
    raw_aud = ""
    raw_offer = ""
    handoff_metrics: Dict[str, Any] = {}

    if yaml_parsed.get("has_yaml"):
        selected_dir = yaml_parsed.get("business_direction") or ""
        raw_aud = yaml_parsed.get("target_audience") or ""
        raw_offer = yaml_parsed.get("core_offer") or ""
        handoff_metrics = yaml_parsed.get("handoff_metrics") or {}
    elif cn_handoff.get("business_direction"):
        selected_dir = cn_handoff["business_direction"]
        raw_aud = cn_handoff.get("target_audience") or ""
        raw_offer = cn_handoff.get("core_offer") or ""
    else:
        selected_dir = _extract_selected_direction(positive_text, candidates)
        if not selected_dir and candidates.get("1"):
            selected_dir = candidates["1"]
        raw_aud = cn_handoff.get("target_audience") or ""
        raw_offer = cn_handoff.get("core_offer") or ""

    m2_solve = _extract_slot(positive_text, (r"擅长解决[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m2_role = _extract_slot(positive_text, (r"在用户眼里我是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m2_ability = _extract_slot(positive_text, (r"核心(?:通用)?能力[^：:【\n]{0,18}[：:]?\s*【([^】]+)】",))
    m1_carrier = _extract_slot(positive_text, (r"载体[/／]实现形式是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    m1_assets = _extract_slot(positive_text, (r"核心资产是[^：:【\n]{0,6}[：:]?\s*【([^】]+)】",))
    start_card = _extract_slot(positive_text, (r"【起点记录[^】]*】\s*([^\n【]+(?:\n[^\n【]+)*)",))

    full_ctx = " ".join([selected_dir, raw_aud, raw_offer, positive_text])

    # Unified semantic slot extraction
    track_entity, secondary_entity = _extract_pure_track_entity(
        selected_dir,
        raw_offer=raw_offer,
        raw_aud=raw_aud,
        full_context=full_ctx,
    )
    audience = _extract_pure_audience(raw_aud)
    if not audience and selected_dir:
        m_ga_aud = re.search(
            r"(?:给|面向|帮|帮助|针对|为)\s*([^做帮为，。；;\n]{2,24}?)\s*(?:做|提供|搭建|打造|设计|进行)",
            selected_dir,
        )
        if m_ga_aud:
            audience = _extract_pure_audience(m_ga_aud.group(1))
    offer = _extract_pure_delivery_action(raw_offer, track_entity=track_entity)

    primary_phrases: List[str] = []
    if track_entity and _is_meaningful_phrase(track_entity, excluded_terms) and track_entity not in _TOO_GENERIC_STANDALONE:
        primary_phrases.append(_trim_query(track_entity, 14))
    if secondary_entity and _is_meaningful_phrase(secondary_entity, excluded_terms) and secondary_entity not in _TOO_GENERIC_STANDALONE:
        sec_t = _trim_query(secondary_entity, 14)
        if sec_t and sec_t not in primary_phrases:
            primary_phrases.append(sec_t)
    if offer and offer not in track_entity and _is_meaningful_phrase(offer, excluded_terms) and offer not in _TOO_GENERIC_STANDALONE:
        off_t = _trim_query(offer, 14)
        if off_t and off_t not in primary_phrases:
            primary_phrases.append(off_t)

    # Supplement from selected_dir clause decomposition if primary_phrases is still sparse
    if selected_dir and len(primary_phrases) < 2:
        for p in _decompose_direction_clause(selected_dir, excluded_terms, full_context=full_ctx):
            if p not in primary_phrases:
                primary_phrases.append(p)

    secondary_phrases: List[str] = []
    if len(_dedupe_queries(primary_phrases, max_count=4)) < 2:
        secondary_blocks = (m2_solve + m2_ability) if primary_phrases else (m2_ability + m2_solve + m1_carrier + m1_assets + m2_role)
        for blk in secondary_blocks:
            secondary_phrases.extend(_extract_phrases_from_block(blk, excluded_terms, full_context=full_ctx))

    if not primary_phrases and any("流程" in b for b in m2_ability + m2_solve):
        if any("中小组织" in b or "中小企业" in b for b in m2_solve):
            secondary_phrases.insert(0, "中小组织 流程梳理")
        else:
            secondary_phrases.insert(0, "企业流程梳理")

    fallback_phrases: List[str] = []
    if not primary_phrases:
        for blk in (start_card or [positive_text]):
            fallback_phrases.extend(_extract_phrases_from_block(blk, excluded_terms, full_context=full_ctx))

    ordered_cores = _dedupe_queries(primary_phrases + secondary_phrases + fallback_phrases, max_count=6)

    if not ordered_cores:
        protected_pos = _protect_special_tokens(positive_text)
        for tok in re.findall(r"[\u4e00-\u9fffA-Za-z_]{2,14}", protected_pos):
            tok_r = _restore_special_tokens(tok)
            cleaned_tok = _disambiguate_phrase(_clean_cn_segment(tok_r), full_context=full_ctx)
            if _is_meaningful_phrase(cleaned_tok, excluded_terms) and cleaned_tok not in _TOO_GENERIC_STANDALONE:
                ordered_cores.append(cleaned_tok)
                if len(ordered_cores) >= 3:
                    break

    if not track_entity and ordered_cores:
        track_entity = _trim_cn_phrase_cleanly(ordered_cores[0], max_len=12)
    if not secondary_entity and len(ordered_cores) >= 2:
        secondary_entity = _trim_cn_phrase_cleanly(ordered_cores[1], max_len=10)

    region_primary = " ".join([selected_dir, raw_aud])
    region_fallback = " ".join(start_card) if start_card else (positive_text if not selected_dir else "")
    region = _extract_region(region_primary, region_fallback)
    competitors = _extract_competitors(raw_text, excluded_terms)

    suf1, suf2 = STAGE_SUFFIX_PAIRS.get(st, STAGE_SUFFIX_PAIRS[1])
    final_queries: List[str] = []

    if ordered_cores:
        core1 = ordered_cores[0]
        final_queries.append(core1)

        if len(ordered_cores) >= 2:
            final_queries.append(ordered_cores[1])

        q_s1 = _compose_stage_query(track_entity or core1, suf1, stage=st)
        if q_s1:
            final_queries.append(q_s1)

        anchor2_src = ordered_cores[1] if len(ordered_cores) >= 2 else (track_entity or core1)
        q_s2 = _compose_stage_query(anchor2_src, suf2, stage=st)
        if q_s2:
            final_queries.append(q_s2)

        if len(ordered_cores) >= 3:
            final_queries.append(ordered_cores[2])

    keywords = _dedupe_queries(final_queries, max_count=5, max_len=16)

    if not keywords:
        raw_fallback = _disambiguate_phrase(_clean_cn_segment(positive_text), full_context=full_ctx)
        raw_fallback = _trim_cn_phrase_cleanly(raw_fallback, max_len=12)
        if raw_fallback and _is_meaningful_phrase(raw_fallback, excluded_terms):
            keywords = [raw_fallback]
            if not track_entity:
                track_entity = raw_fallback

    main_label = _trim_query(track_entity or (ordered_cores[0] if ordered_cores else ""), 26)
    stage_focus = STAGE_FOCUS_LABELS.get(st, STAGE_FOCUS_LABELS[1])
    focus = ("主方向：%s｜聚焦：%s" % (main_label, stage_focus)) if main_label else stage_focus

    arch_ctx = " ".join([track_entity, secondary_entity, audience, offer, selected_dir, raw_offer, " ".join(keywords)])
    archetype = classify_business_archetype(arch_ctx)
    main_price = _estimate_main_offer_price(raw_offer or selected_dir, handoff_metrics=handoff_metrics)
    is_low_ticket_2c = _detect_is_low_ticket_2c(arch_ctx, main_price_cny=main_price)
    wave2_queries = build_wave2_queries(
        stage=st,
        track_entity=track_entity,
        secondary_entity=secondary_entity,
        keywords=keywords,
        audience=audience,
        offer=offer,
        archetype=archetype,
        is_low_ticket_2c=is_low_ticket_2c,
    )

    return {
        "keywords": keywords[:5],
        "competitors": competitors[:5],
        "region": region,
        "focus": focus[:120],
        "excluded_count": len(excluded_terms),
        "track_entity": track_entity,
        "secondary_entity": secondary_entity,
        "audience": audience,
        "offer": offer,
        "archetype": archetype,
        "is_low_ticket_2c": is_low_ticket_2c,
        "wave2_queries": wave2_queries,
    }


def _try_llm_split(stage1_text: str, stage: int) -> Optional[Dict[str, Any]]:
    """Optional low-confidence fallback LLM splitter (<=4s timeout); never preempts confident deterministic output."""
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
        "你是商业调研拆词器。请从用户粘贴的内容中，提取3-5个干净的中文市场搜索短语（每条4-16字）。"
        "硬规则：1.严格锁定用户最终选定的主方向；2.严禁把硬红线/能力负债/不做/排除项里的词放入搜索词；"
        "3.严禁使用泛词（一人公司、OPC、陪跑、副业、变现、商业模式、公司法、工商注册、审计、yaml、交接底料）；"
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
            c = _disambiguate_phrase(_clean_cn_segment(str(k or "")), full_context=stage1_text)
            if _is_meaningful_phrase(c, excluded_terms) and c not in _TOO_GENERIC_STANDALONE:
                clean_kws.append(_trim_query(c, 16))
        clean_kws = _dedupe_queries(clean_kws, max_count=5)
        if len(clean_kws) < 2:
            return None
        comps = [str(x).strip()[:24] for x in (parsed.get("competitors") or []) if str(x or "").strip()][:5]
        reg = str(parsed.get("region") or "").strip()[:30]
        foc = str(parsed.get("focus") or "").strip()[:120]
        meta = analyze_manual_keywords(stage=stage, keywords=clean_kws, focus=foc, competitors=comps)
        return {
            "keywords": clean_kws,
            "competitors": comps,
            "region": reg,
            "focus": foc or stage_hint,
            "track_entity": meta["track_entity"],
            "secondary_entity": meta["secondary_entity"],
            "audience": "",
            "offer": "",
            "archetype": meta["archetype"],
            "is_low_ticket_2c": meta["is_low_ticket_2c"],
            "wave2_queries": meta["wave2_queries"],
        }
    except Exception:
        return None


def split_stage1_text(stage1_text: str, stage: int = 1) -> Dict[str, Any]:
    """Deterministic primary splitter with optional low-confidence LLM fallback."""
    det = split_stage1_deterministic(stage1_text, stage)
    if det.get("track_entity") and len(det.get("keywords") or []) >= 2:
        return det
    llm_res = _try_llm_split(stage1_text, stage)
    if llm_res and llm_res.get("keywords"):
        return llm_res
    return det

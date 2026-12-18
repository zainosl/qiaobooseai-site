#!/usr/bin/env python3
"""Extract structured handoff packs, verdict summary, and 5-step table from Tool 1/2/3 reports."""

import re
from typing import Any, Dict, List


def _clean_md_inline(text: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text or "")
    s = re.sub(r"[*_`#>]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_handoff_pack(tool_key: str, report_md: str) -> str:
    """Extract Chapter 6 handoff pack for chaining Tool 1 -> Tool 2 or Tool 2 -> Tool 3."""
    if not report_md or tool_key == "tool3":
        return ""
    patterns = [
        r"(^##\s*[六6][、.．\s].*?交接底料包.*$[\s\S]*)$",
        r"(^##\s*.*?工具\s*[23]\s*交接底料包.*$[\s\S]*)$",
        r"(^###?\s*.*?交接底料包.*$[\s\S]*)$",
    ]
    for pat in patterns:
        m = re.search(pat, report_md, flags=re.MULTILINE)
        if m:
            pack = m.group(1).strip()
            # Keep within target tool's max_length
            max_len = 7800 if tool_key == "tool1" else 9800
            return pack[:max_len]
    return ""


def extract_five_step_table(report_md: str) -> str:
    """Extract the core 商业模式五步法 Markdown table for homework card export."""
    if not report_md:
        return ""
    # Find section mentioning 五步法 or 作业底稿 or 交付物
    sec_m = re.search(
        r"(^##+\s*[^\n]*(?:商业模式五步法|五步法|作业底稿|交付物)[^\n]*\n[\s\S]{0,6000}?)(?=\n##\s|\Z)",
        report_md,
        flags=re.MULTILINE,
    )
    search_space = sec_m.group(1) if sec_m else report_md
    # Grab first substantial Markdown table (at least 3 lines with pipes)
    lines = search_space.splitlines()
    table_lines: List[str] = []
    in_table = False
    for line in lines:
        if line.strip().startswith("|") and line.strip().endswith("|"):
            in_table = True
            table_lines.append(line)
        elif in_table:
            if len(table_lines) >= 3:
                break
            table_lines = []
            in_table = False
    if len(table_lines) >= 3:
        return "\n".join(table_lines)
    return ""


def extract_summary(tool_key: str, report_md: str) -> Dict[str, Any]:
    """Extract concise verdict, traffic light, and 3-line battle report snippet."""
    if not report_md:
        return {"verdict": "", "light": "", "cut": "", "battle_report": ""}

    # Detect green / yellow / red signal in first 2500 chars
    head = report_md[:2800]
    light = "未标注"
    if any(k in head for k in ("🔴", "红灯", "建议止损", "硬伤", "不建议押注", "直接叫停")):
        light = "🔴 红灯预警"
    elif any(k in head for k in ("🟡", "黄灯", "需修正", "有条件推进", "谨慎")):
        light = "🟡 黄灯校准"
    elif any(k in head for k in ("🟢", "绿灯", "值得押", "可推进", "跑得通", "成立")):
        light = "🟢 绿灯通过"

    # Extract concise headline/verdict from Chapter 1
    verdict = ""
    for pat in [
        r"(?:总结论|核心结论|最终判定|一句话结论|综合结论)[^：:\n]*[：:]\s*([^\n]{8,160})",
        r">\s*\*\*[^*\n]{2,20}\*\*[：:]\s*([^\n]{10,160})",
    ]:
        m = re.search(pat, head)
        if m:
            verdict = _clean_md_inline(m.group(1))[:140]
            break
    if not verdict:
        for line in head.splitlines():
            clean = _clean_md_inline(line)
            if len(clean) >= 18 and not line.strip().startswith(("#", "|", "```", "---")):
                verdict = clean[:140]
                break

    # Extract cut/direction snippet
    cut = ""
    m_cut = re.search(r"(?:优先切口|锁定切口|选定方向|目标方向|生意定位)[^：:\n]*[：:]\s*([^\n]{6,100})", head)
    if m_cut:
        cut = _clean_md_inline(m_cut.group(1))[:90]

    # Build ready-to-copy 3-line battle report template for WeChat group submission
    tool_label = {"tool1": "工具 1（第1层排雷）", "tool2": "工具 2（第2层排雷）", "tool3": "工具 3（第3层排雷）"}.get(tool_key, tool_key)
    battle_lines = [
        f"【第 2 站 · {tool_label} 排雷战报】",
        f"1️⃣ 结论与信号：{light}" + (f"｜{verdict}" if verdict else ""),
        f"2️⃣ 聚焦切口：{cut or '（请补充你确认的切口/细分人群）'}",
        "3️⃣ 亲手核对与下一步动作：（请补充你花 10 分钟在真实平台核对后的 1 条确认/修正）",
    ]

    return {
        "light": light,
        "verdict": verdict,
        "cut": cut,
        "has_handoff": bool(extract_handoff_pack(tool_key, report_md)),
        "has_five_step_table": bool(extract_five_step_table(report_md)),
        "battle_report": "\n".join(battle_lines),
        "char_count": len(report_md),
    }

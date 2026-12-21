#!/usr/bin/env python3
"""Clean Dify temporary download banners and extract structured handoff packs, verdict summary, and 5-step table."""
import re
from typing import Any, Dict, List


def clean_report_markdown(report_md: str) -> str:
    """Strip legacy Dify 5-minute expiring download callout blocks from top/bottom of Tool 1 reports."""
    if not report_md:
        return ""
    text = report_md.replace("\r\n", "\n")
    # Remove blockquote blocks mentioning Dify 5-minute expiring links / upload.dify.ai
    lines = text.split("\n")
    out: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if lines[i].lstrip().startswith(">"):
            blk: List[str] = []
            while i < n and lines[i].lstrip().startswith(">"):
                blk.append(lines[i])
                i += 1
            blk_txt = "\n".join(blk)
            if ("upload.dify.ai" in blk_txt) or ("5 分钟内有效" in blk_txt) or ("5分钟内有效" in blk_txt):
                # Also drop an adjacent standalone --- divider right before or after
                while out and (not out[-1].strip() or re.fullmatch(r"-{3,}", out[-1].strip())):
                    out.pop()
                while i < n and (not lines[i].strip() or re.fullmatch(r"-{3,}", lines[i].strip())):
                    i += 1
                continue
            out.extend(blk)
        else:
            out.append(lines[i])
            i += 1
    return "\n".join(out).strip()


def _clean_md_inline(text: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text or "")
    s = re.sub(r"[*_`#>]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_handoff_pack(tool_key: str, report_md: str) -> str:
    """Extract Chapter 6 handoff pack for chaining Tool 1 -> Tool 2 or Tool 2 -> Tool 3."""
    if not report_md or tool_key == "tool3":
        return ""
    cleaned = clean_report_markdown(report_md)
    patterns = [
        r"(^##\s*[六6][、.．\s].*(?:底料|工具\s*[23]).*$[\s\S]*)$",
        r"(^##\s*.*(?:交接底料包|核心底料|给下一关).*$[\s\S]*)$",
        r"(^###?\s*.*(?:交接底料包|核心底料).*$[\s\S]*)$",
        r"(^##\s*[六6][、.．\s].*$[\s\S]*)$",
    ]
    for pat in patterns:
        m = re.search(pat, cleaned, flags=re.MULTILINE)
        if m:
            pack = m.group(1).strip()
            max_len = 7800 if tool_key == "tool1" else 9800
            return pack[:max_len]
    return ""


def extract_five_step_table(report_md: str) -> str:
    """Extract the core 商业模式五步法 Markdown table for homework card export."""
    if not report_md:
        return ""
    sec_m = re.search(
        r"(^##+\s*[^\n]*(?:商业模式五步法|五步法|作业底稿|交付物)[^\n]*\n[\s\S]{0,6000}?)(?=\n##\s|\Z)",
        report_md,
        flags=re.MULTILINE,
    )
    search_space = sec_m.group(1) if sec_m else report_md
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
    """Extract concise verdict, traffic light, and one-line summary snippet."""
    cleaned = clean_report_markdown(report_md or "")
    if not cleaned:
        return {"verdict": "", "light": "", "cut": "", "one_line_summary": ""}

    # Focus on Chapter 1 conclusion section first (first ~2400 chars)
    head = cleaned[:2400]
    m_ch1 = re.search(r"(###\s*[^\n]*(?:1\s*句话总结|一句话总结|一句话|总结论|核心结论)[^\n]*\n[\s\S]{0,900}?)(?=\n###?\s|\Z)", head)
    if not m_ch1:
        m_ch1 = re.search(r"(##\s*[^\n]*(?:1\s*句话总结|一句话总结|先说结论|总结论|核心结论)[^\n]*\n[\s\S]{0,1200}?)(?=\n##\s|\Z)", head)
    verdict_zone = m_ch1.group(1) if m_ch1 else head[:1200]

    # Careful traffic-light detection that respects negation ("没有...致命硬伤" != red!)
    vz_no_neg = re.sub(r"(?:没有|无|不存在|避开|绕开)[^。！？\n]{0,12}(?:硬伤|红灯|止损)", "", verdict_zone)
    light = "未标注"
    if any(k in vz_no_neg for k in ("🔴", "红灯预警", "建议止损", "直接叫停", "不建议押注", "存在致命硬伤", "有硬伤")):
        light = "🔴 红灯预警"
    elif any(k in vz_no_neg for k in ("🟡", "黄灯", "有条件推进", "谨慎推进", "需先修正", "先纠偏")):
        light = "🟡 黄灯校准"
    elif any(k in verdict_zone for k in ("🟢", "绿灯", "完全成立", "值得押", "可推进", "跑得通", "大方向成立", "值得干")):
        light = "🟢 绿灯通过"

    # Extract concise headline/verdict (prioritize explicit 1句话总结 / 一句话总结)
    verdict = ""
    for pat in [
        r"(?:1\s*句话总结|一句话总结|一句话核心结论|本档\s*1\s*句话核心结论|一句话结论)[^：:\n]*[：:]\s*([^\n]{8,180})",
        r"(?:总结论|核心结论|最终判定|综合结论)[^：:\n]*[：:]\s*([^\n]{8,160})",
    ]:
        m_exp = re.search(pat, cleaned[:3600])
        if m_exp:
            verdict = _clean_md_inline(m_exp.group(1))[:160]
            break
    if not verdict and m_ch1:
        for ln in m_ch1.group(1).splitlines()[1:]:
            c = _clean_md_inline(ln)
            if len(c) >= 14 and not ln.strip().startswith(("#", "|", "```", "---")):
                verdict = c[:160]
                break
    if not verdict:
        m = re.search(r">\s*\*\*[^*\n]{2,20}\*\*[：:]\s*([^\n]{10,160})", head)
        if m:
            verdict = _clean_md_inline(m.group(1))[:160]
    if not verdict:
        for line in head.splitlines():
            clean = _clean_md_inline(line)
            if len(clean) >= 18 and not line.strip().startswith(("#", "|", "```", "---")):
                verdict = clean[:160]
                break

    cut = ""
    for pat in [
        r"(?:建议把你的卖法直接升级成|主力卖法|优先切口|锁定切口|选定方向|目标方向|生意定位)[^：:\n]*[：:]\s*([^\n]{6,120})",
    ]:
        m_cut = re.search(pat, cleaned[:3600])
        if m_cut:
            cut = _clean_md_inline(m_cut.group(1))[:90]
            break

    tool_label = {"tool1": "第 1 档（预期 1–2）", "tool2": "第 2 档（预期 3–4）", "tool3": "第 3 档（上限 5+）"}.get(tool_key, tool_key)
    parts: List[str] = [f"【第 2 站 · {tool_label} 1 句话总结】"]
    if verdict:
        if light != "未标注" and light not in verdict:
            parts.append(f"{light}｜{verdict}")
        else:
            parts.append(verdict)
    elif light != "未标注":
        parts.append(light)
    if cut and cut not in "".join(parts):
        parts.append(f"（聚焦切口：{cut}）")
    one_line_summary = "".join(parts)

    return {
        "light": light,
        "verdict": verdict,
        "cut": cut,
        "has_handoff": bool(extract_handoff_pack(tool_key, cleaned)),
        "has_five_step_table": bool(extract_five_step_table(cleaned)),
        "one_line_summary": one_line_summary,
        "char_count": len(cleaned),
    }

#!/usr/bin/env python3
"""Zero-dependency Python 3 stdlib OOXML (.docx) generator with tables, clickable links, and embedded Mermaid PNGs."""

import base64
import io
import re
import struct
import zipfile
from typing import Dict, List, Optional, Tuple
from xml.sax.saxutils import escape as xml_escape


def _png_dimensions(png_bytes: bytes) -> Tuple[int, int]:
    if len(png_bytes) >= 24 and png_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", png_bytes[16:24])
        if w > 0 and h > 0:
            return w, h
    return 1200, 700


def _decode_data_url_png(data_url: str) -> Optional[bytes]:
    if not isinstance(data_url, str):
        return None
    m = re.match(r"^data:image/png;base64,([A-Za-z0-9+/=\s]+)$", data_url.strip())
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(1))
    except Exception:
        return None
    if len(raw) < 24 or len(raw) > 8 * 1024 * 1024 or raw[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return raw


class _DocxBuilder:
    def __init__(self) -> None:
        self.body_parts: List[str] = []
        self.rels: List[Tuple[str, str, str, bool]] = []  # (rId, type, target, external)
        self.media: List[Tuple[str, bytes]] = []  # (word/media/imgN.png, bytes)
        self._rel_idx = 2  # rId1 reserved for styles.xml
        self._img_idx = 0

    def _add_hyperlink_rel(self, url: str) -> str:
        rid = f"rId{self._rel_idx}"
        self._rel_idx += 1
        self.rels.append((
            rid,
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
            url,
            True,
        ))
        return rid

    def _add_image_rel(self, png_bytes: bytes) -> Tuple[str, int, int, int]:
        self._img_idx += 1
        rid = f"rId{self._rel_idx}"
        self._rel_idx += 1
        fname = f"media/image{self._img_idx}.png"
        self.media.append((f"word/{fname}", png_bytes))
        self.rels.append((
            rid,
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
            fname,
            False,
        ))
        w, h = _png_dimensions(png_bytes)
        return rid, self._img_idx, w, h

    def _run_xml(
        self,
        text: str,
        bold: bool = False,
        italic: bool = False,
        code: bool = False,
        color: Optional[str] = None,
        size_half_pt: Optional[int] = None,
        underline: bool = False,
    ) -> str:
        rpr: List[str] = []
        if code:
            rpr.append('<w:rFonts w:ascii="Menlo" w:hAnsi="Menlo" w:eastAsia="PingFang SC"/>')
            rpr.append('<w:shd w:val="clear" w:color="auto" w:fill="F3F1EB"/>')
        if bold:
            rpr.append("<w:b/>")
        if italic:
            rpr.append("<w:i/>")
        if color:
            rpr.append(f'<w:color w:val="{color}"/>')
        if size_half_pt:
            rpr.append(f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>')
        if underline:
            rpr.append('<w:u w:val="single"/>')
        rpr_xml = f"<w:rPr>{''.join(rpr)}</w:rPr>" if rpr else ""
        return f'<w:r>{rpr_xml}<w:t xml:space="preserve">{xml_escape(text)}</w:t></w:r>'

    def _inline_runs(self, text: str, base_color: Optional[str] = None, size_half_pt: Optional[int] = None) -> str:
        """Convert Markdown inline links, bold, inline code, and bare URLs into OOXML runs."""
        token_re = re.compile(
            r"(\[[^\]]+\]\(https?://[^\s\)]+\)|\*\*[^*\n]+?\*\*|`[^`\n]+`|https?://[^\s<>)\]]+)"
        )
        out: List[str] = []
        pos = 0
        for m in token_re.finditer(text):
            if m.start() > pos:
                out.append(self._run_xml(text[pos:m.start()], color=base_color, size_half_pt=size_half_pt))
            tok = m.group(0)
            if tok.startswith("[") and "](" in tok:
                lm = re.match(r"^\[([^\]]+)\]\((https?://[^\s\)]+)\)$", tok)
                if lm:
                    label, url = lm.group(1), lm.group(2)
                    rid = self._add_hyperlink_rel(url)
                    run = self._run_xml(label, color="164638", size_half_pt=size_half_pt, underline=True)
                    out.append(f'<w:hyperlink r:id="{rid}" w:history="1">{run}</w:hyperlink>')
                else:
                    out.append(self._run_xml(tok, color=base_color, size_half_pt=size_half_pt))
            elif tok.startswith("**") and tok.endswith("**"):
                out.append(self._run_xml(tok[2:-2], bold=True, color=base_color, size_half_pt=size_half_pt))
            elif tok.startswith("`") and tok.endswith("`"):
                out.append(self._run_xml(tok[1:-1], code=True, color="164638", size_half_pt=size_half_pt))
            elif tok.startswith("http://") or tok.startswith("https://"):
                rid = self._add_hyperlink_rel(tok)
                run = self._run_xml(tok, color="164638", size_half_pt=size_half_pt, underline=True)
                out.append(f'<w:hyperlink r:id="{rid}" w:history="1">{run}</w:hyperlink>')
            pos = m.end()
        if pos < len(text):
            out.append(self._run_xml(text[pos:], color=base_color, size_half_pt=size_half_pt))
        return "".join(out) if out else self._run_xml("", size_half_pt=size_half_pt)

    def add_heading(self, text: str, level: int) -> None:
        sizes = {1: 36, 2: 28, 3: 24, 4: 22}
        colors = {1: "141413", 2: "164638", 3: "141413", 4: "43423D"}
        before = {1: 120, 2: 280, 3: 200, 4: 140}.get(level, 140)
        after = {1: 180, 2: 120, 3: 80, 4: 60}.get(level, 60)
        border = ""
        shd = ""
        if level == 2:
            border = '<w:pBdr><w:left w:val="single" w:sz="24" w:space="8" w:color="164638"/></w:pBdr>'
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="ECF4F0"/>'
        elif level == 3:
            border = '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="4" w:color="E2DED5"/></w:pBdr>'
        ppr = f'<w:pPr><w:keepNext/><w:spacing w:before="{before}" w:after="{after}"/>{border}{shd}</w:pPr>'
        runs = self._run_xml(re.sub(r"[*_`]+", "", text).strip(), bold=True, color=colors.get(level, "141413"), size_half_pt=sizes.get(level, 22))
        self.body_parts.append(f"<w:p>{ppr}{runs}</w:p>")

    def add_paragraph(self, text: str, blockquote: bool = False, bullet_prefix: str = "") -> None:
        ppr_items = ['<w:spacing w:before="40" w:after="100" w:line="312" w:lineRule="auto"/>']
        if blockquote:
            ppr_items.append('<w:ind w:left="240" w:right="120"/>')
            ppr_items.append('<w:pBdr><w:left w:val="single" w:sz="18" w:space="10" w:color="164638"/></w:pBdr>')
            ppr_items.append('<w:shd w:val="clear" w:color="auto" w:fill="F6F5F0"/>')
        elif bullet_prefix:
            ppr_items.append('<w:ind w:left="360" w:hanging="200"/>')
        ppr = f"<w:pPr>{''.join(ppr_items)}</w:pPr>"
        prefix_xml = self._run_xml(bullet_prefix, bold=True, color="164638", size_half_pt=20) if bullet_prefix else ""
        runs = self._inline_runs(text, base_color="222220", size_half_pt=20)
        self.body_parts.append(f"<w:p>{ppr}{prefix_xml}{runs}</w:p>")

    def add_hr(self) -> None:
        self.body_parts.append(
            '<w:p><w:pPr><w:spacing w:before="120" w:after="120"/>'
            '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" w:color="D8D4CA"/></w:pBdr>'
            "</w:pPr></w:p>"
        )

    def add_table(self, rows: List[List[str]]) -> None:
        if not rows:
            return
        ncols = max(len(r) for r in rows)
        if ncols <= 0:
            return
        total_w = 9360  # ~6.5 inches in twips
        col_w = max(800, total_w // ncols)
        grid = "".join(f'<w:gridCol w:w="{col_w}"/>' for _ in range(ncols))
        tbl_pr = (
            '<w:tblPr>'
            f'<w:tblW w:w="{total_w}" w:type="dxa"/>'
            '<w:tblBorders>'
            '<w:top w:val="single" w:sz="6" w:space="0" w:color="C9C4B8"/>'
            '<w:left w:val="single" w:sz="6" w:space="0" w:color="C9C4B8"/>'
            '<w:bottom w:val="single" w:sz="6" w:space="0" w:color="C9C4B8"/>'
            '<w:right w:val="single" w:sz="6" w:space="0" w:color="C9C4B8"/>'
            '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="DDD9CE"/>'
            '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="DDD9CE"/>'
            '</w:tblBorders>'
            '<w:tblCellMar>'
            '<w:top w:w="80" w:type="dxa"/><w:left w:w="110" w:type="dxa"/>'
            '<w:bottom w:w="80" w:type="dxa"/><w:right w:w="110" w:type="dxa"/>'
            '</w:tblCellMar>'
            '</w:tblPr>'
        )
        tr_xmls: List[str] = []
        for r_idx, row in enumerate(rows):
            is_hdr = r_idx == 0
            padded = row + [""] * (ncols - len(row))
            tcs: List[str] = []
            for cell in padded[:ncols]:
                fill = "164638" if is_hdr else ("FAF9F5" if r_idx % 2 == 0 else "FFFFFF")
                tc_pr = f'<w:tcPr><w:tcW w:w="{col_w}" w:type="dxa"/><w:shd w:val="clear" w:color="auto" w:fill="{fill}"/></w:tcPr>'
                cell_lines = [p.strip() for p in re.split(r"<br\s*/?>", cell) if p.strip()] or [""]
                p_xmls = []
                for ln in cell_lines:
                    if is_hdr:
                        runs = self._run_xml(re.sub(r"[*_`]+", "", ln), bold=True, color="FFFFFF", size_half_pt=18)
                    else:
                        runs = self._inline_runs(ln, base_color="1F1F1D", size_half_pt=18)
                    p_xmls.append(f'<w:p><w:pPr><w:spacing w:before="20" w:after="40" w:line="260" w:lineRule="auto"/></w:pPr>{runs}</w:p>')
                tcs.append(f"<w:tc>{tc_pr}{''.join(p_xmls)}</w:tc>")
            tr_pr = "<w:trPr><w:tblHeader/></w:trPr>" if is_hdr else ""
            tr_xmls.append(f"<w:tr>{tr_pr}{''.join(tcs)}</w:tr>")
        self.body_parts.append(f"<w:tbl>{tbl_pr}<w:tblGrid>{grid}</w:tblGrid>{''.join(tr_xmls)}</w:tbl>")
        self.body_parts.append('<w:p><w:pPr><w:spacing w:before="0" w:after="80"/></w:pPr></w:p>')

    def add_image(self, png_bytes: bytes, caption: str = "") -> None:
        rid, img_id, px_w, px_h = self._add_image_rel(png_bytes)
        max_cx = 5800000  # ~6.34 inches in EMUs
        max_cy = 7200000  # ~7.87 inches max height per diagram
        cx = min(max_cx, px_w * 9525)
        cy = int(cx * (px_h / max(1, px_w)))
        if cy > max_cy:
            cy = max_cy
            cx = int(cy * (px_w / max(1, px_h)))
        drawing = (
            '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="120" w:after="120"/></w:pPr>'
            "<w:r><w:drawing>"
            '<wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{img_id}" name="Diagram {img_id}"/>'
            '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:nvPicPr><pic:cNvPr id="{img_id}" name="image{img_id}.png"/><pic:cNvPicPr/></pic:nvPicPr>'
            f'<pic:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
            f'<pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
            '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr>'
            "</pic:pic></a:graphicData></a:graphic>"
            "</wp:inline></w:drawing></w:r></w:p>"
        )
        self.body_parts.append(drawing)
        if caption:
            self.body_parts.append(
                f'<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:before="0" w:after="120"/></w:pPr>'
                f'{self._run_xml(caption, italic=True, color="76746B", size_half_pt=17)}</w:p>'
            )

    def build_bytes(self) -> bytes:
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            "</Types>"
        )
        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"
        )
        doc_rels_items = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        ]
        for rid, rtype, target, external in self.rels:
            ext_attr = ' TargetMode="External"' if external else ""
            doc_rels_items.append(
                f'<Relationship Id="{rid}" Type="{rtype}" Target="{xml_escape(target)}"{ext_attr}/>'
            )
        doc_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(doc_rels_items)
            + "</Relationships>"
        )
        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:docDefaults><w:rPrDefault><w:rPr>'
            '<w:rFonts w:ascii="PingFang SC" w:hAnsi="PingFang SC" w:eastAsia="PingFang SC" w:cs="PingFang SC"/>'
            '<w:sz w:val="20"/><w:szCs w:val="20"/>'
            '<w:color w:val="1F1F1D"/>'
            "</w:rPr></w:rPrDefault></w:docDefaults>"
            "</w:styles>"
        )
        document_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
            "<w:body>"
            + "".join(self.body_parts)
            + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1080" w:right="1080" w:bottom="1080" w:left="1080" w:header="720" w:footer="720" w:gutter="0"/>'
            "</w:sectPr></w:body></w:document>"
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
            zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
            zf.writestr("word/_rels/document.xml.rels", doc_rels.encode("utf-8"))
            zf.writestr("word/styles.xml", styles_xml.encode("utf-8"))
            zf.writestr("word/document.xml", document_xml.encode("utf-8"))
            for path, data in self.media:
                zf.writestr(path, data)
        return buf.getvalue()


def _parse_md_table(lines: List[str]) -> List[List[str]]:
    rows: List[List[str]] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        # Skip separator row |---|---|
        if idx == 1 and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
            continue
        rows.append(cells)
    return rows


def markdown_to_docx(
    markdown_text: str,
    title: str,
    meta_rows: List[Tuple[str, str]],
    mermaid_pngs: Optional[List[str]] = None,
) -> bytes:
    """Convert full Markdown report (+ optional browser-rendered Mermaid PNG data URLs) into .docx bytes."""
    builder = _DocxBuilder()
    builder.add_heading(title, 1)
    if meta_rows:
        builder.add_table([["项目", "内容"]] + [[k, v] for k, v in meta_rows])

    decoded_diagrams: List[Optional[bytes]] = [_decode_data_url_png(x) for x in (mermaid_pngs or [])]
    mermaid_idx = 0

    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    i = 0
    n = len(lines)
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s:
            i += 1
            continue

        # Fenced code block (Mermaid or code)
        if s.startswith("```"):
            lang = s[3:].strip().lower()
            code_lines: List[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            if lang == "mermaid":
                png = decoded_diagrams[mermaid_idx] if mermaid_idx < len(decoded_diagrams) else None
                mermaid_idx += 1
                if png:
                    builder.add_image(png, caption=f"图 {mermaid_idx} · 业务流转/破局流程图")
                else:
                    builder.add_paragraph("（流程图请在网页端查看或使用“下载高清长图 / 网页端下载 Word”嵌入图片）", blockquote=True)
            else:
                snippet = "\n".join(code_lines).strip()
                if snippet:
                    builder.add_paragraph(snippet[:2000], blockquote=True)
            continue

        # Horizontal rule
        if re.fullmatch(r"[-*_]{3,}", s):
            builder.add_hr()
            i += 1
            continue

        # Headings
        hm = re.match(r"^(#{1,4})\s+(.+)$", s)
        if hm:
            lvl = len(hm.group(1))
            if lvl == 1 and i < 3:
                # Skip duplicate top H1 since we already added clean title banner
                i += 1
                continue
            builder.add_heading(hm.group(2).strip(), lvl)
            i += 1
            continue

        # Markdown Table
        if s.startswith("|") and s.endswith("|") and i + 1 < n and "|" in lines[i + 1]:
            tbl_lines: List[str] = []
            while i < n and lines[i].strip().startswith("|"):
                tbl_lines.append(lines[i])
                i += 1
            parsed = _parse_md_table(tbl_lines)
            if parsed:
                builder.add_table(parsed)
            continue

        # Blockquote
        if s.startswith(">"):
            bq_lines: List[str] = []
            while i < n and lines[i].strip().startswith(">"):
                bq_lines.append(re.sub(r"^>\s?", "", lines[i].strip()))
                i += 1
            builder.add_paragraph(" ".join(x for x in bq_lines if x), blockquote=True)
            continue

        # Bullet list
        bm = re.match(r"^[-*•]\s+(.+)$", s)
        if bm:
            builder.add_paragraph(bm.group(1).strip(), bullet_prefix="• ")
            i += 1
            continue

        # Ordered list
        om = re.match(r"^(\d+[.、\)])\s+(.+)$", s)
        if om:
            builder.add_paragraph(om.group(2).strip(), bullet_prefix=f"{om.group(1)} ")
            i += 1
            continue

        # Regular paragraph
        builder.add_paragraph(s)
        i += 1

    return builder.build_bytes()

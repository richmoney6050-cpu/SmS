"""Print-ready A4 report card drawn from a frozen snapshot.

Looks right in colour and in black-and-white: every colour cue also has a text cue (grade letters,
numeric ratings, labelled status), tints stay light, and the watermark is a faint, undistorted copy of the badge.
"""
from __future__ import annotations

import io
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from . import pdfgen

GRADE_COLOURS = ["#15803D", "#4D7C0F", "#A16207", "#C2410C", "#B91C1C"]
PROMO = {"promoted": "Promoted", "repeat": "To repeat the class", "probation": "Promoted on probation", "graduated": "Graduated", "pending": "Decision pending"}


def _c(h):
    return colors.HexColor(h)


def grade_colours(bands):
    """One colour per grade letter, best to worst, failing grades always in the warm half."""
    out, n = {}, len(bands)
    for i, b in enumerate(bands):
        pos = i / max(1, n - 1)
        idx = min(len(GRADE_COLOURS) - 1, int(round(pos * (len(GRADE_COLOURS) - 1))))
        if not b.get("is_pass"):
            idx = max(idx, 3)
        out[b["grade"]] = GRADE_COLOURS[idx]
    return out


def _qr(text, size):
    w = QrCodeWidget(text)
    x0, y0, x1, y1 = w.getBounds()
    d = Drawing(size, size, transform=[size / (x1 - x0), 0, 0, size / (y1 - y0), 0, 0])
    d.add(w)
    return d


def render_card(docs: list[dict], pal: dict, logo_path=None, photo_paths: dict | None = None, signature_path=None, verify_base: str = "") -> bytes:
    pdfgen._fonts()
    BASE, BOLD = pdfgen.BASE, pdfgen.BOLD
    prim, sec, comp = _c(pal["primary"]), _c(pal["secondary"]), _c(pal["complementary"])
    ptint, stint = _c(pal["primary_tint"]), _c(pal["secondary_tint"])
    on_prim = _c(pal["on_primary"])
    ink, muted, line = _c("#1B2433"), _c("#4B5565"), _c("#C9D0DB")
    buf = io.BytesIO()
    margin = 12 * mm
    W = A4[0] - 2 * margin
    first = docs[0]
    pdf = SimpleDocTemplate(buf, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=13 * mm, bottomMargin=15 * mm,
                            title=f"Report card - {first['student']['name']}", author=first["school"]["name"])

    def S(name, **kw):
        return ParagraphStyle(name, fontName=kw.pop("fontName", BASE), textColor=kw.pop("textColor", ink), **kw)

    body, small = S("b", fontSize=8.6, leading=11.4), S("s", fontSize=7.4, leading=9.6, textColor=muted)
    h2 = S("h2", fontName=BOLD, fontSize=9.6, leading=12, textColor=prim, spaceBefore=6, spaceAfter=3)
    th = S("th", fontName=BOLD, fontSize=6.8, leading=8.4, textColor=on_prim, alignment=TA_CENTER)
    thl = S("thl", fontName=BOLD, fontSize=7.6, leading=9.4, textColor=on_prim, alignment=TA_LEFT)
    td = S("td", fontSize=8.2, leading=10.2, alignment=TA_CENTER)
    tdl = S("tdl", fontSize=8.2, leading=10.2)
    tdb = S("tdb", fontName=BOLD, fontSize=8.2, leading=10.2, alignment=TA_CENTER)

    def section(title):
        t = Table([[Paragraph(escape(title).upper(), S("sec", fontName=BOLD, fontSize=8, leading=10, textColor=prim))]], colWidths=[W])
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 1.1, prim), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 5)]))
        return t

    def logo_img(h):
        if logo_path and Path(logo_path).exists():
            try:
                im = Image(str(logo_path))
                r = im.imageWidth / im.imageHeight
                im.drawHeight, im.drawWidth = h, h * r
                return im
            except Exception:
                return None
        return None

    story = []
    for di, d in enumerate(docs):
        if di:
            from reportlab.platypus import PageBreak
            story.append(PageBreak())
        sch, st, sm, meta = d["school"], d["student"], d["summary"], d["meta"]
        gcol = grade_colours(d["bands"])
        # ---- header
        lg = logo_img(19 * mm)
        namebox = [Paragraph(escape(sch["name"]), S("sn", fontName=BOLD, fontSize=17, leading=20, textColor=prim))]
        if sch.get("motto"):
            namebox.append(Paragraph(f"<i>{escape(sch['motto'])}</i>", S("mo", fontSize=8.5, leading=11, textColor=muted)))
        contact = " | ".join(x for x in (sch.get("address"), sch.get("phone"), sch.get("email")) if x)
        if contact:
            namebox.append(Paragraph(escape(contact), small))
        status_txt = {"approved": "APPROVED", "published": "PUBLISHED"}.get(meta["status"], "NOT APPROVED (PREVIEW)")
        right = [Paragraph(f"<b>REPORT CARD</b>", S("rc", fontName=BOLD, fontSize=12, leading=14, textColor=prim, alignment=TA_RIGHT)),
                 Paragraph(escape(f"{st['term']} | {st['year']}"), S("rt", fontSize=8.5, leading=11, alignment=TA_RIGHT)),
                 Paragraph(escape(st["exam"]), S("re", fontSize=8, leading=10, textColor=muted, alignment=TA_RIGHT)),
                 Paragraph(f"Status: <b>{status_txt}</b>", S("rs", fontSize=7.8, leading=10, alignment=TA_RIGHT))]
        lw = 24 * mm if lg else 0.1
        head = Table([[lg or "", namebox, right]], colWidths=[lw, W - lw - 56 * mm, 56 * mm])
        head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("LINEBELOW", (0, 0), (-1, 0), 2.2, prim), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        story += [head, Spacer(1, 6)]
        # ---- student block with photo
        pp = (photo_paths or {}).get(st.get("student_id"))
        photo = None
        if pp and Path(pp).exists():
            try:
                photo = Image(str(pp))
                r = photo.imageWidth / photo.imageHeight
                bw, bh = 26 * mm, 32 * mm
                if r > bw / bh:
                    photo.drawWidth, photo.drawHeight = bw, bw / r
                else:
                    photo.drawHeight, photo.drawWidth = bh, bh * r
            except Exception:
                photo = None
        if photo is None:
            photo = Paragraph("Photo not<br/>available", S("np", fontSize=7, leading=9, textColor=muted, alignment=TA_CENTER))
        items = [("Student name", st["name"]), ("Student ID", st["admission_no"]), ("Gender", st["gender"] or "-"), ("Class", st["class_name"]), ("Academic year", st["year"]), ("Term", st["term"]), ("Date of birth", st["dob"] or "-"), ("Reference", meta["reference"])]
        cells = [[Paragraph(f"<font size='6.8' color='#4B5565'>{escape(k).upper()}</font><br/>{escape(str(v))}", S("kv", fontSize=9, leading=11.5)) for k, v in items[i:i + 2]] for i in range(0, len(items), 2)]
        info = Table(cells, colWidths=[(W - 32 * mm) / 2] * 2)
        info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.3, line), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 4)]))
        blk = Table([[info, photo]], colWidths=[W - 30 * mm, 30 * mm])
        blk.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "CENTER"), ("BOX", (1, 0), (1, 0), 0.6, line), ("BACKGROUND", (0, 0), (0, 0), ptint), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
        story += [blk]
        # ---- results
        cols = d["columns"]
        head_row = [Paragraph("Subject", thl)] + [Paragraph(f"{escape(c['name'])}<br/>/{c['max']:g}", th) for c in cols] + [Paragraph(f"Total<br/>/{d['max_total']:g}", th), Paragraph("Grade", th), Paragraph("Pos.", th), Paragraph("Teacher's remark", thl)]
        rows_ = [head_row]
        style = [("BACKGROUND", (0, 0), (-1, 0), prim), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("GRID", (0, 0), (-1, -1), 0.3, line), ("TOPPADDING", (0, 0), (-1, -1), 2.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6), ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
        for i, s in enumerate(d["subjects"], start=1):
            r = [Paragraph(escape(s["subject"]), S("sb", fontName=BOLD, fontSize=8.2, leading=10.2))]
            for c in cols:
                v = s["scores"].get(str(c["id"]))
                r.append(Paragraph("-" if v is None else f"{v:g}", td))
            r += [Paragraph(f"{s['total']:g}" if s["complete"] else "-", tdb), Paragraph(escape(s["grade"] or "-"), S("g", fontName=BOLD, fontSize=8.6, leading=10.2, alignment=TA_CENTER, textColor=colors.white if s["grade"] else ink)), Paragraph(escape(s["position"] or "-"), td), Paragraph(escape(s["remark"] or ""), tdl)]
            rows_.append(r)
            gi = 2 + len(cols) + 0  # grade column index
            gidx = 1 + len(cols) + 1
            if s["grade"]:
                style.append(("BACKGROUND", (gidx, i), (gidx, i), _c(gcol.get(s["grade"], "#444444"))))
            elif i % 2 == 0:
                pass
            if i % 2 == 0:
                for cidx in range(0, gidx):
                    style.append(("BACKGROUND", (cidx, i), (cidx, i), stint))
        if len(rows_) == 1:
            rows_.append([Paragraph("No marks recorded.", tdl)] + [""] * (len(head_row) - 1))
        cw = min(19 * mm, (W * 0.46) / max(1, len(cols)))
        used = len(cols) * cw + 15 * mm + 12 * mm + 11 * mm
        left = W - used
        subj_w = max(30 * mm, left * 0.42)
        tbl = Table(rows_, colWidths=[subj_w] + [cw] * len(cols) + [15 * mm, 12 * mm, 11 * mm, left - subj_w], repeatRows=1, hAlign="LEFT")
        tbl.setStyle(TableStyle(style))
        story += [section("Academic results"), Spacer(1, 3), tbl]
        # grade legend
        leg = [Paragraph(f"<b>{escape(b['grade'])}</b> {b['min_percent']:g}%+ {escape(b['remark'] or '')}", S("lg", fontSize=7, leading=9, textColor=muted)) for b in d["bands"]]
        if leg:
            n = min(len(leg), 5)
            lt = Table([leg[i:i + n] + [""] * (n - len(leg[i:i + n])) for i in range(0, len(leg), n)], colWidths=[W / n] * n)
            lt.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)] + [("LINEBEFORE", (i, 0), (i, -1), 2.2, _c(gcol.get(b["grade"], "#444444"))) for i, b in enumerate(d["bands"][:n])]))
            story += [Spacer(1, 3), lt]
        # ---- summary
        def stat(label, val):
            return Paragraph(f"<font size='13' color='{pal['primary']}'><b>{escape(str(val))}</b></font><br/><font size='6.8' color='#4B5565'>{escape(label).upper()}</font>", S("stt", alignment=TA_CENTER, leading=14))
        stats = [stat("Total", f"{sm['total']:g}/{sm['max']:g}" if sm["max"] else "-"), stat("Percentage", f"{sm['percent']:g}%" if sm["percent"] is not None else "-"), stat("Overall grade", sm["grade"] or "-"),
                 stat("Class position", f"{sm['position']} of {sm['class_size']}" if sm["position"] else "Not ranked"), stat("Subjects", sm["subjects_taken"]), stat("Passed", sm["passed"]), stat("Failed", sm["failed"]), stat("Result", sm["status"])]
        stt = Table([stats[:4], stats[4:]], colWidths=[W / 4] * 4)
        stt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, line), ("INNERGRID", (0, 0), (-1, -1), 0.3, line), ("BACKGROUND", (0, 0), (-1, -1), ptint), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
        story.append(KeepTogether([section("Summary"), Spacer(1, 3), stt]))
        # ---- attendance
        a = d.get("attendance")
        att_flow = None
        if a and a.get("days"):
            pct = a["percent"] or 0
            bar = Table([["", ""]], colWidths=[W * 0.42 * pct / 100 or 0.1, W * 0.42 * (1 - pct / 100) or 0.1], rowHeights=[4 * mm])
            bar.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), sec), ("BACKGROUND", (1, 0), (1, 0), _c("#E5E7EB")), ("BOX", (0, 0), (-1, -1), 0.4, line), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
            facts = Paragraph(f"Total days <b>{a['days']}</b> | Present <b>{a['present']}</b> | Absent <b>{a['absent']}</b> | Late <b>{a['late']}</b> | Attendance <b>{a['percent']:g}%</b>", body)
            at = Table([[facts, bar]], colWidths=[W * 0.56, W * 0.44])
            at.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 3)]))
            att_flow = KeepTogether([section("Attendance"), at])
        else:
            att_flow = KeepTogether([section("Attendance"), Spacer(1, 3), Paragraph("Attendance has not been recorded for this term.", small)])
        story.append(att_flow)
        # ---- conduct
        cd = d.get("conduct") or {}
        traits = cd.get("traits") or []
        rated = [t for t in traits if t["rating"]]
        if rated:
            scale = cd["scale"]
            cells = []
            for t in rated:
                dots = "".join("■" if i < t["rating"] else "□" for i in range(5))
                cells.append(Paragraph(f"{escape(t['trait'])}<br/><font color='{pal['primary']}'>{dots}</font> <font size='7' color='#4B5565'>{t['rating']} {escape(scale[t['rating'] - 1])}</font>", S("cd", fontSize=8, leading=10.5)))
            n = 3
            cells += [""] * (-len(cells) % n)
            ct = Table([cells[i:i + n] for i in range(0, len(cells), n)], colWidths=[W / n] * n)
            ct.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, line), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 4)]))
            story.append(KeepTogether([section("Conduct and skills"), Spacer(1, 3), ct, Paragraph("Rated by the class teacher. 1 = " + escape(scale[0]) + ", 5 = " + escape(scale[4]) + ".", small)]))
        # ---- remarks, promotion, signatures
        pr = d.get("promotion") or {}
        promo = []
        if pr.get("status"):
            promo.append(f"Promotion: <b>{escape(PROMO.get(pr['status'], pr['status']))}</b>" + (f" ({escape(pr['promoted_to'])})" if pr.get("promoted_to") else ""))
        if pr.get("reopening_date"):
            promo.append(f"Next term begins: <b>{escape(pr['reopening_date'])}</b>")
        rm = d["remarks"]
        parts = [section("Remarks"), Spacer(1, 3), Paragraph(f"<b>Class teacher:</b> {escape(rm.get('teacher') or '')}", body), Spacer(1, 3), Paragraph(f"<b>Headmaster:</b> {escape(rm.get('headmaster') or '')}", body)]
        if promo:
            parts += [Spacer(1, 4), Paragraph(" &nbsp;|&nbsp; ".join(promo), body)]
        sig_img = None
        if signature_path and Path(signature_path).exists():
            try:
                sig_img = Image(str(signature_path))
                r = sig_img.imageWidth / sig_img.imageHeight
                sig_img.drawHeight = 11 * mm
                sig_img.drawWidth = 11 * mm * r
            except Exception:
                sig_img = None
        def sigcell(label, img=None):
            return [img or Spacer(1, 11 * mm), Table([[""]], colWidths=[W / 3 - 10 * mm], rowHeights=[1], style=[("LINEABOVE", (0, 0), (-1, 0), 0.6, ink)]), Paragraph(escape(label), S("sg", fontSize=7.6, leading=9.5, textColor=muted))]
        verify = f"{verify_base.rstrip('/')}/#/verify-report/{meta['verify_code']}" if verify_base else meta["verify_code"]
        sigs = Table([[sigcell("Class teacher"), sigcell("Headmaster" + (f": {meta['approved_by']}" if meta.get("approved_by") else ""), sig_img), sigcell("Parent / Guardian"), _qr(verify, 22 * mm)]], colWidths=[W / 3 - 4 * mm, W / 3 - 4 * mm, W / 3 - 4 * mm, 24 * mm], rowHeights=[None])
        sigs.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "BOTTOM"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
        ver = Paragraph(f"Reference {escape(meta['reference'])} | Version {meta['version']} | Generated {escape(meta['generated_at'][:10])}" + (f" | Approved {escape(meta['approved_at'][:10])}" if meta.get("approved_at") else "") + f" | Verify: {escape(meta['verify_code'])}", small)
        story.append(KeepTogether(parts + [Spacer(1, 8), sigs, Spacer(1, 3), ver]))

    def page(canvas, doc_):
        canvas.saveState()
        d = docs[min(len(docs) - 1, 0)]
        lp = Path(logo_path) if logo_path else None
        if lp and lp.exists():
            try:
                from reportlab.lib.utils import ImageReader
                ir = ImageReader(str(lp))
                iw, ih = ir.getSize()
                size = 120 * mm
                sc = size / max(iw, ih)
                w_, h_ = iw * sc, ih * sc
                canvas.setFillAlpha(0.07)
                canvas.drawImage(ir, (A4[0] - w_) / 2, (A4[1] - h_) / 2 - 5 * mm, w_, h_, mask="auto", preserveAspectRatio=True)
                canvas.setFillAlpha(1)
            except Exception:
                pass
        if any(x["meta"]["status"] not in ("approved", "published") for x in docs):
            canvas.setFillColor(colors.Color(0.5, 0.5, 0.5, alpha=0.13))
            canvas.setFont(BOLD, 40)
            canvas.translate(A4[0] / 2, A4[1] / 2)
            canvas.rotate(35)
            canvas.drawCentredString(0, 0, "PREVIEW - NOT APPROVED")
            canvas.rotate(-35)
            canvas.translate(-A4[0] / 2, -A4[1] / 2)
        canvas.setStrokeColor(prim)
        canvas.setLineWidth(0.8)
        canvas.line(margin, 11 * mm, A4[0] - margin, 11 * mm)
        canvas.setFont(BASE, 7)
        canvas.setFillColor(muted)
        canvas.drawString(margin, 7.5 * mm, (first["school"]["name"] + " | " + (first.get("footer") or ""))[:110])
        canvas.drawRightString(A4[0] - margin, 7.5 * mm, f"Page {doc_.page}")
        canvas.restoreState()

    pdf.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()

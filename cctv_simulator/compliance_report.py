"""Formal EN 62676-4 compliance statement from a compliance-analysis result.

The deliverable a bidder submits: requirement, spec reference / standard clause,
proposed response, evidence, verdict, per line — plus a summary, the RFI
(clarification) list, and a signature block. Markdown and PDF are both rendered from one data step
(``statement_data``); the PDF uses ReportLab with the bundled Barlow font.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path
from typing import Any, Dict, List, Optional

_VERDICT_MARK = {"Uyumlu": "U", "Kısmi": "K", "Uyumsuz": "X", "Bulunamadı": "?"}


def statement_data(result: Dict[str, Any], *, project_name: str = "", bidder: str = "",
                   chosen_by_profile: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """The statement as plain data: header fields + one block per profile + RFI list.
    Shared by the markdown and PDF renderers so they cannot drift apart."""
    scores = result.get("camera_scores", [])
    if chosen_by_profile is None:
        chosen_by_profile = {}
        for row in sorted(scores, key=lambda r: r.get("score", 0), reverse=True):
            chosen_by_profile.setdefault(row.get("profile_name", ""), row.get("camera_model", ""))

    matrix = result.get("matrix", [])
    req_by_id = {r.get("id"): r for r in result.get("requirements", [])}
    info_by_name = {p.get("name", ""): p for p in result.get("profiles", [])}

    names = sorted({m.get("profile_name", "") for m in matrix}) or [""]
    for n in info_by_name:  # profiles that were not scored still get a heading
        if n not in names:
            names.append(n)

    profiles: List[Dict[str, Any]] = []
    for pname in names:
        model = chosen_by_profile.get(pname, "")
        prows = [m for m in matrix if m.get("profile_name") == pname
                 and (not model or m.get("camera_model") == model)]
        srow = next((s for s in scores if s.get("profile_name") == pname
                     and s.get("camera_model") == model), None)
        rows: List[Dict[str, Any]] = []
        for m in prows:
            r = req_by_id.get(m.get("requirement_id"), {})
            status = m.get("user_status") or m.get("status", "")
            ev = (m.get("evidence") or "").replace("\n", " ")
            if m.get("user_status"):
                ev += f"  [elle: {m.get('user_note', 'geçersiz kılındı')}]"
            conf = m.get("confidence")
            rows.append({
                "id": m.get("requirement_id", ""),
                "requirement": m.get("requirement") or "",
                "clause": m.get("standard_clause") or r.get("standard_clause") or "—",
                "status": status,
                "mark": _VERDICT_MARK.get(status, "?"),
                "evidence": ev,
                "confidence": f"%{conf * 100:.0f}" if isinstance(conf, (int, float)) else "—",
                "quote": m.get("spec_quote") or r.get("spec_quote") or "",
            })
        profiles.append({"name": pname, "model": model, "score": srow, "rows": rows,
                         "info": info_by_name.get(pname, {})})
    return {
        "project": project_name, "bidder": bidder,
        "date": _dt.datetime.now().strftime("%d.%m.%Y %H:%M"),
        "analysis": result.get("recommendation", ""),
        "profiles": profiles,
        "questions": [a.get("clarification", a.get("quote", ""))
                      for a in result.get("ambiguities", [])],
    }


_DECLARATION = ("Yukarıdaki tablo, teklif edilen ekipmanın şartname maddelerine karşı "
                "uygunluğunu; optik başarım maddeleri EN 62676-4 piksel yoğunluğu "
                "(DORI) esasına göre hesap motoruyla, diğerleri üretici broşür "
                "verisiyle doğrulanarak sunar.")
_LEGEND = "Kısaltmalar: U = Uyumlu · K = Kısmi · X = Uyumsuz · ? = Veri yok"


def build_statement(result: Dict[str, Any], *, project_name: str = "",
                    bidder: str = "", chosen_by_profile: Optional[Dict[str, str]] = None) -> str:
    """One markdown document. ``chosen_by_profile`` maps profile_name -> the
    camera model whose row should be used as 'our response'; defaults to the
    top-scored model per profile."""
    d = statement_data(result, project_name=project_name, bidder=bidder,
                       chosen_by_profile=chosen_by_profile)
    L: List[str] = []
    L.append("# EN 62676-4 UYGUNLUK BEYANI")
    L.append("")
    L.append(f"- **Proje:** {d['project'] or '—'}")
    L.append(f"- **Teklif veren:** {d['bidder'] or '—'}")
    L.append(f"- **Tarih:** {d['date']}")
    L.append(f"- **Analiz:** {d['analysis']}")
    L.append("")
    L.append(_LEGEND)
    L.append("")

    for prof in d["profiles"]:
        if not prof["rows"]:
            continue
        pname, model, srow = prof["name"], prof["model"], prof["score"]
        L.append(f"## Profil: {pname or 'Genel'}")
        L.append("")
        L.append(f"**Önerilen model:** {model or '—'}")
        if srow:
            L.append(f"**Kurallı skor:** {srow.get('score')}/100 · {srow.get('verdict')}")
        L.append("")
        L.append("| # | İster | Standart | Yanıt | Kanıt | Güven |")
        L.append("|---|---|---|---|---|---|")
        for m in prof["rows"]:
            ev = m["evidence"].replace("|", "/")
            req_txt = m["requirement"].replace("|", "/")
            L.append(f"| {m['id']} | {req_txt} | {m['clause']} "
                     f"| **{m['mark']}** {m['status']} | {ev[:220]} | {m['confidence']} |")
            if m["quote"]:
                L.append(f"| | _şartname: “{m['quote'][:160]}”_ | | | | |")
        L.append("")

    if d["questions"]:
        L.append("## Açıklama Talepleri (RFI)")
        L.append("")
        L.append("Aşağıdaki maddeler nicel değildir; teklif öncesi netleştirilmelidir.")
        L.append("")
        for i, q in enumerate(d["questions"], 1):
            L.append(f"{i}. {q}")
        L.append("")

    L.append("## Beyan")
    L.append("")
    L.append(_DECLARATION)
    L.append("")
    L.append("| | |")
    L.append("|---|---|")
    L.append("| Hazırlayan | ______________________ |")
    L.append("| Tarih / İmza | ______________________ |")
    return "\n".join(L)


_FONT_DIR = Path(__file__).resolve().parent / "fonts" / "barlow"
_FONTS_READY = False


def _register_fonts() -> bool:
    """Bundled Barlow (OFL, Turkish glyphs): independent of Windows system fonts, so
    the packaged core and CI render the same. Returns False when ReportLab or the
    font files are missing."""
    global _FONTS_READY
    if _FONTS_READY:
        return True
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        pdfmetrics.registerFont(TTFont("CctvBarlow", str(_FONT_DIR / "Barlow-Regular.ttf")))
        pdfmetrics.registerFont(TTFont("CctvBarlow-Bold", str(_FONT_DIR / "Barlow-SemiBold.ttf")))
        pdfmetrics.registerFontFamily("CctvBarlow", normal="CctvBarlow", bold="CctvBarlow-Bold",
                                      italic="CctvBarlow", boldItalic="CctvBarlow-Bold")
    except Exception:
        return False
    _FONTS_READY = True
    return True


def _write_statement_reportlab(path: str, d: Dict[str, Any]) -> None:
    from xml.sax.saxutils import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import (KeepTogether, Paragraph, SimpleDocTemplate, Spacer,
                                    Table, TableStyle)
    from .design_tokens import tok

    def c(name):
        return colors.HexColor(tok(name, "light"))

    F, FB = "CctvBarlow", "CctvBarlow-Bold"
    page = landscape(A4)
    margin = 36
    width = page[0] - 2 * margin

    st = {
        "title": ParagraphStyle("t", fontName=FB, fontSize=18, leading=22, textColor=c("brand")),
        "h2": ParagraphStyle("h2", fontName=FB, fontSize=12.5, leading=16, textColor=c("brand"),
                             spaceBefore=12, spaceAfter=3),
        "body": ParagraphStyle("b", fontName=F, fontSize=9.5, leading=12.5, textColor=c("ink")),
        "meta": ParagraphStyle("m", fontName=F, fontSize=9.5, leading=13, textColor=c("ink-2")),
        "cell": ParagraphStyle("c", fontName=F, fontSize=8.2, leading=10.2, textColor=c("ink")),
        "cellb": ParagraphStyle("cb", fontName=FB, fontSize=8.2, leading=10.2, textColor=c("ink")),
        "quote": ParagraphStyle("q", fontName=F, fontSize=7.4, leading=9, textColor=c("ink-3")),
        "head": ParagraphStyle("hd", fontName=FB, fontSize=8.2, leading=10, textColor=colors.white),
    }

    def P(text, style="cell"):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), st[style])

    status_bg = {"U": c("ok-bg"), "K": c("warn-bg"), "X": c("danger-bg"), "?": c("bg-2")}
    status_fg = {"U": c("ok"), "K": c("warn"), "X": c("danger"), "?": c("ink-2")}

    story: List[Any] = [P("EN 62676-4 UYGUNLUK BEYANI", "title"), Spacer(1, 6)]
    for label, val in (("Proje", d["project"]), ("Teklif veren", d["bidder"]),
                       ("Tarih", d["date"]), ("Analiz", d["analysis"])):
        story.append(Paragraph(f"<font name='{FB}'>{label}:</font> {escape(val or '—')}", st["meta"]))
    story += [Spacer(1, 6), P(_LEGEND, "meta")]

    colw = [40, 190, 100, 120, 0, 38]
    colw[4] = width - sum(colw)
    for prof in d["profiles"]:
        info = prof["info"]
        title = prof["name"] or "Genel"
        bits = []
        if info.get("quantity"):
            bits.append(f"{info['quantity']} adet")
        if info.get("expected_type"):
            bits.append(str(info["expected_type"]))
        head = [Paragraph(escape("Profil: " + title + (f"  ({', '.join(bits)})" if bits else "")),
                          st["h2"])]
        srow = prof["score"]
        if prof["model"] and srow:
            head.append(Paragraph(
                f"<font name='{FB}'>Önerilen model:</font> {escape(prof['model'])} · "
                f"Kurallı skor {srow.get('score')}/100 · {escape(str(srow.get('verdict')))}",
                st["body"]))
        elif prof["model"]:
            head.append(Paragraph(f"<font name='{FB}'>Önerilen model:</font> "
                                  f"{escape(prof['model'])}", st["body"]))
        elif info.get("note"):
            head.append(Paragraph(escape(str(info["note"])), st["body"]))
        else:
            head.append(Paragraph("Bu profil için puanlanmış model yok.", st["body"]))
        head.append(Spacer(1, 4))
        if not prof["rows"]:
            story.append(KeepTogether(head))
            continue
        data = [[P(h, "head") for h in ("#", "İster", "Standart", "Sonuç", "Kanıt", "Güven")]]
        styles = [
            ("BACKGROUND", (0, 0), (-1, 0), c("brand")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, c("line")),
            ("BOX", (0, 0), (-1, -1), 0.6, c("line-strong")),
            ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]
        for m in prof["rows"]:
            req = Paragraph(escape(m["requirement"]) + (
                f"<br/><font name='{F}' size='7.4' color='{tok('ink-3', 'light')}'>"
                f"Şartname: “{escape(m['quote'][:200])}”</font>" if m["quote"] else ""), st["cell"])
            idx = len(data)
            data.append([P(m["id"]), req, P(m["clause"]),
                         Paragraph(f"<font name='{FB}'>{m['mark']}</font> {escape(m['status'])}",
                                   st["cell"]),
                         P(m["evidence"]), P(m["confidence"])])
            styles.append(("BACKGROUND", (3, idx), (3, idx), status_bg.get(m["mark"], c("bg-2"))))
            if m["mark"] in status_fg:
                styles.append(("TEXTCOLOR", (3, idx), (3, idx), status_fg[m["mark"]]))
        tbl = Table(data, colWidths=colw, repeatRows=1)
        tbl.setStyle(TableStyle(styles))
        story += [KeepTogether(head), tbl]

    if d["questions"]:
        story.append(Paragraph("Netleştirilecek sorular (RFI)", st["h2"]))
        story.append(P("Aşağıdaki maddeler nicel değildir; teklif öncesi netleştirilmelidir.", "body"))
        story.append(Spacer(1, 3))
        for i, q in enumerate(d["questions"], 1):
            story.append(Paragraph(f"{i}. {escape(q)}", st["body"]))

    sig = Table([[P("Hazırlayan", "cellb"), P("______________________"),
                  P("Tarih / İmza", "cellb"), P("______________________")]],
                colWidths=[80, 180, 80, 180])
    sig.setStyle(TableStyle([("TOPPADDING", (0, 0), (-1, -1), 10)]))
    story.append(KeepTogether([Paragraph("Beyan", st["h2"]), P(_DECLARATION, "body"),
                               Spacer(1, 6), sig]))

    class _Canvas(rl_canvas.Canvas):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pages: List[Dict[str, Any]] = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self.setFont(F, 7.5)
                self.setFillColor(c("ink-3"))
                self.drawString(margin, 22, "EN 62676-4 Uygunluk Beyanı")
                self.drawRightString(page[0] - margin, 22, f"Sayfa {self._pageNumber} / {total}")
                super().showPage()
            super().save()

    doc = SimpleDocTemplate(path, pagesize=page, leftMargin=margin, rightMargin=margin,
                            topMargin=34, bottomMargin=40,
                            title="EN 62676-4 Uygunluk Beyanı")
    doc.build(story, canvasmaker=_Canvas)


def write_statement_pdf(path: str, result: Dict[str, Any], **kw) -> None:
    """ReportLab PDF (wrapped table, Turkish glyphs); plain-text fallback only when
    ReportLab or the bundled font is unavailable."""
    d = statement_data(result, **kw)
    try:
        import reportlab  # noqa: F401
        ok = _register_fonts()
    except ImportError:
        ok = False
    if ok:
        _write_statement_reportlab(path, d)
        return
    from .exporters import write_simple_pdf
    md = build_statement(result, **kw)
    lines = [ln.replace("**", "").replace("| ", "").replace(" |", "").replace("|", " ")
             for ln in md.splitlines()]
    write_simple_pdf(path, "EN 62676-4 UYGUNLUK BEYANI", lines)

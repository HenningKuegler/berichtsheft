"""
PDF generation for reports (Ausbildungsnachweise) with ReportLab.

Two modes:

* ``a4``: Every report starts on a new A4 page. Long texts flow onto further
  pages; the section heading is repeated, continuation pages get a small header
  and a "Seite x von y" footer, and the signature block is never split.
* ``pageless``: Every report is rendered onto one single, continuous page that
  is exactly as tall as its content (A4 width). Nothing is ever cut.
"""

from __future__ import annotations

import base64
import io
import os
import re
from collections import Counter
from datetime import date
from functools import partial
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (
    BaseDocTemplate,
    Flowable,
    Frame,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from berichtsheft.logic import parse_date

PAGE_W, PAGE_H = A4
MARGIN_X = 18 * mm
MARGIN_TOP = 20 * mm
MARGIN_BOTTOM = 18 * mm
CONTENT_W = PAGE_W - 2 * MARGIN_X
LINE = colors.black
MUTED = colors.HexColor("#555555")

WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

################################################################################
# Fonts
################################################################################

_FONT_CANDIDATES = [
    # Windows
    ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    # Linux (Debian/Ubuntu, Fedora, Arch, ...)
    ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
    (
        "LiberationSans-Regular.ttf",
        "LiberationSans-Bold.ttf",
        "LiberationSans-Italic.ttf",
        "LiberationSans-BoldItalic.ttf",
    ),
]

_FONT_DIRS = [
    os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/share/fonts/TTF",
    "/usr/share/fonts/dejavu-sans-fonts",
    "/usr/share/fonts/truetype/liberation",
    "/usr/share/fonts/liberation-sans",
    "/usr/share/fonts/liberation",
    "/usr/local/share/fonts",
]

_fonts: dict | None = None


def _find_font(name: str) -> str | None:
    for d in _FONT_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def fonts() -> dict:
    """
    Register a Unicode TrueType font from the system if available (so that any
    character can be printed); fall back to the built-in Helvetica.
    """
    global _fonts
    if _fonts is not None:
        return _fonts
    for candidate in _FONT_CANDIDATES:
        paths = [_find_font(n) for n in candidate]
        if all(paths):
            try:
                names = ["BH-Regular", "BH-Bold", "BH-Italic", "BH-BoldItalic"]
                for name, path in zip(names, paths):
                    pdfmetrics.registerFont(TTFont(name, path))
                pdfmetrics.registerFontFamily(
                    "BH-Regular", normal=names[0], bold=names[1], italic=names[2], boldItalic=names[3]
                )
                _fonts = dict(zip(("regular", "bold", "italic", "bolditalic"), names))
                return _fonts
            except Exception:  # pragma: no cover - broken font file
                continue
    _fonts = {
        "regular": "Helvetica",
        "bold": "Helvetica-Bold",
        "italic": "Helvetica-Oblique",
        "bolditalic": "Helvetica-BoldOblique",
    }
    return _fonts


def _styles() -> dict:
    f = fonts()
    return {
        "title": ParagraphStyle("title", fontName=f["bold"], fontSize=16, leading=20),
        "label": ParagraphStyle("label", fontName=f["regular"], fontSize=10, leading=13),
        "value": ParagraphStyle("value", fontName=f["regular"], fontSize=10, leading=13, alignment=TA_RIGHT),
        "heading": ParagraphStyle("heading", fontName=f["bold"], fontSize=12.5, leading=16),
        "body": ParagraphStyle("body", fontName=f["regular"], fontSize=10.5, leading=14.2, allowOrphans=1),
        "sig_title": ParagraphStyle(
            "sig_title", fontName=f["bolditalic"], fontSize=10.5, leading=13, alignment=TA_CENTER
        ),
        "sig_small": ParagraphStyle(
            "sig_small", fontName=f["regular"], fontSize=8, leading=10, alignment=TA_CENTER, textColor=MUTED
        ),
    }


################################################################################
# Helpers
################################################################################


def fmt_date(value) -> str:
    try:
        d = parse_date(value)
    except ValueError:
        return str(value or "")
    return d.strftime("%d.%m.%Y") if d else ""


def report_title(report: dict) -> str:
    return f"Ausbildungsnachweis Nr. {report.get('nummer', '')}"


def report_filename(report: dict) -> str:
    try:
        return f"{int(report.get('nummer') or 0):03d}.pdf"
    except (TypeError, ValueError):
        return "nachweis.pdf"


def text_to_paragraphs(text: str, style: ParagraphStyle) -> list[list[Paragraph]]:
    """
    Turn plain text into blocks of lines, like Django's `linebreaks` filter:
    blank lines separate paragraphs (blocks), single newlines are line breaks.
    Every source line becomes its own Paragraph.
    """
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    result = []
    for block in re.split(r"\n\s*\n", text):
        lines = [escape(line.rstrip()).replace("  ", "&nbsp; ") or "&nbsp;" for line in block.split("\n")]
        result.append([Paragraph(line, style) for line in lines])
    return result


def split_lines(para: Paragraph, width: float) -> list[Paragraph]:
    """Split a paragraph into one paragraph per rendered line."""
    canv = rl_canvas.Canvas(io.BytesIO())
    leading = para.style.leading
    result = []
    while True:
        _, h = para.wrapOn(canv, width, 1e7)
        if h <= leading * 1.5:
            result.append(para)
            return result
        parts = para.split(width, leading * 1.2)
        if len(parts) < 2:  # cannot split (should not happen) -> keep as is
            result.append(para)
            return result
        result.append(parts[0])
        para = parts[1]


class SignatureFlowable(Flowable):
    """
    The signature image. Takes up the space of the image fitted into the cell
    (so the layout never changes), but is drawn scaled, rotated (clockwise
    degrees) and offset (mm, x to the right, y upwards) around its centre.
    """

    def __init__(self, reader: ImageReader, width: float, height: float, scale=1.0, rotation=0.0, dx=0.0, dy=0.0):
        super().__init__()
        self.reader = reader
        self.width, self.height = width, height
        self.scale, self.rotation, self.dx, self.dy = scale, rotation, dx, dy
        self.hAlign = "CENTER"

    def wrap(self, *args):
        return self.width, self.height

    def draw(self):
        w, h = self.width * self.scale, self.height * self.scale
        c = self.canv
        c.saveState()
        c.translate(self.width / 2 + self.dx, self.height / 2 + self.dy)
        c.rotate(-self.rotation)
        c.drawImage(self.reader, -w / 2, -h / 2, w, h, mask="auto")
        c.restoreState()


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float(value)))
    except (TypeError, ValueError):
        return default


def signature_image(profile: dict, max_w: float, max_h: float) -> SignatureFlowable | None:
    data_url = profile.get("signature")
    if not (profile.get("apply_signature") and data_url):
        return None
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1])
        reader = ImageReader(io.BytesIO(raw))
        iw, ih = reader.getSize()
    except Exception:
        return None
    fit = min(max_w / iw, max_h / ih)
    return SignatureFlowable(
        reader,
        iw * fit,
        ih * fit,
        scale=_num(profile.get("signature_scale"), 100, 10, 400) / 100,
        rotation=_num(profile.get("signature_rotation"), 0, -180, 180),
        dx=_num(profile.get("signature_offset_x"), 0, -60, 60) * mm,
        dy=_num(profile.get("signature_offset_y"), 0, -30, 30) * mm,
    )


class ReportMarker(Flowable):
    """Invisible flowable that tells the canvas which report is being drawn."""

    def __init__(self, key: str, info: dict):
        super().__init__()
        self.key = key
        self.info = info
        self.width = self.height = 0

    def wrap(self, *args):
        return 0, 0

    def draw(self):
        self.canv._report_key = self.key
        self.canv._report_info = self.info


def _box_style(extra=()):
    return TableStyle(
        [
            ("BOX", (0, 0), (-1, -1), 0.9, LINE),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4 * mm),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4 * mm),
            ("TOPPADDING", (0, 0), (-1, -1), 1.2 * mm),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1.2 * mm),
            *extra,
        ]
    )


def _kv_table(rows: list[tuple[str, str]], width: float, st: dict) -> Table:
    data = [[Paragraph(escape(k), st["label"]), Paragraph(escape(str(v)), st["value"])] for k, v in rows]
    t = Table(data, colWidths=[width * 0.45, width * 0.55])
    t.setStyle(
        TableStyle(
            [
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0.6 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0.6 * mm),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    return t


def report_flowables(report: dict, profile: dict, departments: dict, today: date | None = None) -> list:
    """Build the flowables for one report (layout modeled on the old print view)."""
    st = _styles()
    today = today or date.today()
    pad = 4 * mm
    half = CONTENT_W / 2

    # ---- Header box ---------------------------------------------------------
    name = ", ".join(p for p in (profile.get("last_name", ""), profile.get("first_name", "")) if p)
    left_rows = [("Nummer", report.get("nummer", "")), ("Name", name)]
    dep = departments.get(report.get("department_id") or "")
    if dep:
        left_rows.append(("Abteilung", dep.get("name", "")))
    right_rows = [
        ("Ausbildungsjahr", report.get("jahr", "")),
        ("Ausbildungswoche", report.get("ausbildungswoche", "")),
        ("Zeitraum", f"{fmt_date(report.get('datum_start'))} – {fmt_date(report.get('datum_ende'))}"),
    ]
    inner_w = half - 2 * pad
    header = Table(
        [
            [Paragraph("Ausbildungsnachweis", st["title"]), ""],
            [_kv_table(left_rows, inner_w, st), _kv_table(right_rows, inner_w, st)],
        ],
        colWidths=[half, half],
    )
    header.setStyle(
        _box_style(
            [
                ("SPAN", (0, 0), (1, 0)),
                ("TOPPADDING", (0, 0), (-1, 0), 3.5 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 2 * mm),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 3.5 * mm),
                ("LINEAFTER", (0, 1), (0, 1), 0.9, LINE),
            ]
        )
    )

    # ---- Activity sections --------------------------------------------------
    def section(title: str, text: str) -> Table:
        # Every rendered line becomes its own table row, so that the table can
        # be split across pages exactly between two lines.
        rows = [[Paragraph(escape(title), st["heading"])]]
        para_ends = []
        for block in text_to_paragraphs(text, st["body"]):
            for para in block:
                rows.extend([line] for line in split_lines(para, CONTENT_W - 2 * pad))
            para_ends.append(len(rows) - 1)
        if len(rows) == 1:
            rows.append([Spacer(1, 8 * mm)])
            para_ends.append(1)
        extra = [
            ("TOPPADDING", (0, 0), (-1, 0), 3.5 * mm),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 1.5 * mm),
            ("TOPPADDING", (0, 1), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 0),
        ]
        for idx in para_ends:  # space between paragraphs
            extra.append(("BOTTOMPADDING", (0, idx), (-1, idx), 2.2 * mm))
        extra.append(("BOTTOMPADDING", (0, -1), (-1, -1), 4 * mm))
        t = Table(rows, colWidths=[CONTENT_W], repeatRows=1, splitByRow=1)
        t.setStyle(_box_style(extra))
        return t

    betrieb = section("Betriebliche Tätigkeit", report.get("betrieb", ""))
    schule = section("Berufsschule (Unterrichtsthemen)", report.get("schule", ""))

    # ---- Signatures ---------------------------------------------------------
    sig = signature_image(profile, half - 12 * mm, 13 * mm)
    if sig is not None:
        place = profile.get("signature_place") or ""
        when = f"{WEEKDAYS[today.weekday()]}, {today.strftime('%d.%m.%Y')}"
        sig_cell = [sig, Paragraph(escape(f"{place}, {when}" if place else when), st["sig_small"])]
    else:
        sig_cell = Spacer(1, 19 * mm)
    signatures = Table(
        [
            [sig_cell, Spacer(1, 19 * mm)],
            [
                [Paragraph("Auszubildender", st["sig_title"]), Paragraph("Unterschrift und Datum", st["sig_small"])],
                [Paragraph("Ausbildender", st["sig_title"]), Paragraph("Unterschrift und Datum", st["sig_small"])],
            ],
        ],
        colWidths=[half, half],
    )
    signatures.setStyle(
        _box_style(
            [
                ("LINEAFTER", (0, 0), (0, -1), 0.9, LINE),
                ("LINEABOVE", (0, 1), (-1, 1), 0.9, LINE),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, 0), "BOTTOM"),
                ("TOPPADDING", (0, 0), (-1, 0), 2.5 * mm),
            ]
        )
    )

    info = {
        "title": report_title(report),
        "subtitle": " · ".join(
            p
            for p in (
                name,
                f"{fmt_date(report.get('datum_start'))} – {fmt_date(report.get('datum_ende'))}",
            )
            if p
        ),
    }
    return [
        ReportMarker(report.get("id") or str(id(report)), info),
        header,
        betrieb,
        schule,
        Spacer(1, 7 * mm),
        KeepTogether([signatures]),
    ]


################################################################################
# A4 mode
################################################################################


class _A4Canvas(rl_canvas.Canvas):
    """
    Canvas that defers page decoration until all pages are known, so that
    continuation headers and "Seite x von y" footers can be drawn per report.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_pages: list[dict] = []
        self._report_key = None
        self._report_info = None

    def showPage(self):
        self._saved_pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        totals = Counter(p["_report_key"] for p in self._saved_pages)
        seen: Counter = Counter()
        for state in self._saved_pages:
            self.__dict__.update(state)
            key = self._report_key
            seen[key] += 1
            self._decorate(self._report_info or {}, seen[key], totals[key])
            super().showPage()
        super().save()

    def _decorate(self, info: dict, page: int, total: int):
        if total <= 1:
            return
        f = fonts()
        self.saveState()
        self.setFillColor(MUTED)
        self.setStrokeColor(colors.HexColor("#999999"))
        self.setLineWidth(0.4)
        if page > 1:
            y = PAGE_H - 12 * mm
            self.setFont(f["bold"], 8.5)
            self.drawString(MARGIN_X, y, f"{info.get('title', '')} (Fortsetzung)")
            self.setFont(f["regular"], 8.5)
            self.drawRightString(PAGE_W - MARGIN_X, y, info.get("subtitle", ""))
            self.line(MARGIN_X, y - 2 * mm, PAGE_W - MARGIN_X, y - 2 * mm)
        self.setFont(f["regular"], 8.5)
        self.drawCentredString(PAGE_W / 2, 9 * mm, f"{info.get('title', '')} – Seite {page} von {total}")
        self.restoreState()


def _doc(buf, title: str, **kwargs) -> BaseDocTemplate:
    return BaseDocTemplate(
        buf,
        title=title,
        author="bApp Berichtsheft",
        creator="bApp Berichtsheft",
        leftMargin=MARGIN_X,
        rightMargin=MARGIN_X,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        **kwargs,
    )


def _frame(height: float, top: float, bottom: float, fid: str) -> Frame:
    return Frame(
        MARGIN_X,
        bottom,
        CONTENT_W,
        height - top - bottom,
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
        id=fid,
    )


def render_a4(reports: list[dict], profile: dict, departments: dict, title: str = "") -> tuple[bytes, int]:
    buf = io.BytesIO()
    doc = _doc(buf, title or "Ausbildungsnachweise", pagesize=A4)
    doc.addPageTemplates([PageTemplate("a4", frames=[_frame(PAGE_H, MARGIN_TOP, MARGIN_BOTTOM, "a4")])])
    story = []
    for i, report in enumerate(reports):
        if i:
            story.append(PageBreak())
        story.extend(report_flowables(report, profile, departments))
    if not story:
        story.append(Paragraph("Keine Nachweise ausgewählt.", _styles()["body"]))
    doc.build(story, canvasmaker=_A4Canvas)
    return buf.getvalue(), doc.page


################################################################################
# Pageless mode
################################################################################

PAGELESS_TOP = 15 * mm
PAGELESS_BOTTOM = 15 * mm


def _measure(flowables: list) -> float:
    total = 0.0
    canv = rl_canvas.Canvas(io.BytesIO())
    flat = []
    for f in flowables:
        # KeepTogether reports a fake huge height to force a split: measure its content instead.
        flat.extend(f._content if isinstance(f, KeepTogether) else [f])
    for i, f in enumerate(flat):
        _, h = f.wrapOn(canv, CONTENT_W, 1e7)
        total += h + f.getSpaceAfter() + (f.getSpaceBefore() if i else 0)
    return total


def render_pageless(reports: list[dict], profile: dict, departments: dict, title: str = "") -> tuple[bytes, int]:
    if not reports:
        return render_a4(reports, profile, departments, title)
    slack = 2 * mm
    for _attempt in range(4):
        buf = io.BytesIO()
        doc = _doc(buf, title or "Ausbildungsnachweise", pagesize=A4)
        templates = []
        story = []
        for i, report in enumerate(reports):
            height = _measure(report_flowables(report, profile, departments))
            page_h = PAGELESS_TOP + height + PAGELESS_BOTTOM + slack
            tid = f"r{i}"
            templates.append(
                PageTemplate(
                    tid, frames=[_frame(page_h, PAGELESS_TOP, PAGELESS_BOTTOM, tid)], pagesize=(PAGE_W, page_h)
                )
            )
            if i:
                story.extend([NextPageTemplate(tid), PageBreak()])
            story.extend(report_flowables(report, profile, departments))
        doc.addPageTemplates(templates)
        doc.build(story, canvasmaker=partial(rl_canvas.Canvas))
        if doc.page == len(reports):
            return buf.getvalue(), doc.page
        slack += 10 * mm  # measuring was off: retry with more room
    return buf.getvalue(), doc.page  # pragma: no cover


def render(reports: list[dict], data: dict, mode: str = "a4", title: str = "") -> tuple[bytes, int]:
    """Render the given reports to PDF. Returns (pdf bytes, page count)."""
    departments = {d["id"]: d for d in data.get("departments", [])}
    profile = data.get("profile", {})
    if mode == "pageless":
        return render_pageless(reports, profile, departments, title)
    return render_a4(reports, profile, departments, title)

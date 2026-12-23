"""
Generates mushroom_tracker_guide.pdf in the same directory.
Run: python generate_guide.py
"""

from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    PageBreak, HRFlowable, KeepTogether,
)
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm, cm
from reportlab.lib.colors import HexColor, black, white, Color
from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.lib.utils import ImageReader
from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate, NextPageTemplate
from reportlab.platypus.flowables import Flowable
from pathlib import Path
from datetime import date
from xml.sax.saxutils import escape
import io
import re


OUTPUT = Path(__file__).parent / "mushroom_tracker_guide.pdf"
W, H = A4

# ── Palette ──────────────────────────────────────────────────────────────────
GREEN       = HexColor("#2d6a4f")
GREEN_LIGHT = HexColor("#52b788")
GREEN_BG    = HexColor("#d8f3dc")
AMBER       = HexColor("#b5890a")
AMBER_BG    = HexColor("#fff3cd")
AMBER_BORDER= HexColor("#f0c040")
RED         = HexColor("#c0392b")
RED_BG      = HexColor("#fde8e8")
RED_BORDER  = HexColor("#e07070")
BLUE        = HexColor("#1a5276")
BLUE_BG     = HexColor("#dbeafe")
BLUE_BORDER = HexColor("#93c5fd")
PURPLE      = HexColor("#6b21a8")
PURPLE_BG   = HexColor("#f3e8ff")
DARK        = HexColor("#1a1a2e")
GRAY_DARK   = HexColor("#333333")
GRAY_MID    = HexColor("#666666")
GRAY_LIGHT  = HexColor("#f5f5f5")
GRAY_RULE   = HexColor("#dddddd")
WHITE       = HexColor("#ffffff")
TABLE_ALT   = HexColor("#f9f9f9")
CODE_BG     = HexColor("#f0f4f0")
CODE_BORDER = HexColor("#c8e6c9")
TAN         = HexColor("#c4a87a")
COVER_BG    = HexColor("#0c0a08")
COVER_GREEN = HexColor("#74c27a")
LOGO_PATH   = Path(__file__).parent / "logo.png.png"


# ── Styles ───────────────────────────────────────────────────────────────────
base = getSampleStyleSheet()

def make_style(name, parent_name="Normal", **kw):
    parent = base[parent_name]
    return ParagraphStyle(name=name, parent=parent, **kw)

H1 = make_style("H1",
    fontSize=20, textColor=GREEN, spaceAfter=8, spaceBefore=20,
    fontName="Helvetica-Bold", leading=24,
)
H2 = make_style("H2",
    fontSize=14, textColor=GREEN, spaceAfter=6, spaceBefore=14,
    fontName="Helvetica-Bold", leading=18,
)
H3 = make_style("H3",
    fontSize=11, textColor=GRAY_DARK, spaceAfter=4, spaceBefore=10,
    fontName="Helvetica-Bold", leading=14,
)
BODY = make_style("BODY",
    fontSize=10, textColor=GRAY_DARK, spaceAfter=6, spaceBefore=2,
    leading=15, fontName="Helvetica",
)
BODY_SM = make_style("BODY_SM",
    fontSize=9, textColor=GRAY_MID, spaceAfter=4, spaceBefore=0,
    leading=13, fontName="Helvetica",
)
BULLET = make_style("BULLET",
    fontSize=10, textColor=GRAY_DARK, spaceAfter=3, spaceBefore=1,
    leading=15, fontName="Helvetica", leftIndent=14, bulletIndent=0,
)
CODE_STYLE = make_style("CODE_STYLE",
    fontSize=9, textColor=HexColor("#1e4d2b"), spaceAfter=2, spaceBefore=2,
    leading=13, fontName="Courier", leftIndent=0,
)
CAPTION = make_style("CAPTION",
    fontSize=8, textColor=GRAY_MID, spaceAfter=8, spaceBefore=2,
    leading=11, fontName="Helvetica-Oblique", alignment=TA_CENTER,
)
TOC_1 = make_style("TOC_1",
    fontSize=11, textColor=GRAY_DARK, spaceAfter=4, spaceBefore=2,
    leading=14, fontName="Helvetica",
)
TOC_2 = make_style("TOC_2",
    fontSize=10, textColor=GRAY_MID, spaceAfter=3, spaceBefore=0,
    leading=13, fontName="Helvetica", leftIndent=16,
)


def p(text, style=BODY):
    return Paragraph(text, style)

def h1(text): return Paragraph(text, H1)
def h2(text): return Paragraph(text, H2)
def h3(text): return Paragraph(text, H3)
def sp(n=6):  return Spacer(1, n)
def rule():   return HRFlowable(width="100%", thickness=0.5, color=GRAY_RULE, spaceAfter=8, spaceBefore=4)


def bullet(items):
    return [Paragraph(f"&#8226; &nbsp; {item}", BULLET) for item in items]


def code_block(lines):
    rows = [[Paragraph(ln if ln else " ", CODE_STYLE)] for ln in lines]
    t = Table(rows, colWidths=[W - 4*cm])
    t.setStyle(TableStyle([
        ("BACKGROUND",   (0,0), (-1,-1), CODE_BG),
        ("BOX",          (0,0), (-1,-1), 0.5, CODE_BORDER),
        ("LEFTPADDING",  (0,0), (-1,-1), 10),
        ("RIGHTPADDING", (0,0), (-1,-1), 10),
        ("TOPPADDING",   (0,0), (-1,-1), 7),
        ("BOTTOMPADDING",(0,0), (-1,-1), 7),
    ]))
    return t


def callout(text, color=GREEN_BG, border=GREEN_LIGHT, label=None):
    content = f"<b>{label}</b>  {text}" if label else text
    inner = Paragraph(content, make_style("_cb", fontSize=9, textColor=GRAY_DARK, leading=14))
    t = Table([[inner]], colWidths=[W - 4*cm])
    t.setStyle(TableStyle([
        ("BACKGROUND",   (0,0), (-1,-1), color),
        ("BOX",          (0,0), (-1,-1), 0.75, border),
        ("LEFTPADDING",  (0,0), (-1,-1), 12),
        ("RIGHTPADDING", (0,0), (-1,-1), 12),
        ("TOPPADDING",   (0,0), (-1,-1), 8),
        ("BOTTOMPADDING",(0,0), (-1,-1), 8),
    ]))
    return t


def data_table(headers, rows, col_widths=None, zebra=True):
    header_row = [Paragraph(f"<b>{h}</b>", make_style("_th",
        fontSize=9, textColor=WHITE, leading=12, fontName="Helvetica-Bold")) for h in headers]
    body_rows = []
    for row in rows:
        body_rows.append([Paragraph(str(c), make_style("_td",
            fontSize=9, textColor=GRAY_DARK, leading=13)) for c in row])

    all_rows = [header_row] + body_rows
    t = Table(all_rows, colWidths=col_widths)
    t.setStyle(TableStyle([
        ("BACKGROUND",     (0,0), (-1,0), GREEN),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [WHITE, TABLE_ALT] if zebra else [WHITE]),
        ("LINEBELOW",      (0,0), (-1,0), 0, WHITE),
        ("LINEBELOW",      (0,1), (-1,-1), 0.3, GRAY_RULE),
        ("LEFTPADDING",    (0,0), (-1,-1), 8),
        ("RIGHTPADDING",   (0,0), (-1,-1), 8),
        ("TOPPADDING",     (0,0), (-1,-1), 5),
        ("BOTTOMPADDING",  (0,0), (-1,-1), 5),
        ("VALIGN",         (0,0), (-1,-1), "TOP"),
    ]))
    return t


# ── Page numbering canvas ─────────────────────────────────────────────────────

class NumberedCanvas(pdfcanvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_number(total)
            super().showPage()
        super().save()

    def _draw_page_number(self, total):
        pg = self._pageNumber
        if pg <= 2:
            return
        self.setFont("Helvetica", 8)
        self.setFillColor(GRAY_MID)
        self.drawRightString(W - 2*cm, 1.4*cm, f"Page {pg - 2} of {total - 2}")
        self.drawString(2*cm, 1.4*cm, "Mushroom Tracker v2.0 -- User Guide")
        self.setStrokeColor(GRAY_RULE)
        self.setLineWidth(0.3)
        self.line(2*cm, 1.8*cm, W - 2*cm, 1.8*cm)


# ── Shared mushroom drawing helper ───────────────────────────────────────────

def _draw_mushroom(c, cx, cy, cap_rw, cap_rh, cap_color, stem_color):
    """Draw a toadstool mushroom. (cx, cy) is the base of the cap / top of stem."""
    stem_w = cap_rw * 0.42
    stem_h = cap_rh * 1.1
    # stem
    c.setFillColor(stem_color)
    c.roundRect(cx - stem_w, cy - stem_h, stem_w * 2, stem_h + 2,
                stem_w * 0.7, fill=1, stroke=0)
    # gill underside arc
    c.setStrokeColor(HexColor("#5a4030"))
    c.setLineWidth(0.8)
    path = c.beginPath()
    path.moveTo(cx - cap_rw * 0.75, cy)
    path.curveTo(cx - cap_rw * 0.4, cy + cap_rh * 0.35,
                 cx + cap_rw * 0.4, cy + cap_rh * 0.35,
                 cx + cap_rw * 0.75, cy)
    c.drawPath(path, fill=0, stroke=1)
    c.setLineWidth(1)
    # cap dome
    c.setFillColor(cap_color)
    dome = c.beginPath()
    dome.arc(cx - cap_rw, cy - cap_rh, cx + cap_rw, cy + cap_rh,
             startAng=0, extent=180)
    dome.lineTo(cx - cap_rw, cy)
    dome.close()
    c.drawPath(dome, fill=1, stroke=0)
    # spots
    c.setFillColor(HexColor("#ffffff"))
    for sx, sy, sr in [
        (cx - cap_rw * 0.42, cy + cap_rh * 0.55, cap_rw * 0.12),
        (cx + cap_rw * 0.10, cy + cap_rh * 0.80, cap_rw * 0.17),
        (cx + cap_rw * 0.50, cy + cap_rh * 0.48, cap_rw * 0.10),
    ]:
        c.circle(sx, sy, sr, fill=1, stroke=0)


# ── Cover page ───────────────────────────────────────────────────────────────

def draw_cover(c, doc):
    c.saveState()

    # Full dark background
    c.setFillColor(COVER_BG)
    c.rect(0, 0, W, H, fill=1, stroke=0)

    # Logo photo: full page width, upper portion — no horizontal clipping
    logo_h = 0
    if LOGO_PATH.exists():
        try:
            img  = ImageReader(str(LOGO_PATH))
            iw, ih = img.getSize()
            # Scale so width fills page; cap so height ≤ 48% of page
            scale  = min(W / iw, H * 0.48 / ih)
            logo_w = iw * scale
            logo_h = ih * scale
            logo_x = (W - logo_w) / 2
            logo_y = H - logo_h - 1.8*cm   # flush near top with small margin
            c.drawImage(str(LOGO_PATH), logo_x, logo_y,
                        width=logo_w, height=logo_h)
        except Exception:
            _draw_mushroom(c, cx=W * 0.77, cy=H * 0.72,
                           cap_rw=4.0*cm, cap_rh=3.1*cm,
                           cap_color=HexColor("#2d5a3a"), stem_color=HexColor("#4a3520"))
            _draw_mushroom(c, cx=W * 0.88, cy=H * 0.58,
                           cap_rw=2.0*cm, cap_rh=1.6*cm,
                           cap_color=HexColor("#3a6845"), stem_color=HexColor("#3d2d1a"))

    # Separator between photo and text area
    sep_y = H - logo_h - 1.8*cm - 4
    c.setFillColor(TAN)
    c.rect(0, sep_y + 3, W, 2, fill=1, stroke=0)
    c.setFillColor(COVER_GREEN)
    c.rect(0, sep_y, W, 1.5, fill=1, stroke=0)

    # Dot grid in text area only
    c.setFillColor(HexColor("#1a1510"))
    for row in range(6):
        for col in range(12):
            dot_y = sep_y - 1.5*cm - row * 1.0*cm
            if dot_y > 2.8*cm:
                c.circle(1.8*cm + col * 1.55*cm, dot_y, 1.8, fill=1, stroke=0)

    # Left accent bar in text area
    c.setFillColor(COVER_GREEN)
    c.rect(2.2*cm - 5, sep_y - H * 0.32, 3, H * 0.28, fill=1, stroke=0)

    # Title text — centred, below the photo
    mid_y = sep_y - 2.4*cm
    c.setFillColor(WHITE)
    c.setFont("Helvetica-Bold", 34)
    c.drawCentredString(W / 2, mid_y, "Mushroom Tracker")
    c.setFillColor(COVER_GREEN)
    c.setFont("Helvetica-Bold", 18)
    c.drawCentredString(W / 2, mid_y - 1.4*cm, "User Guide  v2.0")
    c.setFillColor(TAN)
    c.setFont("Helvetica", 11)
    c.drawCentredString(W / 2, mid_y - 2.5*cm, "Batch & Biological Efficiency Tracking")

    # Bottom meta
    c.setFillColor(HexColor("#5a4e3a"))
    c.setFont("Helvetica", 8)
    c.drawString(2.2*cm, 2.2*cm, f"Generated {date.today().strftime('%B %d, %Y')}")
    c.drawRightString(W - 2.2*cm, 2.2*cm, "v2.0")

    c.restoreState()


def draw_inner_page(c, doc):
    pass


class CoverPlaceholder(Flowable):
    def wrap(self, aw, ah): return (aw, ah)
    def draw(self): pass


# ── Doc template that records where each numbered heading lands ──────────────

_HEADING_NUM = re.compile(r"^(\d+(?:\.\d+)?)\.?\s+(.*)$")


class GuideDoc(SimpleDocTemplate):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.headings = []

    def afterFlowable(self, flowable):
        if not isinstance(flowable, Paragraph) or flowable.style.name not in ("H1", "H2"):
            return
        m = _HEADING_NUM.match(flowable.getPlainText().strip())
        if m:
            # Printed page numbers skip the cover and the first TOC page.
            self.headings.append((m.group(1), escape(m.group(2)), str(self.page - 2)))


# ── TOC rows ──────────────────────────────────────────────────────────────────

def toc_row(num, title, pg):
    level = TOC_1 if "." not in num else TOC_2
    row = Table(
        [[Paragraph(f"{num}&nbsp;&nbsp;&nbsp;{title}", level),
          Paragraph(pg, make_style("_pgn",
              fontSize=10 if "." not in num else 9,
              textColor=GRAY_MID, alignment=TA_RIGHT))]],
        colWidths=[W - 5.5*cm, 1*cm]
    )
    row.setStyle(TableStyle([
        ("LEFTPADDING",  (0,0), (-1,-1), 0),
        ("RIGHTPADDING", (0,0), (-1,-1), 0),
        ("TOPPADDING",   (0,0), (-1,-1), 1),
        ("BOTTOMPADDING",(0,0), (-1,-1), 1),
    ]))
    return row


# ── Document build ────────────────────────────────────────────────────────────

def build(toc=None, target=None):
    doc = GuideDoc(
        target if target is not None else str(OUTPUT),
        pagesize=A4,
        leftMargin=2*cm, rightMargin=2*cm,
        topMargin=2.2*cm, bottomMargin=2.4*cm,
        title="Mushroom Tracker v2.0 User Guide",
        author="Mushroom Tracker",
    )

    cover_frame   = Frame(0, 0, W, H, leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    content_frame = Frame(2*cm, 2.4*cm, W - 4*cm, H - 4.6*cm, id="content")

    cover_tpl   = PageTemplate(id="cover",   frames=[cover_frame], onPage=draw_cover)
    content_tpl = PageTemplate(id="content", frames=[content_frame], onPage=draw_inner_page)
    doc.addPageTemplates([cover_tpl, content_tpl])

    story = []

    # Cover page
    story.append(CoverPlaceholder())
    story.append(PageBreak())
    story.append(NextPageTemplate("content"))

    # ══════════════════════════════════════════════════════════════════════
    # TABLE OF CONTENTS
    # ══════════════════════════════════════════════════════════════════════
    story += [h1("Table of Contents"), rule(), sp(4)]
    # Built from the H1/H2 headings and the pages they landed on in the
    # previous pass (see main()), so numbers and pages never drift.
    toc_entries = toc or [("", "(table of contents is filled in on the next pass)", "")]
    for num, title, pg in toc_entries:
        story.append(toc_row(num, title, pg))
    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 1. INTRODUCTION
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("1. Introduction"),
        rule(),
        p("Mushroom Tracker is a local tracking system for small-scale mushroom cultivation. "
          "It records substrate recipes, spawn details, environmental conditions, per-flush "
          "harvest data, and sales so you can measure and improve your Biological Efficiency (BE%) "
          "over time."),
        sp(),
        p("The system consists of two interfaces sharing a single SQLite database:"),
        sp(4),
        *bullet([
            "<b>Web App</b> — a browser-based dashboard (Flask) for day-to-day use, including "
            "a phone-sized <b>Quick entry</b> page for logging from the grow room (Section 7)",
            "<b>CLI Tool</b> — a terminal interface for quick logging without a browser",
        ]),
        sp(8),
        callout(
            "Both tools read and write to the same <b>mushroom_data.db</b> file. "
            "Data logged via the CLI appears immediately in the web app and vice versa.",
            label="Note:"
        ),
    ]

    # ══════════════════════════════════════════════════════════════════════
    # 2. SYSTEM OVERVIEW
    # ══════════════════════════════════════════════════════════════════════
    story += [
        sp(12),
        h1("2. System Overview"),
        rule(),
        p("The tracker is organized around five core concepts:"),
        sp(6),
        data_table(
            ["Concept", "What It Tracks", "Key Data"],
            [
                ["Chamber",
                 "A physical environment: an incubation room or a fruiting chamber",
                 "Name, location, type (Incubation Chamber / SGFC / Martha Tent / etc.), optional "
                 "temp and humidity targets used when a species has none, optional retired date"],
                ["Batch",
                 "One fruiting block or bag, from prep through retirement",
                 "Species, strain, label code, substrate recipe, spawn lot, wet weight, "
                 "colonizing and fruiting targets, BE%"],
                ["Flush",
                 "A single harvest event from a batch",
                 "Flush number, harvest date, pinning date, weight, quality rating"],
                ["Environment Log",
                 "Point-in-time chamber readings",
                 "Temperature, humidity, CO2, FAE fan cycles, linked batch"],
                ["Sale",
                 "A mushroom sale transaction",
                 "Batch, date, fresh/dried weight sold, price per lb, destination"],
                ["AI Briefing",
                 "Daily AI-generated status report",
                 "Claude analysis of all active batches: attention items with severity, "
                 "environmental alerts, on-track list, pattern observations, and suggested actions"],
            ],
            col_widths=[2.8*cm, 5.2*cm, 8.2*cm],
        ),
        sp(10),
        p("Data flows from Batch (substrate + spawn recipe) through Flush (yield events) "
          "to the Report page where <b>Biological Efficiency</b> ranks every batch by a single "
          "normalized number, making cross-batch and cross-season comparisons straightforward."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 3. GETTING STARTED
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("3. Getting Started"),
        rule(),
        h2("3.1  Requirements"),
        p("Python 3.9 or later is required. Install the dependencies with:"),
        sp(4),
        code_block([
            "python -m pip install flask rich waitress",
            "",
            "# For the AI Daily Briefing agent:",
            "python -m pip install anthropic apscheduler",
            "",
            "# Optional — to regenerate this PDF guide:",
            "python -m pip install reportlab",
        ]),
        sp(6),
        p("<b>flask</b> powers the web app. <b>rich</b> powers the CLI terminal output. "
          "<b>waitress</b> is the production WSGI server that handles concurrent requests. "
          "<b>anthropic</b> is the Python SDK for the Claude API used by the AI briefing agent. "
          "<b>apscheduler</b> runs the 06:00 daily briefing schedule. "
          "The database engine (sqlite3) is part of Python's standard library and requires "
          "no installation."),
    ]

    story += [
        sp(10),
        h2("3.2  Running the Web App"),
        p("Navigate to the folder containing the scripts and run:"),
        sp(4),
        code_block(["python mushroom_app.py"]),
        sp(4),
        p("Then open your browser to <b>http://localhost:5000</b>. "
          "The app is served by <b>Waitress</b>, a multi-threaded WSGI server, "
          "so concurrent requests (multiple browser tabs, background briefing fetches) "
          "are handled without queuing. "
          "The server listens on your local network (port 5000), so a phone on the same Wi-Fi "
          "can open the Quick entry page (Section 7). There is no login, so keep it on a "
          "network you trust. "
          "Keep the terminal window open while using the app. "
          "On Windows, <b>launch.bat</b> starts the server minimized and opens the app in Chrome."),
        sp(4),
        callout("To stop the server, press <b>Ctrl+C</b> in the terminal window.", label="Tip:"),
    ]

    story += [
        sp(10),
        h2("3.3  First-Time Setup"),
        p("The first time you open the web app, you will be redirected to the setup page. "
          "Fill in your chamber details:"),
        sp(6),
        data_table(
            ["Field", "Description", "Suggested Value"],
            [
                ["Chamber Name",    "Short identifier for your setup",                              "SGFC-1"],
                ["Location",        "Where the chamber lives",                                      "Basement"],
                ["Chamber Type",    "Physical setup type — used to filter and compare chamber performance",
                                    "Shotgun Fruiting Chamber, Martha Tent, Incubation Chamber, etc."],
                ["Target Temp",     "Optional. Used for a new batch only when its species has no targets. Blank = no target",  "72"],
                ["Target Humidity", "Optional. Same rule as Target Temp. An incubation chamber can leave it blank",    "90"],
                ["Notes",           "Optional — substrate type, hole density, etc.",                "--"],
            ],
            col_widths=[4*cm, 7*cm, 5.2*cm],
        ),
        sp(8),
        p("After saving, you will land on the Dashboard. Add your first batch "
          "using the <b>+ New Batch</b> button. "
          "To add more chambers later — or edit an existing one — use the "
          "<b>Chambers</b> page in the navigation bar. "
          "Each chamber has its own name, location, type, and default targets. "
          "When you have more than one chamber, each batch card on the Batches page "
          "and Dashboard shows the assigned chamber name below the species line. "
          "If you start blocks yourself, also add an incubation chamber (type "
          "<b>Incubation Chamber</b>, e.g. INC-1): new blocks from Quick entry go there "
          "first (see Section 7.1)."),
    ]

    story += [
        sp(10),
        h2("3.4  Sandbox Mode"),
        p("The app ships with a <b>sandbox database</b> that is completely separate from your "
          "production data. Use it to experiment with new workflows, test bulk imports, or "
          "explore the app without any risk to real records."),
        sp(8),
        data_table(
            ["Element", "Behavior"],
            [
                ["PROD pill (green, top-right navbar)",
                 "You are in production. Click to switch to the sandbox."],
                ["SANDBOX pill (amber, top-right navbar)",
                 "You are in the sandbox. Click to return to production."],
                ["Amber banner (top of every page)",
                 "Visible only in sandbox mode as a persistent reminder."],
                ["'Exit to Production' link",
                 "Appears in the amber banner — one click returns you to production."],
            ],
            col_widths=[6.2*cm, 10*cm],
        ),
        sp(8),
        p("The two databases are completely independent files:"),
        sp(4),
        *bullet([
            "<b>mushroom_data.db</b> — your production database",
            "<b>mushroom_data_sandbox.db</b> — the sandbox; created automatically "
            "the first time you switch into sandbox mode",
        ]),
        sp(8),
        p("To seed the sandbox with six months of realistic test data, run:"),
        sp(4),
        code_block(["python seed_data.py --sandbox"]),
        sp(4),
        p("The command creates the sandbox file and its full schema from nothing if it is "
          "missing, so it also works on a fresh install. "
          "The sandbox schema is identical to production — every feature works the same way."),
        sp(6),
        callout(
            "seed_data.py <b>deletes every batch, flush, environment reading and sale</b> in the "
            "database it targets before adding test data (chambers are kept). Always pass "
            "<b>--sandbox</b>. Without it, the script targets your production database and "
            "wipes your real records.",
            label="Warning:", color=RED_BG, border=RED_BORDER
        ),
        sp(6),
        callout(
            "Switching databases does not restart the server. The toggle takes effect "
            "immediately and persists for your browser session. "
            "Both databases can exist on disk at the same time without conflict.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("3.5  Weight Units"),
        p("All weight values in the app display in <b>grams</b> by default. "
          "A small pill button in the top-right of the navigation bar — "
          "immediately to the right of the PROD/SANDBOX pill — lets you "
          "switch every weight display between grams and pounds+ounces with "
          "a single click."),
        sp(6),
        data_table(
            ["Mode", "Button label", "Example values"],
            [
                ["Grams (default)", "g",
                 "210g &nbsp;·&nbsp; 1 450g &nbsp;·&nbsp; 38g"],
                ["Imperial", "lb·oz",
                 "7.4 oz &nbsp;·&nbsp; 3 lb 3 oz &nbsp;·&nbsp; 1.3 oz"],
            ],
            col_widths=[4*cm, 3.5*cm, 8.7*cm],
        ),
        sp(6),
        p("The conversion rules:"),
        sp(4),
        *bullet([
            "Values below one pound (453.6 g) display as ounces with one decimal — e.g. <b>7.4 oz</b>",
            "Values at or above one pound display as whole pounds plus rounded ounces — "
            "e.g. <b>3 lb 3 oz</b>",
            "Whole pounds with less than half an ounce remainder display as pounds only — "
            "e.g. <b>2 lb</b>",
        ]),
        sp(6),
        callout(
            "The unit preference is saved in your browser's local storage and persists across "
            "all pages and browser sessions. Chart axis labels remain in grams — the toggle "
            "affects only the numeric weight values shown in stat cards, tables, and detail grids.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 4. BIOLOGICAL EFFICIENCY (BE%)
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("4. Biological Efficiency (BE%)"),
        rule(),
        h2("4.1  What It Is and Why It Matters"),
        p("Biological Efficiency (BE%) is the single most important number in this system. "
          "It tells you how much fresh mushroom weight you got per unit of dry substrate invested:"),
        sp(6),
        callout(
            "BE% = (total fresh yield in grams / dry substrate weight in grams) x 100",
            color=GREEN_BG, border=GREEN_LIGHT, label="Formula:"
        ),
        sp(8),
        p("For example: a batch made with 500g of dry substrate that yields 400g total "
          "fresh mushrooms has a BE% of 80%."),
        sp(6),
        p("BE% normalizes yield against the input, so you can directly compare:"),
        sp(4),
        *bullet([
            "Different substrate recipes on the same species",
            "The same recipe across different seasons or chambers",
            "Different strains of the same species",
            "Your operation year-over-year as you refine your process",
        ]),
        sp(8),
        p("The Report page ranks all batches by BE% and color-codes each result:"),
        sp(6),
        data_table(
            ["BE% Range", "Rating", "What It Means"],
            [
                ["100% or above", "Excellent", "Top-tier performance. Substrate fully converted."],
                ["60 - 99%",      "Good",      "Solid result. Room for small gains in recipe or technique."],
                ["30 - 59%",      "Average",   "Typical for early batches. Review substrate and spawn rate."],
                ["Below 30%",     "Poor",      "Investigate substrate quality, contamination, or environmental stress."],
            ],
            col_widths=[3*cm, 2.5*cm, 10.7*cm],
        ),
    ]

    story += [
        sp(12),
        h2("4.2  BE% Benchmarks by Species"),
        sp(4),
        data_table(
            ["Species",       "Typical BE% Range", "Notes"],
            [
                ["Blue Oyster",   "75 - 150%",
                 "One of the highest BE producers. Well-colonized hardwood can exceed 100%."],
                ["Pearl Oyster",  "70 - 140%",
                 "Similar to Blue Oyster. Slightly more forgiving of temperature swings."],
                ["White Oyster",  "70 - 140%",
                 "White strain of P. ostreatus. Near-identical yields to Pearl Oyster."],
                ["Snow Oyster",   "70 - 140%",
                 "Trade name for white/cream P. ostreatus strains. Same parameters as White Oyster."],
                ["Black Oyster",  "70 - 130%",
                 "Cold-fruiting dark strain. High yield, similar to Blue Oyster."],
                ["Pink Oyster",   "60 - 120%",
                 "Warm-weather species (75-85F). Fast colonizer, aggressive fruiter."],
                ["King Oyster",   "70 - 90%",
                 "Valued for thick stems. Low FAE encourages longer, meatier fruiting bodies."],
                ["Lions Mane",    "40 - 100%",
                 "Lower BE than oysters but commands premium pricing. "
                 "More CO2-tolerant than oysters — fruits well up to ~1500 ppm."],
                ["Elm Oyster",    "40 - 80%",
                 "Slower colonizer. Cooler fruiting than other oysters. Less data available."],
                ["Chestnut",      "50 - 100%",
                 "Compact clusters, good shelf life. Less data available than oysters."],
                ["Nameko",        "40 - 80%",
                 "Cold-loving. Glutinous cap. Similar timeline to Shiitake."],
                ["Pioppino",      "30 - 70%",
                 "Dense clusters, cooler temps. Slower than oysters."],
                ["Shiitake",      "40 - 100%",
                 "Blocks require cold shocking to initiate fruiting. Longer colonization time."],
                ["Maitake",       "30 - 70%",
                 "Long colonization. Best on supplemented oak. Less common on substrate blocks."],
                ["Bunashimeji",   "30 - 60%",
                 "Very slow colonizer (45-90 days). Popular commercially; lower hobbyist data."],
                ["Enoki",         "30 - 70%",
                 "Requires cold fruiting chamber. Colonizes at room temp; fruits at 45-55F."],
                ["Golden Enoki",  "30 - 70%",
                 "Wild/natural form with golden-brown caps. Fruits slightly warmer (50-65F) than commercial white enoki."],
                ["Wine Cap",      "30 - 80%",
                 "Usually outdoor garden-bed cultivation. BE% varies widely by method."],
                ["Cordyceps",     "10 - 30%",
                 "Stroma (antler) yield by substrate weight. Grown for medicinal value."],
                ["Turkey Tail",   "5 - 20%",
                 "Medicinal species grown for polysaccharides. BE% low by design."],
                ["Reishi",        "10 - 40%",
                 "Low BE is normal -- value is in the antlers/caps, not bulk weight."],
            ],
            col_widths=[3.2*cm, 3.2*cm, 9.8*cm],
        ),
        sp(10),
        callout(
            "These ranges assume properly sterilized substrate, clean grain spawn at 10-20% "
            "spawn rate, and consistent fruiting conditions. Your actual results will vary "
            "and that variance is exactly what this tracker helps you understand.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("4.3  A Note on Dry Weight"),
        p("The system uses <b>pre-hydration dry weight</b> -- the weight of your substrate "
          "ingredients before any water is added. This is the most consistent and reproducible "
          "measurement because hydration levels vary batch to batch."),
        sp(4),
        p("When you weigh your sawdust, straw, and bran before mixing, record that total as "
          "the batch dry weight. Do not use the weight of the bag after sterilization."),
        sp(6),
        callout(
            "Consistency is what makes BE% useful. If you switch from pre-hydration to "
            "post-hydration weight mid-way through your records, your BE% numbers become "
            "incomparable. Pick pre-hydration and stick with it.",
            label="Important:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    # ══════════════════════════════════════════════════════════════════════
    # 4.4 CHAMBERS
    # ══════════════════════════════════════════════════════════════════════
    story += [
        sp(10),
        h2("4.4  Chambers"),
        p("The <b>Chambers</b> page (navigation bar, between Batches and Supplies) is where you "
          "manage all your fruiting and colonization environments. "
          "Each chamber has a name, optional location and type, and optional target "
          "temperature and humidity. A new batch uses the chamber's targets only when its "
          "species has none (see Target Temp in Section 6.1)."),
        sp(8),
        h3("Adding a Chamber"),
        p("Click <b>+ Add Chamber</b> at the top-right of the Chambers page. "
          "Fill in the name (required) and any optional fields, then click <b>Add Chamber</b>. "
          "The new chamber is immediately available when adding or editing batches "
          "and when importing Govee CSV data."),
        sp(8),
        h3("Editing a Chamber"),
        p("Click the <b>Edit</b> button on any row of the Chambers list "
          "to update its name, location, type, targets, or notes. "
          "Changes to default targets affect new batches only — "
          "existing batch targets are not modified. "
          "Leaving a target blank means the chamber has no target (an incubation room "
          "usually has no humidity target)."),
        sp(8),
        h3("Incubation Chambers"),
        p("A chamber whose type starts with <b>Incubation</b> (pick <b>Incubation Chamber</b> "
          "from the type list) is where colonizing blocks live. It is offered for new blocks "
          "in Quick entry and never as a fruiting chamber. Its dashboard tab lists the blocks "
          "still colonizing, and it does not raise fruiting alerts. "
          "See Section 7.1 for the full incubation-to-fruiting workflow."),
        sp(8),
        h3("Retiring a Chamber"),
        p("When a tent or room is taken down, open <b>Edit</b> and set the <b>Retired</b> date. "
          "A retired chamber:"),
        sp(4),
        *bullet([
            "is hidden from the dashboard chamber tabs, Quick entry and the new-batch forms",
            "raises no environment alerts",
            "stays in history: the Chambers list, past batches and sensor mappings still show it, "
            "marked <b>(retired)</b> with its date",
            "cannot be retired while it still holds open blocks: move or close them first",
        ]),
        sp(4),
        p("Clear the Retired date to bring the chamber back."),
        sp(8),
        h3("Chamber on Batch Cards"),
        p("Each batch card on the Batches page shows the assigned chamber name "
          "below the species line, so you can identify at a glance which environment "
          "each block is in when you have multiple chambers running simultaneously."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 5. THE DASHBOARD
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("5. The Dashboard"),
        rule(),
        p("The Dashboard is your home screen. It gives you an at-a-glance summary of everything "
          "happening in your setup. When you have more than one chamber, pill-shaped tabs "
          "appear below the page header — click any tab to switch the entire dashboard "
          "(stats, environment strip, batch grid, harvest forecast, and recent flushes) "
          "to that chamber. With a single chamber the tabs are hidden. "
          "Retired chambers get no tab (see Section 4.4)."),
        sp(8),
        h3("Stats Row"),
        p("Four summary cards across the top show stats for the selected chamber:"),
        sp(4),
        *bullet([
            "<b>Avg BE%</b> -- average biological efficiency across all batches with data",
            "<b>Total Yield</b> -- cumulative grams harvested across all batches in this chamber, "
            "including retired and finished batches (all time, this chamber)",
            "<b>Active Batches</b> -- batches not yet marked done or contaminated",
            "<b>Days Running</b> -- days since the earliest inoculation date",
        ]),
        sp(10),
        h3("Visual Hierarchy"),
        p("The dashboard is arranged top-to-bottom by urgency:"),
        sp(4),
        *bullet([
            "<b>Chamber tabs</b> -- visible only when more than one chamber is configured; "
            "selecting a tab scopes every section below it to that chamber",
            "<b>Environment strip</b> -- live temp and humidity gauges span the full width "
            "at the top so chamber status is always the first thing you see",
            "<b>Batch grid</b> -- all active batches in a full-width card below the strip",
            "<b>Harvest Forecast</b> -- projected windows for active batches",
            "<b>Recent Flushes</b> -- last six harvest events at the bottom",
        ]),
        sp(10),
        h3("Environment Strip"),
        p("The top strip shows the most recent temperature and humidity reading "
          "with color-coded status. A <b>History</b> link on the right opens the "
          "full environment log."),
        sp(4),
        data_table(
            ["Color", "Meaning"],
            [
                ["Green",  "Reading is within an acceptable range of target"],
                ["Amber",  "Temperature is more than 3F from target -- worth checking"],
                ["Red",    "Humidity is below 80% -- mist your chamber now"],
                ["No target", "Shown for humidity when the chamber has no humidity target (common for an incubation room)"],
            ],
            col_widths=[3*cm, 13.2*cm],
        ),
        sp(10),
        h3("Batch Grid"),
        p("A full-width card grid shows all <b>active</b> batches — those with a status of "
          "Colonizing, Colonized, Pinning, Fruiting, or Resting. "
          "Done, contaminated, and aborted batches are excluded so retired blocks "
          "do not clutter the working view. "
          "Blocks are placed by stage: a colonizing block shows under its incubation "
          "chamber's tab, and a block from Colonized on shows under its fruiting chamber. "
          "Each card shows the batch label, species and strain, assigned chamber name, "
          "substrate composition summary, and four live metrics: "
          "<b>Days</b> since inoculation, <b>Flushes</b> logged, <b>Yield</b> in grams, "
          "and <b>BE%</b> with its color-coded pill. Click any card to open the full "
          "Batch Detail page."),
        sp(10),
        h3("Recent Flushes"),
        p("A table at the bottom lists the last six flush events across all batches, "
          "with batch name, flush number, weight, and harvest date."),
        sp(10),
        h2("5.1  Harvest Forecast Card"),
        p("When any active batches are present, the dashboard shows a <b>Harvest Forecast</b> "
          "table above Recent Flushes. It projects the harvest window for every active batch "
          "by applying the species timeline midpoints from the growing configuration to "
          "the batch's current lifecycle state."),
        sp(6),
        data_table(
            ["Status", "Projection Basis", "Confidence"],
            [
                ["Colonizing",
                 "Inoculation date + colonization days + days to pin + days to harvest",
                 "Low — weeks of compounding uncertainty"],
                ["Colonized",
                 "Colonization end date + days to pin + days to harvest",
                 "Medium — colonization done, pin timing uncertain"],
                ["Pinning",
                 "Pinning start date + days to harvest",
                 "High — days away"],
                ["Fruiting",
                 "Today — already in harvest window",
                 "Imminent"],
                ["Resting",
                 "Last harvest date + 7 days rest + days to pin + days to harvest",
                 "Medium — next flush projection"],
            ],
            col_widths=[3*cm, 8.8*cm, 4.4*cm],
        ),
        sp(6),
        callout(
            "The <b>Window</b> column shows the earliest-to-latest range using the "
            "low and high ends of the species timeline. The <b>Projected Harvest</b> column "
            "shows the midpoint — treat it as the most likely date, not a guarantee. "
            "Confidence degrades the earlier in the lifecycle a batch is.",
            label="Reading the table:"
        ),
        sp(6),
        callout(
            "Once several blocks are running, use this table for market planning: "
            "sort active blocks by projected date to check whether enough volume "
            "will be in its harvest window at the same time before committing to a date.",
            label="Planning use:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 6. BATCH MANAGEMENT
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("6. Batch Management"),
        rule(),
        p("A <b>Batch</b> is the core record in the system -- one fruiting block or bag, "
          "from preparation through retirement. It holds your substrate recipe, spawn details, "
          "and lifecycle status, and accumulates flush data over time."),
        sp(6),
        p("The Batches page shows <b>active batches</b> (colonizing through resting) in the "
          "main grid. A collapsed <b>Retired</b> section at the bottom holds done, contaminated, "
          "and aborted batches — click the chevron to expand it. "
          "Retired cards display at reduced opacity with a dashed border, and link to the full "
          "Batch Detail page so flush history, yield, and BE% data remain accessible. "
          "Report figures such as the contamination rate are computed from the database "
          "and are unaffected by what is visible on screen."),
        sp(8),
        h2("6.1  Adding a Batch"),
        p("From the Batches page or Dashboard, click <b>+ New Batch</b>. "
          "The form is divided into four sections. "
          "For a quick log from the grow room, or to start a block in the incubation room "
          "with no fruiting chamber yet, use <b>Quick entry</b> instead (Section 7.3); "
          "this full form always assigns a fruiting chamber."),
        sp(6),
        h3("Identity Fields"),
        callout(
            "<b>Select Species first</b> — the form will auto-generate a consistent Batch Label "
            "in the format <b>[SPECIES CODE]-[NNN]</b> (e.g. BO-001, KO-006, SHI-002) "
            "as soon as you make a selection. You can edit the label afterwards if needed. "
            "The suggestion uses the same code rule as Quick entry, so a species gets the same "
            "code everywhere. "
            "If your species is not in the dropdown, choose <b>Other / Custom</b> and type the name — "
            "it gets a unique automatic code, and <b>the species is permanently added to the dropdown</b> "
            "for all future batches. No management screen is needed — it accumulates automatically as you use it.",
            label="How labels work:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(8),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Species",                   "Yes",
                 "Select from the dropdown. Starts with 22 built-in species; grows automatically "
                 "as you add custom ones. Drives the batch label code and ensures consistent naming. "
                 "If your species is not listed, choose Other / Custom and type the name — "
                 "it is saved to the dropdown permanently so it appears as a standard option on every future batch. "
                 "See the species code table below for all pre-defined entries."],
                ["Batch Label",               "Yes",
                 "Auto-filled from species in the format [CODE]-[NNN]. "
                 "Each code has its own counter (the highest number used so far plus one): "
                 "BO-001, BO-002... are all Blue Oyster batches. "
                 "Edit if you need a custom label."],
                ["Strain",                    "No",  "Elm Oyster, WR-100, HK35"],
                ["Inoculation Date",          "No",
                 "Defaults to today. Leave blank if you sourced the block from a supplier "
                 "and do not know when it was inoculated — the field is optional and "
                 "only affects colonization-time calculations, which are not meaningful "
                 "for blocks you did not colonize yourself. Set the Status field to "
                 "reflect the block's actual current stage (Colonized or Pinning) "
                 "rather than leaving it at Colonizing."],
                ["Fruiting Chamber Date",     "No",
                 "The date the block was placed into the fruiting chamber (e.g. your SGFC). "
                 "Quick entry's Move to fruiting fills it in for you. "
                 "The AI briefing agent decides whether a block is in its fruiting chamber "
                 "from its <b>status</b> (stage = location): Colonizing means the incubation "
                 "room; Colonized and later means the fruiting chamber, with fruiting "
                 "guardrails. "
                 "Displayed under the Colonizing step on the Batch Detail lifecycle timeline."],
                ["Sourced / Pre-made Block",  "No",
                 "Check this if the block was purchased from a supplier (e.g. North Spore) "
                 "rather than prepared in-house. "
                 "Checking this box automatically sets the Initial Status to <b>Colonized</b> — "
                 "sourced blocks arrive fully colonized, ready to initiate fruiting conditions. "
                 "Use the <b>Pins Forming</b> button on the Batch Detail page when pins appear, "
                 "or update status to Pinning manually. "
                 "If you are cold-shocking the block before it goes into the chamber, "
                 "log the shock in the <b>Cold Shocks</b> panel (Section 6.9) and leave "
                 "Date Out blank until it is done: the AI briefing agent treats a block with "
                 "an open cold shock as temporarily out of the chamber. "
                 "The agent will not flag missing substrate composition, sterilization, "
                 "or spawn details — those fields are not applicable for sourced blocks. "
                 "You may still enter estimated dry weight and moisture if known; they will be "
                 "used for BE% calculations without triggering missing-data alerts. "
                 "The Batch Detail page labels the batch as 'sourced block' in the subtitle."],
                ["Fruiting Chamber",          "No",
                 "Which chamber this batch will fruit in. "
                 "When you have more than one chamber configured, a dropdown appears so you can "
                 "assign the batch to any active chamber — not just the primary one. "
                 "Retired chambers are not offered. "
                 "If only one chamber exists, it is assigned automatically. "
                 "On the edit form, a block still in incubation shows "
                 "<b>— none yet (in incubation) —</b>; leave it so until the block moves "
                 "(Move to fruiting, Section 7.4). "
                 "The Chamber Fit Analysis card (see below) recommends the best option "
                 "as soon as you select a species."],
                ["Colonization Chamber",      "No",
                 "The chamber where this batch colonized, if different from the fruiting chamber. "
                 "Only shown when more than one chamber is configured."],
                ["Shelf",                     "No",
                 "The shelf number where this block is placed — 1 = bottom, higher numbers = higher shelves. "
                 "Free integer; enter any number that matches your physical shelf labels. "
                 "When set, the environment charts on the Batch Detail page filter sensor readings to "
                 "rows logged from the same shelf number (or rows with no shelf set), "
                 "so a top-shelf sensor does not distort data for a bottom-shelf block."],
                ["Target Temp (F)",           "No",
                 "Ideal fruiting temp for this species. "
                 "Auto-filled from species defaults when you select a species — "
                 "the hint below the field shows the species default and displays a "
                 "<b>Customized</b> badge if you change the value. "
                 "Clearing the field and re-selecting the species restores the default. "
                 "<b>Left blank</b>, it is resolved when you save: the species' targets first, "
                 "else the fruiting chamber's targets, else no target at all (never a silent "
                 "72 / 90). See <b>How Targets Are Chosen</b> below."],
                ["Target Humidity",           "No",
                 "Ideal RH % for this species. "
                 "Auto-filled from species defaults when you select a species — "
                 "same <b>Customized</b> badge and blank-field behavior as Target Temp above. "
                 "Drives the dashed reference lines on the Environment History chart "
                 "and on the batch-scoped environment chart on the Batch Detail page."],
                ["Status",                    "No",  "Defaults to Colonizing"],
                ["Notes",                     "No",  "Supplier info, intent, anything relevant"],
            ],
            col_widths=[3.5*cm, 2*cm, 10.7*cm],
        ),
        sp(10),
        callout(
            "<b>Chamber Fit Analysis</b> — When you select a species, an AI-powered fit card "
            "appears automatically in the form. It queries each chamber's last 24 hours of "
            "actual temperature and humidity readings, compares them to the species' fruiting "
            "requirements, and returns a recommendation from Claude with a fit badge: "
            "<b>Ideal</b> (conditions are within the species range), "
            "<b>Good</b> (close and manageable), "
            "<b>Marginal</b> (outside the preferred range but not extreme), or "
            "<b>Poor</b> (conditions would stress this species). "
            "The card also shows 2–3 sentences of reasoning and, when multiple chambers are "
            "configured, a ranked table of all options plus a <b>Use this chamber</b> button "
            "that updates the Fruiting Chamber dropdown. "
            "The recommendation is advisory — you can always override it.",
            label="New:", color=GREEN_BG, border=GREEN_LIGHT
        ),
        sp(10),
        h3("How Targets Are Chosen"),
        p("Every new block records its fruiting targets, a colonizing temperature, and where "
          "the targets came from:"),
        sp(4),
        *bullet([
            "<b>Species first</b>: the built-in species list, then the Species table "
            "(Section 25). Names match regardless of case, apostrophes or extra spaces, and "
            "by whole words (\"Velvet Pioppino\" finds the Pioppino entry).",
            "<b>Then the chamber</b>: the fruiting chamber's own targets, if it has both.",
            "<b>Else</b> no target (regular form) or 72 F / 90 % marked as defaults "
            "(Quick entry's Move to fruiting and the CLI).",
            "A species whose fruiting temperature range is wider than 20 F is too vague to use, "
            "so the chamber (or default) is used instead.",
            "The <b>colonizing temperature</b> comes from the species' colonization range, "
            "when it has one, and shows on the Batch Detail page as <b>Colonizing Temp</b>.",
            "Targets you type yourself are kept as <b>manual</b>; the Batch Detail page marks "
            "targets that are only defaults with <b>Targets: default</b>.",
        ]),
        sp(4),
        p("The same name matching is used everywhere a species is looked up: the Batch "
          "Detail page, the chamber fit suggestion, the harvest forecast, environment alerts "
          "and the AI briefing."),
        sp(10),
        h3("Species Code Reference"),
        p("The ten block codes in Section 7.3 (LP, LPAW, LM, BO, PPO, KO, REI, VP, SNO, GEN) "
          "always win. The codes below are used for the other built-in species when free. "
          "Any other species gets a unique automatic code, normally its initials (Birch Polypore gives BP), or, if that is taken, "
          "the initials plus more letters of the last word (BPO, BPOL); once a species has labels, it keeps that code."),
        sp(6),
        data_table(
            ["Species", "Code", "Species", "Code"],
            [
                ["Blue Oyster",    "BO",  "Shiitake",       "SHI"],
                ["Pearl Oyster",   "PO",  "Chestnut",       "CH"],
                ["Pink Oyster",    "PK",  "Reishi",         "REI"],
                ["Golden Oyster",  "GO",  "Maitake",        "MAI"],
                ["Elm Oyster",     "EO",  "Nameko",         "NAM"],
                ["White Oyster",   "WO",  "Pioppino",       "PIO"],
                ["Snow Oyster",    "SNO", "Enoki",          "ENO"],
                ["Golden Enoki",   "GEN", "",               ""],
                ["Black Oyster",   "BLK", "Cordyceps",      "COR"],
                ["King Oyster",    "KO",  "Turkey Tail",    "TT"],
                ["Lions Mane",     "LM",  "Wine Cap",       "WC"],
                ["Bunashimeji",    "BUN", "",               ""],
            ],
            col_widths=[4.5*cm, 2*cm, 4.5*cm, 2*cm],
        ),
    ]

    story += [
        sp(12),
        h2("6.2  Substrate Composition"),
        p("Record the percentage breakdown of your substrate ingredients. "
          "The percentages must sum to 100 -- the form validates this live and "
          "flags any discrepancy."),
        sp(6),
        data_table(
            ["Field", "Typical Range", "Notes"],
            [
                ["Hardwood %",       "70 - 90%", "Hardwood sawdust (oak, maple, beech). "
                                                  "Primary carbon source for wood-loving species."],
                ["Straw %",          "0 - 50%",  "Wheat straw or rye straw. "
                                                  "Faster colonization, lower overall BE than hardwood."],
                ["Wheat Bran %",     "5 - 20%",  "Nitrogen supplement. Higher bran = faster colonization "
                                                  "but increases contamination risk above 20%."],
                ["Other components", "0 - 30%",  "Coco coir, gypsum, oyster shell, coffee grounds, etc. "
                                                  "Free-text field with auto-complete suggestions from past entries — "
                                                  "each unique value is saved automatically so you do not retype it."],
                ["Substrate Notes",  "—",         "Qualitative prep observations that do not belong in the composition fields above. "
                                                  "Examples: 'used older bran', 'felt drier than usual', 'possible over-hydration'. "
                                                  "Kept separate so ingredient data stays machine-readable for future analysis."],
                ["Dry Weight (g)",   "Required for BE", "Total weight of all dry ingredients before hydration."],
            ],
            col_widths=[3.2*cm, 3.2*cm, 9.8*cm],
        ),
        sp(6),
        callout(
            "You must enter a Dry Weight to unlock BE% calculations. "
            "Without it, the system cannot compute biological efficiency for this batch.",
            label="Important:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story += [
        sp(12),
        h2("6.3  Sterilization Details"),
        p("Recording sterilization parameters helps trace contamination issues back to "
          "preparation rather than fruiting conditions."),
        sp(6),
        data_table(
            ["Field", "Description", "Example"],
            [
                ["Sterilization Method", "How the substrate was treated",
                 "Pressure cook, autoclave, pasteurize, field capacity"],
                ["Temperature (F)",      "Target sterilization temperature",
                 "250F for pressure cooking at 15 PSI"],
                ["Duration (min)",       "Total time at target temperature",
                 "90 minutes (standard for quart jars)"],
                ["Flow Hood Used",       "Whether a laminar flow hood was used",
                 "Check if yes. Reduces contamination risk significantly."],
            ],
            col_widths=[4*cm, 5.5*cm, 6.7*cm],
        ),
    ]

    story += [
        sp(10),
        h2("6.4  Spawn Details"),
        p("Spawn details tie a batch to a specific spawn lot, enabling tracing if a bad lot "
          "causes widespread contamination."),
        sp(6),
        data_table(
            ["Field", "Description", "Example"],
            [
                ["Spawn Type",           "Physical form of the spawn",
                 "Grain, sawdust, liquid culture, agar wedge"],
                ["Spawn Strain",         "Named variety from your supplier",
                 "WR-100, Elm Oyster, HK35, Fossil Oyster"],
                ["Spawn Rate %",         "Spawn weight as percentage of substrate weight",
                 "10-20% is typical. Higher = faster but more expensive."],
                ["Spawn Source/Supplier","Where the spawn came from. Free-text with auto-complete "
                 "suggestions from past entries — each unique supplier is saved automatically.",
                 "North Spore, Field & Forest, local farm"],
                ["Spawn Lot ID",         "Supplier lot or batch number for traceability",
                 "Lot #2026-03-A or internal code"],
            ],
            col_widths=[3.5*cm, 6*cm, 6.7*cm],
        ),
        sp(6),
        callout(
            "If a contamination wave hits multiple batches, check whether they share a spawn lot. "
            "The batch list and report page can be filtered or inspected to identify common lots.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("6.5  Fruiting Setup"),
        p("Record how the block was opened for fruiting. "
          "These fields help correlate cutting technique with pin site distribution, "
          "yield, and contamination risk across batches."),
        sp(6),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Cut Type", "No",
                 "How the block was opened. Options: "
                 "<b>Top</b> — opening cut across the top of the bag; "
                 "<b>Large X</b> — full-width X cut on a side face; "
                 "<b>Small X</b> — smaller X cut, typically 2-3 inches; "
                 "<b>U</b> — U-shaped flap cut; "
                 "<b>Horizontal</b> — straight horizontal slit across a face."],
                ["Number of Cuts", "No",
                 "Total number of cuts made on the block. "
                 "Record this to compare single-site vs. multi-site pinning outcomes."],
            ],
            col_widths=[3.5*cm, 2*cm, 10.7*cm],
        ),
    ]

    story.append(PageBreak())

    story += [
        h2("6.6  Batch Lifecycle"),
        p("Each batch moves through a defined lifecycle. "
          "The Batch Detail page shows a visual timeline with the current stage highlighted."),
        sp(8),
        data_table(
            ["Stage",        "Badge Color", "What It Means"],
            [
                ["Colonizing",   "Amber",
                 "Mycelium is actively spreading. The block is in the incubation room "
                 "(dark and warm; the species' colonizing temperature is shown on the Batch Detail page)."],
                ["Colonized",    "Blue",
                 "Substrate is fully covered and the block is in a fruiting chamber. "
                 "Quick entry's Move to fruiting sets this status (Section 7.4)."],
                ["Pinning",      "Purple",
                 "Tiny pin heads are forming. Maintain high humidity and good FAE."],
                ["Fruiting",     "Green",
                 "Mushrooms are actively growing. Harvest before caps begin to curl upward."],
                ["Resting",      "Gray",
                 "Post-harvest rest. Reduce humidity slightly; allow 3-7 days recovery."],
                ["Done",         "Dim",
                 "The block has given all it can. Retire or compost. "
                 "Setting this status automatically records <b>block_end_date</b> — "
                 "the completion date used to calculate total cycle length "
                 "(inoculation to exhaustion). The Batch Detail lifecycle card shows "
                 "the retirement date, total cycle days, cumulative yield, and final BE%."],
                ["Contaminated", "Red",
                 "Mold detected. Remove from the chamber immediately in a sealed bag."],
            ],
            col_widths=[2.8*cm, 2.5*cm, 10.9*cm],
        ),
    ]

    story += [
        sp(10),
        h2("6.7  Updating Batch Status"),
        p("Open the Batch Detail page and use the <b>Update Status</b> section. "
          "Select the new status and optionally add notes."),
        sp(6),
        p("When you select <b>Contaminated</b>, an additional field appears asking for "
          "the contamination type (e.g., Trichoderma, Aspergillus, bacterial wet rot). "
          "Recording this consistently helps you identify recurring patterns -- "
          "for example, green mold often indicates a sterilization or inoculation problem, "
          "while bacterial contamination often points to a substrate moisture issue."),
        sp(8),
        callout(
            "The <b>Colonized date</b> is recorded automatically the first time you set status to Colonized. "
            "The <b>Pinning date</b> works differently: each time you set status to Pinning, the date is "
            "staged internally and pre-filled into the next flush form's Pinning Date field. "
            "This means every flush — not just the first — gets its own accurate pin date, "
            "which is stored on the flush record where it belongs for per-flush analysis. "
            "The <b>Block end date</b> is recorded automatically when you set status to Done — "
            "it enables total cycle time calculation (inoculation to exhaustion) and feeds "
            "the AI agent's per-species average cycle length.",
            label="Note:"
        ),
        sp(8),
        h3("Starting Subsequent Flushes"),
        p("After logging a harvest the batch moves to <b>Resting</b> automatically. "
          "When you see new pins forming, the Batch Detail page shows a green "
          "<b>Ready for Next Flush?</b> card with a single "
          "<b>Pins Forming — Start Flush N</b> button. "
          "Clicking it records today as the pinning date and moves the batch to Pinning — "
          "framing the action as initiating the next cycle rather than reverting status."),
        sp(4),
        p("Each flush stores its own <b>pinning_date</b> and <b>harvest_date</b> independently, "
          "so the chronological record across all cycles lives in the flush log, not in "
          "batch-level fields. BE% and all per-flush reporting remain accurate across "
          "as many rest-and-fruit cycles as the block produces."),
        sp(8),
        h3("Cold Shocking"),
        p("Cold shocking (exposing a colonized block to cold temperatures to trigger pinning) "
          "does not need its own status. It lasts 12-24 hours and transitions immediately to Pinning, "
          "so creating a dedicated status would just mean two rapid updates with little value in between."),
        sp(4),
        p("The recommended approach:"),
        sp(4),
        *bullet([
            "When setting status to <b>Colonized</b>, add a note: <i>cold shocking tonight</i>",
            "Or when setting status to <b>Pinning</b>, note: <i>initiated with cold shock on [date]</i>",
            "This preserves the information without adding a status that is only ever active for one day",
        ]),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 6.7 BATCH DETAIL PAGE
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h2("6.8  Batch Detail Page"),
        p("The Batch Detail page is the main view for a single batch. "
          "It shows the lifecycle timeline, substrate and spawn summary, flush log, sales, "
          "a scoped environment chart, and a discussion log — "
          "all in one place without switching screens."),
        sp(6),
        *bullet([
            "<b>Previous / next arrows</b> at the left and right edges of the screen step to "
            "the neighbouring batch (in the order batches were added). The left and right "
            "arrow keys do the same when you are not typing in a field.",
            "The batch details show the fruiting targets, the <b>Colonizing Temp</b> when the "
            "species has one, and <b>Targets: default</b> when no species or chamber targets "
            "were found (see How Targets Are Chosen in Section 6.1).",
            "A block still in incubation has no fruiting chamber yet; its environment charts "
            "use the incubation chamber's readings.",
            "<b>Label</b> (top-right, also on Edit Batch) opens a 40 x 30 mm label image for the "
            "block in a new tab: code, species, inoculation date and a QR code back to this page. "
            "See Labels in Section 7.8.",
        ]),
        sp(10),
        h3("Environment Charts"),
        p("Three stacked line charts show environment readings for the period the batch has been "
          "active — one each for Temperature, Humidity, and CO₂. "
          "Each chart has its own y-axis scaled to the actual readings, so small "
          "variations are visible without one metric crowding out another. "
          "Above each chart, a header line shows the species' acceptable range for that metric "
          "so the target is always readable even when the range lines fall outside the "
          "visible axis area."),
        sp(6),
        data_table(
            ["Chart", "Data source", "Range lines"],
            [
                ["Temperature\n(green)",
                 "Chamber sensor readings for the batch's assigned chamber. "
                 "Falls back to ambient sensor data when no chamber-linked readings exist. "
                 "When the chamber has sensors on multiple shelves, each shelf is shown as "
                 "a separate colored line (Shelf 1 = green, Shelf 5 = orange, etc.).",
                 "Two dashed lines at the species' lo and hi fruiting temperature. "
                 "The y-axis always expands to include these lines."],
                ["Humidity\n(blue)",
                 "Same chamber (or ambient fallback) source as Temperature. "
                 "Multi-shelf sensors also show as separate lines.",
                 "Two dashed lines at the species' lo and hi fruiting RH."],
                ["CO₂\n(purple)",
                 "Ambient sensor data only (rows with no chamber assignment). "
                 "Only rendered when CO₂ readings exist for the batch's active period.",
                 "Two dashed purple lines at the species' lo and hi fruiting CO₂ tolerance. "
                 "Lions Mane: 400–1 500 ppm. Most oysters: 400–800 ppm."],
            ],
            col_widths=[2.5*cm, 6*cm, 7.7*cm],
        ),
        sp(6),
        p("The y-axis for each chart is computed from the actual readings ± 3 units of padding "
          "and always expands to include the species range reference lines, "
          "so the dashed targets are visible regardless of how far readings are from the species ideal."),
        sp(8),
        p("Resolution pills above the charts let you switch between 1-minute, 5-minute, "
          "10-minute, 30-minute, and 60-minute averages. "
          "The charts auto-select a resolution based on the batch's age: "
          "batches under 2 days default to 5m; under 7 days to 10m; otherwise 30m. "
          "A <b>↻ refresh pill</b> at the right end of the row reloads the page at the "
          "current resolution, pulling any new sensor readings that arrived since the page "
          "was last loaded — useful when auto-polling is running."),
        sp(8),
        callout(
            "Temperature and Humidity come from chamber-linked environment logs "
            "(rows tagged with the batch's chamber ID). "
            "If no chamber-linked rows exist yet — for example when all data has been "
            "imported from a Govee sensor as ambient — the charts fall back to ambient "
            "readings so data is always visible. "
            "CO₂ always comes from ambient rows exclusively. "
            "When a CO₂ sensor and a temp/humidity sensor share the same import timestamps, "
            "re-importing the CO₂ CSV backfills CO₂ values into the existing ambient rows "
            "rather than creating duplicates, so importing both sensors in either order "
            "produces a complete dataset. "
            "<b>Multi-shelf display:</b> when a chamber has sensors on multiple shelves, "
            "each shelf's readings are shown as a separate line with its own color. "
            "Each series is aligned to a shared time axis so shelves with less history "
            "correctly appear at their actual dates rather than at the start of the chart.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(12),
        h3("Flush Log — Days Pin→Harvest Column"),
        p("The Flush Log table on the Batch Detail page includes a <b>Days Pin→Harvest</b> column. "
          "It is computed automatically from the flush's pinning date and harvest date — "
          "no extra data entry is needed. The column shows <b>—</b> for any flush where the "
          "pinning date was not recorded."),
        sp(4),
        p("Use this column to spot species- and strain-specific harvest timing patterns. "
          "For example, if your best-quality Blue Oyster flushes consistently score 4-5 "
          "at 5-6 days but drop to 2-3 at 8+ days, that tells you the optimal pick window "
          "for that block. The Harvest Timing vs Quality scatter on the Report page plots "
          "this relationship across all batches for each species side by side."),
        sp(12),
        h3("Discussion Log"),
        p("The Discussion section at the bottom of the Batch Detail page is a timestamped "
          "log where you can record observations about the batch over time — "
          "similar to the discussion thread on a work item in project-management tools."),
        sp(6),
        *bullet([
            "Type a note and press <b>Add Note</b> — it is saved immediately with a timestamp",
            "Each note's timestamp row has two muted action links: "
            "<b>Edit</b> and <b>Remove</b>. "
            "Clicking <b>Edit</b> replaces the note text with an inline textarea pre-filled with "
            "the current content — no page navigation. "
            "Press <b>Save</b> to commit the change or <b>Cancel</b> to restore the original view. "
            "After saving, the timestamp shows the original creation time plus a smaller "
            "<i>(edited HH:MM)</i> indicator so you always know both when the note was written "
            "and when it was last changed.",
            "Clicking <b>Remove</b> prompts for confirmation before permanently deleting the note. "
            "Use this to remove a note that was accidentally added to the wrong batch.",
            "Notes appear in chronological order, oldest first, with the creation timestamp on each entry",
            "Existing text in the batch's <b>Notes</b> field (from before this feature was added) "
            "is automatically migrated into the Discussion log the first time the app starts",
            "Use discussion notes for things like: <i>first pins visible on left side</i>, "
            "<i>increased misting to 3x/day</i>, <i>hygiene deviation — wiped block surface</i>, "
            "<i>contamination resolved — green spot removed</i>",
        ]),
        sp(8),
        h3("Discussion Notes and the AI Agent"),
        p("The AI Daily Briefing agent reads the last 14 days of discussion notes (up to 10 per batch) "
          "as part of its snapshot. The agent treats these notes as grower ground truth — "
          "they carry more weight than automated alerts:"),
        sp(4),
        *bullet([
            "If a note records that an issue was resolved (e.g. <i>contamination spot removed</i>), "
            "the agent will not re-flag it as an active concern — it moves to Pattern Observations instead",
            "If a note explains an anomaly (e.g. <i>temp spike from opening the door</i>), "
            "the agent factors that in before escalating to a warning",
            "Notes documenting routine hygiene (cleaning, wiping, etc.) are treated as expected grower activity, "
            "not contamination risk signals",
        ]),
        sp(8),
        callout(
            "The Discussion log replaces the old single Notes field on the Update Status form. "
            "Setup notes (entered when the batch was created) still appear in the Substrate card "
            "as read-only setup context.",
            label="Note:"
        ),
        sp(12),
        h2("6.9  Cold Shock Tracking"),
        p("The <b>Cold Shocks</b> panel on the Batch Detail page logs each cold-shocking event "
          "for that batch. Cold shocking is not a lifecycle status — it is a treatment that "
          "can happen at any point and can be repeated — so it lives as its own log rather "
          "than as a status transition."),
        sp(6),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Date In",  "No",
                 "When the block entered cold shock. Defaults to today in the add form."],
                ["Date Out", "No",
                 "When the block came out. Leave blank while the block is still being shocked — "
                 "the table shows <b>in progress</b> until this is filled in."],
                ["Duration", "—",
                 "Calculated automatically in days once both dates are set. "
                 "Useful for identifying the minimum shock duration needed to trigger reliable pinning."],
                ["Temp (°F)", "No",
                 "Temperature during the shock. Record the actual fridge or cold room temp, "
                 "not the target."],
                ["Notes",    "No",
                 "Location (fridge, cold room, cold water bath), observations, or anything else worth tracking."],
            ],
            col_widths=[2.5*cm, 2*cm, 11.7*cm],
        ),
        sp(6),
        p("To add a record, fill in the inline form at the bottom of the panel and click <b>+ Add</b>. "
          "To edit an existing record, click <b>Edit</b> on that row — the form pre-fills with "
          "the existing values and the submit button changes to <b>Save</b>. "
          "Click <b>Cancel</b> to discard without saving."),
        sp(6),
        callout(
            "Over time, comparing cold shock duration and temperature against the days-to-pin "
            "recorded on subsequent flushes reveals your personal optimal shock parameters "
            "for each species. Use the Discussion log to note pin timing after a shock — "
            "that pairing is the data that will improve your results.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(16),
        h2("6.10  Contamination Events"),
        p("The <b>Contamination Events</b> panel on the Batch Detail page replaces the old "
          "single contamination flag with a structured event log. "
          "Each event records exactly <i>when</i> in the cycle, <i>where</i> in the "
          "substrate chain, and <i>what</i> appeared — information that a flag alone cannot capture."),
        sp(8),
        h3("Fields"),
        sp(4),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Stage",         "Yes",
                 "Where in the production chain the contamination appeared. "
                 "<b>grain</b> = inside the grain jar during colonization. "
                 "<b>substrate</b> = in the block substrate before fruiting pins form. "
                 "<b>block</b> = on the fruiting surface during a flush."],
                ["Day in Cycle",  "No",
                 "Days since inoculation (grain/substrate stages) or since the last flush (block stage). "
                 "Used to identify the colonization window where problems cluster."],
                ["Appearance",    "No",
                 "<b>Trichoderma</b> (bright green mold). "
                 "<b>Wet rot</b> (dark slime, bacterial). "
                 "<b>Bacterial</b> (yellow or sour-smelling). "
                 "<b>Cobweb</b> (white wispy, often recoverable). "
                 "<b>Other</b> (anything else — describe in notes)."],
                ["Notes",         "No",
                 "Location on the block, corrective action taken, whether the block was salvaged."],
            ],
            col_widths=[3*cm, 2.3*cm, 10.9*cm],
        ),
        sp(8),
        h3("Why Stage Matters"),
        p("Stage plus day-in-cycle reveals root cause. "
          "Grain-stage events at days 3–7 point to inoculation hygiene or spawn quality. "
          "Substrate-stage events at days 10–14 point to sterilization failure or field capacity. "
          "Block-stage events during fruiting point to environment or surface hygiene. "
          "Without this classification, all you know is that something went wrong; "
          "with it, you know <i>where to fix it</i>."),
        sp(6),
        callout(
            "Existing contaminated batches (those with the contamination flag set before this "
            "feature was added) are automatically seeded as a single <b>block</b>-stage event "
            "using the old contamination type field as the appearance. "
            "You do not need to backfill them manually — but you can add more precise events "
            "if you remember the details.",
            label="Migration:"
        ),
        sp(8),
        h3("Report Breakdown"),
        p("The Report page aggregates all contamination events into a breakdown table: "
          "stage × appearance × event count, sorted by frequency. "
          "An overall contamination rate (percentage of batches with at least one event) "
          "appears above the table. "
          "As events accumulate, the most common stage–appearance combination tells you "
          "exactly where your operation's hygiene bottleneck is."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 7. QUICK ENTRY (PHONE) AND THE INCUBATION WORKFLOW
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("7. Quick Entry (Phone)"),
        rule(),
        p("The <b>Quick</b> page is one phone-sized screen for the four things you log most "
          "often in the grow room: a <b>new block</b>, <b>moving a block to fruiting</b>, a "
          "<b>harvest</b>, and a <b>block that has ended</b>. Open it with the green "
          "<b>Quick</b> button at the right end of the navigation bar, or go straight to "
          "<b>/quick</b>. Each action is a card you open with one tap; the fields and buttons "
          "are sized for a thumb."),
        sp(6),
        callout(
            "The server listens on your local network, so a phone on the same Wi-Fi can open "
            "<b>http://&lt;computer's IP address&gt;:5000/quick</b>. Add it to the phone's home "
            "screen for one-tap access. The app has no login, so keep it on a network you trust.",
            label="From your phone:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(10),
        h2("7.1  Incubation and Fruiting: Stage = Location"),
        p("The tracker treats a block's stage as where it physically is:"),
        sp(4),
        data_table(
            ["Stage", "Where the block is", "What the tracker stores"],
            [
                ["Colonizing",
                 "The incubation room (a chamber whose type starts with <b>Incubation</b>, "
                 "e.g. <b>INC-1</b>)",
                 "Colonization chamber = the incubator; <b>no fruiting chamber yet</b>"],
                ["Colonized and later",
                 "A fruiting chamber (e.g. a <b>Martha tent</b> or SGFC)",
                 "Fruiting chamber = the tent; Fruiting Chamber Date = the day it moved"],
            ],
            col_widths=[3.2*cm, 6.2*cm, 6.8*cm],
        ),
        sp(6),
        *bullet([
            "Add at least one incubation chamber on the <b>Chambers</b> page (type "
            "<b>Incubation Chamber</b>) before logging new blocks from Quick entry. "
            "Its humidity target can stay blank.",
            "The <b>Dashboard</b> places each open block by stage: colonizing blocks show "
            "under the incubation chamber's tab, everything else under its fruiting chamber.",
            "<b>Environment alerts</b> only watch blocks whose fruiting chamber is the chamber "
            "being read, against fruiting ranges, so the incubation room does not raise "
            "fruiting alerts (see Section 14).",
            "A block moves from incubation to fruiting with <b>Move to fruiting</b> (Section 7.4).",
        ]),
        sp(10),
        h2("7.2  How a Save Works"),
        data_table(
            ["Behavior", "Detail"],
            [
                ["Saves once",
                 "Every form carries a one-time token. A double tap, a resend after a bad "
                 "signal, or the browser's back-and-resubmit saves only once; the second try "
                 "shows <b>Already saved: this form was sent before.</b>"],
                ["All or nothing",
                 "Each save writes its rows and one entry-log line in a single transaction. "
                 "If anything is wrong, a red message explains it and ends with "
                 "<b>Nothing was saved.</b>"],
                ["Confirmation",
                 "A green message names what was written and its log number, e.g. "
                 "<i>Added KO-006 to INC-1. Targets 60 F / 90 % RH (species), colonizing 70 F. Saved (log #12).</i>"],
                ["Expired form",
                 "If the page was open a long time or your browser session ended, the save is "
                 "refused with <i>This form has expired</i>. Reload the page and try again."],
            ],
            col_widths=[3.2*cm, 13*cm],
        ),
        sp(10),
        h2("7.3  New Block"),
        data_table(
            ["Field", "Notes"],
            [
                ["Species",
                 "Your ten block codes come first under <b>Your species</b>; each option shows "
                 "the next label, e.g. <i>KO · King Oyster (next KO-006)</i>. Below them, "
                 "<b>All species</b> lists the rest of the species table with automatic codes. "
                 "A name close to one of yours is marked <i>like CODE</i>; pick from Your "
                 "species when it is one of yours. Type in the filter box to narrow the list "
                 "(case, apostrophes and extra spaces are ignored)."],
                ["Source",
                 "<b>Own</b> or <b>Bought</b>. Bought marks the block as a sourced block."],
                ["Wet weight (g each)",
                 "Required, 1 to 20 000 g. Stored on the block and added to its "
                 "discussion log as <i>Wet weight at logging: ... g (quick entry)</i>."],
                ["How many",
                 "1 to 24 identical blocks in one save; they get consecutive labels "
                 "(KO-006, KO-007, ...)."],
                ["Incubation chamber",
                 "Shown only when you have more than one active incubation chamber. With one "
                 "it is used automatically; with none the save is refused until you add one."],
                ["Date",
                 "Defaults to today. Sets the inoculation and colonization start dates."],
            ],
            col_widths=[3.6*cm, 12.6*cm],
        ),
        sp(6),
        p("What a new block gets:"),
        sp(4),
        *bullet([
            "Status <b>Colonizing</b>, in the incubation chamber, with <b>no fruiting chamber</b>.",
            "A label of <b>[CODE]-[NNN]</b>: the highest number already used for that code "
            "plus one, three digits.",
            "Fruiting targets from the species only. If the species has no usable targets "
            "they stay blank until the move to fruiting.",
            "A <b>colonizing temperature</b> target from the species, when it has one "
            "(shown on the Batch Detail page as <b>Colonizing Temp</b>).",
            "Substrate, spawn and sterilization fields are left empty; fill them in later "
            "with <b>Edit Batch</b> if you want them.",
        ]),
        sp(8),
        h3("Block Codes"),
        p("These ten codes are fixed. Every other species gets a unique automatic code (see "
          "Section 6.1); the regular <b>+ New Batch</b> label suggestion uses the same rule, "
          "so a species gets the same code everywhere."),
        sp(6),
        data_table(
            ["Code", "Species", "Code", "Species"],
            [
                ["LP",   "Lion's Pride",                      "KO",  "King Oyster"],
                ["LPAW", "Lion's Paw",                        "REI", "Reishi"],
                ["LM",   "Lion's Mane (strain unknown)",      "VP",  "Velvet Pioppino"],
                ["BO",   "Blue Oyster",                       "SNO", "Snow Oyster"],
                ["PPO",  "Princess Pearl Oyster",             "GEN", "Golden Enoki"],
            ],
            col_widths=[1.8*cm, 6.3*cm, 1.8*cm, 6.3*cm],
        ),
        sp(10),
        h2("7.4  Move to Fruiting"),
        p("Use this the day a colonized block leaves the incubation room."),
        sp(6),
        data_table(
            ["Field", "Notes"],
            [
                ["Colonizing block",
                 "Lists open colonizing blocks with species, days in, and the incubator they "
                 "are in. Only colonizing blocks can move."],
                ["Fruiting chamber",
                 "Active chambers that are not incubation chambers."],
                ["Move date",
                 "Defaults to today; cannot be before the block went in."],
            ],
            col_widths=[3.6*cm, 12.6*cm],
        ),
        sp(6),
        p("The move sets, in one step: the fruiting chamber, status <b>Colonized</b>, the "
          "colonized date and the <b>Fruiting Chamber Date</b> (both the move date), and the "
          "fruiting targets: the species' targets, else the tent's own targets, else 72 F / "
          "90 % marked as defaults. Targets you typed yourself on the batch form are kept. "
          "The confirmation says how many days the block spent colonizing."),
        sp(10),
        h2("7.5  Harvest"),
        p("Pick any open block, enter the weight in grams and the harvest date. The flush "
          "number is always the next one, the pinning date comes from the last time the block "
          "was set to Pinning (if ever), and the block moves to <b>Resting</b> with its totals "
          "updated, exactly as <b>+ Log Flush</b> does (Section 8). Quality rating and notes "
          "are not asked for; add them later from the Batch Detail page."),
        sp(10),
        h2("7.6  Block Ended"),
        data_table(
            ["Field", "Notes"],
            [
                ["Block", "Any open block."],
                ["Outcome",
                 "<b>Done</b> (sets the block end date), <b>Contam.</b> (status Contaminated; "
                 "add a Contamination Event on the Batch Detail page for the type), or "
                 "<b>Tossed</b> (status Aborted, with today as the abort date)."],
                ["Note", "Optional. Goes to the block's discussion log."],
                ["Photo",
                 "Optional. JPG, PNG, HEIC or WEBP, up to 25 MB. Saved in a private folder "
                 "outside the repo (inbox/photos under the folder named by the "
                 "<b>MUSHROOM_OPS_DIR</b> environment variable); the file name is added to the "
                 "discussion log."],
            ],
            col_widths=[3.6*cm, 12.6*cm],
        ),
        sp(6),
        callout(
            "Photos are off (the card says <i>Photos are off</i>) unless MUSHROOM_OPS_DIR is set "
            "to a folder outside the app folder before the app starts. Set it as a Windows "
            "user environment variable and restart the app.",
            label="Photos:", color=AMBER_BG, border=AMBER_BORDER
        ),
        sp(10),
        h2("7.7  Entry Log"),
        p("Every Quick entry save is also recorded in the <b>Entry log</b> (link at the "
          "bottom of the Quick page, or <b>/quick/log</b>). It is read-only and lists the "
          "last 14 days by default (7, 30 and 90 day links at the top), newest first: label, "
          "action, the values saved, the rows written and the time. Use it for a weekly "
          "review of what was logged from the phone. Fix mistakes on the regular edit pages, "
          "or with a reviewed change set (see Data &amp; Backup in Section 29)."),
        sp(10),
        h2("7.8  Labels"),
        p("After you save a new block, the Quick page shows a <b>Label</b> button for each "
          "block added (the Entry log lists them too). Blocks, grain jars, LC jars and slants "
          "also have a <b>Label</b> button on their detail or edit page. It opens a black and "
          "white 40 x 30 mm label image in a new tab; on the phone, save or share it to the "
          "label printer's app and print it there. The tracker never prints by itself."),
        sp(4),
        *bullet([
            "The label shows the code (large), the species (smaller and wrapped onto two "
            "lines when long), the date the item was made with a word saying which date it is "
            "(<b>Inoc 12/20/26</b> for blocks and grain jars, <b>Prep 06/24/26</b> for LC jars, "
            "<b>Made 06/15/26</b> for slants) and a QR code that opens the item's page.",
            "Blocks and grain jars get a second date once they are colonized: "
            "<b>Coloniz 01/05/27</b> under the Inoc date. When you mark a block colonized "
            "(status change on the batch page, or Quick entry &gt; Move to fruiting) or fill in "
            "a grain jar's full colonization date for the first time, the next page shows a "
            "<b>Print new label</b> button; print it and stick it over the old label. No other "
            "reprints are needed.",
            "If the item has no date of its own, the label shows the day the record was added "
            "(<b>Added 12/15/26</b>), or no date if that is unknown too.",
            "Grain jars and LC jars have no label of their own, so their code is made from the "
            "record number: <b>GJ-012</b>, <b>LCJ-012</b>.",
            "The image is 203 dpi. If your printer app wants a sharper image, add "
            "<b>?dpi=300</b> to the label address.",
            "The QR code points to the address set in <b>MUSHROOM_LABEL_BASE_URL</b> (for example "
            "<b>http://&lt;computer's IP address&gt;:5000</b>). Without it the label uses the "
            "address you opened the page with, and swaps <b>localhost</b> for the computer's "
            "network address so a phone can open it. Set it if the computer's address changes "
            "often (give the PC a fixed address in your router), then restart the app.",
        ]),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 7. LOGGING FLUSHES
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("8. Logging Flushes"),
        rule(),
        p("A <b>Flush</b> is a single harvest event from a batch. "
          "Each batch can have many flushes. Log every picking event -- "
          "even small ones -- to build accurate yield data and BE% calculations."),
        sp(8),
        p("From a batch's detail page, click <b>+ Log Flush</b>. "
          "The form shows three live stats at the top: current BE%, lifetime yield, "
          "and the upcoming flush number."),
        sp(8),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Flush Number",        "Yes",
                 "Auto-filled with the next flush number. Override if recording a past event."],
                ["Harvest Date",        "No",
                 "Defaults to today. The date mushrooms were picked."],
                ["Pinning / Initiation Date", "Yes",
                 "When pins first became visible for this flush. "
                 "Pre-filled automatically from when you last set the batch status to Pinning — "
                 "adjust if the date is not quite right. "
                 "Stored on the flush record so every flush has its own pin date for analysis. "
                 "The Flush Log on the Batch Detail page shows a <b>Days Pin→Harvest</b> column "
                 "computed from this date and the harvest date — use it to see whether earlier "
                 "or later picking correlates with your quality ratings."],
                ["Fresh Weight (g)",    "Yes",
                 "Weigh with a kitchen scale. Always use fresh (wet) weight."],
                ["Quality Rating",      "No",
                 "1 (poor) to 5 (excellent). Rate visual quality and pin density."],
                ["Notes",               "No",
                 "Cluster size, aborts, unusual fruiting body shapes, any anomalies."],
            ],
            col_widths=[4*cm, 2*cm, 10.2*cm],
        ),
        sp(10),
        h3("Live BE Preview"),
        p("As you type the flush weight, the form shows a live preview:"),
        sp(4),
        *bullet([
            "New total yield after this flush",
            "Updated BE% if the batch has a dry weight recorded",
            "A hint label: Great flush! / Solid harvest / Small flush",
        ]),
        sp(10),
        h3("Quality Rating"),
        p("The 1-5 quality rating uses a button selector. Buttons fill green up to the "
          "selected number. Use it to track whether flush quality changes over the lifecycle -- "
          "a common pattern is peak quality at flush 1-2, declining by flush 3-4."),
        sp(10),
        h3("After Saving a Flush"),
        *bullet([
            "The batch's total yield and flush count update immediately",
            "BE% recalculates and the colored pill updates on the batch card",
            "The batch status is automatically set to <b>Resting</b>",
            "A bar chart on the Batch Detail page adds this flush to the visual record",
        ]),
        sp(10),
        h3("Multi-Flush Strategy"),
        p("Most batches produce 2-4 flushes before yields decline significantly. "
          "After each harvest, allow 5-7 days of rest (set status to Resting), "
          "then transition back to Fruiting once new pins appear. "
          "When yields drop below roughly 20% of your first flush weight, "
          "or BE% has plateaued, it is usually time to retire the block."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 8. SALES TRACKING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("9. Sales Tracking"),
        rule(),
        p("The Sales module lets you record every transaction and calculate revenue from "
          "your harvest. Navigate to <b>Sales</b> in the top navigation to view all transactions, "
          "or click <b>+ Log Sale</b> to record a new one."),
        sp(8),
        h2("Logging a Sale"),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Batch",                 "Yes",
                 "Select which batch the mushrooms came from."],
                ["Flush",                 "No",
                 "Optionally link the sale to a specific flush number."],
                ["Sale Date",             "No",  "Defaults to today."],
                ["Destination",           "No",
                 "Farmers market, restaurant, CSA, personal use, gift, other."],
                ["Customer",              "No",
                 "The specific buyer. Examples: Green Acres Restaurant, John Smith, "
                 "Saturday Market Booth 12. Free text -- used to identify who bought what "
                 "across multiple transactions."],
                ["Fresh Weight Sold (g)", "No",
                 "Weight of fresh mushrooms sold in grams."],
                ["Dried Weight Sold (g)", "No",
                 "Weight of dried mushrooms sold. Conversion from fresh is roughly 8-12:1."],
                ["Price per lb (USD)",    "No",
                 "Selling price in dollars per pound of fresh weight. "
                 "Typical retail: $8-20/lb for oysters."],
                ["Notes",                 "No",
                 "Customer name, market location, quality feedback."],
            ],
            col_widths=[4.2*cm, 2*cm, 10*cm],
        ),
        sp(10),
        h3("Revenue Calculation"),
        p("Revenue is calculated automatically as:"),
        sp(4),
        callout(
            "Revenue = (fresh weight sold in grams / 453.592) x price per lb",
            label="Formula:"
        ),
        sp(8),
        p("A live preview in the form updates as you type. "
          "For dried sales, record the dried weight in the dried field "
          "and leave price-per-lb blank (or enter the dried price separately in notes)."),
        sp(10),
        h3("Sales List Page"),
        p("The Sales list page shows three summary stats -- Total Revenue, Fresh Sold, "
          "and Dried Sold -- above a full transaction table. "
          "A breakdown by destination is shown in the Report page Sales Summary card."),
        sp(8),
        callout(
            "Sales data feeds directly into the Report page. Total revenue, "
            "sales by destination, and grams sold appear in the Sales Summary card "
            "alongside your yield and efficiency data.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 9. EDITING AND DELETING RECORDS
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("10. Editing and Deleting Records"),
        rule(),
        p("Every record in the tracker can be corrected or removed after the fact. "
          "Edit/Delete controls appear inline — no separate admin screen is needed."),
        sp(10),

        h2("Where to find the controls"),
        sp(6),
    ]

    edit_rows = [
        ["Chamber settings",
         "Gear icon in the top navigation bar (far right, next to the PROD/SANDBOX pill)."],
        ["Batch details",
         "Batch detail page → Edit Batch and Delete buttons (top-right header). "
         "Deleting a batch removes all its flushes and sales."],
        ["Individual flush",
         "Batch detail page → Flush Log table → Edit / Del buttons on each row."],
        ["Sale record",
         "Sales page or Batch detail page → table row → Edit / Del buttons. "
         "Also accessible from the sales sub-table on the batch detail page."],
        ["Environment reading",
         "Environment History page → table row → Edit / Del buttons."],
    ]

    er = [[
        Paragraph(f"<b>{rec}</b>", make_style("_en", fontSize=9, textColor=GRAY_DARK,
                                               fontName="Helvetica-Bold", leading=13)),
        Paragraph(loc, make_style("_el", fontSize=9, textColor=GRAY_DARK,
                                   fontName="Helvetica", leading=13)),
    ] for rec, loc in edit_rows]

    et = Table(er, colWidths=[3.8*cm, W - 3.8*cm - 3*cm])
    et.setStyle(TableStyle([
        ("ROWBACKGROUNDS", (0,0), (-1,-1), [WHITE, TABLE_ALT]),
        ("LINEBELOW",      (0,0), (-1,-2), 0.3, GRAY_RULE),
        ("LEFTPADDING",    (0,0), (-1,-1), 8),
        ("RIGHTPADDING",   (0,0), (-1,-1), 8),
        ("TOPPADDING",     (0,0), (-1,-1), 6),
        ("BOTTOMPADDING",  (0,0), (-1,-1), 6),
        ("VALIGN",         (0,0), (-1,-1), "TOP"),
        ("BOX",            (0,0), (-1,-1), 0.5, GRAY_RULE),
    ]))
    story.append(et)

    story += [
        sp(10),
        h2("Cascade delete rules"),
        sp(6),
        p("Deleting a <b>batch</b> automatically removes all flushes and sales linked to that batch. "
          "Environment readings that referenced the batch have their batch link cleared but are "
          "not deleted — chamber-level readings are preserved."),
        sp(6),
        p("Deleting a <b>flush</b> recalculates the batch totals (total flushes count and total "
          "yield) immediately so that BE% stays accurate."),
        sp(10),
        callout(
            "Batch delete shows a confirmation dialog listing how many flushes and sales "
            "will be removed. All other delete actions also require confirmation. "
            "There is no undo — export or back up your database file "
            "(<b>mushroom_data.db</b>) before bulk deletions.",
            label="Warning:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 10. LOGGING ENVIRONMENT READINGS (renumbered)
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("11. Logging Environment Readings"),
        rule(),
        p("Regular environment logging is the most important daily habit in this system. "
          "It lets you correlate conditions with pinning outcomes and yield results over time. "
          "Aim to log at least once per day, ideally at the same time each morning."),
        sp(8),
        p("Click <b>+ Log Reading</b> in the top navigation bar to open the log form."),
        sp(8),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Phase",              "No",
                 "Fruiting, Colonization, or Ambient/Baseline. "
                 "Helps segment your history by lifecycle stage."],
                ["Linked Batch",       "No",
                 "Optionally associate this reading with a specific batch "
                 "rather than the whole chamber."],
                ["Shelf",              "No",
                 "The sensor's physical position — 1 = bottom shelf. "
                 "Record this when you have multiple sensors at different heights in the same chamber. "
                 "Shelf-tagged readings are filtered on the Batch Detail charts "
                 "so each block's chart shows only the sensor nearest to it."],
                ["Temperature (F)",    "Yes", "Use a digital probe thermometer placed inside the chamber."],
                ["Humidity (% RH)",    "Yes",
                 "Use a digital hygrometer. Analog gauges are often inaccurate."],
                ["CO2 (ppm)",          "No",
                 "Requires a CO2 meter. Normal fresh air is ~400 ppm. "
                 "Above ~1000 ppm can delay or prevent pinning."],
                ["FAE Fan Cycles/Day", "No",
                 "Number of fanning or fan-on cycles per day. "
                 "Proxy for CO2 if you do not have a meter. Aim for 4-6x/day for fruiting."],
                ["Light Hours",        "No",  "Hours of light exposure in the past 24 hours."],
                ["Misting Count",      "No",  "How many times you misted today."],
                ["Notes",              "No",  "FAE adjustments, equipment changes, observations."],
            ],
            col_widths=[4*cm, 2*cm, 10.2*cm],
        ),
        sp(10),
        h3("Live Feedback"),
        p("As you type, the form shows instant feedback:"),
        sp(4),
        *bullet([
            "<b>Perfect range</b> -- within 2F of target temperature",
            "<b>Slightly off target</b> -- within 4F of target temperature",
            "<b>Far from target</b> -- more than 4F deviation",
            "<b>Excellent humidity</b> -- 85% RH or above",
            "<b>Consider misting</b> -- 75-84% RH",
            "<b>Too low -- mist now!</b> -- below 75% RH",
        ]),
    ]

    # ══════════════════════════════════════════════════════════════════════
    # 10. ENVIRONMENT HISTORY
    # ══════════════════════════════════════════════════════════════════════
    story += [
        sp(12),
        h1("12. Environment History"),
        rule(),
        p("The Environment page shows a dual-axis line chart plotting temperature (amber) "
          "and humidity (blue) for a selectable date and time range. "
          "Dashed lines show the target temperature and humidity for the most recently active batch -- "
          "the y-axes automatically expand to keep the target lines visible even when the chamber "
          "is running above or below the target. "
          "Below the chart, the All Readings table lists every reading with color-coded values."),
        sp(8),
        p("When more than one chamber is configured, pill-shaped tabs appear below the page header. "
          "Click any tab to switch the chart and the All Readings table to that chamber. "
          "The selected chamber is preserved when you change the date range or resolution — "
          "the filter form carries it through automatically."),
        sp(8),
        *bullet([
            "Temperature values more than 3F from the batch target display in <b>amber</b>",
            "Humidity values below 80% display in <b>red</b>",
            "In-range values display in <b>green</b>",
            "The chart header shows the number of data points currently plotted",
            "The chart title notes which batch the target lines are drawn from",
        ]),
        sp(8),
        p("Because targets are stored per batch rather than per chamber, the reference "
          "lines automatically reflect the needs of whatever species is currently active -- "
          "Pink Oyster at 80F shows a different target line than Blue Oyster at 68F, "
          "even if both ran in the same chamber."),
        sp(6),
        p("Use this page to spot patterns -- for example, if humidity consistently drops "
          "overnight, you may need to add more perlite or mist before bed. "
          "If you can see pinning events on the batch detail pages, try to correlate "
          "them with specific environmental conditions to find your personal recipe."),
        sp(10),
        h2("12.1  Chart Controls"),
        p("A control bar above the chart lets you zoom into any time window and adjust "
          "the resolution to match your sensor's data density."),
        sp(6),
        data_table(
            ["Control", "Behavior"],
            [
                ["From / To",
                 "Date and time pickers that define the chart window. "
                 "Set any range -- an hour, a day, a week -- and click <b>Apply</b>. "
                 "Defaults to the last 24 hours on page load."],
                ["Resolution (1m / 5m / 10m / 30m / 60m)",
                 "How readings are averaged before plotting. "
                 "At 1-minute sensor resolution, use 1m or 5m for short windows "
                 "and 30m or 60m for multi-day ranges to keep the chart readable. "
                 "Clicking a resolution pill applies immediately without needing Apply."],
                ["Apply button",
                 "Reloads the chart with the selected From / To range and current resolution."],
            ],
            col_widths=[4.2*cm, 12*cm],
        ),
        sp(8),
        callout(
            "The chart and the All Readings table below it are independent. "
            "Changing the chart range or resolution does not affect the table, "
            "which always shows all readings paginated.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("12.2  All Readings Table"),
        p("Below the chart, the <b>All Readings</b> panel lists every stored environment reading "
          "in reverse-chronological order. The table is collapsible and paginated so it stays "
          "manageable as your reading count grows. "
          "A <b>Shelf</b> column shows the sensor position for each reading — "
          "blank when no shelf was recorded."),
        sp(6),
        data_table(
            ["Control", "Behavior"],
            [
                ["Collapse toggle (chevron)",
                 "Click the All Readings header to collapse or expand the table. "
                 "The collapsed state is remembered in your browser across page reloads."],
                ["Per page selector",
                 "Choose 25, 50, 100, or All rows per page. "
                 "Your selection is saved in the browser and restored on your next visit."],
                ["Page number pills",
                 "Click any page number to jump directly to it. "
                 "Prev / Next and first / last buttons are also provided."],
            ],
            col_widths=[4.2*cm, 12*cm],
        ),
    ]

    story += [
        sp(10),
        h2("12.3  Govee Sensor Integration"),
        p("The app supports two complementary ways to get Govee sensor data into the "
          "environment log: <b>automatic API polling</b> for live data going forward, "
          "and <b>CSV import</b> for backfilling historical gaps."),
        sp(10),
        h3("Auto-Sync (Govee API)"),
        p("Click <b>Govee Auto-Sync</b> on the Environment History page to open the sensor "
          "setup page. This is the recommended approach for keeping data current without "
          "manual exports."),
        sp(6),
        data_table(
            ["Step", "Detail"],
            [
                ["1 — Refresh Devices",
                 "Click <b>Refresh Devices from API</b> to pull your sensor list directly "
                 "from the Govee cloud. All H5179 and H5140 sensors on your account appear "
                 "automatically. Requires GOVEE_API_KEY to be set as a Windows user "
                 "environment variable (same pattern as the Anthropic key)."],
                ["2 — Map sensors",
                 "For each sensor, choose a <b>Chamber / Location</b>: select a named chamber "
                 "if the sensor lives inside one, or choose <b>Ambient (no chamber)</b> for "
                 "standalone sensors. Optionally set a <b>Shelf</b> number (1 = bottom) so "
                 "readings are correctly filtered on Batch Detail charts when multiple sensors "
                 "are at different heights. <b>Placement</b> is <b>Room air</b> (default) or "
                 "<b>Block surface</b> for a sensor set between blocks; it chooses which "
                 "extra high-temperature alert applies (section 14). "
                 "Enable the checkbox for each sensor to poll."],
                ["3 — Save Mappings",
                 "Click <b>Save Mappings</b> to store the configuration. "
                 "The app will now poll all enabled sensors every <b>10 minutes</b> "
                 "automatically whenever the server is running, logging each sensor's reading "
                 "once per poll. The database is held only briefly while readings are written, "
                 "so pages stay responsive during a poll."],
                ["Sync Now",
                 "Click <b>Sync Now</b> to immediately pull a reading from all enabled sensors "
                 "without waiting for the next scheduled poll. Useful after first setup or "
                 "after a server restart."],
                ["Deduplication",
                 "A sensor is skipped if a reading already exists for the same chamber and shelf "
                 "within the last 8 minutes, so clicking Sync Now right after a scheduled poll "
                 "skips just the sensors that were already logged."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(10),
        h3("CSV Import (Historical Backfill)"),
        p("To fill gaps before auto-sync was set up, export a date range from the Govee app "
          "and use the <b>Import CSV</b> button. Supported sensors include the "
          "<b>H5179</b> (temperature and humidity) and CO2-capable models such as the "
          "<b>H5182 / H5183</b>."),
        sp(6),
        *bullet([
            "Open the Govee Home app and tap your sensor device",
            "Tap the graph icon to open the history view",
            "Select a date range and tap <b>Export</b>",
            "Upload the .csv file using the Import CSV page — select the matching chamber and shelf",
        ]),
        sp(8),
        data_table(
            ["Feature", "Detail"],
            [
                ["Chamber / Ambient",
                 "Link readings to a specific chamber or store as Ambient for standalone sensors."],
                ["Shelf",
                 "Tag all imported rows with a shelf number. "
                 "Import each sensor's CSV separately and assign the correct shelf to each."],
                ["CO2 support",
                 "A CO2 or Carbon column is captured automatically if present. "
                 "Exports without CO2 (H5179) still import cleanly."],
                ["Deduplication",
                 "Existing timestamps are skipped. For ambient CO2 imports, the importer "
                 "backfills CO2 into an existing temp/humidity row at the same timestamp "
                 "rather than inserting a duplicate — import both sensors in any order "
                 "and the dataset merges correctly."],
                ["AI Briefing integration",
                 "Both auto-synced and CSV-imported readings feed into the daily briefing's "
                 "environmental alerts automatically — no extra steps needed."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 12. LIGHT CONTROL
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("13. Light Control"),
        rule(),
        p("The <b>Lights</b> page (nav bar) lets you control Govee smart lights and plugs "
          "directly from the tracker — no need to open the Govee app. "
          "Devices are discovered automatically from your Govee account once you click "
          "<b>Refresh Devices</b> on the Sensor Setup page."),
        sp(10),
        h2("13.1  Device Setup"),
        p("For each light or smart plug, assign a <b>Chamber</b> and a <b>Role</b> "
          "(Light, Mister, Fan, or Heater), then click <b>Save Settings</b>. "
          "Once mapped, the device appears in the Live Control panel and on the dashboard."),
        sp(6),
        data_table(
            ["Role", "Typical device", "Notes"],
            [
                ["Light",  "H6159 LED Strip or H5083 plug + lamp",
                 "Shown on dashboard with on/off status and schedule badge."],
                ["Mister", "H5083 smart plug + ultrasonic mister",
                 "Controllable from Lights page; same toggle UI as lights."],
                ["Fan",    "H5083 smart plug + fan",     "FAE fan controllable from the app."],
                ["Heater", "H5083 smart plug + heater",  "Supplement heat in colder months."],
            ],
            col_widths=[2.5*cm, 5*cm, 8.7*cm],
        ),
        sp(10),
        h2("13.2  Live Control"),
        p("The <b>Live Control</b> panel shows every mapped device with its current on/off state "
          "and a toggle button. Power states are cached in the database and refreshed by the "
          "10-minute Govee sync. Click <b>Refresh States</b> to force an immediate update "
          "without waiting for the next poll. "
          "Lights also have a <b>Brightness</b> slider (1-100%) with a <b>Set</b> button."),
        sp(10),
        h2("13.3  Light Schedules"),
        p("Each device can have a daily on/off schedule. Enter the on and off times "
          "(24-hour format) in the <b>Light Schedules</b> panel and click <b>Save Schedule</b>. "
          "The schedule takes effect immediately — no server restart needed. "
          "APScheduler fires the on/off command at the configured times every day. "
          "A schedule badge showing the on and off times appears on the dashboard "
          "next to the toggle for that device."),
        sp(10),
        h2("13.4  Dashboard Light Strip"),
        p("When at least one light or switch is mapped to the current chamber, "
          "a light strip appears below the environment readings on the Dashboard. "
          "Each device shows its role label, a colored dot (green = on, grey = off), "
          "the schedule times if configured, and an On/Off toggle button. "
          "Toggling from the dashboard works identically to toggling from the Lights page."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 13. ENVIRONMENT ALERTS
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("14. Environment Alerts"),
        rule(),
        p("The <b>Alerts</b> page (bell icon in the nav bar) configures push notifications "
          "and email alerts when a sensor or other hardware looks failed: a chamber out of "
          "range for a whole 90 minutes, a sensor that stops reporting, or a sensor that is stuck. "
          "Normal control swings (a humidifier cycling) do not alert. "
          "Alerts are evaluated after every Govee sensor sync (~10 minutes)."),
        sp(10),
        h2("14.1  How It Works"),
        *bullet([
            "Readings are compared against the fruiting temperature, humidity and CO2 "
            "range of every open block <b>physically in</b> that chamber; out of range for any "
            "block counts. The range comes from the block's species, matched the same way as "
            "everywhere else in the app.",
            "An incubation chamber uses the colonizing temperature range of its blocks, "
            "widened by 2 °F. Retired chambers and chambers with no open blocks raise no alerts.",
            "Each climate sensor is checked on its own, with three failure checks:",
            "<b>Out of range (window):</b> every reading of that sensor in the last 90 minutes "
            "is below the range (even the highest) or above it (even the lowest). A humidifier "
            "that cycles but still reaches the range never alerts. The check waits until about "
            "90 minutes of readings exist.",
            "<b>Sensor quiet:</b> no reading for 30 minutes while the app is running. Time the "
            "app or PC was off does not count.",
            "<b>Sensor stuck:</b> exactly the same value for 2 hours, or an impossible value "
            "(humidity at 0, or at 100 % for 20 minutes; temperature below 20 or above 120 °F). "
            "An impossible reading is kept in the log with its value in the notes, but left out "
            "of charts and averages.",
            "<b>No sensors reporting:</b> when no sensor has reported for 30 minutes while the app "
            "is running (Govee, the network or the poller down), one summary alert is sent "
            "instead of one per sensor.",
            "Each check fires one alert — both a push notification and an email — naming the "
            "chamber, the sensor and the check. Several problems on one sensor at the same sync "
            "come as one message. An alert is not repeated while the problem lasts; once it "
            "clears it re-arms after 30 minutes clear, so a value flipping in and out alerts once.",
            "Thresholds use the full species acceptable fruiting range, not the batch "
            "target midpoint, to avoid false positives from normal variation.",
        ]),
        sp(10),
        h2("14.2  Configuration"),
        data_table(
            ["Setting", "Description"],
            [
                ["Alerts enabled",
                 "Master on/off switch. Disable temporarily during planned maintenance "
                 "or cold-shocking without changing other settings."],
                ["ntfy Topic",
                 "Free push notification channel. Install the <b>ntfy</b> app (iOS / Android), "
                 "tap + and subscribe to your chosen topic name. "
                 "Alerts arrive as push notifications within seconds of a check firing. "
                 "No account, no carrier dependency."],
                ["Gmail Address",
                 "Email address to receive alert emails. Uses the Gmail SMTP account "
                 "configured via the GMAIL_APP_PASSWORD environment variable. "
                 "The email is sent to and from the same address so it arrives in your inbox."],
                ["Extra high-temperature alerts",
                 "Optional, per chamber, set separately for room-air and block-surface "
                 "sensors: warn when every reading of one sensor stays <b>at or above</b> a "
                 "temperature for a whole window (blank window = 90 min, 30-1440 allowed), for "
                 "example during a setpoint trial. It uses the same per-sensor window and "
                 "one-alert-then-re-arm rule as the other checks, and only chambers with open "
                 "blocks are checked. Leave the temperature blank to turn one off, or tap "
                 "<b>Turn all off</b> when the trial ends."],
                ["Send Test Notification",
                 "Fires a sample humidity alert to both configured channels "
                 "immediately. Reports success or failure for each channel in the flash message. "
                 "Use this after initial setup and after any settings change to confirm delivery."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(10),
        h2("14.3  Alert State Table"),
        p("The bottom of the Alerts page shows each sensor's checks: ok, waiting for data "
          "(not enough readings yet), alert sent (the problem is still there), or failing but "
          "not delivered yet (it retries on the next sync). The details column shows the "
          "window's lowest and highest reading, the time since the last reading, or how long "
          "a value has not changed."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # (old 11) REPORTS — now 14
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("15. Reports"),
        rule(),
        p("The Report page is the analytical center of the system. "
          "It aggregates all your batch, flush, environment, and sales data "
          "into a single performance summary."),
        sp(8),
        h3("BE% Ranking Table"),
        p("The primary element on the report page. Every batch with yield data is ranked "
          "from highest to lowest Biological Efficiency. Columns include:"),
        sp(4),
        *bullet([
            "Batch label and species",
            "Strain and substrate composition summary (HW / Straw / Bran percentages)",
            "Dry substrate weight",
            "Total fresh yield",
            "BE% pill (color-coded: excellent / good / average / poor)",
            "Total flush count",
            "Current status",
        ]),
        sp(8),
        p("This table is your primary tool for comparing recipes and strains. "
          "If two batches share the same species but different substrate formulas, "
          "their relative BE% directly shows which recipe performed better."),
        sp(10),
        h3("Flush Degradation Curve"),
        p("A line chart with one line per batch, x-axis = flush number, "
          "y-axis = weight in grams. "
          "A steep downward curve means the substrate was exhausted quickly. "
          "A flat or slowly declining line means the block is sustaining well. "
          "Only batches with 2 or more flushes appear on this chart."),
        sp(10),
        h3("Yield by Batch and Flush"),
        p("A stacked bar chart showing total yield per batch, colored by flush number. "
          "This makes it easy to compare total yield across batches "
          "and see which flush contributed the most to each batch."),
        sp(10),
        h3("Environment Summary"),
        p("Average, minimum, and maximum temperature and humidity across all logged readings. "
          "Use the min/max values to see how wide your swings are -- "
          "tighter control generally correlates with better BE%."),
        sp(10),
        h3("Harvest Timing vs Quality"),
        p("A scatter chart that plots <b>days from first pin to harvest</b> on the x-axis against "
          "<b>quality rating (1–5)</b> on the y-axis, with one colored series per species. "
          "The chart only appears when at least one flush has both a pinning date and a quality rating recorded. "
          "Hover any point to see the batch label, flush number, day count, and quality score."),
        sp(4),
        p("This chart answers the question your operation will eventually need to answer at scale: "
          "<i>for each species, what is the optimal number of days from pin to pick?</i> "
          "A cluster of high-quality points at 5-6 days tells you to pick early for that species. "
          "A cluster at 8-10 days tells you the species tolerates a longer window. "
          "The signal strengthens as more flushes accumulate — expect meaningful clusters after "
          "10-15 data points per species."),
        sp(10),
        h3("Sales Summary"),
        p("Total revenue, total fresh grams sold, total dried grams sold, "
          "and a breakdown of transaction count by destination "
          "(farmers market, restaurant, CSA, personal use, etc.)."),
        sp(10),
        h2("15.1  P&L Summary"),
        p("A four-panel card below the environment and sales cards shows a live "
          "<b>Profit &amp; Loss summary</b> for the entire operation:"),
        sp(6),
        data_table(
            ["Panel", "What It Shows"],
            [
                ["Revenue (FMV)",
                 "Total value of all yield across all batches — actual sales revenue "
                 "plus the fair market value of any unsold grams, using the species "
                 "prices configured on the Species Prices page."],
                ["Total Expenses",
                 "Sum of all logged expenses with a per-category breakdown "
                 "(Substrate, Spawn, Consumables, Equipment, Packaging, Overhead)."],
                ["Net Profit",
                 "Revenue minus all expenses. Green when positive, red when negative."],
                ["Net $/hr",
                 "Net profit divided by total labor hours logged. "
                 "This is the primary long-run efficiency metric — it captures "
                 "both the value of the harvest and the true cost of producing it. "
                 "Shows a prompt to log labor if no hours have been recorded yet."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(6),
        callout(
            "The P&L card will mostly show dashes and zeroes until you start logging "
            "labor and expenses. Once you have a few batches with both, you will have "
            "a real picture of what the operation earns per hour of work — and which "
            "species and substrate recipes drive the most profit per hour, not just "
            "the highest BE%.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(10),
        h2("15.2  Real vs Theoretical Toggle"),
        p("A two-button toggle in the top-right corner of the P&L card switches the "
          "Revenue, Net Profit, and Net $/hr panels between two views:"),
        sp(6),
        data_table(
            ["Mode", "Revenue Definition", "When to Use"],
            [
                ["Theoretical",
                 "FMV × total yield for all batches. Every gram harvested is valued "
                 "at the configured fair market price per species, regardless of "
                 "whether it was sold.",
                 "Default. Use to see what the harvest is worth at market rates — "
                 "useful before consistent sales data exists and for benchmarking "
                 "against the potential of your operation."],
                ["Real",
                 "Actual recorded sales revenue only. Only grams linked to a sale "
                 "with a price-per-lb count.",
                 "Use once you have real sales to compare actual income against the "
                 "theoretical FMV projection and see your effective yield-to-revenue "
                 "conversion rate."],
            ],
            col_widths=[2.5*cm, 5.8*cm, 7.9*cm],
        ),
        sp(6),
        p("Expenses and the by-category breakdown are fixed — they do not change between "
          "modes. The toggle affects only the revenue-derived figures. "
          "A description line below the toggle restates which mode is active and what it means."),
        sp(6),
        callout(
            "Switching to Real when you have no sales recorded will show $0.00 revenue. "
            "This is correct — it reflects that no sales have been entered, not that "
            "the harvest is worthless. Use Theoretical until you have a meaningful "
            "number of real sales transactions.",
            label="Note:", color=AMBER_BG, border=AMBER_BORDER
        ),
        sp(14),
        h2("15.3  Sourced-Block BE% Filter"),
        p("The BE% Ranking table header includes a three-button filter: "
          "<b>All</b> / <b>Sourced</b> / <b>Self-inoculated</b>. "
          "Clicking a filter hides non-matching rows and re-numbers ranks within the visible set. "
          "The filter is client-side — no page reload required."),
        sp(6),
        data_table(
            ["Filter", "Shows", "When Useful"],
            [
                ["All",
                 "Every batch with yield data.",
                 "Default view. Use to see your overall operation ranking."],
                ["Sourced",
                 "Only batches where <b>Sourced Block</b> was checked at creation — "
                 "purchased fruiting blocks or bags from a supplier.",
                 "Benchmarking vendor block quality. Sourced blocks are a vendor's recipe, "
                 "so BE% differences reveal vendor-to-vendor and species-to-species variation "
                 "without your substrate formula being a variable."],
                ["Self-inoculated",
                 "Only batches you grew from spawn — your own substrate recipe.",
                 "Isolating the effect of your recipe and process. "
                 "This is the baseline that improves as your recipes improve."],
            ],
            col_widths=[2.8*cm, 5.4*cm, 8*cm],
        ),
        sp(6),
        p("When both sourced and self-inoculated batches exist, a <b>comparison callout</b> "
          "appears below the filter buttons showing each group's average BE%. "
          "This callout only renders when both averages are defined — "
          "it disappears if all your batches are one type."),
        sp(6),
        callout(
            "Sourced block rows are marked with a small <b>S</b> badge next to the species name "
            "in the ranking table so the source type is visible at a glance even in the "
            "<b>All</b> view.",
            label="Visual:"
        ),
        sp(14),
        h2("15.4  Contamination Report Breakdown"),
        p("Below the P&L card, the Report page shows a <b>Contamination Analysis</b> section. "
          "It is driven entirely by events logged through the Contamination Events panel "
          "on each Batch Detail page."),
        sp(6),
        data_table(
            ["Element", "Description"],
            [
                ["Contamination Rate",
                 "Percentage of all batches that have at least one contamination event logged. "
                 "Calculated as: (distinct batch_ids in contamination_events) ÷ (total batches) × 100."],
                ["Breakdown Table",
                 "One row per unique stage × appearance combination, sorted by event count descending. "
                 "Shows which contamination type is most frequent and at which stage it appears. "
                 "A cluster at <b>grain / trichoderma</b> points to spawn or inoculation hygiene. "
                 "A cluster at <b>block / wet_rot</b> points to harvest-surface hygiene or excess moisture."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(6),
        callout(
            "The breakdown only becomes meaningful after 15–20 events are logged. "
            "Early on, one unusual event skews every category. "
            "Use it as a trend indicator once you have a full growing season of data.",
            label="Guidance:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 12. AI DAILY BRIEFING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("16. AI Daily Briefing"),
        rule(),
        p("The AI Daily Briefing is a one-page status report generated by Claude that analyzes "
          "all your active batches and environmental data and returns a prioritized list of "
          "issues, suggested actions, and pattern observations. It is designed to give you a "
          "single daily read that surfaces anything that needs attention without requiring "
          "you to review each batch individually."),
    ]

    story += [
        sp(10),
        h2("16.1  What It Does"),
        p("Each time a briefing runs, the system collects a full snapshot of your grow:"),
        sp(4),
        *bullet([
            "All active batches with their lifecycle status, days in current stage, and flush history",
            "Last 24 hours of environmental readings per batch or chamber — including sensor imports "
            "from the Govee CSV importer, which are linked by chamber rather than batch — "
            "with out-of-range streak detection using per-batch, phase-aware, species-specific thresholds",
            "Up to 10 discussion notes per batch from the last 14 days — "
            "grower observations logged via the Discussion panel on the Batch Detail page. "
            "These are treated as ground truth: a note recording that an issue was resolved "
            "prevents the agent from re-flagging it as an active concern",
            "Your historical averages per species — average BE%, colonization days, "
            "total cycle days (inoculation to block retirement), flush count, and "
            "days to first pin — used once you have 5+ completed batches per species",
            "Species timelines and expected performance benchmarks",
        ]),
        sp(6),
        p("That snapshot is sent to Claude, which returns a structured briefing with five parts: "
          "a plain-language summary, an attention list, environmental alerts, an on-track list, "
          "and pattern observations, plus any reminders dated today (see 16.5). The result "
          "is saved to the database and displayed on the Briefing page."),
    ]

    story += [
        sp(10),
        h2("16.2  Requirements"),
        p("The briefing agent requires two dependencies and one environment variable:"),
        sp(6),
        data_table(
            ["Requirement", "How to Set Up"],
            [
                ["anthropic package",
                 "Install with: python -m pip install anthropic apscheduler"],
                ["ANTHROPIC_API_KEY",
                 "Set as a Windows user environment variable. "
                 "Get your key from console.anthropic.com. "
                 "The app reads this automatically on startup — no config file needed."],
                ["apscheduler package",
                 "Installed alongside anthropic (same pip command above). "
                 "Powers the 06:00 daily schedule. "
                 "If not installed, the scheduler is silently disabled but manual runs still work."],
            ],
            col_widths=[4*cm, 12.2*cm],
        ),
        sp(8),
        callout(
            "If ANTHROPIC_API_KEY is not set, clicking 'Run Briefing Now' will show an error. "
            "The scheduler will also fail silently. Set the key and restart the app.",
            label="Note:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("16.3  The Briefing Dashboard"),
        p("Navigate to <b>Briefing</b> in the top navigation bar. "
          "The page shows the most recent briefing for today, or the most recent date "
          "that has one."),
        sp(6),
        h3("7-Day History Nav"),
        p("A row of date pills at the top lets you navigate to any of the last seven "
          "days that have a saved briefing. Each pill shows a badge:"),
        sp(4),
        data_table(
            ["Badge", "Meaning"],
            [
                ["Red number",    "Critical items found on that date — needs immediate attention"],
                ["Amber number",  "Attention-required items found (warnings or info)"],
                ["Green checkmark", "All batches on track — no issues found"],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
    ]

    story += [
        sp(10),
        h2("16.4  Running a Briefing"),
        sp(4),
        data_table(
            ["Method", "How", "When It Runs"],
            [
                ["Automatic",
                 "Runs in the background while the Flask app is running",
                 "Every day at 06:00. No action needed."],
                ["Manual (web)",
                 "Click the <b>Run Briefing Now</b> button on the Briefing page",
                 "Immediately. Overwrites today's briefing if one already exists."],
                ["Manual (CLI)",
                 "Run: python mushroom_agent.py",
                 "Immediately. Saves result to the database. "
                 "Prints a summary to the terminal."],
            ],
            col_widths=[2.8*cm, 7*cm, 6.4*cm],
        ),
        sp(8),
        callout(
            "Re-running a briefing on the same day overwrites the previous result. "
            "If environmental conditions changed significantly since the morning run, "
            "trigger a manual run to get an updated assessment.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story += [
        sp(10),
        h2("16.5  Reading the Output"),
        p("The briefing is divided into these sections:"),
        sp(6),
        data_table(
            ["Section", "What It Contains"],
            [
                ["Summary",
                 "A two or three sentence plain-language overview of the current state of all batches. "
                 "Three stat boxes show total critical, total attention, and total on-track counts."],
                ["Attention Required",
                 "Each item has a batch link, species, a plain-language description of the issue, "
                 "a severity badge, and a suggested action. "
                 "Severity levels: <b>Critical (red)</b> = immediate action needed; "
                 "<b>Warning (amber)</b> = monitor closely; <b>Info (blue)</b> = observation worth noting. "
                 "Severity is calibrated to context: a hygiene event on a fruiting block (surface wipe, "
                 "minor spot) is flagged as Warning, not Critical — the block is already producing, "
                 "and the response is monitoring, not removal. "
                 "A fully colonized block gets lower severity than a freshly inoculated one for similar deviations. "
                 "The agent only flags something here if it is actionable today — "
                 "it avoids re-raising issues that your discussion notes indicate are already resolved."],
                ["Environmental Alerts",
                 "Out-of-range readings that persisted for 2+ consecutive hours in the last 24 hours. "
                 "Shows the parameter, observed value, expected range, and duration. "
                 "Temperature, humidity, and CO2 are all monitored. "
                 "Thresholds are per-batch: the agent uses each batch's actual lifecycle status "
                 "(colonizing, pinning, fruiting, resting) and species-specific targets — "
                 "so a Shiitake fruiting at 83% RH is not flagged (its target is 80-90%), "
                 "while a Blue Oyster at the same reading would be (its target is 85-95%). "
                 "A colonizing batch is evaluated against colonization standards, not fruiting ones. "
                 "Where the block is comes from its status (stage = location): a Colonizing "
                 "block is in the incubation room and is read against its incubation chamber "
                 "with colonization guardrails; a Colonized, Pinning, Fruiting or Resting block "
                 "is in its fruiting chamber and fruiting guardrails apply, even if status is "
                 "still Colonized. "
                 "The agent will NOT flag a colonizing block for having no fruiting chamber or "
                 "prompt you to confirm placement; that is normal grower workflow. "
                 "A block with an open cold shock (no Date Out) is treated as temporarily out "
                 "of the chamber. "
                 "Species are matched the same way as everywhere else in the app (case, "
                 "apostrophes and spacing ignored, whole-word matches). Alert items that are not "
                 "tied to one batch show without a batch link."],
                ["On Track",
                 "Batches with no issues. Shown as green pills linking directly to each batch detail page."],
                ["Reminders",
                 "Reminders dated today from <b>reminders.csv</b> in the MUSHROOM_OPS_DIR "
                 "folder (a plain file with a header row <b>date,text</b>, date as YYYY-MM-DD). "
                 "They are sent to the briefing, listed at the top of the briefing page and "
                 "shown on the Dashboard on their day. No folder or no file means no reminders."],
                ["Pattern Observations",
                 "Cross-batch patterns Claude noticed that do not rise to the level of an alert. "
                 "Examples: colonization times trending slower than your historical average, "
                 "flush yields declining faster than normal across multiple batches. "
                 "Cleared flags also appear here: if your discussion notes indicate an issue was resolved, "
                 "the agent moves it to Pattern Observations as a historical note rather than carrying it "
                 "forward in Attention Required."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(8),
        callout(
            "The agent uses the species' <b>full acceptable range</b> — not just the midpoint target — "
            "as its acceptable window when evaluating environmental readings. "
            "If a reading is within the species range, the agent will not recommend adjusting "
            "temperature or humidity even if the reading differs from the batch target. "
            "For example: Blue Oyster's acceptable range is 55–70°F. "
            "A chamber running at 66.7°F is well within that range, so the agent treats it as normal "
            "and will not flag it or recommend nudging toward the 62.5°F midpoint target. "
            "Only readings outside the full species range trigger environmental guidance.",
            label="Range vs. target:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(8),
        callout(
            "The agent compares your batches against your own historical averages once you have "
            "5 or more completed batches for a given species. Before that threshold, it falls back "
            "to the built-in species timelines. The more data you accumulate, the more "
            "personalized the analysis becomes.",
            label="How it learns:"
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 13. CULTURE TRACKING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("17. Culture Tracking"),
        rule(),
        p("The Culture section tracks the full upstream chain from tissue collection through "
          "liquid culture and into grain jars. "
          "Three entities make up this chain, each accessible from the <b>Supply</b> dropdown:"),
        sp(4),
        data_table(
            ["Entity", "Nav Item", "What It Records"],
            [
                ["LC Lots",    "Supply → LC Lots",
                 "Purchased liquid culture syringes from a vendor. "
                 "One record per order. Identified by vendor and lot number."],
                ["Agar Plates", "Supply → Agar",
                 "Tissue culture plates cloned from a fruiting block. "
                 "Links back to the source batch and flush number."],
                ["LC Jars",     "Supply → LC Jars",
                 "Each liquid culture preparation jar — from a purchased syringe, "
                 "an agar plate transfer, or a direct tissue clone from a fruiting block. "
                 "Links forward to the grain jars inoculated from it."],
            ],
            col_widths=[2.5*cm, 3.5*cm, 10.2*cm],
        ),
        sp(6),
        p("The full traceability chain runs: "
          "<b>LC Lot</b> (purchase) <b>→ LC Jar</b> (prep) <b>→ Grain Jars</b> <b>→ "
          "Substrate Batch</b> <b>→ Fruiting Block</b> <b>→ Flushes</b>. "
          "For own-culture production there are two upstream paths: "
          "<b>Fruiting Block → Agar Plate → LC Jar → Grain Jars</b> (tissue via agar), "
          "or <b>Fruiting Block → LC Jar → Grain Jars</b> (direct tissue clone, "
          "skipping the agar plate step) — both form a closed loop from your best-performing blocks."),
        sp(8),
        h2("17.1  LC Syringe Lots"),
        p("Navigate to <b>Supply &rarr; Culture</b> in the top navigation bar to view and manage your "
          "LC syringe lot records. Each record represents one order from a vendor — a "
          "distinct lot of liquid culture for a specific species."),
        sp(6),
        callout(
            "Start logging lots before you inoculate your first grain jars. "
            "Retrofitting lot numbers onto grain jar records after the fact is lossy — "
            "lot-level traceability only works if the lot is recorded at order time.",
            label="Timing:", color=AMBER_BG, border=AMBER_BORDER
        ),
        sp(8),
        h3("Fields"),
        sp(4),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Vendor",      "Yes",
                 "Supplier name. Used to group lots for cross-vendor comparisons."],
                ["Species",     "Yes",
                 "Mushroom species. Selects from the same species list as batches."],
                ["Order Date",  "No",
                 "Date the order was placed or received. Used for lot age tracking."],
                ["Lot Number",  "No",
                 "The vendor's internal lot or batch identifier. This is the critical "
                 "traceability field — record it exactly as printed on the packaging."],
                ["Media Type",  "No",
                 "The liquid culture growth medium (e.g. Potato Dextrose Broth, "
                 "Malt Extract Broth, Coconut Water). Affects colonization vigor."],
                ["Notes",       "No",
                 "Free text for observations, supplier links, or colonization results."],
            ],
            col_widths=[3.2*cm, 2.2*cm, 10.8*cm],
        ),
        sp(10),
        h3("Why Lot Numbers Matter"),
        p("Lot number is the unit of traceability. A vendor may ship multiple lots "
          "of different quality in the same month. If colonization fails across several "
          "grain jars, the lot number tells you whether all failures share a common "
          "source — a question you cannot answer if you only recorded the vendor name."),
        sp(4),
        callout(
            "When a lot produces poor colonization, search all grain jar records linked "
            "to that lot ID to calculate the contamination rate. A single bad lot is a "
            "vendor quality issue; a pattern across lots is a workflow issue on your end.",
            label="Diagnostic:"
        ),
        sp(14),
        h2("17.2  Agar Plate Records"),
        p("Navigate to <b>Supply → Agar</b> to view and log agar plate records. "
          "An agar plate is a tissue culture taken from a fruiting block — "
          "the first step in producing your own liquid culture. "
          "Log a plate when you cut tissue and transfer it to a petri dish."),
        sp(6),
        h3("Source Block Selection"),
        p("The add form shows a dropdown of all batches with yield data. "
          "Each option includes the batch label, species, and BE% so you can see "
          "at a glance which block you are cloning. "
          "Choose your highest-performing blocks — the genetic material you capture "
          "from a 120% BE% flush is worth isolating; a 60% BE% block is not."),
        sp(6),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Source Batch",            "No",
                 "The fruiting block you cut tissue from. BE% is shown in the dropdown "
                 "to guide cloning decisions. Leave blank for lab isolates or transfers from "
                 "external culture libraries."],
                ["Flush # (source)",        "No",
                 "Which flush the tissue came from. Tissue from flush 1 may produce "
                 "different vigor than tissue from flush 4 — capturing this lets you "
                 "correlate flush number against downstream LC and grain jar performance."],
                ["Tissue Collection Date",  "No",
                 "When you cut the tissue and inoculated the plate. Use this as the primary "
                 "identifier when referencing this plate in downstream records."],
                ["Media Type",              "No",
                 "Growth medium: MEA (Malt Extract Agar), PDA (Potato Dextrose Agar), "
                 "MYPA, or Oat Bran Agar. Different media favor different metabolite profiles."],
                ["Transfer Date",           "No",
                 "When you transferred the colonized plate to liquid culture or a secondary plate."],
                ["Outcome",                 "No",
                 "clean / contaminated / slow / no growth. "
                 "A contaminated plate is discarded; a slow plate may still be usable if the "
                 "contamination was caught early."],
            ],
            col_widths=[3.5*cm, 2*cm, 10.7*cm],
        ),
        sp(8),
        callout(
            "The Agar list page shows four summary stats at the top: total plates, "
            "clean, contaminated, and success rate. "
            "A low success rate with many contaminated outcomes points to sterilization, "
            "transfer technique, or media preparation as the weak link.",
            label="Analytics:"
        ),
        sp(14),
        h2("17.3  LC Jars"),
        p("Navigate to <b>Supply → LC Jars</b> to view and log liquid culture jar records. "
          "An LC jar is one jar (or flask) of liquid culture medium that has been inoculated "
          "and colonized. It is the intermediate step between the culture source and "
          "the grain jars you inoculate from it."),
        sp(6),
        h3("Source Type"),
        p("The add form has three source options — select the one that matches "
          "how the jar was started:"),
        sp(4),
        *bullet([
            "<b>Purchased syringe (LC lot)</b> — jar inoculated from a vendor syringe. "
            "Select the LC lot to link vendor-level traceability to this specific jar.",
            "<b>Own-culture (agar plate)</b> — jar inoculated from a colonized agar plate. "
            "Select the source plate; the plate already records which block and flush "
            "the tissue came from.",
            "<b>Tissue clone (fruiting block)</b> — mushroom tissue placed directly into "
            "the jar, skipping the agar plate step. "
            "Select the source block and the flush the tissue was cut from. "
            "The block dropdown shows BE% to help identify the best genetics to clone.",
        ]),
        sp(4),
        p("Only the fields for the selected source type are submitted — "
          "hidden selects are disabled so stale values are never written."),
        sp(6),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Source Type",           "Yes",
                 "purchased_syringe, agar_plate, or tissue_clone. "
                 "Determines which source selector is shown."],
                ["Source",                "No",
                 "LC lot, agar plate, or fruiting block — whichever matches the source type. "
                 "Can be left blank if not recorded."],
                ["Flush # (tissue from)", "No",
                 "Tissue clone only. Which flush the tissue was cut from. "
                 "Tissue from flush 1 may behave differently from flush 3 — "
                 "capturing this allows downstream correlation once data accumulates."],
                ["Species",               "No",
                 "Species of the culture."],
                ["Media Type",            "No",
                 "Liquid medium: PDB (Potato Dextrose Broth), MEB (Malt Extract Broth), "
                 "Coconut Water, Honey Water. Affects colonization speed and vigor on grain."],
                ["Prepared Date",         "No",
                 "When the jar was inoculated. Defaults to today."],
                ["Colonization Date",     "No",
                 "When the mycelium fully colonized the jar and it was ready to use."],
                ["Outcome",               "No",
                 "clean / contaminated / slow / no growth. "
                 "A contaminated jar is discarded; log it here to track failure rates "
                 "by source type over time."],
            ],
            col_widths=[3.8*cm, 2*cm, 10.4*cm],
        ),
        sp(8),
        h3("Linking LC Jars to Grain Jars"),
        p("When logging a grain jar (Supply → Grain Jars), the form includes an "
          "<b>LC Jar</b> selector alongside the existing LC Lot selector. "
          "Set one or the other — not both. "
          "If you inoculated grain directly from a vendor syringe (no jar step), use LC Lot. "
          "If you inoculated from a prepared LC jar of any source type, use LC Jar. "
          "This link is the forward connection that enables end-to-end traceability."),
        sp(6),
        callout(
            "The first LC Jar with <b>source_type = agar_plate</b> or "
            "<b>source_type = tissue_clone</b> marks the transition from purchased to "
            "own-culture production. "
            "Once you have both types, the yield comparison is a direct segmentation: "
            "BE% for grain jars linked via lc_lot_id (purchased) vs. "
            "grain jars linked via lc_jar_id (own-culture — agar plate or tissue clone).",
            label="Transition Moment:"
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 14. SUBSTRATE BATCHES
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("18. Substrate Batches"),
        rule(),
        p("A substrate batch is one preparation run — a specific mix of ingredients "
          "sterilized together at the same time. Multiple fruiting blocks inoculated "
          "from the same substrate run share a substrate batch record. "
          "Navigate to <b>Supply &rarr; Substrate</b> in the top navigation bar to log and manage runs."),
        sp(6),
        callout(
            "The most important contamination diagnostic this enables: "
            "<b>did all the contaminated blocks this week come from the same substrate batch?</b> "
            "If yes, the cause is in the substrate prep — sterilization, field capacity, or cooldown. "
            "If no, the cause is environmental or spawn-related. "
            "This query is impossible without substrate batch as a first-class entity.",
            label="Why it matters:"
        ),
        sp(10),
        h2("18.1  Logging a Substrate Run"),
        p("Click <b>+ New Substrate Batch</b> on the Substrate page. "
          "Fill in the preparation details for the entire run — not for individual blocks. "
          "All blocks inoculated from this run will link back to this record."),
        sp(6),
        data_table(
            ["Field", "Notes"],
            [
                ["Date Prepared",
                 "Date the substrate was mixed and sterilized."],
                ["Substrate Type",
                 "Free-text label for the recipe — e.g. Master's Mix, Supplemented Sawdust. "
                 "Common types are suggested in a dropdown."],
                ["Dry Weight (g)",
                 "Total dry substrate weight for the entire run before hydration. "
                 "Required for BE% calculation on all blocks linked to this run."],
                ["Field Capacity %",
                 "Target moisture percentage. Aim for 60–65% for most hardwood substrates."],
                ["Component Percentages",
                 "Hardwood, Straw, Bran, Gypsum, Coco Coir, and Other. "
                 "A live sum checker confirms they total 100%."],
                ["Sterilization Method",
                 "Pressure cooker, autoclave, pasteurization, lime treat, cold water, or none."],
                ["Sterilization Temp (F) / Duration (min)",
                 "Actual values used — not targets. Record what happened, not what was planned."],
                ["Cooldown Duration (min)",
                 "Time from pressure cooker off to inoculation. "
                 "Insufficient cooldown is a common contamination root cause — "
                 "inoculating into still-warm substrate kills or stresses the spawn."],
                ["Notes",
                 "Qualitative observations: substrate felt drier than usual, "
                 "used older bran, bag weight after hydration, etc."],
            ],
            col_widths=[4.5*cm, 11.7*cm],
        ),
        sp(10),
        h2("18.2  Linking Blocks to a Substrate Batch"),
        p("When adding or editing a batch, the <b>Substrate Composition</b> section "
          "shows a <b>Link to Substrate Batch</b> dropdown at the top. "
          "Select the run this block came from to:"),
        sp(4),
        *bullet([
            "Auto-fill all substrate fields from the run record — dry weight, moisture, "
            "component percentages, sterilization method, temp, and duration.",
            "Link the block to the run for contamination diagnostics. "
            "The Substrate page shows how many blocks are linked to each run.",
        ]),
        sp(6),
        p("Fields remain fully editable after auto-fill. If one block in a run used "
          "a different inoculation rate or had a different actual dry weight, "
          "override the field — the substrate batch record captures the run-level defaults, "
          "the batch record captures what actually happened per block."),
        sp(6),
        callout(
            "Log the substrate batch <b>before</b> adding the blocks, not after. "
            "The selector only shows existing runs — if the run isn't logged yet, "
            "there is nothing to link to and each block gets entered redundantly.",
            label="Workflow tip:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 15. GRAIN JARS
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("19. Grain Jars"),
        rule(),
        p("Grain jars are the intermediate step between an LC lot and a substrate batch. "
          "Each jar is inoculated from a liquid culture source, colonizes the grain, "
          "and is then broken into a substrate batch to inoculate the blocks. "
          "Recording grain jars closes the full traceability chain:"),
        sp(4),
        callout(
            "<b>LC lot → grain jar → substrate batch → fruiting block → flush</b><br/>"
            "Every hop is queryable. A contamination wave on fruiting blocks can be traced "
            "back through substrate batch → grain jars → LC lot → vendor in a single join path.",
            label="Traceability chain:", color=GREEN_BG, border=GREEN_LIGHT
        ),
        sp(8),

        h2("19.1  Logging a Grain Jar"),
        p("Navigate to <b>Supply &rarr; Grain</b> in the nav bar and click <b>+ Add Jar</b>. "
          "Each jar record captures:"),
        sp(4),
        data_table(
            ["Field", "Purpose"],
            [
                ["LC Lot",
                 "Link to the LC lot (vendor, species, lot number) this jar was inoculated from. "
                 "Optional — use Spawn Source as free text if no lot record exists yet."],
                ["Spawn Source",
                 "Free-text fallback when no LC lot record is selected. "
                 "Also useful for own-culture notes, e.g. 'own culture BO-007'."],
                ["Species",
                 "Species being grown in this jar. Required."],
                ["Inoculation Date",
                 "Date the grain was inoculated. Used to calculate days-to-colonization."],
                ["Full Colonization Date",
                 "Date the jar reached full colonization. Leave blank until complete. "
                 "The list page shows elapsed days for in-progress jars."],
                ["Outcome",
                 "Clean / Contaminated / Slow / Partial. "
                 "Used to calculate clean rate per LC lot."],
                ["Used In Substrate Batch",
                 "Link to the substrate batch this jar was used to inoculate. "
                 "Closes the grain jar → substrate batch hop in the traceability chain."],
            ],
            col_widths=[5.0*cm, 11.2*cm],
        ),
        sp(8),

        h2("19.2  Colonization Outcome Codes"),
        data_table(
            ["Outcome", "Meaning"],
            [
                ["Clean",
                 "Full colonization, no visible contamination. "
                 "Jar is suitable for substrate inoculation."],
                ["Contaminated",
                 "Visible mold, bacterial wet rot, or other contamination. "
                 "Jar should be discarded. Contributes to contam rate for the LC lot."],
                ["Slow",
                 "Colonizing but significantly behind expected timeline. "
                 "May indicate weak LC viability or environmental issue."],
                ["Partial",
                 "Partially colonized — some sections clean, some not, "
                 "or grain did not fully colonize. Use with caution for inoculation."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(8),
        callout(
            "The Grain Jars list page shows <b>clean rate</b> (clean jars ÷ total jars). "
            "A drop in clean rate across jars from the same LC lot is the earliest "
            "signal of a bad vendor lot — before any fruiting block data exists.",
            label="What to watch:", color=AMBER_BG, border=AMBER_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 16. PROCESS CHECKLISTS
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("20. Process Checklists"),
        rule(),
        p("Process checklists are step-by-step SOPs you can run through inside the tracker "
          "and have an auditable, timestamped completion record stored in the database. "
          "Each checklist is linked to a specific preparation run — so you always know "
          "which batches were prepared under which conditions, and whether every critical "
          "step was followed."),
        sp(6),
        callout(
            "Checklists are especially valuable for food safety documentation. "
            "A completed checklist run proves that sterilization, cooling, and inspection steps "
            "were performed for a specific substrate batch on a specific date.",
            label="Why it matters:", color=GREEN_BG, border=GREEN_LIGHT
        ),
        sp(8),

        h2("20.1  Starting a Checklist"),
        p("There are two ways to start a checklist:"),
        sp(4),
        *bullet([
            "<b>From the Substrate Batches page</b> — click the <b>Checklist</b> button in "
            "any row. The new checklist run is automatically linked to that substrate batch "
            "and labelled with its type and preparation date.",
            "<b>From Supply &rarr; Checklists</b> — click <b>+ New Checklist</b> to start "
            "an unlinked run (useful for practice runs or when the substrate batch has not "
            "been logged yet).",
        ]),
        sp(6),
        p("After starting, you are taken directly to the checklist run page where all steps "
          "are listed in order."),
        sp(8),

        h2("20.2  Working Through Steps"),
        p("The checklist page shows each step with its title and detail description. "
          "Steps are completed individually — click <b>Mark done</b> next to any step "
          "in any order. A green circle replaces the empty ring and the step text is "
          "struck through. Click <b>Undo</b> to revert a step if you marked it in error."),
        sp(4),
        p("A progress bar at the top of the page updates after each step, showing "
          "<i>X of Y steps complete</i>. If the checklist is linked to a substrate batch, "
          "the batch details (type, dry weight, sterilization method, date) are shown "
          "below the progress bar for reference."),
        sp(6),
        data_table(
            ["Step", "What to Verify"],
            [
                ["Gather materials",
                 "Substrate ingredients, spawn bags, scale, mixing tub, pressure cooker or autoclave."],
                ["Weigh dry components",
                 "Each dry ingredient measured to recipe spec; actual weights noted."],
                ["Mix dry components",
                 "All dry ingredients combined before adding water."],
                ["Hydrate to field capacity",
                 "Water added gradually; squeeze test — a few drops, not a stream."],
                ["Fill bags / containers",
                 "Target weight per block; headspace left; bag necks wiped clean."],
                ["Seal bags",
                 "Fold-and-tape, filter patch, or polyfill collar; no gaps."],
                ["Load sterilizer",
                 "Bags arranged to allow steam penetration; not over-packed."],
                ["Sterilize",
                 "Pressure cooker: 15 psi / 250 °F for 2.5–3 hrs. "
                 "Autoclave: follow manufacturer cycle. "
                 "Steam pasteurization (straw): 160–180 °F for 1–2 hrs."],
                ["Cool to room temperature",
                 "Blocks moved to clean area; cool 4–12 hrs. Do not inoculate while warm."],
                ["Inspect bags",
                 "Check for tears, pooled water, discoloration, or off-smells. Flag suspect bags."],
                ["Confirm ready for inoculation",
                 "All blocks at room temp, sealed, visually clear; inoculation area prepared."],
            ],
            col_widths=[4.2*cm, 12.0*cm],
        ),
        sp(8),

        h2("20.3  Completing and Archiving a Run"),
        p("When all 11 steps are marked done, a green <b>All steps complete</b> banner "
          "appears. Add any final notes in the text area — sterilization anomalies, bags "
          "flagged, actual cook time — then click <b>Complete &amp; Archive</b>. "
          "The run is closed with a completion timestamp and your notes are stored permanently."),
        sp(4),
        p("Completed runs appear on the Checklists list page with a <b>complete</b> badge "
          "and a filled green progress bar. You can re-open any run to review its steps and notes "
          "but cannot toggle steps once archived."),
        sp(6),
        callout(
            "The <b>process_runs</b> and <b>process_run_steps</b> tables store the full audit trail: "
            "which run, which step, and when each step was completed. "
            "Adding new process types (inoculation SOP, chamber setup, etc.) requires only a new "
            "entry in the PROCESS_DEFINITIONS dictionary in mushroom_app.py — no schema changes needed.",
            label="Developer note:", color=PURPLE_BG, border=HexColor("#c084fc")
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 17. INTERACTIVE Q&A
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("21. Interactive Q&A"),
        rule(),
        p("The <b>Ask Claude</b> chat widget lets you query your cultivation data in plain "
          "English directly from any batch detail page. Instead of writing SQL or digging "
          "through report tables, you can ask questions like <i>\"What is the yield so far "
          "for this batch?\"</i> or <i>\"How does my contamination rate compare this month?\"</i> "
          "and get a concise, data-backed answer in seconds."),
        sp(8),

        h2("21.1  Opening the Chat Widget"),
        p("The widget is available on every <b>batch detail</b> page. Look for the green "
          "star button (&#9733;) fixed in the bottom-right corner of the screen. "
          "Click it to slide open the chat panel. The panel closes when you click the "
          "button again or press the &times; in the panel header."),
        sp(4),
        data_table(
            ["Feature", "Behaviour"],
            [
                ["Welcome message",
                 "The first time you open the panel it pre-loads three example questions "
                 "tailored to the batch you are viewing."],
                ["Send a question",
                 "Type in the text box and press Enter (or click Send). "
                 "Shift+Enter inserts a line break without sending."],
                ["Thinking indicator",
                 "A 'Thinking…' line appears while Claude queries the database. "
                 "Typical response time is 2–5 seconds."],
                ["Conversation history",
                 "Prior questions and answers stay visible in the panel for the "
                 "duration of your browser session. Claude uses up to the last 5 "
                 "exchanges as context for follow-up questions."],
                ["Availability",
                 "Visible on every page. On batch detail pages the batch ID is "
                 "included automatically as context; on all other pages (dashboard, "
                 "report, etc.) it opens with general cultivation questions."],
            ],
        ),
        sp(8),

        h2("21.2  How It Works"),
        p("Each question is sent to a small Claude AI model via the "
          "<b>POST /ask</b> endpoint. The model is given two tools:"),
        sp(4),
        *bullet([
            "<b>run_sql</b> — executes a read-only SELECT query against your local "
            "SQLite database and returns the results as tab-separated text.",
            "<b>get_schema</b> — returns the full table and column list so the model "
            "can construct accurate queries without guessing field names.",
        ]),
        sp(6),
        p("The model runs an internal reasoning loop (up to 5 tool calls per question) "
          "until it has enough data to compose a plain-English answer. "
          "Only SELECT and WITH queries are permitted — any attempt to run an "
          "INSERT, UPDATE, DELETE, or DROP is rejected before reaching the database."),
        sp(6),
        callout(
            "The chat widget requires an active ANTHROPIC_API_KEY environment variable. "
            "If the key is missing or invalid, the endpoint returns an error message "
            "inside the chat panel rather than crashing the page.",
            label="Requirement:", color=AMBER_BG, border=AMBER_BORDER,
        ),
        sp(6),
        p("<b>Example questions that work well:</b>"),
        *bullet([
            "\"What are the total flushes and yield for batch B-07?\"",
            "\"Which batch has the highest bio-efficiency this year?\"",
            "\"How many batches have been contaminated in the last 90 days?\"",
            "\"What is the average days-to-first-flush for Oyster batches?\"",
            "\"Show me the last 5 environment readings for my chamber.\"",
            "\"Which substrate recipe gives the best yield per kg dry weight?\"",
        ]),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 18. CLI REFERENCE
    # ══════════════════════════════════════════════════════════════════════
    # 21. LABOR TRACKING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("22. Labor Tracking"),
        rule(),
        p("The <b>Labor</b> page (nav bar — <b>Business</b> dropdown) is where you log time "
          "spent on the operation. Labor data feeds the $/hr column in the BE% ranking table "
          "and the Net $/hr panel in the P&L summary on the Report page."),
        sp(10),
        h2("22.1  Logging Hours"),
        p("Click <b>Business → Labor</b> in the navigation bar. "
          "Fill in the inline form at the top of the page and click <b>+ Log</b>. "
          "To edit an existing entry, click <b>Edit</b> on the row — the form pre-fills "
          "and the submit button changes to <b>Save</b>."),
        sp(6),
        data_table(
            ["Field", "Required", "Notes"],
            [
                ["Date",     "Yes", "Defaults to today."],
                ["Hours",    "Yes",
                 "Decimal hours in 0.25 increments — e.g. 0.5 for 30 minutes, 1.75 for 1h45m."],
                ["Activity", "Yes",
                 "Select from the activity type dropdown. See Section 22.2 for the full list."],
                ["Batch",    "No",
                 "Link to a specific batch, or select <b>All active batches (split evenly)</b> "
                 "to divide the hours equally across every batch currently in colonizing, "
                 "colonized, pinning, fruiting, or resting status. "
                 "The All Entries table shows the split as a single collapsed row "
                 "(<i>Xh split across N batches ▼</i>) — click it to expand and see each "
                 "batch's share. Del on a split row removes all entries in that group at once. "
                 "Leave blank for general overhead not tied to any batch."],
                ["Notes",    "No",
                 "Free text — e.g. 'inoculated 6 jars', 'processed 2 Blue Oyster blocks'."],
            ],
            col_widths=[2.5*cm, 2*cm, 11.7*cm],
        ),
        sp(10),
        h2("22.2  Activity Types"),
        data_table(
            ["Activity",     "When to use it"],
            [
                ["Harvesting",   "Time spent picking, trimming, and processing a flush."],
                ["Inoculation",  "Time spent injecting or transferring spawn to jars or bags."],
                ["Setup",        "Substrate prep, sterilization, hydration, bagging."],
                ["Overhead",     "Cleaning, supply runs, market setup, admin tasks not tied to a specific batch."],
                ["Other",        "Anything that does not fit the above categories."],
            ],
            col_widths=[3*cm, 13.2*cm],
        ),
        sp(6),
        p("A by-activity hours breakdown appears at the bottom of the log table, "
          "so you can see at a glance how your time is distributed across the operation."),
        sp(10),
        h2("22.3  Species Prices (Fair Market Value)"),
        p("The <b>Species Prices</b> page is accessed via the <b>FMV Prices</b> button "
          "in the top-right corner of the Species list page (<b>Species</b> tab in the nav bar). "
          "It holds your estimated fair market value per pound for each species. "
          "These prices are used to compute revenue for unsold yield in the $/hr and "
          "P&L calculations — they are not sale prices and do not affect the Sales module."),
        sp(6),
        p("22 species are pre-loaded with reasonable defaults based on typical retail "
          "prices for specialty mushrooms (Blue / Pearl Oyster $14/lb, "
          "Lion's Mane $22/lb, Shiitake $18/lb, Cordyceps $40/lb, etc.). "
          "Update the prices periodically to match your local market. "
          "When a batch has actual sales logged, the real sale revenue is used for sold "
          "grams — FMV only fills in the unsold portion."),
        sp(6),
        callout(
            "FMV prices are intentionally separate from the Sales module. "
            "They are a benchmarking tool — a way to estimate what your harvest is worth "
            "before you have consistent sales data — not an accounting figure. "
            "Over time, your actual $/lb from sales will replace FMV as the meaningful number.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 22. EXPENSE TRACKING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("23. Expense Tracking"),
        rule(),
        p("The <b>Expenses</b> page (nav bar — <b>Business</b> dropdown) logs money spent "
          "on the operation. Expenses feed the P&L summary card on the Report page, "
          "giving you a net profit figure and a true net $/hr after costs."),
        sp(10),
        h2("23.1  Logging an Expense"),
        p("Click <b>Business → Expenses</b>. Fill in the inline form and click <b>+ Log</b>. "
          "Edit and delete controls work identically to the Labor log."),
        sp(6),
        data_table(
            ["Field",    "Required", "Notes"],
            [
                ["Date",     "Yes", "Defaults to today."],
                ["Amount",   "Yes", "Dollar amount with cents — e.g. 24.99."],
                ["Category", "Yes", "See Section 23.2 for the full category list."],
                ["Batch",    "No",
                 "Link to one or more batches. Hold <b>Ctrl / Cmd</b> and click to select "
                 "multiple batches — the amount is divided evenly and one row is inserted "
                 "per batch. A live hint below the list shows the per-batch amount as you "
                 "select. Leave all batches unselected for overhead expenses."],
                ["Vendor",   "No",
                 "Select from the Vendor directory dropdown. If the vendor is not yet "
                 "in the list, add them first via <b>Business &rarr; Vendors</b> "
                 "(see Section 24)."],
                ["Notes",    "No",
                 "What was purchased — e.g. '5 lbs rye grain', '10-pk filter patch bags'."],
            ],
            col_widths=[2.5*cm, 2*cm, 11.7*cm],
        ),
        sp(10),
        h2("23.2  Expense Categories"),
        data_table(
            ["Category",     "Color", "What belongs here"],
            [
                ["Substrate",       "Amber",
                 "Sawdust, straw, bran, coco coir, gypsum, oyster shell — raw substrate inputs."],
                ["Spawn",           "Green",
                 "Grain spawn, liquid culture syringes, agar plates, petri dishes."],
                ["Fruiting Blocks", "Blue",
                 "Purchased ready-to-fruit blocks from a supplier (e.g. North Spore). "
                 "Use this category while sourced blocks are part of the operation — "
                 "it separates block purchase cost from your own substrate inputs."],
                ["Consumables",     "Blue",
                 "Substrate bags, filter patches, alcohol, gloves, syringes, lids, tape."],
                ["Equipment",    "Purple",
                 "Pressure cookers, flow hoods, hygrometers, scales, shelving — durable items."],
                ["Packaging",    "Tan",
                 "Clamshells, bags, stickers, labels, twist ties used for market sales."],
                ["Overhead",     "Gray",
                 "Market fees, website costs, electricity, tools, anything that does not fit "
                 "a more specific category."],
            ],
            col_widths=[2.8*cm, 2*cm, 11.4*cm],
        ),
        sp(10),
        h2("23.3  Batch vs. Operation Overhead"),
        p("Expenses linked to a batch appear in the batch row in the table with a link to "
          "the Batch Detail page. Unlinked expenses show <b>overhead</b> in the Batch column. "
          "Both types are included in the P&L summary totals on the Report page."),
        sp(6),
        p("Linking an expense to a batch does not affect the P&L totals — all expenses are "
          "summed together regardless of batch assignment. The batch link is informational: "
          "it tells you which batch a cost belongs to, but the system does not yet compute "
          "per-batch gross margin. That is a future analysis you can do manually once you "
          "have enough data."),
        sp(6),
        callout(
            "A practical rule: link a cost to a batch only when that expense was exclusively "
            "for that batch (e.g. one syringe used to inoculate one set of jars). "
            "Log bulk purchases — a 20-lb bag of rye grain that will last several batches — "
            "as overhead and note the quantity in the Notes field.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 23. VENDOR DIRECTORY
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("24. Vendor Directory"),
        rule(),
        p("The <b>Vendors</b> page (nav bar — <b>Business</b> dropdown) is a supplier "
          "directory that backs the vendor fields on expenses, batches, and LC lots. "
          "Instead of typing a supplier name repeatedly in free text, you add them once "
          "here and select them by name everywhere else — ensuring consistent naming and "
          "giving you a single place to keep contact details."),
        sp(10),
        h2("24.1  Adding a Vendor"),
        p("Click <b>+ Add Vendor</b> at the top-right of the Vendors page. "
          "Fill in the form and click <b>Add Vendor</b>. "
          "All fields except Name are optional — add as much or as little as you know."),
        sp(6),
        data_table(
            ["Field",      "Notes"],
            [
                ["Name",       "Required. The name that appears in all vendor dropdowns across the app."],
                ["Categories", "Multi-select tags — see Section 24.2. Check all types that apply."],
                ["Website",    "Displayed as a clickable link in the vendor list."],
                ["Phone",      "Supplier contact number."],
                ["Email",      "Order or support email."],
                ["Notes",      "Lead time, minimum order, quality observations, preferred contact method, "
                               "or anything else worth remembering about this supplier."],
            ],
            col_widths=[2.5*cm, 13.7*cm],
        ),
        sp(10),
        h2("24.2  Category Tags"),
        p("Each vendor can be tagged with one or more supply categories. "
          "Tags appear as color-coded pills in the vendor list and help you "
          "identify at a glance what a vendor supplies:"),
        sp(6),
        data_table(
            ["Tag",            "Color",   "What it means"],
            [
                ["Spawn",          "Green",   "Grain spawn, sawdust spawn, plug spawn."],
                ["Substrate",      "Amber",   "Hardwood sawdust, straw, bran, coco coir, gypsum."],
                ["Blocks",         "Blue",    "Ready-to-fruit sourced blocks (e.g. North Spore blocks)."],
                ["Equipment",      "Purple",  "Pressure cookers, flow hoods, hygrometers, shelving."],
                ["Consumables",    "Blue",    "Bags, filter patches, alcohol, gloves, syringes."],
                ["Packaging",      "Tan",     "Clamshells, stickers, labels for market sales."],
                ["Other",          "Gray",    "Anything that does not fit the above."],
            ],
            col_widths=[2.8*cm, 2*cm, 11.4*cm],
        ),
        sp(6),
        p("A vendor can hold multiple tags — for example, North Spore would typically "
          "be tagged <b>Spawn + Blocks + Substrate</b>. "
          "Tags are informational only and do not restrict where a vendor can be selected."),
        sp(10),
        h2("24.3  Vendor Linkages"),
        p("Once a vendor is in the directory, select them from a dropdown on:"),
        sp(6),
        data_table(
            ["Where",          "Field",          "Purpose"],
            [
                ["Expenses page",  "Vendor",
                 "Links the cost to a known supplier. The vendor name displays in the "
                 "expense table and the usage count on the Vendors page increments."],
                ["Batch form",     "Spawn Vendor",
                 "Records which supplier the spawn came from. A free-text Spawn Source "
                 "field is still available alongside the dropdown for suppliers not yet "
                 "in the directory."],
                ["LC Lot form",    "Vendor (from list)",
                 "Links the LC syringe lot to a directory vendor. The required free-text "
                 "Vendor field remains for the lot record itself; the dropdown adds a "
                 "structured reference."],
            ],
            col_widths=[3*cm, 3.2*cm, 9.9*cm],
        ),
        sp(6),
        p("The Vendors list shows a <b>Used In</b> column with counts of how many "
          "expense entries, batches, and LC lots reference each vendor. "
          "This makes it easy to see spend concentration at a glance."),
        sp(6),
        callout(
            "Deleting a vendor nulls out the vendor link on all referencing records — "
            "it does not delete the records themselves. "
            "The free-text vendor fields (spawn source, LC lot vendor) are unaffected.",
            label="Note:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # ══════════════════════════════════════════════════════════════════════
    # 24. SPECIES DATABASE
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("25. Species Database"),
        rule(),
        p("The <b>Species</b> page (nav bar — leaf icon, between Batches and Chambers) is a "
          "reference library of mushroom species and strains. It is pre-seeded with 205 entries "
          "from The Mycelium Emporium catalog and is designed to grow over time as you add "
          "growing conditions, personal notes, and observations from your own cultivation."),
        sp(10),
        h2("25.1  Species List"),
        p("Click <b>Species</b> in the navigation bar to open the list. "
          "The list is searchable and filterable:"),
        sp(6),
        *bullet([
            "<b>Search bar</b> — filters by common name, scientific name, or strain/variant",
            "<b>A–Z letter pills</b> — click any letter to filter to species beginning with that letter",
            "Both filters can be combined (e.g. search 'oyster' while letter 'B' is active)",
            "Click <b>Clear</b> to reset all filters",
        ]),
        sp(6),
        p("The list table shows common name, scientific name, strain or variant, difficulty badge "
          "(Beginner / Intermediate / Advanced), fruiting temperature range (°F), "
          "colonization temperature range (°F), humidity range (%), "
          "CO2 range (ppm), and a truncated notes preview. "
          "Click <b>View</b> on any row to open the detail page."),
        sp(10),
        h2("25.2  Species Detail Page"),
        p("The detail page for each species has three sections:"),
        sp(6),
        data_table(
            ["Section", "What it shows", "Editable?"],
            [
                ["Growing Conditions",
                 "Fruiting temperature range (°F), colonization temperature range (°F), "
                 "humidity range (%RH), CO2 range (ppm), and substrate notes. "
                 "Shows an 'Add conditions' prompt when empty.",
                 "Yes — via the Edit button"],
                ["Description",
                 "Source description from The Mycelium Emporium, where available. "
                 "Covers substrate, temperature requirements, edibility, background, and grow notes "
                 "from the catalog. 167 of 205 entries are pre-populated.",
                 "Yes — editable and extensible"],
                ["Notes",
                 "Your personal grow notes — observations, results, tips, quirks. "
                 "Separate from the catalog description so source content and your own "
                 "experience stay distinct.",
                 "Yes — via the Edit button"],
            ],
            col_widths=[3.5*cm, 8*cm, 2.5*cm],
        ),
        sp(6),
        callout(
            "The detail page also shows a link back to the original Mycelium Emporium product "
            "page (via the <b>Source ↗</b> button in the header) for entries sourced from the catalog.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(10),
        h2("25.3  Description Field"),
        p("Each species entry has a <b>Description</b> field that is distinct from your personal "
          "Notes. The distinction is intentional:"),
        sp(6),
        data_table(
            ["Field",       "Purpose"],
            [
                ["Description",
                 "Catalog or reference description — substrate options, temperature ranges, "
                 "edibility, background, and context from the source. "
                 "Pre-populated from The Mycelium Emporium for 167 species. "
                 "You can edit and extend it freely."],
                ["Notes",
                 "Your personal cultivation notes — results from your own grows, "
                 "preferred substrate mixes, contamination experiences, timing observations. "
                 "Starts blank for every entry."],
            ],
            col_widths=[3*cm, 13.2*cm],
        ),
        sp(6),
        p("Both fields are editable from the species edit form. "
          "When a Description is present, it appears as a card on the detail page "
          "attributed to its source. "
          "When it is absent, the card is hidden — the page stays clean for species "
          "you have not researched yet."),
        sp(10),
        h2("25.4  Adding Custom Species"),
        p("Click <b>+ Add Species</b> at the top-right of the Species list. "
          "Fill in the identity fields (name is required; scientific name, strain, and difficulty "
          "are optional), any known growing conditions, an optional description, and personal notes. "
          "Click <b>Add Species</b> to save."),
        sp(6),
        p("You can also delete any entry — including catalog-seeded entries — from the "
          "species detail page. Deletions are permanent."),
        sp(10),
        h3("Pre-populated Growing Conditions"),
        p("153 of 205 entries ship with temp, humidity, and CO2 ranges already filled in. "
          "The remaining 52 are morels, chanterelles, and other mycorrhizal or parasitic species "
          "that cannot be cultivated on substrate indoors — no published fruiting parameters exist "
          "for them. Run the included bulk-population script to populate a fresh database:"),
        sp(4),
        code_block(["python populate_species_conditions.py"]),
        sp(4),
        p("The script runs five passes in sequence and prints a per-step summary:"),
        sp(4),
        *bullet([
            "<b>Step 1 — Agent config</b> — fruiting temp, colonization temp, humidity, and CO2 "
            "for the ~22 core species (Blue Oyster, Shiitake, Lion's Mane, etc.) from the same "
            "timelines used by the AI briefing agent.",
            "<b>Step 2 — Regex extraction</b> — both colonization and fruiting temp (and humidity "
            "where present) parsed from structured description lines such as "
            "<i>Colonization/Fruiting Temperatures: 70-80F/55-70F, Humidity: 85-95%</i>. "
            "82 of 205 entries have colonization temp data.",
            "<b>Step 3 — Claude Haiku extraction</b> — remaining descriptions sent in batches "
            "of 20 to Claude; only values explicitly stated in the text are written.",
            "<b>Step 4 — Researched seeds</b> — 39 species seeded by scientific name from "
            "cultivation literature (Snow Fungus, White Elm, Tiger Milk, White Button, "
            "Chicken of the Woods, Wood Blewit, Honey Mushroom, Chaga, and more), "
            "plus genus-level humidity and CO2 defaults for known cultivatable families "
            "(Pleurotus, Hericium, Ganoderma, Agaricus, etc.).",
            "<b>Step 5 — CO2 fill</b> — Shiitake catalog strains (400–1000 ppm), name-miss "
            "fixes for Dancing Hens (Maitake) and Scarlet Caterpillarclub (Cordyceps militaris), "
            "Tiger Milk high-tolerance override (400–5000 ppm), then 400–800 ppm blanket "
            "fallback for all remaining cultivatable entries.",
        ]),
        sp(4),
        p("All updates use COALESCE so existing values are never overwritten. "
          "Pass <b>--sandbox</b> to run against the sandbox database."),
        sp(6),
        callout(
            "The species database now feeds new blocks. Quick entry's species picker lists "
            "every species here under <b>All species</b> (Section 7.3), and when a species is "
            "not in the built-in list, its fruiting targets and colonizing temperature come "
            "from the growing conditions stored here (see How Targets Are Chosen in Section 6.1). "
            "A row counts for fruiting targets only if it has all four fruiting values "
            "(temperature and humidity, low and high).",
            label="Linked to new blocks:", color=BLUE_BG, border=BLUE_BORDER
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # ══════════════════════════════════════════════════════════════════════
    # 25. SLANT / AGAR CULTURE LIBRARY
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("26. Slant / Agar Culture Library"),
        rule(),
        p("The <b>Slants</b> page (Supply menu → Slants) is a dedicated library for tracking "
          "agar slants and other long-term culture storage vessels. "
          "It records what you have, how many tubes are left, where they are stored, "
          "and the full genetic lineage from the original culture source all the way through "
          "successive transfers — so you always know where a culture came from and what was made from it."),
        sp(10),
        h2("26.1  What a Slant Record Tracks"),
        sp(6),
        data_table(
            ["Field", "Purpose"],
            [
                ["Label",            "Short unique ID you assign — e.g. BOM-S1, BOP-G3. "
                                     "Appears everywhere the slant is referenced."],
                ["Species / Strain", "Species name and optional strain or clone identifier."],
                ["Generation",       "Transfer count from the original culture. "
                                     "G1 = original isolate, G2 = first transfer, etc. "
                                     "Auto-incremented when you link a parent slant."],
                ["Made date",        "When the slant was prepared."],
                ["Tube count",       "How many tubes were made in this batch."],
                ["Tubes remaining",  "Live count decremented each time you log a tube use. "
                                     "Color-coded: green → amber (≤ 2 left) → muted (depleted)."],
                ["Storage location", "Where the tubes are physically stored — e.g. Fridge shelf B, Box 2."],
                ["Viability date",   "Estimated expiry. Turns amber in the month of expiry, red when past."],
                ["Status",           "Active / Depleted / Contaminated / Retired. "
                                     "Automatically flips to Depleted when tubes remaining hits zero."],
                ["Source / Lineage", "Source type (LC lot, slant, fruiting body, purchased, other), "
                                     "FK link to a parent slant or LC lot, free-text source notes."],
                ["Notes",            "Viability observations, contamination checks, colony morphology."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(10),
        h2("26.2  Slant List"),
        p("The list shows all slant batches with a filterable search bar and a status dropdown. "
          "Key columns at a glance:"),
        sp(6),
        *bullet([
            "<b>Tubes</b> — remaining / total, color-coded so low-stock slants stand out immediately",
            "<b>Generation</b> — how many transfers deep this culture is",
            "<b>Viability</b> — red when past the estimated date, amber in the expiry month",
            "<b>Status</b> — filter to Active only to see what's still usable",
        ]),
        sp(10),
        h2("26.3  Adding a Slant"),
        p("Click <b>+ Add Slant</b>. The form has three sections:"),
        sp(6),
        data_table(
            ["Section", "Key fields"],
            [
                ["Identity",
                 "Label (required, must be unique enough to find it later), species, strain, status."],
                ["Inventory",
                 "Date made, tube count (sets tubes remaining on creation), generation number, "
                 "storage location, viability date. "
                 "Generation is auto-set to parent generation + 1 if you select a parent slant."],
                ["Source / Lineage",
                 "Source type, parent slant dropdown (filters to active slants), "
                 "source LC lot dropdown, free-text source notes. "
                 "Linking a parent slant here is what builds the lineage chain on the detail page."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(6),
        callout(
            "You do not need to fill in the Source section to create a slant — "
            "it is optional for purchased or original cultures. "
            "Fill it in whenever you want forward and backward traceability.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(10),
        h2("26.4  Detail Page & Lineage"),
        p("The detail page for each slant has four areas:"),
        sp(6),
        *bullet([
            "<b>Summary tiles</b> — tubes remaining (large, color-coded), generation, made date, and storage location "
            "visible at a glance without scrolling",
            "<b>Provenance card</b> — shows source type, linked parent slant, linked LC lot, "
            "and a breadcrumb ancestor chain (grandparent → parent → this slant) "
            "derived by walking the parent FK chain automatically",
            "<b>Derived cultures card</b> — shows all child slants (slants whose parent is this one) "
            "and all LC lots that were created from this slant via tube use events",
            "<b>Use history table</b> — every tube use event logged, with date, type, tubes used, and "
            "any linked destination",
        ]),
        sp(6),
        callout(
            "The lineage chain is built from FK links — it only appears when you have "
            "explicitly linked parent slants at creation or edit time. "
            "The more consistently you link sources, the more useful the lineage view becomes "
            "as your culture library grows.",
            label="Note:", color=AMBER_BG, border=AMBER_BORDER
        ),
        sp(10),
        h2("26.5  Logging Tube Use"),
        p("When a slant is Active and has tubes remaining, the detail page shows a "
          "<b>Log Tube Use</b> form. Fill in:"),
        sp(6),
        data_table(
            ["Field", "What to enter"],
            [
                ["Date",               "Date the tube was used (defaults to today)."],
                ["Tubes Used",         "How many tubes were consumed — capped at tubes remaining."],
                ["Used For",           "New slant transfer / New LC lot / Batch inoculation / "
                                       "Discarded / Other. Drives the forward lineage links."],
                ["Link to New Slant",  "Optional — select the child slant you created from this tube. "
                                       "This makes the new slant appear in Derived Cultures."],
                ["Link to LC Lot",     "Optional — select the LC lot you inoculated from this tube. "
                                       "This makes the LC lot appear in Derived Cultures."],
                ["Notes",              "Any notes about this specific use."],
            ],
            col_widths=[3.5*cm, 12.7*cm],
        ),
        sp(6),
        p("After saving, tubes remaining is decremented automatically. "
          "When it reaches zero, status flips to <b>Depleted</b> and the Log Tube Use form disappears. "
          "You can manually adjust tubes remaining or status at any time via Edit."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("27. Command-Line Interface (CLI)"),
        rule(),
        p("The CLI (<b>mushroom_tracker.py</b>) provides the same core functions as the web app "
          "from a terminal. It is useful for quick data entry when you do not want to open "
          "a browser, or for scripting."),
        sp(8),
        data_table(
            ["Command", "What It Does"],
            [
                ["python mushroom_tracker.py setup",
                 "Create a chamber or view existing one"],
                ["python mushroom_tracker.py status",
                 "Show the full dashboard: stats, batches, recent flushes"],
                ["python mushroom_tracker.py batch add",
                 "Add a new batch (interactive prompts)"],
                ["python mushroom_tracker.py batch list",
                 "List all batches with BE% and status"],
                ["python mushroom_tracker.py batch update <id>",
                 "Update a batch's lifecycle status"],
                ["python mushroom_tracker.py flush log <id>",
                 "Log a flush harvest for batch ID"],
                ["python mushroom_tracker.py flush list",
                 "List all flushes across all batches"],
                ["python mushroom_tracker.py env log",
                 "Log a new environment reading (interactive)"],
                ["python mushroom_tracker.py env history",
                 "View the last 20 environment readings"],
                ["python mushroom_tracker.py report",
                 "Print a performance summary with BE% ranking"],
            ],
            col_widths=[7.8*cm, 8.4*cm],
        ),
        sp(10),
        h3("Legacy Commands"),
        p("The old <b>block</b> and <b>harvest</b> commands still work as aliases "
          "for backwards compatibility:"),
        sp(4),
        data_table(
            ["Old Command", "Equivalent New Command"],
            [
                ["python mushroom_tracker.py block add",        "batch add"],
                ["python mushroom_tracker.py block list",       "batch list"],
                ["python mushroom_tracker.py block update <id>","batch update <id>"],
                ["python mushroom_tracker.py harvest log <id>", "flush log <id>"],
                ["python mushroom_tracker.py harvest list",     "flush list"],
            ],
            col_widths=[7.8*cm, 8.4*cm],
        ),
    ]

    story += [
        sp(10),
        h3("Example Morning Session"),
        code_block([
            "# Check what everything looks like",
            "python mushroom_tracker.py status",
            "",
            "# Log your morning environment reading",
            "python mushroom_tracker.py env log",
            "  Phase (fruiting/colonization/ambient): fruiting",
            "  Temperature F: 71.8",
            "  Humidity % RH: 89",
            "  CO2 ppm (Enter to skip): ",
            "  FAE fan cycles today: 4",
            "  Notes: misted twice this morning",
            "",
            "# After harvest: log a flush",
            "python mushroom_tracker.py flush log 1",
            "  Flush number [2]: ",
            "  Harvest date [2026-05-06]: ",
            "  Fresh weight grams: 210",
            "  Quality rating 1-5 (Enter to skip): 4",
            "  Notes: dense clusters, good caps",
        ]),
        sp(10),
        h3("Maintenance Tool: Reviewed Change Sets"),
        p("<b>tools/apply_changeset.py</b> applies a reviewed YAML change set to the database, "
          "for corrections that the web pages cannot make. It only does structured row "
          "operations (<b>insert</b>, <b>update</b>, <b>delete</b>, <b>upsert</b>; no raw SQL), "
          "checks that every table and column exists, refuses to run if the database, the code "
          "and the change set disagree on the schema version (currently 5), backs the "
          "database up with SQLite's backup API before writing, applies all operations in one "
          "transaction, and rolls everything back if any operation touches a different number "
          "of rows than its <b>expect_rows</b>. Each run adds a line to <b>changeset.log</b> "
          "in the backup folder. Every change set needs an <b>id</b>, <b>approval</b>, "
          "<b>author</b>, <b>created</b> date, <b>description</b> and a list of <b>ops</b>; "
          "see <b>tools/changeset.example.yaml</b> for the format. Requires the "
          "<b>pyyaml</b> package."),
        sp(4),
        code_block([
            "# Check first: validates and counts rows, writes nothing",
            "python tools/apply_changeset.py my-change.yaml --dry-run",
            "",
            "# Real run (the backup folder defaults to backups/ under MUSHROOM_OPS_DIR)",
            "python tools/apply_changeset.py my-change.yaml",
            "",
            "# Against the sandbox, with an explicit backup folder",
            "python tools/apply_changeset.py my-change.yaml --db mushroom_data_sandbox.db --backup-dir <folder>",
        ]),
        sp(4),
        p("A real run refuses to start unless <b>--backup-dir</b> is given or "
          "<b>MUSHROOM_OPS_DIR</b> is set. Stop the app first if the change set touches "
          "rows the app may be writing."),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 19. GROWING REFERENCE
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("28. Growing Reference"),
        rule(),
        h2("Optimal Fruiting Conditions by Species"),
        sp(4),
        callout(
            "When you create a new batch, set its <b>Target Temp</b> and <b>Target Humidity</b> "
            "fields to the values in this table for your species. "
            "These batch-level targets drive the dashed reference lines on the Environment History chart, "
            "so the chart always reflects what your current species actually needs.",
            label="Tip:", color=BLUE_BG, border=BLUE_BORDER
        ),
        sp(8),
        data_table(
            ["Species",        "Temp (F)", "Humidity", "FAE",     "Typical BE%",  "Notes"],
            [
                ["Blue Oyster",    "55-70",   "85-95%",  "High",    "75-150%",
                 "Best cold-weather oyster. Thrives in basement temps."],
                ["Pearl Oyster",   "65-75",   "85-95%",  "High",    "70-140%",
                 "Most forgiving oyster. Good starting species."],
                ["White Oyster",   "65-75",   "85-95%",  "High",    "70-140%",
                 "White strain of P. ostreatus. Nearly identical parameters to Pearl Oyster."],
                ["Snow Oyster",    "65-75",   "85-95%",  "High",    "70-140%",
                 "Trade name for white/cream P. ostreatus strains. Same parameters as White Oyster."],
                ["Pink Oyster",    "75-85",   "85-95%",  "High",    "60-120%",
                 "Tropical species. Needs warmth. Very fast colonizer."],
                ["Black Oyster",   "50-65",   "85-95%",  "High",    "70-130%",
                 "Dark strain, cold-fruiting like Blue Oyster. Slightly warmer range."],
                ["Elm Oyster",     "60-72",   "85-95%",  "High",    "40-80%",
                 "Slower colonizer than other oysters. Prefers slightly cooler fruiting temps."],
                ["Golden Oyster",  "65-75",   "85-95%",  "High",    "50-100%",
                 "Bright yellow caps. Fast colonizer. Releases spores heavily — harvest early."],
                ["King Oyster",    "55-65",   "85-95%",  "Low-Med", "70-90%",
                 "Thick stems are the main product. Low FAE produces longer, meatier stems."],
                ["Lions Mane",     "65-75",   "85-95%",  "Low-Med", "40-100%",
                 "More CO2-tolerant than oysters — acceptable range 400-1500 ppm. "
                 "Elevated CO2 (1000-1500 ppm) promotes longer teeth; above ~1500 ppm "
                 "can cause browning or stunted growth."],
                ["Shiitake",       "55-75",   "80-90%",  "Medium",  "40-100%",
                 "Needs cold shocking (50F for 12-24h) to initiate."],
                ["Chestnut",       "55-65",   "85-95%",  "Medium",  "50-100%",
                 "Compact clusters. Cooler temps preferred."],
                ["Nameko",         "55-65",   "85-95%",  "Medium",  "40-80%",
                 "Glutinous cap surface. Fruiting similar to Shiitake. Cold-loving."],
                ["Pioppino",       "55-65",   "85-95%",  "Medium",  "30-70%",
                 "Slow colonizer. Dense clusters. Cooler fruiting preferred."],
                ["Maitake",        "55-65",   "85-95%",  "Medium",  "30-70%",
                 "Hen of the Woods. Long colonization. Best on oak supplemented blocks."],
                ["Bunashimeji",    "55-65",   "85-95%",  "Medium",  "30-60%",
                 "Beech mushroom. Very slow colonizer (45-90 days). Popular commercially."],
                ["Enoki",          "45-55",   "85-95%",  "Low",     "30-70%",
                 "Requires a cold chamber (45-55F) to fruit. Colonizes at room temp (65-75F)."],
                ["Golden Enoki",   "50-65",   "85-95%",  "Low",     "30-70%",
                 "Wild form with golden-brown caps. Fruits slightly warmer than white enoki. Same low-FAE, high-CO2 profile."],
                ["Reishi",         "75-85",   "85-95%",  "Low",     "10-40%",
                 "Low BE is expected. Value is in quality, not bulk."],
                ["Cordyceps",      "65-75",   "80-90%",  "Med",     "10-30%",
                 "Grows stroma (antlers), not caps. Substrate is typically brown rice or grain."],
                ["Turkey Tail",    "60-80",   "70-90%",  "Medium",  "5-20%",
                 "Medicinal; grown for polysaccharides, not culinary yield. Often log-cultivated."],
                ["Wine Cap",       "50-75",   "80-90%",  "Medium",  "30-80%",
                 "Typically outdoor garden-bed cultivation on wood chips or straw."],
            ],
            col_widths=[2.6*cm, 2.0*cm, 2.3*cm, 2.0*cm, 2.5*cm, 4.8*cm],
        ),
        sp(14),
        h2("Substrate Recipe Guide"),
        sp(4),
        data_table(
            ["Recipe Name",          "Composition",             "Best For",           "Notes"],
            [
                ["Master's Mix",     "HW 50% / Straw 50%",
                 "Oysters, Chestnut", "High BE. More water-holding than pure HW."],
                ["Standard HW Bran", "HW 85% / Bran 15%",
                 "Shiitake, Oysters", "Classic recipe. Keep bran under 20% to limit contam risk."],
                ["Pure Hardwood",    "HW 100%",
                 "Shiitake",         "Lower nitrogen but very stable. Longer colonization."],
                ["Straw Only",       "Straw 100%",
                 "Oysters (all)",    "Fastest colonization, easiest to source. Lower BE than HW."],
                ["Enriched HW",      "HW 80% / Bran 10% / Other 10%",
                 "Lions Mane",       "Higher nutrition for slower colonizers. More contam risk."],
            ],
            col_widths=[3.2*cm, 4*cm, 3.5*cm, 5.5*cm],
        ),
    ]

    story += [
        sp(14),
        h2("Shotgun Fruiting Chamber Quick Reference"),
        sp(6),
        data_table(
            ["Parameter",      "Typical Value",     "Notes"],
            [
                ["Container size",   "54-66 qt clear tote",
                 "Larger = more blocks but harder to maintain humidity"],
                ["Hole spacing",     "1 hole per sq inch",
                 "Use 1/4\" drill bit; cover exterior with dry perlite"],
                ["Perlite depth",    "4-6 inches",
                 "Saturate completely, let drain before filling"],
                ["Misting",          "2-4x per day",
                 "Mist the walls, not the blocks directly"],
                ["Fanning",          "2-4x per day",
                 "Wave the lid 10-15 times to exchange air"],
                ["Light",            "12h on / 12h off",
                 "Any indirect light source; not required for all species"],
                ["Temp range",       "65-75F",
                 "Basement temps are often ideal -- cool and stable"],
                ["Spawn rate",       "10-20% of dry substrate",
                 "Higher spawn rate = faster colonization but higher cost"],
            ],
            col_widths=[3.5*cm, 3.5*cm, 9.2*cm],
        ),
    ]

    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════
    # 20. TIPS & TROUBLESHOOTING
    # ══════════════════════════════════════════════════════════════════════
    story += [
        h1("29. Tips & Troubleshooting"),
        rule(),
        h2("Improving Your BE%"),
        *bullet([
            "Start with a <b>pure hardwood + 10-15% bran</b> recipe as your baseline. "
            "It is well-documented and gives you a clean starting point.",
            "Keep spawn rate consistent (15% of dry substrate weight) so recipe changes "
            "are the only variable when you compare batches.",
            "Log every batch's dry weight before hydration -- BE% is meaningless without it.",
            "After 5+ batches, sort the Report page BE ranking to see which formulas "
            "outperform others for your specific species and conditions.",
        ]),
        sp(10),
        h2("Contamination"),
        *bullet([
            "<b>Green or black mold</b> (Trichoderma, Aspergillus) -- remove the batch "
            "from the chamber immediately in a sealed bag. Mark it Contaminated in the tracker "
            "and record the contamination type.",
            "Check the Report page after multiple contamination events -- if all affected "
            "batches share a spawn lot, the spawn is likely the source.",
            "Bran percentages above 20% dramatically increase contamination risk. "
            "Track this in your substrate composition to spot the pattern.",
        ]),
        sp(10),
        h2("No Pins Forming"),
        *bullet([
            "Check CO2 level if you have a meter -- elevated CO2 is the most common cause.",
            "Increase fanning or FAE fan cycles per day.",
            "Try a temperature drop of 5-10F for 12-24 hours (cold shock).",
            "Verify the block surface is moist, not dried out or waterlogged.",
            "For Shiitake: a deliberate cold shock at 50F for 12-24h almost always initiates pinning.",
        ]),
        sp(10),
        h2("Humidity Dropping Overnight"),
        *bullet([
            "Increase perlite depth to 5-6 inches.",
            "Add a second misting session before lights-out.",
            "Check for air leaks around the lid.",
            "Log your misting count in the environment form to correlate with humidity data.",
        ]),
        sp(10),
        h2("Data & Backup"),
        *bullet([
            "All production data lives in <b>mushroom_data.db</b> in the app folder. "
            "The sandbox lives in <b>mushroom_data_sandbox.db</b> — both are independent SQLite files.",
            "Back up with SQLite's backup API, not a plain file copy: a copy taken while the app "
            "is running can be inconsistent. See the example below the list.",
            "Never keep the <b>live</b> database in a cloud-synced folder (OneDrive, Dropbox and "
            "similar): syncing an open SQLite file can corrupt it. Closed backup copies are fine there.",
            "To start fresh: stop the app, move mushroom_data.db aside, and start the app again. "
            "It builds an empty database at the current schema (version 5) and opens the "
            "chamber setup page. The sandbox can be reset the same way without touching production.",
            "Use sandbox mode for any large-scale testing before applying changes to production data.",
            "For a correction the web pages cannot make, use a reviewed change set with "
            "<b>tools/apply_changeset.py</b> (see Section 27); it backs the database up first.",
            "The CLI and web app can both run simultaneously — they share the same file.",
            "To regenerate this guide after adding notes: run <b>python generate_guide.py</b>.",
        ]),
        sp(4),
        p("Backup example, run from the app folder (backup-2026-01-31.db is the new copy; "
          "store it wherever you keep backups):"),
        code_block([
            "python -c \"import sqlite3; s=sqlite3.connect('mushroom_data.db'); "
            "d=sqlite3.connect('backup-2026-01-31.db'); s.backup(d); d.close(); s.close()\"",
        ]),
        sp(10),
        h2("Environment Variables"),
        data_table(
            ["Variable", "Used for"],
            [
                ["ANTHROPIC_API_KEY", "AI briefing, Q&amp;A assistant, chamber fit analysis"],
                ["GEMINI_API_KEY", "Gemini as the alternative briefing model"],
                ["GOVEE_API_KEY", "Govee sensor auto-sync and light control"],
                ["GMAIL_APP_PASSWORD", "Email alerts"],
                ["MUSHROOM_OPS_DIR",
                 "A private folder outside the repo: Quick entry photos (inbox/photos), the "
                 "default backup folder for apply_changeset.py (backups/) and the briefing's "
                 "dated reminders (reminders.csv). Without it, photos and reminders are off."],
            ],
            col_widths=[4.4*cm, 11.8*cm],
        ),
        sp(4),
        p("Set them as Windows user environment variables and restart the app."),
        sp(10),
        callout(
            "The tracker is a local application -- it stores your records on your machine and "
            "requires no account. The optional AI features (Claude or Gemini) and the Govee "
            "integration send the data they need to those services when you use them.",
            label="Privacy:"
        ),
    ]

    doc.build(story, canvasmaker=NumberedCanvas)
    return doc.headings


def main():
    """Build until the table of contents matches the headings (2-3 passes)."""
    toc = None
    for _ in range(4):
        headings = build(toc, target=io.BytesIO())
        if headings == toc:
            break
        toc = headings
    build(toc)
    print(f"  PDF written to: {OUTPUT}")


if __name__ == "__main__":
    main()

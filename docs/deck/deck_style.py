"""PRAgent's widescreen adaptation of the deck-scaffold PowerPoint helpers."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

HERE = Path(__file__).resolve().parent
DOCS = HERE.parent
ASSETS = DOCS / "presentation_assets"
LAYOUT_TITLE, LAYOUT_CONTENT = 0, 5  # Title and Title Only in the unbranded Office base
SLIDE_W, SLIDE_H = 40 / 3, 7.5
MARGIN_L = 0.62
RIGHT = SLIDE_W - MARGIN_L
CONTENT_W = RIGHT - MARGIN_L
FONT_BODY, FONT_TITLE = "Segoe UI", "Segoe UI Semibold"
FOREST, DEEP, GREEN = "033B31", "063F34", "007950"
MINT, LIME, PALE = "94E6BB", "C1F38C", "E4F5EC"
TEAL, INK, GREY = "116759", "142E28", "465F58"
WHITE, PAPER, RULE = "FFFFFF", "F3F8F5", "CDDCD5"
AUTHOR = "Arya Chakraborty and Tamal"
CENTER, LEFT, END = PP_ALIGN.CENTER, PP_ALIGN.LEFT, PP_ALIGN.RIGHT


def clean_deck(prs) -> None:
    for slide_id in list(prs.slides._sldIdLst):
        prs.part.drop_rel(slide_id.get(qn("r:id")))
        prs.slides._sldIdLst.remove(slide_id)


def new_deck():
    prs = Presentation()
    clean_deck(prs)
    prs.slide_width, prs.slide_height = Inches(SLIDE_W), Inches(SLIDE_H)
    prs._element.sldSz.set("type", "screen16x9")
    props = prs.core_properties
    props.title = "PRAgent | Your rules. Your call."
    props.subject = "AI-assisted GitHub pull request review"
    props.author = props.last_modified_by = AUTHOR
    props.created = props.modified = datetime.now(timezone.utc)
    props.comments = ""

    # Make new shapes and text added later in PowerPoint use the pitch palette too.
    part = prs.slide_master.part.part_related_by(RT.THEME)
    theme = etree.fromstring(part.blob)
    theme.set("name", "PRAgent")
    scheme = theme.find(".//" + qn("a:clrScheme"))
    scheme.set("name", "PRAgent")
    for tag, colour in zip(
        ("dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6", "hlink", "folHlink"),
        (FOREST, PAPER, GREEN, TEAL, MINT, LIME, GREY, "D7A043", GREEN, TEAL),
    ):
        scheme.find(qn(f"a:{tag}"))[0].set("val", colour)
    for kind, face in (("majorFont", FONT_TITLE), ("minorFont", FONT_BODY)):
        theme.find(".//" + qn(f"a:{kind}") + "/" + qn("a:latin")).set("typeface", face)
    part.blob = etree.tostring(theme, encoding="UTF-8", xml_declaration=True, standalone=True)
    return prs


def update_properties(prs):
    # The stock Office package otherwise reports a 4:3 presentation with no slides in Explorer.
    part = prs.part.package.part_related_by(RT.EXTENDED_PROPERTIES)
    props = etree.fromstring(part.blob)
    ns = props.nsmap
    titles = [slide.shapes.title.text for slide in prs.slides]
    for key, value in (("Slides", len(titles)), ("Notes", len(titles)), ("PresentationFormat", "Widescreen (16:9)"),
                       ("Application", "Microsoft PowerPoint")):
        props.find(key, ns).text = str(value)
    props.findall("HeadingPairs/vt:vector/vt:variant/vt:i4", ns)[-1].text = str(len(titles))
    parts = props.find("TitlesOfParts/vt:vector", ns)
    parts[0].text = "PRAgent"
    for title in titles:
        etree.SubElement(parts, parts[0].tag).text = title
    parts.set("size", str(len(parts)))
    part.blob = etree.tostring(props, encoding="UTF-8", xml_declaration=True, standalone=True)


def rgb(colour: str) -> RGBColor:
    return RGBColor.from_string(colour)


@contextmanager
def group(slide, name: str):
    first = len(slide.shapes)
    yield
    children = list(slide.shapes)[first:]
    slide.shapes.add_group_shape(children).name = name


def add_rect(slide, x, y, w, h, fill=None, *, line=None, weight: float = 1, radius: float = 0, ellipse=False,
             dashed=False, name="Panel"):
    kind = MSO_SHAPE.OVAL if ellipse else MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    shape = slide.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = name
    if radius:
        shape.adjustments[0] = radius / min(w, h)
    if fill:
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb(fill)
    else:
        shape.fill.background()
    if line:
        shape.line.color.rgb = rgb(line)
        shape.line.width = Pt(weight)
        if dashed:
            shape.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    else:
        shape.line.fill.background()
    shape.shadow.inherit = False
    return shape


def circle(slide, x, y, diameter, fill=None, *, line=None, weight: float = 1, name="Node"):
    return add_rect(slide, x - diameter / 2, y - diameter / 2, diameter, diameter,
                    fill, line=line, weight=weight, ellipse=True, name=name)


def line(slide, x1, y1, x2, y2, colour=RULE, weight: float = 1, *, arrow="", dashed=False, name="Connector"):
    edge = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1),
                                      Inches(x2), Inches(y2))
    edge.name = name
    edge.line.color.rgb = rgb(colour)
    edge.line.width = Pt(weight)
    edge.shadow.inherit = False
    if dashed:
        edge.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    style = edge._element.spPr.get_or_add_ln()
    style.set("cap", "rnd")
    if arrow:
        for tag in (["headEnd", "tailEnd"] if arrow == "both" else ["tailEnd"]):
            etree.SubElement(style, qn("a:" + tag), type="triangle", w="sm", len="sm")
    return edge


def add_rule(slide, x, y, w, colour=RULE, weight=0.8):
    return line(slide, x, y, x + w, y, colour, weight, name="Rule")


def text(slide, copy, x, y, w, h, size, colour=INK, *, bold=False, face=FONT_BODY, align=LEFT,
         tracking: float = 0, leading=1.23, ph=None, name=None):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h)) if ph is None else slide.placeholders[ph]
    if ph is not None:
        box.left, box.top, box.width, box.height = map(Inches, (x, y, w, h))
    box.name = name or copy.splitlines()[0][:70]
    frame = box.text_frame
    frame.clear()
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_top = frame.margin_bottom = frame.margin_left = frame.margin_right = 0
    p = frame.paragraphs[0]
    p.alignment = align
    p.space_before = p.space_after = Pt(0)
    p.line_spacing = Pt(size * leading)
    pp = p._p.get_or_add_pPr()
    pp.set("marL", "0")
    pp.set("indent", "0")
    etree.SubElement(pp, qn("a:buNone"))
    for i, row in enumerate(copy.split("\n")):
        if i:
            p.add_line_break()
        run = p.add_run()
        run.text = row
        run.font.name = face
        run.font.size = Pt(size)
        run.font.color.rgb = rgb(colour)
        run.font.bold = bold
        if tracking:
            run._r.get_or_add_rPr().set("spc", str(round(tracking * 100)))
    return box


def label(slide, copy, x, y, w, *, colour=GREEN, size: float = 11, align=LEFT):
    return text(slide, copy.upper(), x, y, w, 0.28, size, colour, bold=True, tracking=1.25, align=align)


def add_picture_fit(slide, path, x, y, w, h, description, *, portrait=False):
    with Image.open(path) as source:
        ratio = min(w / source.width, h / source.height)
        width, height = source.width * ratio, source.height * ratio
    pic = slide.shapes.add_picture(str(path), Inches(x + (w - width) / 2), Inches(y + (h - height) / 2),
                                   Inches(width), Inches(height))
    pic.name = description.split(". ")[0]
    pic._element.nvPicPr.cNvPr.set("descr", description)
    if portrait:
        pic.auto_shape_type = MSO_SHAPE.OVAL
        pic.line.color.rgb = rgb(WHITE)
        pic.line.width = Pt(3)
    return pic


def add_speaker_notes(slide, *lines):
    notes = slide.notes_slide.notes_text_frame
    notes.text = lines[0]
    for paragraph in lines[1:]:
        notes.add_paragraph().text = paragraph


def add_content_slide(prs, kicker, title, *, size=32, background=WHITE):
    slide = prs.slides.add_slide(prs.slide_layouts[LAYOUT_CONTENT])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = rgb(background)
    add_rule(slide, MARGIN_L, 0.465, 0.37, GREEN, 2.4)
    label(slide, kicker, 1.12, 0.32, 9.3)
    text(slide, title, MARGIN_L - 0.02, 0.645, CONTENT_W + 0.04, 0.66, size, DEEP,
         bold=True, tracking=-0.65, ph=0, name="Headline")
    return slide


def branch_mark(slide, x, y, size, colour):
    with group(slide, "PRAgent branch mark"):
        def stroke(x1, y1, x2, y2):
            line(slide, x + x1 * size, y + y1 * size, x + x2 * size, y + y2 * size, colour, size * 6.4)
        stroke(0.21, 0.28, 0.21, 0.72)
        stroke(0.21, 0.63, 0.81, 0.39)
        stroke(0.81, 0.39, 0.81, 0.29)
        for dx, dy in [(0.21, 0.15), (0.21, 0.85), (0.81, 0.16)]:
            circle(slide, x + dx * size, y + dy * size, 0.26 * size, line=colour, weight=size * 6.4)


def icon(slide, kind, cx, cy, size, colour=GREEN):
    x, y = cx - size / 2, cy - size / 2
    weight = size * 3.4

    def stroke(*points):
        for (a, b), (c, d) in zip(points, points[1:]):
            line(slide, x + size * a, y + size * b, x + size * c, y + size * d, colour, weight)

    def outline(left, top, w, h):
        add_rect(slide, x + size * left, y + size * top, w * size, h * size,
                 line=colour, radius=size * 0.085, weight=weight)

    with group(slide, kind):
        if kind == "Browser":
            outline(0.02, 0.12, 0.96, 0.76)
            stroke((0.03, 0.34), (0.97, 0.34))
            stroke((0.2, 0.23), (0.25, 0.23))
            stroke((0.27, 0.59), (0.73, 0.59))
            stroke((0.59, 0.46), (0.73, 0.59), (0.59, 0.72))
        elif kind == "Checklist":
            for row in (0.17, 0.51, 0.85):
                stroke((0.04, row), (0.13, row + 0.09), (0.31, row - 0.1))
                stroke((0.48, row), (0.96, row))
        elif kind == "Clock":
            circle(slide, cx, cy, size * 0.92, line=colour, weight=weight)
            stroke((0.5, 0.22), (0.5, 0.51), (0.69, 0.64))
        elif kind == "Comment":
            outline(0.035, 0.08, 0.93, 0.67)
            stroke((0.22, 0.75), (0.22, 0.93), (0.44, 0.75))
            stroke((0.25, 0.32), (0.75, 0.32))
            stroke((0.25, 0.51), (0.57, 0.51))
        else:
            raise ValueError(f"No icon named {kind}")


def footers(prs):
    total = len(prs.slides)
    for page, slide in enumerate(prs.slides, 1):
        dark = page in (1, total)
        with group(slide, f"Folio {page:02d}"):
            add_rule(slide, MARGIN_L, 6.93, CONTENT_W, "427469" if dark else RULE, 0.7)
            if dark:
                text(slide, "Arya Chakraborty    /    Tamal", MARGIN_L, 7, 6.2, 0.32, 13, WHITE, face=FONT_TITLE)
            else:
                branch_mark(slide, MARGIN_L, 7.09, 0.17, GREEN)
                text(slide, "PRAgent", 0.9, 7.01, 0.84, 0.32, 11, DEEP, bold=True)
                text(slide, "GitHub pull request review", 1.82, 7.01, 2.55, 0.32, 10, GREY)
            text(slide, f"{page:02d}   /   {total:02d}", RIGHT - 1.1, 7.01, 1.1, 0.32, 11,
                 MINT if dark else TEAL, align=END, face=FONT_TITLE, tracking=0.45)

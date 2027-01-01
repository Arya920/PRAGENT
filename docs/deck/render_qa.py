"""Windows PowerPoint export with text and picture checks, adapted from deck-scaffold."""

from io import BytesIO
from itertools import combinations
from pathlib import Path

from PIL import Image
from win32com.client import DispatchEx


def elements(shapes):
    for shape in shapes:
        if shape.Type == 6:  # msoGroup
            yield from elements(shape.GroupItems)
        else:
            yield shape


def check_layout(slide, width: float, height: float) -> None:
    boxes = []
    for shape in elements(slide.Shapes):
        if shape.Type == 13:  # msoPicture
            x, y, w, h = shape.Left, shape.Top, shape.Width, shape.Height
        elif shape.HasTextFrame and shape.TextFrame.HasText:
            rendered = shape.TextFrame2.TextRange
            x, y, w, h = rendered.BoundLeft, rendered.BoundTop, rendered.BoundWidth, rendered.BoundHeight
            if w > shape.Width + 0.5 or h > shape.Height + 0.5:
                raise ValueError(f"Slide {slide.SlideIndex}: text overflow in {shape.Name}")
        else:
            continue
        if min(x, y) < -0.5 or x + w > width + 0.5 or y + h > height + 0.5:
            raise ValueError(f"Slide {slide.SlideIndex}: off-slide content in {shape.Name}")
        boxes.append((x, y, x + w, y + h, shape.Name))

    for a, b in combinations(boxes, 2):
        overlap_x = min(a[2], b[2]) - max(a[0], b[0])
        overlap_y = min(a[3], b[3]) - max(a[1], b[1])
        if overlap_x > 0.5 and overlap_y > 0.5:
            raise ValueError(f"Slide {slide.SlideIndex}: overlap between {a[4]} and {b[4]}")
    print(f"Slide {slide.SlideIndex}: checked {len(boxes)} text and picture bounds")


def render_and_check(path: Path, output: Path) -> bytes:
    output.mkdir(parents=True, exist_ok=True)
    app = DispatchEx("PowerPoint.Application")
    existing = app.Presentations.Count
    try:
        deck = app.Presentations.Open(str(path.resolve()), True, True, False)
        try:
            w, h = deck.PageSetup.SlideWidth, deck.PageSetup.SlideHeight
            if deck.Slides.Count != 8 or w * 9 != h * 16:
                raise ValueError("Expected eight widescreen slides")
            for slide in deck.Slides:
                check_layout(slide, w, h)
                filename = output / f"slide{slide.SlideIndex:02d}.png"
                slide.Export(str(filename.resolve()), "PNG", 1600, 900)
        finally:
            deck.Close()
    finally:
        if not existing and not app.Presentations.Count:
            app.Quit()
    thumb = BytesIO()
    with Image.open(output / "slide01.png") as image:
        image.thumbnail((512, 288), Image.Resampling.LANCZOS)
        image.convert("RGB").save(thumb, format="JPEG", quality=91)
    return thumb.getvalue()

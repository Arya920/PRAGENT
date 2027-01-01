"""Local image processing for the original portraits, real UI crop and branch illustration."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from deck_style import ASSETS, DOCS, FOREST, HERE

PORTRAITS = ASSETS / "developer_portraits"
DEMO = ASSETS / "screenshots" / "ticketdesk_missing_test.png"


def prepare_images() -> None:
    PORTRAITS.mkdir(parents=True, exist_ok=True)
    with Image.open(DOCS / "Images" / "me.png") as src:
        arya = ImageOps.exif_transpose(src).crop((204, 166, 819, 781))
    with Image.open(DOCS / "Images" / "tamal.jpg") as src:
        level = ImageOps.exif_transpose(src).rotate(-11, Image.Resampling.BICUBIC, center=(400, 412))
        tamal = level.crop((249, 260, 564, 575))

    # Soften only the restaurant background; the face and shoulders stay in focus.
    subject = Image.new("L", tamal.size)
    ImageDraw.Draw(subject).polygon(
        [(0, 191), (50, 171), (74, 168), (72, 119), (71, 78), (82, 44), (114, 21),
         (147, 12), (188, 17), (217, 33), (232, 60), (238, 95), (251, 114), (245, 149),
         (236, 164), (315, 211), (315, 315), (0, 315)], fill=255,
    )
    tamal = Image.composite(tamal, tamal.filter(ImageFilter.GaussianBlur(15)),
                            subject.filter(ImageFilter.GaussianBlur(5)))
    for name, photo in (("arya", arya), ("tamal", tamal)):
        mask = Image.new("L", (photo.width * 4, photo.height * 4))
        ImageDraw.Draw(mask).ellipse((0, 0, mask.width - 1, mask.height - 1), fill=255)
        photo.putalpha(mask.resize(photo.size, Image.Resampling.LANCZOS))
        photo.save(PORTRAITS / f"{name}.png")

    raw = HERE / "_replay.png"
    if raw.exists():
        with Image.open(raw) as page:
            card = page.crop((546, 4842, 1886, 5308))
            if page.size != (1920, 6800) or card.getpixel((24, 220))[:3] != (220, 174, 60):
                raise ValueError("The review UI has changed. Check the TEST-001 crop against the new capture.")
        DEMO.parent.mkdir(parents=True, exist_ok=True)
        card.save(DEMO)
        raw.unlink()
    if not DEMO.is_file():
        raise FileNotFoundError("Refresh the TicketDesk screenshot with docs.deck.capture_demo first.")


def _colour(a: str, b: str, fraction: float) -> tuple[int, ...]:
    return tuple(round(x + (y - x) * fraction) for x, y in zip(bytes.fromhex(a), bytes.fromhex(b)))


def streams(*, closing=False):
    """Two bundles of cubic curves meet at the review node, like the branches of a pull request."""
    scale = 480
    image = Image.new("RGB", (round(6.5 * scale), round(6.8 * scale)), "#" + FOREST)
    draw = ImageDraw.Draw(image)
    ts = [n / 150 for n in range(151)]
    weights = [((1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2, t ** 3) for t in ts]

    def bundle(a, b, count, start, finish, width):
        for index in range(count):
            f = index / (count - 1)
            nodes = [(x + (u - x) * f, y + (v - y) * f) for (x, y), (u, v) in zip(a, b)]
            points = []
            for s in range(0, len(nodes) - 1, 3):
                (x, y), (p, q), (r, h), (u, v) = nodes[s:s + 4]
                points.extend((scale * (i * x + j * p + k * r + m * u),
                               scale * (i * y + j * q + k * h + m * v)) for i, j, k, m in weights)
            draw.line(points, _colour(start, finish, f), width, joint="curve")

    if closing:
        bundle([(1.43, -0.25), (1.93, 0.65), (5.95, 0.29), (5.96, 2.72),
                (5.98, 4.88), (1.75, 5.35), (2.37, 4.13),
                (3.82, 1.19), (6.96, 3.48), (6.9, 6.72)],
               [(6.03, -0.25), (4.50, 1.46), (1.77, -0.01), (1.76, 2.86),
                (1.75, 5.68), (6.30, 6.94), (6.54, 5.15),
                (6.68, 4.2), (6.16, 1.42), (6.9, 1.29)], 65, "0F6E59", "B5FFA6", 5)
        # Remove the empty left margin so the picture cannot cover the native title placeholder.
        image = image.crop((round(1.5 * scale), 0, image.width, image.height))
        return image.resize((image.width // 2, image.height // 2), Image.Resampling.LANCZOS)

    bundle([(0.38, -0.2), (1.8, 0.34), (1.91, 1.45), (1.47, 2.10),
            (0.56, 3.46), (2.83, 3.37), (3.09, 3.89)],
           [(5.70, -0.2), (3.57, 0.04), (1.60, 0.97), (1.87, 2.10),
            (2.10, 3.04), (3.12, 2.52), (3.31, 3.89)], 54, "0E6755", "88F3B0", 5)
    bundle([(6.9, 0.10), (5.63, 0.48), (5.89, 1.64), (5.17, 1.90),
            (4.56, 2.12), (2.92, 1.76), (3.06, 3.88)],
           [(6.9, 3.76), (5.74, 3.08), (5.66, 2.19), (5.17, 2.26),
            (4.19, 2.40), (4.54, 3.78), (3.33, 3.88)], 43, "45BF9E", "106951", 5)
    bundle([(3.04, 3.70), (3.26, 4.50), (2.61, 5.63), (3.92, 6.06),
            (5.36, 6.53), (6.11, 5.32), (6.9, 6.99)],
           [(3.37, 3.70), (3.24, 5.16), (5.91, 4.28), (5.79, 4.78),
            (5.60, 5.56), (6.66, 5.21), (6.9, 3.90)], 54, "13715B", "C2FF9F", 5)
    return image.resize((image.width // 2, image.height // 2), Image.Resampling.LANCZOS)

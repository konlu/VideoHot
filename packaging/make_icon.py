#!/usr/bin/env python3
"""Generate crisp multi-resolution Windows icon (packaging/icon.ico) matching brand.svg."""
from pathlib import Path
from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent / "icon.ico"


def _cubic(p0, p1, p2, p3, steps: int = 16):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        u = 1.0 - t
        x = u**3 * p0[0] + 3 * u**2 * t * p1[0] + 3 * u * t**2 * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u**2 * t * p1[1] + 3 * u * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _gradient_rect(size: int, c_tl: tuple[int, int, int], c_br: tuple[int, int, int]) -> Image.Image:
    grad = Image.new("RGBA", (2, 2))
    mid = tuple((a + b) // 2 for a, b in zip(c_tl, c_br))
    grad.putpixel((0, 0), (*c_tl, 255))
    grad.putpixel((1, 0), mid + (255,))
    grad.putpixel((0, 1), mid + (255,))
    grad.putpixel((1, 1), (*c_br, 255))
    return grad.resize((size, size), Image.Resampling.BILINEAR)


def _fill_masked(base: Image.Image, draw_fn, c_tl: tuple[int, int, int], c_br: tuple[int, int, int]) -> None:
    s = base.width
    mask = Image.new("L", (s, s), 0)
    draw_fn(ImageDraw.Draw(mask))
    grad = _gradient_rect(s, c_tl, c_br)
    base.paste(grad, (0, 0), mask)


def _scale_pts(pts: list[tuple[float, float]], k: float) -> list[tuple[float, float]]:
    return [(x * k, y * k) for x, y in pts]


def render_icon(size: int = 256) -> Image.Image:
    scale = 4
    s = size * scale
    k = s / 64.0
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # Matte obsidian rounded-square base (matches brand.svg rx=15)
    _fill_masked(
        img,
        lambda d: d.rounded_rectangle((2 * k, 2 * k, 62 * k, 62 * k), radius=15 * k, fill=255),
        (23, 28, 38),
        (9, 11, 16),
    )

    # Hairline subtle glass bezel
    rim = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        (2.5 * k, 2.5 * k, 61.5 * k, 61.5 * k),
        radius=14.5 * k,
        outline=(255, 255, 255, 34),
        width=max(2, round(1.0 * k)),
    )
    img = Image.alpha_composite(img, rim)

    # Left titanium-white wing (matches brand.svg exact path)
    left_pts = (
        _cubic((16.1, 19.3), (15.55, 18.0), (16.5, 16.5), (17.95, 16.5))
        + [(23.15, 16.5)]
        + _cubic((23.15, 16.5), (24.1, 16.5), (24.95, 17.08), (25.32, 17.96))
        + [(35.15, 41.6), (30.05, 46.1)]
    )
    _fill_masked(
        img,
        lambda d: d.polygon(_scale_pts(left_pts, k), fill=255),
        (255, 255, 255),
        (203, 213, 225),
    )

    # Subtle fold shadow along the origami crease
    crease_mask = Image.new("L", (s, s), 0)
    crease_pts = [(29.4, 44.85), (33.2, 36.9), (35.15, 41.6), (30.05, 46.1)]
    ImageDraw.Draw(crease_mask).polygon(_scale_pts(crease_pts, k), fill=255)
    shadow = Image.new("RGBA", (s, s), (9, 11, 16, 52))
    img.paste(Image.alpha_composite(img, shadow), (0, 0), crease_mask)

    # Right ember-coral wing overlapping cleanly with rounded vertex
    right_pts = (
        [(40.85, 16.5), (46.05, 16.5)]
        + _cubic((46.05, 16.5), (47.5, 16.5), (48.45, 18.0), (47.9, 19.3))
        + [(34.75, 45.95)]
        + _cubic((34.75, 45.95), (33.85, 47.75), (31.28, 47.75), (30.35, 45.98))
        + [(29.8, 44.9), (38.68, 17.96)]
        + _cubic((38.68, 17.96), (39.05, 17.08), (39.9, 16.5), (40.85, 16.5))
    )
    _fill_masked(
        img,
        lambda d: d.polygon(_scale_pts(right_pts, k), fill=255),
        (255, 125, 84),
        (244, 63, 94),
    )

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    base = render_icon(256)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(OUT, format="ICO", sizes=sizes)
    print(f"Generated {OUT}")


if __name__ == "__main__":
    main()

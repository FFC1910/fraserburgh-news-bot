from __future__ import annotations

import io
import os
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

BASE_DIR = Path(__file__).resolve().parent.parent
ASSETS_DIR = BASE_DIR / "assets"
OUTPUT_DIR = BASE_DIR / "output"

FRAME_PATH = ASSETS_DIR / "news_frame.png"
CREST_PATH = ASSETS_DIR / "Fraserburgh.png"
FONT_PATH = ASSETS_DIR / "Montserrat-ExtraBold.ttf"

CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1350

MIN_POSTER_WIDTH = 1000
MIN_POSTER_HEIGHT = 1000

PHOTO_BOX = (230, 435, 850, 975)
HEADLINE_BOX = (40, 1000, 1040, 1175)

HEADLINE_COLOR = (255, 255, 255)
CREST_GLOW_COLOR = (255, 255, 255, 70)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.thebroch.online/",
}


def _clean_headline(text: str | None) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = getattr(text, "headline", str(text))
    cleaned = re.sub(r"\s+", " ", text or "").strip()
    return cleaned


def _is_suitable_instagram_poster(img: Image.Image) -> bool:
    width, height = img.size
    if width < MIN_POSTER_WIDTH or height < MIN_POSTER_HEIGHT or height <= 0:
        return False
    ratio = width / height
    is_portrait_4_5 = 0.75 <= ratio <= 0.85
    is_square_1_1 = 0.95 <= ratio <= 1.05
    return is_portrait_4_5 or is_square_1_1


def _load_image_from_source(source: str | Path | None) -> Image.Image | None:
    if not source:
        return None

    if isinstance(source, Path):
        if not source.exists():
            return None
        with Image.open(source) as im:
            return im.convert("RGBA")

    raw = str(source).strip()
    if not raw:
        return None

    local_candidate = Path(raw)
    if local_candidate.exists() and local_candidate.is_file():
        with Image.open(local_candidate) as im:
            return im.convert("RGBA")

    parsed = urlparse(raw)
    if parsed.scheme in {"http", "https"}:
        full_url = urljoin("https://www.thebroch.online/", raw)
        try:
            resp = requests.get(full_url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            with Image.open(io.BytesIO(resp.content)) as im:
                return im.convert("RGBA")
        except Exception as exc:
            print(f"Failed to download image '{full_url}': {exc}")
            return None

    return None


def _fit_cover(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    src_w, src_h = img.size
    if src_w <= 0 or src_h <= 0:
        return Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    scale = max(target_w / src_w, target_h / src_h)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    left = max(0, (new_w - target_w) // 2)
    top = max(0, (new_h - target_h) // 2)
    return resized.crop((left, top, left + target_w, top + target_h))


def _render_crest_fallback(target_w: int, target_h: int) -> Image.Image:
    box_canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    if not CREST_PATH.exists():
        return box_canvas

    with Image.open(CREST_PATH) as crest_raw:
        crest = crest_raw.convert("RGBA")

    scale = min((target_w * 0.72) / crest.width, (target_h * 0.72) / crest.height)
    crest_w = max(1, int(round(crest.width * scale)))
    crest_h = max(1, int(round(crest.height * scale)))
    crest_resized = crest.resize((crest_w, crest_h), Image.Resampling.LANCZOS)

    glow_pad = max(30, int(max(crest_w, crest_h) * 0.25))
    glow_layer = Image.new(
        "RGBA", (crest_w + glow_pad * 2, crest_h + glow_pad * 2), (0, 0, 0, 0)
    )
    glow_draw = ImageDraw.Draw(glow_layer)
    glow_draw.ellipse(
        (
            glow_pad // 2,
            glow_pad // 2,
            glow_layer.width - glow_pad // 2,
            glow_layer.height - glow_pad // 2,
        ),
        fill=CREST_GLOW_COLOR,
    )
    glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=max(18, glow_pad // 2)))

    glow_x = (target_w - glow_layer.width) // 2
    glow_y = (target_h - glow_layer.height) // 2
    box_canvas.alpha_composite(glow_layer, (glow_x, glow_y))

    crest_x = (target_w - crest_w) // 2
    crest_y = (target_h - crest_h) // 2
    box_canvas.alpha_composite(crest_resized, (crest_x, crest_y))
    return box_canvas


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if FONT_PATH.exists():
        return ImageFont.truetype(str(FONT_PATH), size=size)
    return ImageFont.load_default()


def _wrap_headline(
    draw: ImageDraw.ImageDraw, text: str, max_width: int, font: ImageFont.ImageFont
) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        candidate = f"{current} {word}"
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def _draw_headline(
    canvas: Image.Image,
    headline: str,
    box: tuple[int, int, int, int] = HEADLINE_BOX,
) -> None:
    text = _clean_headline(headline)
    if not text:
        return

    left, top, right, bottom = box
    box_w = right - left
    box_h = bottom - top
    draw = ImageDraw.Draw(canvas)

    chosen_font = _load_font(64)
    chosen_lines = _wrap_headline(draw, text, box_w, chosen_font)

    for font_size in range(68, 25, -2):
        font = _load_font(font_size)
        lines = _wrap_headline(draw, text, box_w, font)
        if len(lines) > 3:
            continue
        line_spacing = max(6, int(font_size * 0.2))
        line_heights: list[int] = []
        max_line_w = 0
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            max_line_w = max(max_line_w, bbox[2] - bbox[0])
            line_heights.append(bbox[3] - bbox[1])
        total_h = sum(line_heights) + line_spacing * max(0, len(lines) - 1)
        if max_line_w <= box_w and total_h <= box_h:
            chosen_font = font
            chosen_lines = lines
            break

    line_spacing = max(6, int(getattr(chosen_font, "size", 36) * 0.2))
    metrics = []
    for line in chosen_lines:
        bbox = draw.textbbox((0, 0), line, font=chosen_font)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        metrics.append((line, w, h, bbox[0], bbox[1]))

    total_height = sum(m[2] for m in metrics) + line_spacing * max(0, len(metrics) - 1)
    y_cursor = top + max(0, (box_h - total_height) // 2)

    for line, w, h, off_x, off_y in metrics:
        x_cursor = left + max(0, (box_w - w) // 2) - off_x
        draw.text(
            (x_cursor, y_cursor - off_y),
            line,
            font=chosen_font,
            fill=HEADLINE_COLOR,
        )
        y_cursor += h + line_spacing


def generate_news_graphic(
    headline: str,
    image_url: str | Path | None = None,
    image_path: str | Path | None = None,
    output_path: str | Path | None = None,
) -> Path:
    clean_text = _clean_headline(headline)
    source_img = _load_image_from_source(image_url if image_url is not None else image_path)

    dest = (
        Path(output_path)
        if output_path is not None
        else OUTPUT_DIR / f"{re.sub(r'[^a-z0-9]+', '-', clean_text.lower()).strip('-') or 'news'}.png"
    )
    dest.parent.mkdir(parents=True, exist_ok=True)

    if source_img is not None and _is_suitable_instagram_poster(source_img):
        poster = source_img.resize((CANVAS_WIDTH, CANVAS_HEIGHT), Image.Resampling.LANCZOS)
        poster.convert("RGB").save(dest, format="PNG")
        return dest

    print(f"Rendering template graphic with PHOTO_BOX={PHOTO_BOX}")
    if not FRAME_PATH.exists():
        raise FileNotFoundError(f"Missing frame template at {FRAME_PATH}")

    with Image.open(FRAME_PATH) as frame_raw:
        frame = frame_raw.convert("RGBA").resize(
            (CANVAS_WIDTH, CANVAS_HEIGHT), Image.Resampling.LANCZOS
        )

    photo_left, photo_top, photo_right, photo_bottom = PHOTO_BOX
    photo_w = photo_right - photo_left
    photo_h = photo_bottom - photo_top

    if source_img is not None:
        fitted = _fit_cover(source_img, photo_w, photo_h)
        frame.alpha_composite(fitted, (photo_left, photo_top))
    else:
        crest_layer = _render_crest_fallback(photo_w, photo_h)
        frame.alpha_composite(crest_layer, (photo_left, photo_top))

    _draw_headline(frame, clean_text, HEADLINE_BOX)
    frame.convert("RGB").save(dest, format="PNG")
    return dest


if __name__ == "__main__":
    sample_headline = os.getenv("TEST_HEADLINE", "FIVE HUNDRED FOR FIG")
    sample_image = os.getenv("TEST_IMAGE_URL") or None
    out = generate_news_graphic(sample_headline, image_url=sample_image)
    print(f"Generated graphic: {out}")

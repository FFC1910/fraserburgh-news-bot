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

MIN_POSTER_WIDTH = 350
MIN_POSTER_HEIGHT = 350

PHOTO_BOX = (230, 435, 850, 975)
HEADLINE_BOX = (40, 1000, 1040, 1175)

CARD_BG_COLOR = (10, 10, 12, 245)
CARD_BORDER_COLOR = (235, 235, 240, 220)
HEADLINE_PILL_COLOR = (12, 12, 14, 215)
HEADLINE_COLOR = (255, 255, 255)
CREST_GLOW_COLOR = (255, 255, 255, 70)

CUTOUT_ZOOM = 1.25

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
    return re.sub(r"\s+", " ", text or "").strip().upper()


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


def _trim_transparent_margins(img: Image.Image) -> Image.Image:
    if img.mode != "RGBA":
        return img
    alpha = img.getchannel("A")
    bbox = alpha.getbbox()
    if bbox:
        return img.crop(bbox)
    return img


def _render_photo_card(
    img: Image.Image, target_w: int, target_h: int, zoom: float = CUTOUT_ZOOM
) -> Image.Image:
    card = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(card)

    radius = 18
    draw.rounded_rectangle(
        (0, 0, target_w - 1, target_h - 1),
        radius=radius,
        fill=CARD_BG_COLOR,
        outline=CARD_BORDER_COLOR,
        width=3,
    )

    trimmed = _trim_transparent_margins(img)
    pad_x = 28
    pad_top = 24
    pad_bottom = 6
    avail_w = max(1, target_w - pad_x * 2)
    avail_h = max(1, target_h - pad_top - pad_bottom)

    base_scale = min(avail_w / trimmed.width, avail_h / trimmed.height)
    scale = base_scale * max(1.0, zoom)
    new_w = max(1, int(round(trimmed.width * scale)))
    new_h = max(1, int(round(trimmed.height * scale)))
    resized = trimmed.resize((new_w, new_h), Image.Resampling.LANCZOS)

    x_pos = (target_w - new_w) // 2
    if new_h <= avail_h:
        y_pos = pad_top + (avail_h - new_h) // 2
    else:
        overflow_y = new_h - avail_h
        y_pos = pad_top - int(round(overflow_y * 0.1))

    inner_box = (pad_x, pad_top, target_w - pad_x, target_h - pad_bottom)
    inner_w = inner_box[2] - inner_box[0]
    inner_h = inner_box[3] - inner_box[1]
    inner_layer = Image.new("RGBA", (inner_w, inner_h), (0, 0, 0, 0))
    inner_layer.alpha_composite(resized, (x_pos - pad_x, y_pos - pad_top))

    card.alpha_composite(inner_layer, (pad_x, pad_top))
    return card


def _render_crest_fallback(target_w: int, target_h: int) -> Image.Image:
    box_canvas = _render_photo_card(
        Image.new("RGBA", (1, 1), (0, 0, 0, 0)), target_w, target_h, zoom=1.0
    )
    if not CREST_PATH.exists():
        return box_canvas

    with Image.open(CREST_PATH) as crest_raw:
        crest = _trim_transparent_margins(crest_raw.convert("RGBA"))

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

    inner_pad_x = 32
    max_text_w = max(1, box_w - inner_pad_x * 2)

    chosen_font = _load_font(54)
    chosen_lines = _wrap_headline(draw, text, max_text_w, chosen_font)

    for font_size in range(60, 26, -2):
        font = _load_font(font_size)
        lines = _wrap_headline(draw, text, max_text_w, font)
        if len(lines) > 2:
            continue
        line_spacing = max(8, int(font_size * 0.2))
        line_heights: list[int] = []
        max_line_w = 0
        for line in lines:
            bbox = draw.textbbox((0, 0), line, font=font)
            max_line_w = max(max_line_w, bbox[2] - bbox[0])
            line_heights.append(bbox[3] - bbox[1])
        total_h = sum(line_heights) + line_spacing * max(0, len(lines) - 1) + 28
        if max_line_w <= max_text_w and total_h <= box_h:
            chosen_font = font
            chosen_lines = lines
            break

    line_spacing = max(8, int(getattr(chosen_font, "size", 42) * 0.2))
    metrics = []
    for line in chosen_lines:
        bbox = draw.textbbox((0, 0), line, font=chosen_font)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        metrics.append((line, w, h, bbox[0], bbox[1]))

    text_block_h = sum(m[2] for m in metrics) + line_spacing * max(0, len(metrics) - 1)
    max_w = max((m[1] for m in metrics), default=0)

    pill_w = min(box_w, max_w + inner_pad_x * 2)
    pill_h = min(box_h, text_block_h + 28)
    pill_left = left + (box_w - pill_w) // 2
    pill_top = top + (box_h - pill_h) // 2
    pill_right = pill_left + pill_w
    pill_bottom = pill_top + pill_h

    draw.rounded_rectangle(
        (pill_left, pill_top, pill_right, pill_bottom),
        radius=14,
        fill=HEADLINE_PILL_COLOR,
    )

    y_cursor = pill_top + max(0, (pill_h - text_block_h) // 2)
    for line, w, h, off_x, off_y in metrics:
        x_cursor = pill_left + max(0, (pill_w - w) // 2) - off_x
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
        print(
            f"Using full poster/card graphic ({source_img.width}x{source_img.height}) -> "
            f"{CANVAS_WIDTH}x{CANVAS_HEIGHT}"
        )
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
        card_layer = _render_photo_card(source_img, photo_w, photo_h)
        frame.alpha_composite(card_layer, (photo_left, photo_top))
    else:
        crest_layer = _render_crest_fallback(photo_w, photo_h)
        frame.alpha_composite(crest_layer, (photo_left, photo_top))

    _draw_headline(frame, clean_text, HEADLINE_BOX)
    frame.convert("RGB").save(dest, format="PNG")
    return dest


if __name__ == "__main__":
    sample_headline = os.getenv("TEST_HEADLINE", "DEBUT FOR AARON FRASER")
    sample_image = os.getenv("TEST_IMAGE_URL") or None
    out = generate_news_graphic(sample_headline, image_url=sample_image)
    print(f"Generated graphic: {out}")

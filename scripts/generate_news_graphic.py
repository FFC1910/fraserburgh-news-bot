from __future__ import annotations

import io
import os
import re
from pathlib import Path
from urllib.parse import quote

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

CANVAS_SIZE = (1080, 1350)
FRAME_PATH = Path("assets/news_frame.png")
CREST_PATH = Path("assets/Fraserburgh.png")
FONT_PATH = Path("assets/Montserrat-ExtraBold.ttf")
OUTPUT_DIR = Path("output")

# Portrait frame placed cleanly below CLUB NEWS and above the headline
PHOTO_BOX = (230, 435, 850, 975)  # 620 x 540 (portrait)
PHOTO_BORDER_WIDTH = 4
PHOTO_RADIUS = 16

# Wide single-line-first headline zone below the portrait frame
HEADLINE_BOX = (40, 1000, 1040, 1175)  # 1000 x 175
HEADLINE_MAX_LINES = 2
HEADLINE_MAX_FONT = 64
HEADLINE_SINGLE_LINE_MIN_FONT = 38
HEADLINE_MIN_FONT = 32

# Thresholds for detecting pre-made graphics suitable for Facebook & Instagram
SOCIAL_MIN_WIDTH = 400
SOCIAL_MIN_HEIGHT = 400
SOCIAL_MIN_ASPECT = 0.50
SOCIAL_MAX_ASPECT = 2.00

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Referer": "https://www.thebroch.online/",
}


def _looks_like_cutout(photo: Image.Image) -> bool:
    """Detect player cutouts sitting on a solid/near-black studio backdrop."""
    sample = photo.convert("RGB").resize((120, 150), Image.Resampling.BILINEAR)
    pixels = list(sample.getdata())
    w, h = sample.size

    border_dark = 0
    border_total = 0
    for y in range(h):
        for x in range(w):
            if x < 8 or x >= w - 8 or y < 8:
                r, g, b = pixels[y * w + x]
                border_total += 1
                if r <= 18 and g <= 18 and b <= 18:
                    border_dark += 1

    near_black_total = sum(1 for r, g, b in pixels if r <= 14 and g <= 14 and b <= 14)
    border_ratio = (border_dark / border_total) if border_total else 0.0
    overall_ratio = (near_black_total / len(pixels)) if pixels else 0.0

    # Cutout portraits typically have very dark/black borders and a large dark background area
    return border_ratio >= 0.85 and overall_ratio >= 0.45


def is_instagram_ready_graphic(photo: Image.Image) -> bool:
    """Return True if the image is a finished social graphic (not a raw cutout)."""
    if _looks_like_cutout(photo):
        return False
    width, height = photo.size
    if width < SOCIAL_MIN_WIDTH or height < SOCIAL_MIN_HEIGHT:
        return False
    aspect = width / height
    return SOCIAL_MIN_ASPECT <= aspect <= SOCIAL_MAX_ASPECT


def _clean_headline(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    return cleaned.upper()


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if FONT_PATH.exists():
        return ImageFont.truetype(str(FONT_PATH), size=size)
    return ImageFont.load_default()


def _download_image(url: str, timeout: int = 20) -> Image.Image | None:
    safe_url = quote(url.strip(), safe=":/?#[]@!$&'()*+,;=-._~%")
    print(f"Downloading article image: {safe_url}")
    try:
        resp = requests.get(
            safe_url,
            headers=HEADERS,
            timeout=timeout,
            allow_redirects=True,
        )
        resp.raise_for_status()
        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type:
            print(
                f"Skipping image URL '{safe_url}': "
                f"server returned HTML instead of image"
            )
            return None
        img = Image.open(io.BytesIO(resp.content))
        img = ImageOps.exif_transpose(img)
        rgb = img.convert("RGB")
        aspect = rgb.width / rgb.height if rgb.height else 0.0
        print(
            f"Downloaded image successfully: {rgb.width}x{rgb.height} "
            f"(aspect={aspect:.3f})"
        )
        return rgb
    except Exception as exc:
        print(f"Failed to download image '{safe_url}': {exc}")
        return None


def _build_fallback_photo(w: int, h: int) -> Image.Image:
    card = Image.new("RGBA", (w, h), (22, 24, 28, 255))

    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        (int(w * 0.12), int(h * 0.12), int(w * 0.88), int(h * 0.88)),
        fill=(255, 255, 255, 22),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(radius=36))
    card.alpha_composite(glow)

    if CREST_PATH.exists():
        try:
            crest = Image.open(CREST_PATH).convert("RGBA")
            bbox = crest.getbbox()
            if bbox:
                crest = crest.crop(bbox)
            max_crest_w = int(w * 0.72)
            max_crest_h = int(h * 0.72)
            crest.thumbnail((max_crest_w, max_crest_h), Image.Resampling.LANCZOS)
            cx = (w - crest.width) // 2
            cy = (h - crest.height) // 2
            card.alpha_composite(crest, dest=(cx, cy))
        except Exception as exc:
            print(f"Failed to render crest fallback: {exc}")
    return card


def _draw_rounded_photo(
    canvas: Image.Image,
    photo: Image.Image | None,
    box: tuple[int, int, int, int],
    radius: int = PHOTO_RADIUS,
    border_width: int = PHOTO_BORDER_WIDTH,
) -> None:
    x0, y0, x1, y1 = box
    w = x1 - x0
    h = y1 - y0

    shadow_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow_layer)
    shadow_draw.rounded_rectangle(
        (x0 - 4, y0 + 4, x1 + 4, y1 + 12),
        radius=radius + 2,
        fill=(0, 0, 0, 175),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=12))
    canvas.alpha_composite(shadow_layer)

    if photo is not None:
        fitted = ImageOps.fit(
            photo,
            (w, h),
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.12),
        ).convert("RGBA")
    else:
        fitted = _build_fallback_photo(w, h)

    mask = Image.new("L", (w, h), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((0, 0, w, h), radius=radius, fill=255)

    rounded_photo = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    rounded_photo.paste(fitted, (0, 0), mask=mask)
    canvas.alpha_composite(rounded_photo, dest=(x0, y0))

    overlay = ImageDraw.Draw(canvas)
    overlay.rounded_rectangle(
        (x0, y0, x1, y1),
        radius=radius,
        outline=(255, 255, 255, 220),
        width=border_width,
    )


def _wrap_headline(
    draw: ImageDraw.ImageDraw,
    text: str,
    max_width: int,
    max_height: int,
    max_lines: int = HEADLINE_MAX_LINES,
) -> tuple[list[str], ImageFont.FreeTypeFont | ImageFont.ImageFont, int]:
    words = text.split()
    if not words:
        font = _load_font(HEADLINE_MAX_FONT)
        return ["CLUB NEWS"], font, 16

    for font_size in range(HEADLINE_MAX_FONT, HEADLINE_SINGLE_LINE_MIN_FONT - 1, -1):
        font = _load_font(font_size)
        bbox = draw.textbbox((0, 0), text, font=font)
        line_w = bbox[2] - bbox[0]
        line_h = bbox[3] - bbox[1]
        if line_w <= max_width and line_h <= max_height:
            return [text], font, 0

    for font_size in range(HEADLINE_MAX_FONT, HEADLINE_MIN_FONT - 1, -1):
        font = _load_font(font_size)
        line_spacing = max(10, int(font_size * 0.22))
        lines: list[str] = []
        current = ""

        for word in words:
            candidate = f"{current} {word}".strip()
            bbox = draw.textbbox((0, 0), candidate, font=font)
            if (bbox[2] - bbox[0]) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word

        if current:
            lines.append(current)

        if len(lines) <= max_lines and " ".join(lines) == text:
            line_heights = [
                draw.textbbox((0, 0), line, font=font)[3]
                - draw.textbbox((0, 0), line, font=font)[1]
                for line in lines
            ]
            total_h = sum(line_heights) + line_spacing * max(0, len(lines) - 1)
            if total_h <= max_height:
                return lines, font, line_spacing

    font = _load_font(HEADLINE_MIN_FONT)
    line_spacing = max(10, int(HEADLINE_MIN_FONT * 0.22))
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
            if len(lines) == max_lines:
                break

    if len(lines) < max_lines and current:
        lines.append(current)

    if len(lines) > max_lines:
        lines = lines[:max_lines]

    last = lines[-1]
    while (
        last
        and (
            draw.textbbox((0, 0), last, font=font)[2]
            - draw.textbbox((0, 0), last, font=font)[0]
        )
        > max_width
    ):
        last = last[:-1].rstrip()
    if last and not last.endswith("…"):
        trimmed = last
        while (
            trimmed
            and (
                draw.textbbox((0, 0), f"{trimmed}…", font=font)[2]
                - draw.textbbox((0, 0), f"{trimmed}…", font=font)[0]
            )
            > max_width
        ):
            trimmed = trimmed[:-1].rstrip()
        last = f"{trimmed}…" if trimmed else "…"
    lines[-1] = last

    return lines, font, line_spacing


def _draw_headline(
    canvas: Image.Image,
    headline: str,
    box: tuple[int, int, int, int] = HEADLINE_BOX,
) -> None:
    x0, y0, x1, y1 = box
    max_width = x1 - x0
    max_height = y1 - y0
    text = _clean_headline(headline)

    temp_draw = ImageDraw.Draw(canvas)
    lines, font, line_spacing = _wrap_headline(temp_draw, text, max_width, max_height)
    print(
        f"Headline lines={len(lines)} font_size={getattr(font, 'size', 'default')} "
        f"box={box}"
    )

    metrics = []
    for line in lines:
        bbox = temp_draw.textbbox((0, 0), line, font=font)
        w = bbox[2] - bbox[0]
        h = bbox[3] - bbox[1]
        metrics.append((line, w, h, bbox[0], bbox[1]))

    total_height = sum(m[2] for m in metrics) + line_spacing * max(0, len(metrics) - 1)
    start_y = y0 + max(0, (max_height - total_height) // 2)

    pad_x = 28
    pad_y = 12
    max_line_w = max((m[1] for m in metrics), default=0)
    bg_left = max(24, (1080 - max_line_w) // 2 - pad_x)
    bg_right = min(1056, (1080 + max_line_w) // 2 + pad_x)
    bg_top = max(y0 - 6, start_y - pad_y)
    bg_bottom = min(y1 + 6, start_y + total_height + pad_y)

    backing = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    backing_draw = ImageDraw.Draw(backing)
    backing_draw.rounded_rectangle(
        (bg_left, bg_top, bg_right, bg_bottom),
        radius=14,
        fill=(12, 13, 16, 170),
    )
    canvas.alpha_composite(backing)

    draw = ImageDraw.Draw(canvas)
    cur_y = start_y
    stroke_w = max(2, int(getattr(font, "size", 48) * 0.05))

    for line, w, h, bx0, by0 in metrics:
        draw_x = (1080 - w) // 2 - bx0
        draw_y = cur_y - by0
        draw.text(
            (draw_x, draw_y),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=stroke_w,
            stroke_fill=(10, 10, 12, 230),
        )
        cur_y += h + line_spacing


def generate_news_graphic(
    headline: str,
    image_url: str | None = None,
    output_path: Path | None = None,
) -> Path:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    target_path = output_path or (OUTPUT_DIR / "news_preview.png")

    photo = _download_image(image_url) if image_url else None

    if photo is not None:
        aspect = photo.width / photo.height if photo.height else 0.0
        cutout = _looks_like_cutout(photo)
        ready = is_instagram_ready_graphic(photo)
        print(
            f"Graphic check: size={photo.width}x{photo.height}, "
            f"aspect={aspect:.3f}, cutout={cutout}, suitable_for_social={ready}"
        )
        if ready:
            print(
                f"Using existing suitable graphic directly "
                f"({photo.width}x{photo.height}), skipping news_frame.png"
            )
            photo.save(target_path, format="PNG", optimize=True)
            return target_path

    if not FRAME_PATH.exists():
        raise FileNotFoundError(f"Missing template frame: {FRAME_PATH}")

    print(f"Rendering template graphic with PHOTO_BOX={PHOTO_BOX}")
    frame = Image.open(FRAME_PATH).convert("RGBA")
    if frame.size != CANVAS_SIZE:
        frame = frame.resize(CANVAS_SIZE, Image.Resampling.LANCZOS)

    _draw_rounded_photo(frame, photo, PHOTO_BOX)
    _draw_headline(frame, headline, HEADLINE_BOX)

    final_img = frame.convert("RGB")
    final_img.save(target_path, format="PNG", optimize=True)
    return target_path


if __name__ == "__main__":
    sample_headline = os.getenv(
        "TEST_HEADLINE",
        "DEBUT FOR AARON FRASER",
    )
    sample_img = os.getenv("TEST_IMAGE_URL") or None
    out = generate_news_graphic(sample_headline, image_url=sample_img)
    print(f"Saved graphic to {out}")

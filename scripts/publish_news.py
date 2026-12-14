from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import boto3
import requests
from botocore.client import Config

from fetch_news import NewsArticle, STATE_FILE, get_new_articles
from generate_news_graphic import OUTPUT_DIR, generate_news_graphic

GRAPH_API_VERSION = "v21.0"
GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"


def to_unicode_bold(text: str) -> str:
    """Convert ASCII letters and digits to Unicode Mathematical Sans-Serif Bold."""
    converted: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0x41 <= code <= 0x5A:  # A-Z
            converted.append(chr(0x1D5D4 + (code - 0x41)))
        elif 0x61 <= code <= 0x7A:  # a-z
            converted.append(chr(0x1D5EE + (code - 0x61)))
        elif 0x30 <= code <= 0x39:  # 0-9
            converted.append(chr(0x1D7EC + (code - 0x30)))
        else:
            converted.append(ch)
    return "".join(converted)


def build_caption(article: NewsArticle) -> str:
    """Format caption with plain headline, bold headline + first sentence, and first-comment note."""
    headline = re.sub(r"\s+", " ", (article.headline or "")).strip()
    first_sentence = re.sub(r"\s+", " ", (article.summary or "")).strip()

    # Strip any accidental URLs or hashtags from the body text
    first_sentence = re.sub(r"https?://\S+", "", first_sentence).strip()
    first_sentence = re.sub(r"#\S+", "", first_sentence).strip()
    first_sentence = re.sub(r"\s+", " ", first_sentence).strip()

    bold_headline = to_unicode_bold(headline)

    if first_sentence and first_sentence.lower() != headline.lower():
        lead_line = f"{bold_headline} {first_sentence}".strip()
    else:
        lead_line = bold_headline

    return f"{headline}\n{lead_line}\nLink to news item in first comment".strip()


def upload_to_r2(local_path: Path, object_key: str) -> str:
    endpoint = os.environ["R2_ENDPOINT"].strip()
    access_key = os.environ["R2_ACCESS_KEY_ID"].strip()
    secret_key = os.environ["R2_SECRET_ACCESS_KEY"].strip()
    bucket = os.environ["R2_BUCKET"].strip()
    public_base = os.environ["R2_PUBLIC_BASE_URL"].strip().rstrip("/")

    s3 = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(signature_version="s3v4"),
        region_name="auto",
    )
    s3.upload_file(
        str(local_path),
        bucket,
        object_key,
        ExtraArgs={"ContentType": "image/png", "CacheControl": "public, max-age=3600"},
    )
    return f"{public_base}/{object_key}"


def publish_to_instagram(
    ig_user_id: str,
    access_token: str,
    image_url: str,
    caption: str,
    article_url: str,
) -> str:
    create_resp = requests.post(
        f"{GRAPH_BASE_URL}/{ig_user_id}/media",
        data={
            "image_url": image_url,
            "caption": caption,
            "access_token": access_token,
        },
        timeout=30,
    )
    create_resp.raise_for_status()
    creation_id = create_resp.json()["id"]

    for _ in range(10):
        status_resp = requests.get(
            f"{GRAPH_BASE_URL}/{creation_id}",
            params={"fields": "status_code", "access_token": access_token},
            timeout=15,
        )
        status_resp.raise_for_status()
        status = status_resp.json().get("status_code")
        if status == "FINISHED":
            break
        if status == "ERROR":
            raise RuntimeError(f"Instagram media container failed: {status_resp.text}")
        time.sleep(2)

    pub_resp = requests.post(
        f"{GRAPH_BASE_URL}/{ig_user_id}/media_publish",
        data={
            "creation_id": creation_id,
            "access_token": access_token,
        },
        timeout=30,
    )
    pub_resp.raise_for_status()
    ig_media_id = pub_resp.json()["id"]

    comment_resp = requests.post(
        f"{GRAPH_BASE_URL}/{ig_media_id}/comments",
        data={
            "message": f"Read more: {article_url}",
            "access_token": access_token,
        },
        timeout=30,
    )
    comment_resp.raise_for_status()
    return ig_media_id


def publish_to_facebook(
    fb_page_id: str,
    access_token: str,
    image_url: str,
    caption: str,
    article_url: str,
) -> str:
    photo_resp = requests.post(
        f"{GRAPH_BASE_URL}/{fb_page_id}/photos",
        data={
            "url": image_url,
            "caption": caption,
            "access_token": access_token,
        },
        timeout=30,
    )
    photo_resp.raise_for_status()
    data = photo_resp.json()
    post_id = data.get("post_id") or data.get("id")

    if post_id:
        comment_resp = requests.post(
            f"{GRAPH_BASE_URL}/{post_id}/comments",
            data={
                "message": f"Read more: {article_url}",
                "access_token": access_token,
            },
            timeout=30,
        )
        comment_resp.raise_for_status()

    return str(post_id or "")


def record_posted_article(
    article: NewsArticle,
    ig_media_id: str | None = None,
    state_path: Path = STATE_FILE,
) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if state_path.exists():
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        raw = {"posted": []}

    if isinstance(raw, list):
        entries = raw
        container: dict[str, Any] = {"posted": entries}
    elif isinstance(raw, dict):
        entries = raw.setdefault("posted", [])
        container = raw
    else:
        entries = []
        container = {"posted": entries}

    entries.append(
        {
            "article_id": article.article_id,
            "url": article.url,
            "headline": article.headline,
            "ig_media_id": ig_media_id,
            "published_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    state_path.write_text(
        json.dumps(container, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    dry_run = os.getenv("DRY_RUN", "false").lower() == "true"
    override_url = os.getenv("ARTICLE_URL", "").strip() or None

    articles = get_new_articles(
        article_url_override=override_url,
        ignore_state=dry_run and bool(override_url),
    )

    if not articles:
        print("No new articles found.")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    article = articles[0]
    safe_id = re.sub(r"[^A-Za-z0-9_-]+", "_", article.article_id)
    local_graphic = OUTPUT_DIR / f"news_{safe_id}.png"

    graphic_path = generate_news_graphic(
        headline=article.headline,
        image_url=article.image_url,
        output_path=local_graphic,
    )
    caption = build_caption(article)

    print(f"Article ID: {article.article_id}")
    print(f"Article URL: {article.url}")
    print(f"Graphic: {graphic_path}")
    print("--- Caption ---")
    print(caption)
    print("--- First Comment ---")
    print(f"Read more: {article.url}")

    if dry_run:
        print("DRY_RUN enabled: skipping R2 upload, social publish, and state update.")
        return

    access_token = os.environ["META_ACCESS_TOKEN"].strip()
    ig_user_id = os.environ["IG_USER_ID"].strip()
    fb_page_id = os.getenv("FB_PAGE_ID", "").strip()

    object_key = f"fraserburgh-news/{safe_id}_{int(time.time())}.png"
    public_image_url = upload_to_r2(graphic_path, object_key)

    ig_media_id = publish_to_instagram(
        ig_user_id=ig_user_id,
        access_token=access_token,
        image_url=public_image_url,
        caption=caption,
        article_url=article.url,
    )
    print(f"Published to Instagram (media_id={ig_media_id})")

    if fb_page_id:
        fb_post_id = publish_to_facebook(
            fb_page_id=fb_page_id,
            access_token=access_token,
            image_url=public_image_url,
            caption=caption,
            article_url=article.url,
        )
        print(f"Published to Facebook (post_id={fb_post_id})")

    record_posted_article(article, ig_media_id=ig_media_id)
    print(f"Recorded {article.article_id} in {STATE_FILE}")


if __name__ == "__main__":
    main()

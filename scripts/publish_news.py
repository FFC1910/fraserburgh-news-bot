from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import requests

from fetch_news import fetch_news_items, parse_article_page
from generate_news_graphic import generate_news_graphic

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_FILE = BASE_DIR / "state" / "posted_articles.json"
OUTPUT_DIR = BASE_DIR / "output"
GRAPH_API_BASE = "https://graph.facebook.com/v26.0"


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _load_posted_state(path: Path = STATE_FILE) -> dict[str, Any]:
    if not path.exists():
        return {"posted": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {"posted": data}
        if isinstance(data, dict) and isinstance(data.get("posted"), list):
            return data
    except Exception as exc:
        print(f"Warning: could not read {path}: {exc}")
    return {"posted": []}


def _save_posted_state(state: dict[str, Any], path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _already_posted(state: dict[str, Any], article_id: str | None, article_url: str | None) -> bool:
    for entry in state.get("posted", []):
        if isinstance(entry, dict):
            if article_id and str(entry.get("id", "")) == str(article_id):
                return True
            if article_url and str(entry.get("url", "")) == str(article_url):
                return True
        elif isinstance(entry, str):
            if article_url and entry == article_url:
                return True
            if article_id and entry == str(article_id):
                return True
    return False


def _record_posted_article(
    state: dict[str, Any],
    article_id: str | None,
    article_url: str | None,
    headline: str | None = None,
) -> None:
    if _already_posted(state, article_id, article_url):
        return
    state.setdefault("posted", []).append(
        {
            "id": str(article_id or ""),
            "url": str(article_url or ""),
            "headline": str(headline or ""),
        }
    )


def build_caption(headline: str, summary: str) -> str:
    clean_headline = re.sub(r"\s+", " ", (headline or "").strip())
    clean_summary = re.sub(r"\s+", " ", (summary or "").strip())

    clean_headline = re.sub(r"#\w+", "", clean_headline).strip()
    clean_summary = re.sub(r"#\w+", "", clean_summary).strip()

    parts: list[str] = []
    if clean_headline:
        parts.append(clean_headline)
    if clean_summary:
        parts.append(clean_summary)
    parts.append("Full story in the first comment / on the website.")

    caption = "\n\n".join(parts)
    caption = re.sub(r"(?m)^#\w+.*\n?", "", caption)
    caption = re.sub(r"#\w+", "", caption).strip()
    return caption


def _publish_to_facebook(
    image_path: Path,
    caption: str,
    article_url: str,
    dry_run: bool,
) -> None:
    print(f"Facebook first comment URL: {article_url}")
    if dry_run:
        print("DRY_RUN enabled: skipping Facebook post and first comment.")
        return

    page_id = (os.getenv("FB_PAGE_ID") or "").strip()
    access_token = (os.getenv("FB_PAGE_ACCESS_TOKEN") or "").strip()
    if not page_id or not access_token:
        raise RuntimeError("Missing FB_PAGE_ID or FB_PAGE_ACCESS_TOKEN for live Facebook publish.")

    with image_path.open("rb") as fh:
        photo_resp = requests.post(
            f"{GRAPH_API_BASE}/{page_id}/photos",
            data={
                "caption": caption,
                "access_token": access_token,
            },
            files={"source": (image_path.name, fh, "image/png")},
            timeout=30,
        )
    photo_resp.raise_for_status()
    photo_data = photo_resp.json()

    target_post_id = photo_data.get("post_id") or photo_data.get("id")
    if not target_post_id:
        raise RuntimeError(f"Unexpected Facebook photo response: {photo_data}")

    comment_resp = requests.post(
        f"{GRAPH_API_BASE}/{target_post_id}/comments",
        data={
            "message": article_url,
            "access_token": access_token,
        },
        timeout=30,
    )
    comment_resp.raise_for_status()
    comment_data = comment_resp.json()
    print(f"Published Facebook post {target_post_id} with first comment {comment_data.get('id')}")


def _load_override_article(override_url: str) -> dict[str, Any]:
    article = parse_article_page(override_url)
    if not article.get("url"):
        article["url"] = override_url
    if not article.get("id"):
        match = re.search(r"/news/(\d+)", override_url)
        article["id"] = match.group(1) if match else override_url
    return article


def _output_path_for_article(article: dict[str, Any]) -> Path:
    article_id = str(article.get("id") or "").strip()
    if article_id:
        safe_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", article_id).strip("-")
        if safe_id:
            return OUTPUT_DIR / f"{safe_id}.png"
    slug = re.sub(r"[^a-z0-9]+", "-", str(article.get("headline") or "news").lower()).strip("-")
    return OUTPUT_DIR / f"{slug or 'news'}.png"


def main() -> None:
    dry_run = _env_bool("DRY_RUN", default=True)
    override_url = (
        os.getenv("ARTICLE_URL_OVERRIDE") or os.getenv("TEST_ARTICLE_URL") or ""
    ).strip()

    state = _load_posted_state()

    if override_url:
        print(f"Running explicit override URL (bypassing date cutoff & posted check): {override_url}")
        candidates = [_load_override_article(override_url)]
    else:
        candidates = fetch_news_items()
        candidates = [
            item
            for item in candidates
            if not _already_posted(state, item.get("id"), item.get("url"))
        ]

    if not candidates:
        print("No eligible news items to process.")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    state_changed = False

    for item in candidates:
        article_id = str(item.get("id") or "")
        article_url = str(item.get("url") or override_url or "")
        headline = str(item.get("headline") or "")
        summary = str(item.get("summary") or item.get("body") or "")
        published_date = str(item.get("published_date") or item.get("date") or "")
        image_url = item.get("image_url") or item.get("image")

        graphic_path = _output_path_for_article(item)
        generated = generate_news_graphic(
            headline=headline,
            image_url=image_url,
            output_path=graphic_path,
        )

        caption = build_caption(headline=headline, summary=summary)

        print(f"Prepared article: id={article_id} url={article_url}")
        print(f"Headline: {headline}")
        if published_date:
            print(f"Published date: {published_date}")
        print(f"Graphic path: {generated}")
        print("Caption preview:")
        print(caption)

        _publish_to_facebook(
            image_path=Path(generated),
            caption=caption,
            article_url=article_url,
            dry_run=dry_run,
        )

        if not dry_run:
            _record_posted_article(state, article_id=article_id, article_url=article_url, headline=headline)
            state_changed = True
        else:
            print("DRY_RUN enabled: skipping social publishing and state update.")

    if state_changed and not dry_run:
        _save_posted_state(state)
        print(f"Updated posted state in {STATE_FILE}")


if __name__ == "__main__":
    main()

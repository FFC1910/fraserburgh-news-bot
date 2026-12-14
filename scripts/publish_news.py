from __future__ import annotations

import os
import re
from pathlib import Path
import requests

GRAPH_API_BASE = "https://graph.facebook.com/v26.0"


def build_caption(headline: str, summary: str, article_url: str) -> str:
    clean_headline = re.sub(r"\s+", " ", (headline or "").strip())
    clean_summary = re.sub(r"\s+", " ", (summary or "").strip())
    # Remove any accidental hashtags from headline or summary
    clean_headline = re.sub(r"#\w+", "", clean_headline).strip()
    clean_summary = re.sub(r"#\w+", "", clean_summary).strip()

    parts: list[str] = []
    if clean_headline:
        parts.append(clean_headline)
    if clean_summary:
        parts.append(clean_summary)
    parts.append("Full story in the first comment / on the website.")

    caption = "\n\n".join(parts)
    # Final safety guard to ensure zero hashtags
    caption = re.sub(r"(?m)^#\w+.*\n?", "", caption)
    caption = re.sub(r"#\w+", "", caption).strip()
    return caption


def post_facebook_photo_and_first_comment(
    image_path: Path,
    caption: str,
    article_url: str,
    page_id: str,
    page_access_token: str,
    dry_run: bool = True,
) -> dict[str, str | None]:
    print("Caption preview:")
    print(caption)
    print(f"Facebook first comment URL: {article_url}")

    if dry_run:
        print("DRY_RUN enabled: skipping Facebook post and first comment.")
        return {"post_id": None, "comment_id": None}

    if not page_id or not page_access_token:
        raise RuntimeError("Missing FB_PAGE_ID or FB_PAGE_ACCESS_TOKEN for live publishing.")

    with image_path.open("rb") as fh:
        photo_resp = requests.post(
            f"{GRAPH_API_BASE}/{page_id}/photos",
            data={
                "caption": caption,
                "access_token": page_access_token,
            },
            files={"source": (image_path.name, fh, "image/png")},
            timeout=30,
        )
    photo_resp.raise_for_status()
    photo_data = photo_resp.json()

    # Meta returns either `post_id` ("{page_id}_{post_id}") or `id` (photo node ID)
    target_post_id = photo_data.get("post_id") or photo_data.get("id")
    if not target_post_id:
        raise RuntimeError(f"Unexpected Facebook photo response: {photo_data}")

    comment_resp = requests.post(
        f"{GRAPH_API_BASE}/{target_post_id}/comments",
        data={
            "message": article_url,
            "access_token": page_access_token,
        },
        timeout=30,
    )
    comment_resp.raise_for_status()
    comment_data = comment_resp.json()

    return {
        "post_id": target_post_id,
        "comment_id": comment_data.get("id"),
    }

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from fetch_news import (
    BASE_URL,
    NEWS_INDEX_URL,
    STATE_FILE,
    discover_news_urls,
    extract_article_id,
    fetch_html,
)


def _discover_index_pages(first_url: str, html: str) -> list[str]:
    """Collect any pagination URLs under /news so older items beyond page 1 aren't missed."""
    soup = BeautifulSoup(html, "html.parser")
    pages: list[str] = [first_url]
    seen: set[str] = {first_url}

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        full_url = urljoin(BASE_URL, href)
        parsed = urlparse(full_url)
        if parsed.netloc and "thebroch.online" not in parsed.netloc:
            continue
        if parsed.path.rstrip("/") == "/news" and parsed.query:
            clean = (
                f"{parsed.scheme or 'https'}://"
                f"{parsed.netloc or 'www.thebroch.online'}"
                f"{parsed.path}?{parsed.query}"
            )
            if clean not in seen:
                seen.add(clean)
                pages.append(clean)
    return pages


def seed_existing_articles(
    state_path: Path = STATE_FILE,
    per_page_limit: int = 500,
) -> tuple[int, int]:
    state_path.parent.mkdir(parents=True, exist_ok=True)

    if state_path.exists():
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        raw = {"posted": []}

    if isinstance(raw, dict):
        container: dict[str, Any] = raw
        entries: list[dict[str, Any]] = container.setdefault("posted", [])
    elif isinstance(raw, list):
        entries = raw
        container = {"posted": entries}
    else:
        entries = []
        container = {"posted": entries}

    known_keys: set[str] = set()
    for item in entries:
        if isinstance(item, dict):
            if item.get("article_id"):
                known_keys.add(str(item["article_id"]).strip())
            if item.get("url"):
                known_keys.add(str(item["url"]).strip().rstrip("/"))

    final_index_url, index_html = fetch_html(NEWS_INDEX_URL)
    index_pages = _discover_index_pages(final_index_url, index_html)

    discovered_urls: list[str] = []
    seen_urls: set[str] = set()

    for page_url in index_pages:
        _, page_html = (
            (final_index_url, index_html)
            if page_url == final_index_url
            else fetch_html(page_url)
        )
        for u in discover_news_urls(page_html, limit=per_page_limit):
            norm = u.rstrip("/")
            if norm not in seen_urls:
                seen_urls.add(norm)
                discovered_urls.append(norm)

    added = 0
    now_iso = datetime.now(timezone.utc).isoformat()

    for url in discovered_urls:
        art_id = extract_article_id(url)
        if art_id in known_keys or url in known_keys:
            continue

        entries.append(
            {
                "article_id": art_id,
                "url": url,
                "headline": "",
                "ig_media_id": None,
                "published_at": now_iso,
                "seeded": True,
            }
        )
        known_keys.add(art_id)
        known_keys.add(url)
        added += 1

    state_path.write_text(
        json.dumps(container, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return added, len(discovered_urls)


if __name__ == "__main__":
    added_count, total_found = seed_existing_articles()
    print(
        f"Discovered {total_found} article URLs across news index; "
        f"added {added_count} new seed entries to {STATE_FILE}."
    )

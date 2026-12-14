from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://thebroch.online"
NEWS_INDEX_URL = f"{BASE_URL}/news"
STATE_FILE = Path("state/posted_articles.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; FraserburghFCNewsBot/1.0; +https://thebroch.online)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


@dataclass
class NewsArticle:
    article_id: str
    url: str
    headline: str
    summary: str
    image_url: str | None


def load_posted_state(state_path: Path = STATE_FILE) -> set[str]:
    if not state_path.exists():
        return set()

    raw = json.loads(state_path.read_text(encoding="utf-8"))
    posted_ids: set[str] = set()

    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                posted_ids.add(item.strip())
            elif isinstance(item, dict):
                for key in ("article_id", "id", "url"):
                    if item.get(key):
                        posted_ids.add(str(item[key]).strip())
    elif isinstance(raw, dict):
        items = raw.get("posted") or raw.get("articles") or []
        if isinstance(items, list):
            for item in items:
                if isinstance(item, str):
                    posted_ids.add(item.strip())
                elif isinstance(item, dict):
                    for key in ("article_id", "id", "url"):
                        if item.get(key):
                            posted_ids.add(str(item[key]).strip())
        for key, val in raw.items():
            if key not in ("posted", "articles") and val:
                posted_ids.add(str(key).strip())

    return posted_ids


def extract_article_id(url: str) -> str:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.split("/") if p]
    if "news" in parts:
        idx = parts.index("news")
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return parts[-1] if parts else url


def fetch_html(url: str, timeout: int = 20) -> str:
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def discover_news_urls(index_html: str, limit: int = 10) -> list[str]:
    soup = BeautifulSoup(index_html, "html.parser")
    found: list[str] = []
    seen: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        full_url = urljoin(BASE_URL, href)
        parsed = urlparse(full_url)

        if parsed.netloc and "thebroch.online" not in parsed.netloc:
            continue

        if re.search(r"/news/[^/?#]+/?$", parsed.path):
            clean_url = f"{BASE_URL}{parsed.path.rstrip('/')}"
            if clean_url not in seen:
                seen.add(clean_url)
                found.append(clean_url)
                if len(found) >= limit:
                    break

    return found


def _clean_text(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def parse_article_page(url: str, html: str) -> NewsArticle:
    soup = BeautifulSoup(html, "html.parser")
    article_id = extract_article_id(url)

    # Headline: prefer h1, fallback to og:title or <title>
    headline = ""
    h1 = soup.find("h1")
    if h1:
        headline = _clean_text(h1.get_text(" ", strip=True))
    if not headline:
        og_title = soup.find("meta", property="og:title")
        if og_title and og_title.get("content"):
            headline = _clean_text(og_title["content"])
    if not headline and soup.title:
        headline = _clean_text(soup.title.get_text(" ", strip=True))
    headline = re.sub(r"\s*[|\-–—]\s*(Fraserburgh FC|The Broch).*$", "", headline, flags=re.I).strip()

    # Summary: prefer og:description, meta description, or first substantial paragraph
    summary = ""
    for attrs in (
        {"property": "og:description"},
        {"name": "description"},
    ):
        meta = soup.find("meta", attrs=attrs)
        if meta and meta.get("content"):
            summary = _clean_text(meta["content"])
            break

    if not summary:
        container = soup.find("article") or soup.find("main") or soup
        for p in container.find_all("p"):
            txt = _clean_text(p.get_text(" ", strip=True))
            if len(txt) >= 40:
                summary = txt
                break

    # Article image: prefer og:image, fallback to first article/main <img>
    image_url: str | None = None
    og_img = soup.find("meta", property="og:image")
    if og_img and og_img.get("content"):
        image_url = urljoin(url, og_img["content"].strip())

    if not image_url:
        container = soup.find("article") or soup.find("main") or soup
        for img in container.find_all("img", src=True):
            src = img["src"].strip()
            if not src or src.startswith("data:"):
                continue
            lower_src = src.lower()
            if any(skip in lower_src for skip in ("crest", "logo", "icon", "sponsor", "score")):
                continue
            image_url = urljoin(url, src)
            break

    return NewsArticle(
        article_id=article_id,
        url=url,
        headline=headline or f"Club News #{article_id}",
        summary=summary,
        image_url=image_url,
    )


def get_new_articles(
    article_url_override: str | None = None,
    state_path: Path = STATE_FILE,
    ignore_state: bool = False,
) -> list[NewsArticle]:
    posted = set() if ignore_state else load_posted_state(state_path)

    if article_url_override:
        urls = [article_url_override.strip()]
    else:
        index_html = fetch_html(NEWS_INDEX_URL)
        urls = discover_news_urls(index_html)

    articles: list[NewsArticle] = []
    for url in urls:
        art_id = extract_article_id(url)
        if not article_url_override and (art_id in posted or url in posted):
            continue
        html = fetch_html(url)
        article = parse_article_page(url, html)
        if not article_url_override and (
            article.article_id in posted or article.url in posted
        ):
            continue
        articles.append(article)

    return articles


def main() -> None:
    override_url = os.getenv("ARTICLE_URL", "").strip() or None
    dry_run = os.getenv("DRY_RUN", "false").lower() == "true"

    items = get_new_articles(
        article_url_override=override_url,
        ignore_state=dry_run and bool(override_url),
    )
    payload: list[dict[str, Any]] = [asdict(item) for item in items]
    print(json.dumps(payload, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

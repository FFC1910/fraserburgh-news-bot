from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.thebroch.online"
NEWS_INDEX_URL = f"{BASE_URL}/news"
STATE_FILE = Path("state/posted_articles.json")

MIN_PUBLISH_DATE = date(2026, 12, 14)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Referer": f"{BASE_URL}/",
}

_ORDINAL_RE = re.compile(r"\b(\d{1,2})(st|nd|rd|th)\b", re.IGNORECASE)
_DATE_PATTERNS = (
    re.compile(
        r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)?\s*"
        r"(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|"
        r"September|October|November|December)\s+\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)?\s*"
        r"(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
    re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b"),
)


@dataclass
class NewsArticle:
    article_id: str
    url: str
    headline: str
    summary: str
    image_url: str | None = None
    published_date: date | None = None


def fetch_html(url: str, timeout: int = 20) -> tuple[str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or resp.encoding or "utf-8"
    return str(resp.url), resp.text


def extract_article_id(url: str) -> str:
    parsed = urlparse(url)
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if not parts:
        return url.strip().rstrip("/")
    if len(parts) >= 2 and parts[0].lower() == "news":
        return parts[1].strip()
    return parts[-1].strip()


def _parse_date_string(raw_text: str) -> date | None:
    if not raw_text:
        return None
    cleaned = _ORDINAL_RE.sub(r"\1", raw_text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    for pattern in _DATE_PATTERNS:
        match = pattern.search(cleaned)
        if not match:
            continue
        candidate = match.group(1).strip()
        for fmt in ("%d %B %Y", "%d %b %Y", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def extract_article_date(html: str) -> date | None:
    """Extract the article date from #ListPageContent .headercaption, with fallback."""
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    caption = soup.select_one("#ListPageContent .headercaption, .headercaption")
    if caption:
        parsed = _parse_date_string(caption.get_text(" ", strip=True))
        if parsed:
            return parsed
    return _parse_date_string(soup.get_text(" ", strip=True))


def should_skip_for_cutoff(
    html: str,
    url: str = "",
    cutoff: date = MIN_PUBLISH_DATE,
) -> bool:
    """Return True if a date is found and strictly earlier than MIN_PUBLISH_DATE."""
    parsed = extract_article_date(html)
    if parsed is not None and parsed < cutoff:
        print(
            f"Skipping pre-cutoff article ({parsed.isoformat()} < {cutoff.isoformat()}): {url}"
        )
        return True
    return False


def discover_news_urls(html: str, limit: int = 20) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    seen: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith("#") or href.startswith("javascript:"):
            continue
        full_url = urljoin(BASE_URL, href)
        parsed = urlparse(full_url)
        if parsed.netloc and "thebroch.online" not in parsed.netloc:
            continue
        path = parsed.path.rstrip("/")
        if re.match(r"^/news/\d+(?:/[^/?#]+)?$", path, flags=re.IGNORECASE):
            clean_url = f"{BASE_URL}{path}"
            if clean_url not in seen:
                seen.add(clean_url)
                urls.append(clean_url)
                if len(urls) >= limit:
                    break
    return urls


def _derive_headline_from_slug(page_url: str, fallback_title: str = "") -> str:
    path = urlparse(page_url).path.rstrip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 3 and parts[0].lower() == "news":
        slug = re.sub(r"[-_]+", " ", parts[-1]).strip()
        if slug and not slug.isdigit():
            return slug.title()
    return fallback_title or "Club News"


def _extract_headline_and_summary(
    soup: BeautifulSoup, fallback_title: str = "", page_url: str = ""
) -> tuple[str, str]:
    headline = ""
    container = soup.select_one("#ListPageContent") or soup

    for selector in (
        ".headertitle",
        "h1",
        "h2",
        "h3",
        ".panel-heading",
        ".article-title",
    ):
        el = container.select_one(selector)
        if el:
            txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
            if txt and txt.lower() not in {"news", "home > news", "the broch online"}:
                headline = txt
                break

    if not headline:
        headline = _derive_headline_from_slug(page_url, fallback_title=fallback_title)

    paragraphs: list[str] = []
    for p in container.find_all("p"):
        txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        if len(txt) >= 25:
            paragraphs.append(txt)

    if not paragraphs:
        panel_body = container.select_one(".panel-body") or container
        for line in panel_body.get_text("\n", strip=True).splitlines():
            clean_line = re.sub(r"\s+", " ", line).strip()
            if len(clean_line) >= 35 and not clean_line.lower().startswith("news item "):
                paragraphs.append(clean_line)

    summary = " ".join(paragraphs[:2]).strip()
    return headline, summary


def _resolve_image_url(src: str, page_url: str) -> str:
    cleaned = src.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme in {"http", "https"}:
        base_resolved = cleaned
    elif cleaned.startswith("/"):
        base_resolved = urljoin(f"{BASE_URL}/", cleaned)
    else:
        # Site assets like "img/thebroch/..." live under the site root, not /news/<id>/
        base_resolved = urljoin(f"{BASE_URL}/", cleaned.lstrip("/"))

    parts = urlparse(base_resolved)
    encoded_path = quote(parts.path, safe="/%")
    return parts._replace(path=encoded_path).geturl()


def _extract_candidate_image(soup: BeautifulSoup, page_url: str) -> str | None:
    container = (
        soup.select_one("#ListPageContent .panel-body")
        or soup.select_one("#ListPageContent")
        or soup
    )
    for img in container.find_all("img", src=True):
        src = img["src"].strip()
        if not src:
            continue
        low = src.lower()
        if any(
            skip in low
            for skip in ("teamexpertsmall", "statcounter", "pixel", "spacer")
        ):
            continue
        return _resolve_image_url(src, page_url)
    return None


def parse_article(url: str, html: str | None = None) -> NewsArticle:
    final_url = url
    page_html = html
    if page_html is None:
        final_url, page_html = fetch_html(url)

    soup = BeautifulSoup(page_html, "html.parser")
    article_id = extract_article_id(final_url)
    published_date = extract_article_date(page_html)
    headline, summary = _extract_headline_and_summary(
        soup, fallback_title=article_id, page_url=final_url
    )
    image_url = _extract_candidate_image(soup, final_url)

    return NewsArticle(
        article_id=article_id,
        url=final_url,
        headline=headline,
        summary=summary,
        image_url=image_url,
        published_date=published_date,
    )


def load_posted_state(state_path: Path = STATE_FILE) -> tuple[set[str], set[str]]:
    known_ids: set[str] = set()
    known_urls: set[str] = set()

    if not state_path.exists():
        return known_ids, known_urls

    raw: Any = json.loads(state_path.read_text(encoding="utf-8"))
    entries = (
        raw.get("posted", [])
        if isinstance(raw, dict)
        else (raw if isinstance(raw, list) else [])
    )

    for item in entries:
        if isinstance(item, dict):
            if item.get("article_id"):
                known_ids.add(str(item["article_id"]).strip())
            if item.get("url"):
                known_urls.add(str(item["url"]).strip().rstrip("/"))
        elif isinstance(item, str):
            known_urls.add(item.strip().rstrip("/"))

    return known_ids, known_urls


def get_new_articles(
    state_path: Path = STATE_FILE,
    limit: int = 10,
    cutoff: date = MIN_PUBLISH_DATE,
    article_url_override: str | None = None,
    ignore_state: bool = False,
    ignore_cutoff: bool = False,
) -> list[NewsArticle]:
    known_ids, known_urls = (
        (set(), set()) if ignore_state else load_posted_state(state_path)
    )

    if article_url_override and article_url_override.strip():
        override_url = article_url_override.strip().rstrip("/")
        final_url, article_html = fetch_html(override_url)
        if not ignore_cutoff and should_skip_for_cutoff(
            article_html, url=final_url, cutoff=cutoff
        ):
            return []
        article = parse_article(final_url, html=article_html)
        return [article]

    index_url, index_html = fetch_html(NEWS_INDEX_URL)
    candidate_urls = discover_news_urls(index_html, limit=limit * 2)

    new_articles: list[NewsArticle] = []
    seen_batch: set[str] = set()

    for url in candidate_urls:
        norm_url = url.rstrip("/")
        art_id = extract_article_id(norm_url)
        if norm_url in seen_batch or art_id in seen_batch:
            continue
        seen_batch.add(norm_url)
        seen_batch.add(art_id)

        if not ignore_state and (art_id in known_ids or norm_url in known_urls):
            continue

        try:
            final_url, article_html = fetch_html(norm_url)
        except Exception as exc:
            print(f"Failed to fetch article '{norm_url}': {exc}")
            continue

        if not ignore_cutoff and should_skip_for_cutoff(
            article_html, url=final_url, cutoff=cutoff
        ):
            continue

        article = parse_article(final_url, html=article_html)
        if not ignore_state and (
            article.article_id in known_ids or article.url.rstrip("/") in known_urls
        ):
            continue

        new_articles.append(article)
        if len(new_articles) >= limit:
            break

    return new_articles

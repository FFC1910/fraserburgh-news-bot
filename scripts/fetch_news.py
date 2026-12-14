from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_FILE = BASE_DIR / "state" / "posted_articles.json"

BASE_URL = "https://www.thebroch.online"
NEWS_INDEX_URL = "https://www.thebroch.online/news/1002"
CUTOFF_DATE = datetime(2026, 12, 14, tzinfo=timezone.utc)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": f"{BASE_URL}/",
}


def fetch_html(url: str, timeout: int = 20) -> tuple[str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return str(resp.url), resp.text


def extract_article_id(url: str) -> str:
    match = re.search(r"/news/(\d+)(?:/([^/?#]+))?", url or "")
    if match:
        news_section, slug = match.group(1), match.group(2)
        return f"{news_section}/{slug}" if slug else news_section
    return (url or "").strip().rstrip("/")


def discover_news_urls(html: str, limit: int = 500) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    found: list[str] = []
    seen: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        full_url = urljoin(BASE_URL, href)
        parsed = urlparse(full_url)
        if parsed.netloc and "thebroch.online" not in parsed.netloc:
            continue
        path = parsed.path.rstrip("/")
        if re.match(r"^/news/\d+/[^/]+$", path):
            clean = f"https://www.thebroch.online{path}"
            if clean not in seen:
                seen.add(clean)
                found.append(clean)
                if len(found) >= limit:
                    break

    return found


def _resolve_broch_asset_url(raw: str, page_url: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith(("http://", "https://")):
        resolved = cleaned
    elif cleaned.startswith("/"):
        resolved = urljoin(BASE_URL, cleaned)
    elif cleaned.startswith(("img/", "images/", "media/", "uploads/")):
        resolved = urljoin(f"{BASE_URL}/", cleaned)
    else:
        resolved = urljoin(page_url, cleaned)
    return quote(resolved, safe=":/%?&=#@!$'()*+,;")


def _url_exists(url: str) -> bool:
    try:
        resp = requests.head(url, headers=HEADERS, timeout=10, allow_redirects=True)
        if resp.status_code == 200:
            return True
        if resp.status_code in (403, 405):
            get_resp = requests.get(url, headers=HEADERS, timeout=10, stream=True)
            ok = get_resp.status_code == 200
            get_resp.close()
            return ok
    except Exception:
        return False
    return False


def _extract_image_from_soup(soup: BeautifulSoup, page_url: str) -> str | None:
    container = soup.select_one("#ListPageContent") or soup
    candidates: list[str] = []

    for scope in (container, soup):
        for img in scope.select("img"):
            for attr in ("src", "data-src", "data-lazy-src", "data-original"):
                raw = (img.get(attr) or "").strip()
                if not raw or raw.startswith("data:"):
                    continue
                resolved = _resolve_broch_asset_url(raw, page_url)
                low = resolved.lower()
                if any(
                    bad in low
                    for bad in (
                        "ffc%20logo",
                        "ffc logo",
                        "ffc-logo",
                        "ffc_logo",
                        "/images/",
                        "sponsor",
                        "score-logo",
                        "score_logo",
                        "favicon",
                        "apple-touch-icon",
                        "sprite",
                        "team-group",
                    )
                ):
                    continue
                if resolved not in candidates:
                    candidates.append(resolved)

        for el in scope.select("[style*='background']"):
            style = el.get("style") or ""
            match = re.search(r"url\(['\"]?([^'\")]+)['\"]?\)", style, re.IGNORECASE)
            if match:
                resolved = _resolve_broch_asset_url(match.group(1).strip(), page_url)
                if resolved not in candidates:
                    candidates.append(resolved)

    # Prefer full-size images over /tn/ thumbnails when both are available
    expanded: list[str] = []
    for u in candidates:
        if "/tn/" in u.lower():
            full_candidate = re.sub(r"/tn/", "/", u, flags=re.IGNORECASE)
            if (
                full_candidate not in candidates
                and full_candidate not in expanded
                and _url_exists(full_candidate)
            ):
                expanded.append(full_candidate)
        if u not in expanded:
            expanded.append(u)

    expanded.sort(key=lambda u: "/tn/" in u.lower())

    print(f"fetch_news image candidates for {page_url}: {expanded}")
    return expanded[0] if expanded else None


def _parse_date_text(text: str) -> datetime | None:
    cleaned = re.sub(r"\b(\d+)(st|nd|rd|th)\b", r"\1", text or "", flags=re.IGNORECASE)
    cleaned = re.sub(
        r"^(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\s+",
        "",
        cleaned.strip(),
        flags=re.IGNORECASE,
    )
    for fmt in (
        "%d %B %Y",
        "%d %b %Y",
        "%B %d %Y",
        "%b %d %Y",
        "%d/%m/%Y",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(cleaned.strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def parse_article_page(url: str) -> dict[str, Any]:
    final_url, html = fetch_html(url)
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("#ListPageContent") or soup

    caption_el = container.select_one(".headercaption") or soup.select_one(".headercaption")
    published_date = caption_el.get_text(" ", strip=True) if caption_el else ""

    headline = ""
    for scope in (container, soup):
        for selector in ("h1", "h2", ".news-title", ".article-title", "strong", "b"):
            for el in scope.select(selector):
                txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()
                if txt and txt.lower() not in {"edit", "view", "club news", "back the broch"}:
                    headline = txt
                    break
            if headline:
                break
        if headline:
            break

    if not headline:
        match = re.search(r"/news/\d+/([^/?#]+)", final_url)
        if match:
            headline = match.group(1).replace("-", " ").title()

    paragraphs = [
        re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
        for p in container.select("p")
    ]
    paragraphs = [
        p
        for p in paragraphs
        if p
        and p.lower() not in {"edit", "view"}
        and not re.match(
            r"^(sunday|monday|tuesday|wednesday|thursday|friday|saturday)\b",
            p.lower(),
        )
    ]
    summary = paragraphs[0] if paragraphs else ""
    image_url = _extract_image_from_soup(soup, final_url)

    return {
        "id": extract_article_id(final_url),
        "url": final_url,
        "headline": headline,
        "summary": summary,
        "published_date": published_date,
        "image_url": image_url,
    }


def fetch_news_items(limit: int = 20) -> list[dict[str, Any]]:
    final_index_url, index_html = fetch_html(NEWS_INDEX_URL)
    urls = discover_news_urls(index_html, limit=limit)
    items: list[dict[str, Any]] = []

    for article_url in urls:
        parsed = parse_article_page(article_url)
        dt = _parse_date_text(parsed.get("published_date", ""))
        if dt is not None and dt < CUTOFF_DATE:
            continue
        items.append(parsed)

    return items

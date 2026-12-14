from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://www.thebroch.online"
NEWS_INDEX_URL = f"{BASE_URL}/news"
STATE_FILE = Path("state/posted_articles.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

SITE_TITLE_NOISE = {
    "the broch online",
    "fraserburgh fc",
    "fraserburgh football club",
    "the broch",
    "club news",
    "news",
}

ABBREVIATIONS = (
    "fc.",
    "st.",
    "mr.",
    "mrs.",
    "ms.",
    "dr.",
    "no.",
    "vs.",
    "u.k.",
    "u.s.",
)

SKIP_IMAGE_TOKENS = (
    "crest",
    "badge",
    "logo",
    "icon",
    "favicon",
    "sponsor",
    "score",
    "avatar",
    "sprite",
)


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


def fetch_html(url: str, timeout: int = 20) -> tuple[str, str]:
    resp = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
    resp.raise_for_status()
    return resp.url, resp.text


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

        if re.search(r"/news/[^/?#]+(?:/[^/?#]+)?/?$", parsed.path):
            clean_url = (
                f"{parsed.scheme or 'https'}://"
                f"{parsed.netloc or 'www.thebroch.online'}"
                f"{parsed.path.rstrip('/')}"
            )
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


def _is_generic_site_title(text: str) -> bool:
    return text.strip().lower() in SITE_TITLE_NOISE


def _clean_article_headline(raw_title: str, article_id: str) -> str:
    title = re.sub(r"\s+", " ", (raw_title or "")).strip()
    title = re.sub(
        r"^\s*The Broch Online\s*[-–—|:]\s*",
        "",
        title,
        flags=re.I,
    ).strip()
    title = re.sub(
        r"\s*[-–—|:]\s*(?:News|The Broch Online|The Broch|Fraserburgh FC)\s*$",
        "",
        title,
        flags=re.I,
    ).strip()
    if not title or title.lower() in SITE_TITLE_NOISE:
        return f"Club News #{article_id}"
    return title


def extract_first_sentence(text: str, max_chars: int = 280) -> str:
    """Extract the first complete sentence from article text without splitting abbreviations."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return ""

    for idx, ch in enumerate(cleaned):
        if ch not in ".!?":
            continue

        next_idx = idx + 1
        while next_idx < len(cleaned) and cleaned[next_idx] in ".!?\"')]}":
            next_idx += 1

        if next_idx < len(cleaned) and not cleaned[next_idx].isspace():
            continue

        token_start = idx
        while token_start > 0 and not cleaned[token_start - 1].isspace():
            token_start -= 1
        token = cleaned[token_start : idx + 1].lower()
        if token in ABBREVIATIONS or (len(token) == 2 and token[0].isalpha()):
            continue

        sentence = cleaned[:next_idx].strip()
        if len(sentence) >= 20:
            if len(sentence) > max_chars:
                sentence = sentence[: max_chars - 1].rsplit(" ", 1)[0].strip() + "…"
            return sentence

    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 1].rsplit(" ", 1)[0].strip() + "…"
    return cleaned


def _is_skippable_image(url: str) -> bool:
    low = url.lower()
    if not low or low.startswith("data:") or low.endswith(".svg"):
        return True
    return any(tok in low for tok in SKIP_IMAGE_TOKENS)


def _extract_img_candidate(img_tag: Any) -> str | None:
    for attr in ("data-src", "data-lazy-src", "data-original", "src"):
        val = (img_tag.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            return val
    srcset = (img_tag.get("srcset") or "").strip()
    if srcset:
        parts = [p.strip().split()[0] for p in srcset.split(",") if p.strip()]
        if parts:
            return parts[-1]
    return None


def _normalize_image_url(raw_src: str, page_url: str) -> list[str]:
    cleaned = (raw_src or "").strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("data:"):
        return []

    encoded = quote(cleaned, safe=":/?#[]@!$&'()*+,;=-._~%")
    candidates: list[str] = []

    if re.match(r"^https?://", encoded, flags=re.I):
        candidates.append(encoded)
    elif encoded.startswith("/"):
        candidates.append(urljoin(f"{BASE_URL}/", encoded.lstrip("/")))
    else:
        candidates.append(urljoin(page_url, encoded))
        root_cand = urljoin(f"{BASE_URL}/", encoded)
        if root_cand not in candidates:
            candidates.append(root_cand)

    return candidates


def _extract_article_image_url(soup: BeautifulSoup, page_url: str) -> str | None:
    candidates: list[str] = []
    scope = soup.find("article") or soup.find("main") or soup

    for fig in scope.select("figure.ArticleLeftImage img, .FlexOne figure img, figure img"):
        raw = _extract_img_candidate(fig)
        if raw:
            candidates.extend(_normalize_image_url(raw, page_url))

    for img in scope.find_all("img"):
        raw = _extract_img_candidate(img)
        if raw:
            candidates.extend(_normalize_image_url(raw, page_url))

    for el in scope.find_all(style=True):
        style_val = el.get("style") or ""
        for match in re.findall(
            r"url\(\s*['\"]?([^'\")]+)['\"]?\s*\)",
            style_val,
            flags=re.I,
        ):
            candidates.extend(_normalize_image_url(match.strip(), page_url))

    for meta_attr in (
        {"property": "og:image"},
        {"name": "twitter:image"},
        {"property": "twitter:image"},
    ):
        tag = soup.find("meta", attrs=meta_attr)
        if tag and tag.get("content"):
            candidates.extend(_normalize_image_url(tag["content"].strip(), page_url))

    if scope is not soup:
        for img in soup.find_all("img"):
            raw = _extract_img_candidate(img)
            if raw:
                candidates.extend(_normalize_image_url(raw, page_url))

    print(f"Image candidates ({len(candidates)}) for {page_url}: {candidates}")

    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if _is_skippable_image(cand):
            print(f"Skipping image candidate: {cand}")
            continue
        print(f"Selected article image URL: {cand}")
        return cand

    print(f"No usable article image found for {page_url}")
    return None


def parse_article_page(url: str, html: str) -> NewsArticle:
    soup = BeautifulSoup(html, "html.parser")
    article_id = extract_article_id(url)
    scope = soup.find("article") or soup.find("main") or soup

    raw_headline = ""
    for tag in scope.find_all(["h1", "h2"]):
        candidate = _clean_text(tag.get_text(" ", strip=True))
        if candidate and not _is_generic_site_title(candidate):
            raw_headline = candidate
            break

    if not raw_headline:
        for tag in soup.find_all(["h1", "h2"]):
            candidate = _clean_text(tag.get_text(" ", strip=True))
            if candidate and not _is_generic_site_title(candidate):
                raw_headline = candidate
                break

    if not raw_headline:
        og_title = soup.find("meta", property="og:title")
        if og_title and og_title.get("content"):
            raw_headline = _clean_text(og_title["content"])

    if not raw_headline and soup.title:
        raw_headline = _clean_text(soup.title.get_text(" ", strip=True))

    headline = _clean_article_headline(raw_headline, article_id)

    body_paragraphs: list[str] = []
    for p in scope.find_all("p"):
        txt = _clean_text(p.get_text(" ", strip=True))
        if len(txt) >= 35 and not txt.lower().startswith(
            ("read more", "share this", "cookie")
        ):
            body_paragraphs.append(txt)

    first_sentence = extract_first_sentence(" ".join(body_paragraphs))
    if not first_sentence:
        for attrs in ({"property": "og:description"}, {"name": "description"}):
            meta = soup.find("meta", attrs=attrs)
            if meta and meta.get("content"):
                first_sentence = extract_first_sentence(meta["content"])
                if first_sentence:
                    break

    image_url = _extract_article_image_url(soup, url)

    return NewsArticle(
        article_id=article_id,
        url=url,
        headline=headline,
        summary=first_sentence,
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
        _, index_html = fetch_html(NEWS_INDEX_URL)
        urls = discover_news_urls(index_html)

    articles: list[NewsArticle] = []
    for url in urls:
        art_id = extract_article_id(url)
        if not article_url_override and (art_id in posted or url in posted):
            continue
        final_url, html = fetch_html(url)
        article = parse_article_page(final_url, html)
        if not article_url_override and (
            article.article_id in posted or article.url in posted or url in posted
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

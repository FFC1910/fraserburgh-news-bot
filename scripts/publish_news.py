from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import importlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from generate_news_graphic import generate_news_graphic

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_FILE = BASE_DIR / "state" / "posted_articles.json"
OUTPUT_DIR = BASE_DIR / "output"
GRAPH_API_BASE = "https://graph.facebook.com/v26.0"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.thebroch.online/",
}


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
            entry_id = str(entry.get("id") or entry.get("article_id") or "")
            entry_url = str(entry.get("url") or "")
            if article_id and entry_id == str(article_id):
                return True
            if article_url and entry_url == str(article_url):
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
    fb_post_id: str | None = None,
    ig_media_id: str | None = None,
    hosted_image_url: str | None = None,
) -> None:
    if _already_posted(state, article_id, article_url):
        return
    state.setdefault("posted", []).append(
        {
            "id": str(article_id or ""),
            "url": str(article_url or ""),
            "headline": str(headline or ""),
            "fb_post_id": fb_post_id,
            "ig_media_id": ig_media_id,
            "hosted_image_url": hosted_image_url,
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


def _sign_s3_v4(
    method: str,
    host: str,
    canonical_uri: str,
    payload: bytes,
    access_key: str,
    secret_key: str,
    region: str = "auto",
    service: str = "s3",
) -> dict[str, str]:
    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    canonical_headers = (
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = (
        f"{method}\n"
        f"{canonical_uri}\n"
        f"\n"
        f"{canonical_headers}\n"
        f"{signed_headers}\n"
        f"{payload_hash}"
    )

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n"
        f"{amz_date}\n"
        f"{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return {
        "Authorization": authorization,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Content-Type": "image/png",
    }


def _upload_to_r2(image_path: Path, object_key: str, dry_run: bool) -> str:
    public_base = (os.getenv("R2_PUBLIC_BASE_URL") or "").strip().rstrip("/")
    account_id = (os.getenv("R2_ACCOUNT_ID") or "").strip()
    bucket = (os.getenv("R2_BUCKET_NAME") or "").strip()
    access_key = (os.getenv("R2_ACCESS_KEY_ID") or "").strip()
    secret_key = (os.getenv("R2_SECRET_ACCESS_KEY") or "").strip()

    public_url = f"{public_base}/{object_key}" if public_base else ""

    if dry_run:
        print(f"DRY_RUN enabled: skipping R2 upload for {object_key} (target URL: {public_url or '<R2_PUBLIC_BASE_URL>/' + object_key})")
        return public_url

    missing = [
        name
        for name, val in (
            ("R2_ACCOUNT_ID", account_id),
            ("R2_BUCKET_NAME", bucket),
            ("R2_ACCESS_KEY_ID", access_key),
            ("R2_SECRET_ACCESS_KEY", secret_key),
            ("R2_PUBLIC_BASE_URL", public_base),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(f"Missing R2 secrets for live upload: {', '.join(missing)}")

    payload = image_path.read_bytes()
    host = f"{account_id}.r2.cloudflarestorage.com"
    canonical_uri = f"/{bucket}/{object_key}"
    endpoint = f"https://{host}{canonical_uri}"

    headers = _sign_s3_v4(
        method="PUT",
        host=host,
        canonical_uri=canonical_uri,
        payload=payload,
        access_key=access_key,
        secret_key=secret_key,
    )

    resp = requests.put(endpoint, data=payload, headers=headers, timeout=30)
    resp.raise_for_status()
    print(f"Uploaded graphic to R2: {public_url}")
    return public_url


def _publish_to_facebook(
    image_path: Path,
    caption: str,
    article_url: str,
    dry_run: bool,
) -> str | None:
    print(f"Facebook first comment URL: {article_url}")
    if dry_run:
        print("DRY_RUN enabled: skipping Facebook post and first comment.")
        return None

    page_id = (os.getenv("FACEBOOK_PAGE_ID") or os.getenv("FB_PAGE_ID") or "").strip()
    access_token = (
        os.getenv("META_ACCESS_TOKEN") or os.getenv("FB_PAGE_ACCESS_TOKEN") or ""
    ).strip()
    if not page_id or not access_token:
        raise RuntimeError("Missing FACEBOOK_PAGE_ID or META_ACCESS_TOKEN for live Facebook publish.")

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
    return str(target_post_id)


def _publish_to_instagram(
    hosted_image_url: str,
    caption: str,
    dry_run: bool,
) -> str | None:
    print(f"Instagram graphic URL: {hosted_image_url}")
    if dry_run:
        print("DRY_RUN enabled: skipping Instagram publish.")
        return None

    ig_user_id = (os.getenv("IG_USER_ID") or "").strip()
    access_token = (
        os.getenv("META_ACCESS_TOKEN") or os.getenv("IG_ACCESS_TOKEN") or ""
    ).strip()

    if not ig_user_id or not access_token:
        raise RuntimeError("Missing IG_USER_ID or META_ACCESS_TOKEN for live Instagram publish.")
    if not hosted_image_url or not hosted_image_url.startswith(("http://", "https://")):
        raise RuntimeError(
            f"Instagram Graph API requires a public HTTP(S) graphic URL; got: {hosted_image_url}"
        )

    create_resp = requests.post(
        f"{GRAPH_API_BASE}/{ig_user_id}/media",
        data={
            "image_url": hosted_image_url,
            "caption": caption,
            "access_token": access_token,
        },
        timeout=30,
    )
    create_resp.raise_for_status()
    creation_id = create_resp.json().get("id")
    if not creation_id:
        raise RuntimeError(f"Unexpected Instagram media container response: {create_resp.text}")

    for _ in range(6):
        status_resp = requests.get(
            f"{GRAPH_API_BASE}/{creation_id}",
            params={"fields": "status_code", "access_token": access_token},
            timeout=15,
        )
        if status_resp.ok:
            code = status_resp.json().get("status_code")
            if code == "FINISHED":
                break
            if code == "ERROR":
                raise RuntimeError(f"Instagram media container failed: {status_resp.text}")
        time.sleep(2)

    publish_resp = requests.post(
        f"{GRAPH_API_BASE}/{ig_user_id}/media_publish",
        data={
            "creation_id": creation_id,
            "access_token": access_token,
        },
        timeout=30,
    )
    publish_resp.raise_for_status()
    media_id = publish_resp.json().get("id")
    print(f"Published Instagram media {media_id}")
    return str(media_id) if media_id else str(creation_id)


def _normalize_article(raw: Any, fallback_url: str = "") -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {
            "id": getattr(raw, "id", ""),
            "url": getattr(raw, "url", fallback_url),
            "headline": getattr(raw, "headline", "") or getattr(raw, "title", ""),
            "summary": getattr(raw, "summary", "") or getattr(raw, "body", ""),
            "published_date": getattr(raw, "published_date", "") or getattr(raw, "date", ""),
            "image_url": getattr(raw, "image_url", None) or getattr(raw, "image", None),
        }
    url = str(raw.get("url") or fallback_url or "")
    article_id = str(raw.get("id") or "")
    if not article_id and url:
        match = re.search(r"/news/(\d+)", url)
        article_id = match.group(1) if match else url
    return {
        "id": article_id,
        "url": url,
        "headline": str(raw.get("headline") or raw.get("title") or "").strip(),
        "summary": str(raw.get("summary") or raw.get("body") or "").strip(),
        "published_date": str(raw.get("published_date") or raw.get("date") or "").strip(),
        "image_url": raw.get("image_url") or raw.get("image"),
    }


def _extract_img_url(img_el: Any, base_url: str) -> str | None:
    for attr in ("src", "data-src", "data-lazy-src", "data-original"):
        val = (img_el.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            return urljoin(base_url, val)
    return None


def _is_chrome_or_sponsor_image(url: str, img_el: Any) -> bool:
    low = url.lower()
    if (
        "/news/" not in low
        and "/media/" not in low
        and "/uploads/" not in low
        and "/images/" not in low
    ):
        if any(
            token in low
            for token in ("sponsor", "score", "header", "banner", "nav", "icon", "favicon")
        ):
            return True
    alt = (img_el.get("alt") or "").lower()
    if any(token in alt for token in ("sponsor", "logo", "header", "banner")):
        return True
    return False


def _scrape_single_article(article_url: str) -> dict[str, Any]:
    resp = requests.get(article_url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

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
        slug_match = re.search(r"/news/\d+/([^/?#]+)", article_url)
        if slug_match:
            headline = slug_match.group(1).replace("-", " ").title()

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

    candidate_urls: list[str] = []
    for scope in (container, soup):
        for img_el in scope.select("img"):
            resolved = _extract_img_url(img_el, article_url)
            if not resolved or resolved in candidate_urls:
                continue
            if _is_chrome_or_sponsor_image(resolved, img_el):
                continue
            candidate_urls.append(resolved)

    candidate_urls.sort(key=lambda u: "/tn/" in u.lower())
    print(f"Scraped candidate image URLs for {article_url}: {candidate_urls}")
    image_url = candidate_urls[0] if candidate_urls else None

    return _normalize_article(
        {
            "url": article_url,
            "headline": headline,
            "summary": summary,
            "published_date": published_date,
            "image_url": image_url,
        },
        fallback_url=article_url,
    )


def _load_override_article(override_url: str) -> dict[str, Any]:
    try:
        mod = importlib.import_module("fetch_news")
        for fn_name in ("parse_article_page", "fetch_article", "get_article"):
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                return _normalize_article(fn(override_url), fallback_url=override_url)
    except Exception as exc:
        print(f"Using built-in article parser for override URL ({exc})")
    return _scrape_single_article(override_url)


def _fetch_standard_items() -> list[dict[str, Any]]:
    mod = importlib.import_module("fetch_news")
    for fn_name in ("fetch_news_items", "get_new_news_items", "fetch_news", "get_news_items", "main"):
        fn = getattr(mod, fn_name, None)
        if callable(fn):
            res = fn()
            if isinstance(res, list):
                return [_normalize_article(x) for x in res]
    raise AttributeError(
        "No news-fetching function found in scripts/fetch_news.py "
        "(expected one of fetch_news_items, get_new_news_items, fetch_news, get_news_items)."
    )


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
        candidates = _fetch_standard_items()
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
        summary = str(item.get("summary") or "")
        published_date = str(item.get("published_date") or "")
        image_url = item.get("image_url")

        graphic_path = _output_path_for_article(item)
        generated = Path(
            generate_news_graphic(
                headline=headline,
                image_url=image_url,
                output_path=graphic_path,
            )
        )

        caption = build_caption(headline=headline, summary=summary)
        object_key = f"news/{generated.name}"
        hosted_image_url = _upload_to_r2(
            image_path=generated,
            object_key=object_key,
            dry_run=dry_run,
        )

        print(f"Prepared article: id={article_id} url={article_url}")
        print(f"Headline: {headline}")
        print(f"Image URL: {image_url}")
        print(f"Hosted graphic URL: {hosted_image_url}")
        if published_date:
            print(f"Published date: {published_date}")
        print(f"Graphic path: {generated}")
        print("Caption preview:")
        print(caption)

        fb_post_id = _publish_to_facebook(
            image_path=generated,
            caption=caption,
            article_url=article_url,
            dry_run=dry_run,
        )
        ig_media_id = _publish_to_instagram(
            hosted_image_url=hosted_image_url,
            caption=caption,
            dry_run=dry_run,
        )

        if not dry_run:
            _record_posted_article(
                state,
                article_id=article_id,
                article_url=article_url,
                headline=headline,
                fb_post_id=fb_post_id,
                ig_media_id=ig_media_id,
                hosted_image_url=hosted_image_url,
            )
            state_changed = True
        else:
            print("DRY_RUN enabled: skipping social publishing and state update.")

    if state_changed and not dry_run:
        _save_posted_state(state)
        print(f"Updated posted state in {STATE_FILE}")


if __name__ == "__main__":
    main()

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fetch_news import STATE_FILE, NewsArticle, get_new_articles
from generate_news_graphic import generate_news_graphic

OUTPUT_DIR = Path("output")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def build_caption(article: NewsArticle) -> str:
    lines = [article.headline.strip()]
    if article.summary.strip():
        lines.append("")
        lines.append(article.summary.strip())
    lines.append("")
    lines.append("Full story in the first comment / on the website.")
    lines.append("#FraserburghFC #TheBroch #HighlandLeague")
    return "\n".join(lines).strip()


def record_posted_article(article: NewsArticle, state_path: Path = STATE_FILE) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if state_path.exists():
        raw: Any = json.loads(state_path.read_text(encoding="utf-8"))
    else:
        raw = {"posted": []}

    if isinstance(raw, dict):
        entries = raw.setdefault("posted", [])
    else:
        entries = []
        raw = {"posted": entries}

    entries.append(
        {
            "article_id": article.article_id,
            "url": article.url,
            "headline": article.headline,
            "published_date": article.published_date.isoformat()
            if article.published_date
            else None,
        }
    )
    state_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    dry_run = _env_bool("DRY_RUN", default=True)
    article_url_override = (os.getenv("ARTICLE_URL_OVERRIDE") or "").strip() or None
    ignore_state = _env_bool("IGNORE_STATE", default=bool(article_url_override))
    ignore_cutoff = _env_bool("IGNORE_CUTOFF", default=bool(article_url_override))

    articles = get_new_articles(
        article_url_override=article_url_override,
        ignore_state=ignore_state,
        ignore_cutoff=ignore_cutoff,
    )

    if not articles:
        print("No new articles found.")
        return

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    for article in articles:
        output_path = OUTPUT_DIR / f"{article.article_id}.png"
        graphic_path = generate_news_graphic(
            article.headline,
            image_url=article.image_url,
            output_path=output_path,
        )
        caption = build_caption(article)

        print(f"Prepared article: id={article.article_id} url={article.url}")
        print(f"Headline: {article.headline}")
        print(f"Published date: {article.published_date}")
        print(f"Graphic path: {graphic_path}")
        print(f"Caption preview:\n{caption}")
        print(f"Link comment URL: {article.url}")

        if dry_run:
            print("DRY_RUN enabled: skipping social publishing and state update.")
            continue

        # Live publishing hook (R2 / Meta Graph API) goes here when ready.
        record_posted_article(article)


if __name__ == "__main__":
    main()

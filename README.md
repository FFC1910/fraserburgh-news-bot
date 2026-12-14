# Fraserburgh FC News Item Bot

Standalone automated news bot for **Fraserburgh FC** (`FFC1910/fraserburgh-news-bot`) that monitors `thebroch.online`, generates a `1080×1350` Instagram-ready graphic on `assets/news_frame.png`, publishes to Instagram (and optionally Facebook) with the article link in the first comment, and records published articles in `state/posted_articles.json`.

## Repository Structure

```text
fraserburgh-news-bot/
├── .github/
│   └── workflows/
│       └── news_feed.yml
├── assets/
│   ├── news_frame.png
│   ├── Fraserburgh.png
│   └── Montserrat-ExtraBold.ttf
├── scripts/
│   ├── fetch_news.py
│   ├── generate_news_graphic.py
│   └── publish_news.py
├── state/
│   └── posted_articles.json
├── output/
├── requirements.txt
└── README.md

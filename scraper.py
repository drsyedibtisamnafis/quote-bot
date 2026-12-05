"""
scraper.py — pull posts from the source website.

Two modes (config-driven):
  1. RSS mode  (source.rss_url set)      -> uses feedparser
  2. HTML mode (source.rss_url empty)    -> uses requests + BeautifulSoup selectors

Returns a list of dicts: {id, title, link, excerpt, image}
`id` is a stable hash so we never repost the same item.
"""
import hashlib
import os
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
import feedparser

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; AutoPosterBot/1.0; +https://example.com/bot)"
}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _clean(html: str) -> str:
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def fetch_rss(rss_url: str, max_items: int) -> list:
    d = feedparser.parse(rss_url)
    items = []
    for e in d.entries[:max_items]:
        link = e.get("link", "")
        title = _clean(e.get("title", ""))
        excerpt = _clean(e.get("summary", ""))
        image = ""
        if getattr(e, "media_content", None):
            image = e.media_content[0].get("url", "")
        elif getattr(e, "media_thumbnail", None):
            image = e.media_thumbnail[0].get("url", "")
        else:
            for enc in getattr(e, "enclosures", []) or []:
                if (enc.get("type") or "").startswith("image"):
                    image = enc.get("href", "")
                    break
        items.append({
            "id": _hash(link or title),
            "title": title,
            "link": link,
            "excerpt": excerpt[:500],
            "image": image,
        })
    return items


def fetch_html(base_url: str, sel: dict, max_items: int) -> list:
    r = requests.get(base_url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    nodes = soup.select(sel.get("item", "article"))[:max_items]
    items = []
    for node in nodes:
        title_el = node.select_one(sel.get("title", ".title"))
        link_el = node.select_one(sel.get("link", "a"))
        img_el = node.select_one(sel.get("image", "img"))
        exc_el = node.select_one(sel.get("excerpt", ".excerpt"))
        title = _clean(title_el.get_text()) if title_el else ""
        href = link_el.get("href", "") if link_el else ""
        link = urljoin(base_url, href) if href else base_url
        image = ""
        if img_el:
            src = img_el.get("src") or img_el.get("data-src") or ""
            image = urljoin(base_url, src) if src else ""
        excerpt = _clean(exc_el.get_text()) if exc_el else ""
        items.append({
            "id": _hash(link or title),
            "title": title,
            "link": link,
            "excerpt": excerpt[:500],
            "image": image,
        })
    return items


def get_items(cfg: dict) -> list:
    src = cfg["source"]
    if src.get("rss_url"):
        return fetch_rss(src["rss_url"], int(src.get("max_items_per_run", 3)))
    return fetch_html(src["url"], src.get("selectors", {}), int(src.get("max_items_per_run", 3)))


def download_image(url: str, folder: str) -> str:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    ext = os.path.splitext(url.split("?")[0])[1].lower() or ".jpg"
    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    path = folder / f"img_{_hash(url)}{ext}"
    path.write_bytes(r.content)
    return str(path)

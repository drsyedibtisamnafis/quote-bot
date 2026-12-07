"""
quotes.py — motivational quote source (free, no API key).

Guarantee: a quote that was already posted is NEVER posted again.

Order:
  1. quotes_library.json — 300+ hand-picked motivational quotes bundled with
     the app (no internet needed). At 2 posts/day this lasts ~5 months.
  2. DummyJSON (dummyjson.com, free, no key) — only used after the bundled
     library is used up, with strict quality filters.

Item schema (same as the website scraper):
    {id, title=quote, excerpt=author, link, image}
"""
import json
import random
import re
from pathlib import Path

import requests

from scraper import _hash

LIBRARY_FILE = Path(__file__).resolve().parent / "quotes_library.json"
UA = {"User-Agent": "Mozilla/5.0"}


def _to_item(q, a, link=""):
    q = (q or "").strip().strip('"').strip()
    a = (a or "").strip() or "Unknown"
    return {"id": _hash(f"{q.lower()}|{a.lower()}"), "title": q, "link": link,
            "excerpt": a, "image": ""}


def _fix_case(q):
    """'The Past Is A Ghost' -> 'The past is a ghost' (online quotes are often Title Case)."""
    words = q.split()
    caps = sum(1 for w in words if w[:1].isupper())
    if len(words) >= 4 and caps / len(words) > 0.6:
        out = []
        for i, w in enumerate(words):
            start = i == 0 or out[-1][-1:] in ".!?"
            keep = start or w == "I" or w.startswith("I'")
            out.append(w if keep else w.lower())
        q = " ".join(out)
    return q


def _blocked(text, qc):
    return any(re.search(rf"\b{re.escape(b)}\b", text, re.IGNORECASE)
               for b in qc.get("blocked_words", []))


def _ok(item, seen, cfg):
    """Strict filter for quotes from the online backup source."""
    if not item["title"] or item["id"] in seen:
        return False
    qc = cfg.get("source", {}).get("quotes", {})
    words = len(item["title"].split())
    if words < qc.get("min_words", 4) or words > qc.get("max_words", 40):
        return False
    if qc.get("require_motivational_topic", True):
        from seo_caption import has_motivational_topic
        if not has_motivational_topic(item["title"]):
            return False
    if _blocked(item["title"], qc):
        return False
    for a in qc.get("blocked_authors", []):
        if a.lower() in item["excerpt"].lower():
            return False
    return True


def get_items(cfg, seen=None):
    seen = seen or set()
    qc = cfg.get("source", {}).get("quotes", {})

    # 1) bundled hand-picked library (already curated — only check "not used yet")
    try:
        data = json.loads(LIBRARY_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"   [quotes] could not read library: {e}")
        data = []
    random.shuffle(data)
    try:   # quotes that have a written explanation + question come first
        import talks
        data.sort(key=lambda x: not talks.has_talk(x["q"]))
    except Exception:
        pass
    for x in data:
        it = _to_item(x["q"], x["a"])
        if it["id"] not in seen:
            left = sum(1 for y in data if _to_item(y["q"], y["a"])["id"] not in seen) - 1
            print(f"   [quotes] picked from bundled library ({left} unused left)")
            return [it]

    # 2) DummyJSON backup (only when the library is used up)
    url = qc.get("backup_url", "https://dummyjson.com/quotes?limit=0")
    if url:
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            cands = [_to_item(_fix_case(x.get("quote") or ""), x.get("author"), "https://dummyjson.com")
                     for x in r.json().get("quotes", [])]
            random.shuffle(cands)
            for it in cands:
                if _ok(it, seen, cfg):
                    print("   [quotes] library used up — using DummyJSON backup")
                    return [it]
        except Exception as e:
            print(f"   [quotes] DummyJSON failed: {e}")

    print("   [quotes] no NEW quote available — add more to quotes_library.json")
    return []

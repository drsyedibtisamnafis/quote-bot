"""
backgrounds.py — pick a FREE nature background video that has NOT been used before.

Rules
  * A clip is never used twice until EVERY clip from that source has been used once.
  * The same clip is never used two posts in a row (even after a new cycle starts).
  * Each clip is identified by a key like "mixkit:10993", "pexels:857195", "local:river.mp4".

Sources, tried in this order:
  1. local folder   backgrounds/*.mp4|*.webm|*.mov   (your own clips)
  2. Pexels API     free key (PEXELS_API_KEY)  — Pexels License, no credit needed
  3. Pixabay API    free key (PIXABAY_API_KEY) — Pixabay License, no credit needed
  4. Mixkit         284 curated nature clips (mixkit_clips.json), no key, no credit needed
  5. Wikimedia Commons (no key) — Creative Commons; credit is added to the caption

get_background(cfg, store) -> (local_path, credit_text, key, description)
                              or (None, "", "", "")
"""
import json
import os
import random
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (AutoPoster/1.0)"}
# Wikimedia requires a descriptive bot User-Agent (https://w.wiki/4wJS)
WIKI_UA = {"User-Agent": "FBIGAutoPoster/1.0 (personal quote-reel bot) python-requests"}
VIDEO_EXT = (".mp4", ".webm", ".mov", ".m4v", ".ogv")


def _download(url, folder, name, max_mb=80, headers=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.exists() and path.stat().st_size > 0:
        return str(path)  # cached from an earlier run
    tmp = path.with_suffix(path.suffix + ".part")
    with requests.get(url, headers=headers or UA, stream=True, timeout=60) as r:
        r.raise_for_status()
        total = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                total += len(chunk)
                if total > max_mb * 1024 * 1024:
                    raise ValueError("background video too large")
                f.write(chunk)
    tmp.rename(path)
    return str(path)


def _pick_unused(keys, store, prefix):
    """Choose a key not used in the current cycle; start a new cycle when all are used."""
    keys = list(keys)
    if not keys:
        return None
    used = store.used_backgrounds() if store else set()
    last = store.last_background() if store else ""
    fresh = [k for k in keys if k not in used]
    if not fresh:
        print(f"   [bg] all {len(keys)} {prefix} clips used once — starting a new cycle")
        if store:
            store.reset_backgrounds(prefix + ":")
        fresh = [k for k in keys if k != last] or keys
    return random.choice(fresh)


# ---------------------------------------------------------------- sources
def from_local(folder, store):
    p = BASE / folder if not os.path.isabs(folder) else Path(folder)
    if not p.exists():
        return None, "", ""
    files = {f"local:{f.name}": f for f in p.iterdir() if f.suffix.lower() in VIDEO_EXT}
    key = _pick_unused(files.keys(), store, "local")
    return (str(files[key]), "", key) if key else (None, "", "")


def from_pexels(query, api_key, cache, store):
    used = store.used_backgrounds() if store else set()
    page = random.randint(1, 5)
    r = requests.get("https://api.pexels.com/videos/search",
                     headers={"Authorization": api_key, **UA},
                     params={"query": query, "orientation": "portrait",
                             "size": "medium", "per_page": 40, "page": page}, timeout=30)
    r.raise_for_status()
    vids = [v for v in r.json().get("videos", []) if f"pexels:{v['id']}" not in used]
    random.shuffle(vids)
    for v in vids:
        files = [f for f in v.get("video_files", [])
                 if f.get("file_type") == "video/mp4" and (f.get("height") or 0) >= 1280]
        files.sort(key=lambda f: f.get("height") or 0)
        if files:
            path = _download(files[0]["link"], cache, f"pexels_{v['id']}.mp4")
            return path, "", f"pexels:{v['id']}"
    return None, "", ""


def from_pixabay(query, api_key, cache, store):
    used = store.used_backgrounds() if store else set()
    r = requests.get("https://pixabay.com/api/videos/",
                     params={"key": api_key, "q": query, "per_page": 50,
                             "page": random.randint(1, 3), "safesearch": "true"},
                     headers=UA, timeout=30)
    r.raise_for_status()
    hits = [h for h in r.json().get("hits", []) if f"pixabay:{h['id']}" not in used]
    random.shuffle(hits)
    for h in hits:
        v = h.get("videos", {})
        for size in ("medium", "large", "small"):
            if v.get(size, {}).get("url"):
                path = _download(v[size]["url"], cache, f"pixabay_{h['id']}.mp4")
                return path, "", f"pixabay:{h['id']}"
    return None, "", ""


def _mixkit_clips():
    try:
        return json.loads((BASE / "mixkit_clips.json").read_text())
    except Exception:
        return {"10993": "dreamlike waterfalls in the forest", "529": "forest stream in the sunlight"}


def _mixkit_urls():
    """Newer Mixkit clips use a different download address (stored in mixkit_urls.json)."""
    try:
        return json.loads((BASE / "mixkit_urls.json").read_text())
    except Exception:
        return {}


def from_mixkit(cache, store):
    clips = _mixkit_clips()
    for _ in range(3):
        key = _pick_unused([f"mixkit:{cid}" for cid in clips], store, "mixkit")
        cid = key.split(":", 1)[1]
        try:
            url = _mixkit_urls().get(cid, f"https://assets.mixkit.co/videos/{cid}/{cid}-720.mp4")
            path = _download(url, cache, f"mixkit_{cid}.mp4")
            print(f"   [bg] clip: {clips[cid]}")
            return path, "", key
        except Exception as e:
            print(f"   [bg] mixkit {cid} failed: {e}")
            if store:  # mark broken clip as used so it is skipped this cycle
                store.mark_background(key)
    return None, "", ""


def from_wikimedia(query, cache, store):
    from bs4 import BeautifulSoup
    used = store.used_backgrounds() if store else set()
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{query} filetype:video", "gsrnamespace": 6, "gsrlimit": 30,
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata",
    }
    r = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=WIKI_UA, timeout=30)
    r.raise_for_status()
    good = []
    for pg in r.json().get("query", {}).get("pages", {}).values():
        ii = (pg.get("imageinfo") or [{}])[0]
        size_mb = (ii.get("size") or 0) / 1e6
        key = f"wiki:{pg.get('pageid')}"
        if key not in used and ii.get("url") and (ii.get("width") or 0) >= 480 and 0.5 < size_mb < 60:
            good.append((key, ii))
    random.shuffle(good)
    for key, ii in good[:3]:  # be polite: max 3 tries
        meta = ii.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "CC")
        artist = BeautifulSoup(meta.get("Artist", {}).get("value", ""), "html.parser") \
            .get_text(" ", strip=True)[:60] or "Wikimedia Commons"
        ext = os.path.splitext(ii["url"])[1] or ".webm"
        try:
            path = _download(ii["url"], cache, f"wiki_{key[5:]}{ext}", headers=WIKI_UA)
            return path, f"Background: {artist} ({lic}) via Wikimedia Commons", key
        except Exception as e:
            print(f"   [bg] wikimedia skip: {e}")
            if "429" in str(e) or "403" in str(e):
                break  # rate-limited: stop instead of hammering
    return None, "", ""


# ---------------------------------------------------------------- main entry
def get_background(cfg, store=None):
    bcfg = cfg.get("background", {})
    cache = bcfg.get("cache_dir", "downloads/backgrounds")
    query = random.choice(bcfg.get("keywords", ["forest", "ocean waves", "waterfall"]))

    attempts = [("local", lambda: from_local(bcfg.get("local_dir", "backgrounds"), store))]
    if os.getenv("PEXELS_API_KEY"):
        attempts.append(("pexels", lambda: from_pexels(query, os.getenv("PEXELS_API_KEY"), cache, store)))
    if os.getenv("PIXABAY_API_KEY"):
        attempts.append(("pixabay", lambda: from_pixabay(query, os.getenv("PIXABAY_API_KEY"), cache, store)))
    if bcfg.get("use_mixkit", True):
        attempts.append(("mixkit", lambda: from_mixkit(cache, store)))
    if bcfg.get("use_wikimedia", True):
        attempts.append(("wikimedia", lambda: from_wikimedia(query, cache, store)))

    for name, fn in attempts:
        try:
            path, credit, key = fn()
            if path:
                print(f"   [bg] using {name} ({key})")
                if key.startswith("mixkit:"):
                    desc = _mixkit_clips().get(key.split(":", 1)[1], query)
                elif key.startswith("local:"):
                    desc = Path(key[6:]).stem.replace("_", " ").replace("-", " ")
                else:
                    desc = query  # pexels/pixabay/wikimedia were searched with this word
                return path, credit, key, desc
        except Exception as e:
            print(f"   [bg] {name} failed: {e}")
    return None, "", "", ""


def cleanup_cache(cache, keep=15):
    """Delete old cached clips so the disk does not fill up (keeps the newest `keep`)."""
    p = Path(cache)
    if not p.exists():
        return
    files = sorted((f for f in p.iterdir() if f.suffix.lower() in VIDEO_EXT),
                   key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files[keep:]:
        try:
            f.unlink()
        except Exception:
            pass

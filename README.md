# 🤖 Website → Facebook + Instagram Auto-Poster (100% Free)

An automation that reads posts from your website (RSS or HTML) and automatically
publishes them to your **Facebook Page** and **Instagram Business/Creator account**
— including a short auto-generated video for Instagram. No paid tools, no credit card.

---

## 📐 Blueprint (how it works)

```
        ┌──────────────┐
        │ YOUR WEBSITE │  RSS feed (preferred) or HTML
        └──────┬───────┘
               │  requests / feedparser / BeautifulSoup
               ▼
        ┌──────────────┐   dedupe via data/posted.json
        │  SCRAPER     │─────────────────────────────┐
        └──────┬───────┘                             │
               │  {title, link, excerpt, image}      │
               ▼                                      │
        ┌──────────────┐                             │
        │ VIDEO MAKER  │  PIL title card + ffmpeg    │
        │ (ffmpeg via  │  Ken-Burns zoom -> MP4      │
        │ imageio-     │                             │
        │ ffmpeg)      │                             │
        └──────┬───────┘                             │
               │                                     │
     ┌─────────┴──────────┐        ┌─────────────────┴──────────┐
     ▼                    ▼        ▼                            │
┌───────────┐      ┌───────────┐ ┌─────────────────┐           │
│ FACEBOOK  │      │ INSTAGRAM │ │  HOSTING        │           │
│ Graph API │      │ Graph API │ │  expose media   │           │
│ Page:     │      │ (needs    │ │  at PUBLIC url  │           │
│ video+    │      │ public    │ │  (copy/imgur)   │───────────┘ loops back
│ link post │      │ url)      │ │                 │
└───────────┘      └───────────┘ └─────────────────┘
```

### Components
| Component | File | Free tech |
|---|---|---|
| Scraper | `scraper.py` | `requests`, `feedparser`, `beautifulsoup4` |
| Video maker | `video_maker.py` | `Pillow` + `ffmpeg` (bundled via `imageio-ffmpeg`) |
| Publishers | `publishers.py` | Meta Graph API (free) |
| Dedupe store | `store.py` | local JSON |
| Orchestrator | `main.py` | runs once (cron) or `--loop` |

### Free hosting options
- **Self-hosted Python + cron** (recommended) — runs on your PC or a free host (Render, PythonAnywhere, Fly.io free tiers).
- No n8n/Pipedream needed; the script is the whole automation.

---

## 🎬 Quote Reels (current mode: `source.mode: quotes`)
Each run makes a **vertical 1080x1920 Reel**:
- a free **nature background video** (forest, waterfall, ocean, river)
- the **quote appears word by word** (newest word in gold), then the author fades in
- optional background music: drop free `.mp3` files into `music/` (e.g. Mixkit / Pixabay free music); otherwise the Reel has a silent audio track

**Free background sources** (tried in order):
| Source | Key? | License |
|---|---|---|
| `backgrounds/` folder (your own clips) | – | yours |
| Pexels | free key `PEXELS_API_KEY` | Pexels License, no credit needed |
| Pixabay | free key `PIXABAY_API_KEY` | Pixabay License, no credit needed |
| Mixkit (137 curated nature clips) | none | Mixkit Free License, no credit needed |
| Wikimedia Commons | none | Creative Commons (credit added to caption automatically) |

**Nothing repeats:**
- **Quotes:** every posted quote is remembered in `data/posted.json` and is never posted again (325 hand-picked quotes bundled in `quotes_library.json` → free DummyJSON backup with strict filters once those are used up). To add your own quotes, add lines to `quotes_library.json`. Quotes containing negative words (`blocked_words`) or that are too short or long are skipped.
- **Backgrounds:** every clip is used **once** before any clip repeats, and the same clip is never used twice in a row. With only Mixkit (137 clips, posting 2× a day) that's about 68 days before the first repeat; adding a free Pexels key makes repeats very unlikely.
- Note: if you put your own clips in `backgrounds/`, ONLY those are used (they come first).

**SEO captions + hashtags** (`seo_caption.py`), different every post:
1. Hook line with a search keyword (e.g. "Read this before you chase your goals 🎯")
2. The quote + author
3. An SEO sentence with the topic + author + nature scene keywords
4. A call to action (comment / save / share) + follow line (set your own in `caption.brand_line`)
5. **5 hashtags at the end**: 1 niche tag + 2 tags for the quote topic + author + background scene,
   e.g. `#dailymotivation #achievegoals #successquotes #swamivivekananda #rainvibes`
- Why only 5? Since **18 Dec 2025 Instagram allows max 5 hashtags** per post/Reel; more can make the post fail. Search now reads caption keywords, so the caption carries the SEO.
- Optional: a free AI writer for the hook + SEO line (`caption.ai`, e.g. a free Groq key in `AI_API_KEY`).
- Quotes must match a motivational topic, and negative words are blocked (`source.quotes`).

Tune speed/length in `config.yaml → reel` (`seconds_per_word`, `hold_seconds`).

## ⚠️ About "login details" (important & secure)
**Do NOT send me your Facebook/Instagram password.** The API doesn't use passwords.
Instead you generate **access tokens** once and put them in `.env`. This is the only
method Meta supports for automated posting, and it keeps your account safe.

### Accounts you need
1. A **Facebook Page** (posting to a personal profile via API is not allowed).
2. An **Instagram Business or Creator account** **linked to that Facebook Page**
   (personal IG accounts can't be posted to via API — convert in IG app settings).

---

## 🛠️ Meta setup (one-time, ~10 min, free)

1. Go to **https://developers.facebook.com** → *My Apps* → **Create App** (type: *Business*).
2. In the app, add the **Facebook Login** and **Instagram Graph API** products.
3. Under **Facebook Login → Permissions**, request `pages_read_engagement`,
   `pages_manage_posts`, `instagram_content_publish`, `instagram_basic`.
4. **Get your Page ID**: Page → *About* → Page ID (or Graph API Explorer).
5. **Generate a long-lived Page Access Token**:
   - Use the **Graph API Explorer**, select your app, grant the permissions above,
     get a short-lived *User* token, then exchange it for a **long-lived Page token**
     via: `GET /me/accounts?fields=access_token,id,name` (copy the Page `access_token`).
   - Page tokens can last ~60 days; re-generate before expiry (you can script refresh).
6. **Link Instagram**: in your Facebook Page settings → *Instagram* → connect your
   Business/Creator IG account. Then get the IG user ID:
   `GET /{page-id}?fields=instagram_business_account` → copy the `id`.
7. Put `FB_PAGE_ID`, `FB_PAGE_ACCESS_TOKEN`, `IG_USER_ID`, `IG_ACCESS_TOKEN` into `.env`.

> The Instagram token is usually the same long-lived Page token once the account is linked.

---

## 🚀 Install & configure

```bash
cd fb_ig_autoposter
pip install -r requirements.txt
cp .env.example .env        # then edit .env with your tokens
```

Edit `config.yaml`:
- `source.rss_url` → your site's RSS feed (e.g. `https://yoursite.com/feed`).
  Leave it `""` to scrape HTML, and set the `selectors` to match your site.
- `schedule.post_times` → daily post times in India time (default 07:30 and 19:00).
- `hosting.base_url` → a **public** URL where generated media will live
  (see Hosting media below). `serve_dir` must be served at that URL.

### Hosting the media (required for Instagram)
Instagram's API can only fetch media from a **public URL**, so generated videos/images
must be reachable online. Easiest free options:
- **Your own website**: point `hosting.serve_dir` (default `public/`) at a folder your
  web server serves, and set `base_url` to its public address
  (e.g. `https://yoursite.com/autopost`). The script copies files there automatically.
- **GitHub Pages / Netlify Drop**: drop the `public/` folder into a free static site.
- **Imgur** (images only): set `method: imgur` + an Imgur `client_id`.

---

## ▶️ Run — 2 Reels every day at fixed India times

Default times (`config.yaml → schedule.post_times`, India time):
| Post | India (IST) | New York | California | Why |
|---|---|---|---|---|
| 1 | **7:30 AM** | 9:00 PM (prev. day) | 6:00 PM | US evening prime time + India morning commute |
| 2 | **7:00 PM** | 8:30 AM | 5:30 AM | India evening prime time + US morning scroll |
(New York is 1 hour later in US summer; India time never changes.)

```bash
python main.py --schedule   # show the next post times (IST / New York / California)
python main.py              # post ONE Reel right now (test)
python main.py --loop       # keep running: posts every day at the times above
```

### Option A — keep it running (simplest)
Run `python main.py --loop` on a PC/laptop that stays on (sleep disabled) or a free cloud server.

### Option B — Windows Task Scheduler (PC in India)
Create a task with **two daily triggers: 7:30 AM and 7:00 PM**, action:
`python C:\path\to\fb_ig_autoposter\main.py` (Start in: the project folder).

### Option C — cron on Linux / cloud server (server clock in UTC)
```bash
# 07:30 IST = 02:00 UTC, 19:00 IST = 13:30 UTC (India has no daylight saving, so this never changes)
0 2   * * * cd /path/to/fb_ig_autoposter && python3 main.py >> log.txt 2>&1
30 13 * * * cd /path/to/fb_ig_autoposter && python3 main.py >> log.txt 2>&1
```

## 📝 Notes & limits
- Deduplication uses `data/posted.json` — delete it to repost everything.
- Instagram video must be 3s–15min, square/portrait, <4 GB (defaults are safe).
- Captions are truncated to IG's 2200-char limit automatically-ish; keep templates short.
- Tokens expire (~60 days) — set a calendar reminder to regenerate the Page token.
- Respect the source site's content/license and Meta's platform policies.

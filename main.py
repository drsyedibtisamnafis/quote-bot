"""
main.py — orchestrates one run:
  scrape website -> for each new item -> build caption -> make video ->
  post to Facebook (video + link) and Instagram (video) -> remember it.

Usage:
  python main.py            # process new items once (use with cron)
  python main.py --loop     # keep running, post daily at schedule.post_times (IST)
"""
import os
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

import scraper
import quotes
import video_maker
import reel_maker
import backgrounds
import seo_caption
import talks
import publishers
import store

BASE = Path(__file__).resolve().parent
FAILURES = []  # filled during a run; main() exits with an error code so cloud runs show ❌
load_dotenv(BASE / ".env")


def _page_token(token, page_id):
    """The GitHub secret may hold the Page key OR the never-expiring User key.
    With a User key, Facebook is asked for the Page key here (so nobody has to copy it by hand)."""
    if not token or not page_id:
        return token
    try:
        import requests
        g = f"https://graph.facebook.com/{os.getenv('GRAPH_API_VERSION', 'v27.0')}"
        d = requests.get(f"{g}/debug_token", params={"input_token": token, "access_token": token},
                         timeout=30).json().get("data", {})
        if d.get("type") != "USER":
            return token
        pt = requests.get(f"{g}/{page_id}", params={"fields": "access_token", "access_token": token},
                          timeout=30).json().get("access_token")
        if pt:
            print("[token] User key found - using the Page key made from it")
            return pt
        print("[token] User key found, but Facebook did not give a Page key - using it as it is")
    except Exception as e:
        print(f"[token] could not check the key type ({str(e)[:100]})")
    return token


def load_config():
    with open(BASE / "config.yaml") as f:
        cfg = yaml.safe_load(f)
    if os.getenv("FB_PAGE_ACCESS_TOKEN") and not os.getenv("_PAGE_TOKEN_DONE"):
        os.environ["FB_PAGE_ACCESS_TOKEN"] = _page_token(os.getenv("FB_PAGE_ACCESS_TOKEN"), os.getenv("FB_PAGE_ID"))
        os.environ["_PAGE_TOKEN_DONE"] = "1"
    cfg["_env"] = {
        "FB_PAGE_ID": os.getenv("FB_PAGE_ID"),
        "FB_PAGE_ACCESS_TOKEN": os.getenv("FB_PAGE_ACCESS_TOKEN"),
        "IG_USER_ID": os.getenv("IG_USER_ID"),
        "IG_ACCESS_TOKEN": os.getenv("IG_ACCESS_TOKEN"),
    }
    return cfg


def build_caption(item, cfg):
    mode = cfg["source"].get("mode", "rss")
    if mode == "quotes":
        attr = cfg["source"].get("quotes", {}).get("attribution", "")
        cap = f'"{item["title"]}"\n— {item["excerpt"]}'
        if cfg["content"].get("hashtags"):
            cap += f'\n\n{cfg["content"]["hashtags"]}'
        if attr:
            cap += f"\n\n{attr}"
        return cap.strip()
    tpl = cfg["content"].get(
        "caption_template", "{title}\n\n{excerpt}\n\n{hashtags}\n{link}")
    return tpl.format(
        title=item["title"],
        excerpt=item["excerpt"],
        hashtags=cfg["content"].get("hashtags", ""),
        link=item["link"],
    ).strip()


def _cloud_guard(cfg, db):
    """On GitHub Actions: avoid double posts and posts at odd hours.

    GitHub's own timer can start runs hours late. So:
      * never post if the last post was less than `min_hours_between_posts` ago
      * a run started by GitHub's timer (event "schedule") only posts near a planned time
    Set FORCE_POST=1 to skip these checks.
    Returns a reason string to skip, or "" to go ahead.
    """
    if not os.getenv("GITHUB_ACTIONS") or os.getenv("FORCE_POST"):
        return ""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    sc = cfg.get("schedule", {})
    tz = ZoneInfo(sc.get("timezone", "Asia/Kolkata"))
    now = datetime.now(tz)
    gap = float(sc.get("min_hours_between_posts", 3))
    last = db.data.get("last_post_at")
    if last:
        try:
            since = now - datetime.fromisoformat(last).astimezone(tz)
            if since < timedelta(hours=gap):
                return f"last post was only {since.total_seconds() / 3600:.1f} h ago (minimum {gap:g} h)"
        except Exception:
            pass
    if os.getenv("GITHUB_EVENT_NAME") == "schedule" or os.getenv("REEL_TIMER"):
        # the ~60 s AI Reel takes 1-2.5 hours to make, so making starts early
        early = timedelta(minutes=float(sc.get("allow_early_minutes", 45)) +
                          float(sc.get("make_minutes_before", 0)))
        late = timedelta(minutes=float(sc.get("allow_late_minutes", 150)))
        for t in sc.get("post_times", []):
            hh, mm = map(int, t.split(":"))
            planned = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if planned - early <= now <= planned + late:
                return ""
        return f"GitHub started this run at {now:%H:%M} — too far from the planned times {sc.get('post_times')}"
    return ""


def _wait_for_post_time(cfg, idle_work=None):
    """Reel is ready early? Wait until the planned time (07:30 / 19:00) before posting.
    The waiting time is used to answer comments (idle_work(minutes))."""
    if not os.getenv("GITHUB_ACTIONS") or os.getenv("FORCE_POST") or (os.getenv("GITHUB_EVENT_NAME") != "schedule" and not os.getenv("REEL_TIMER")):
        return
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    sc = cfg.get("schedule", {})
    tz = ZoneInfo(sc.get("timezone", "Asia/Kolkata"))
    now = datetime.now(tz)
    lead = timedelta(minutes=float(sc.get("make_minutes_before", 0)) + 60)
    for t in sc.get("post_times", []):
        hh, mm = map(int, t.split(":"))
        planned = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now < planned <= now + lead:
            secs = (planned - now).total_seconds()
            print(f"   [wait] Reel is ready early — waiting {secs / 60:.0f} min until {t} to post")
            if idle_work and secs > 8 * 60:
                try:
                    idle_work((secs - 180) / 60)
                except Exception as e:
                    print(f"   [reply] skipped: {e}")
            left = (planned - datetime.now(tz)).total_seconds()
            if left > 0:
                time.sleep(left)
            return


def _safe(e):
    """error text for the saved report - without anything that looks like a token"""
    import re
    return re.sub(r"EA[A-Za-z0-9]{20,}", "[hidden]", str(e))[:300]


def _job_minutes_left(cfg):
    """GitHub stops a job after 355 min. The computer's uptime ~= how long this job has been running."""
    if not os.getenv("GITHUB_ACTIONS"):
        return 15
    try:
        up = float(open("/proc/uptime").read().split()[0]) / 60
    except Exception:
        return 0
    return 355 - 15 - up              # keep 15 min for saving the history


def _reply_comments(cfg, env, db, minutes, writer_box):
    rc = cfg.get("replies") or {}
    if not rc.get("enabled"):
        return
    minutes = min(minutes, _job_minutes_left(cfg), float(rc.get("max_minutes", 25)))
    if minutes < 3:
        return
    import replier
    if writer_box.get("w") is None:
        writer_box["w"] = replier.Writer(rc.get("model_url"))
    print(f"   [reply] answering comments (up to {minutes:.0f} min)")
    replier.run(cfg, env, db, minutes, writer_box["w"])


def _post_stories(cfg, env, db, story, fb_ok, ig_id, ig_token):
    """Share the Reel that was just posted to the Facebook Page Story and the Instagram Story."""
    sc = cfg.get("stories") or {}
    if not story or not sc.get("enabled"):
        return
    from datetime import datetime
    res = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}
    if sc.get("facebook", True) and fb_ok:
        try:
            r = publishers.fb_post_story(env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"], story)
            print(f"   [FB] Story published (id {r.get('post_id') or r.get('id')})")
            res["facebook"] = "ok"
        except Exception as e:
            print(f"   [FB] Story failed: {e}")
            res["facebook"] = _safe(e)
    if sc.get("instagram", True) and ig_id:
        try:
            try:
                r = publishers.ig_post_story_file(ig_id, ig_token, story)
            except Exception as e1:
                print(f"   [IG] Story direct upload failed ({e1}) - trying the public link")
                r = publishers.ig_post_video_url(ig_id, ig_token, publishers.host_on_github(story, "story.mp4"),
                                                 "STORIES")
            print(f"   [IG] Story published (id {r.get('id')})")
            res["instagram"] = "ok"
        except Exception as e:
            print(f"   [IG] Story failed: {e}  (Instagram Stories need a BUSINESS account, not Creator)")
            res["instagram"] = _safe(e)
    db.data["last_story"] = res
    db.save()


def run_once(cfg):
    env = cfg["_env"]
    content = cfg["content"]
    need = ["FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN"] if (content.get("fb_post_video") or content.get("fb_post_link")) else []
    if content.get("ig_post_video") is True and not env.get("FB_PAGE_ACCESS_TOKEN"):
        need += ["IG_USER_ID", "IG_ACCESS_TOKEN"]
    missing = [k for k in need if not env.get(k)]
    if missing:
        raise SystemExit(f"Missing env values: {missing}. Fill in .env (see README).")

    db = store.PostedStore(cfg["storage"]["posted_db"])
    skip = _cloud_guard(cfg, db)
    if skip:
        print(f"⏭️  Not posting this time: {skip}")
        return
    content = cfg["content"]
    mode = cfg["source"].get("mode", "rss")
    if mode == "quotes":
        items = quotes.get_items(cfg, seen=db.posted_ids())   # never a repeated quote
    else:
        items = scraper.get_items(cfg)
    print(f"Found {len(items)} item(s) on source.")

    posted_count = 0
    writer_box = {}
    for item in items:
        if db.has(item["id"]):
            print(f"  skip (already posted): {item['title'][:50]}")
            continue

        print(f"-> New item: {item['title'][:60]}")
        caption = build_caption(item, cfg)
        local_img = None
        if item.get("image"):
            try:
                local_img = scraper.download_image(item["image"], cfg["storage"]["downloads"])
            except Exception as e:
                print(f"   image download failed: {e}")

        # If there's no image, the quote/author text becomes the card
        subtitle = item["excerpt"] if not local_img else ""

        # ---------- Quotes mode: one vertical Reel used for FB + IG ----------
        if mode == "quotes" and cfg.get("reel", {}).get("enabled", True):
            try:
                bg, credit, bg_key, bg_desc = backgrounds.get_background(cfg, db)  # never a repeated clip
                talk = talks.get_talk(item["title"], item["excerpt"]) if cfg.get("reel", {}).get("talk", True) else None
                if talk:
                    print(f"   [talk] question: {talk['question']}")
                reel, dur = reel_maker.make_reel(item["title"], item["excerpt"], bg,
                                                 "downloads/reel.mp4", cfg.get("reel", {}), talk=talk)
                print(f"   [reel] built {dur:.1f}s video")
                # SEO caption + 5 hashtags related to the quote AND the background scene
                caption, tags = seo_caption.build_caption(
                    item["title"], item["excerpt"], bg_desc, [credit], cfg,
                    question=(talk or {}).get("question"))
                story = None
                if (cfg.get("stories") or {}).get("enabled"):
                    try:
                        story, sdur, speed = publishers.make_story_copy(reel, "downloads/story.mp4")
                        print(f"   [story] ready: {sdur:.1f}s" + (f" (plays {speed:.2f}x so it fits Stories' 60 s)" if speed > 1 else ""))
                    except Exception as e:
                        print(f"   [story] could not prepare: {e}")
                _wait_for_post_time(cfg, lambda m: _reply_comments(cfg, env, db, m, writer_box))
                print(f"   [caption] hashtags: {' '.join(tags)}")
            except Exception as e:
                print(f"   [reel] failed, skipping item: {e}")
                FAILURES.append(f"reel: {e}")
                continue
            ok_any = fb_ok = False
            ig_id = ig_token = None
            from datetime import datetime as _dt
            report = {"at": _dt.now().astimezone().isoformat(timespec="seconds")}
            if content.get("fb_post_video"):
                try:
                    if content.get("fb_as_reel", True):
                        try:
                            res = publishers.fb_post_reel(env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"],
                                                          reel, caption)
                            print(f"   [FB] Reel published (id {res.get('id')})")
                        except Exception as e:
                            print(f"   [FB] Reel upload failed ({e}); posting as normal video instead")
                            res = publishers.fb_post_video(env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"],
                                                           reel, item["title"][:90], caption)
                            print(f"   [FB] video posted (id {res.get('id')})")
                    else:
                        res = publishers.fb_post_video(env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"],
                                                       reel, item["title"][:90], caption)
                        print(f"   [FB] video posted (id {res.get('id')})")
                    ok_any = fb_ok = True
                    report["facebook"] = "ok"
                except Exception as e:
                    print(f"   [FB] video failed: {e}")
                    report["facebook"] = _safe(e)
                    FAILURES.append(f"facebook: {e}")
            if content.get("ig_post_video"):
                # same Reel + caption to the Instagram account linked to the Page.
                # "auto" = post there as soon as Instagram is linked and the token allows it.
                ig_token = env.get("IG_ACCESS_TOKEN") or env.get("FB_PAGE_ACCESS_TOKEN")
                ig_id = env.get("IG_USER_ID")
                if not ig_id and ig_token and env.get("FB_PAGE_ID"):
                    try:
                        ig_id, ig_name = publishers.ig_find_account(env["FB_PAGE_ID"], ig_token)
                        if ig_id:
                            print(f"   [IG] linked account: @{ig_name}")
                    except Exception as e:
                        print(f"   [IG] can't see the linked Instagram yet ({e})")
                        report["instagram_lookup"] = _safe(e)
                if not ig_id:
                    print("   [IG] not set up yet - skipping Instagram")
                    report["instagram"] = "no linked Instagram account found"
                    if content.get("ig_post_video") is True:
                        FAILURES.append("instagram: no linked Instagram account found")
                else:
                    try:
                        try:
                            res = publishers.ig_post_reel_file(ig_id, ig_token, reel, caption)
                        except Exception as e1:
                            print(f"   [IG] direct upload failed ({e1}) - trying the backup way (public link)")
                            report["instagram_direct"] = _safe(e1)
                            res = publishers.ig_post_video_url(ig_id, ig_token, publishers.host_on_github(reel),
                                                               "REELS", caption)
                        print(f"   [IG] Reel published (id {res.get('id')})")
                        report["instagram"] = "ok"
                        ok_any = True
                    except Exception as e:
                        print(f"   [IG] failed: {e}")
                        report["instagram"] = _safe(e)
                        FAILURES.append(f"instagram: {e}")
                        ig_id = None
            db.data["last_run"] = report      # saved to GitHub: shows what worked (never any token)
            db.save()
            if not ok_any:
                print("   Nothing was published — this quote/background will be tried again next time.")
                continue
            db.mark(item["id"])
            from datetime import datetime
            db.data["last_post_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
            db.mark_background(bg_key)  # also saves posted.json
            backgrounds.cleanup_cache(cfg.get("background", {}).get("cache_dir", "downloads/backgrounds"))
            posted_count += 1
            try:
                _post_stories(cfg, env, db, story, fb_ok, ig_id, ig_token)
            except Exception as e:
                print(f"   [story] skipped: {e}")
            try:
                _reply_comments(cfg, env, db, 30, writer_box)   # answer comments after posting too
            except Exception as e:
                print(f"   [reply] skipped: {e}")
            continue

        # ---------- Facebook ----------
        if content.get("fb_post_video") and (local_img or mode == "quotes"):
            try:
                vid = video_maker.make_video(
                    local_img, item["title"], "downloads/fb_post.mp4",
                    duration=content.get("video_duration_sec", 8),
                    size=tuple(content.get("video_size", [1080, 1080])),
                    subtitle=subtitle)
                publishers.fb_post_video(
                    env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"],
                    vid, item["title"], caption)
                print("   [FB] video posted")
            except Exception as e:
                print(f"   [FB] video failed: {e}")

        if content.get("fb_post_link"):
            try:
                publishers.fb_post_link(
                    env["FB_PAGE_ID"], env["FB_PAGE_ACCESS_TOKEN"], caption, item["link"])
                print("   [FB] link post published")
            except Exception as e:
                print(f"   [FB] link post failed: {e}")

        # ---------- Instagram (needs public media URL) ----------
        if content.get("ig_post_video") and env.get("IG_USER_ID") and env.get("IG_ACCESS_TOKEN"):
            if not local_img and mode != "quotes":
                print("   [IG] no image available, skipping")
            else:
                try:
                    if content.get("create_video"):
                        vid = video_maker.make_video(
                            local_img, item["title"], "downloads/ig_post.mp4",
                            duration=content.get("video_duration_sec", 8),
                            size=tuple(content.get("video_size", [1080, 1080])),
                            subtitle=subtitle)
                        url = publishers.get_public_url(vid, cfg)
                        media_type = "VIDEO"
                    elif local_img:
                        url = publishers.get_public_url(local_img, cfg)
                        media_type = "IMAGE"
                    cid = publishers.ig_create_media(
                        env["IG_USER_ID"], env["IG_ACCESS_TOKEN"], media_type, url, caption)
                    publishers.ig_publish(
                        env["IG_USER_ID"], env["IG_ACCESS_TOKEN"], cid)
                    print("   [IG] video published")
                except Exception as e:
                    print(f"   [IG] failed: {e}")

        db.mark(item["id"])
        posted_count += 1

    print(f"Done. Posted {posted_count} new item(s).")
    return posted_count


def main():
    import argparse
    import scheduler
    ap = argparse.ArgumentParser(description="Motivational quote Reels -> Facebook + Instagram")
    ap.add_argument("--loop", action="store_true",
                    help="keep running and post daily at schedule.post_times (India time)")
    ap.add_argument("--schedule", action="store_true",
                    help="only show the upcoming post times (India / New York / California)")
    args = ap.parse_args()

    cfg = load_config()
    if args.schedule:
        scheduler.print_upcoming(cfg, 6)
    elif args.loop:
        scheduler.run_forever(cfg, lambda: run_once(cfg))
    else:
        run_once(cfg)  # post one Reel right now (use this with cron / Task Scheduler / GitHub Actions)
        if FAILURES:
            print("\n❌ Problems in this run:\n - " + "\n - ".join(FAILURES))
            raise SystemExit(1)


if __name__ == "__main__":
    import auto_update
    auto_update.check_and_restart()   # on GitHub: use the newest code from the Drive folder first
    try:
        import token_check            # daily Facebook-token health check (warns 14 days ahead)
        _w = token_check.run()
        if _w:
            FAILURES.append(_w)
    except Exception as _e:
        print(f"[token] check skipped: {_e}")
    main()

"""
publishers.py — post to Facebook & Instagram via the FREE Meta Graph API.

Facebook (Page):  can upload files directly (photo/video) or post links.
Instagram (Business/Creator linked to the Page): the API can ONLY fetch media
from a PUBLIC url, so generated media is first exposed via `get_public_url`.

All calls use access tokens from .env (never passwords).
"""
import os
import time
from pathlib import Path

import requests

GRAPH_VERSION = os.getenv("GRAPH_API_VERSION", "v27.0")
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"


def _check(r):
    """raise_for_status, but show Meta's real error message (much easier to debug)."""
    if r.status_code >= 400:
        try:
            err = r.json().get("error", {})
            msg = f"{err.get('message')} (code {err.get('code')}, subcode {err.get('error_subcode')})"
        except Exception:
            msg = r.text[:300]
        raise RuntimeError(f"Meta API error {r.status_code}: {msg}")
    return r


# ----------------------------------------------------------------------
# Facebook Page publishing
# ----------------------------------------------------------------------
def fb_post_link(page_id, token, message, link):
    r = requests.post(f"{GRAPH}/{page_id}/feed",
                      params={"access_token": token},
                      data={"message": message, "link": link}, timeout=30)
    _check(r)
    return r.json()


def fb_post_photo(page_id, token, message, image_path):
    with open(image_path, "rb") as f:
        r = requests.post(f"{GRAPH}/{page_id}/photos",
                          params={"access_token": token, "message": message},
                          files={"source": f}, timeout=60)
    _check(r)
    return r.json()


def fb_post_reel(page_id, token, video_path, description):
    """Publish a vertical video as a Facebook REEL (3 steps: start -> upload -> finish)."""
    # 1) start
    r = _check(requests.post(f"{GRAPH}/{page_id}/video_reels",
                             data={"upload_phase": "start", "access_token": token}, timeout=30))
    video_id = r.json()["video_id"]
    upload_url = r.json().get("upload_url") or f"https://rupload.facebook.com/video-upload/{GRAPH_VERSION}/{video_id}"
    # 2) upload the file bytes
    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        _check(requests.post(upload_url, data=f, timeout=300,
                             headers={"Authorization": f"OAuth {token}",
                                      "offset": "0", "file_size": str(size)}))
    # 3) finish + publish
    r = _check(requests.post(f"{GRAPH}/{page_id}/video_reels",
                             data={"upload_phase": "finish", "video_id": video_id,
                                   "video_state": "PUBLISHED", "description": description,
                                   "access_token": token}, timeout=60))
    return {"id": video_id, **r.json()}


def fb_post_video(page_id, token, video_path, title, description):
    with open(video_path, "rb") as f:
        r = requests.post(f"{GRAPH}/{page_id}/videos",
                          params={"access_token": token,
                                  "title": title, "description": description},
                          files={"source": f}, timeout=180)
    _check(r)
    return r.json()


# ----------------------------------------------------------------------
# Instagram publishing (Business/Creator account)
# ----------------------------------------------------------------------
def ig_create_media(ig_id, token, media_type, media_url, caption):
    if media_type in ("VIDEO", "REELS"):
        data = {"media_type": "REELS", "video_url": media_url,
                "caption": caption, "share_to_feed": "true"}
    else:  # single image post
        data = {"image_url": media_url, "caption": caption}
    r = requests.post(f"{GRAPH}/{ig_id}/media",
                      params={"access_token": token}, data=data, timeout=30)
    _check(r)
    return r.json()["id"]


def ig_find_account(page_id, token):
    """The Instagram professional account linked to the Facebook Page -> (id, username) or (None, None)."""
    r = requests.get(f"{GRAPH}/{page_id}", params={"access_token": token,
                     "fields": "instagram_business_account{id,username}"}, timeout=30)
    _check(r)
    acc = r.json().get("instagram_business_account") or {}
    return acc.get("id"), acc.get("username")


def ig_post_reel_file(ig_id, token, video_path, caption):
    """Upload the Reel file straight to Instagram (no public web address needed) and publish it."""
    r = requests.post(f"{GRAPH}/{ig_id}/media", params={"access_token": token},
                      data={"media_type": "REELS", "upload_type": "resumable",
                            "caption": caption[:2200], "share_to_feed": "true"}, timeout=60)
    _check(r)
    cid = r.json()["id"]
    uri = r.json().get("uri") or f"https://rupload.facebook.com/ig-api-upload/{GRAPH_VERSION}/{cid}"
    data = Path(video_path).read_bytes()
    up = requests.post(uri, headers={"Authorization": f"OAuth {token}", "offset": "0",
                                     "file_size": str(len(data))}, data=data, timeout=600)
    _check(up)
    return ig_publish(ig_id, token, cid, timeout=900)


def ig_wait_ready(ig_id, token, creation_id, timeout=300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = requests.get(f"{GRAPH}/{creation_id}",
                         params={"access_token": token,
                                 "fields": "status_code,status"}, timeout=30)
        _check(r)
        code = r.json().get("status_code", "")
        if code == "FINISHED":
            return True
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"IG media status {code}: {r.json().get('status', '')}")
        time.sleep(5)
    raise TimeoutError("Instagram media was not ready in time")


def ig_publish(ig_id, token, creation_id, timeout=300):
    ig_wait_ready(ig_id, token, creation_id, timeout)
    last = None
    for attempt in range(4):              # "media not ready" right after FINISHED happens - try again
        r = requests.post(f"{GRAPH}/{ig_id}/media_publish",
                          params={"access_token": token},
                          data={"creation_id": creation_id}, timeout=60)
        try:
            _check(r)
            return r.json()
        except RuntimeError as e:
            last = e
            time.sleep(20)
    raise last


def ig_post_video_url(ig_id, token, video_url, media_type="REELS", caption=""):
    """Instagram fetches the video from a public web address (backup way)."""
    data = {"media_type": media_type, "video_url": video_url}
    if media_type == "REELS":
        data.update({"caption": caption[:2200], "share_to_feed": "true"})
    r = requests.post(f"{GRAPH}/{ig_id}/media", params={"access_token": token}, data=data, timeout=60)
    _check(r)
    return ig_publish(ig_id, token, r.json()["id"], timeout=900)


def host_on_github(path, name="reel.mp4"):
    """Put the video on a public GitHub address for Instagram to fetch (only on GitHub Actions).
    It goes to a separate branch 'media' that only ever holds the newest file, so the repo stays small."""
    import subprocess
    repo = os.getenv("GITHUB_REPOSITORY")
    if not repo:
        raise RuntimeError("not on GitHub")
    g = lambda *a, inp=None: subprocess.run(["git", *a], input=inp, capture_output=True, text=True,
                                            timeout=600, check=True).stdout.strip()
    blob = g("hash-object", "-w", str(path))
    tree = g("mktree", inp=f"100644 blob {blob}\t{name}\n")
    commit = g("-c", "user.name=quote-bot", "-c", "user.email=quote-bot@users.noreply.github.com",
               "commit-tree", tree, "-m", "media for Instagram")
    g("push", "-f", "origin", f"{commit}:refs/heads/media")
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{name}"
    for _ in range(12):                    # wait until the file is really reachable
        try:
            if requests.head(url, timeout=20).status_code == 200:
                break
        except Exception:
            pass
        time.sleep(5)
    return url


# ----------------------------------------------------------------------
# Stories (the same Reel, shared to the Facebook Page Story and the Instagram Story)
# ----------------------------------------------------------------------
STORY_MAX_SECONDS = 59.0      # Meta: a video Story can be 60 s at most (Facebook and Instagram)


def make_story_copy(reel_path, out_path="downloads/story.mp4"):
    """A fresh copy of the posted Reel for Stories (Meta does not accept the very same upload twice).
    Nothing is added or removed. Only if the Reel is longer than 60 s, it plays a little faster
    (e.g. 62 s -> 59 s = 5 % faster, voice pitch unchanged) because Stories stop at 60 s."""
    import subprocess
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    probe = subprocess.run([ff, "-i", reel_path], capture_output=True, text=True).stderr
    import re as _re
    m = _re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0
    speed = max(1.0, dur / STORY_MAX_SECONDS) if dur else 1.0
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    cmd = [ff, "-y", "-i", reel_path]
    if speed > 1.0:
        cmd += ["-filter:v", f"setpts=PTS/{speed:.5f}", "-filter:a", f"atempo={speed:.5f}"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
            "-g", "60", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", out_path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("story copy failed: " + r.stderr[-400:])
    return out_path, dur / speed if dur else 0, speed


def fb_post_story(page_id, token, video_path):
    """Facebook Page video Story: start -> upload -> finish."""
    r = _check(requests.post(f"{GRAPH}/{page_id}/video_stories",
                             data={"upload_phase": "start", "access_token": token}, timeout=30))
    video_id = r.json()["video_id"]
    upload_url = r.json().get("upload_url") or f"https://rupload.facebook.com/video-upload/{GRAPH_VERSION}/{video_id}"
    size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        _check(requests.post(upload_url, data=f, timeout=300,
                             headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)}))
    last = None
    for _ in range(4):                       # Facebook sometimes needs a moment after the upload
        try:
            r = _check(requests.post(f"{GRAPH}/{page_id}/video_stories",
                                     data={"upload_phase": "finish", "video_id": video_id,
                                           "access_token": token}, timeout=60))
            return {"id": video_id, **r.json()}
        except RuntimeError as e:
            last = e
            time.sleep(15)
    raise last


def ig_post_story_file(ig_id, token, video_path):
    """Instagram video Story (needs an Instagram BUSINESS account). Same direct upload as the Reel."""
    r = requests.post(f"{GRAPH}/{ig_id}/media", params={"access_token": token},
                      data={"media_type": "STORIES", "upload_type": "resumable"}, timeout=60)
    _check(r)
    cid = r.json()["id"]
    uri = r.json().get("uri") or f"https://rupload.facebook.com/ig-api-upload/{GRAPH_VERSION}/{cid}"
    data = Path(video_path).read_bytes()
    _check(requests.post(uri, headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(len(data))}, data=data, timeout=600))
    return ig_publish(ig_id, token, cid, timeout=600)


# ----------------------------------------------------------------------
# Hosting helper: make a local file reachable at a public URL (IG needs this)
# ----------------------------------------------------------------------
def get_public_url(local_path, cfg):
    h = cfg.get("hosting", {})
    method = h.get("method", "copy")
    fname = os.path.basename(local_path)

    if method == "copy":
        serve_dir = Path(h["serve_dir"])
        serve_dir.mkdir(parents=True, exist_ok=True)
        serve_dir.joinpath(fname).write_bytes(Path(local_path).read_bytes())
        base = h.get("base_url", "").rstrip("/")
        if not base:
            raise ValueError("hosting.base_url is required for method=copy")
        return f"{base}/{fname}"

    if method == "imgur":
        if not local_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            raise ValueError("imgur hosting supports images only; use method=copy for video")
        client_id = h.get("imgur_client_id")
        if not client_id:
            raise ValueError("hosting.imgur_client_id is required for method=imgur")
        r = requests.post("https://api.imgur.com/3/image",
                          headers={"Authorization": f"Client-ID {client_id}"},
                          files={"image": open(local_path, "rb")}, timeout=30)
        _check(r)
        return r.json()["data"]["link"]

    raise ValueError(f"Unknown hosting method: {method}")

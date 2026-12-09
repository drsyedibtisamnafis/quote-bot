"""
replier.py - Zoya answers the comments on her Reels by herself (free, runs on GitHub).

How it works
  1. Looks at the Reels of the last few days on the Facebook Page and on Instagram.
  2. Finds comments that have no answer from Zoya yet.
  3. Skips spam, links, rude/hateful comments and Zoya's own comments.
  4. A small free AI model (Qwen2.5-1.5B-Instruct, Apache-2.0, runs on the GitHub computer,
     no API key, no cost) reads the comment and the quote of that Reel and writes a short, warm,
     personal answer - in the person's language, with their first name when it is known.
  5. Posts the answer under the comment, waits a little (looks human, avoids spam filters),
     and remembers the comment in data/posted.json so it is never answered twice.

Needs these extra permissions in the Page token (otherwise it just prints a note and skips):
  Facebook : pages_manage_engagement, pages_read_user_content
  Instagram: instagram_manage_comments
Nothing here can stop or break the Reel posting - every problem is only printed.
"""
import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
GRAPH = f"https://graph.facebook.com/{os.getenv('GRAPH_API_VERSION', 'v27.0')}"
# Qwen3-4B-Instruct-2507 (Apache-2.0: free, commercial use OK), 4-bit, 2.5 GB, runs on the GitHub CPU
MODEL_URL = "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
MODEL_DIR = Path(os.getenv("ZOYA_LLM_DIR", Path.home() / ".cache" / "zoya_llm"))
LLAMA_PKG = "llama-cpp-python==0.3.38"
LLAMA_INDEX = "https://abetlen.github.io/llama-cpp-python/whl/cpu"

FB_SCOPES = {"pages_manage_engagement", "pages_read_user_content"}
IG_SCOPES = {"instagram_manage_comments"}

SPAM = re.compile(
    r"(https?://|www\.|\w\.com\b|\w\.in/|\.ly\b|bit\.ly|t\.me|wa\.me|\bdm\b|\bd\.m\b|inbox me|message me|"
    r"check (out )?my|visit my|follow me|follow back|\bf4f\b|\bl4l\b|sub4sub|promo|promotion|collab|"
    r"giveaway|crypto|bitcoin|forex|earn \$|earn money|make money|whatsapp|telegram|"
    r"\d{9,}|onlyfans|free followers|send me)", re.I)
RUDE = re.compile(
    r"\b(fuck|f\*ck|fck|shit|bitch|bastard|asshole|slut|whore|dick|pussy|cunt|retard|"
    r"chutiya|madarchod|behenchod|bhenchod|gandu|harami|kutta|kutti|randi|saala|"
    r"terrorist|kill yourself|kys)\b", re.I)
CRISIS = re.compile(r"(suicid|kill myself|end my life|want to die|self.?harm|cut myself|no reason to live|"
                    r"khudkushi|mar jana chahti|mar jana chahta)", re.I)

SYSTEM = (
    "You are Zoya Fatima, a kind, calm, encouraging young woman who posts daily motivational quote Reels. "
    "You reply to comments under your Reels. Write ONE short reply: 1-2 sentences, under 200 characters.\n"
    "Rules:\n"
    "- Sound like a real, warm person, not a brand. React to what THEY wrote; never generic.\n"
    "- Use the first name once only if it is given. Never invent a name.\n"
    "- Reply in the language named in 'Reply language'.\n"
    "- If they answered your question, appreciate their answer. If they asked something, answer it simply.\n"
    "- If they only wrote praise or emojis, thank them warmly in a fresh way.\n"
    "- At most one emoji, only from: 💛 🌿 🌸 ✨ 🙏 😊 🤍 💪 🌱 ☀️. No hashtags, links or @mentions.\n"
    "- Never ask them to like, follow, share or comment. No promises. No religion, politics, medical, legal "
    "or money advice.\n"
    "- Output only the reply text."
)

EXAMPLES = [
    ("Your Reel's quote: \"Small steps every day lead to big results.\"\nCommenter's first name: Sara\n"
     "Reply language: English\nTheir comment: I needed this today 😭",
     "Sara, I'm so glad it found you today 💛 One small step is enough - be gentle with yourself."),
    ("Your Reel's quote: \"Courage is not the absence of fear.\"\nCommenter's first name: (unknown)\n"
     "Reply language: Hinglish (Hindi written in English letters)\nTheir comment: Kal mera exam hai, bahut dar lag raha hai",
     "Dar lagna normal hai, iska matlab hai tumhe sach mein fark padta hai 🌿 Kal bas apna best do, tum kar loge."),
    ("Your Reel's quote: \"Discipline beats motivation.\"\nCommenter's first name: Ali\n"
     "Reply language: English\nTheir comment: How do you stay consistent every day?",
     "On slow days I make the step tiny, Ali - even five minutes counts 🌱 Showing up matters more than feeling ready."),
    ("Your Reel's quote: \"Believe you can and you're halfway there.\"\nCommenter's first name: (unknown)\n"
     "Reply language: English\nTheir comment: 🔥🔥🔥",
     "Thank you! Keep that fire burning all day ✨"),
]

EMOJI_OK = set("💛🌿🌸✨🙏😊🤍💪🌱☀")
HINGLISH = re.compile(r"\b(hai|hain|mein|mujhe|kya|nahi|nahin|bahut|bohot|karo|karna|aap|tum|hota|hoti|kar|raha|rahi|"
                      r"mera|meri|tera|teri|apna|kuch|sab|accha|acha|bilkul|zindagi|dil|yaar|kaise|kyun|thoda)\b", re.I)
BANGLISH = re.compile(r"\b(ami|tumi|apni|kemon|bhalo|achi|korbo|korte|amar|tomar|khub|ekta|hobe|na ki)\b", re.I)


def _lang(text):
    if re.search(r"[\u0980-\u09FF]", text):
        return "Bengali (Bangla script)"
    if re.search(r"[\u0900-\u097F]", text):
        return "Hindi (Devanagari script)"
    if re.search(r"[\u0600-\u06FF]", text):
        return "Urdu (Urdu script)"
    if len(BANGLISH.findall(text)) >= 2:
        return "Banglish (Bengali written in English letters)"
    if len(HINGLISH.findall(text)) >= 2:
        return "Hinglish (Hindi written in English letters)"
    if not re.search(r"[A-Za-z]", text):
        return "English"
    return "the same language as the comment (English if unsure)"


def _emoji_fix(t):
    """keep at most one emoji, and only friendly, non-religious ones"""
    out, seen = [], 0
    for ch in t:
        if unicodedata.category(ch) in ("So", "Sk", "Cs", "Co") or ch in "\ufe0f\u200d\u20e3":
            if ch in EMOJI_OK and seen == 0:
                out.append(ch); seen += 1
            continue
        out.append(ch)
    return re.sub(r"\s+([.,!?])", r"\1", re.sub(r"\s+", " ", "".join(out))).strip()


# ----------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------
def _get(path, token, **params):
    r = requests.get(f"{GRAPH}/{path}", params={"access_token": token, **params}, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(_err(r))
    return r.json()


def _post(path, token, **data):
    r = requests.post(f"{GRAPH}/{path}", params={"access_token": token}, data=data, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(_err(r))
    return r.json()


def _err(r):
    try:
        e = r.json().get("error", {})
        return f"{e.get('message')} (code {e.get('code')})"
    except Exception:
        return f"HTTP {r.status_code}"


def _when(s):
    try:
        return datetime.fromisoformat(s.replace("+0000", "+00:00"))
    except Exception:
        return datetime.now(timezone.utc)


def _first_name(full):
    for part in (full or "").split():
        part = re.sub(r"[^\w]", "", part)
        if part.isalpha() and 2 <= len(part) <= 14:
            return part.capitalize() if part.isascii() else part
    return ""


def _quote_of(caption):
    """First lines of the Reel caption = the quote + author (gives the AI the context)."""
    lines = [l.strip() for l in (caption or "").splitlines() if l.strip() and not l.strip().startswith("#")]
    return " ".join(lines[:3])[:350]


def _clean(text):
    t = (text or "").strip().strip('"').strip("“”").strip()
    t = re.sub(r"^(zoya( fatima)?|reply)\s*:\s*", "", t, flags=re.I)
    t = re.sub(r"https?://\S+|www\.\S+", "", t)
    t = re.sub(r"#\w+", "", t)
    t = re.sub(r"@\w+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > 230:                      # cut at the last full sentence
        cut = max(t[:230].rfind(". "), t[:230].rfind("! "), t[:230].rfind("? "))
        t = t[:cut + 1] if cut > 40 else t[:227].rsplit(" ", 1)[0] + "…"
    return t


def _bad_reply(t):
    return (len(t) < 3 or SPAM.search(t) or RUDE.search(t) or
            re.search(r"\b(follow|subscribe|like and share|share this|comment below)\b", t, re.I) or
            re.search(r"\b(as an ai|language model|assistant)\b", t, re.I))


# ----------------------------------------------------------------------------------------------
# the free AI writer
# ----------------------------------------------------------------------------------------------
class Writer:
    def __init__(self, model_url=None):
        self.url = model_url or MODEL_URL
        self.file = MODEL_DIR / self.url.rsplit("/", 1)[-1]
        self.llm = None
        self.recent = []
        self.deadline = None          # never let loading run past the time limit of this round

    def _left(self):
        return (self.deadline - time.time()) if self.deadline else 3600

    def load(self):
        if self.llm is not None:
            return self.llm is not False
        if self._left() < 300:
            return False                  # not enough time to get the AI ready - ready-made reply this time
        try:
            try:
                import llama_cpp  # noqa: F401
            except ImportError:
                print("   [reply] installing the free AI writer…", flush=True)
                subprocess.run([sys.executable, "-m", "pip", "install", "-q", LLAMA_PKG, "--only-binary=:all:",
                                "--extra-index-url", LLAMA_INDEX], check=True, timeout=max(30, min(300, self._left() - 200)))
            if not self.file.exists():
                print("   [reply] downloading the free AI model (about 2.5 GB, takes ~1 min)…", flush=True)
                self.file.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.file.with_suffix(".part")
                with requests.get(self.url, stream=True, timeout=(15, 60)) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 22):
                            f.write(chunk)
                            if self._left() < 90:
                                raise TimeoutError("download too slow for this round")
                tmp.rename(self.file)
            from llama_cpp import Llama
            self.llm = Llama(model_path=str(self.file), n_ctx=2048, n_threads=os.cpu_count() or 2,
                             verbose=False, seed=random.randint(1, 10 ** 6))
            return True
        except TimeoutError as e:
            print(f"   [reply] AI writer not ready in time ({e}) - ready-made replies this round")
            return False
        except Exception as e:
            print(f"   [reply] AI writer not available ({e}) - using short ready-made replies")
            self.llm = False
            return False

    def write(self, comment, name, quote, platform):
        if CRISIS.search(comment):
            n = f", {name}" if name else ""
            return (f"Thank you for trusting me with this{n}. You are not alone 💛 Please talk to someone you trust "
                    f"today, or call a helpline - in India, Tele-MANAS 14416 is free, 24/7.")
        if self.load():
            user = (f"Your Reel's quote: {quote}\n"
                    f"Commenter's first name: {name or '(unknown)'}\n"
                    f"Reply language: {_lang(comment)}\n"
                    f"Their comment: {comment}")
            msgs = [{"role": "system", "content": SYSTEM}]
            for u, a in EXAMPLES:
                msgs += [{"role": "user", "content": u}, {"role": "assistant", "content": a}]
            msgs.append({"role": "user", "content": user})
            for _ in range(3):
                try:
                    out = self.llm.create_chat_completion(messages=msgs, max_tokens=90, temperature=0.75,
                                                          top_p=0.9, repeat_penalty=1.1)
                    t = _emoji_fix(_clean(out["choices"][0]["message"]["content"]))
                    if not _bad_reply(t) and t.lower() not in self.recent:
                        self.recent = (self.recent + [t.lower()])[-50:]
                        return t
                except Exception as e:
                    print(f"   [reply] AI error: {e}")
                    break
        elif self.llm is None:
            return None                   # AI not ready yet (time limit) - answer next round instead
        return self.fallback(comment, name)

    @staticmethod
    def fallback(comment, name):
        n = f", {name}" if name else ""
        if not re.search(r"[A-Za-z\u0900-\u097F\u0600-\u06FF\u0980-\u09FF]", comment):   # emojis only
            return random.choice(["💛", "🌿💛", "Thank you 💛", "🙏💛"])
        return random.choice([
            f"Thank you so much{n} 💛 I'm really glad this one spoke to you.",
            f"This made me smile{n}. Thank you for sharing your thoughts 🌿",
            f"So beautifully said{n}. Keep going, one small step at a time 💛",
            f"Thank you for being here{n} 🌸 Your words mean a lot.",
        ])


# ----------------------------------------------------------------------------------------------
# reading comments
# ----------------------------------------------------------------------------------------------
def _fb_comments(page_id, token, since, max_posts):
    try:
        vids = _get(f"{page_id}/video_reels", token, fields="id,description,created_time", limit=max_posts).get("data", [])
    except Exception:
        vids = _get(f"{page_id}/videos", token, fields="id,description,created_time", limit=max_posts).get("data", [])
    out = []
    for v in vids:
        if _when(v.get("created_time", "")) < since:
            continue
        quote = _quote_of(v.get("description"))
        data = _get(f"{v['id']}/comments", token, filter="toplevel", order="reverse_chronological", limit=50,
                    fields="id,message,created_time,from{id,name},comments.limit(25){from{id}}").get("data", [])
        for c in data:
            who = c.get("from") or {}
            replied = any((r.get("from") or {}).get("id") == str(page_id)
                          for r in (c.get("comments") or {}).get("data", []))
            out.append({"platform": "facebook", "id": c["id"], "text": c.get("message", ""),
                        "user": who.get("id", ""), "name": _first_name(who.get("name", "")),
                        "own": who.get("id") == str(page_id), "replied": replied,
                        "time": _when(c.get("created_time", "")), "post": v["id"], "quote": quote})
    return out


def _ig_comments(ig_id, ig_user, token, since, max_posts):
    media = _get(f"{ig_id}/media", token, fields="id,caption,timestamp,comments_count", limit=max_posts).get("data", [])
    out = []
    for m in media:
        if _when(m.get("timestamp", "")) < since or not m.get("comments_count"):
            continue
        quote = _quote_of(m.get("caption"))
        data = _get(f"{m['id']}/comments", token, limit=50,
                    fields="id,text,timestamp,username,from{id,username},replies{username}").get("data", [])
        for c in data:
            user = c.get("username") or (c.get("from") or {}).get("username", "")
            replied = any(r.get("username") == ig_user for r in (c.get("replies") or {}).get("data", []))
            out.append({"platform": "instagram", "id": c["id"], "text": c.get("text", ""),
                        "user": user, "name": "", "ig_username": user,
                        "own": bool(ig_user) and user == ig_user, "replied": replied,
                        "time": _when(c.get("timestamp", "")), "post": m["id"], "quote": quote})
    return out


def _ig_name_hint(username):
    """'rahul_sharma07' -> 'Rahul' only when it clearly looks like a name, else ''."""
    first = re.split(r"[._\d]+", username or "")[0]
    if first.isalpha() and 3 <= len(first) <= 10 and not re.search(
            r"(official|the|real|its|im|life|world|quotes|daily|vibes|store|shop|page|king|queen|boy|girl|baby|"
            r"love|insta|gram|motivation|india|music)", first, re.I):
        return first.capitalize()
    return ""


def _scopes():
    try:
        return set(json.loads((BASE / "data" / "token_status.json").read_text()).get("scopes", []))
    except Exception:
        return set()


# ----------------------------------------------------------------------------------------------
# main entry
# ----------------------------------------------------------------------------------------------
def run(cfg, env, db, minutes, writer=None):
    """Answer new comments for at most `minutes`. Returns the number of replies posted."""
    rc = (cfg.get("replies") or {})
    if not rc.get("enabled", False) or minutes < 1:
        return 0
    token, page_id = env.get("FB_PAGE_ACCESS_TOKEN"), env.get("FB_PAGE_ID")
    if not token or not page_id:
        return 0
    deadline = time.time() + minutes * 60
    since = datetime.now(timezone.utc) - timedelta(days=float(rc.get("days_back", 7)))
    max_posts = int(rc.get("posts_to_check", 14))
    scopes = _scopes()
    done = set(db.data.setdefault("replied", []))
    found = []

    if rc.get("facebook", True):
        if scopes and not FB_SCOPES <= scopes:
            print(f"   [reply] Facebook: token needs {', '.join(sorted(FB_SCOPES - scopes))} - skipping FB replies")
        else:
            try:
                found += _fb_comments(page_id, token, since, max_posts)
            except Exception as e:
                print(f"   [reply] Facebook comments not readable: {e}")
    if rc.get("instagram", True):
        if scopes and not IG_SCOPES <= scopes:
            print(f"   [reply] Instagram: token needs {', '.join(sorted(IG_SCOPES - scopes))} - skipping IG replies")
        else:
            try:
                import publishers
                ig_id, ig_user = publishers.ig_find_account(page_id, token)
                if ig_id:
                    found += _ig_comments(ig_id, ig_user, token, since, max_posts)
            except Exception as e:
                print(f"   [reply] Instagram comments not readable: {e}")

    todo, per_user = [], {}
    for c in sorted(found, key=lambda c: c["time"]):          # oldest first = fair
        if c["own"] or c["replied"] or c["id"] in done or not c["text"].strip():
            continue
        if SPAM.search(c["text"]) or RUDE.search(c["text"]):
            print(f"   [reply] skipped (spam/rude) on {c['platform']}")
            done.add(c["id"]); db.data["replied"].append(c["id"])
            continue
        key = (c["platform"], c["post"], c["user"])
        per_user[key] = per_user.get(key, 0) + 1
        if c["user"] and per_user[key] > int(rc.get("max_per_person_per_post", 2)):
            continue
        todo.append(c)
    todo = todo[: int(rc.get("max_per_run", 40))]
    print(f"   [reply] {len(found)} comment(s) checked, {len(todo)} need an answer")
    if not todo:
        db.save()
        return 0

    writer = writer or Writer(rc.get("model_url"))
    writer.deadline = deadline
    sent = 0
    for c in todo:
        if time.time() > deadline - 20:
            print("   [reply] time is up - the rest will be answered next run")
            break
        name = c["name"] or _ig_name_hint(c.get("ig_username", ""))
        text = writer.write(c["text"][:500], name, c["quote"], c["platform"])
        if text is None:
            print("   [reply] not enough time to start the AI - the comments will be answered next round")
            break
        try:
            if c["platform"] == "facebook":
                _post(f"{c['id']}/comments", token, message=text)
            else:
                _post(f"{c['id']}/replies", token, message=text)
            sent += 1
            print(f"   [reply] {c['platform']}: answered a comment ({len(text)} chars)")
        except Exception as e:
            msg = str(e)
            print(f"   [reply] {c['platform']} reply failed: {msg[:160]}")
            if "(#10)" in msg or "(#200)" in msg or "permission" in msg.lower():
                break                                        # no permission - stop, try next run
            if "code 368" in msg or "code 4)" in msg or "code 32)" in msg:
                print("   [reply] Meta asked to slow down - stopping for now")
                break
            continue
        done.add(c["id"])
        db.data["replied"].append(c["id"])
        db.data["replied"] = db.data["replied"][-3000:]
        db.save()
        lo, hi = rc.get("pause_seconds", [25, 60])
        time.sleep(min(random.uniform(lo, hi), max(0, deadline - time.time())))
    db.save()
    print(f"   [reply] posted {sent} answer(s)")
    return sent


if __name__ == "__main__":       # local test of the writer only:  python replier.py "your comment"
    w = Writer()
    q = '"Small steps every day lead to big results." — Unknown'
    for txt in (sys.argv[1:] or ["This is exactly what I needed today, thank you!"]):
        t0 = time.time()
        print(w.write(txt, "", q, "instagram"), f"  ({time.time() - t0:.1f}s)")

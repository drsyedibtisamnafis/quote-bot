"""
seo_caption.py — SEO-friendly caption + 5 relevant hashtags for every Reel (free, no API needed).

Why only 5 hashtags?
  Since 18 Dec 2025 Instagram allows max 5 hashtags per post/Reel (more can make the post fail).
  Instagram & Facebook search now read the KEYWORDS in the caption, so the caption itself is
  written with search keywords (e.g. "motivational quote", "success mindset", "Swami Vivekananda").

Caption layout
  1. Hook line with the main keyword         (first line = what people/search see first)
  2. The quote + author
  3. SEO sentence with topic + author + nature keywords
  4. Call to action (comment / save / share) + follow line
  5. Credit line(s)
  6. 5 hashtags at the END, chosen from: niche + quote topic + author + background scene

Optional: set caption.ai.enabled=true + a FREE OpenAI-compatible key (Groq, Gemini, OpenRouter)
to let an AI write the hook/SEO line. Rule-based captions are always the fallback.
"""
import json
import os
import random
import re

import requests

# ---------------------------------------------------------------- topic library
# keywords: words that detect the topic in the quote
# seo:      the search phrase used in the caption
# tags:     relevant, specific hashtags for this topic
# hooks:    first lines (keyword-rich, curiosity)
TOPICS = {
    "success": {
        "keywords": ["success", "succeed", "achieve", "achievement", "win", "goal", "goals", "ahead", "result"],
        "seo": "success mindset",
        "tags": ["#successmindset", "#successquotes", "#goalsetting", "#achievegoals"],
        "hooks": ["The success mindset in one line 💯", "Read this before you chase your goals 🎯",
                  "Every successful person knows this 👇"],
    },
    "dreams": {
        "keywords": ["dream", "dreams", "imagine", "vision", "future", "believe"],
        "seo": "dreams and big goals",
        "tags": ["#followyourdreams", "#dreambig", "#believeinyourself", "#visionboard"],
        "hooks": ["For everyone chasing a big dream ✨", "Your dreams are valid — read this 🌙",
                  "Dream big, then read this 👇"],
    },
    "courage": {
        "keywords": ["fear", "afraid", "courage", "brave", "risk", "dare", "bold"],
        "seo": "courage and overcoming fear",
        "tags": ["#overcomefear", "#couragequotes", "#bebrave", "#fearless"],
        "hooks": ["Feeling scared? Read this 🦁", "Courage is a choice — here's proof 💪",
                  "Fear is loud. This is louder 👇"],
    },
    "discipline": {
        "keywords": ["work", "hard", "discipline", "habit", "effort", "persist", "persistence",
                     "keep going", "stop", "slowly", "practice", "consistency", "hustle"],
        "seo": "discipline and hard work",
        "tags": ["#disciplinequotes", "#hardworkpaysoff", "#consistencyiskey", "#nevergiveup"],
        "hooks": ["Discipline beats motivation. Here's why 🔥", "Don't quit today — read this first 💪",
                  "Hard work quote you need today 👇"],
    },
    "life": {
        "keywords": ["life", "live", "living", "journey", "world", "day", "today"],
        "seo": "life lessons",
        "tags": ["#lifelessons", "#lifequotes", "#wordsofwisdom", "#deepthoughts"],
        "hooks": ["A life lesson worth saving 📌", "Life hits different after reading this 🌿",
                  "One line. A whole life lesson 👇"],
    },
    "happiness": {
        "keywords": ["happy", "happiness", "joy", "smile", "enjoy", "gratitude", "grateful"],
        "seo": "happiness and positivity",
        "tags": ["#happinessquotes", "#positivevibes", "#gratitude", "#choosejoy"],
        "hooks": ["A little reminder to be happy today 😊", "Positive vibes only — read this ☀️",
                  "Save this for a bad day 💛"],
    },
    "mindset": {
        "keywords": ["mind", "think", "thought", "thoughts", "attitude", "positive", "mindset", "believe"],
        "seo": "positive mindset",
        "tags": ["#positivemindset", "#mindsetmatters", "#growthmindset", "#mindsetcoach"],
        "hooks": ["Change your mindset, change your life 🧠", "Your thoughts shape your future 👇",
                  "Mindset shift of the day 💡"],
    },
    "resilience": {
        "keywords": ["fail", "failure", "fall", "rise", "storm", "tough", "difficult", "difficulty",
                     "struggle", "pain", "hardship", "obstacle", "again",
                     "give up", "giving up", "quit", "never give up", "never quit"],
        "seo": "resilience and never giving up",
        "tags": ["#resilience", "#nevergiveup", "#keepgoing", "#strongmind"],
        "hooks": ["Going through a tough time? Read this 🌧️", "Fall seven times, rise eight 💪",
                  "For anyone who feels like giving up 👇"],
    },
    "wisdom": {
        "keywords": ["wisdom", "wise", "learn", "knowledge", "truth", "know", "understand", "idea"],
        "seo": "wisdom",
        "tags": ["#wisdomquotes", "#wordsofwisdom", "#philosophy", "#selfgrowth"],
        "hooks": ["Ancient wisdom, modern life 📜", "Words of wisdom for today 🌿",
                  "Read this slowly 👇"],
    },
    "change": {
        "keywords": ["change", "grow", "growth", "start", "begin", "new", "step", "transform"],
        "seo": "self improvement",
        "tags": ["#selfimprovement", "#personalgrowth", "#newbeginnings", "#levelup"],
        "hooks": ["Your sign to start today 🚀", "Small steps, big change 👇",
                  "Self-improvement starts with one thought 💡"],
    },
    "confidence": {
        "keywords": ["yourself", "self", "confidence", "confident", "worth", "strong", "strength", "power"],
        "seo": "self confidence",
        "tags": ["#selfconfidence", "#selfbelief", "#selflove", "#innerstrength"],
        "hooks": ["You are stronger than you think 💪", "Self-belief changes everything ✨",
                  "Confidence boost of the day 👇"],
    },
    "time": {
        "keywords": ["time", "moment", "now", "patience", "wait", "tomorrow", "yesterday"],
        "seo": "time and patience",
        "tags": ["#timeispriceless", "#patience", "#livethemoment", "#mindfulness"],
        "hooks": ["Time is the one thing you can't get back ⏳", "Patience pays — read this 👇",
                  "A reminder about time ⏳"],
    },
}
DEFAULT_TOPIC = "mindset"

# Background scene → keyword + hashtag (matched against the clip description / search word)
SCENES = [
    (["waterfall", "falls", "cascade"], "waterfall", "#waterfallvibes"),
    (["rain", "rainy", "raining", "raindrop"], "rain", "#rainvibes"),
    (["ocean", "sea", "wave", "beach", "shore", "coast", "bay", "island", "lagoon"], "ocean", "#oceanvibes"),
    (["sunset", "sunrise", "sun "], "sunset", "#sunsetvibes"),
    (["forest", "jungle", "trees", "woods", "tree"], "forest", "#forestvibes"),
    (["mountain", "hills", "valley", "canyon", "peak", "alps", "snow", "glacier"], "mountain", "#mountainvibes"),
    (["river", "creek", "stream"], "river", "#naturevibes"),
    (["cloud", "sky", "stars", "aurora", "night"], "sky", "#skylovers"),
    (["lake", "pond"], "lake", "#lakeview"),
    (["flower", "meadow", "field", "sunflower", "grass"], "nature", "#naturelovers"),
]

# Niche / reach tags (one is used per post, rotated)
NICHE_TAGS = ["#motivationalquotes", "#dailymotivation", "#quoteoftheday",
              "#inspirationalquotes", "#motivationdaily"]

# Facebook lowers the reach of "Comment YES / Tag a friend / Share this" posts
# (engagement bait), so only real questions and "save" are used.
CTAS = [
    "📌 Save this for the days you need it.",
    "💬 Which line hit you the most? I'd love to know why.",
]
FOLLOWS = [
    "Follow for daily motivational quotes 🌿",
    "Follow for a new motivational reel every day ✨",
    "Follow for daily motivation & life lessons 🙌",
]


# ---------------------------------------------------------------- helpers
def _clean_tag(t):
    t = "#" + re.sub(r"[^0-9a-zA-Z_]", "", t.lstrip("#"))
    return t.lower() if 3 < len(t) <= 30 else ""


def detect_topics(quote):
    low = " " + re.sub(r"[^a-z ]", " ", quote.lower()) + " "
    scores = {}
    for name, t in TOPICS.items():
        s = sum(1 for k in t["keywords"] if f" {k} " in low or (" " in k and k in low))
        if s:
            scores[name] = s
    ranked = sorted(scores, key=lambda n: -scores[n])
    return ranked or [DEFAULT_TOPIC]


def has_motivational_topic(quote):
    """True if the quote matches at least one motivational topic (used to filter quotes)."""
    low = " " + re.sub(r"[^a-z ]", " ", quote.lower()) + " "
    return any(f" {k} " in low or (" " in k and k in low)
               for t in TOPICS.values() for k in t["keywords"])


def detect_scene(desc):
    low = f" {(desc or '').lower()} "
    for words, kw, tag in SCENES:
        if any(w in low for w in words):
            return kw, tag
    return "nature", "#naturevibes"


def author_tag(author):
    if not author or author.lower() in ("unknown", "anonymous"):
        return ""
    return _clean_tag(author.replace(".", "").replace(" ", ""))


def build_hashtags(quote, author, scene_desc, rng, max_tags=5):
    topics = detect_topics(quote)
    tags = [rng.choice(NICHE_TAGS)]
    t1 = TOPICS[topics[0]]["tags"]
    tags += rng.sample(t1, 2)                          # 2 tags for the main topic
    a = author_tag(author)
    if a:
        tags.append(a)                                 # author (great for search)
    elif len(topics) > 1:
        tags.append(rng.choice(TOPICS[topics[1]]["tags"]))
    tags.append(detect_scene(scene_desc)[1])           # background scene
    out = []
    for t in tags:                                     # clean, dedupe, hard-cap
        c = _clean_tag(t)
        if c and c not in out:
            out.append(c)
    while len(out) < max_tags:                         # top up if duplicates were removed
        c = _clean_tag(rng.choice(TOPICS[topics[-1]]["tags"] + NICHE_TAGS))
        if c not in out:
            out.append(c)
    return out[:max_tags]


# ---------------------------------------------------------------- optional AI writer
def _ai_lines(quote, author, topic_seo, scene, cfg):
    ai = cfg.get("caption", {}).get("ai", {})
    key = os.getenv(ai.get("api_key_env", "AI_API_KEY"), "")
    if not ai.get("enabled") or not key:
        return None
    prompt = (
        "Write for an Instagram/Facebook motivational quote Reel. Return ONLY JSON with keys "
        '"hook" (max 60 chars, includes a search keyword, 1 emoji) and "seo" (1-2 natural '
        "sentences, max 220 chars, include the keywords: motivational quote, "
        f"{topic_seo}, {author}, {scene}). No hashtags.\n"
        f'Quote: "{quote}" — {author}'
    )
    try:
        r = requests.post(ai.get("base_url", "https://api.groq.com/openai/v1").rstrip("/") + "/chat/completions",
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": ai.get("model", "llama-3.1-8b-instant"),
                                "messages": [{"role": "user", "content": prompt}],
                                "temperature": 0.8}, timeout=30)
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
        data = json.loads(txt[txt.find("{"): txt.rfind("}") + 1])
        hook, seo = str(data.get("hook", "")).strip(), str(data.get("seo", "")).strip()
        if hook and seo and "#" not in hook + seo:
            return hook[:80], seo[:300]
    except Exception as e:
        print(f"   [caption] AI writer failed, using built-in captions: {e}")
    return None


# ---------------------------------------------------------------- main entry
def build_caption(quote, author, scene_desc="", credits=None, cfg=None, question=None):
    cfg = cfg or {}
    ccfg = cfg.get("caption", {})
    rng = random.Random()
    topics = detect_topics(quote)
    t = TOPICS[topics[0]]
    scene_kw, _ = detect_scene(scene_desc)
    author = author or "Unknown"
    by = f" by {author}" if author != "Unknown" else ""

    ai = _ai_lines(quote, author, t["seo"], scene_kw, cfg)
    if ai:
        hook, seo = ai
    else:
        hook = rng.choice(t["hooks"])
        seo = rng.choice([
            f"A powerful motivational quote{by} about {t['seo']} — watch it come alive over a calm {scene_kw} scene.",
            f"Today's motivational quote{by} is all about {t['seo']}. Let this peaceful {scene_kw} reel reset your mind.",
            f"Daily inspiration on {t['seo']}: a motivational quote{by}, paired with relaxing {scene_kw} visuals to start your day right.",
        ])

    tags = build_hashtags(quote, author, scene_desc, rng, int(ccfg.get("max_hashtags", 5)))
    brand = ccfg.get("brand_line", "").strip()

    parts = [hook, "", f"“{quote}”", f"— {author}", "", seo, "",
             f"💬 {question}" if question else rng.choice(CTAS), brand or rng.choice(FOLLOWS)]
    for c in credits or []:
        if c:
            parts.append(c)
    parts += ["", " ".join(tags)]
    caption = "\n".join(parts).strip()
    return caption[:2200], tags


if __name__ == "__main__":  # quick preview: python seo_caption.py
    for q, a, s in [
        ("Arise, awake, and stop not till the goal is reached.", "Swami Vivekananda", "raining in a cloud forest"),
        ("Everything you've ever wanted is on the other side of fear.", "George Addair", "flying over the sea at sunset"),
        ("Life is a challenge, meet it! Life is a dream, realize it!", "Sathya Sai Baba", "dreamlike waterfalls in the forest"),
    ]:
        cap, tags = build_caption(q, a, s, ["Background: Mixkit (free license)"])
        print(cap, "\n", "-" * 60)

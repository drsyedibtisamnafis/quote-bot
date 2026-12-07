"""
talks.py — what Zoya says AFTER the quote (makes the Reel about 60 seconds).

  1. a short, simple explanation of the quote (about 30 seconds of speech)
  2. a real, personal question related to the quote, so people answer in the comments

The texts are hand-written for every quote in quote_talks.json (free, no AI service needed).
A quote that has no written text gets a gentle explanation + question that matches its topic.

Note: Facebook lowers the reach of "Comment YES / type 1, 2, 3 / tag a friend" posts
(engagement bait), so every question is a real, open question about the viewer's life.
"""
import json
import random
from pathlib import Path

TALKS_FILE = Path(__file__).resolve().parent / "quote_talks.json"
_cache = None


def _key(q):
    return " ".join((q or "").strip().strip('"').split()).lower()


def _data():
    global _cache
    if _cache is None:
        try:
            raw = json.loads(TALKS_FILE.read_text(encoding="utf-8"))
            _cache = {_key(k): v for k, v in raw.items()}
        except Exception as e:
            print(f"   [talk] could not read {TALKS_FILE.name}: {e}")
            _cache = {}
    return _cache


def has_talk(quote):
    return _key(quote) in _data()


# ---- backup texts by topic (used only for quotes without a written text) ----
FALLBACK = {
    "success": (["Success is rarely one big moment. It is built quietly, through small choices you repeat every day, especially on the days nobody is watching. Results take time to show, so do not judge your progress too early. Keep your eyes on your goal, keep doing the work, and trust that every honest effort is adding up, even when you cannot see it yet."],
                ["What does success honestly mean to you right now, in this season of your life?",
                 "What is one goal you are quietly working on that nobody knows about yet?"]),
    "dreams": (["Every dream starts small, almost like a whisper in your heart. Many people ignore that whisper because they are afraid of failing or being judged. But dreams do not need perfect conditions. They need you to begin, and then to keep going, one small step at a time. Protect your dream, feed it with action, and give it the time it needs to grow."],
               ["What is the dream you think about most, but rarely say out loud?",
                "What is one small step you could take this week towards your biggest dream?"]),
    "courage": (["Courage is not the absence of fear. It is feeling afraid and still choosing to move forward. Every brave person you admire has felt their heart race and their hands shake. The difference is that they did not let fear make the final decision. You do not need to feel fearless. You just need to take the next step anyway."],
                ["What is one thing you would do tomorrow if you were not afraid at all?",
                 "When was the last time you were really brave, even though you were scared?"]),
    "discipline": (["Motivation comes and goes, but discipline is what carries you on the days you do not feel like it. It is not about being hard on yourself. It is about keeping small promises to yourself, again and again, until they become who you are. One good habit, repeated daily, can quietly change your entire life."],
                   ["What is one small promise to yourself that you want to keep every day this month?",
                    "Which habit has changed your life the most so far?"]),
    "life": (["Life does not come with a perfect map. There are good days, confusing days and days that test everything inside you. But every season teaches you something, and every season passes. Be patient with yourself. Notice the small blessings, learn from the hard moments, and keep moving forward at your own pace."],
             ["What is the most important lesson life has taught you so far?",
              "If you could tell your younger self one thing, what would it be?"]),
    "happiness": (["Happiness is not always found in big things. Very often, it lives in small moments, a kind word, a warm cup of tea, a quiet walk, a friend who understands you. When we stop waiting for one perfect day to be happy, we start noticing how much joy is already around us. Slow down today, and look for it."],
                  ["What is one small thing that always makes you happy, no matter what kind of day you had?",
                   "What made you smile today?"]),
    "mindset": (["Your thoughts shape the way you see everything. Two people can face the same problem, one sees a wall and the other sees a lesson. The good news is that your mindset is not fixed. You can train it, slowly, by choosing hopeful thoughts, kind words to yourself and the belief that you can grow."],
                ["What is one negative thought about yourself that you are trying to replace?",
                 "How do you stay positive when everything feels heavy?"]),
    "resilience": (["Everyone falls. Everyone gets hurt. What makes a person strong is not that they never break, but that they get up again, sometimes slowly, sometimes with tears, but they rise. If you are going through a hard time right now, be gentle with yourself. You have survived every difficult day so far, and you will survive this one too."],
                   ["What helped you get back up after the hardest fall of your life?",
                    "Has a difficult time ever made you stronger in a way you did not expect?"]),
    "wisdom": (["Wisdom does not come from knowing everything. It comes from experience, from mistakes, from listening more than we speak and from learning to see life with patience. The wisest people are often the most humble. They know there is always more to learn. Stay curious, stay humble, and let every experience teach you something."],
               ["What is the wisest advice anyone has ever given you?",
                "Who is the wisest person in your life, and what did they teach you?"]),
    "change": (["Change can feel scary, because it asks us to leave what we know. But nothing grows by staying the same. Every new chapter begins when we are brave enough to close the old one. You do not need to change everything at once. Start with one small step, and let change happen slowly, kindly and steadily."],
               ["What is one change you made that you are really proud of?",
                "What is one thing you want to change in your life this year?"]),
    "confidence": (["Confidence is not about thinking you are better than others. It is about trusting yourself enough to try, to speak and to take up space. It grows every time you keep a promise to yourself and every time you do something you were scared to do. You are more capable than you think. Start believing it."],
                   ["What is one thing that always helps you feel more confident?",
                    "When did you first realize you were stronger than you thought?"]),
    "time": (["Time is the one thing we can never get back. Yet so often, we spend it on worry, scrolling or waiting for the perfect moment. Today is a gift. Use a little of it for the things and people that truly matter to you. You do not need more time. You need to protect the time you already have."],
             ["If you had one extra free hour every day, how would you use it?",
              "What is one thing you want to stop wasting your time on?"]),
}


def get_talk(quote, author=""):
    """-> {"explain": str, "question": str}"""
    t = _data().get(_key(quote))
    if t:
        return {"explain": t["e"], "question": t["k"]}
    try:
        from seo_caption import detect_topics
        topic = detect_topics(quote)[0]
    except Exception:
        topic = "life"
    ex, qs = FALLBACK.get(topic, FALLBACK["life"])
    return {"explain": random.choice(ex), "question": random.choice(qs)}


def build_file(src_dir="talks_src"):
    """Merge talks_src/*.json (written by index of quotes_library.json) into quote_talks.json."""
    base = Path(__file__).resolve().parent
    lib = json.loads((base / "quotes_library.json").read_text(encoding="utf-8"))
    out = {}
    for f in sorted((base / src_dir).glob("*.json")):
        for x in json.loads(f.read_text(encoding="utf-8")):
            out[lib[x["i"]]["q"]] = {"e": x["e"], "k": x["k"]}
    TALKS_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


if __name__ == "__main__":
    d = build_file()
    lens = [len(v["e"].split()) for v in d.values()]
    print(f"{len(d)} quotes have a talk; explanation words min {min(lens)} max {max(lens)}")

"""
token_check.py — checks the Facebook Page token on every Reel run (GitHub only).

Writes data/token_status.json (dates and validity only - NEVER the token itself)
and returns a warning text if the token is broken or will stop working within 14 days.
A warning makes the GitHub run show ❌, and GitHub e-mails the owner, so nobody has to remember dates.
"""
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATUS = BASE / "data" / "token_status.json"
WARN_DAYS = 14


def _iso(ts):
    return "never" if not ts else datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec="seconds")


def check():
    token = os.getenv("FB_PAGE_ACCESS_TOKEN")
    if not token:
        return {"ok": False, "problem": "FB_PAGE_ACCESS_TOKEN is missing"}
    q = urllib.parse.urlencode({"input_token": token, "access_token": token})
    try:
        raw = urllib.request.urlopen(f"https://graph.facebook.com/v27.0/debug_token?{q}", timeout=30).read()
        d = json.loads(raw).get("data", {})
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read()).get("error", {})
        except Exception:
            err = {}
        if err.get("code") == 190:          # Facebook says: this token no longer works
            return {"ok": False, "is_valid": False, "problem": err.get("message", "token is not valid")[:200],
                    "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        return {"ok": None, "problem": f"could not check: HTTP {e.code}"}
    except Exception as e:
        return {"ok": None, "problem": f"could not check: {str(e)[:120]}"}
    now = datetime.now(timezone.utc).timestamp()
    exp, dexp = int(d.get("expires_at") or 0), int(d.get("data_access_expires_at") or 0)
    left = [int((t - now) // 86400) for t in (exp, dexp) if t]
    days_left = min(left) if left else None
    st = {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "type": d.get("type"),
        "is_valid": bool(d.get("is_valid")),
        "expires_at": _iso(exp),
        "data_access_expires_at": _iso(dexp),
        "days_left": days_left,
        "scopes": d.get("scopes", []),
    }
    need = {"pages_manage_engagement", "pages_read_user_content", "instagram_manage_comments",
            "instagram_basic", "instagram_content_publish"}
    st["missing_for_instagram_and_replies"] = sorted(need - set(st["scopes"]))   # info only, never fails the run
    if not st["is_valid"]:
        st["ok"], st["problem"] = False, (d.get("error") or {}).get("message", "token is not valid")
    elif days_left is not None and days_left <= WARN_DAYS:
        st["ok"], st["problem"] = False, f"token stops working in {days_left} day(s)"
    else:
        st["ok"] = True
    return st


def run():
    """Returns '' when all is fine, otherwise a short warning."""
    if os.getenv("GITHUB_ACTIONS") != "true":
        return ""
    try:
        st = check()
        STATUS.parent.mkdir(exist_ok=True)
        STATUS.write_text(json.dumps(st, indent=2) + "\n")
        print(f"[token] valid={st.get('is_valid')} expires={st.get('expires_at')} "
              f"data_access_until={st.get('data_access_expires_at')} days_left={st.get('days_left')}")
        g = lambda *a: subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True, timeout=120)
        g("config", "user.name", "quote-bot")
        g("config", "user.email", "quote-bot@users.noreply.github.com")
        g("add", "-f", "data/token_status.json")
        if g("diff", "--cached", "--quiet").returncode != 0:
            g("commit", "-m", "Token check")
            g("pull", "--rebase")
            g("push")
        if st.get("ok") is False:
            return "Facebook token: " + st.get("problem", "problem") + " - ask your helper to renew it."
    except Exception as e:
        print(f"[token] check skipped: {e}")
    return ""

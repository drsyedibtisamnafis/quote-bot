"""
check_setup.py — easy helper for the Facebook (and later Instagram) connection.

  python check_setup.py --make-token
      Paste the SHORT token from Graph API Explorer + your App ID + App Secret.
      It creates a PERMANENT Page Access Token (does not expire) and saves it in .env.

  python check_setup.py
      Checks everything: token valid? Page correct? permissions OK? Instagram linked?

  python check_setup.py --test-post
      Publishes one real Reel to your Page right now (same as: python main.py).
"""
import getpass
import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
ENV = BASE / ".env"
load_dotenv(ENV)
VER = os.getenv("GRAPH_API_VERSION", "v27.0")
G = f"https://graph.facebook.com/{VER}"
NEEDED = {"pages_manage_posts", "pages_read_engagement", "pages_show_list"}


def ok(m):   print(f"  ✅ {m}")
def bad(m):  print(f"  ❌ {m}")
def info(m): print(f"  ℹ️  {m}")


def save_env(key, value):
    text = ENV.read_text() if ENV.exists() else ""
    if re.search(rf"^{key}=.*$", text, flags=re.M):
        text = re.sub(rf"^{key}=.*$", f"{key}={value}", text, flags=re.M)
    else:
        text += f"\n{key}={value}\n"
    ENV.write_text(text)
    os.environ[key] = value


def get(path, token, **params):
    r = requests.get(f"{G}/{path}", params={"access_token": token, **params}, timeout=30)
    data = r.json()
    if "error" in data:
        raise RuntimeError(data["error"].get("message"))
    return data


# --------------------------------------------------------------------------- make token
def make_token():
    print("\n=== Create a PERMANENT Facebook Page token ===\n")
    app_id = os.getenv("FB_APP_ID") or input("App ID: ").strip()
    secret = os.getenv("FB_APP_SECRET") or getpass.getpass("App Secret (hidden while typing): ").strip()
    short = getpass.getpass("Short token from Graph API Explorer (hidden): ").strip()
    save_env("FB_APP_ID", app_id)
    save_env("FB_APP_SECRET", secret)

    # 1) short user token -> long-lived user token (60 days)
    r = requests.get(f"{G}/oauth/access_token", params={
        "grant_type": "fb_exchange_token", "client_id": app_id,
        "client_secret": secret, "fb_exchange_token": short}, timeout=30).json()
    if "access_token" not in r:
        bad(f"Could not extend token: {r.get('error', {}).get('message', r)}")
        info("Make sure you copied the token right after clicking 'Generate Access Token', "
             "and that the App ID/Secret are from the SAME app.")
        sys.exit(1)
    long_user = r["access_token"]
    ok("Got long-lived user token")

    # 2) long-lived user token -> Page token (no expiry)
    pages = get("me/accounts", long_user, fields="id,name,access_token,tasks").get("data", [])
    if not pages:
        bad("No Pages found. Did you select your Page in the login popup and allow pages_show_list?")
        sys.exit(1)
    want = os.getenv("FB_PAGE_ID", "")
    page = next((p for p in pages if p["id"] == want), None)
    if not page:
        print("\n  Pages you manage:")
        for i, p in enumerate(pages, 1):
            print(f"   {i}. {p['name']}  (id {p['id']})")
        if len(pages) == 1:
            page = pages[0]
        else:
            page = pages[int(input("  Which number is your quotes Page? ")) - 1]
        if want and want != page["id"]:
            info(f"Your link id {want} is different from the API Page id {page['id']} — using {page['id']}.")
    save_env("FB_PAGE_ID", page["id"])
    save_env("FB_PAGE_ACCESS_TOKEN", page["access_token"])
    ok(f"Saved PERMANENT Page token for: {page['name']} (id {page['id']})")
    if "CREATE_CONTENT" not in (page.get("tasks") or []):
        bad("You don't have 'create content' rights on this Page — make sure you are an admin.")
    print("\nNext: run  python check_setup.py   to verify, then  python main.py  to post your first Reel.\n")


# --------------------------------------------------------------------------- check
def check():
    print("\n=== Checking your setup ===\n")
    page_id, token = os.getenv("FB_PAGE_ID"), os.getenv("FB_PAGE_ACCESS_TOKEN")
    if not token:
        bad("FB_PAGE_ACCESS_TOKEN is empty → run:  python check_setup.py --make-token")
        return
    try:
        me = get("me", token, fields="id,name")
    except Exception as e:
        bad(f"Token not valid: {e}")
        info("Create a new one:  python check_setup.py --make-token")
        return
    if me["id"] != page_id:
        bad(f"This token belongs to '{me['name']}' (id {me['id']}), not Page id {page_id}. "
            "It must be a PAGE token → run --make-token")
        return
    ok(f"Token is a Page token for: {me['name']} (id {me['id']})")

    app_id, secret = os.getenv("FB_APP_ID"), os.getenv("FB_APP_SECRET")
    if app_id and secret:
        d = requests.get(f"{G}/debug_token", params={
            "input_token": token, "access_token": f"{app_id}|{secret}"}, timeout=30).json().get("data", {})
        scopes = set(d.get("scopes", []))
        miss = NEEDED - scopes
        ok("All posting permissions present") if not miss else bad(f"Missing permissions: {', '.join(miss)}")
        exp = d.get("expires_at", 0)
        ok("Token never expires") if exp == 0 else info(f"Token expires at unix time {exp} — run --make-token for a permanent one")

    try:
        pg = get(page_id, token, fields="name,link,followers_count,instagram_business_account{id,username}")
        ok(f"Page: {pg.get('name')}  followers: {pg.get('followers_count', '?')}")
        iga = pg.get("instagram_business_account")
        if iga:
            ok(f"Instagram linked: @{iga.get('username')} (IG_USER_ID {iga['id']})")
            if not os.getenv("IG_USER_ID"):
                save_env("IG_USER_ID", iga["id"])
                save_env("IG_ACCESS_TOKEN", token)
                ok("Saved IG_USER_ID + IG_ACCESS_TOKEN to .env")
        else:
            info("Instagram not linked yet (fine — Facebook-only for now)")
    except Exception as e:
        bad(f"Could not read Page: {e}")
    print("\nAll good? Post your first Reel with:  python main.py\n")


if __name__ == "__main__":
    if "--make-token" in sys.argv:
        make_token()
    elif "--test-post" in sys.argv:
        import main
        main.run_once(main.load_config())
    else:
        check()

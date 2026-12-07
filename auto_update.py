"""
auto_update.py — the bot updates its own code, no buttons needed.

Every time GitHub starts making a Reel, this looks in a public Google Drive folder
(config.yaml -> auto_update.drive_folder). If there is a newer file named
update-YYYYMMDD-HHMM.zip, it copies the code files from it into the repo, saves them
to GitHub, and restarts the bot so the new code is used straight away.

Safe by design:
  * only runs on GitHub Actions;
  * only plain code/data files in the zip's top folder are used (never .github/ or secrets);
  * every .py file must compile, otherwise nothing is changed;
  * any problem is only printed - the Reel is still made and posted as normal.
"""
import io
import os
import re
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

BASE = Path(__file__).resolve().parent
RECORD = BASE / "data" / "last_update.txt"
ALLOWED = {".py", ".yaml", ".yml", ".json", ".txt", ".md", ".jpg", ".jpeg", ".png", ".html", ".ttf"}
NAME_RE = re.compile(r"^update-(\d{8}-\d{4})\.zip$")
UA = {"User-Agent": "Mozilla/5.0"}


def _get(url, timeout=60):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout).read()


def list_folder(folder_id):
    """[(name, file_id)] of a Drive folder shared as 'anyone with the link' (no API key needed)."""
    html = _get(f"https://drive.google.com/embeddedfolderview?id={folder_id}#list").decode("utf-8", "replace")
    out = []
    for m in re.finditer(r'<a href="https://drive\.google\.com/file/d/([\w-]{20,})/[^"]*"[^>]*>(.*?)</a>', html, re.S):
        t = re.search(r'flip-entry-title">([^<]+)<', m.group(2))
        if t:
            out.append((t.group(1).strip(), m.group(1)))
    return out


def newest_update(folder_id):
    found = [(NAME_RE.match(n).group(1), n, fid) for n, fid in list_folder(folder_id) if NAME_RE.match(n)]
    return max(found)[1:] if found else (None, None)


def apply_zip(data, root=BASE):
    """Copy the top-level files of the zip into root. Returns the list of changed file names."""
    if not data.startswith(b"PK"):
        raise ValueError("download is not a zip")
    new_files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            parts = PurePosixPath(info.filename).parts
            if info.is_dir() or len(parts) != 2 or parts[1].startswith("."):
                continue                      # layout: <top folder>/<file>; sub-folders are skipped
            name = parts[1]
            if Path(name).suffix.lower() in ALLOWED and "/" not in name and "\\" not in name:
                new_files[name] = z.read(info)
    for name, content in new_files.items():   # all code must compile before anything is written
        if name.endswith(".py"):
            compile(content, name, "exec")
    changed = []
    for name, content in new_files.items():
        dest = root / name
        if dest.exists() and dest.read_bytes() == content:
            continue
        dest.write_bytes(content)
        changed.append(name)
    return changed


def _git(*args):
    return subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True, timeout=120)


def check_and_restart(cfg=None):
    if os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("AUTO_UPDATE_DONE"):
        return
    try:
        if cfg is None:
            import yaml
            cfg = yaml.safe_load(open(BASE / "config.yaml"))
        ucfg = (cfg or {}).get("auto_update", {}) or {}
        folder = ucfg.get("drive_folder")
        if not folder or ucfg.get("enabled", True) is False:
            return
        name, fid = newest_update(folder)
        if not name:
            print("[update] no update files in the Drive folder")
            return
        last = RECORD.read_text().strip() if RECORD.exists() else ""
        if name == last:
            print(f"[update] code is up to date ({name})")
            return
        print(f"[update] new code found: {name}")
        data = _get(f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t", 120)
        changed = apply_zip(data)
        RECORD.parent.mkdir(exist_ok=True)
        RECORD.write_text(name + "\n")
        print(f"[update] {len(changed)} file(s) changed: {', '.join(changed) or '-'}")
        _git("config", "user.name", "quote-bot")
        _git("config", "user.email", "quote-bot@users.noreply.github.com")
        _git("add", "-f", "data/last_update.txt", *changed)
        if _git("diff", "--cached", "--quiet").returncode != 0:
            _git("commit", "-m", f"Auto update bot code ({name})")
            _git("pull", "--rebase")
            r = _git("push")
            print("[update] saved to GitHub" if r.returncode == 0 else f"[update] push failed: {r.stderr[-300:]}")
        if changed:
            print("[update] restarting with the new code…", flush=True)
            os.environ["AUTO_UPDATE_DONE"] = "1"
            os.execv(sys.executable, [sys.executable] + sys.argv)
    except Exception as e:  # never stop the Reel because of an update problem
        print(f"[update] skipped: {e}")


if __name__ == "__main__":
    import yaml
    c = yaml.safe_load(open(BASE / "config.yaml"))
    print(newest_update(c["auto_update"]["drive_folder"]))

"""
store.py — remembers what was already used, so nothing repeats.

data/posted.json keeps:
  posted          : quote / article IDs already posted (never posted again)
  used_bg         : background clip keys already used (e.g. "mixkit:10993", "pexels:12345")
  last_bg         : the most recent background (never used twice in a row, even after a cycle reset)
"""
import json
from pathlib import Path


class PostedStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = self._load()
        self.data.setdefault("posted", [])
        self.data.setdefault("used_bg", [])
        self.data.setdefault("last_bg", "")

    def _load(self):
        if self.path.exists():
            try:
                return json.loads(self.path.read_text())
            except Exception:
                return {}
        return {}

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2))

    # ---- quotes / articles ----
    def has(self, item_id):
        return item_id in self.data["posted"]

    def posted_ids(self):
        return set(self.data["posted"])

    def mark(self, item_id):
        if item_id not in self.data["posted"]:
            self.data["posted"].append(item_id)
            self.save()

    # ---- backgrounds ----
    def used_backgrounds(self):
        return set(self.data["used_bg"])

    def last_background(self):
        return self.data["last_bg"]

    def mark_background(self, key):
        if not key:
            return
        if key not in self.data["used_bg"]:
            self.data["used_bg"].append(key)
        self.data["last_bg"] = key
        self.save()

    def reset_backgrounds(self, prefix):
        """All clips from one source were used -> start a new cycle for that source."""
        self.data["used_bg"] = [k for k in self.data["used_bg"] if not k.startswith(prefix)]
        self.save()

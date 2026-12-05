"""
scheduler.py — post at fixed clock times every day (e.g. 07:30 and 19:00 India time).

- Times are read from config.yaml → schedule.post_times in schedule.timezone (default Asia/Kolkata),
  so it works the same on a PC in India or a free cloud server running in UTC.
- Optional small random delay (schedule.jitter_minutes) so posts look natural.
- If the computer was asleep and wakes up late, a missed slot is still posted when it is
  less than schedule.grace_minutes late; otherwise it waits for the next slot.
"""
import random
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def _tz(cfg):
    return ZoneInfo(cfg["schedule"].get("timezone", "Asia/Kolkata"))


def slots_for_day(cfg, day):
    """All post datetimes (timezone-aware) for a given date."""
    tz = _tz(cfg)
    out = []
    for hm in cfg["schedule"].get("post_times", ["07:30", "19:00"]):
        h, m = (int(x) for x in str(hm).split(":"))
        out.append(datetime(day.year, day.month, day.day, h, m, tzinfo=tz))
    return sorted(out)


def next_slot(cfg, now=None):
    tz = _tz(cfg)
    now = now or datetime.now(tz)
    for add in range(0, 3):
        for s in slots_for_day(cfg, (now + timedelta(days=add)).date()):
            if s > now:
                return s
    raise RuntimeError("no schedule.post_times configured")


def upcoming(cfg, n=6):
    """Next n slots, shown in India, New York and California time."""
    tz = _tz(cfg)
    t = datetime.now(tz)
    rows = []
    for _ in range(n):
        t = next_slot(cfg, t)
        rows.append((t,
                     t.astimezone(ZoneInfo("America/New_York")),
                     t.astimezone(ZoneInfo("America/Los_Angeles"))))
        t = t + timedelta(seconds=1)
    return rows


def print_upcoming(cfg, n=6):
    print("Upcoming posts:")
    for ist, ny, la in upcoming(cfg, n):
        print(f"  {ist:%a %d %b  %I:%M %p} {ist.tzname():<4} | "
              f"New York {ny:%I:%M %p %a} | California {la:%I:%M %p %a}")


def run_forever(cfg, job):
    s = cfg["schedule"]
    jitter = int(s.get("jitter_minutes", 0))
    grace = int(s.get("grace_minutes", 60))
    tz = _tz(cfg)
    print_upcoming(cfg, len(s.get("post_times", [])) * 2)
    print("Scheduler running. Keep this window open (Ctrl+C to stop).")

    target = next_slot(cfg)
    while True:
        delay = random.randint(0, jitter * 60) if jitter else 0
        fire_at = target + timedelta(seconds=delay)
        print(f"\nNext post at {fire_at:%a %d %b %I:%M %p %Z}")
        # sleep in short steps so laptop sleep / clock changes are handled
        while datetime.now(tz) < fire_at:
            time.sleep(min(60, max(1, (fire_at - datetime.now(tz)).total_seconds())))
        late_min = (datetime.now(tz) - fire_at).total_seconds() / 60
        if late_min <= grace:
            try:
                job()
            except Exception as e:
                print("Run error:", e)
        else:
            print(f"Skipped slot {target:%I:%M %p} (computer was off/asleep, {late_min:.0f} min late)")
        target = next_slot(cfg, max(datetime.now(tz), target + timedelta(seconds=1)))

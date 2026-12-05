#!/usr/bin/env python3
"""FRIDAY — one Friday-morning post with the weekend's weather, and the same outlook for anyone
who wishes the mesh a happy Friday (Dean, 2026-12-04).

THE BAR is the on-this-day bar: a post has to carry something worth knowing. A bare "Happy
Friday" is a greeting the presence timer can already send; this one carries the weekend
forecast for the operator's point (WEATHER_POINT), fetched from the National Weather Service
through weather.py's allow-listed fetcher. Nothing here is written by a model.

ONE SCHEDULED POST A DAY (Dean's call). Order of precedence on the presence timer:
    holiday  >  on this day  >  Friday  >  the ordinary greeting
So on a Friday that is a holiday (Christmas 2026) or that has an on-this-day entry, the Friday
post stands down; on any other Friday the ordinary greeting holds off until this has gone out
or its window has closed. Chiefs game posts (chiefs.py) are not scheduled posts and are not
counted here.

REPLIES. "Happy Friday" / "TGIF", on a Friday, gets the wish back with the weekend outlook.
Closed world, exactly like a holiday wish: every other word has to be greeting vocabulary, so
"happy friday but my power is out" is not a wish. No forecast, no reply: the message falls
through to the rest of the responder as if this did not exist.
"""
import json
import os
import re
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(BASE, "friday-forecast.json")
CACHE_TTL_S = 3600
MAX_CHARS = 200              # Meshtastic text payload
WINDOW = (8, 12)             # Friday morning on the operator's clock: 08:00 to before 12:00
MIN_GAP_S = 2 * 3600         # after Cal's last transmission of any kind
FRIDAY = 4                   # date.weekday()
OPENERS = ("Happy Friday, mesh!", "Happy Friday, everyone!", "TGIF, mesh!",
           "Made it to Friday, mesh!")
_COND_MAX = 22               # a shortForecast longer than this is dropped, not clipped


# --- the weekend forecast -------------------------------------------------------------------
def _cond(short):
    """NWS shortForecast, shortened: first clause only, lower case. None if still too long."""
    s = re.split(r"\s+then\s+", str(short or "").strip(), maxsplit=1, flags=re.I)[0].strip()
    s = re.sub(r"\s+", " ", s).lower()
    if not s or len(s) > _COND_MAX or not re.fullmatch(r"[a-z ,/-]+", s):
        return None
    return s


def _day(p, label):
    t = p.get("temperature")
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not (-60 <= t <= 130):
        return None
    if str(p.get("temperatureUnit", "F")).upper() != "F":
        return None
    c = _cond(p.get("shortForecast"))
    return f"{label} {int(round(t))}F" + (f" {c}" if c else "")


def summarize(periods):
    """"Sat 48F sunny, Sun 52F chance rain" from NWS forecast periods, or None. Daytime periods
    starting on Saturday and Sunday only; both or nothing."""
    if not isinstance(periods, list):
        return None
    sat = sun = None
    for p in periods:
        if not isinstance(p, dict) or p.get("isDaytime") is not True:
            continue
        # By the period's start date, not its name: a holiday renames the period (review
        # 2026-12-04), and a name is not a date.
        try:
            wd = datetime.fromisoformat(str(p.get("startTime"))).weekday()
        except (TypeError, ValueError):
            wd = {"saturday": 5, "sunday": 6}.get(str(p.get("name", "")).strip().lower())
        if wd == 5 and sat is None:
            sat = _day(p, "Sat")
        elif wd == 6 and sun is None:
            sun = _day(p, "Sun")
    parts = [x for x in (sat, sun) if x]
    return ", ".join(parts) if len(parts) == 2 else None


def weekend(cfg, get=None, now=None, cache_path=None):
    """The weekend outlook string, or None on ANY failure. Cached for an hour so replies do not
    refetch. `get` is weather._get_json (https + api.weather.gov only, no redirects)."""
    now = time.time() if now is None else now
    path = cache_path or CACHE
    point = str(cfg.get("WEATHER_POINT", "") or "").strip()
    if not re.fullmatch(r"-?\d+(\.\d+)?,-?\d+(\.\d+)?", point):
        return None
    try:
        c = json.load(open(path))
        if (c.get("point") == point and isinstance(c.get("ts"), (int, float))
                and 0 <= now - c["ts"] < CACHE_TTL_S and isinstance(c.get("text"), str)):
            return c["text"]
    except (OSError, ValueError, AttributeError):
        pass
    try:
        if get is None:
            import weather
            get = weather._get_json
        timeout = float(cfg.get("WEATHER_TIMEOUT_S", "6"))
        pts = get(f"https://api.weather.gov/points/{point}", cfg, timeout)
        url = (pts.get("properties") or {}).get("forecast")
        if not isinstance(url, str):
            return None
        fc = get(url, cfg, timeout)
        text = summarize((fc.get("properties") or {}).get("periods"))
    except Exception:
        return None
    if text:
        try:
            with open(path + ".tmp", "w") as f:
                json.dump({"point": point, "ts": now, "text": text}, f)
            os.replace(path + ".tmp", path)
        except OSError:
            pass
    return text


# --- the post -------------------------------------------------------------------------------
def opener(last=None, rng=None):
    """An opener, never the one used last week."""
    import random
    rng = rng or random.Random()
    choices = [o for o in OPENERS if o != last] or list(OPENERS)
    return rng.choice(choices)


def post_text(open_, wx):
    if not wx:
        return None
    s = f"{open_} Weekend: {wx}."
    return s if len(s.encode("utf-8")) <= MAX_CHARS else None


def _armed(cfg):
    return (str(cfg.get("FRIDAY_ENABLED", "false")).lower() == "true"
            and str(cfg.get("PRESENCE_ENABLED", "false")).lower() == "true")


def plan_post(cfg, today, local_hour, posted_today, heard_ts, ch_util, now, quiet_s, max_util,
              last_send_ts=None, holiday_today=False, otd_today=False):
    """(True | None, reason). Pure. `posted_today` is True when the presence timer already sent
    anything today (greeting, holiday, on this day, or this)."""
    if str(cfg.get("RESPONDER_ENABLED", "false")).lower() != "true":
        return None, "responder_disabled"
    if str(cfg.get("FRIDAY_ENABLED", "false")).lower() != "true":
        return None, "friday_disabled"
    if str(cfg.get("PRESENCE_ENABLED", "false")).lower() != "true":
        return None, "presence_disabled"
    if today.weekday() != FRIDAY:
        return None, "not_friday"
    if posted_today is None:
        return None, "history_unreadable"
    if posted_today:
        return None, "already_posted_today"
    if holiday_today:
        return None, "holiday_today"
    if otd_today:
        return None, "on_this_day_today"
    if local_hour is None or not (WINDOW[0] <= local_hour < WINDOW[1]):
        return None, "outside_morning"
    if isinstance(last_send_ts, (int, float)) and now - last_send_ts < MIN_GAP_S:
        return None, "too_soon_after_last_post"
    if heard_ts is not None and (heard_ts == "unknown" or now - heard_ts < quiet_s):
        return None, "channel_in_conversation_or_unknown"
    if (not isinstance(ch_util, (int, float)) or isinstance(ch_util, bool) or ch_util != ch_util
            or ch_util < 0 or ch_util > max_util):
        return None, "channel_busy_or_unknown"
    return True, "post"


def pending(cfg, today, local_hour, posted_today, holiday_today=False, otd_today=False):
    """True while a Friday post is still due this morning. The ordinary greeting holds off while
    this is true, so a Friday keeps one scheduled post."""
    return bool(_armed(cfg) and today.weekday() == FRIDAY and posted_today is False
                and not holiday_today and not otd_today
                and local_hour is not None and local_hour < WINDOW[1])


# --- the wish -------------------------------------------------------------------------------
_WISHES = {"happy friday": "Happy Friday", "happy fri yay": "Happy Friday",
           "happy friyay": "Happy Friday", "tgif": "TGIF", "tgi friday": "TGIF",
           "tgi fridays": "TGIF", "thank god its friday": "TGIF", "thank god it's friday": "TGIF"}
_MAX_WORDS = 15


def match_wish(text, day):
    """The opener ("Happy Friday" / "TGIF") for a message that is wholly a Friday wish, on a
    Friday; else None. Same closed world as usholidays.match_wish."""
    import usholidays as _hol
    if day.weekday() != FRIDAY:
        return None
    t = _hol._norm(text).replace("-", " ")
    if not t or "?" in t or len(t.split()) > _MAX_WORDS:
        return None
    words = t.split()
    for w in sorted(_WISHES, key=len, reverse=True):
        ww = w.split()
        for i in range(len(words) - len(ww) + 1):
            if words[i:i + len(ww)] == ww:
                if _hol._only_greeting(words[:i] + words[i + len(ww):]):
                    return _WISHES[w]
                return None
    return None


def reply_text(open_, wx):
    if not wx:
        return None
    s = f"{open_}! Weekend: {wx}."
    return s if len(s.encode("utf-8")) <= MAX_CHARS else None


if __name__ == "__main__":
    import sys
    sys.path.insert(0, BASE)
    import presence
    cfg = presence._load_cfg(BASE)
    print(post_text(opener(), weekend(cfg, cache_path=os.devnull + ".x") if "--fresh" in sys.argv
                    else weekend(cfg)) or "no forecast")

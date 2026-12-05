#!/usr/bin/env python3
"""CHIEFS — Kansas City Chiefs game posts, regular season and playoffs (Dean, 2026-12-04).

WHAT GOES ON AIR, per game:
  * one PRE-GAME post, three hours to fifteen minutes before kickoff:
        "Chiefs at Bengals today, noon. Go Chiefs!"
  * one post EACH TIME THE CHIEFS SCORE, never when the opponent does:
        "Chiefs touchdown! Chiefs 14, Broncos 7."
    A new Chiefs score is held until it has stood unchanged for HOLD_S, so a touchdown and its
    extra point or two-point try go out as one post, and most booth reviews are over before
    anything airs. If a score that aired comes off the board, a correction goes out.
  * one FINAL post, win or lose:   "Final: Chiefs 17, Rams 10."
No live play-by-play, no opponent scores, nothing between games.

NOT SCHEDULED POSTS. The one-a-day cap covers the presence timer's posts (holiday, on this day,
Friday, greeting); game posts have their own allowance (Dean, 2026-12-04), capped at
MAX_POSTS_PER_GAME as a runaway guard.

SOURCE. ESPN's public site API (no key), host-pinned like weather.py: https to
site.api.espn.com only, redirects refused, responses size-capped. The schedule is refetched
every SCHED_TTL_S (regular season and postseason); during a game only the day's scoreboard is
polled, about 4 KB a minute, and the game summary is fetched only when the Chiefs' score moves,
to name the kind of score. Nothing here is written by a model.

Run from a one-minute timer (deploy/) with --send; without --send it reports only. The
responder reads chiefs-state.json to answer "chiefs game?" -- it never fetches.
"""
import fcntl
import gzip
import json
import os
import random
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "chiefs-state.json")
TEAM = "KC"
HOST = "site.api.espn.com"
SCHED_URL = ("https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/kc/schedule"
             "?seasontype={t}")
BOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?dates={ymd}"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={id}"
MAX_BYTES = 3_000_000
SCHED_TTL_S = 6 * 3600
PREGAME_FROM_S = 3 * 3600        # earliest, before kickoff
PREGAME_UNTIL_S = 15 * 60        # latest, before kickoff
WATCH_FROM_S = 10 * 60           # start polling the scoreboard this long before kickoff
GAME_SPAN_S = 6 * 3600           # stop watching this long after kickoff, final or not
HOLD_S = 120
TRY_WINDOW_S = 600               # a +1/+2 this soon after an aired 6-point touchdown is its try
CORRECTION_HOLD_S = 300          # a score coming OFF the board must stand this long
MAX_POSTS_PER_GAME = 15
LIVE_FRESH_S = 300               # the responder trusts a live snapshot only this long
ESPN_TZ = ZoneInfo("America/New_York")   # the scoreboard's ?dates= day (verified 2026-12-04:
                                         # a 8:15 PM ET Thursday game, 01:15Z Friday, is listed
                                         # under the Thursday date)
KIND = {"TD": "touchdown", "FG": "field goal", "SF": "safety"}


# --- fetch ----------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def get_json(url, timeout=8):
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or u.hostname != HOST:
        raise ValueError(f"blocked non-allowlisted URL: {u.scheme}://{u.hostname}")
    req = urllib.request.Request(url, headers={"User-Agent": "cal-mesh/1.0",
                                               "Accept": "application/json",
                                               "Accept-Encoding": "gzip"})
    with _OPENER.open(req, timeout=timeout) as r:
        data = r.read(MAX_BYTES + 1)
        enc = r.headers.get("Content-Encoding", "")
    if len(data) > MAX_BYTES:
        raise ValueError("response too large")
    if enc == "gzip":
        with gzip.GzipFile(fileobj=__import__("io").BytesIO(data)) as g:
            data = g.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("response too large")
    return json.loads(data.decode("utf-8", "replace"))


# --- parse ----------------------------------------------------------------------------------
def _score(c):
    s = c.get("score")
    if isinstance(s, dict):
        s = s.get("value", s.get("displayValue"))
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return int(v) if v == v and 0 <= v < 1000 and v == int(v) else None


def _ts(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def parse_event(e):
    """One Chiefs game from an ESPN event, or None if it is not one or is malformed."""
    try:
        c = e["competitions"][0]
        kc = opp = None
        for t in c["competitors"]:
            if t["team"]["abbreviation"] == TEAM:
                kc = t
            else:
                opp = t
        if kc is None or opp is None:
            return None
        kick = _ts(c.get("date") or e.get("date"))
        if kick is None:
            return None
        st = (c.get("status") or e.get("status") or {}).get("type") or {}
        return {
            "id": str(e["id"]),
            "kick": kick,
            "time_valid": bool(c.get("timeValid", e.get("timeValid", True))),
            "home": kc.get("homeAway") == "home",
            "opp": str(opp["team"].get("shortDisplayName") or opp["team"].get("name")
                       or opp["team"]["abbreviation"]),
            "state": str(st.get("state", "")),
            "completed": bool(st.get("completed")),
            "status": str(st.get("name", "")),
            "period": (c.get("status") or {}).get("period"),
            "clock": (c.get("status") or {}).get("displayClock"),
            "kc": _score(kc),
            "opp_score": _score(opp),
        }
    except (KeyError, IndexError, TypeError, AttributeError):
        return None


def parse_schedule(doc):
    return [g for g in (parse_event(e) for e in (doc or {}).get("events") or []) if g]


def board_game(doc, event_id):
    for e in (doc or {}).get("events") or []:
        if str(e.get("id")) == str(event_id):
            return parse_event(e)
    return None


def score_kind(summary, home, prev_kc, kc):
    """"touchdown" / "field goal" / "safety" when exactly one Chiefs scoring play moved the
    score from prev_kc to kc; "score" otherwise (none found, several, or unknown type)."""
    plays = []
    for p in (summary or {}).get("scoringPlays") or []:
        try:
            if p["team"]["abbreviation"] != TEAM:
                continue
            after = int(p["homeScore"] if home else p["awayScore"])
        except (KeyError, TypeError, ValueError):
            continue
        # A touchdown aired before its try: the play already carries the after-try score.
        if prev_kc < after <= kc or (kc - prev_kc == 6 and kc < after <= kc + 2
                                     and str((p.get("type") or {}).get("abbreviation")) == "TD"):
            plays.append(p)
    if len(plays) != 1:
        return "score"
    return KIND.get(str((plays[0].get("type") or {}).get("abbreviation", "")), "score")


def summary_max(summary, home):
    """The Chiefs' score after their last scoring play in the summary, or None if unreadable."""
    best = None
    try:
        plays = summary["scoringPlays"]
    except (KeyError, TypeError):
        return None
    if not isinstance(plays, list):
        return None
    for p in plays:
        try:
            if p["team"]["abbreviation"] != TEAM:
                continue
            v = int(p["homeScore"] if home else p["awayScore"])
        except (KeyError, TypeError, ValueError):
            continue
        best = v if best is None else max(best, v)
    return 0 if best is None else best


# --- text -----------------------------------------------------------------------------------
def kick_text(ts, tz):
    t = datetime.fromtimestamp(ts, tz)
    if t.hour == 12 and t.minute == 0:
        return "noon"
    h = t.hour % 12 or 12
    return f"{h} {'AM' if t.hour < 12 else 'PM'}" if t.minute == 0 else \
        f"{h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def matchup(g):
    return f"Chiefs {'vs' if g['home'] else 'at'} {g['opp']}"


def pregame_text(g, tz):
    when = "tonight" if datetime.fromtimestamp(g["kick"], tz).hour >= 17 else "today"
    return f"{matchup(g)} {when}, {kick_text(g['kick'], tz)}. Go Chiefs!"


def score_text(kind, kc, opp, opp_name):
    return f"Chiefs {kind}! Chiefs {kc}, {opp_name} {opp}."


def correction_text(kc, opp, opp_name):
    return f"Correction: Chiefs {kc}, {opp_name} {opp}."


def final_text(kc, opp, opp_name):
    return f"Final: Chiefs {kc}, {opp_name} {opp}."


# --- state ----------------------------------------------------------------------------------
def load_state(path=None):
    """The state dict; {} if absent; None if unreadable or malformed (then nothing is sent)."""
    path = path or STATE
    if not os.path.exists(path):
        return {}
    try:
        st = json.load(open(path))
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or not isinstance(st.get("games", {}), dict) \
            or not isinstance(st.get("schedule", []), list):
        return None
    # Entry by entry: a malformed record is dropped, never a crash every minute (review
    # 2026-12-04). A dropped game record restarts as a first look, which posts nothing old.
    st["schedule"] = [g for g in st.get("schedule", []) if _ok_game(g)]
    st["games"] = {k: v for k, v in st.get("games", {}).items() if isinstance(k, str) and _ok_rec(v)}
    if not isinstance(st.get("live"), dict):
        st.pop("live", None)
    return st


def _num_(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v


def _ok_game(g):
    return (isinstance(g, dict) and isinstance(g.get("id"), str) and _num_(g.get("kick"))
            and isinstance(g.get("opp"), str) and isinstance(g.get("home"), bool))


def _pair(v):
    return v is None or (isinstance(v, list) and len(v) == 2 and all(_num_(x) for x in v))


def _ok_rec(r):
    return (isinstance(r, dict) and isinstance(r.get("pregame"), bool)
            and isinstance(r.get("final"), bool) and _num_(r.get("posts"))
            and _pair(r.get("aired")) and _pair(r.get("seen"))
            and (r.get("since") is None or _num_(r.get("since"))))


def _save(st, path):
    with open(path + ".tmp", "w") as f:
        json.dump(st, f)
    os.replace(path + ".tmp", path)


def refresh_schedule(st, now, get):
    """Refetch the schedule when stale. A failed fetch keeps what we had."""
    if isinstance(st.get("schedule_ts"), (int, float)) and 0 <= now - st["schedule_ts"] < SCHED_TTL_S:
        return False
    # Per season type: a type whose fetch fails keeps the games it had (review 2026-12-04: a
    # failed postseason fetch used to drop a playoff game mid-watch, final included).
    old = {g["id"]: g for g in st.get("schedule") or [] if isinstance(g, dict) and "id" in g}
    games = {}
    ok = False
    for t in (2, 3):
        try:
            got = parse_schedule(get(SCHED_URL.format(t=t)))
            for g in got:
                g["stype"] = t
                games[g["id"]] = g
            ok = True
        except Exception:
            for g in old.values():
                if g.get("stype", 2) == t:
                    games.setdefault(g["id"], g)
    if not ok:
        return False
    for gid, g in old.items():                   # a game being watched is never dropped
        if gid not in games and abs(now - g.get("kick", 0)) <= GAME_SPAN_S + PREGAME_FROM_S:
            games[gid] = g
    for gid, g in games.items():                 # live fields we already know outrank a stale list
        o = old.get(gid)
        if o and o.get("completed") and not g.get("completed"):
            g.update({k: o[k] for k in ("state", "completed", "status", "kc", "opp_score") if k in o})
    st["schedule"] = sorted(games.values(), key=lambda g: g["kick"])
    st["schedule_ts"] = now
    return True


def current_game(schedule, now):
    """The game being watched now: a valid kickoff time, and now inside
    [kickoff - PREGAME_FROM_S, kickoff + GAME_SPAN_S]."""
    for g in schedule:
        if g.get("time_valid") and g["kick"] - PREGAME_FROM_S <= now <= g["kick"] + GAME_SPAN_S:
            return g
    return None


# --- the decision ---------------------------------------------------------------------------
def step(cfg, st, now, get, quiet, util_ok, tz):
    """Advance one game by one run. Mutates `st`; returns the list of texts to send, in order.
    quiet   -- no conversation on the channel (pre-game only waits for this)
    util_ok -- a fresh channel utilization under the limit (every post waits for this)"""
    out = []
    if str(cfg.get("RESPONDER_ENABLED", "false")).lower() != "true":
        return out, "responder_disabled"
    if str(cfg.get("CHIEFS_ENABLED", "false")).lower() != "true":
        return out, "chiefs_disabled"
    refresh_schedule(st, now, get)
    g = current_game(st.get("schedule") or [], now)
    if g is None:
        return out, "no_game"
    games = st.setdefault("games", {})
    r = games.setdefault(g["id"], {"pregame": False, "final": False, "posts": 0,
                                   "aired": None, "seen": None, "since": None})

    def room():
        return r["posts"] < MAX_POSTS_PER_GAME

    if (not r["pregame"] and g["kick"] - PREGAME_FROM_S <= now < g["kick"] - PREGAME_UNTIL_S):
        if g.get("state", "pre") != "pre" or g.get("status", "STATUS_SCHEDULED") != "STATUS_SCHEDULED":
            return out, "pregame_not_scheduled"     # postponed, cancelled, or already under way
        if quiet and util_ok and room():
            out.append(pregame_text(g, tz))
            r["pregame"] = True
            r["posts"] += 1
            return out, "pregame"
        return out, "pregame_waiting"
    if now < g["kick"] - WATCH_FROM_S:
        return out, "before_watch"
    if r["final"]:
        return out, "final_done"
    try:
        ymd = datetime.fromtimestamp(g["kick"], ESPN_TZ).strftime("%Y%m%d")
        live = board_game(get(BOARD_URL.format(ymd=ymd)), g["id"])
    except Exception:
        live = None
    if live is None:
        return out, "board_unavailable"
    st["live"] = dict(live, ts=now)
    for s_ in st.get("schedule") or []:          # keep the cached schedule current for replies
        if s_.get("id") == g["id"]:
            s_.update({k: live[k] for k in ("state", "completed", "status", "kc", "opp_score")})
    if live["state"] not in ("in", "post") or live["kc"] is None or live["opp_score"] is None:
        return out, "not_started"
    kc, opp = live["kc"], live["opp_score"]
    if r["aired"] is None and live["state"] == "post":
        # First look is after the game (timer down, or state lost): the final is old news.
        r["final"], r["aired"] = True, [kc, opp]
        return out, "joined_after_final"
    if r["aired"] is None:
        # First look at a game already under way (the timer was down at kickoff): points on
        # the board are old news, taken as aired, never posted late.
        r["aired"] = [kc, opp]
        r["seen"], r["since"] = [kc, opp], now
    if r["seen"] is None or kc != r["seen"][0]:
        r["since"] = now
    r["seen"] = [kc, opp]
    if live["state"] == "post":
        if live["completed"] and live["status"].startswith("STATUS_FINAL"):
            if util_ok:
                out.append(final_text(kc, opp, g["opp"]))
                r["final"] = True
                r["aired"] = [kc, opp]
                r["posts"] += 1
                return out, "final"
            return out, "final_waiting"
        return out, "ended_without_final"         # postponed, suspended, cancelled: silence
    akc = r["aired"][0]
    if kc == akc:
        return out, "no_chiefs_score"
    if now - r["since"] < (HOLD_S if kc > akc else CORRECTION_HOLD_S):
        return out, "holding"
    if (kc > akc and kc - akc in (1, 2) and isinstance(r.get("try_until"), (int, float))
            and now <= r["try_until"]):
        # The try after a touchdown that aired at 6: part of that score, not a new one.
        r["aired"], r["try_until"] = [kc, opp], None
        return out, "try_folded"
    if not (util_ok and room()):
        return out, "score_waiting"
    try:
        summary = get(SUMMARY_URL.format(id=g["id"]))
    except Exception:
        summary = None
    if kc > akc:
        kind = score_kind(summary, g["home"], akc, kc)
        out.append(score_text(kind, kc, opp, g["opp"]))
        r["try_until"] = now + TRY_WINDOW_S if (kind == "touchdown" and kc - akc == 6) else None
    else:
        # A score off the board airs a correction only when the play-by-play agrees: a
        # scoreboard that briefly serves an old score is not a reversal (review 2026-12-04).
        top = summary_max(summary, g["home"])
        if top is None or top >= akc:
            return out, "correction_unconfirmed"
        out.append(correction_text(kc, opp, g["opp"]))
        r["try_until"] = None
    r["aired"] = [kc, opp]
    r["posts"] += 1
    return out, "score"


def _prune(st, now):
    g = st.get("games") or {}
    keep = {x["id"] for x in st.get("schedule") or [] if now - x["kick"] < 14 * 86400}
    st["games"] = {k: v for k, v in g.items() if k in keep}


# --- for the responder: answers from the state, never a fetch -------------------------------
def _date_text(ts, tz, now):
    t = datetime.fromtimestamp(ts, tz)
    n = datetime.fromtimestamp(now, tz)
    if t.date() == n.date():
        return "today"
    if t.date() == n.date() + timedelta(days=1):
        return "tomorrow"
    return t.strftime("%a %b ") + str(t.day)


def _quarter(p):
    try:
        p = int(p)
    except (TypeError, ValueError):
        return None
    return {1: "1st qtr", 2: "2nd qtr", 3: "3rd qtr", 4: "4th qtr"}.get(p, "OT" if p > 4 else None)


def answer(st, now, tz, cheer=False):
    """The reply to a Chiefs question or cheer, from chiefs-state.json; None if there is nothing
    true to say. In a game: the live score (a cheer gets nothing -- the score posts cover it).
    Otherwise: the last result if it was in the past two days, then the next game."""
    if not isinstance(st, dict):
        return None
    sched = [g for g in st.get("schedule") or [] if isinstance(g, dict) and "kick" in g]
    live = st.get("live") if isinstance(st.get("live"), dict) else None
    if (live and live.get("state") == "in" and isinstance(live.get("ts"), (int, float))
            and 0 <= now - live["ts"] <= LIVE_FRESH_S
            and live.get("kc") is not None and live.get("opp_score") is not None):
        if cheer:
            return None
        q = _quarter(live.get("period"))
        tail = f", {live.get('clock')} {q}" if q and live.get("clock") else ""
        return f"Chiefs {live['kc']}, {live['opp']} {live['opp_score']}{tail}."
    if (live and live.get("state") == "in"
            and any(g.get("id") == live.get("id") and 0 <= now - g["kick"] <= GAME_SPAN_S for g in sched)):
        return None                                  # a game is on and we are not current
    parts = []
    last = [g for g in sched if g.get("completed") and g.get("kc") is not None
            and g.get("opp_score") is not None and 0 <= now - g["kick"] <= 2 * 86400 + GAME_SPAN_S]
    if last and not cheer:
        g = last[-1]
        parts.append(f"Last: Chiefs {g['kc']}, {g['opp']} {g['opp_score']}.")
    nxt = [g for g in sched if not g.get("completed") and g["kick"] > now
           and g.get("state") != "post"]
    if nxt:
        g = nxt[0]
        when = _date_text(g["kick"], tz, now)
        t = kick_text(g["kick"], tz) if g.get("time_valid") else "time TBD"
        parts.append(f"Next: {matchup(g)}, {when}, {t}.")
    if not parts:
        return None
    s = (" ".join(parts) if not cheer else "Go Chiefs! " + parts[-1])
    return s if len(s.encode("utf-8")) <= 200 else None


# --- what counts as a Chiefs ask -----------------------------------------------------------
# CLOSED WORLD, like usholidays.match_wish: every word has to come from these lists, or the
# message is not ours and goes on through the responder as if this did not exist. "the chiefs
# looked rough" and "chiefs fan here, what's the weather" are not asks.
_CHEERS = ("let's go chiefs", "lets go chiefs", "go chiefs go", "go chiefs", "chiefs kingdom")
_ASK = frozenset("""
    what whats what's is are was were the did do does when who how hows how's
    score scores scoring game games play playing plays today tonight tomorrow next
    kickoff kick off time winning win won lose losing lost doing kc
    on vs this week weekend it they 's s up chiefs
""".split())
_MAX_WORDS = 12
_PERSON = frozenset("you your yours ya y'all yall anyone anybody everyone everybody us our we i".split())


def match_ask(text):
    """"cheer", "ask" or None. A cheer is wholly a cheer phrase plus greeting words; an ask is
    a question that names the Chiefs and uses only the words above."""
    import usholidays as _hol
    t = _hol._norm(text)
    if not t or len(t.split()) > _MAX_WORDS:
        return None
    words = t.replace("?", " ? ").split()
    if "chiefs" not in words:
        return None
    if "?" in words:
        rest = [w for w in words if w != "?"]
        # A question to a person ("are you going to the chiefs game?") is not one to Cal.
        if any(w in _PERSON for w in rest):
            return None
        return "ask" if all(w in _ASK or w in _hol._OK for w in rest) else None
    for c in _CHEERS:
        cw = c.split()
        for i in range(len(words) - len(cw) + 1):
            if words[i:i + len(cw)] == cw:
                return "cheer" if _hol._only_greeting(words[:i] + words[i + len(cw):]) else None
    return None


# --- the run --------------------------------------------------------------------------------
def main(argv=None, base=None, now=None, get=None):
    import sys
    argv = sys.argv[1:] if argv is None else argv
    base = base or BASE
    now = time.time() if now is None else now
    get = get or get_json
    sys.path.insert(0, base)
    import presence
    cfg = presence._load_cfg(base)
    stamp = datetime.fromtimestamp(now).isoformat(timespec="seconds")
    path = os.path.join(base, "chiefs-state.json")
    try:
        tz = ZoneInfo(str(cfg.get("PRESENCE_TZ") or "America/Chicago"))
    except Exception:
        print(f"{stamp} chiefs: bad_timezone")
        return 0
    lock_fd = os.open(path + ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        st = load_state(path)
        if st is None:
            print(f"{stamp} chiefs: state_unreadable")
            return 0
        channel = int(presence._num(cfg, "PRESENCE_CHANNEL"))
        heard = presence._last_heard(base, channel)
        quiet = heard is not presence.UNKNOWN and (
            heard is None or now - heard >= presence._num(cfg, "PRESENCE_QUIET_S"))
        util = presence._fresh_util(base, cfg, now)
        util_ok = (isinstance(util, (int, float)) and util == util
                   and 0 <= util <= presence._num(cfg, "PRESENCE_MAX_CH_UTIL"))
        texts, reason = step(cfg, st, now, get, quiet, util_ok, tz)
        if "--send" not in argv:
            print(f"{stamp} chiefs: {reason}; would send {texts!r}; dry run, nothing saved")
            return 0
        _prune(st, now)
        # The record is written BEFORE the outbox, as in presence.py: a failed outbox write
        # skips a post, never repeats one.
        _save(st, path)
        outbox = os.path.join(base, "outbox")
        os.makedirs(outbox, exist_ok=True)
        for text in texts:
            name = f"chiefs.{int(now * 1000)}.{os.getpid()}.{random.randrange(10 ** 6)}"
            tmp = os.path.join(outbox, "." + name)
            with open(tmp, "w") as f:
                json.dump({"text": text, "dest": "^all", "channel": channel, "source": "chiefs"}, f)
            os.replace(tmp, os.path.join(outbox, name))
            print(f"{stamp} chiefs: sent {text!r}")
        if not texts and reason not in ("no_game", "before_watch", "final_done", "chiefs_disabled"):
            print(f"{stamp} chiefs: {reason}")
        return 0
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())

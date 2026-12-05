#!/usr/bin/env python3
"""eval_chiefs.py -- Chiefs game posts go on air unprompted, so a whole game is played through
a fake ESPN and every post is checked: when it fires, what it says, and what must stay silent.

Run:  python3 evals/eval_chiefs.py               (exit 0 = pass)
      python3 evals/eval_chiefs.py --self-test   also proves the checks can FAIL
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
if os.path.basename(HERE) == "evals":
    HERE = os.path.dirname(HERE)
sys.path.insert(0, HERE)


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


hol = _load("usholidays")
presence = _load("presence")
chiefs = _load("chiefs")
responder = _load("responder")

FAILS = []


def ck(name, cond, detail=""):
    if not cond:
        FAILS.append(f"{name}  {detail}")


TZ = ZoneInfo("America/Chicago")
KICK = datetime(2026, 12, 13, 12, 0, tzinfo=TZ).timestamp()      # Sun noon CT, Chiefs at Bengals
CFG = {"RESPONDER_ENABLED": "true", "CHIEFS_ENABLED": "true"}


def event(eid="401873119", kick=KICK, kc=None, opp=None, state="pre", status="STATUS_SCHEDULED",
          completed=False, home=False, period=0, clock="0:00", time_valid=True):
    iso = datetime.fromtimestamp(kick, ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%MZ")
    sc = lambda v: None if v is None else {"value": float(v), "displayValue": str(v)}
    return {"id": eid, "date": iso, "timeValid": time_valid, "competitions": [{
        "date": iso, "timeValid": time_valid,
        "status": {"period": period, "displayClock": clock,
                   "type": {"name": status, "state": state, "completed": completed}},
        "competitors": [
            {"homeAway": "home" if home else "away", "score": sc(kc),
             "team": {"abbreviation": "KC", "shortDisplayName": "Chiefs"}},
            {"homeAway": "away" if home else "home", "score": sc(opp),
             "team": {"abbreviation": "CIN", "shortDisplayName": "Bengals"}}]}]}


class ESPN:
    """A fake site.api.espn.com: one game whose board state the test moves."""
    def __init__(self):
        self.live = event()
        self.plays = []
        self.urls = []
        self.down = False

    def set(self, kc, opp, state="in", **kw):
        self.live = event(kc=kc, opp=opp, state=state, period=kw.pop("period", 2),
                          clock=kw.pop("clock", "8:00"), **kw)

    def play(self, abbr, kind, kc_after):
        # the Chiefs are away in this game, so their score is awayScore
        self.plays.append({"team": {"abbreviation": abbr}, "type": {"abbreviation": kind},
                           "awayScore": kc_after, "homeScore": 0})

    def __call__(self, url):
        self.urls.append(url)
        if self.down:
            raise OSError("down")
        if "/schedule" in url:
            if "seasontype=3" in url:
                return {"events": []}
            return {"events": [event(eid="1", kick=KICK - 7 * 86400, kc=17, opp=10, state="post",
                                      status="STATUS_FINAL", completed=True),
                               event(), event(eid="3", kick=KICK + 9 * 86400, home=True, time_valid=False)]}
        if "/scoreboard" in url:
            return {"events": [self.live]}
        if "/summary" in url:
            return {"scoringPlays": self.plays}
        raise AssertionError(url)


def run():
    del FAILS[:]
    # --- text ------------------------------------------------------------------------------
    g = chiefs.parse_event(event())
    ck("parse: Chiefs away at the Bengals", g and g["home"] is False and g["opp"] == "Bengals", g)
    ck("parse: not a Chiefs game", chiefs.parse_event({"id": 1, "competitions": [{"competitors": [
        {"team": {"abbreviation": "DEN"}}, {"team": {"abbreviation": "LV"}}]}]}) is None)
    ck("parse: malformed is None", chiefs.parse_event({"x": 1}) is None)
    ck("pregame text", chiefs.pregame_text(g, TZ) == "Chiefs at Bengals today, noon. Go Chiefs!",
       chiefs.pregame_text(g, TZ))
    night = dict(g, kick=datetime(2026, 12, 21, 19, 15, tzinfo=TZ).timestamp(), home=True)
    ck("pregame text: night home game", chiefs.pregame_text(night, TZ) ==
       "Chiefs vs Bengals tonight, 7:15 PM. Go Chiefs!", chiefs.pregame_text(night, TZ))
    ck("kick text: on the hour", chiefs.kick_text(datetime(2026, 12, 27, 15, 0, tzinfo=TZ).timestamp(), TZ) == "3 PM")
    for txt in (chiefs.score_text("touchdown", 14, 7, "Broncos"), chiefs.final_text(17, 10, "Rams")):
        ck(f"on-air length 5-8 words: {txt!r}", 5 <= len(txt.split()) <= 8)

    # --- host pinning ----------------------------------------------------------------------
    for bad in ("http://site.api.espn.com/x", "https://evil.example/x",
                "https://site.api.espn.com.evil.example/x"):
        try:
            chiefs.get_json(bad)
            ck(f"fetch: refuses {bad}", False)
        except ValueError:
            pass
        except Exception as e:
            ck(f"fetch: refuses {bad} before any network", False, repr(e))

    # --- a whole game --------------------------------------------------------------------------
    espn = ESPN()
    st = {}
    posts = []

    def tick(t, quiet=True, util=True, cfg=CFG):
        out, why = chiefs.step(cfg, st, t, espn, quiet, util, TZ)
        posts.extend(out)
        return out, why

    ck("off: its own flag", tick(KICK - 7200, cfg={**CFG, "CHIEFS_ENABLED": "false"})[0] == [])
    ck("off: the master switch", tick(KICK - 7200, cfg={**CFG, "RESPONDER_ENABLED": "false"})[0] == [])
    ck("no game far from kickoff", tick(KICK - 86400)[1] == "no_game")
    ck("pre-game waits for a quiet channel", tick(KICK - 7200, quiet=False)[0] == [])
    ck("pre-game waits for a known, calm channel", tick(KICK - 7200, util=False)[0] == [])
    ck("pre-game posts", tick(KICK - 7000)[0] == ["Chiefs at Bengals today, noon. Go Chiefs!"], posts)
    ck("pre-game once", tick(KICK - 6000)[0] == [])
    ck("no scoreboard polling hours early",
       not any("/scoreboard" in u for u in espn.urls), espn.urls)
    espn.set(0, 0, state="pre", status="STATUS_SCHEDULED")
    tick(KICK - 300)
    t = KICK + 60
    espn.set(0, 0)
    tick(t)
    espn.set(6, 0)
    espn.play("KC", "TD", 7)
    t += 60
    ck("a touchdown is held for the extra point", tick(t)[0] == [])
    t += 60
    espn.set(7, 0)
    ck("still held: the score just moved", tick(t)[0] == [])
    t += 60
    tick(t)
    t += 70
    out, _ = tick(t)
    ck("touchdown + PAT as one post", out == ["Chiefs touchdown! Chiefs 7, Bengals 0."], out)
    t += 60
    espn.set(7, 7)
    for _ in range(4):
        t += 60
        ck("the opponent's score is never posted", tick(t)[0] == [])
    espn.set(10, 7)
    espn.play("KC", "FG", 10)
    t += 60
    tick(t)
    t += 130
    out, _ = tick(t)
    ck("field goal, with the opponent's score in it", out == ["Chiefs field goal! Chiefs 10, Bengals 7."], out)
    espn.set(16, 7)
    t += 60
    tick(t)
    t += 60
    espn.set(10, 7)                                   # overturned inside the hold
    t += 60
    tick(t)
    t += 200
    ck("a score reversed inside the hold never airs", tick(t)[0] == [])
    espn.set(17, 7)
    espn.play("KC", "TD", 17)
    t += 60
    tick(t)
    t += 130
    ck("busy channel: the score waits", tick(t, util=False)[0] == [])
    t += 60
    out, _ = tick(t)
    ck("then airs", out == ["Chiefs touchdown! Chiefs 17, Bengals 7."], out)
    espn.set(10, 7)                                   # overturned after it aired
    t += 60
    tick(t)
    t += 130
    out, _ = tick(t)
    ck("an aired score that comes off the board is corrected",
       out == ["Correction: Chiefs 10, Bengals 7."], out)
    espn.set(12, 7)                                   # two scores with no single play behind them
    t += 60
    tick(t)
    t += 130
    out, _ = tick(t)
    ck("an unexplained score says 'score', not a guess", out == ["Chiefs score! Chiefs 12, Bengals 7."], out)
    espn.set(12, 14, state="post", status="STATUS_FINAL", completed=True)
    t += 60
    out, _ = tick(t)
    ck("the final goes out on a loss", out == ["Final: Chiefs 12, Bengals 14."], out)
    t += 60
    ck("and only once", tick(t)[0] == [])
    ck("no score post ever carried a Bengals score change alone",
       all(p.startswith(("Chiefs at", "Chiefs touchdown", "Chiefs field goal", "Chiefs score",
                         "Correction", "Final")) for p in posts), posts)
    ck("schedule updated with the final for replies",
       [x for x in st["schedule"] if x["id"] == "401873119"][0]["completed"] is True)

    # --- joining a game already under way ----------------------------------------------------
    espn2 = ESPN()
    espn2.set(14, 3)
    st2 = {}
    out, _ = chiefs.step(CFG, st2, KICK + 3600, espn2, True, True, TZ)
    ck("mid-game start: old points are not posted", out == [], out)
    espn2.set(21, 3)
    espn2.play("KC", "TD", 21)
    chiefs.step(CFG, st2, KICK + 3660, espn2, True, True, TZ)
    out, _ = chiefs.step(CFG, st2, KICK + 3800, espn2, True, True, TZ)
    ck("mid-game start: new points are", out == ["Chiefs touchdown! Chiefs 21, Bengals 3."], out)

    # --- postponed, and the runaway cap --------------------------------------------------------
    espn3 = ESPN()
    espn3.set(0, 0, state="post", status="STATUS_POSTPONED", completed=False)
    st3 = {}
    ck("postponed: silence", chiefs.step(CFG, st3, KICK + 600, espn3, True, True, TZ)[0] == [])
    espn4 = ESPN()
    st4 = {}
    n4 = 0
    t4 = KICK + 60
    espn4.set(0, 0)
    chiefs.step(CFG, st4, t4, espn4, True, True, TZ)
    for i in range(1, 40):
        espn4.set(i * 3, 0)
        t4 += 60
        chiefs.step(CFG, st4, t4, espn4, True, True, TZ)
        t4 += 130
        n4 += len(chiefs.step(CFG, st4, t4, espn4, True, True, TZ)[0])
    ck("runaway cap per game", n4 == 15, n4)                 # a literal, not the constant

    # --- schedule refresh -----------------------------------------------------------------------
    st5 = {}
    e5 = ESPN()
    chiefs.refresh_schedule(st5, 1e9, e5)
    n = len(e5.urls)
    chiefs.refresh_schedule(st5, 1e9 + 600, e5)
    ck("schedule: cached between refreshes", len(e5.urls) == n)
    e5.down = True
    chiefs.refresh_schedule(st5, 1e9 + chiefs.SCHED_TTL_S + 1, e5)
    ck("schedule: a failed refresh keeps what we had", len(st5.get("schedule") or []) == 3)
    ck("TBD kickoff is never watched",
       chiefs.current_game([chiefs.parse_event(event(time_valid=False))], KICK) is None)

    # --- answers for the responder ---------------------------------------------------------------
    now = KICK - 2 * 86400
    a = chiefs.answer(st5, now, TZ)
    ck("answer: a result older than two days is left out",
       a == "Next: Chiefs at Bengals, Sun Dec 13, noon.", a)
    st6 = {"schedule": [chiefs.parse_event(event(eid="1", kick=now - 86400, kc=17, opp=10, state="post",
                                                 status="STATUS_FINAL", completed=True)),
                        chiefs.parse_event(event())]}
    a = chiefs.answer(st6, now, TZ)
    ck("answer: last and next", a == "Last: Chiefs 17, Bengals 10. Next: Chiefs at Bengals, Sun Dec 13, noon.", a)
    ck("answer: a cheer gets the next game only",
       chiefs.answer(st6, now, TZ, cheer=True) == "Go Chiefs! Next: Chiefs at Bengals, Sun Dec 13, noon.")
    live = dict(chiefs.parse_event(event(kc=14, opp=7, state="in", period=3, clock="8:21")), ts=KICK + 5000)
    st7 = {"schedule": st6["schedule"], "live": live}
    a = chiefs.answer(st7, KICK + 5060, TZ)
    ck("answer: live score in a game", a == "Chiefs 14, Bengals 7, 8:21 3rd qtr.", a)
    ck("answer: a cheer in a game is silent", chiefs.answer(st7, KICK + 5060, TZ, cheer=True) is None)
    ck("answer: a stale live score is never quoted",
       chiefs.answer(st7, KICK + 5000 + 301, TZ) is None)   # 5 min + 1 s, a literal
    ck("answer: TBD time said as TBD", "time TBD" in (chiefs.answer({"schedule": [
        chiefs.parse_event(event(time_valid=False))]}, now, TZ) or ""))
    ck("answer: nothing known, nothing said", chiefs.answer({}, now, TZ) is None)

    for text, want in [("Go Chiefs!", "cheer"), ("lets go chiefs!!", "cheer"), ("chiefs game?", "ask"),
                       ("whats the chiefs score?", "ask"), ("when do the chiefs play next?", "ask"),
                       ("did the chiefs win?", "ask"), ("the chiefs looked rough", None),
                       ("chiefs fan here, whats the weather?", None), ("I hate the chiefs?", None),
                       ("go royals", None), ("chiefs", None)]:
        got = chiefs.match_ask(text)
        ck(f"ask: {text!r}", got == want, got)

    # --- the reply plan --------------------------------------------------------------------------
    st_path = os.path.join(tempfile.mkdtemp(prefix="evalchfst-"), "status.json")
    json.dump({"metrics": {"chUtil": 5.0}}, open(st_path, "w"))
    responder.STATUS = st_path
    os.utime(st_path, (now, now))
    RC = {"RESPONDER_ENABLED": "true", "CHIEFS_REPLY_ENABLED": "true"}

    def rec(text="chiefs game?", **kw):
        r = {"text": text, "from": "!aaaaaaaa", "to": "^all", "channel": 0, "reaction": False}
        r.update(kw)
        return r

    def plan(r=None, cfg=None, st=None, state=st6, at=now):
        return responder.plan_chiefs(dict(RC, **(cfg or {})), st if st is not None else {},
                                     r or rec(), "!cccccccc", ts=at, own_ids=frozenset({777}), state=state)
    ck("reply: defaults OFF", responder.DEFAULTS["CHIEFS_REPLY_ENABLED"] == "false")
    p = plan()
    ck("reply: answers from the state", p[0] and p[4].startswith("Last: Chiefs 17"), p[:5])
    ck("reply: flag off", plan(cfg={"CHIEFS_REPLY_ENABLED": "false"})[0] is False)
    ck("reply: master switch", plan(cfg={"RESPONDER_ENABLED": "false"})[0] is False)
    ck("reply: not a DM", plan(rec(to="!cccccccc"))[0] is False)
    ck("reply: not inside another station's exchange", plan(rec(reply_to=555))[0] is False)
    ck("reply: nothing to say, nothing sent", plan(state={})[0] is False)
    stb = {}
    responder.commit_chiefs(stb, "!aaaaaaaa", "2026-12-11", ts=now)
    ck("reply: once per sender per half hour", plan(st=stb)[1] == "chiefs_sender_recent")
    os.utime(st_path, (now + 1900, now + 1900))
    ck("reply: fine after it", plan(st=stb, at=now + 1900)[0] is True)
    os.utime(st_path, (now, now))
    ck("reply: daily cap", plan(st={"chiefs_day": {"2026-12-11": 12}})[1] == "chiefs_budget_spent")

    # --- end to end: main() writes state, then the outbox -----------------------------------
    base = tempfile.mkdtemp(prefix="evalchf-")
    try:
        open(os.path.join(base, "config"), "w").write("RESPONDER_ENABLED=true\nCHIEFS_ENABLED=true\n")
        open(os.path.join(base, "inbox.jsonl"), "w").write("")
        e = ESPN()

        def run_at(t, send=True):
            json.dump({"ts": datetime.fromtimestamp(t - 30).isoformat(), "metrics": {"chUtil": 5.0}},
                      open(os.path.join(base, "status.json"), "w"))
            with contextlib.redirect_stdout(io.StringIO()):
                chiefs.main(["--send"] if send else [], base=base, now=t, get=e)

        def outbox():
            ob = os.path.join(base, "outbox")
            return sorted((json.load(open(os.path.join(ob, f)))["source"],
                           json.load(open(os.path.join(ob, f)))["text"])
                          for f in os.listdir(ob) if not f.startswith(".")) if os.path.isdir(ob) else []
        run_at(KICK - 7000, send=False)
        ck("e2e: a dry run writes nothing", outbox() == []
           and not os.path.exists(os.path.join(base, "chiefs-state.json")))
        run_at(KICK - 7000)
        ck("e2e: pre-game in the outbox as source chiefs",
           outbox() == [("chiefs", "Chiefs at Bengals today, noon. Go Chiefs!")], outbox())
        ck("e2e: state recorded", json.load(open(os.path.join(base, "chiefs-state.json")))["games"]
           ["401873119"]["pregame"] is True)
        run_at(KICK - 6000)
        ck("e2e: once", len(outbox()) == 1)
        open(os.path.join(base, "chiefs-state.json"), "w").write("{broken")
        run_at(KICK - 5000)
        ck("e2e: an unreadable state sends nothing", len(outbox()) == 1)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    return list(FAILS)


MUTATIONS = {
    "no hold": lambda: setattr(chiefs, "HOLD_S", 0),
    "pre-game ignores the conversation": lambda: setattr(chiefs, "step", (
        lambda f: lambda cfg, st, now, get, quiet, util_ok, tz: f(cfg, st, now, get, True, util_ok, tz))(chiefs.step)),
    "posts ignore a busy channel": lambda: setattr(chiefs, "step", (
        lambda f: lambda cfg, st, now, get, quiet, util_ok, tz: f(cfg, st, now, get, quiet, True, tz))(chiefs.step)),
    "no runaway cap": lambda: setattr(chiefs, "MAX_POSTS_PER_GAME", 10 ** 6),
    "stale live score quoted": lambda: setattr(chiefs, "LIVE_FRESH_S", 10 ** 12),
    "open-world ask": lambda: setattr(chiefs, "_ASK", frozenset(["chiefs", "x"]) | set(
        "i hate the fan here whats weather looked rough".split()) | chiefs._ASK),
    "kind always touchdown": lambda: setattr(chiefs, "score_kind", lambda *a: "touchdown"),
    "TBD kickoffs watched": lambda: setattr(chiefs, "current_game", lambda sched, now: next(
        (g for g in sched if g["kick"] - chiefs.PREGAME_FROM_S <= now <= g["kick"] + chiefs.GAME_SPAN_S), None)),
    "corrections dropped": lambda: setattr(chiefs, "correction_text", lambda *a: "Chiefs score! nope."),
}

if __name__ == "__main__":
    fails = run()
    for f in fails:
        print("  FAIL " + f)
    if "--self-test" in sys.argv:
        print("self-test -- each mutation must be CAUGHT:")
        keep = {n: getattr(chiefs, n) for n in ("HOLD_S", "step", "MAX_POSTS_PER_GAME", "LIVE_FRESH_S",
                                                "_ASK", "score_kind", "current_game", "correction_text")}
        for name, mutate in MUTATIONS.items():
            mutate()
            caught = bool(run())
            print(f"  [{'CAUGHT' if caught else 'SURVIVED'}] {name}")
            if not caught:
                fails.append("self-test: " + name)
            for n, v in keep.items():
                setattr(chiefs, n, v)
    print(f"eval_chiefs: {len(fails)} failed")
    sys.exit(1 if fails else 0)

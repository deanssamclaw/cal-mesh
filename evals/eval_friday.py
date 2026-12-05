#!/usr/bin/env python3
"""eval_friday.py -- the Friday post is a public broadcast on the presence timer, so the
forecast summary, the one-a-day precedence and the wish reply are tested, and the checks are
proved able to fail.

Run:  python3 evals/eval_friday.py               (exit 0 = pass)
      python3 evals/eval_friday.py --self-test   also proves the checks can FAIL
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
from datetime import date, datetime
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
otd = _load("ontheday")
fri = _load("friday")
presence = _load("presence")
responder = _load("responder")

FAILS = []


def ck(name, cond, detail=""):
    if not cond:
        FAILS.append(f"{name}  {detail}")


TZ = ZoneInfo("America/Chicago")
FRI = date(2026, 12, 4)          # a Friday, not a holiday
XMAS = date(2026, 12, 25)        # a Friday AND a holiday
CFG = {"RESPONDER_ENABLED": "true", "FRIDAY_ENABLED": "true", "PRESENCE_ENABLED": "true"}
WX = "Sat 60F mostly cloudy, Sun 54F light rain"

# NWS periods as measured from api.weather.gov on Friday 2026-12-04 evening
PERIODS = [
    {"name": "Tonight", "startTime": "2026-12-04T18:00:00-06:00", "isDaytime": False, "temperature": 47, "temperatureUnit": "F", "shortForecast": "Mostly Cloudy"},
    {"name": "Saturday", "startTime": "2026-12-05T06:00:00-06:00", "isDaytime": True, "temperature": 60, "temperatureUnit": "F", "shortForecast": "Mostly Cloudy"},
    {"name": "Saturday Night", "startTime": "2026-12-05T18:00:00-06:00", "isDaytime": False, "temperature": 49, "temperatureUnit": "F", "shortForecast": "Rain"},
    {"name": "Sunday", "startTime": "2026-12-06T06:00:00-06:00", "isDaytime": True, "temperature": 54, "temperatureUnit": "F", "shortForecast": "Light Rain"},
    {"name": "Sunday Night", "startTime": "2026-12-06T18:00:00-06:00", "isDaytime": False, "temperature": 30, "temperatureUnit": "F",
     "shortForecast": "Chance Light Rain then Partly Cloudy"},
]


def run():
    del FAILS[:]
    # --- the forecast ----------------------------------------------------------------------
    ck("summary: Saturday and Sunday daytime", fri.summarize(PERIODS) == WX, fri.summarize(PERIODS))
    ck("summary: night periods never used",
       fri.summarize([dict(p, isDaytime=False) for p in PERIODS]) is None)
    ck("summary: both days or nothing", fri.summarize(PERIODS[:3]) is None)
    long_ = [dict(p, shortForecast="Chance Showers And Thunderstorms Likely Overnight") for p in PERIODS]
    ck("summary: an overlong condition is dropped, the temperature kept",
       fri.summarize(long_) == "Sat 60F, Sun 54F", fri.summarize(long_))
    ck("summary: 'then' keeps the first clause", fri._cond("Rain then Partly Sunny") == "rain")
    ck("summary: Celsius refused", fri.summarize([dict(p, temperatureUnit="C") for p in PERIODS]) is None)
    ck("summary: nonsense temperatures refused",
       fri.summarize([dict(p, temperature=900) for p in PERIODS]) is None)
    hol_p = [dict(p, name="Independence Day") if p["name"] == "Sunday" else p for p in PERIODS]
    ck("summary: a holiday-named period is still Sunday", fri.summarize(hol_p) == WX, fri.summarize(hol_p))
    ck("summary: garbage is None", fri.summarize("x") is None and fri.summarize(None) is None)

    d = tempfile.mkdtemp(prefix="evalfri-")
    try:
        calls = []

        def get(url, cfg, timeout):
            calls.append(url)
            if "/points/" in url:
                return {"properties": {"forecast": "https://api.weather.gov/gridpoints/EAX/1,2/forecast"}}
            return {"properties": {"periods": PERIODS}}
        cp = os.path.join(d, "c.json")
        cfgw = {"WEATHER_POINT": "40.0,-100.0"}
        ck("weekend: fetched", fri.weekend(cfgw, get=get, now=1e9, cache_path=cp) == WX)
        n = len(calls)
        ck("weekend: cached within the hour", fri.weekend(cfgw, get=get, now=1e9 + 600, cache_path=cp) == WX
           and len(calls) == n)
        fri.weekend(cfgw, get=get, now=1e9 + 4000, cache_path=cp)
        ck("weekend: refetched after the hour", len(calls) > n)
        ck("weekend: a different point is not served from cache",
           fri.weekend({"WEATHER_POINT": "41.0,-101.0"}, get=lambda *a: 1 / 0, now=1e9 + 4001,
                       cache_path=cp) is None)
        ck("weekend: no point, no fetch", fri.weekend({}, get=get, cache_path=cp + "2") is None)
        ck("weekend: a failing fetch is None, never a crash",
           fri.weekend(cfgw, get=lambda *a: 1 / 0, now=1e9, cache_path=os.path.join(d, "n.json")) is None)
    finally:
        shutil.rmtree(d, ignore_errors=True)

    t = fri.post_text("Happy Friday, mesh!", WX)
    ck("post text", t == "Happy Friday, mesh! Weekend: Sat 60F mostly cloudy, Sun 54F light rain.", t)
    ck("post text: no forecast, no post", fri.post_text("Happy Friday, mesh!", None) is None)
    ck("opener: never last week's", all(fri.opener("TGIF, mesh!") != "TGIF, mesh!" for _ in range(50)))

    # --- the plan ---------------------------------------------------------------------------
    P = lambda cfg=CFG, day=FRI, hour=9, posted=False, heard=None, util=5.0, last=None, h=False, o=False: \
        fri.plan_post(cfg, day, hour, posted, heard, util, 1e9, 900, 25, last_send_ts=last,
                      holiday_today=h, otd_today=o)
    ck("plan: posts on a Friday morning", P()[1] == "post", P())
    ck("plan: master switch", P(cfg={**CFG, "RESPONDER_ENABLED": "false"})[0] is None)
    ck("plan: its own flag", P(cfg={**CFG, "FRIDAY_ENABLED": "false"})[0] is None)
    ck("plan: presence switch", P(cfg={**CFG, "PRESENCE_ENABLED": "false"})[0] is None)
    ck("plan: Fridays only", P(day=date(2026, 12, 3))[1] == "not_friday")
    ck("plan: one scheduled post a day", P(posted=True)[1] == "already_posted_today")
    ck("plan: unreadable history refuses", P(posted=None)[0] is None)
    ck("plan: a holiday wins", P(h=True)[1] == "holiday_today")
    ck("plan: on this day wins", P(o=True)[1] == "on_this_day_today")
    ck("plan: not before 8", P(hour=7)[0] is None)
    ck("plan: 11:00 is still morning", P(hour=11)[1] == "post")
    ck("plan: not from noon", P(hour=12)[0] is None)
    ck("plan: two hours after Cal's last post", P(last=1e9 - 3600)[1] == "too_soon_after_last_post")
    ck("plan: not into a conversation", P(heard=1e9 - 60)[0] is None)
    ck("plan: unknown channel waits", P(heard="unknown")[0] is None)
    ck("plan: busy channel waits", P(util=40.0)[0] is None)
    ck("plan: unknown utilization waits", P(util=None)[0] is None)
    ck("pending: before noon on a Friday", fri.pending(CFG, FRI, 7, False) is True)
    ck("pending: not once posted", fri.pending(CFG, FRI, 9, True) is False)
    ck("pending: not after the window", fri.pending(CFG, FRI, 12, False) is False)
    ck("pending: not on a holiday", fri.pending(CFG, FRI, 9, False, holiday_today=True) is False)
    ck("pending: not on a Thursday", fri.pending(CFG, date(2026, 12, 3), 9, False) is False)

    # --- the wish ---------------------------------------------------------------------------
    for text, want in [("Happy Friday!", "Happy Friday"), ("happy friday everyone", "Happy Friday"),
                       ("TGIF y'all", "TGIF"), ("Happy Friday from Springfield", "Happy Friday"),
                       ("Happy Fri-yay mesh", "Happy Friday"),
                       ("happy friday, is the weather ok?", None), ("happy friday but my power is out", None),
                       ("not a happy friday here", None), ("friday", None), ("what day is it", None)]:
        got = fri.match_wish(text, FRI)
        ck(f"wish: {text!r}", got == want, got)
    ck("wish: only on a Friday", fri.match_wish("Happy Friday!", date(2026, 12, 3)) is None)

    # --- the reply plan ---------------------------------------------------------------------
    st_path = os.path.join(tempfile.mkdtemp(prefix="evalfrist-"), "status.json")
    json.dump({"metrics": {"chUtil": 5.0}}, open(st_path, "w"))
    responder.STATUS = st_path
    ts = datetime(2026, 12, 4, 15, 0, tzinfo=TZ).timestamp()
    os.utime(st_path, (ts, ts))
    RC = {"RESPONDER_ENABLED": "true", "FRIDAY_REPLY_ENABLED": "true"}

    def rec(text="Happy Friday everyone!", **kw):
        r = {"text": text, "from": "!aaaaaaaa", "to": "^all", "channel": 0, "reaction": False}
        r.update(kw)
        return r

    def plan(r=None, cfg=None, st=None, wx=WX, at=ts):
        return responder.plan_friday(dict(RC, **(cfg or {})), st if st is not None else {},
                                     r or rec(), "!cccccccc", ts=at, own_ids=frozenset({777}),
                                     weekend=lambda c: wx)
    ck("reply: defaults OFF", responder.DEFAULTS["FRIDAY_REPLY_ENABLED"] == "false")
    ok = plan()
    ck("reply: answers with the weekend",
       ok[0] and ok[4] == "Happy Friday! Weekend: Sat 60F mostly cloudy, Sun 54F light rain.", ok[:5])
    ck("reply: off when its flag is off", plan(cfg={"FRIDAY_REPLY_ENABLED": "false"})[0] is False)
    ck("reply: off with the master switch", plan(cfg={"RESPONDER_ENABLED": "false"})[0] is False)
    ck("reply: no forecast, no reply", plan(wx=None)[0] is False)
    ck("reply: DMs are not answered here", plan(rec(to="!cccccccc"))[0] is False)
    ck("reply: not inside another station's exchange", plan(rec(reply_to=555))[0] is False)
    ck("reply: a reply to Cal's own post is fine", plan(rec(reply_to=777))[0] is True)
    ck("reply: not on a Thursday",
       plan(at=datetime(2026, 12, 3, 15, 0, tzinfo=TZ).timestamp())[0] is False)
    st = {}
    responder.commit_friday(st, "!aaaaaaaa", "2026-12-04")
    ck("reply: once per sender per day", plan(st=st)[1] == "friday_sender_today", plan(st=st)[1])
    ck("reply: daily cap", plan(st={"friday_day": {"2026-12-04": 8}})[1] == "friday_budget_spent")

    # --- end to end through presence ---------------------------------------------------------
    base = tempfile.mkdtemp(prefix="evalfripres-")
    keep_weekend = fri.weekend
    fri.weekend = lambda cfg, get=None, now=None, cache_path=None: WX
    try:
        os.makedirs(os.path.join(base, "data"))
        json.dump([], open(os.path.join(base, "data", "on_this_day.json"), "w"))
        json.dump({"christmas": [{"fact": "A sourced Christmas fact.", "source": "https://x.gov/y"}]},
                  open(os.path.join(base, "data", "holiday_facts.json"), "w"))
        open(os.path.join(base, "config"), "w").write(
            "RESPONDER_ENABLED=true\nFRIDAY_ENABLED=true\nPRESENCE_ENABLED=true\nPRESENCE_CHANCE=1\n"
            "PRESENCE_MIN_GAP_H=0\nHOLIDAY_ANNOUNCE_ENABLED=true\nON_THIS_DAY_ENABLED=true\n")

        def reset(entries=()):
            json.dump({"sends": []}, open(os.path.join(base, "presence-state.json"), "w"))
            open(os.path.join(base, "inbox.jsonl"), "w").write("")
            json.dump(list(entries), open(os.path.join(base, "data", "on_this_day.json"), "w"))
            shutil.rmtree(os.path.join(base, "outbox"), ignore_errors=True)
            for f in ("sent.jsonl", "holiday-state.json"):
                try:
                    os.remove(os.path.join(base, f))
                except OSError:
                    pass

        def at(day, h, m=0, send=True):
            now = datetime(day.year, day.month, day.day, h, m, tzinfo=TZ).timestamp()
            json.dump({"ts": datetime.fromtimestamp(now - 30).isoformat(), "metrics": {"chUtil": 5.0}},
                      open(os.path.join(base, "status.json"), "w"))
            with contextlib.redirect_stdout(io.StringIO()):
                presence.main(["--send"] if send else [], base=base, now=now)

        def outbox():
            ob = os.path.join(base, "outbox")
            return sorted((json.load(open(os.path.join(ob, f)))["source"],
                           json.load(open(os.path.join(ob, f)))["text"])
                          for f in os.listdir(ob) if not f.startswith(".")) if os.path.isdir(ob) else []

        reset()
        at(FRI, 7, 30)
        ck("e2e: the 7 AM greeting holds off on a Friday", outbox() == [], outbox())
        at(FRI, 8, 30, send=False)
        ck("e2e: a dry run writes nothing", outbox() == [], outbox())
        at(FRI, 8, 30)
        ob = outbox()
        ck("e2e: the Friday post goes out", len(ob) == 1 and ob[0][0] == "friday"
           and ob[0][1].endswith("Weekend: " + WX + "."), ob)
        at(FRI, 13)
        at(FRI, 19)
        ck("e2e: and nothing else that day", len(outbox()) == 1, outbox())
        st = json.load(open(os.path.join(base, "presence-state.json")))
        ck("e2e: recorded", st.get("friday") == ["2026-12-04"] and st.get("friday_last"), st)

        reset()
        at(XMAS, 9, 30)
        at(XMAS, 11, 45)
        at(XMAS, 15)
        ob = outbox()
        ck("e2e: Christmas on a Friday is the holiday's post alone",
           [s for s, _ in ob] == ["holiday"], ob)
        cfg_txt = open(os.path.join(base, "config")).read()
        open(os.path.join(base, "config"), "w").write(cfg_txt.replace("HOLIDAY_ANNOUNCE_ENABLED=true",
                                                                       "HOLIDAY_ANNOUNCE_ENABLED=false"))
        reset()
        at(XMAS, 9, 30)
        at(XMAS, 15)
        ob = outbox()
        ck("e2e: with the holiday post disarmed, the Friday post takes the day",
           [s for s, _ in ob] == ["friday"], ob)
        open(os.path.join(base, "config"), "w").write(cfg_txt)

        reset([{"date": "12-04", "year": 1990, "place": "x", "event": "An event.",
                "takeaway": "A lesson.", "event_source": "https://x.gov/a", "event_quote": "q" * 30,
                "takeaway_source": "https://x.gov/b", "takeaway_quote": "q" * 30, "local": True}])
        at(FRI, 9)
        at(FRI, 12, 30)
        at(FRI, 15)
        ob = outbox()
        ck("e2e: an on-this-day Friday is that post alone", [s for s, _ in ob] == ["onthisday"], ob)

        reset()
        fri.weekend = lambda *a, **k: None
        at(FRI, 9)
        ck("e2e: no forecast, no Friday post", outbox() == [], outbox())
        at(FRI, 13)
        ck("e2e: the afternoon greeting is still allowed after a missed Friday post",
           [s for s, _ in outbox()] == ["presence"], outbox())
    finally:
        fri.weekend = keep_weekend
        shutil.rmtree(base, ignore_errors=True)
    return list(FAILS)


MUTATIONS = {
    "any weekday": lambda: setattr(fri, "FRIDAY", 3) or setattr(fri, "plan_post", (
        lambda f: lambda cfg, today, *a, **k: f(cfg, FRI, *a, **k))(fri.plan_post)),
    "Friday beats the holiday": lambda: setattr(fri, "plan_post", (
        lambda f: lambda *a, **k: f(*a, **dict(k, holiday_today=False)))(fri.plan_post)),
    "Friday beats on this day": lambda: setattr(fri, "plan_post", (
        lambda f: lambda *a, **k: f(*a, **dict(k, otd_today=False)))(fri.plan_post)),
    "no daily cap": lambda: setattr(fri, "plan_post", (
        lambda f: lambda c, t, h, p, *a, **k: f(c, t, h, False if p else p, *a, **k))(fri.plan_post)),
    "greeting not held": lambda: setattr(fri, "pending", lambda *a, **k: False),
    "night periods used": lambda: setattr(fri, "summarize", (lambda f: lambda ps: f(
        [dict(p, isDaytime=True) for p in ps] if isinstance(ps, list) else ps))(fri.summarize)),
    "open-world wish": lambda: setattr(hol, "_only_greeting", lambda rest: True),
    "no forecast still posts": lambda: setattr(fri, "post_text", lambda o, wx: o),
    "window ignored": lambda: setattr(fri, "WINDOW", (0, 24)),
}

if __name__ == "__main__":
    fails = run()
    for f in fails:
        print("  FAIL " + f)
    if "--self-test" in sys.argv:
        print("self-test -- each mutation must be CAUGHT:")
        keep = {n: getattr(fri, n) for n in ("FRIDAY", "plan_post", "pending", "summarize",
                                             "post_text", "WINDOW")}
        keep_h = {"_only_greeting": hol._only_greeting}
        for name, mutate in MUTATIONS.items():
            mutate()
            caught = bool(run())
            print(f"  [{'CAUGHT' if caught else 'SURVIVED'}] {name}")
            if not caught:
                fails.append("self-test: " + name)
            for n, v in keep.items():
                setattr(fri, n, v)
            for n, v in keep_h.items():
                setattr(hol, n, v)
    print(f"eval_friday: {len(fails)} failed")
    sys.exit(1 if fails else 0)

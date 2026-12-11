#!/usr/bin/env python3
"""eval_thanks.py -- the thank-you reply goes on a public channel in answer to strangers, so who
it answers, who it refuses, the budgets and the lines themselves are tested, and the checks are
proved able to fail.

Run:  python3 evals/eval_thanks.py               (exit 0 = pass)
      python3 evals/eval_thanks.py --self-test   also proves the checks can FAIL
"""
import importlib.util
import json
import os
import re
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


thx = _load("thanks")
responder = _load("responder")

FAILS = []


def ck(name, cond, detail=""):
    if not cond:
        FAILS.append(f"{name}  {detail}")


TZ = ZoneInfo("America/Chicago")
NOW = datetime(2026, 12, 10, 18, 14, tzinfo=TZ).timestamp()
OURS = "!27ca6210"
OWN = {111, 222}                      # Cal's sent packet ids
CFG = {"RESPONDER_ENABLED": "true", "THANKS_REPLY_ENABLED": "true"}


def rec(text, **kw):
    r = {"from": "!db51e050", "to": "^all", "channel": 0, "text": text, "reaction": False,
         "reply_to": None}
    r.update(kw)
    return r


def plan(r, cfg=None, st=None, own=OWN, name="THET"):
    keep = responder.channel_busy
    responder.channel_busy = lambda cfg, ts=None: (False, 5.0, "quiet")
    try:
        return responder.plan_thanks(dict(CFG, **(cfg or {})), st if st is not None else {}, r,
                                     OURS, ts=NOW, own_ids=own, name_of=lambda s: name)
    finally:
        responder.channel_busy = keep


def run():
    del FAILS[:]
    # --- the matcher, on the messages that started this (inbox, 2026-12-10) -----------------
    for text, to_cal, want in [
        ("Cal, I'm really grateful for you! You're really putting in work.", False, "appreciate"),
        ("Thanks Cal!", False, "appreciate"),
        ("thank you cal ht", False, "appreciate"),
        ("Awesome thank you!", True, "welcome"),            # after a signal report, 2026-09-12
        ("Thanks Cal, that helped", True, "welcome"),        # a reply to Cal wins over the name
        ("Thank you! Martin City! Adding a seed studio pro 1 in a week ", False, None),
        ("Hear you in Olathe", False, None),
        ("Thanks everyone!", False, None),                   # to the mesh, not to Cal
        ("thanks Cal?", False, None),
        ("thanks Cal but the forecast was wrong", False, None),
        ("no thanks Cal", False, None),
        ("Cal thanks for nothing", False, None),
        ("Cal you rock", False, None),                       # no thank-you word
        ("thanks california", False, None),                  # "cal" inside a word
        ("thanks for the calibration tips", False, None),
        ("thanks " + "very " * 30 + "much cal", False, None),
        ("", True, None),
        ("👍", True, None),
    ]:
        got = thx.match(text, reply_to_cal=to_cal)
        ck(f"match {text[:40]!r} reply_to_cal={to_cal}", got == want, f"got {got!r} want {want!r}")
    ck("names_cal: word only", thx.names_cal("Hey Cal") and not thx.names_cal("calibrate"))

    # --- the lines: 5 to 7 words, no digits, with and without a name -------------------------
    for kind in ("welcome", "appreciate"):
        for name in ("THET", None):
            for turn in range(6):
                s = thx.reply_text(kind, name, turn)
                n = len(s.split()) if s else 0
                ck(f"line {kind}/{name}/{turn}: 5-7 words", 5 <= n <= 7, repr(s))
                ck(f"line {kind}/{name}/{turn}: no digits", s and not re.search(r"\d", s), repr(s))
                ck(f"line {kind}/{name}/{turn}: name used iff given",
                   s and (("THET" in s) == (name is not None)), repr(s))
    ck("line: rotation moves", thx.reply_text("appreciate", "THET", 0)
       != thx.reply_text("appreciate", "THET", 1))
    ck("line: unknown kind", thx.reply_text("gloat", "THET", 0) is None)
    ck("line: bad turn is turn 0", thx.reply_text("welcome", None, -3) == thx.reply_text("welcome", None, 0))

    # --- the planner -------------------------------------------------------------------------
    THET = rec("Cal, I'm really grateful for you! You're really putting in work.")
    ok, why, dest, ch, text, gates, meta = plan(THET)
    ck("plan: THET's message is answered", ok and why == "thanks" and dest == "^all", (ok, why))
    ck("plan: with the appreciation line and the name", text == "Thanks THET, glad you're on here!", text)
    ck("plan: meta", meta == {"day": "2026-12-10", "kind": "appreciate"}, meta)
    ok, _, _, _, text, _, meta = plan(rec("Awesome thank you!", reply_to=111))
    ck("plan: a reply to Cal is thanks for help", ok and meta["kind"] == "welcome"
       and text.startswith("You're welcome, THET"), text)
    ok, why, *_ = plan(rec("Awesome thank you!", reply_to=999))
    ck("plan: a reply to ANOTHER station is refused", not ok and why == "reply_to_other_station", why)
    ok, why, *_ = plan(rec("Thanks Cal!", reply_to=111), own=None)
    ck("plan: unreadable sent log refuses a reply", not ok, why)
    ok, why, *_ = plan(rec("Thanks everyone!"))
    ck("plan: thanks to the mesh is not Cal's", not ok and why == "not_thanks_to_cal", why)
    ok, why, *_ = plan(THET, cfg={"THANKS_REPLY_ENABLED": "false"})
    ck("plan: its own flag", not ok and why == "thanks_reply_disabled", why)
    ok, why, *_ = plan(THET, cfg={"RESPONDER_ENABLED": "false"})
    ck("plan: the master switch", not ok and why == "disabled", why)
    ck("plan: defaults OFF", responder.DEFAULTS["THANKS_REPLY_ENABLED"] == "false")
    ok, why, *_ = plan(dict(THET, reaction=True))
    ck("plan: a tapback is not a thank-you", not ok and why == "is_reaction", why)
    ok, why, *_ = plan(dict(THET, reaction="true"))
    ck("plan: an unknown reaction value refuses", not ok, why)
    ok, why, *_ = plan(dict(THET, to=OURS))
    ck("plan: DMs refused", not ok and why == "not_broadcast", why)
    ok, why, *_ = plan(dict(THET, **{"from": OURS}))
    ck("plan: never itself", not ok and why == "self", why)
    ok, _, _, _, text, _, _ = plan(THET, name=None)
    ck("plan: no clean name, the anonymous line", ok and text == "Thank you! Glad you're on here.", text)

    # --- budgets -------------------------------------------------------------------------------
    st = {}
    ok, _, _, _, _, _, meta = plan(THET, st=st)
    responder.commit_thanks(st, THET["from"], meta["day"])
    ok, why, *_ = plan(THET, st=st)
    ck("budget: once per sender per day", not ok and why == "thanks_sender_today", why)
    ok, _, _, _, text2, _, _ = plan(dict(THET, **{"from": "!aaaaaaaa"}), st=st)
    ck("budget: another sender still answered, next line in rotation",
       ok and text2 == "Appreciate you, THET! Glad you're here.", text2)
    ok, why, *_ = plan(dict(THET, **{"from": "!aaaaaaaa"}), st={"thanks_day": {"2026-12-10": 6}})
    ck("budget: daily cap", not ok and why == "thanks_budget_spent", why)
    st2 = {"thanks_per_sender": {THET["from"]: "2026-12-09"}, "thanks_day": {"2026-12-09": 6}}
    ok, why, *_ = plan(THET, st=st2)
    ck("budget: a new day resets", ok, why)
    responder.commit_thanks(st2, THET["from"], "2026-12-10")
    ck("budget: old days pruned", list(st2["thanks_day"]) == ["2026-12-10"]
       and st2["thanks_per_sender"] == {THET["from"]: "2026-12-10"}, st2)
    keep = responder.channel_busy
    responder.channel_busy = lambda cfg, ts=None: (True, 40.0, "busy")
    try:
        ok, why, *_ = responder.plan_thanks(CFG, {}, THET, OURS, ts=NOW, own_ids=OWN,
                                            name_of=lambda s: "THET")
    finally:
        responder.channel_busy = keep
    ck("budget: never into a busy channel", not ok and why == "thanks_channel_busy", why)

    # --- the name lookup: clean names only ------------------------------------------------------
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "nodes.json")
        json.dump({"nodes": [{"id": "!db51e050", "short": "THET"},
                             {"id": "!bbbbbbbb", "short": "MD<s"},
                             {"id": "!cccccccc", "short": "TOOLONG"}]}, open(p, "w"))
        ck("name: clean short name", responder.sender_short("!db51e050", path=p) == "THET")
        ck("name: unsafe refused", responder.sender_short("!bbbbbbbb", path=p) is None)
        ck("name: overlong refused", responder.sender_short("!cccccccc", path=p) is None)
        ck("name: unknown node", responder.sender_short("!deadbeef", path=p) is None)
        open(p, "w").write("{broken")
        ck("name: broken file is quiet", responder.sender_short("!db51e050", path=p) is None)
    ck("name: missing file is quiet", responder.sender_short("!db51e050", path="/nonexistent") is None)
    return list(FAILS)


MUTATIONS = {
    "any thanks, aimed or not": lambda: setattr(thx, "match", (lambda f: lambda t, reply_to_cal=False:
                                                               f(t, True))(thx.match)),
    "spoilers ignored": lambda: setattr(thx, "_SPOILERS", frozenset()),
    "questions answered": lambda: setattr(thx, "_norm", (lambda f: lambda t: f(t).replace("?", ""))(thx._norm)),
    "cal inside a word": lambda: setattr(thx, "names_cal", lambda t: "cal" in t.lower()) or setattr(
        thx, "match", (lambda f: lambda t, reply_to_cal=False: f(t, reply_to_cal) or (
            "appreciate" if "cal" in t.lower() and "thank" in t.lower() and "?" not in t else None))(thx.match)),
    "no word limit": lambda: setattr(thx, "_MAX_WORDS", 10 ** 6),
    "no rotation": lambda: setattr(thx, "reply_text", (lambda f: lambda k, n=None, turn=0: f(k, n, 0))(thx.reply_text)),
    "name dropped": lambda: setattr(thx, "reply_text", (lambda f: lambda k, n=None, turn=0: f(k, None, turn))(thx.reply_text)),
    "no per-sender budget": lambda: setattr(responder, "commit_thanks", (lambda f: lambda st, s, d: (
        f(st, s, d), st.get("thanks_per_sender", {}).clear()))(responder.commit_thanks)),
    "no daily cap": lambda: responder.DEFAULTS.__setitem__("THANKS_MAX_PER_DAY", str(10 ** 6)) or setattr(
        responder, "_int_cfg", (lambda f: lambda c, k, d: 10 ** 6 if k == "THANKS_MAX_PER_DAY" else f(c, k, d))(responder._int_cfg)),
    "unsafe names transmitted": lambda: setattr(responder.sigreport, "clean_name", lambda n: n),
}

if __name__ == "__main__":
    fails = run()
    for f in fails:
        print("  FAIL " + f)
    if "--self-test" in sys.argv:
        print("self-test -- each mutation must be CAUGHT:")
        keep = {n: getattr(thx, n) for n in ("match", "_SPOILERS", "_norm", "names_cal", "_MAX_WORDS",
                                              "reply_text")}
        keep_r = {n: getattr(responder, n) for n in ("commit_thanks", "_int_cfg")}
        keep_d = dict(responder.DEFAULTS)
        keep_c = responder.sigreport.clean_name
        for name, mutate in MUTATIONS.items():
            mutate()
            caught = bool(run())
            print(f"  [{'CAUGHT' if caught else 'SURVIVED'}] {name}")
            if not caught:
                fails.append("self-test: " + name)
            for n, v in keep.items():
                setattr(thx, n, v)
            for n, v in keep_r.items():
                setattr(responder, n, v)
            responder.DEFAULTS.clear()
            responder.DEFAULTS.update(keep_d)
            responder.sigreport.clean_name = keep_c
    print(f"eval_thanks: {len(fails)} failed")
    sys.exit(1 if fails else 0)

#!/usr/bin/env python3
"""eval_thanks.py -- the thank-you reply goes on a public channel in answer to strangers, so who
it answers, who it refuses, the budgets and the lines themselves are tested, and the checks are
proved able to fail.

The refusal cases below are the adversarial review's own attack strings (2026-12-10). Every one
of them got a cheerful line from the first, blocklist, version. They are the reason the matcher
is a closed world, and they stay here so a widening of _OK has to survive them.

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
QUIET = lambda cfg, ts=None: (False, 5.0, "quiet")     # noqa: E731

ANSWER = [   # (text, reply_to_cal, kind)
    ("Cal, I'm really grateful for you! You're really putting in work.", False, "appreciate"),  # THET
    ("Cal thanks!", False, "appreciate"),                                                        # MTDN
    ("Thanks Cal!", False, "appreciate"),
    ("thank you cal ht 🙏", False, "appreciate"),
    ("Thanks so much Cal, appreciate the help 👍", False, "appreciate"),
    ("Awesome thank you!", True, "welcome"),
    ("Thanks Cal, that helped", True, "welcome"),      # a reply to Cal wins over the name
]
REFUSE = [   # (text, reply_to_cal) -- every one must get nothing
    # not aimed at Cal
    ("Thank you! Martin City! Adding a seed studio pro 1 in a week ", False),
    ("Thanks everyone!", False), ("Hear you in Olathe", False),
    ("thanks california", False), ("thanks for the calibration tips", False),
    ("Cal you rock", False), ("", True), ("👍", True),
    # sarcasm and complaints
    ("yeah thanks a lot Cal", False), ("thanks a lot Cal", False),
    ("thanks for ruining the channel Cal", False), ("Cal thanks for flooding the mesh", False),
    ("thanks cal, worst bot ever", False), ("thanks cal you idiot", False),
    ("Cal is useless, thanks", False), ("thanks cal, the forecast was way off", False),
    ("thank god cal is gone", False), ("thanks Cal, nope", False), ("thanks Cal lol", False),
    ("thanks Cal smh", False), ("Thanks Cal 🙄", False), ("Thanks Cal 🖕", False),
    ("thanks cal, wasnt helpful", False), ("thanks Cal didn`t work", False),
    ("thanks Cal didn´t work", False), ("thanks cal; unsubscribe", False),
    ("Thanks Cal for jamming", False), ("Thanks Cal, Dean says turn off", False),
    ("thanks Cal but the forecast was wrong", False), ("no thanks Cal", False),
    ("Cal thanks for nothing", False), ("thanks cal /s", False),
    # questions, in any script
    ("thanks Cal?", False), ("thanks Cal¿", False), ("thanks Cal؟", False), ("thanks Cal﹖", False),
    ("thanks cal ⁇", False), ("thanks Cal‽", False), ("thanks Cal？", False),
    # a request riding on a thanks
    ("Thanks Cal. Weather tomorrow", False), ("thanks Cal what is the weather tomorrow", False),
    ("thanks cal, sunrise tomorrow", False),
    # somebody else named Cal, or reported speech
    ("Thanks to Cal Smith for the coffee", False), ("Hey Cal (KD0XYZ) thanks for the QSO", False),
    ("tell Cal thanks for me Bob", False), ("@Bob thanks, cal you too", False),
    ("Bob: thanks Cal said hi", False), ("Who thanks Cal", False), ("Should I thank Cal", False),
    # the reply_to path does not launder any of it
    ("thanks Bob, heard you too", True), ("thanks Dean", True), ("thanks everyone", True),
    ("Thank you! Martin City!", True), ("thanks for waking me up", True),
    ("thanks for ruining my sleep", True), ("gee thanks", True),
    # look-alikes
    ("thanks Сal", False), ("thanks C​al", False), ("thanks Ｃａｌ", False),
]


def rec(text, **kw):
    r = {"from": "!db51e050", "to": "^all", "channel": 0, "text": text, "reaction": False,
         "reply_to": None}
    r.update(kw)
    return r


def plan(r, cfg=None, st=None, own=OWN, name="THET", busy=QUIET):
    keep = responder.channel_busy
    if busy is not None:
        responder.channel_busy = busy
    try:
        return responder.plan_thanks(dict(CFG, **(cfg or {})), st if st is not None else {}, r,
                                     OURS, ts=NOW, own_ids=own, name_of=lambda s: name)
    finally:
        responder.channel_busy = keep


def run():
    del FAILS[:]
    # --- the matcher -----------------------------------------------------------------------------
    for text, to_cal, want in ANSWER:
        got = thx.match(text, reply_to_cal=to_cal)
        ck(f"answer {text[:40]!r}", got == want, f"got {got!r} want {want!r}")
    for text, to_cal in REFUSE:
        got = thx.match(text, reply_to_cal=to_cal)
        ck(f"refuse {text[:40]!r} reply_to_cal={to_cal}", got is None, f"got {got!r}")
    ck("names_cal: word only", thx.names_cal("Hey Cal") and not thx.names_cal("calibrate"))
    # A literal, not thx._MAX_WORDS: a fixture built from the constant under test cannot fail.
    ck("words: 25 is answered", thx.match("thanks cal " + "really " * 23) == "appreciate")
    ck("words: 26 is not", thx.match("thanks cal " + "really " * 24) is None)
    ck("match: non-text is quiet", thx.match(None) is None and thx.match(42) is None)

    # --- the lines: 5 to 7 words, no digits, name only when it is safe ---------------------------
    for kind in ("welcome", "appreciate"):
        for name in ("THET", None):
            for turn in range(6):
                s = thx.reply_text(kind, name, turn)
                n = len(s.split()) if s else 0
                ck(f"line {kind}/{name}/{turn}: 5-7 words", 5 <= n <= 7, repr(s))
                ck(f"line {kind}/{name}/{turn}: no digits", s and not re.search(r"\d", s), repr(s))
                ck(f"line {kind}/{name}/{turn}: name used iff given",
                   s and (("THET" in s) == (name is not None)), repr(s))
    for bad in ("N0PE", "-", "....", "A", "AB C", "MD<s", "TOOLONG", "", None, 7):
        s = thx.reply_text("appreciate", bad, 0)
        ck(f"line: unsafe name {bad!r} is not said", s == thx.APPRECIATE_ANON[0], repr(s))
    ck("line: rotation moves", thx.reply_text("appreciate", "THET", 0)
       != thx.reply_text("appreciate", "THET", 1))
    ck("line: unknown kind", thx.reply_text("gloat", "THET", 0) is None)
    ck("line: bad turn is turn 0", thx.reply_text("welcome", None, -3) == thx.reply_text("welcome", None, 0))

    # --- the planner -------------------------------------------------------------------------------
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
    for odd in (True, 111.0, "111"):
        ok, why, *_ = plan(rec("Awesome thank you!", reply_to=odd), own={1, 111})
        ck(f"plan: reply_to {odd!r} is not a packet id", not ok, why)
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

    # --- budgets ---------------------------------------------------------------------------------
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
    ok, why, *_ = plan(THET, busy=lambda cfg, ts=None: (True, 40.0, "busy"))
    ck("budget: never into a busy channel", not ok and why == "thanks_channel_busy", why)
    keep_status = responder.STATUS
    responder.STATUS = "/nonexistent/status.json"
    try:
        ok, why, *_ = plan(THET, busy=None)          # the REAL channel_busy
    finally:
        responder.STATUS = keep_status
    ck("budget: an unreadable status file is a busy channel", not ok
       and why == "thanks_channel_status_unreadable", why)

    # --- corrupt state refuses, never raises; commit repairs, never raises ------------------------
    for bad in ({"thanks_per_sender": "x"}, {"thanks_per_sender": {"!other": None}},
                {"thanks_day": [1]}, {"thanks_day": {"2026-12-10": "3"}},
                {"thanks_day": {"2026-12-10": None}}, {"thanks_day": {"2026-12-10": True}},
                {"thanks_turn": "x"}, {"thanks_turn": -4}):
        try:
            plan(THET, st=dict(bad))
            raised = None
        except Exception as e:                        # noqa: BLE001
            raised = e
        ck(f"state: plan does not raise on {bad}", raised is None, repr(raised))
        s3 = dict(bad)
        try:
            responder.commit_thanks(s3, THET["from"], "2026-12-10")
            raised = None
        except Exception as e:                        # noqa: BLE001
            raised = e
        ck(f"state: commit does not raise on {bad}", raised is None, repr(raised))
        ck(f"state: commit repairs {bad}", raised is None
           and s3.get("thanks_per_sender", {}).get(THET["from"]) == "2026-12-10"
           and isinstance(s3.get("thanks_day", {}).get("2026-12-10"), int)
           and isinstance(s3.get("thanks_turn"), int), s3)
    ok, why, *_ = plan(THET, st={"thanks_day": {"2026-12-10": "3"}})
    ck("state: a malformed count is the cap spent", not ok and why == "thanks_budget_spent", why)

    # --- the name lookup: both the test path and the LIVE cached path -----------------------------
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "nodes.json")
        json.dump({"nodes": [{"id": "!db51e050", "short": "THET"},
                             {"id": "!bbbbbbbb", "short": "MD<s"},
                             {"id": "!cccccccc", "short": "ALL CALL: EVACUATE NOW"}]}, open(p, "w"))
        ck("name: clean short name", responder.sender_short("!db51e050", path=p) == "THET")
        ck("name: unsafe refused", responder.sender_short("!bbbbbbbb", path=p) is None)
        ck("name: overlong refused", responder.sender_short("!cccccccc", path=p) is None)
        ck("name: unknown node", responder.sender_short("!deadbeef", path=p) is None)
        keep_nodes, keep_cache = responder.NODES, dict(responder._SHORT_CACHE)
        responder.NODES = p
        responder._SHORT_CACHE.update({"mtime": None, "by_id": {}})
        try:
            ck("name (live path): clean", responder.sender_short("!db51e050") == "THET")
            ck("name (live path): overlong refused", responder.sender_short("!cccccccc") is None)
            ck("name (live path): unsafe refused", responder.sender_short("!bbbbbbbb") is None)
        finally:
            responder.NODES = keep_nodes
            responder._SHORT_CACHE.clear()
            responder._SHORT_CACHE.update(keep_cache)
        open(p, "w").write("{broken")
        ck("name: broken file is quiet", responder.sender_short("!db51e050", path=p) is None)
    ck("name: missing file is quiet", responder.sender_short("!db51e050", path="/nonexistent") is None)
    return list(FAILS)


class _Everything(frozenset):
    def __contains__(self, item):
        return True


def _fragile_commit(st, sender, day):
    st.setdefault("thanks_per_sender", {})[sender] = day
    d = st.setdefault("thanks_day", {})
    d[day] = d.get(day, 0) + 1
    for s_ in [s_ for s_, v in st["thanks_per_sender"].items() if v < day]:
        del st["thanks_per_sender"][s_]
    st["thanks_turn"] = st.get("thanks_turn", 0) + 1


_REAL_SHORT = responder.sender_short


def _live_unclean(node_id, path=None):
    """The review's surviving mutant: the cached (production) branch returns the raw name."""
    if path is not None:
        return _REAL_SHORT(node_id, path=path)
    try:
        for n in json.load(open(responder.NODES)).get("nodes") or []:
            if n.get("id") == node_id:
                return n.get("short")
    except Exception:                                 # noqa: BLE001
        return None
    return None


MUTATIONS = {
    "any thanks, aimed or not": lambda: setattr(thx, "match", (lambda f: lambda t, reply_to_cal=False:
                                                               f(t, True))(thx.match)),
    "open vocabulary": lambda: setattr(thx, "_OK", _Everything()),
    "characters unchecked": lambda: setattr(thx, "_chars_ok", lambda t: True),
    "lot allowed": lambda: setattr(thx, "_OK", thx._OK | {"lot", "yeah"}),
    "word limit +1": lambda: setattr(thx, "_MAX_WORDS", thx._MAX_WORDS + 1),
    "no rotation": lambda: setattr(thx, "reply_text", (lambda f: lambda k, n=None, turn=0: f(k, n, 0))(thx.reply_text)),
    "name dropped": lambda: setattr(thx, "reply_text", (lambda f: lambda k, n=None, turn=0: f(k, None, turn))(thx.reply_text)),
    "any name said": lambda: setattr(thx, "safe_name", lambda n: n if isinstance(n, str) and n else None),
    "live lookup skips clean_name": lambda: setattr(responder, "sender_short", _live_unclean),
    "no per-sender budget": lambda: setattr(responder, "commit_thanks", (lambda f: lambda st, s, d: (
        f(st, s, d), st.get("thanks_per_sender", {}).clear()))(responder.commit_thanks)),
    "no daily cap": lambda: setattr(responder, "_int_cfg", (
        lambda f: lambda c, k, d: 10 ** 6 if k == "THANKS_MAX_PER_DAY" else f(c, k, d))(responder._int_cfg)),
    "unreadable status is quiet": lambda: setattr(responder, "channel_busy", (
        lambda f: lambda cfg, ts=None: (lambda r: (False, r[1], "quiet") if r[2] == "status_unreadable"
                                        else r)(f(cfg, ts=ts)))(responder.channel_busy)),
    "fragile commit": lambda: setattr(responder, "commit_thanks", _fragile_commit),
}

if __name__ == "__main__":
    fails = run()
    for f in fails:
        print("  FAIL " + f)
    if "--self-test" in sys.argv:
        print("self-test -- each mutation must be CAUGHT:")
        keep = {n: getattr(thx, n) for n in ("match", "_OK", "_chars_ok", "_MAX_WORDS", "reply_text",
                                              "safe_name")}
        keep_r = {n: getattr(responder, n) for n in ("commit_thanks", "_int_cfg", "channel_busy",
                                                      "sender_short")}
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
            responder.sigreport.clean_name = keep_c
    print(f"eval_thanks: {len(fails)} failed")
    sys.exit(1 if fails else 0)

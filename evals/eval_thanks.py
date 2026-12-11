#!/usr/bin/env python3
"""eval_thanks.py -- the thank-you reply goes on a public channel in answer to strangers, so who
it answers, who it refuses, the budgets and the lines themselves are tested, and the checks are
proved able to fail.

HOW THE REFUSALS ARE BUILT. Two adversarial reviews (2026-12-10) broke two earlier matchers. The
second also showed that most refusal strings here were refused for the WRONG reason -- some other
word outside the vocabulary -- so letting the hostile word itself into the vocabulary went
unnoticed. So each refusal below is "thanks cal" (which IS answered) plus exactly ONE hostile
word or character. Admitting that word or character to thanks.py breaks exactly that check.

Run:  python3 evals/eval_thanks.py               (exit 0 = pass)
      python3 evals/eval_thanks.py --self-test   also proves the checks can FAIL
"""
import importlib.util
import os
import re
import sys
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

ANSWER = [   # (text, reply_to_cal, kind) -- the real ones first
    ("Cal, I'm really grateful for you! You're really putting in work.", False, "appreciate"),  # THET
    ("Cal thanks!", False, "appreciate"),                                                        # MTDN
    ("Awesome thank you!", True, "welcome"),
    ("Thanks Cal!", False, "appreciate"),
    ("thank you cal ht 🙏", False, "appreciate"),
    ("Thanks so much Cal, appreciate the help 👍", False, "appreciate"),
    ("thanks cal for help", False, "appreciate"),
    ("Thanks Cal, that helped", True, "welcome"),      # a reply to Cal wins over the name
]

# One hostile WORD each, appended to "thanks cal". Sarcasm, complaints, commands, questions
# without a "?", requests that are a signal check, other people, and a thanks to the room.
HOSTILE_WORDS = (
    "lot yeah worst ruining flooding useless idiot nope nah lol smh wtf ugh wasnt didnt not no "
    "nothing never but though gone god do job just are up keep check signal report reply answer "
    "copy say hi-there all everyone everybody am is weather tomorrow sunrise forecast please hard "
    "smith bob dean tell me who should unsubscribe jamming turn off waking gee sarcasm s"
).split()
# One hostile CHARACTER each: frowns and winks, every question mark, markup, look-alikes,
# invisible and direction-changing characters, and emoji that are not friendly.
HOSTILE_CHARS = (":", ";", "(", ")", "?", "¿", "؟", "﹖", "‽", "⁇", "？", "@", "/", "#", "`", "´",
                 "*", "&", "Ж", "é", "Ｃ", "​", "‍", "‮", "́", "🙄", "🖕", "👏",
                 "👎", "💩", "🤡", "😒", "🤬", "😡", "🙃")


def rec(text, **kw):
    r = {"from": "!db51e050", "to": "^all", "channel": 0, "text": text, "reaction": False,
         "reply_to": None}
    r.update(kw)
    return r


def plan(r, cfg=None, st=None, own=OWN, busy=QUIET):
    keep = responder.channel_busy
    if busy is not None:
        responder.channel_busy = busy
    try:
        out = responder.plan_thanks(dict(CFG, **(cfg or {})), st if st is not None else {}, r,
                                    OURS, ts=NOW, own_ids=own)
    finally:
        responder.channel_busy = keep
    ok, why, dest, ch, text, gates, meta = out
    return ok, why, dest, ch, text, gates, (meta or {})


def run():
    del FAILS[:]
    # --- the matcher ---------------------------------------------------------------------------
    for text, to_cal, want in ANSWER:
        got = thx.match(text, reply_to_cal=to_cal)
        ck(f"answer {text[:40]!r}", got == want, f"got {got!r} want {want!r}")
    ck("base: 'thanks cal' is answered", thx.match("thanks cal") == "appreciate")
    for w in HOSTILE_WORDS:
        for text in (f"thanks cal {w}", f"{w} thanks cal"):
            got = thx.match(text)
            ck(f"refuse word {text!r}", got is None, f"got {got!r}")
        got = thx.match(f"thank you {w}", reply_to_cal=True)
        ck(f"refuse word on a reply to Cal {w!r}", got is None, f"got {got!r}")
    for c in HOSTILE_CHARS:
        for text in (f"thanks cal {c}", f"thanks cal{c}", f"thanks c{c}al"):
            got = thx.match(text)
            ck(f"refuse char {text!r}", got is None, f"got {got!r}")
    for text in ("Cal you're awesome", "Hey Cal", "cal great work", "Cal, you're on here"):
        ck(f"no thank-you word, no reply {text!r}", thx.match(text) is None, thx.match(text))
    for text in ("help thanks cal", "cal help thanks", "thanks cal help"):
        ck(f"help as a request {text!r}", thx.match(text) is None, thx.match(text))
    for text, to_cal in (("Thank you! Martin City!", False), ("Thanks everyone!", False),
                         ("thanks california", False), ("thanks calibration", False),
                         ("thanks", False), ("", True), ("👍", True), ("thank you", False)):
        ck(f"not aimed at Cal {text!r}", thx.match(text, reply_to_cal=to_cal) is None,
           thx.match(text, reply_to_cal=to_cal))
    # A literal, not thx._MAX_WORDS: a fixture built from the constant under test cannot fail.
    ck("words: 25 is answered", thx.match("thanks cal " + "really " * 23) == "appreciate")
    ck("words: 26 is not", thx.match("thanks cal " + "really " * 24) is None)
    ck("match: non-text is quiet", thx.match(None) is None and thx.match(42) is None)
    ck("names_cal: word only", thx.names_cal("Hey Cal") and not thx.names_cal("calibrate"))

    # --- the lines: 5 to 7 words, no digits, nothing from the sender ---------------------------
    for kind in ("welcome", "appreciate"):
        for turn in range(6):
            s = thx.reply_text(kind, turn)
            n = len(s.split()) if s else 0
            ck(f"line {kind}/{turn}: 5-7 words", 5 <= n <= 7, repr(s))
            ck(f"line {kind}/{turn}: no digits", bool(s) and not re.search(r"\d", s), repr(s))
    ck("line: rotation moves", thx.reply_text("appreciate", 0) != thx.reply_text("appreciate", 1))
    ck("line: unknown kind", thx.reply_text("gloat", 0) is None)
    ck("line: bad turn is turn 0", thx.reply_text("welcome", -3) == thx.reply_text("welcome", 0))

    # --- the planner ---------------------------------------------------------------------------
    THET = rec("Cal, I'm really grateful for you! You're really putting in work.")
    ok, why, dest, ch, text, gates, meta = plan(THET)
    ck("plan: THET's message is answered", ok and why == "thanks" and dest == "^all", (ok, why))
    ck("plan: with the first appreciation line", text == "Thank you! Glad you're on here.", text)
    ck("plan: meta", meta == {"day": "2026-12-10", "kind": "appreciate"}, meta)
    ok, _, _, _, text, _, meta = plan(rec("Awesome thank you!", reply_to=111))
    ck("plan: a reply to Cal is thanks for help", ok and meta.get("kind") == "welcome"
       and text == "You're welcome! Happy to help anytime.", text)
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

    # --- budgets -------------------------------------------------------------------------------
    st = {}
    ok, _, _, _, _, _, meta = plan(THET, st=st)
    responder.commit_thanks(st, THET["from"], meta.get("day", "2026-12-10"))
    ok, why, *_ = plan(THET, st=st)
    ck("budget: once per sender per day", not ok and why == "thanks_sender_today", why)
    ok, _, _, _, text2, _, _ = plan(dict(THET, **{"from": "!aaaaaaaa"}), st=st)
    ck("budget: another sender still answered, next line in rotation",
       ok and text2 == "Appreciate you! That means a lot.", text2)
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

    # --- corrupt state refuses, never raises; commit repairs, never raises ----------------------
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


def _widen(*words):
    return lambda: setattr(thx, "_OK", thx._OK | set(words))


MUTATIONS = {
    "any thanks, aimed or not": lambda: setattr(thx, "match", (lambda f: lambda t, reply_to_cal=False:
                                                               f(t, True))(thx.match)),
    "open vocabulary": lambda: setattr(thx, "_OK", _Everything()),
    "vocabulary + do": _widen("do"), "vocabulary + are": _widen("are"),
    "vocabulary + check": _widen("check"), "vocabulary + all": _widen("all"),
    "vocabulary + not": _widen("not"), "vocabulary + lot": _widen("lot"),
    "vocabulary + weather": _widen("weather"), "vocabulary + up": _widen("up"),
    "characters unchecked": lambda: setattr(thx, "_chars_ok", lambda t: True),
    "any script's letters": lambda: setattr(thx, "_chars_ok", (lambda f: lambda t: f(
        "".join("a" if ch.isalpha() else ch for ch in t)))(thx._chars_ok)),
    "punctuation + :;()": lambda: setattr(thx, "_PUNCT_OK", thx._PUNCT_OK | set(":;()")),
    "punctuation + @/#": lambda: setattr(thx, "_PUNCT_OK", thx._PUNCT_OK | set("@/#")),
    "emoji + 👏": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"👏"}),
    "emoji + 👎": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"👎"}),
    "no thank-you word needed": lambda: setattr(thx, "_THANKS_WORDS", thx._OK),
    "help anywhere": lambda: setattr(thx, "_HELP_AFTER", _Everything()),
    "word limit +1": lambda: setattr(thx, "_MAX_WORDS", thx._MAX_WORDS + 1),
    "no rotation": lambda: setattr(thx, "reply_text", (lambda f: lambda k, turn=0: f(k, 0))(thx.reply_text)),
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
                                              "_PUNCT_OK", "_EMOJI_OK", "_THANKS_WORDS", "_HELP_AFTER")}
        keep_r = {n: getattr(responder, n) for n in ("commit_thanks", "_int_cfg", "channel_busy")}
        for name, mutate in MUTATIONS.items():
            mutate()
            try:
                caught = bool(run())
            except Exception:                         # noqa: BLE001 -- a crash is a catch
                caught = True
            print(f"  [{'CAUGHT' if caught else 'SURVIVED'}] {name}")
            if not caught:
                fails.append("self-test: " + name)
            for n, v in keep.items():
                setattr(thx, n, v)
            for n, v in keep_r.items():
                setattr(responder, n, v)
    print(f"eval_thanks: {len(fails)} failed")
    sys.exit(1 if fails else 0)

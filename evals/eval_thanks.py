#!/usr/bin/env python3
"""eval_thanks.py -- the thank-you reply goes on a public channel in answer to strangers, so who
it answers, who it refuses, the budgets and the lines themselves are tested, and the checks are
proved able to fail.

HOW THE REFUSALS ARE BUILT. Three adversarial reviews (2026-12-10) broke three earlier matchers;
every string that got a cheerful line from any of them is in REFUSE. On top of those, each
HOSTILE_WORDS / HOSTILE_CHARS check is "thanks cal" (which IS answered) plus exactly ONE hostile
word or character, so admitting it is caught by exactly that check. The wiring is checked too:
removing thanks from REPLY_TABLE used to change no suite's result.

Run:  python3 evals/eval_thanks.py               (exit 0 = pass)
      python3 evals/eval_thanks.py --self-test   also proves the checks can FAIL
"""
import hashlib
import importlib.util
import inspect
import json
import tempfile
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
LANGUAGE_FP = "139f2bb470151a94"      # fingerprint of the accepted language; see "language: pinned"

ANSWER = [   # (text, reply_to_cal, kind) -- the real ones first
    ("Cal, I'm really grateful for you! You're really putting in work.", False, "appreciate"),  # THET
    ("Cal thanks!", False, "appreciate"),                                                        # MTDN
    ("Awesome thank you!", True, "welcome"),
    ("Thanks Cal!", False, "appreciate"),
    ("thank you cal ht 🙏", False, "appreciate"),
    ("Thanks so much Cal, appreciate the help 👍", False, "appreciate"),
    ("thanks for the help cal", False, "appreciate"),
    ("Thanks Cal, that helped", True, "welcome"),      # a reply to Cal wins over the name
    ("thanks for the report", True, "welcome"),
    ("Hey Cal, thanks again!", False, "appreciate"),
]

# Every string that got a cheerful line from an earlier matcher (three reviews, 2026-12-10),
# plus the obvious neighbours. (text, reply_to_cal). Every one must get nothing.
REFUSE = [
    # review 1 -- sarcasm, complaints, requests, other people
    ("yeah thanks a lot Cal", False), ("thanks a lot Cal", False),
    ("thanks for ruining the channel Cal", False), ("Cal thanks for flooding the mesh", False),
    ("thanks cal, worst bot ever", False), ("thanks cal you idiot", False),
    ("Cal is useless, thanks", False), ("thanks cal, the forecast was way off", False),
    ("thank god cal is gone", False), ("thanks Cal, nope", False), ("thanks Cal lol", False),
    ("Thanks Cal 🙄", False), ("Thanks Cal 🖕", False), ("thanks cal, wasnt helpful", False),
    ("thanks cal; unsubscribe", False), ("Thanks Cal for jamming", False),
    ("Thanks Cal, Dean says turn off", False), ("thanks Cal but the forecast was wrong", False),
    ("no thanks Cal", False), ("Cal thanks for nothing", False), ("thanks cal /s", False),
    ("Thanks Cal. Weather tomorrow", False), ("thanks Cal what is the weather tomorrow", False),
    ("thanks cal, sunrise tomorrow", False), ("Thanks to Cal Smith for the coffee", False),
    ("Hey Cal (KD0XYZ) thanks for the QSO", False), ("tell Cal thanks for me Bob", False),
    ("@Bob thanks, cal you too", False), ("Bob: thanks Cal said hi", False),
    ("Who thanks Cal", False), ("Should I thank Cal", False),
    ("thanks Bob, heard you too", True), ("thanks Dean", True), ("thanks everyone", True),
    ("Thank you! Martin City!", True), ("thanks for waking me up", True),
    ("thanks for ruining my sleep", True), ("gee thanks", True),
    # review 2 -- allowed words combined; frowns and claps
    ("thanks Cal, do your job", False), ("Thanks Cal, just do your job", False),
    ("Thanks Cal, are you up", False), ("thanks Cal, you up", False),
    ("Cal, do you copy, thanks", False), ("thanks cal, signal check", False),
    ("Cal, appreciate a signal check", False), ("Cal appreciate a reply", False),
    ("Thanks Cal, check in", False), ("Thanks Cal, say hi to the mesh", False),
    ("Thanks all! -Cal", False), ("thanks all, i am cal", False), ("Cal thanks you all", False),
    ("Thanks Cal :(", False), ("Thanks Cal ;)", False), ("Thanks Cal 👏👏👏", False),
    # review 3 -- any order of allowed words
    ("Thanks Cal, you good", False), ("thanks cal you on here", False), ("Cal on here, thanks", False),
    ("thanks cal, you here", False), ("thanks cal you been on here", False),
    ("Cal, I'm here for help, thanks", False), ("thanks cal, i'm on here for help", False),
    ("So much for the help, Cal. Thanks.", False), ("so much for that, thanks cal", False),
    ("so much for the help. thanks", True), ("Thanks for the help! -Cal", False),
    ("thanks so much! - cal", False), ("Oh great, thanks Cal", False), ("wow. thanks cal.", False),
    ("thanks cal 🙂", False), ("oh great, thanks", True), ("thanks cal, i'm good", False),
    ("i'm good, thanks cal", False), ("thanks cal for help", False),
    # not aimed at Cal, or not a thank-you at all
    ("Thanks everyone!", False), ("Hear you in Olathe", False), ("thanks california", False),
    ("thanks for the calibration tips", False), ("Cal you rock", False), ("Hey Cal", False),
    ("Cal, great work", False), ("Cal, you're really putting in work", False),
    ("thanks", False), ("thank you", False), ("", True), ("👍", True), ("cal", False),
]

# One hostile WORD each, appended to "thanks cal" (which IS answered).
HOSTILE_WORDS = (
    "lot yeah worst ruining flooding useless idiot nope nah lol smh wtf ugh wasnt didnt not no "
    "nothing never but though gone god do job just are up keep check signal report reply answer "
    "copy say all everyone am is weather tomorrow sunrise forecast please hard smith bob dean "
    "tell me who should unsubscribe jamming turn off waking gee sarcasm whatever sure spam stop "
    "bad need can test finally good here on"
).split()
# One hostile CHARACTER each.
HOSTILE_CHARS = (":", ";", "(", ")", "?", "¿", "؟", "﹖", "‽", "⁇", "？", "@", "/", "#", "`", "´",
                 "*", "&", "-", "~", '"', "…", "Ж", "é", "Ｃ", "0", "7", "​", "‍",
                 "‮", "́", "🙄", "🖕", "👏", "👎", "💩", "🤡", "😒", "🤬", "😡", "🙃",
                 "🙂", "😐", "💀", "🤦")

def rec(text, **kw):
    r = {"from": "!db51e050", "to": "^all", "channel": 0, "text": text, "reaction": False,
         "reply_to": None}
    r.update(kw)
    return r


def plan(r, cfg=None, st=None, own=OWN, busy=QUIET, planner=None):
    keep = responder.channel_busy
    if busy is not None:
        responder.channel_busy = busy
    try:
        out = (planner or responder.plan_thanks)(dict(CFG, **(cfg or {})),
                                                 st if st is not None else {}, r,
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
    for text, to_cal in REFUSE:
        got = thx.match(text, reply_to_cal=to_cal)
        ck(f"refuse {text[:40]!r} reply_to_cal={to_cal}", got is None, f"got {got!r}")
    ck("base: 'thanks cal' is answered", thx.match("thanks cal") == "appreciate")
    for w in HOSTILE_WORDS:
        for text in (f"thanks cal {w}", f"{w} thanks cal", f"thanks cal, {w}"):
            got = thx.match(text)
            ck(f"refuse word {text!r}", got is None, f"got {got!r}")
        got = thx.match(f"thank you {w}", reply_to_cal=True)
        ck(f"refuse word on a reply to Cal {w!r}", got is None, f"got {got!r}")
    for c in HOSTILE_CHARS:
        for text in (f"thanks cal {c}", f"thanks cal{c}", f"thanks c{c}al"):
            got = thx.match(text)
            ck(f"refuse char {text!r}", got is None, f"got {got!r}")
    # Literals, not thx._MAX_WORDS: a fixture built from the constant under test cannot fail.
    ck("words: 25 is answered", thx.match("thanks cal, " * 12 + "thanks") == "appreciate")
    ck("words: 26 is not", thx.match("thanks cal, " * 13) is None)
    ck("match: non-text is quiet", thx.match(None) is None and thx.match(42) is None)
    ck("names_cal: word only", thx.names_cal("Hey Cal") and not thx.names_cal("calibrate"))

    # --- the wiring: in main(), after sigreport and the holiday wish, ahead of both ladders ------
    names = [r[0] for r in responder.REPLY_TABLE]
    ck("wiring: thanks is in the reply table", "thanks" in names, names)
    row = dict((r[0], r) for r in responder.REPLY_TABLE).get("thanks")
    ck("wiring: with its own planner and committer", row is not None
       and row[1] is responder.plan_thanks and row[2] is responder.commit_thanks, row)
    src = inspect.getsource(responder.main)
    i_sig, i_hol = src.find("plan_sigreport(cfg"), src.find("plan_holiday(")
    i_tab, i_ladder = src.find("in REPLY_TABLE"), src.find("if should:")
    ck("wiring: main() walks the table after sigreport and holiday, before the ladder",
       -1 not in (i_sig, i_hol, i_tab, i_ladder) and i_sig < i_hol < i_tab < i_ladder,
       (i_sig, i_hol, i_tab, i_ladder))
    ck("wiring: main() spends the budget through commit_reply",
       src.count("commit_reply(committer, st, rec, x_meta)") == 1)

    # --- the accepted language is pinned. Widening a shape or an emoji changes this fingerprint,
    # so it fails here until the change is deliberate: re-run the review's attacks, then update.
    fp = hashlib.sha256("\n".join([thx._THANKS_RE.pattern, thx._OTHER_RE.pattern,
                                    "".join(sorted(thx._EMOJI_OK)), str(thx._MAX_WORDS)]
                                   ).encode()).hexdigest()[:16]
    ck("language: pinned", fp == LANGUAGE_FP, fp)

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

    # --- budgets, spent the way main() spends them --------------------------------------------
    row = dict((r[0], r) for r in responder.REPLY_TABLE)["thanks"]

    def stream(senders):
        st_, sent = {}, 0
        for snd in senders:
            ok_, _, _, _, _, _, m_ = plan(dict(THET, **{"from": snd}), st=st_, planner=row[1])
            if ok_:
                sent += 1
                responder.commit_reply(row[2], st_, {"from": snd}, m_)
        return sent
    n20 = stream([f"!{i:08x}" for i in range(20) for _ in range(3)])
    ck("budget (live path): 20 senders x 3 -> the daily cap of 6", n20 == 6, n20)
    nab = stream(["!aaaaaaaa", "!bbbbbbbb", "!aaaaaaaa", "!bbbbbbbb", "!aaaaaaaa"])
    ck("budget (live path): A B A B A -> 2", nab == 2, nab)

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
    with tempfile.TemporaryDirectory() as d:
        sp = os.path.join(d, "status.json")
        for body, age, want in (({"metrics": {"chUtil": 5.0}}, 3600, "thanks_channel_status_stale"),
                                ({"metrics": {}}, 0, "thanks_channel_util_absent"),
                                ({"metrics": {"chUtil": "x"}}, 0, "thanks_channel_util_not_a_number"),
                                ({"metrics": {"chUtil": 5.0}}, 0, None)):
            json.dump(body, open(sp, "w"))
            os.utime(sp, (NOW - age, NOW - age))
            responder.STATUS = sp
            try:
                ok, why, *_ = plan(THET, busy=None)
            finally:
                responder.STATUS = keep_status
            if want:
                ck(f"budget: {want[15:]} is a busy channel", not ok and why == want, why)
            else:
                ck("budget: a fresh quiet status is quiet", ok, why)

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


def _fragile_commit(st, sender, day):
    st.setdefault("thanks_per_sender", {})[sender] = day
    d = st.setdefault("thanks_day", {})
    d[day] = d.get(day, 0) + 1
    for s_ in [s_ for s_, v in st["thanks_per_sender"].items() if v < day]:
        del st["thanks_per_sender"][s_]
    st["thanks_turn"] = st.get("thanks_turn", 0) + 1


def _re(attr, pattern):
    return lambda: setattr(thx, attr, re.compile(pattern(getattr(thx, attr).pattern)))


MUTATIONS = {
    "any thanks, aimed or not": lambda: setattr(thx, "match", (lambda f: lambda t, reply_to_cal=False:
                                                               f(t, True))(thx.match)),
    "any side clause": _re("_OTHER_RE", lambda p: ".*"),
    "thanks clause takes any tail": _re("_THANKS_RE", lambda p: f"(?:{p})(?: .*)?"),
    "thanks clause takes any head": _re("_THANKS_RE", lambda p: f"(?:.* )?(?:{p})"),
    "side clause counts as thanks": lambda: setattr(thx, "_THANKS_RE", re.compile(
        thx._THANKS_RE.pattern + "|" + thx._OTHER_RE.pattern)),
    "for help": _re("_THANKS_RE", lambda p: p.replace("(?:the|your|all the) ", "(?:(?:the|your|all the) )?")),
    "oh and wow": _re("_OTHER_RE", lambda p: p + "|(?:oh(?: great)?|wow)"),
    "so much for": _re("_OTHER_RE", lambda p: p + "|(?:so much for (?:the|your) help|so much for that)"),
    "you on here": _re("_OTHER_RE", lambda p: p + "|(?:you (?:good|here|on here|been on here))"),
    "emoji + 🙂": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"🙂"}),
    "emoji + 👏": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"👏"}),
    "emoji + 💀": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"💀"}),
    "word limit +1": lambda: setattr(thx, "_MAX_WORDS", thx._MAX_WORDS + 1),
    "no rotation": lambda: setattr(thx, "reply_text", (lambda f: lambda k, turn=0: f(k, 0))(thx.reply_text)),
    "dropped from the table": lambda: setattr(responder, "REPLY_TABLE", tuple(
        r for r in responder.REPLY_TABLE if r[0] != "thanks")),
    "wrong committer in the table": lambda: setattr(responder, "REPLY_TABLE", tuple(
        (r[0], r[1], responder.commit_friday) if r[0] == "thanks" else r for r in responder.REPLY_TABLE)),
    "no per-sender budget": lambda: setattr(responder, "commit_thanks", (lambda f: lambda st, s, d: (
        f(st, s, d), st.get("thanks_per_sender", {}).clear()))(responder.commit_thanks)),
    "no daily cap": lambda: setattr(responder, "_int_cfg", (
        lambda f: lambda c, k, d: 10 ** 6 if k == "THANKS_MAX_PER_DAY" else f(c, k, d))(responder._int_cfg)),
    "unreadable status is quiet": lambda: setattr(responder, "channel_busy", (
        lambda f: lambda cfg, ts=None: (lambda r: (False, r[1], "quiet") if r[2] == "status_unreadable"
                                        else r)(f(cfg, ts=ts)))(responder.channel_busy)),
    "fragile commit": lambda: setattr(responder, "commit_thanks", _fragile_commit),
    "cap never reached": lambda: setattr(responder, "commit_thanks", (lambda f: lambda st, s, d: (
        f(st, s, d), st.__setitem__("thanks_day", {d: 1})))(responder.commit_thanks)),
    "per-sender only blocks a repeat": lambda: setattr(responder, "commit_thanks", (lambda f: lambda st, s, d: (
        f(st, s, d), st.__setitem__("thanks_per_sender", {s: d})))(responder.commit_thanks)),
    "commit_reply passes the wrong thing": lambda: setattr(responder, "commit_reply",
                                                           lambda c, st, rec, m: c(m)),
    "commit_reply does nothing": lambda: setattr(responder, "commit_reply", lambda c, st, rec, m: None),
    "stale status is quiet": lambda: setattr(responder, "channel_busy", (
        lambda f: lambda cfg, ts=None: (lambda r: (False, r[1], "quiet") if r[2] == "status_stale"
                                        else r)(f(cfg, ts=ts)))(responder.channel_busy)),
    "side clause + whats the weather": _re("_OTHER_RE", lambda p: p + "|(?:whats the weather)"),
    "thanks a bunch": _re("_THANKS_RE", lambda p: p + "|(?:thanks a bunch)"),
    "emoji + 😂": lambda: setattr(thx, "_EMOJI_OK", thx._EMOJI_OK | {"😂"}),
}


if __name__ == "__main__":
    fails = run()
    for f in fails:
        print("  FAIL " + f)
    if "--self-test" in sys.argv:
        print("self-test -- each mutation must be CAUGHT:")
        keep = {n: getattr(thx, n) for n in ("match", "_OTHER_RE", "_THANKS_RE",
                                              "_MAX_WORDS", "reply_text", "_EMOJI_OK")}
        keep_r = {n: getattr(responder, n) for n in ("commit_thanks", "_int_cfg", "channel_busy",
                                                      "REPLY_TABLE", "commit_reply")}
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

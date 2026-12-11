#!/usr/bin/env python3
"""THANKS -- a thank-you said to Cal gets one back (Dean, 2026-12-10).

On 2026-12-10 a regular broadcast "Cal, I'm really grateful for you! You're really putting in
work." and Cal had nothing to say; Dean sent the answer by hand and asked for this. Nothing here
is written by a model: the reply is a fixed line, chosen by rotation.

WHO IT IS FOR. Only a thank-you AIMED AT CAL, and the aim is read two ways:
  * the message names Cal ("thanks Cal", "Cal, I'm grateful for you"), or
  * the firmware says it is a reply to one of Cal's own packets (reply_to in Cal's sent ids).
A broadcast "thank you!" with neither is somebody else's exchange -- the measured case is
"Thank you! Martin City!", a thanks to another station's "Hear you in Olathe" -- and is not
Cal's to answer. The reply_to half is decided by the caller (responder.plan_thanks), which owns
the sent log; this module is pure text.

WHAT IT IS NOT. A thanks with a sting gets silence, because "you're welcome" is the wrong answer
to "thanks Cal but the forecast was wrong". So a question mark, or any word in _SPOILERS, refuses.
Refusing a real thank-you costs nothing (silence); answering a complaint with a cheerful line is
the defect. Long messages refuse too: past _MAX_WORDS it is a conversation, not a thank-you.

THE TWO REPLIES. A thanks in reply to something Cal SAID ("Awesome thank you!" after a signal
report) is thanks for help, and gets a you're-welcome. A thanks that names Cal out of the blue is
appreciation, and gets appreciation back. Both are about THEM: no line describes Cal. Every line
is five to seven words, with or without the sender's short name, and carries no digits.
"""
import re

_MAX_WORDS = 25

# Gratitude vocabulary, matched as whole words after normalising. "ty" is deliberately absent:
# two letters is too short to be sure of on a public channel.
_THANKS_WORDS = frozenset(("thanks", "thank", "thankyou", "thx", "thnx", "thanx", "tysm", "tyvm",
                           "grateful", "appreciate", "appreciated", "appreciating", "kudos"))

# A thanks that carries any of these is not a plain thank-you.
_SPOILERS = frozenset(("but", "though", "however", "except", "no", "not", "nothing", "never",
                       "dont", "don't", "didnt", "didn't", "doesnt", "doesn't", "cant", "can't",
                       "wont", "won't", "isnt", "isn't", "stop", "quit", "shut", "wrong", "broken",
                       "spam", "spamming", "annoying", "sarcasm", "sarcastic", "/s"))

# Lines. {n} is the sender's short name; the _anon twins are used when there is no clean name.
WELCOME = ("You're welcome, {n}! Happy to help.",
           "Anytime, {n}! Glad it helped.",
           "My pleasure, {n}. Glad it helped.")
WELCOME_ANON = ("You're welcome! Happy to help anytime.",
                "Anytime! Glad it helped you out.",
                "My pleasure! Glad it helped you.")
APPRECIATE = ("Thanks {n}, glad you're on here!",
              "Appreciate you, {n}! Glad you're here.",
              "That means a lot, {n}. Thanks!")
APPRECIATE_ANON = ("Thank you! Glad you're on here.",
                   "Appreciate you! That means a lot.",
                   "That means a lot. Thank you!")

MAX_CHARS = 200


def _norm(text):
    t = (text or "").lower().replace("’", "'").replace("？", "?")
    t = re.sub(r"[^\w\s'?/]", " ", t)          # drop emoji and punctuation except ' ? /
    return re.sub(r"\s+", " ", t).strip()


def names_cal(text):
    """True if the message names Cal as a word ("Cal", "Cal HT", "@Cal"), not inside another
    word ("California", "calibrate")."""
    return "cal" in _norm(text).replace("?", " ").split()


def match(text, reply_to_cal=False):
    """"welcome" (thanks for something Cal said), "appreciate" (thanks that names Cal), or None.

    `reply_to_cal` is the caller's reading of the firmware's reply_to against Cal's sent ids.
    A reply to Cal is answered as thanks-for-help even when it also names Cal."""
    t = _norm(text)
    if not t or "?" in t:
        return None
    words = t.split()
    if len(words) > _MAX_WORDS:
        return None
    if not any(w in _THANKS_WORDS for w in words):
        return None
    if any(w in _SPOILERS for w in words):
        return None
    if reply_to_cal:
        return "welcome"
    if "cal" in words:
        return "appreciate"
    return None


def reply_text(kind, name=None, turn=0):
    """The line for this kind, rotating on `turn`; None for an unknown kind. `name` must already
    be a clean short name (sigreport.clean_name) or None."""
    if kind == "welcome":
        lines = WELCOME if name else WELCOME_ANON
    elif kind == "appreciate":
        lines = APPRECIATE if name else APPRECIATE_ANON
    else:
        return None
    if not isinstance(turn, int) or isinstance(turn, bool) or turn < 0:
        turn = 0
    s = lines[turn % len(lines)]
    s = s.format(n=name) if name else s
    return s if len(s.encode("utf-8")) <= MAX_CHARS else None

#!/usr/bin/env python3
"""THANKS -- a thank-you said to Cal gets one back (Dean, 2026-12-10).

On 2026-12-10 a regular broadcast "Cal, I'm really grateful for you! You're really putting in
work." and Cal had nothing to say; Dean sent the answer by hand and asked for this. Nothing here
is written by a model: the reply is a fixed line, chosen by rotation.

WHO IT IS FOR. Only a thank-you AIMED AT CAL, and the aim is read two ways:
  * the message names Cal ("thanks Cal", "Cal, I'm grateful for you"), or
  * the firmware says it is a reply to one of Cal's own packets (reply_to in Cal's sent ids).
The reply_to half is decided by the caller (responder.plan_thanks), which owns the sent log.

CLOSED WORLD, NOT A BLOCKLIST. The first version refused on a list of "spoiler" words (but, not,
wrong...). Adversarial review (2026-12-10) broke it in minutes: "yeah thanks a lot Cal", "thanks
cal, worst bot ever", "thanks for ruining the channel Cal", "Thanks Cal 🙄", "Thanks Cal. Weather
tomorrow" and "Thanks to Cal Smith for the coffee" all got a cheerful line, because sarcasm,
complaints, requests and other people are an OPEN class. A wrong cheerful broadcast is the
defect; silence on a real thank-you costs nothing. So:
  * every WORD must be in _OK (thanks words, Cal, warm filler) -- anything else is silence;
  * every CHARACTER must be a letter, digit, space, plain punctuation, or one of a few friendly
    emoji (_EMOJI_OK). That one rule also refuses every question mark in every script (¿ ؟ ﹖ ‽ ⁇).
Widening _OK or _EMOJI_OK is a decision with a reason, not a refactor.

THE TWO REPLIES. A thanks in reply to something Cal SAID gets a you're-welcome; a thanks that
names Cal out of the blue gets appreciation back. Both are about THEM: no line describes Cal.
Every line is five to seven words and carries no digits, with or without a name.
"""
import re
import unicodedata

_MAX_WORDS = 25

_THANKS_WORDS = frozenset(("thanks", "thank", "thankyou", "thx", "thnx", "thanx", "tysm", "tyvm",
                           "grateful", "appreciate", "appreciated", "kudos"))

# The whole vocabulary a plain thank-you to Cal may use. Built from the real ones (THET
# 2026-12-10, MTDN 2026-08-22) plus ordinary warm filler. "lot" is left out on purpose:
# "thanks a lot" is the stock sarcastic thank-you.
_OK = _THANKS_WORDS | frozenset((
    "cal", "ht", "you", "u", "ya", "so", "very", "much", "really", "again", "for", "all", "the",
    "your", "you're", "youre", "i", "i'm", "im", "am", "we", "are", "it", "its", "it's",
    "help", "helped", "helping", "work", "hard", "putting", "in", "being", "here", "on", "mesh",
    "awesome", "great", "good", "nice", "cool", "job", "keep", "up", "just", "wanted", "to",
    "say", "hey", "hi", "oh", "wow", "buddy", "friend", "man", "sir", "everything",
    "report", "signal", "reply", "answer", "check", "copy", "that", "glad", "truly", "big",
    "many", "a", "of", "and", "always", "do", "you've", "been"))

# Characters: anything that is not a letter/digit/space must be plain punctuation or one of these.
_PUNCT_OK = set(".,!'’-:;()")
_EMOJI_OK = set("🙏👍🙂😊😀😃😄🎉💯🤙👏❤♥💙💚💛🧡💜🫡") | {"️", "‍"}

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


def _chars_ok(text):
    for c in text:
        if c.isspace() or c in _PUNCT_OK or c in _EMOJI_OK:
            continue
        cat = unicodedata.category(c)
        if cat in ("Ll", "Lu", "Lt") and c.isascii():
            continue
        if cat == "Nd" and c.isascii():
            continue
        if cat == "Sk" and 0x1F3FB <= ord(c) <= 0x1F3FF:   # emoji skin-tone modifiers
            continue
        return False
    return True


def _words(text):
    t = text.lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9' ]", " ", t)
    return [w.strip("'") for w in t.split() if w.strip("'")]


def names_cal(text):
    """True if the message names Cal as a word ("Cal", "Cal HT"), not inside another word."""
    return isinstance(text, str) and "cal" in _words(text)


def match(text, reply_to_cal=False):
    """"welcome" (thanks for something Cal said), "appreciate" (thanks that names Cal), or None.
    `reply_to_cal` is the caller's reading of the firmware's reply_to against Cal's sent ids."""
    if not isinstance(text, str) or not text.strip() or not _chars_ok(text):
        return None
    words = _words(text)
    if not words or len(words) > _MAX_WORDS:
        return None
    if not any(w in _THANKS_WORDS for w in words):
        return None
    if any(w not in _OK for w in words):
        return None
    if reply_to_cal is True:
        return "welcome"
    if "cal" in words:
        return "appreciate"
    return None


def safe_name(name):
    """A short name fit to say on air in this reply: 2-4 ASCII letters, else None. Stricter than
    sigreport.clean_name (which allows digits and punctuation for relay ids), because these lines
    promise no digits and "Thanks -, glad you're on here!" is not a sentence."""
    if not isinstance(name, str):
        return None
    n = name.strip()
    return n if re.fullmatch(r"[A-Za-z]{2,4}", n) else None


def reply_text(kind, name=None, turn=0):
    """The line for this kind, rotating on `turn`; None for an unknown kind."""
    name = safe_name(name)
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

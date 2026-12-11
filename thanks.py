#!/usr/bin/env python3
"""THANKS -- a thank-you said to Cal gets one back (Dean, 2026-12-10).

On 2026-12-10 a regular broadcast "Cal, I'm really grateful for you! You're really putting in
work." and Cal had nothing to say; Dean sent the answer by hand and asked for this. Nothing here
is written by a model and NOTHING FROM THE SENDER GOES ON AIR: the reply is a fixed line, chosen
by rotation, with no name in it.

WHO IT IS FOR. Only a thank-you AIMED AT CAL, read two ways:
  * the message names Cal ("thanks Cal", "Cal, I'm grateful for you"), or
  * the firmware says it is a reply to one of Cal's own packets (reply_to in Cal's sent ids).
The reply_to half is decided by the caller (responder.plan_thanks), which owns the sent log.

WHY IT IS THIS NARROW. Two adversarial reviews (2026-12-10) broke two earlier versions:
  1. A blocklist of spoiler words. Sarcasm, complaints, requests and other people are an OPEN
     class; "thanks cal, worst bot ever" and "Thanks Cal 🙄" got a cheerful line.
  2. An allowlist that was too generous. Its own words combined into commands ("thanks Cal, do
     your job"), questions without a "?" ("Thanks Cal, are you up"), requests that should have
     been a signal report ("thanks cal, signal check"), and other people's sign-offs ("Thanks
     all! -Cal"); ":(" and 👏👏👏 passed as punctuation and emoji; and the sender's short name,
     which is attacker-chosen, put "Thanks FUCK, glad you're on here!" on air.
So: every WORD must be in _OK, which holds thanks words, Cal, and warm filler that cannot form a
request, a command or a question. "help" counts only as a thing being thanked for ("the help",
"your help", "for help"). Every non-letter CHARACTER must be in _PUNCT_OK or _EMOJI_OK. And the
sender's name is never said. Widening any of these is a decision with a reason, and
eval_thanks.py holds one refusal per word so that a widening has to survive it.

THE TWO REPLIES. A thanks in reply to something Cal SAID gets a you're-welcome; a thanks that
names Cal out of the blue gets appreciation back. Both are about THEM: no line describes Cal.
Every line is five to seven words and carries no digits.
"""
import re
import unicodedata

_MAX_WORDS = 25

_THANKS_WORDS = frozenset(("thanks", "thank", "thankyou", "thx", "thnx", "thanx", "tysm", "tyvm",
                           "grateful", "appreciate", "appreciated", "kudos"))

# The whole vocabulary. No verb that asks or orders (do, are, check, say, answer, copy, keep...),
# no "all"/"everyone" (a thanks to the room), no "lot" (the stock sarcastic thank-you), no "hard",
# "job", "just" or "up" (they built "do your job" and "you up").
_OK = _THANKS_WORDS | frozenset((
    "cal", "ht", "you", "so", "very", "much", "really", "again", "for", "the", "your", "you're",
    "youre", "i", "i'm", "im", "help", "helped", "work", "putting", "in", "being", "here", "on",
    "mesh", "that", "awesome", "great", "good", "nice", "hey", "hi", "oh", "wow", "buddy", "friend",
    "man", "everything", "truly", "big", "many", "a", "of", "and", "always", "been", "glad"))

_HELP_AFTER = frozenset(("the", "your", "for"))

_PUNCT_OK = set(".,!'’-")
_EMOJI_OK = set("🙏👍🙂😊😀😃😄🎉💯🤙❤♥💙💚💛🧡💜") | {"️"}

WELCOME = ("You're welcome! Happy to help anytime.",
           "Anytime! Glad it helped you out.",
           "My pleasure! Glad it helped you.")
APPRECIATE = ("Thank you! Glad you're on here.",
              "Appreciate you! That means a lot.",
              "That means a lot. Thank you!")

MAX_CHARS = 200


def _chars_ok(text):
    for c in text:
        if c in " \t\n" or c in _PUNCT_OK or c in _EMOJI_OK:
            continue
        if c.isascii() and (c.isalpha() or c.isdigit()):
            continue
        if unicodedata.category(c) == "Sk" and 0x1F3FB <= ord(c) <= 0x1F3FF:   # skin tones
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
    if any(w == "help" and (i == 0 or words[i - 1] not in _HELP_AFTER) for i, w in enumerate(words)):
        return None
    if reply_to_cal is True:
        return "welcome"
    if "cal" in words:
        return "appreciate"
    return None


def reply_text(kind, turn=0):
    """The line for this kind, rotating on `turn`; None for an unknown kind."""
    lines = {"welcome": WELCOME, "appreciate": APPRECIATE}.get(kind)
    if lines is None:
        return None
    if not isinstance(turn, int) or isinstance(turn, bool) or turn < 0:
        turn = 0
    s = lines[turn % len(lines)]
    return s if len(s.encode("utf-8")) <= MAX_CHARS else None

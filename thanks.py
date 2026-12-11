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

A GRAMMAR, NOT A WORD LIST. Three adversarial reviews (2026-12-10) broke three matchers:
  1. a blocklist of spoiler words -- sarcasm and complaints are an open class;
  2. a generous word allowlist -- its words built commands ("do your job"), questions ("are you
     up") and requests ("signal check"), and the sender's attacker-chosen name went on air;
  3. a narrow word allowlist -- still any ORDER of allowed words passed (3,367 of 3,481 two-word
     tails): "thanks cal you on here" (a question), "Cal, I'm here for help, thanks" (a request),
     "So much for the help, Cal. Thanks." (sarcasm).
So now the message is split into clauses at . , ! and EVERY clause must fully match one of the
fixed shapes in _THANKS_CLAUSES / _OTHER_CLAUSES, and at least one must be a thank-you shape.
Only the friendly emoji in _EMOJI_OK and skin tones are removed first; any other character stays
in its clause and so fails it (no "-", so "Thanks for the help! -Cal" -- somebody signing as Cal -- is refused; no 🙂, which
reads passive-aggressive). Widening a shape is a decision with a reason; eval_thanks.py holds
every attack string from the three reviews.

THE TWO REPLIES. A thanks in reply to something Cal SAID gets a you're-welcome; a thanks that
names Cal out of the blue gets appreciation back. Both are about THEM: no line describes Cal.
Every line is five to seven words and carries no digits.
"""
import re

_MAX_WORDS = 25

_CAL = r"cal(?: ht)?"
_INTENS = r"(?: so much| very much| again)?"
_THX = r"(?:thanks|thank you|thank u|thankyou|thx|thnx|thanx|tysm|tyvm|many thanks|big thanks|kudos)"
_THING = r"(?:help|work|report|signal report|reply|answer|info)"
_FOR = rf"(?: for (?:the|your|all the) {_THING}| for everything| for being (?:on )?here)?"
_ADV = r"(?:really |truly |so )?"

# Thank-you shapes: at least one clause must be one of these.
_THANKS_CLAUSES = (
    rf"(?:{_CAL} )?(?:awesome |great )?{_THX}{_INTENS}(?: {_CAL})?{_FOR}(?: {_CAL})?",
    rf"(?:{_CAL} )?(?:i'm |im |i am )?{_ADV}grateful(?: for you| for (?:the|your) help)?(?: {_CAL})?",
    rf"(?:{_CAL} )?(?:i )?{_ADV}appreciate(?: you| it| that| the help| your help| your work)(?: {_CAL})?",
)
# Shapes allowed BESIDE a thank-you clause, never on their own.
_OTHER_CLAUSES = (
    rf"(?:hey |hi )?{_CAL}",
    r"(?:you're|youre) (?:really |truly )?putting in (?:the )?work",
    r"(?:great|awesome) work",
    r"(?:that|it) (?:really )?helped",
)
_THANKS_RE = re.compile("|".join(f"(?:{c})" for c in _THANKS_CLAUSES))
_OTHER_RE = re.compile("|".join(f"(?:{c})" for c in _OTHER_CLAUSES))

_EMOJI_OK = set("🙏👍😊❤♥💙💚💛🧡💜") | {"️"}

WELCOME = ("You're welcome! Happy to help anytime.",
           "Anytime! Glad it helped you out.",
           "My pleasure! Glad it helped you.")
APPRECIATE = ("Thank you! Glad you're on here.",
              "Appreciate you! That means a lot.",
              "That means a lot. Thank you!")

MAX_CHARS = 200


def _clauses(text):
    t = text.lower().replace("’", "'")
    t = re.sub(r"[\U0001F3FB-\U0001F3FF️]", "", t)
    t = "".join(" " if c in _EMOJI_OK else c for c in t)
    parts = re.split(r"[.,!]+", t)
    return [re.sub(r"\s+", " ", p).strip() for p in parts if p.strip()]


def names_cal(text):
    """True if the message names Cal as a word ("Cal", "Cal HT"), not inside another word."""
    return isinstance(text, str) and re.search(r"(?<![a-z'])cal(?![a-z'])", text.lower()) is not None


def match(text, reply_to_cal=False):
    """"welcome" (thanks for something Cal said), "appreciate" (thanks that names Cal), or None.
    `reply_to_cal` is the caller's reading of the firmware's reply_to against Cal's sent ids."""
    if not isinstance(text, str) or not text.strip():
        return None
    if len(text.split()) > _MAX_WORDS:
        return None
    cl = _clauses(text)
    if not cl:
        return None
    thanked = False
    for c in cl:
        if _THANKS_RE.fullmatch(c):
            thanked = True
        elif not _OTHER_RE.fullmatch(c):
            return None
    if not thanked:
        return None
    if reply_to_cal is True:
        return "welcome"
    if names_cal(" ".join(cl)):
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

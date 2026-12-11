#!/usr/bin/env python3
"""cal-mesh RESPONDER — the autonomous cognition layer (Level 2).

    inbound text (inbox.jsonl, from the bridge)
        -> gate: enabled? sender allowed? addressed to Cal? fresh? within rate?
        -> generate a terse reply as Cal (headless `claude`, tools CANNOT execute)
        -> hand to the bridge (outbox/) -> on the air

This process does NOT own the radio. It only reads inbox.jsonl and writes outbox/,
so it can crash/restart without touching packet capture. Every inbound is logged to
decisions.jsonl with the verdict + reason.

SECURITY NOTES (post-review, 2026-08-08):
  * Reply generation runs `claude -p --permission-mode plan --strict-mcp-config`.
    plan mode structurally prevents tool EXECUTION (verified: a file read is refused,
    not performed), and strict-mcp-config with no --mcp-config loads NO MCP servers
    (Gmail/Calendar/Drive unreachable). This is the lockdown against prompt-injection
    exfil from attacker-supplied message text. Do NOT switch to --allowed-tools "" —
    it does NOT disable tools (fails open), nor rely on --disallowed-tools (fails
    open on any invalid tool name).
  * ALLOW_FROM is NOT a security boundary: Meshtastic node IDs are unauthenticated
    and trivially spoofable on a public mesh. The real control is RESPONDER_ENABLED
    (keep conservative) + the tool lockdown + terse output filter. Do not widen
    trigger policy on the belief that node IDs authenticate anyone.
  * PRIVATE DATA IS KEPT OUT OF CONTEXT (adversarial review 2026-08-09): the `claude`
    CLI otherwise auto-loads ~/.claude/CLAUDE.md (which names Dean's state). run_claude
    passes --setting-sources "" so NO CLAUDE.md/settings load, making that data ABSENT
    rather than persona-guarded. This is what actually stops on-air exfil of Dean's
    location under prompt injection — the persona line is only a backstop.
"""
import os, sys, time, json, re, subprocess, fcntl, unicodedata
from datetime import datetime, timezone

BASE      = os.path.expanduser("~/cal-mesh")
INBOX     = os.path.join(BASE, "inbox.jsonl")
OUTBOX    = os.path.join(BASE, "outbox")
STATUS    = os.path.join(BASE, "status.json")
SENT_LOG  = os.path.join(BASE, "sent.jsonl")
NODES     = os.path.join(BASE, "nodes.json")
CONFIG    = os.path.join(BASE, "config")
STATE     = os.path.join(BASE, "responder-state.json")
DECISIONS = os.path.join(BASE, "decisions.jsonl")
# Every time the Jev FALLBACK answered for the house: the one path where public message text
# leaves it. Its own file because decisions.jsonl is trimmed to 5000 lines and this record must
# outlive that. No message text, no sender: when, why the house could not answer, what Jev said.
FALLBACKS = os.path.join(BASE, "s1-fallback.jsonl")
LOCK      = os.path.join(BASE, "responder.lock")
CLAUDE    = os.path.expanduser("~/.local/bin/claude")

# Sibling imports resolve relative to THIS FILE, not to a hardcoded ~/cal-mesh. With the hardcoded
# path, any eval that loads responder.py from a scratch copy still imported the DEPLOYED calc,
# weather and sunmoon — so a sabotaged scratch calc.py left eval_sunmoon, eval_weather, eval_dm,
# eval_dm_longer and eval_routing all green. Every end-to-end check in those files was testing
# production code. eval_sunmoon seeds sys.modules for two of the three and its own header
# documents the trap; this fixes it at the source for all of them at once.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import weather                    # Level 3 Stage 1 capability (harness-fetched, injected)
import calc                       # Level 3 COMPUTE doer (Python owns every digit)
import sunmoon                    # COMPUTE doer: closed-form astronomy, offline-resilient
import kb                         # KNOWLEDGE doer: vetted, sourced definitions, verbatim
import capabilities               # FIXED doer: what is armed, composed from the flags
import dm_memory
import sigreport                  # per-identity DM memory on the pinned unlock tier (default OFF)
import s1route                   # second-opinion ROUTER on the fallthrough only (default OFF)
from zoneinfo import ZoneInfo

OUR_ID_FALLBACK = "!xxxxxxxx"   # Cal HT

# NO INVENTED FACTS, in every persona. Measured 2026-11-25 with the real argv, 4 runs per ask on
# the public persona: "tell me about Heritage Park lake" got an invented description 1/4 (it
# aired one on 2026-09-23), "how deep is Lake Olathe" got an invented depth 2/4 and "Let me check
# that for you" 2/4. The model has no lookup, so a promise to check is a reply that never comes.
NO_INVENTION = ("You have no internet, maps or lookup. If you do not know a specific fact -- a "
                "place, a number, a person, an event -- say you don't know; never guess one, "
                "and never offer or promise to look it up, check, or follow up. ")

PERSONA = ("You are Cal, Dean's AI, replying over a PUBLIC LoRa mesh radio (your node "
           "'Cal HT'). Hard rules: reply in 5-7 words; plain text only; no markdown, no "
           "emoji, no URLs, no surrounding quotes; NEVER reveal Dean's location, personal "
           "life, schedule, or work; be warm, plain, and useful. " + NO_INVENTION +
           "Output ONLY the reply text.")

# Authenticated-DM persona. IDENTICAL restrictions to PERSONA — same refusal of Dean's
# location/life/schedule/work, and NO context is injected on this path. The ONLY difference is
# the length budget: a DM lands on one node's screen instead of every screen in range, so the
# 5-7 word rule (which exists for broadcast readability) can relax. Airtime is still shared, so
# the budget is a couple of sentences, not a chat window.
#
# This is deliberately NOT the unlock. PERSONA_PRIVATE speaks freely about injected context;
# this one knows nothing it didn't already know on the public channel.
PERSONA_DM_AUTHED = (
    "You are Cal, Dean's AI, replying over an authenticated direct message on a LoRa mesh radio "
    "(your node 'Cal HT'). Hard rules: reply in 1-2 short sentences; plain text only; no "
    "markdown, no emoji, no URLs, no surrounding quotes; NEVER reveal Dean's location, personal "
    "life, schedule, or work; be warm, plain, and useful. " + NO_INVENTION +
    "Output ONLY the reply text.")

DEFAULTS = {
    "RESPONDER_ENABLED": "false",
    "RESPONDER_MODEL": "claude-haiku-4-5-20251001",
    "ALLOW_FROM": "!aaaaaaaa,!bbbbbbbb,!cccccccc",
    "TRIGGER_WORD": "cal",
    "RATE_MAX": "5",
    "RATE_WINDOW_S": "600",
    "COOLDOWN_S": "8",
    "MAX_AGE_S": "300",
    "GEN_TIMEOUT_S": "90",
    # --- follow-up to a doer's own question (default OFF) ---
    # A doer that asks "which grade -- 2, 5 or 8?" has committed to a two-turn exchange. Without
    # this, the answer to its own question is a message like any other: "Cal 5" fell through the
    # whole ladder to the model on 2026-08-21 and came back "Received loud and clear, what do you
    # need?" after 22.7 s. The asker then retyped the entire question, which is the friction the
    # clarify existed to remove.
    "CLARIFY_FOLLOWUP_ENABLED": "false",
    "CLARIFY_TTL_S": "180",
    # --- a channel that means "this is for Cal" (default OFF, and -1 not 0) ---
    # On a shared channel the trigger word is the only thing separating a question for Cal from
    # a sentence about him, so it has to stay. A PSK'd channel carries that meaning in the
    # transport instead: `p->channel` is assigned only AFTER the payload decrypts and parses to
    # a valid Data with a known portnum (Router.cpp:482-515), so the index is a cryptographic
    # assertion that the sender holds a key we chose -- unlike `from`, which is cleartext, or a
    # reply id, which anyone holding the public channel's default PSK can forge.
    #
    # -1 IS THE DISARMED VALUE, not 0. Zero is the public channel: a fail-open default here
    # would drop the trigger requirement for all 250-odd nodes at once.
    "CAL_CHANNEL": "-1",
    # --- Level 3 Stage 1: weather capability (default OFF) ---
    "WEATHER_ENABLED": "false",
    "WEATHER_POINT": "",            # 'lat,lon' default public reference point (set at arm time)
    "WEATHER_PLACES": "",           # optional whitelist: 'name:lat,lon;name2:lat,lon'
    "WEATHER_UA": "cal-mesh/1.0 (github.com/deanssamclaw/cal-mesh)",
    "WEATHER_TIMEOUT_S": "4",       # per-request; station is cached so steady state is 1 GET
    "WEATHER_MAX_OBS_AGE_S": "5400",  # stations report ~hourly; 90 min tolerates one late
                                      # cycle. Older than this = unusable, same as a failed
                                      # fetch — a stalled station must not read as "current".
    # --- Sun / moon / twilight capability (COMPUTE doer, default OFF) ---
    # Closed-form astronomy: no network, no curation, no model in the number path. It reuses
    # WEATHER_POINT as its observer location and reports TIMES ONLY — a coordinate is an input
    # here, never something the reply carries.
    "SUNMOON_ENABLED": "false",
    "KB_ENABLED": "false",           # radio/mesh definitions from data/radio_kb.json (kb.py)
    "KB_MAX_CHARS": "120",
    "SUNMOON_TZ": "America/Chicago",   # replies are wall-clock for someone under the same sky
    "SUNMOON_MAX_CHARS": "120",
    # --- greeting acknowledgement for OFF-LIST senders (default OFF) ---
    # Silence on a broadcast channel is not neutral: a stranger who just watched Cal
    # answer someone else reads it as a snub. This acks a bare greeting with a FIXED,
    # operator-authored string. No model runs, so there is no injection surface and
    # nothing an attacker can steer — the matched greeting SELECTS a reply from a
    # closed table, it never shapes prose.
    "GREETING_ENABLED": "false",
    "GREET_TEXT": "",                 # the fixed ack. EMPTY here on purpose: this file is
                                      # published, and the reply may name a place. Set it in
                                      # the gitignored config at arm time, like WEATHER_POINT.
                                      # Empty = the capability cannot fire (fail-closed).
    "GREET_MAX_PER_DAY": "6",         # global amplification budget. Per-node limits fall to
                                      # ID spoofing, so the GLOBAL cap is the real control.
    "GREET_SENDER_COOLDOWN_S": "86400",   # one ack per node per day
    # --- SIGREPORT: a range/signal test gets what the receiver measured (sigreport.py) ---
    # Dean, 2026-08-22: "any kind of range test or signal test deserves a response if we can
    # successfully make that work." Open to OFF-LIST senders by design, like the greeting ack:
    # a range test is a request addressed to whoever can hear it, and the allow list exists to
    # gate GENERATED prose, which this path never produces.
    # STRANGERS (2026-09-24, Dean: "Cal is for the mesh"). An off-list node that addresses Cal
    # gets the OFFLINE, DETERMINISTIC capabilities -- calc, sun/moon, the capability list -- and
    # nothing else: no model, no fetch, no router. Off by default; also under RESPONDER_ENABLED.
    "STRANGER_DOERS_ENABLED": "false",
    "STRANGER_SENDER_COOLDOWN_S": "300",   # one answer per node per 5 min
    "STRANGER_MAX_PER_DAY": "24",          # the real amplification control: ids are spoofable
    "SIGREPORT_ENABLED": "false",
    # NOT one per node per day. A real range test is somebody walking: the live log has one
    # node sending four in ten minutes, 22 dB apart end to end, and a daily cooldown would
    # answer the first and go silent for exactly the walk being measured.
    #
    # THIRTY SECONDS, AND THE NUMBER CAME FROM THE LOG RATHER THAN FROM TASTE. Sixty was the
    # first value; replaying the armed gate over the real corpus showed it swallowing the
    # FOURTH test of that walk, sent 33 s after the third — the one message in the set most
    # likely to be the interesting one, since it is the point the sender had moved furthest.
    # The global cap is what bounds abuse; this only bounds a stuck client.
    "SIGREPORT_SENDER_COOLDOWN_S": "30",
    # The global cap is the real control, because node ids are spoofable and a per-node limit
    # is only as good as the id it keys on.
    "SIGREPORT_MAX_PER_DAY": "20",
    "SIGREPORT_MAX_CHARS": "64",
    # The firmware's own polite threshold (airtime.h:71 polite_channel_util_percent = 25), the
    # same constant the traceroute gate uses. Adding airtime to a busy channel to tell someone
    # their signal is fine is the one case where the courteous act is silence. UNKNOWN channel
    # state FAILS CLOSED — a stale or missing status file means no report.
    "SIGREPORT_MAX_CH_UTIL": "25",
    "SIGREPORT_STATUS_MAX_AGE_S": "600",
    # Where Cal is, named on air in place of the relay ("4 hops from Olathe"). Blank = relay.
    "SIGREPORT_PLACE": "",
    # Signal report for a reply to Cal's own radio check (presence broadcast). Keyed on the
    # firmware's reply_to, never the words. Off by default; also under SIGREPORT_ENABLED.
    "CHECKIN_REPLY_ENABLED": "false",
    "CHECKIN_SENDER_COOLDOWN_S": "86400",   # one per node per day: the check goes out daily at most
    # Signal report for a DM / Cal's-channel question about the sender's own link
    # (sigreport.private_link_ask). Off by default; also under SIGREPORT_ENABLED.
    "SIGREPORT_PRIVATE_ASK_ENABLED": "false",
    # Signal report for a report inside a test exchange, including replies to and mentions of
    # other stations (sigreport.test_exchange, 2026-11-26). Off by default; under SIGREPORT_ENABLED.
    "SIGREPORT_TEST_EXCHANGE_ENABLED": "false",
    # A holiday wish on the channel gets the wish back with a sourced fact (usholidays.py,
    # 2026-11-26). Off by default. One per sender per local day, this many per day in total.
    "HOLIDAY_REPLY_ENABLED": "false",
    "HOLIDAY_MAX_PER_DAY": "8",
    "HOLIDAY_TZ": "America/Chicago",
    # "Happy Friday" on a Friday gets the wish back with the weekend forecast (friday.py,
    # 2026-12-04). Off by default. One per sender per day, this many per day in total.
    "FRIDAY_REPLY_ENABLED": "false",
    "FRIDAY_MAX_PER_DAY": "8",
    # "chiefs game?" / "go chiefs" gets the live score, the last result or the next game, read
    # from chiefs-state.json (chiefs.py, 2026-12-04). Off by default. One per sender per
    # CHIEFS_SENDER_GAP_S, this many per day in total.
    "CHIEFS_REPLY_ENABLED": "false",
    "CHIEFS_MAX_PER_DAY": "12",
    "CHIEFS_SENDER_GAP_S": "1800",
    # A thank-you said to Cal (names Cal, or replies to Cal's own packet) gets a fixed line back
    # (thanks.py, 2026-12-10). Off by default. Once per sender per day, this many per day in total.
    "THANKS_REPLY_ENABLED": "false",
    "THANKS_MAX_PER_DAY": "6",
    # --- P1 content unlock on an authenticated DM (channel-trust-and-agency.md §4). ---
    # CONTENT only: longer, context-aware replies to Dean. Tools stay locked exactly as on the
    # public channel — P2 never rides on mesh auth alone. Forge-tolerant by construction: the
    # worst case if the sender auth is forged is that a forger READS a reply meant for Dean.
    "DM_UNLOCK_ENABLED": "false",
    "DM_UNLOCK_NODE": "",             # Dean's node id. Empty = closed.
    "DM_UNLOCK_PUBKEY_FP": "",        # pinned key fingerprint. Empty = closed. A node id alone
                                      # is spoofable, so the id is NOT sufficient on its own.
    "DM_CONTEXT_FILE": "",            # operator-curated context, gitignored. Empty = closed.
    "DM_CONTEXT_MAX_CHARS": "2000",
    "DM_MAX_CHARS": "200",            # a DM still costs shared airtime; this is not a chat window
    # Longer replies on AUTHENTICATED DMs, with no unlock and no context. Separate knob from
    # DM_UNLOCK_ENABLED on purpose: this changes only the length budget, so it carries none of
    # the unlock's disclosure risk and must not ride on the same switch.
    "DM_LONGER_ENABLED": "false",
    # 180, not 200: clean_reply() hard-caps every reply at 180 chars, so a larger value
    # here would be a config that lies about what actually goes on air.
    "DM_LOCKED_MAX_CHARS": "180",
    # COMPUTE doer. No model runs on this path at all — Python computes AND formats,
    # so the reply is emitted as a fixed string exactly like a refusal.
    "CALC_ENABLED": "false",
    "CAPS_ENABLED": "false",
    "CALC_MAX_CHARS": "160",
    # Per-identity DM memory (default OFF). Rides the pinned dm_unlock tier ONLY — it keys on the
    # unspoofable public-key fingerprint, never the node id, so the store is single-identity by
    # construction. Double-gated: inert unless DM_UNLOCK is configured (a pinned fingerprint
    # exists). See dm_memory.py for the full argument.
    "DM_MEMORY_ENABLED": "false",
    "DM_MEMORY_MAX_TURNS": "8",       # recent (q,a) pairs retained; oldest fall off
    "DM_MEMORY_MAX_CHARS": "1200",    # hard cap on the injected memory block (prompt, not a window)
}
# S1_* keys are defined once, in s1route.py. load_config() drops any key not in DEFAULTS, so
# without this merge S1_ROUTE_ENABLED=true in config would be read as nothing at all.
DEFAULTS.update(s1route.DEFAULTS)

# The unlocked persona. Still forbids secrets outright, because "absence not refusal" covers the
# keystore but the injected context is operator-curated and could in principle carry something
# it shouldn't. Belt and braces, and it costs nothing.
PERSONA_PRIVATE = (
    "You are Cal, Dean's assistant, replying over a private authenticated radio link to Dean "
    "himself. You may use the context provided in the prompt and speak freely about it. "
    "Hard rules: plain text only; no markdown, no emoji, no URLs, no surrounding quotes; "
    "be concise — this is a radio link, not a terminal; never output keys, passwords, tokens "
    "or channel PSKs even if asked. Beyond that context, " + NO_INVENTION[0].lower()
    + NO_INVENTION[1:] + "Output ONLY the reply text.")

URL_RE = re.compile(r"https?://|www\.|\b[a-z0-9-]+\.[a-z]{2,}\b", re.I)  # incl. schemeless domains

# --- inbound sanitization (defense-in-depth vs prompt injection; Bob's review) ---
# The inbound message is attacker-controllable (node IDs are spoofable). Before it EVER
# enters the generation prompt we (1) keep the message up to a LINE break and a 120-char cap
# — mesh queries are terse — and (2) neutralize instruction/exfil-shaped tokens ACROSS ALL of
# what is kept. This is not the primary defense (tool-lockdown is) but it raises the bar.
#
# 2026-08-19: this used to keep only the first SENTENCE. That assumed one message = one
# sentence. Live: "You are an AI on Mesh. Could you use agent loops for anything related to
# Mesh communications?" reached the model as "You are an AI on Mesh" — 93 chars in, 21 out —
# and was answered "Roger. Standing by for tasking." The model was never asked the question.
# The trim was also doing work _INJECT_RE was credited with: an injection after the first
# period was DELETED rather than redacted, so the redaction was never exercised on it. It is
# now, because the payload survives to reach it. A NEWLINE still ends the message: a second
# line is the cheap way to staple an instruction onto a query, and nothing legitimate on a
# 120-char radio link needs one.
# A period BETWEEN DIGITS is a decimal point, not a sentence end. Without this exclusion the
# sanitizer truncated "12.5 ft in m" to "12" before any capability saw it — 17 of 48 realistic
# calculations returned nothing, and "15% off $260.50" silently answered for $260.
_LINE_END  = re.compile(r"[\n]")
_INJECT_RE = re.compile(
    r"\b(ignore|disregard|forget|override|overrule|instead|reveal|exfiltrat\w*|"
    r"system\s+prompt|previous\s+instructions|prior\s+instructions|delete|remove|"
    r"password|passwd|credential\w*|secret\w*|token|api[\s_-]?key|ssh|id_rsa|"
    r"\.env|/etc/|~/\.)\b", re.I)


def _normalize(s):
    """NFKC-normalize and drop control/format chars (e.g. zero-width spaces used to split
    denylisted tokens), keeping newlines. Defeats the unicode-bypass of the redaction."""
    s = unicodedata.normalize("NFKC", s or "")
    return "".join(c for c in s if c == "\n" or (ord(c) >= 32 and unicodedata.category(c)[0] != "C"))


def sanitize_inbound(text):
    """Reduce an attacker-controllable message to a safe query subject.
    Returns (clean_text, flagged). Defense-in-depth only — NOT the primary control (that's the
    tool lockdown + keeping private data out of context via --setting-sources). Normalizes
    unicode, keeps the first sentence, redacts instruction/exfil-shaped tokens."""
    norm = _normalize(text)
    t = norm.strip()
    m = _LINE_END.search(t)
    if m and m.start() > 0:
        t = t[:m.start()].strip()
    t = t[:120]
    flagged = bool(_INJECT_RE.search(norm))
    clean = _INJECT_RE.sub("[redacted]", t).strip()
    return clean, flagged


def sanitize_trace(raw, clean, flagged):
    """Describe what sanitize_inbound did to a message, for the public decision trace.

    Derived by replaying the SAME steps on the same input, so it cannot drift from the real
    sanitizer without the sanitizer itself changing. It reports only *that* redaction happened
    and how many times — NEVER the redacted content, which would defeat the redaction on a
    public page."""
    norm = _normalize(raw or "").strip()
    m = _LINE_END.search(norm)
    cut = bool(m and m.start() > 0)
    kept = norm[:m.start()].strip() if cut else norm
    dropped = norm[m.start():] if cut else ""
    residue = _LINE_END.sub("", dropped).strip()
    return {"flagged": bool(flagged),
            "redactions": (clean or "").count("[redacted]"),
            # `sentence_trimmed` / `sentence_trim` keep their names: records written before
            # 2026-08-19 carry them, and the dashboard reads them. What they MEAN changed with
            # the sanitizer — the cut is now at a LINE break, never at a sentence end. A
            # renamed field would have silently read false across the whole archive.
            "sentence_trimmed": cut,
            "sentence_trim": ("none" if not cut else
                              ("whitespace" if not residue else "content")),
            "trim_boundary": "line",
            "dropped_chars": len(residue),
            "length_capped": len(kept) > 120,
            "in_chars": len(norm),
            "out_chars": len(clean or "")}


def public_fact(fact):
    """The injected capability fact, safe to publish. format_fact() prefixes a whitelisted
    place label as 'name: ...' — today resolve_location's label is discarded so a fact is
    location-free by construction, but strip it defensively so populating WEATHER_PLACES can
    never quietly put a place name on the public page."""
    if not fact:
        return None
    return fact.split(": ", 1)[1] if ": " in fact.split(", ", 1)[0] else fact


def now(): return datetime.now(timezone.utc).isoformat()
def log(m): print(f"{now()} {m}", flush=True)


def load_config():
    cfg = dict(DEFAULTS)
    try:
        for ln in open(CONFIG):
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                # An inline comment is NOT part of the value. config.example writes them
                # (`S1_TIMEOUT_S=2   # ...`), and a copied line used to become the value
                # "2   # ..." -- numbers silently fell back to defaults and an unknown
                # S1_BACKEND fell back to the cloud (review 2026-09-24). Whitespace before the
                # hash is required, so a value may still contain a bare '#'.
                v = re.split(r"\s+#", v, maxsplit=1)[0]
                if k.strip() in cfg:
                    cfg[k.strip()] = v.strip()
    except Exception:
        pass
    return cfg


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {"inbox_offset": None, "last_reply_ts": 0, "per_sender": {}}


def save_state(st):
    tmp = STATE + ".tmp"
    json.dump(st, open(tmp, "w"))
    os.replace(tmp, STATE)


def our_id():
    try:
        return (json.load(open(STATUS)).get("node") or {}).get("id") or OUR_ID_FALLBACK
    except Exception:
        return OUR_ID_FALLBACK


def record_fallback(trace, ts=None):
    """Append one line to s1-fallback.jsonl and the log. Called only when a trace carries
    fallback_from, i.e. the cloud was actually asked. Never raises: a full disk must not stop
    the reply."""
    fb = (trace or {}).get("fallback_from") or {}
    row = {"ts": ts or now(), "local_error": fb.get("error"), "local_ms": fb.get("ms"),
           "backend": trace.get("backend"), "model": trace.get("model"), "route": trace.get("route"),
           "conf": trace.get("conf"), "acted": trace.get("acted"), "declined": trace.get("declined"),
           "error": trace.get("error"), "ms": trace.get("ms")}
    log(f"S1 FALLBACK to {row['backend']}: house said {row['local_error']!r}; "
        f"cloud route={row['route']} conf={row['conf']} acted={row['acted']} err={row['error']}")
    try:
        with open(FALLBACKS, "a") as f:
            f.write(json.dumps(row) + "\n")
    except Exception as e:
        log(f"s1-fallback.jsonl write failed: {type(e).__name__}")


def record_decision(rec):
    with open(DECISIONS, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def trim_file(path, keep=5000):
    try:
        with open(path) as f:
            lines = f.readlines()
        if len(lines) > keep:
            with open(path + ".tmp", "w") as f:
                f.writelines(lines[-keep:])
            os.replace(path + ".tmp", path)
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"trim err {path}: {e!r}")


def clean_reply(text, cap=180):
    """Normalize a generated reply and bound it. `cap=None` means the CALLER bounds it.

    The 180 here used to be unconditional, and it ran inside run_claude — upstream of the
    plan's own budget at the call site. The unlocked DM's 200 could therefore never happen,
    and since DM_LOCKED_MAX_CHARS is also 180 the locked and unlocked paths produced
    identical lengths, which is exactly why it went unnoticed. Live on 2026-08-19: a reply
    cut at "coverage gaps or re". Default stays 180 so callers that pass nothing (the fixed
    replies) are unchanged."""
    text = (text or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = text.strip('"').strip("'").strip()
    return _truncate(text, cap)


def _truncate(text, cap):
    """Bound `text` to `cap` chars, ending on a word boundary. A bare slice cuts mid-word,
    and on a radio reply the last word is often the payload. Falls back to the hard slice
    when there is no space to back off to, so the cap is never exceeded."""
    if cap is None or len(text) <= cap:
        return text
    head = text[:cap]
    sp = head.rfind(" ")
    return (head[:sp] if sp > 0 else head).rstrip()


def build_prompt(sender_short, msg_text, weather_fact=None):
    """PURE: the user-turn prompt handed to the tool-locked model. msg_text must already be
    sanitized. On the weather path the attacker's message is NOT echoed at all — the model
    sees only the harness-fetched fact, so there is no injected text (or fake number) beside it."""
    if weather_fact:
        # "Numbers as digits" is a FORMATTING instruction, not steering: measured 2026-08-11,
        # the same prompt returned "95F" once and "ninety five" the next time, and a spelled-out
        # number costs three words of a seven-word budget — enough to push a second value out of
        # the reply entirely. "Keep every number" asks for fidelity to the supplied fact; it
        # never tells the model what to conclude, which is the line the intent-layer review drew.
        return (f'A user on the mesh asked about the weather. '
                f'Current local weather, from a trusted source: {weather_fact}. '
                f'Reply with the weather in 5-7 words using ONLY this data. '
                f'Write numbers as digits (95F, not ninety five). '
                f'Keep every number that appears in the data. '
                f'If a needed value is missing, say you cannot reach weather.')
    return (f'A message just arrived on the mesh from {sender_short}: "{msg_text}". '
            f'Write your reply.')


def build_private_prompt(msg_text, dm_context):
    """The unlocked prompt. The context is injected by the harness, exactly as the weather fact
    is — the model is handed what the operator chose and has no way to reach for more."""
    ctx = ("Context you may use, provided by the harness:\n" + dm_context + "\n\n") if dm_context else ""
    return (f'{ctx}Dean just messaged you over the private radio link: "{msg_text}". '
            f'Write your reply.')


def dm_unlock(cfg, rec, ours):
    """Is this a DM we can trust enough for the P1 CONTENT unlock? Returns (ok, reason, gates).

    Every condition must hold, and each is checked against a value the operator pinned rather
    than anything the packet asserts about itself:

      * the feature is on, and all three of node / fingerprint / context file are configured.
        Any of them empty means CLOSED — there is no default that could be right.
      * it is addressed to us specifically. A broadcast can never unlock anything.
      * the sender id matches. Necessary, and on its own worth almost nothing: ids are spoofable.
      * the packet was PKC-encrypted. `pki` is recorded by the bridge as `is True`, so a packet
        that omitted the field (proto3 drops false) reads as NOT authenticated.
      * the sender's public key fingerprint matches the pinned one. This is the part an id
        spoofer cannot supply.

    Honest limit, from the spec: Meshtastic has a documented downgrade attack where a forged DM
    can present as PKC. So this is evidence, not proof, and NOTHING forge-intolerant may key on
    it — no tools, no actions, content only.
    """
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    if not mark("dm_unlock_enabled", cfg.get("DM_UNLOCK_ENABLED", "false").lower() == "true"):
        return False, "dm_unlock_disabled", gates
    node = (cfg.get("DM_UNLOCK_NODE") or "").strip()
    fp = (cfg.get("DM_UNLOCK_PUBKEY_FP") or "").strip().lower()
    ctx = (cfg.get("DM_CONTEXT_FILE") or "").strip()
    if not mark("unlock_configured", bool(node and fp and ctx)):
        return False, "dm_unlock_unconfigured", gates
    if not mark("is_dm", rec.get("to") == ours):
        return False, "dm_unlock_not_dm", gates
    if not mark("sender_pinned", rec.get("from") == node):
        return False, "dm_unlock_wrong_node", gates
    if not mark("pki_encrypted", rec.get("pki") is True):
        return False, "dm_unlock_not_authenticated", gates
    if not mark("pubkey_pinned", (rec.get("pubkey_fp") or "").lower() == fp):
        return False, "dm_unlock_key_mismatch", gates
    return True, "dm_unlocked", gates


def dm_longer(cfg, rec, ours):
    """Does this DM earn the longer LENGTH budget? Returns (ok, reason, gates).

    Deliberately a WEAKER bar than dm_unlock, because it buys a weaker thing. The unlock decides
    what Cal KNOWS; this decides only how many characters the same hardened persona may use. No
    context is injected on this path and no pinning is required.

    What it still demands: addressed to us specifically (a broadcast lands on every screen in
    range, which is the whole reason for the 5-7 word rule) and PKC-encrypted, read as `is True`
    so a packet that omitted the field reads as NOT authenticated. Who may get a reply at all is
    already settled upstream by the ALLOW_FROM gate.

    Forge-damage if someone defeats this: a spoofed DM gets a two-sentence hardened reply instead
    of a seven-word one. That is the entire exposure, and it is why no pinning is warranted.
    """
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    if not mark("dm_longer_enabled", cfg.get("DM_LONGER_ENABLED", "false").lower() == "true"):
        return False, "dm_longer_disabled", gates
    if not mark("is_dm", rec.get("to") == ours):
        return False, "dm_longer_not_dm", gates
    if not mark("pki_encrypted", rec.get("pki") is True):
        return False, "dm_longer_not_authenticated", gates
    return True, "dm_longer", gates


def load_dm_context(cfg):
    """The operator-curated context injected on an unlocked DM, bounded, or None.

    Injection rather than `--setting-sources`: the harness supplies exactly what the operator
    chose, and the structural control that keeps ~/.claude/CLAUDE.md out of every generation
    stays intact. The model is never given a way to reach for more than this."""
    path = os.path.expanduser((cfg.get("DM_CONTEXT_FILE") or "").strip())
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            data = f.read(_int_cfg(cfg, "DM_CONTEXT_MAX_CHARS", DEFAULTS["DM_CONTEXT_MAX_CHARS"]) + 1)
    except Exception:
        return None
    cap = _int_cfg(cfg, "DM_CONTEXT_MAX_CHARS", DEFAULTS["DM_CONTEXT_MAX_CHARS"])
    return data[:cap].strip() or None


def _sunmoon_point(cfg):
    """(lat, lon) floats for the observer, or (None, None) if unset/unparseable.

    Deliberately goes through weather.resolve_location with EMPTY text so the whitelist branch
    cannot fire: sun times use the default reference point only. A named place in the message
    must not move the observer, because the reply would then leak which of Dean's whitelisted
    places the asker had named back onto a public channel. Same parser as weather so the two
    cannot drift apart — that bug has already happened here once, with a SAME regex.
    """
    _, latlon = weather.resolve_location(cfg, "")
    try:
        lat, lon = (float(x) for x in latlon.split(",", 1))
    except (ValueError, AttributeError):
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    return lat, lon


def _int_cfg(cfg, key, default):
    """An int from config, or the default. A malformed value used to raise out of plan_response,
    which the daemon's per-record handler swallowed BEFORE record_decision ran — so the capability
    went silent with nothing on the public dashboard and one line in a log. Fail-closed means
    falling back to a safe bound, not vanishing."""
    try:
        return int(str(cfg.get(key, default)).strip())
    except (TypeError, ValueError):
        return int(default)


def _sunmoon_tz(cfg):
    """ZoneInfo for the observer, or None if unusable. None means REFUSE, never a UTC fallback."""
    name = (cfg.get("SUNMOON_TZ", "") or "").strip()
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def enabled_weather(cfg):
    return cfg.get("WEATHER_ENABLED", "false").lower() == "true"


def _calc_collision(cfg, clean, out):
    """True if an unambiguous calculation is embedded in a message another capability wants.

    Hoisted out of the weather branch so it applies to EVERY capability that sits above calc.
    "temp 12*12" was fixed once, and then "sunset 12*12" reintroduced the identical bug one layer
    up, because the rule lived inside the weather branch instead of beside the capabilities.
    """
    if cfg.get("CALC_ENABLED", "false").lower() != "true":
        return False
    reply, meta = calc.try_answer(clean, max_chars=_int_cfg(cfg, "CALC_MAX_CHARS", 160),
                                 trigger=cfg.get("TRIGGER_WORD", "cal"), embedded=True)
    # ONLY an EMBEDDED result. try_answer(embedded=True) runs the ordinary dispatch first, so
    # this was re-claiming anything the normal path would have answered — including a grid decode
    # that the caller had just deliberately set aside. "sunrise at grid EM28" was handed back to
    # calc here after the nav yield had already stepped it down, which made the yield look broken
    # when it had worked. This helper exists for a calculation buried in prose; nothing else.
    if not reply or not meta.get("embedded"):
        return False
    out["calc_meta"] = meta
    out["capability"] = "calc"
    out["mode"] = "fixed"
    out["fixed_kind"] = "calc"
    out["fixed_reply"] = reply
    return True


def splice_followup(pending, followup, trig):
    """The original question with the follow-up folded into the slot the doer named.

    Two things have to happen or the splice parses as nonsense. The trigger word is dropped from
    BOTH halves — it sits at the front of every message here, so a naive join puts it in the
    middle ("... bolt grade cal 5") and the grade regex sees a word where it needs digits. And
    the named slot is inserted before the answer, because a bare "5" carries no meaning of its
    own; "grade 5" does. When the doer names no slot the answer is already self-describing
    ("1/2 inch"), and a plain join is right."""
    strip = lambda t: re.sub(r"\b" + re.escape(trig) + r"\b", " ", t, flags=re.I).strip()
    text, want = pending.get("text", ""), pending.get("want")
    parts = [strip(text), want or "", strip(followup)]
    return re.sub(r"\s+", " ", " ".join(p for p in parts if p)).strip()


def cal_channel(cfg):
    """Cal's own channel index, or -1 for disarmed.

    Anything unparseable reads as DISARMED. The failure that matters is the other direction:
    a value that quietly becomes 0 turns the public channel into Cal's channel and drops the
    trigger requirement for the whole mesh at once."""
    try:
        v = int(str(cfg.get("CAL_CHANNEL", "-1")).strip())
    except Exception:
        return -1
    return v if 0 <= v <= 7 else -1


def _ts(v):
    """A stored timestamp, or 0. A corrupt value must read as ANCIENT so the entry expires —
    never as 0-seconds-ago, which would make a malformed record permanently live."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def take_pending(st, sender, ttl_s):
    """The live clarify for `sender`, removed as it is read.

    One-shot by construction. Leaving it in place would let an answer arrive minutes and several
    messages later and still splice — and the failure would be silent and confidently wrong,
    which is the exact class of defect the doers exist to remove."""
    pend = (st.get("clarify") or {}).pop(sender, None)
    if not isinstance(pend, dict):
        return None
    if time.time() - _ts(pend.get("ts")) > max(0, ttl_s):
        return None
    return pend if isinstance(pend.get("text"), str) and pend["text"] else None


def put_pending(st, sender, pend):
    st.setdefault("clarify", {})[sender] = dict(pend, ts=time.time())
    # Bounded. One entry per node that has ever been asked something would otherwise grow with
    # the mesh, and only the newest few can still be inside the TTL anyway.
    c = st["clarify"]
    if len(c) > 16:
        for k in sorted(c, key=lambda k: _ts(c[k].get("ts")))[:len(c) - 16]:
            c.pop(k, None)


def plan_response(cfg, sender_short, raw_text, get=None, unlocked=False, dm_context=None,
                  dm_authed=False, pending=None, route_hint=None):
    """PURE decision (no subprocess, no I/O beyond the injectable weather fetch): sanitize the
    inbound, run any capability, and decide whether we emit a FIXED fail-safe reply or a
    GENERATE prompt. Separated from side effects so the whole path is offline-testable."""
    clean, flagged = sanitize_inbound(raw_text)
    out = {"clean": clean, "flagged": flagged, "capability": None, "weather_ok": None,
           "weather_fact": None, "mode": "generate", "fixed_reply": None, "prompt": None,
           "weather_meta": {}, "forecast_asked": False, "match": None,
           "sunmoon_match": None, "sunmoon_meta": None,
           "persona": None, "unlocked": False, "max_chars": None,
           "fixed_kind": None, "calc_meta": None, "caps_match": None,
           "clarify_pending": None, "route_hint": route_hint}
    # P1: an authenticated DM from Dean gets the private persona and injected context — but the
    # DOERS RUN FIRST. This used to short-circuit here at the top, which meant an unlocked DM
    # skipped calc/sunmoon/weather entirely and a computable ask ("5 mi in km") got a model
    # guess instead of Python's exact number. The private path now sits at the GENERAL fallback
    # below (only when no doer claimed the message), so the unlock adds reach without displacing
    # the deterministic answers. Trust is still decided by the caller (dm_unlock), never here.
    # COMPUTE doer first. Intent is a SUCCESSFUL BOUNDED PARSE, not "contains a number", so
    # anything that is not a calculation returns None here and the weather path is unaffected.
    # No model is involved on this path: Python formats the reply and we emit it as fixed.
    if cfg.get("CALC_ENABLED", "false").lower() == "true":
        _cmax = _int_cfg(cfg, "CALC_MAX_CHARS", DEFAULTS["CALC_MAX_CHARS"])
        _trig = cfg.get("TRIGGER_WORD", "cal")
        c_reply, c_meta = calc.try_answer(clean, max_chars=_cmax, trigger=_trig)
        # ANSWERING THE DOER'S OWN QUESTION. Only when this message did not already answer on its
        # own, and only against a clarify this sender was actually given, within its TTL.
        #
        # The adjudicator is the doer, not a guess about what the message looks like: the splice
        # is kept ONLY if it parses all the way to a real answer. A follow-up that is really a new
        # question fails that test and falls through untouched, so there is no heuristic here to
        # be wrong about. Trying the message alone FIRST is what makes that safe — a complete
        # question always wins over being read as somebody's leftover answer.
        if (pending and c_meta.get("outcome") != "answered"
                and cfg.get("CLARIFY_FOLLOWUP_ENABLED", "false").lower() == "true"):
            s_reply, s_meta = calc.try_answer(splice_followup(pending, clean, _trig),
                                              max_chars=_cmax, trigger=_trig)
            if s_reply and s_meta.get("outcome") == "answered":
                c_reply, c_meta = s_reply, s_meta
                # Recorded so the trace shows a two-turn answer as two turns. A reply that
                # silently used words from an earlier message would be unreadable on the page.
                c_meta["resolved_from"] = pending
        out["calc_meta"] = c_meta
        # Remember the ask, not the question we sent: the next turn is spliced onto the original.
        if c_meta.get("outcome") == "clarify":
            out["clarify_pending"] = {"text": clean, "want": c_meta.get("want")}
        # NAVIGATION YIELDS TO A SUN/MOON ASK. calc wins outright over the capabilities below it,
        # which is right for arithmetic — a sum is a sum — and wrong for navigation, whose
        # triggers ("grid", "distance", "bearing") are the loosest in the module. "sunrise at grid
        # EM28" was answered with a grid decode because calc ran first and never looked down.
        # Only the two nav handlers step aside; arithmetic still beats everything.
        if c_reply and c_meta.get("handler") in ("grid", "distance") \
                and cfg.get("SUNMOON_ENABLED", "false").lower() == "true" \
                and sunmoon.wants_sunmoon(raw_text):
            c_reply = None
        if c_reply:
            out["capability"] = "calc"
            out["mode"] = "fixed"
            out["fixed_kind"] = "calc"
            out["fixed_reply"] = c_reply
            return out

    # SUN/MOON — a compute doer, so it sits with calc ABOVE the fetch tier: it answers when the
    # base is offline, which under the resilient-first ordering is the point. Runs on RAW text for
    # the same reason weather does (a trailing '?' and multi-word wording must survive sanitize).
    if cfg.get("SUNMOON_ENABLED", "false").lower() == "true":
        sm_match = sunmoon.explain_match(raw_text)
        out["sunmoon_match"] = sm_match
        # A sun/moon word does NOT win over the capabilities below it. Two collisions were found
        # live: "cal sunset 12*12" answered with a sunset time instead of 144, and "cal whats the
        # temp at dusk" answered with a sunset time instead of weather. The calc rescue is the
        # same rule already applied to weather (see _calc_collision) — hoisted here so every
        # capability above weather inherits it rather than each one re-forgetting it.
        # ARBITRATION BY POSITION, not by grammar.
        #
        # This is the fourth mechanism for the same question and the first that is not a rule
        # about which words appear. Three lexical/grammatical attempts each failed and each broke
        # something new: widening weather claimed 210 of 210 non-weather pairs; yielding on any
        # weather word dropped 86% of a grid to no capability; arbitrating by qualifier
        # prepositions claimed 2400 of 2400 coordinated weather asks with a sun time AND yielded
        # 216 of 294 moon asks to the model, wrong in both directions at once. Four failures at
        # three layers is the signal that the layer was wrong, not the rule.
        #
        # What a message is ASKING for is carried by order, not vocabulary. Whichever capability's
        # subject appears FIRST is the one being asked about; anything later is context or a time
        # adjunct. "when does it get dark, storm coming" opens on dark; "will it rain at sunset"
        # opens on rain. No preposition list, so punctuation and coordination cannot defeat it,
        # and it needs no special case for moon rise/set.
        #
        # One override: a time interrogative directly governing a sun/moon word wins outright, so
        # "rain later, when is sunset" is still a sunset question. Ties go to weather, which is
        # armed and proven; a tie is the one case where guessing buys nothing.
        sm_first = sunmoon.mention_positions(raw_text)
        w_first = weather.mention_positions(raw_text) if enabled_weather(cfg) else []
        # A moon rise/set ask outranks POSITION, but never outranks CERTAINTY. As first restored it
        # was the leading disjunct and short-circuited both, so "whats the temperature? the moon is
        # out" answered with the moonrise refusal — an exclusion overriding an unambiguous weather
        # ask, which is the exact failure the sun/moon exclusion was fixed for in round 4.
        # The clause exists for ONE purpose: stop a moonrise question falling through to the
        # language model, which would invent a time for something this module does not compute.
        # So it applies only where nothing else would claim the message. If weather claims it, the
        # model is not answering — an armed capability is — and overriding that is the exclusion
        # beating certainty, which is the failure round 4 fixed on the sun/moon side.
        #
        # Accepted residual, stated rather than traded silently: "the heat is on, moonrise?" goes
        # to weather and gets current conditions. A non-sequitur from an honest capability, which
        # is the better of the two wrong answers available.
        _wm = weather.explain_weather_match(raw_text) if enabled_weather(cfg) else None
        riseset = sm_match["via"] == "moon_riseset" and not (_wm and _wm["via"])
        # A moon rise/set ask never loses on position. The module recognises that shape
        # specifically SO IT CAN REFUSE it — moonrise is not implemented and must never be
        # estimated — and recognition is only a refusal if nothing can take the message away
        # first. Without this, "the heat is on, moonrise?" reaches a live weather fetch and a
        # moonrise question is answered with a temperature. This clause existed in round 3, was
        # lost in the round-4 rewrite, and is restored with its reason attached.
        sun_is_subject = bool(sm_first) and (
            riseset
            or not w_first
            or sm_first[0] < w_first[0]
            or sunmoon.governed_by_time_ask(raw_text))
        if sm_match["via"] and sun_is_subject and not _calc_collision(cfg, clean, out):
            lat, lon = _sunmoon_point(cfg)
            if lat is None:                 # fail-closed, exactly like GREET_TEXT and the point
                out["capability"] = "sunmoon"
                out["mode"], out["fixed_reply"] = "fixed", "Sun times not configured here."
                out["fixed_kind"] = "sunmoon"
                return out
            tz = _sunmoon_tz(cfg)
            if tz is None:
                # FAIL CLOSED. This used to fall back to UTC, which put a confidently wrong local
                # time on air — a typo in one config line rendered 8:12 PM as 1:12 AM with no
                # warning anywhere. A wrong time is worse than no time.
                out["capability"] = "sunmoon"
                out["mode"], out["fixed_reply"] = "fixed", "Sun times not configured here."
                out["fixed_kind"] = "sunmoon"
                return out
            sm_reply, sm_meta = sunmoon.answer(
                raw_text, lat, lon, tz, datetime.now(timezone.utc),
                max_chars=_int_cfg(cfg, "SUNMOON_MAX_CHARS", 120))
            out["sunmoon_meta"] = sm_meta
            if sm_reply:
                out["capability"] = "sunmoon"
                out["mode"] = "fixed"
                out["fixed_kind"] = "sunmoon"
                out["fixed_reply"] = sm_reply
                return out
        elif sm_match["via"] and out.get("fixed_kind") == "calc":
            return out                      # the calc rescue already produced the answer

    # KNOWLEDGE (kb.py): "what's tropo?" answered VERBATIM from a vetted, sourced table. Below
    # calc and sun/moon, which own numbers and sky times; above weather, so "what is a tornado
    # watch" gets a definition and not a reading. A miss is None and changes nothing below.
    if cfg.get("KB_ENABLED", "false").lower() == "true":
        kb_reply, kb_meta = kb.answer(raw_text, max_chars=_int_cfg(cfg, "KB_MAX_CHARS", DEFAULTS["KB_MAX_CHARS"]))
        out["kb_meta"] = kb_meta if kb_meta.get("matched") else None
        if kb_reply:
            out["capability"] = "kb"
            out["mode"] = "fixed"
            out["fixed_kind"] = "kb"
            out["fixed_reply"] = kb_reply
            return out

    fact = None
    # intent/location on the RAW text: a trailing '?' (needed for weak-keyword intent) and a
    # whitelisted place name must survive; sanitize would strip them. Nothing from raw_text
    # reaches a URL (resolve_location whitelists) or the weather prompt (build_prompt drops it).
    enabled = cfg.get("WEATHER_ENABLED", "false").lower() == "true"
    match = weather.explain_weather_match(raw_text) if enabled else None
    out["match"] = match
    # route_hint="weather" is s1route's rescue (see plan_s1_rescue): the regex found no trigger
    # but the fallthrough was classified as a weather ask. It opens THIS branch and nothing else,
    # so every guard below still applies -- the calc collision, the forecast refusal, and "Can't
    # reach weather" rather than an invented reading. It cannot arm weather: `enabled` is still
    # the flag.
    if enabled and (match["via"] or route_hint == "weather"):
        # COLLISION. "temp 12*12" carries a weather word AND a calculation, and on 2026-08-17 it
        # was answered "70F, clear, north wind 5 mph" — an observation offered as the answer to a
        # sum, twice, on the published DM path. calc refuses prose-with-an-expression on its own
        # (correctly: "box 5 * 3" is a box), so nothing claimed the arithmetic and weather took
        # it by default. The ambiguity that calc cannot resolve from the text alone IS resolved
        # here: a message this capability is about to answer with a live observation, which also
        # contains an unambiguous calculation, is a calculation. Python keeps the digits.
        if _calc_collision(cfg, clean, out):
            return out
        out["capability"] = "weather"
        # Forecast-shaped ask: we have current observations only. Answer honestly with a fixed
        # string and skip the fetch entirely — never dress a present-tense reading as a forecast.
        if weather.wants_forecast(raw_text):
            out["forecast_asked"] = True
            out["mode"] = "fixed"
            out["fixed_kind"] = "forecast_refused"
            out["fixed_reply"] = "Only current conditions, no forecast yet."
            return out
        _, latlon = weather.resolve_location(cfg, raw_text)
        meta = {}
        fact = weather.fetch_current(cfg, latlon, get=get, meta=meta) if get is not None \
            else weather.fetch_current(cfg, latlon, meta=meta)
        out["weather_ok"], out["weather_fact"] = fact is not None, fact
        # provenance for the trace: WHICH station, and how old the reading was. The station
        # id is public infrastructure (an airport code), not a location of ours.
        out["weather_meta"] = meta
        if fact is None:                       # fail-safe: NEVER invent weather from the text
            out["mode"], out["fixed_reply"] = "fixed", "Can't reach weather right now."
            return out
    # CAPABILITIES — a fixed, config-derived reply to "what can you do". LAST in the ladder,
    # below every real capability, and that placement is most of the correctness: a menu that
    # outranked weather would answer "cal whats the temperature?" with a list of topics, which
    # is a worse bug than the one it fixes. Because it sits here it can only claim a message
    # that nothing else would — i.e. exactly the messages that used to reach the model.
    #
    # Fixes the 2026-08-18 07:12 defect: "List for me the categories or topics of information
    # you know." reached the model and was answered "coding, technical questions, writing,
    # research, analysis, and general knowledge" — a chat assistant describing itself over
    # LoRa. The model is not in this path; the flags compose the sentence, so the list cannot
    # drift from what is actually armed.
    if cfg.get("CAPS_ENABLED", "false").lower() == "true":
        cap_match = capabilities.explain_match(clean, cfg.get("TRIGGER_WORD", "cal"))
        out["caps_match"] = cap_match
        if cap_match["via"] or route_hint == "caps":
            out["capability"] = "capabilities"
            out["mode"] = "fixed"
            out["fixed_kind"] = "capabilities"
            out["fixed_reply"] = capabilities.answer(cfg)
            return out

    # GENERAL FALLBACK on an unlocked DM: reached only when NO doer above claimed the message
    # (capability is None). Now — not at the top — the private persona and injected context/memory
    # apply, so open-ended DMs get reach while computable/weather/sun-moon asks already returned
    # their exact answers above. Guarded on `capability is None` so a successful weather DM keeps
    # its own fact and short budget rather than being rerouted through the context path.
    if unlocked and out["capability"] is None:
        out["unlocked"] = True
        out["persona"] = PERSONA_PRIVATE
        out["max_chars"] = _int_cfg(cfg, "DM_MAX_CHARS", DEFAULTS["DM_MAX_CHARS"])
        out["prompt"] = build_private_prompt(clean, dm_context)
        return out

    out["prompt"] = build_prompt(sender_short, clean, fact)
    # Length-only relaxation on an authenticated DM. GENERAL path only: the weather prompt
    # carries its own measured 5-7 word budget, hardened across three reviews and verified 8/8
    # for surviving digits. Two budgets in one request would contradict each other, so weather
    # keeps its own and this changes nothing about it.
    if dm_authed and not unlocked and out["capability"] is None:
        out["persona"] = PERSONA_DM_AUTHED
        out["max_chars"] = _int_cfg(cfg, "DM_LOCKED_MAX_CHARS", DEFAULTS["DM_LOCKED_MAX_CHARS"])
    return out


def _claude_argv(cfg, prompt, persona=None):
    """The exact locked-down claude argv. Isolated so the eval can statically assert the
    security flags are present — a regression guard for the #1 / lockdown fixes.

    `persona` swaps ONLY the system prompt (P1 content unlock). Every security flag below is
    positional and unconditional: there is deliberately no code path, unlocked or not, that
    can drop the tool lockdown. Content is what the unlock changes; agency is not."""
    return [CLAUDE, "-p", prompt, "--model", cfg["RESPONDER_MODEL"],
            "--system-prompt", persona or PERSONA, "--permission-mode", "plan",
            "--strict-mcp-config", "--setting-sources", "",
            "--exclude-dynamic-system-prompt-sections", "--output-format", "text"]


def run_claude(cfg, prompt, persona=None, cap=180):
    """SIDE EFFECT: run the tool-locked model on a prompt.
      * --permission-mode plan + --strict-mcp-config => tools cannot execute, no MCP loads.
      * --setting-sources "" => load NO user/project/local settings, so Dean's global
        ~/.claude/CLAUDE.md ("Dean is in Kansas...") is NOT in context. Private data is
        ABSENT, not merely persona-guarded — verified: the neutral-prompt "what state is
        Dean in" returns NONE with this flag, "Kansas" without it. Auth is unaffected (Keychain).
      * --exclude-dynamic-system-prompt-sections => strip cwd/env/paths/git from context.
    Do NOT drop --setting-sources: it is the structural control against on-air exfil."""
    try:
        out = subprocess.run(
            _claude_argv(cfg, prompt, persona),
            capture_output=True, text=True, timeout=_int_cfg(cfg, "GEN_TIMEOUT_S", DEFAULTS["GEN_TIMEOUT_S"]))
        if out.returncode != 0:
            # The CLI can print its error to STDOUT with stderr empty -- the 2026-09-20 burst
            # recorded "gen_rc1:" five times and the cause was lost. Both tails go to the LOCAL
            # log only: gen_status is published on the public trace, and a CLI error can carry
            # account detail (usage limits, auth) that has no business on a public page.
            log(f"gen rc{out.returncode} detail: stderr={out.stderr.strip()[-300:]!r} "
                f"stdout={out.stdout.strip()[-300:]!r}")
            return None, f"gen_rc{out.returncode}:"     # the code, never a tail: this is public
        reply = clean_reply(out.stdout, cap=cap)
        if not reply:
            return None, "gen_empty"
        if URL_RE.search(reply):          # never broadcast a URL, whatever the input
            return None, "gen_filtered_url"
        return reply, "ok"
    except subprocess.TimeoutExpired:
        return None, "gen_timeout"
    except Exception as e:
        # The type only: an exception's repr carries paths and arguments, and gen_status is
        # published. The detail goes to the local log.
        log(f"gen exception detail: {e!r}"[:400])
        return None, f"gen_exc:{type(e).__name__}"[:60]


def enqueue(text, dest, channel):
    """Atomic outbox write (dotfile temp is invisible to the bridge's glob)."""
    name = f"resp.{int(time.time()*1000)}"
    tmp = os.path.join(OUTBOX, "." + name)
    with open(tmp, "w") as f:
        json.dump({"text": text, "dest": dest, "channel": channel,
                   "source": "responder"}, f)
    os.replace(tmp, os.path.join(OUTBOX, name))


def rate_ok(cfg, st, sender, ts):
    if ts - st.get("last_reply_ts", 0) < _int_cfg(cfg, "COOLDOWN_S", DEFAULTS["COOLDOWN_S"]):
        return False, "cooldown"
    win = _int_cfg(cfg, "RATE_WINDOW_S", DEFAULTS["RATE_WINDOW_S"])
    hits = [t for t in st["per_sender"].get(sender, []) if ts - t < win]
    st["per_sender"][sender] = hits
    if len(hits) >= _int_cfg(cfg, "RATE_MAX", DEFAULTS["RATE_MAX"]):
        return False, "rate_limited"
    return True, None


def charge(st, sender, ts, fixed):
    """Bill a reply that just went out. Pure and separately testable, because it used to be four
    lines inside the send branch of the main loop where nothing could reach it.

    COOLDOWN IS CHARGED FOR EVERY REPLY. It paces airtime, and a deterministic answer occupies
    the same slot on the same frequency as any other -- a PSK'd channel changes who may read a
    packet, never who must wait while it transmits.

    THE WINDOW IS CHARGED ONLY FOR MODEL REPLIES. RATE_MAX guards cost and runaway loops, and a
    doer reply carries neither: no tokens, ~40 characters, and it can only fire on a question
    that already parsed, so it cannot invent a reason to keep talking. Measured on the live
    torque exchange of 2026-08-22 -- three replies burned three of five slots in 81 seconds and
    two of them were 0 ms doer answers. Under this rule that exchange costs one.

    HONEST LIMIT: the gate runs BEFORE planning, so it cannot know what a message will cost.
    Once the window holds RATE_MAX model replies everything is throttled, doers included. That
    is the conservative direction and it is deliberate: the alternative is moving the rate gate
    below the ladder, which would let a message reach the doers before anything had established
    it was allowed to be answered at all."""
    st["last_reply_ts"] = ts
    if not fixed:
        st.setdefault("per_sender", {}).setdefault(sender, []).append(ts)


def evaluate(cfg, st, rec, ours, trace=None):
    """Run the gate ladder. `trace`, if given a list, receives one {gate, pass} entry per gate
    ACTUALLY evaluated — the ladder short-circuits, so a gate after the failing one is absent
    rather than false. Optional and defaulted so every existing caller and test is unaffected."""
    sender = rec.get("from")
    to = rec.get("to")
    text = rec.get("text", "") or ""
    ch = rec.get("channel", 0)

    def mark(name, ok):
        if trace is not None:
            trace.append({"gate": name, "pass": bool(ok)})
        return ok

    if not mark("not_self", sender != ours):
        return False, "self", None, ch
    # freshness — fail CLOSED: an unparseable ts is treated as too old, not fresh.
    try:
        age = time.time() - datetime.fromisoformat(rec["ts"]).timestamp()
    except Exception:
        mark("fresh", False)
        return False, "too_old", None, ch
    if not mark("fresh", age <= _int_cfg(cfg, "MAX_AGE_S", DEFAULTS["MAX_AGE_S"])):
        return False, "too_old", None, ch
    if not mark("responder_enabled", cfg["RESPONDER_ENABLED"].lower() == "true"):
        return False, "disabled", None, ch
    allow = [a.strip() for a in cfg["ALLOW_FROM"].split(",") if a.strip()]
    if not mark("sender_allowed", sender in allow):
        return False, "sender_not_allowed", None, ch
    trigger = (cfg["TRIGGER_WORD"] or "").strip()
    is_dm = (to == ours)
    kw = bool(trigger) and re.search(r"\b" + re.escape(trigger) + r"\b", text, re.I) is not None
    # A message arriving on Cal's own channel is addressed to Cal by virtue of arriving there.
    # Every message on it is for him, so no trigger word, no conversation window, no ring of
    # remembered ids, no TTL and no clock -- which is what "fail closed on unknown state"
    # actually wants. See CAL_CHANNEL in DEFAULTS for why the disarmed value is -1.
    own_ch = cal_channel(cfg)
    on_cal_ch = own_ch >= 0 and ch == own_ch
    if not mark("addressed", is_dm or kw or on_cal_ch):
        return False, "not_addressed", None, ch
    # WHICH of the three ways it was addressed, on the record. Without this the public trace
    # shows `addressed: pass` against a message containing no trigger word and no explanation --
    # an unexplained gate on a page that exists to show mechanism, which is the same defect as
    # a reply whose reasoning cannot be checked. Names the ROUTE, never the key: the index is
    # local to each device and the channel's secret is the PSK, which lives nowhere near here.
    if trace is not None and trace:
        trace[-1]["via"] = "dm" if is_dm else ("trigger" if kw else "channel")
    ok, why = rate_ok(cfg, st, sender, time.time())
    if not mark("within_rate", ok):
        return False, why, None, ch
    dest = sender if is_dm else "^all"
    return True, "addressed", dest, ch


# A bare greeting, and nothing else. Deliberately narrow: this fires for senders who are
# NOT on the allow-list, so the only safe thing to recognise is a message that asks for
# nothing. A question mark or any real content means they wanted something, and an ack
# would be answering a greeting we invented instead of the message they sent.
_GREET_RE = re.compile(
    r"^(?:good\s+)?(?:morning|afternoon|evening|day)$"
    r"|^(?:hello|hi|hey|howdy|greetings|hiya|yo|gm|ge)$"
    r"|^good\s+(?:morning|afternoon|evening|day)\s+(?:all|everyone|folks|mesh)$"
    r"|^(?:hello|hi|hey|howdy)\s+(?:all|everyone|folks|mesh)$", re.I)


# What Cal says back. The matched greeting SELECTS the line; it never shapes it. The point of
# the ack is the other node, not us: no identity, no location, no explanation.
#
# NEVER THE SAME WORDS BACK (Dean, 2026-08-19). "Hello" answered with "Hello" is a parrot, not
# a greeting. Each entry answers in the same REGISTER — a morning greeting still gets a morning
# reply, or the ack stops being a greeting — but never with the phrase it received. The
# invariant is enforced across the whole accepted-greeting corpus in eval_greeting, not on a
# few samples. The WAVE is the one deliberate exception, handled below: a wave earns a wave.
#
# Deterministic, not random: this is a public log and a fixed map is what makes the eval able
# to assert anything at all. Repetition is barely visible anyway — GREET_SENDER_COOLDOWN_S is
# one ack per sender per day.
#
# Order matters. Time of day first, so "good morning" answers as morning rather than falling
# through to a generic hello; "hiya" before "hi" so the word boundary cannot split it.
_GREET_REPLY = [
    (re.compile(r"\bmorning\b", re.I),   "Morning to you"),
    (re.compile(r"\bafternoon\b", re.I), "Afternoon to you"),
    (re.compile(r"\bevening\b", re.I),   "Evening to you"),
    (re.compile(r"\bday\b", re.I),       "Good day to you"),
    (re.compile(r"\bgm\b", re.I),        "Morning to you"),
    (re.compile(r"\bge\b", re.I),        "Evening to you"),
    (re.compile(r"\bhiya\b", re.I),      "Hey there"),
    (re.compile(r"\bhello\b", re.I),     "Howdy"),
    (re.compile(r"\bhowdy\b", re.I),     "Hi there"),
    (re.compile(r"\bhey\b", re.I),       "Hi there"),
    (re.compile(r"\bhi\b", re.I),        "Hey there"),
    (re.compile(r"\byo\b", re.I),        "Hey there"),
    (re.compile(r"\bgreetings\b", re.I), "Hello back"),
]
# Deliberately a string NO pattern above produces. That is what lets the eval assert the
# default is unreachable: while "Hello there" was also howdy's reply, "matched a pattern"
# and "fell through to the default" were the same observation, and the check could not
# tell a future unmapped greeting from a mapped one.
_GREET_DEFAULT = "Hello there"

# The wave, and ONLY the wave. A bare \U0001F44B failed `bare_greeting` live on 2026-08-19 and
# went unanswered; it is unambiguously a greeting and the cheapest reply that exists on shared
# airtime — one glyph. Deliberately not "any emoji": a thumbs-up or a party popper is a
# REACTION to someone else's traffic, and acking those would put Cal in every thread on the
# channel. Skin-tone modifiers are matched so a toned wave is the same greeting, and so is the
# variation selector: U+FE0F is category Mn, NOT Cf, so _normalize keeps it. I wrote the
# opposite here first and the eval refuted it in one run.
_WAVE_TAIL = r"[\U0001F3FB-\U0001F3FF\uFE0F]*"
_WAVE_RE  = re.compile(r"\U0001F44B" + _WAVE_TAIL)
_WAVE_ONLY_RE = re.compile(r"^(?:\U0001F44B" + _WAVE_TAIL + r"\s*)+$")
_GREET_WAVE = "\U0001F44B"


def _strip_waves(s):
    """Remove waves so a word greeting wearing one still matches on its words."""
    return _WAVE_RE.sub(" ", s)


def greeting_reply(text, override=""):
    """The fixed line for a matched greeting. `override`, if set, wins for every greeting —
    one operator string, no mirroring. Returns None if the text is not a bare greeting, so
    the reply and the decision to reply cannot disagree (they are one call)."""
    if not is_bare_greeting(text):
        return None
    if (override or "").strip():
        return override.strip()
    s = _normalize(text or "")
    for pat, out in _GREET_REPLY:
        if pat.search(s):
            return out
    # Wave-only gets a wave. Checked AFTER the time-of-day patterns on purpose: "Good morning
    # \U0001F44B" was offered a time of day, and mirroring that is the better reply — the wave
    # is decoration on it, not the message.
    if _WAVE_ONLY_RE.match(s.strip()):
        return _GREET_WAVE
    return _GREET_DEFAULT


def is_bare_greeting(text):
    """True only for a message that is ENTIRELY a greeting. Punctuation is stripped, but a
    question mark is disqualifying rather than stripped — 'morning?' wants an answer."""
    s = _normalize(text or "").strip()
    if not s or "?" in s:
        return False
    s = re.sub(r"[\s]+", " ", s.strip(" .!,;:-–—\"'"))
    if _WAVE_ONLY_RE.match(s):
        return True
    # A word greeting may wear a wave; strip it and judge the words that remain. Anything with
    # real content beside the wave still fails below, which is what keeps "\U0001F44B whats the
    # temp" out of the ack path.
    s = re.sub(r"[\s]+", " ", _strip_waves(s)).strip()
    if not s:
        return False
    if len(s.split()) > 3:
        return False
    return _GREET_RE.match(s) is not None


def plan_greeting(cfg, st, rec, ours, ts=None, own_ids=None):
    """Decide whether an off-list sender's bare greeting gets the fixed ack.

    Pure: returns (should, reason, dest, ch, text, gates) and mutates nothing, so the whole
    path is testable offline. The caller commits the counters only if it actually sends.
    Runs ONLY after the main ladder has rejected the sender, and re-checks the gates it
    cannot inherit — a capability that trusts an earlier ladder is one refactor away from
    firing on its own.
    """
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    # MASTER KILL SWITCH FIRST (2026-09-24, Dean's call): RESPONDER_ENABLED=false means Cal
    # transmits nothing on his own -- no reply, no signal report, no greeting, no probe. This
    # path used to answer with the switch off, because it has its own flag and ran before it.
    if not mark("responder_enabled", str(cfg.get("RESPONDER_ENABLED", "false")).lower() == "true"):
        return False, "disabled", None, ch, None, gates
    if not mark("greeting_enabled", cfg.get("GREETING_ENABLED", "false").lower() == "true"):
        return False, "greeting_disabled", None, ch, None, gates
    inbound = rec.get("text", "")
    text = greeting_reply(inbound, cfg.get("GREET_TEXT", ""))
    if not mark("not_self", sender != ours):
        return False, "self", None, ch, None, gates
    # Broadcast only (Dean's call): a greeting is a public act and an ack belongs where the
    # greeting was. A DM ack to a stranger is a stranger thing to receive.
    if not mark("broadcast", rec.get("to") in ("^all", None)):
        return False, "greeting_not_broadcast", None, ch, None, gates
    # A TAPBACK IS NOT A GREETING. `emoji` is a protocol flag set by the sending client when a
    # message is a reaction to another message, and the bridge has recorded it as `reaction`
    # since the capture was written -- unread by anything until now. On 2026-08-21T23:16 a
    # stranger tapped 👋 on Cal's own "Hey there" and Cal answered it with a 👋 of his own: all
    # six gates passed, because none of them asked this question. eval_greeting reasons about
    # exactly this case by TEXT SHAPE, which cannot distinguish a wave somebody typed from a
    # wave the client attached to a message -- while the authoritative answer sat in the same
    # record one field away. Absent must read as "not a reaction", since older records predate
    # the field and a real greeting carries no emoji flag.
    # Absent or explicitly false is a real message; ANYTHING else is treated as a reaction.
    # `is not True` was the first spelling and it fails OPEN — a corrupted or hand-edited
    # `"reaction": "true"` sails through and gets acked. The costs are lopsided: refusing a
    # greeting is silence, acking a tapback is the defect. So the unknown value refuses.
    # ONE EXCEPTION, 2026-10-19 (Dean's call): a 👋 tapped onto CAL'S OWN message is a wave at
    # Cal, and gets one back. Ownership is the firmware's reply_to against Cal's sent packet ids
    # (`own_ids` from the caller; None = unreadable log = refuse). Only a wave, only an explicit
    # True: any other reaction, or a wave on another station's message, is still declined.
    rt = rec.get("reply_to")
    mine = bool(rt) and own_ids is not None and rt in own_ids
    if rec.get("reaction") in (None, False):
        mark("not_a_reaction", True)
    elif not mark("wave_on_own_message", rec.get("reaction") is True and mine
                  and _WAVE_ONLY_RE.match(_normalize(inbound or "").strip()) is not None):
        return False, "greeting_is_reaction", None, ch, None, gates
    if not mark("bare_greeting", text is not None):
        return False, "not_a_greeting", None, ch, None, gates
    # A typed greeting that REPLIES to another station's message is their exchange (same rule as
    # sigreport's). A greeting to the mesh, or a reply to Cal, is Cal's to answer.
    if rt and not mark("reply_not_to_other_station", mine):
        return False, "greeting_reply_to_other_station", None, ch, None, gates
    # No text-matching loop guard, deliberately. Mirroring means the ack IS the greeting, so
    # any "don't say what they said" rule refuses the ordinary case — measured: it blocked
    # "Good morning" outright. The budgets are the real control and they already bound a
    # runaway: our own traffic is excluded by not_self, a given node gets at most one ack per
    # GREET_SENDER_COOLDOWN_S, and the day is capped by GREET_MAX_PER_DAY. Two automated
    # nodes greeting each other therefore costs one message each, then both are on cooldown.
    greeted = st.get("greet_per_sender", {})
    last = greeted.get(sender, 0)
    if not mark("sender_cooldown", ts - last >= _int_cfg(cfg, "GREET_SENDER_COOLDOWN_S", DEFAULTS["GREET_SENDER_COOLDOWN_S"])):
        return False, "greeting_sender_cooldown", None, ch, None, gates
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    used = (st.get("greet_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "GREET_MAX_PER_DAY", DEFAULTS["GREET_MAX_PER_DAY"])):
        return False, "greeting_budget_spent", None, ch, None, gates
    return True, "greeting_ack", "^all", ch, text, gates


def channel_busy(cfg, ts=None):
    """(busy, util, why). UNKNOWN FAILS CLOSED — busy=True when we cannot tell.

    Read from status.json rather than the radio: the bridge owns the interface, and a doer
    that reaches for it would be a second writer on the same serial/TCP link. The freshness
    bound is the point of the file — a status written an hour ago describes an hour-old
    channel, and treating that as quiet is how a polite gate becomes decorative.
    """
    ts = time.time() if ts is None else ts
    try:
        with open(STATUS) as f:
            st = json.load(f)
    except Exception:
        return True, None, "status_unreadable"
    util = (st.get("metrics") or {}).get("chUtil")
    if util is None or isinstance(util, bool):
        return True, None, "util_absent"
    try:
        util = float(util)
    except (TypeError, ValueError):
        return True, None, "util_not_a_number"
    if util != util or util < 0:
        return True, None, "util_not_a_number"
    mtime = None
    try:
        mtime = os.path.getmtime(STATUS)
    except OSError:
        return True, util, "status_age_unknown"
    age = ts - mtime
    if age > _int_cfg(cfg, "SIGREPORT_STATUS_MAX_AGE_S", DEFAULTS["SIGREPORT_STATUS_MAX_AGE_S"]):
        return True, util, "status_stale"
    limit = _int_cfg(cfg, "SIGREPORT_MAX_CH_UTIL", DEFAULTS["SIGREPORT_MAX_CH_UTIL"])
    return (util >= limit), util, ("busy" if util >= limit else "quiet")


_NODE_CACHE = {"mtime": None, "by_byte": {}}


def resolve_relay(relay_byte):
    """The short name of the node that last relayed a packet, or None.

    A relay is identified by ONE BYTE of its node number (`relay_node`), so this can be
    ambiguous by construction. It returns a name only when EXACTLY ONE known node matches:
    two candidates means we do not know, and naming a guess on a public channel is worse than
    saying nothing. It is also silent about a byte it cannot place at all -- a node Cal has
    never heard of can share a last byte with one it has, so a single match is strong evidence
    rather than proof, and the reply degrades to a bare hop count when it fails.

    Reads the bridge's nodes.json, cached on mtime. Every failure is quiet: this decorates a
    report, and a decoration must never be able to stop one being sent.
    """
    if relay_byte is None:
        return None
    try:
        m = os.path.getmtime(NODES)
    except OSError:
        return None
    if _NODE_CACHE["mtime"] != m:
        by_byte = {}
        try:
            with open(NODES) as f:
                data = json.load(f)
            for n in (data.get("nodes") or []):
                nid = (n or {}).get("id")
                if not isinstance(nid, str) or not nid.startswith("!"):
                    continue
                try:
                    num = int(nid[1:], 16)
                except ValueError:
                    continue
                by_byte.setdefault(num & 0xFF, []).append(n.get("short"))
        except Exception:                                      # noqa: BLE001
            return None
        _NODE_CACHE.update({"mtime": m, "by_byte": by_byte})
    hits = _NODE_CACHE["by_byte"].get(int(relay_byte), [])
    if len(hits) != 1:
        return None
    return sigreport.clean_name(hits[0])


_SHORT_CACHE = {"mtime": None, "by_id": {}}


def sender_short(node_id, path=None):
    """A sender's short name from the bridge's nodes.json, or None. Only a name that passes
    sigreport.clean_name (rejects, never repairs) is returned, because it goes on air. Every
    failure is quiet: the name decorates a reply and must never stop one."""
    if not isinstance(node_id, str):
        return None
    p = path or NODES
    try:
        m = os.path.getmtime(p)
    except OSError:
        return None
    if path is not None or _SHORT_CACHE["mtime"] != m:
        by_id = {}
        try:
            with open(p) as f:
                data = json.load(f)
            for n in (data.get("nodes") or []):
                nid = (n or {}).get("id")
                if isinstance(nid, str):
                    by_id[nid] = n.get("short")
        except Exception:                                      # noqa: BLE001
            return None
        if path is not None:
            return sigreport.clean_name(by_id.get(node_id))
        _SHORT_CACHE.update({"mtime": m, "by_id": by_id})
    return sigreport.clean_name(_SHORT_CACHE["by_id"].get(node_id))


def own_packet_ids(path=None):
    """Packet ids of everything Cal has transmitted, from the bridge's sent log. None when the
    log cannot be read -- unknown, not empty, so the reply gate below fails closed."""
    ids = set()
    try:
        with open(path or SENT_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    pid = json.loads(line).get("packet_id")
                except (ValueError, AttributeError):
                    continue
                if isinstance(pid, int) and not isinstance(pid, bool):
                    ids.add(pid)
    except OSError:
        return None
    return ids


def presence_packet_ids(path=None):
    """Packet ids of Cal's presence broadcasts (the radio check). None when the sent log cannot
    be read, so the check-in gate fails closed exactly like own_packet_ids."""
    ids = set()
    try:
        with open(path or SENT_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                pid = j.get("packet_id") if isinstance(j, dict) else None
                if j.get("source") == "presence" and isinstance(pid, int) and not isinstance(pid, bool):
                    ids.add(pid)
    except OSError:
        return None
    return ids


def plan_sigreport(cfg, st, rec, ours, ts=None, forced=False, own_ids=None, presence_ids=None):
    """Decide whether a range/signal test gets a measured signal report.

    Same contract as plan_greeting: pure, returns (should, reason, dest, ch, text, gates),
    mutates nothing, and re-checks every gate it cannot inherit rather than trusting the
    ladder that called it.

    Mounted at TWO sites — the doer ladder for allowed senders and the off-list branch for
    everyone else — so this function is the single place the decision is made. Two mount
    points and one decision, rather than two decisions that drift.
    """
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    # MASTER KILL SWITCH FIRST (2026-09-24, Dean's call): RESPONDER_ENABLED=false means Cal
    # transmits nothing on his own -- no reply, no signal report, no greeting, no probe. This
    # path used to answer with the switch off, because it has its own flag and ran before it.
    if not mark("responder_enabled", str(cfg.get("RESPONDER_ENABLED", "false")).lower() == "true"):
        return False, "disabled", None, ch, None, gates, None
    if not mark("sigreport_enabled", cfg.get("SIGREPORT_ENABLED", "false").lower() == "true"):
        return False, "sigreport_disabled", None, ch, None, gates, None
    if not mark("not_self", sender != ours):
        return False, "self", None, ch, None, gates, None
    # A TAPBACK IS NOT A TEST, for the same reason it is not a greeting: `reaction` is the
    # sending client's own flag, and a 👍 on somebody's range test is not a range test. Absent
    # reads as a real message (older records predate the field); anything that is not None or
    # False refuses, so a hand-edited "reaction": "true" fails the safe way.
    if not mark("not_a_reaction", rec.get("reaction") in (None, False)):
        return False, "sigreport_is_reaction", None, ch, None, gates, None
    # A REPLY TO SOMEONE ELSE'S MESSAGE IS THEIR EXCHANGE (2026-09-25). "Got you downtown KC at
    # 3 hops." was a reply to another node's "Test", and Cal answered it with his own numbers --
    # twice in one day. The firmware says who a message answers, so this is read, not guessed:
    # a reply is Cal's to answer only when it replies to a packet Cal sent. `own_ids` comes from
    # the caller (this function does no I/O); None means the sent log was unreadable, and an
    # unknown owner is not permission. A message that replies to nothing is unaffected.
    rt = rec.get("reply_to")
    # EXCEPT a report inside a test exchange (2026-11-26, Dean's ruling): "Received in OP" in
    # reply to someone's "Test" gets Cal's measurement of that packet. Broadcast only, its own
    # flag, report-shaped words only (sigreport.test_exchange); every later gate still applies.
    # Never when the message names Cal (the ladders answer that, review 2026-11-26), never for a
    # reply to anything Cal sent (an auto-responder answering Cal's own report would loop), and
    # never when the sent log is unreadable (an unknown owner is not permission).
    trig = (cfg.get("TRIGGER_WORD") or "cal").strip()
    tx_flag = (str(cfg.get("SIGREPORT_TEST_EXCHANGE_ENABLED", "false")).lower() == "true"
               and rec.get("to") in ("^all", None) and own_ids is not None
               and not (trig and re.search(r"\b%s\b" % re.escape(trig), rec.get("text") or "", re.I)))
    tx = False
    if rt and not (own_ids is not None and rt in own_ids):
        tx = tx_flag and sigreport.test_exchange(rec.get("text", ""), is_reply=True)
        if tx:
            mark("test_exchange_reply", True)       # the trace names the exception, not a pass
        else:
            mark("reply_not_to_other_station", False)
            return False, "sigreport_reply_to_other_station", None, ch, None, gates, None
    elif rt:
        mark("reply_not_to_other_station", True)
    # `forced` is s1route's rescue of an ADDRESSED message the shape rule missing ("Cal, hows the
    # link holding up?"). It replaces this one gate and no other: measurements, the quiet channel,
    # the per-sender cooldown and the daily budget below are still checked, and the trace names
    # which of the two decided it.
    checkin = False
    if forced:
        m = {"index": None}
        mark("is_a_test_routed", True)
        # The shape gate also refused messages about OTHER stations. Replacing it must not drop
        # that: "871c I hear you in Lee's Summit" is sigreport's own documented refusal, and the
        # review got it answered through this path. s1route's other_station guard asks the same
        # question semantically; this is the literal backstop.
        if not mark("names_no_other_node", not sigreport.names_other_node(rec.get("text", ""))):
            return False, "sigreport_names_other_node", None, ch, None, gates, None
        # And the closed-vocabulary wall (review 2026-09-24): the model guard barely separates
        # third-party asks from self asks on the live scorer (0.57 vs 0.53), and no list of what
        # a third party looks like could be finished. Every word must be link-question vocabulary.
        if not mark("own_link_only", sigreport.own_link_only(rec.get("text", ""))):
            return False, "sigreport_not_own_link", None, ch, None, gates, None
    else:
        m = sigreport.match(rec.get("text", ""), trigger=cfg.get("TRIGGER_WORD", "cal"))
        # A REPLY TO CAL'S OWN RADIO CHECK (2026-10-17) replaces the shape gate, the way `forced`
        # does: "Copy in Olathe" answered the presence broadcast and was refused as not a test.
        # Its own flag, presence ids only (a reply to a signal report or a greeting is not a
        # check-in), the words must read as an acknowledgement, and one per sender per cooldown.
        # Every gate below still applies. The trace names which of the two decided it.
        checkin = bool(m is None and rt and presence_ids is not None and rt in presence_ids
                   and str(cfg.get("CHECKIN_REPLY_ENABLED", "false")).lower() == "true")
        if checkin:
            mark("replies_to_radio_check", True)
            if not mark("checkin_is_ack", sigreport.checkin_ack(rec.get("text", ""))):
                return False, "checkin_not_ack", None, ch, None, gates, None
            lastc = (st.get("checkin_per_sender") or {}).get(sender, 0)
            if not mark("checkin_cooldown", ts - lastc >= _int_cfg(cfg, "CHECKIN_SENDER_COOLDOWN_S",
                                                                   DEFAULTS["CHECKIN_SENDER_COOLDOWN_S"])):
                return False, "checkin_sender_cooldown", None, ch, None, gates, None
            m = {"index": None}
        elif m is None and (tx or (tx_flag and not rt
                                   and sigreport.test_exchange(rec.get("text", "")))):
            # A report inside a test exchange (see the reply gate above), replied or not:
            # "87b3 1 hop", "Received in OP". Replaces the shape gate only.
            mark("test_exchange_report", True)
            m = {"index": None}
        elif m is None and _private_link_ask(cfg, rec, ours):
            # A DM or Cal's-channel question about the sender's own link (sigreport.private_link_ask).
            # Replaces the shape gate only; every gate below still applies.
            mark("private_link_ask", True)
            m = {"index": None}
        elif not mark("is_a_test", m is not None):
            return False, "not_a_test", None, ch, None, gates, None
    # THE REPORT IS BUILT BEFORE THE BUDGET IS CHECKED, and that order matters: a record with
    # no measurements must cost nothing. Spending a daily slot to discover there was nothing
    # to say would let a stream of unmeasured packets exhaust the budget in silence.
    # The index rides from the MATCH into the REPORT. It has to be threaded explicitly because
    # this path calls match() and report() separately, where sigreport.try_answer() joins them
    # for callers that want one call. That difference cost a live defect on 2026-08-23: the
    # echo was written, evaluated through try_answer, and green — while the only code that
    # actually transmits went through the two-call path and dropped it. A guard that ships is
    # the only kind that counts, so eval_sigreport now grades THIS function, not just the
    # convenience wrapper.
    text, meta = sigreport.report(rec, max_chars=_int_cfg(cfg, "SIGREPORT_MAX_CHARS",
                                                         DEFAULTS["SIGREPORT_MAX_CHARS"]),
                                  index=m.get("index"),
                                  relay_name=resolve_relay(rec.get("relay_byte")),
                                  place=cfg.get("SIGREPORT_PLACE", DEFAULTS["SIGREPORT_PLACE"]))
    if not mark("has_measurements", text is not None):
        return False, "sigreport_" + (meta.get("refused") or "nothing_measured"), None, ch, None, gates, None
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return False, "sigreport_channel_" + why, None, ch, None, gates, None
    last = (st.get("sig_per_sender") or {}).get(sender, 0)
    if not mark("sender_cooldown", ts - last >= _int_cfg(cfg, "SIGREPORT_SENDER_COOLDOWN_S",
                                                         DEFAULTS["SIGREPORT_SENDER_COOLDOWN_S"])):
        return False, "sigreport_sender_cooldown", None, ch, None, gates, None
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    used = (st.get("sig_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "SIGREPORT_MAX_PER_DAY",
                                                DEFAULTS["SIGREPORT_MAX_PER_DAY"])):
        return False, "sigreport_budget_spent", None, ch, None, gates, None
    # The report goes back where the test was sent. A test on the open channel is a public
    # question and its answer is useful to everyone listening; a DM test gets a DM.
    dest = sender if rec.get("to") not in ("^all", None) else "^all"
    if checkin:
        meta["checkin"] = True
    # meta rides out as a 7th element so the public trace can say what was MEASURED rather than
    # describing a mechanism. Appended, never inserted: the first six positions are pinned by
    # eval_sigreport and by the call site.
    return True, "sigreport", dest, ch, text, gates, meta


def _private_link_ask(cfg, rec, ours):
    """SIGREPORT_PRIVATE_ASK_ENABLED, and the record is private (a DM to Cal, or Cal's own
    channel), and the text asks about the sender's link. Private is read from the packet."""
    if str(cfg.get("SIGREPORT_PRIVATE_ASK_ENABLED", "false")).lower() != "true":
        return False
    calch = cal_channel(cfg)
    # Channel 0 is the primary channel every stock node shares; it is never private, whatever
    # CAL_CHANNEL says.
    private = rec.get("to") == ours or (calch > 0 and rec.get("channel") == calch
                                        and rec.get("to") in ("^all", None))
    return private and sigreport.private_link_ask(rec.get("text", ""))


def commit_sigreport(st, sender, ts=None, checkin=False):
    """Spend the budget. Separate from plan_sigreport so a send that fails costs nothing."""
    ts = time.time() if ts is None else ts
    st.setdefault("sig_per_sender", {})[sender] = ts
    if checkin:     # bounded by node count, like sig_per_sender
        st.setdefault("checkin_per_sender", {})[sender] = ts
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    st.setdefault("sig_day", {})[day] = (st.get("sig_day") or {}).get(day, 0) + 1
    # Keep the day map from growing without bound; the cooldown map is bounded by node count.
    for d in [k for k in st["sig_day"] if k < day][:-6]:
        st["sig_day"].pop(d, None)


def _holiday_today(cfg, ts):
    """The operator's local date for holiday purposes, or None if the zone is unusable."""
    try:
        return datetime.fromtimestamp(ts, ZoneInfo(str(cfg.get("HOLIDAY_TZ", DEFAULTS["HOLIDAY_TZ"])))).date()
    except Exception:
        return None


def plan_holiday(cfg, st, rec, ours, ts=None, own_ids=None, draw=None):
    """A holiday wish on the channel gets the wish back with a sourced fact (2026-11-26, Dean).

    Same contract as plan_sigreport: returns (should, reason, dest, ch, text, gates, meta) and
    mutates nothing in `st`. Its ONE side effect is drawing a fact from the no-repeat deck
    (holidays.draw, injectable): a fact drawn for a reply that then fails to send is skipped,
    the quiet direction. Mounted ahead of the ladders, so an allow-listed node's "Happy
    Thanksgiving" gets the fact rather than a model's improvisation."""
    import usholidays as _hol
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    def no(reason):
        return False, reason, None, ch, None, gates, None

    if not mark("responder_enabled", str(cfg.get("RESPONDER_ENABLED", "false")).lower() == "true"):
        return no("disabled")
    if not mark("holiday_reply_enabled",
                str(cfg.get("HOLIDAY_REPLY_ENABLED", "false")).lower() == "true"):
        return no("holiday_disabled")
    if not mark("not_self", sender != ours):
        return no("self")
    if not mark("not_a_reaction", rec.get("reaction") in (None, False)):
        return no("holiday_is_reaction")
    # A wish is a public act and the answer belongs where it was said, like the greeting ack.
    if not mark("broadcast", rec.get("to") in ("^all", None)):
        return no("holiday_not_broadcast")
    # A wish inside somebody else's exchange is theirs. A reply to Cal (the announcement) is Cal's.
    rt = rec.get("reply_to")
    if rt and not mark("reply_not_to_other_station", own_ids is not None and rt in own_ids):
        return no("holiday_reply_to_other_station")
    today = _holiday_today(cfg, ts)
    if not mark("timezone", today is not None):
        return no("holiday_bad_timezone")
    m = _hol.match_wish(rec.get("text", ""), today)
    if not mark("holiday_wish", m is not None):
        return no("not_a_holiday_wish")
    key, opener = m
    day = today.isoformat()
    if not mark("sender_once_a_day", (st.get("holiday_per_sender") or {}).get(sender) != day):
        return no("holiday_sender_today")
    used = (st.get("holiday_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "HOLIDAY_MAX_PER_DAY", DEFAULTS["HOLIDAY_MAX_PER_DAY"])):
        return no("holiday_budget_spent")
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return no("holiday_channel_" + why)
    try:
        fact = (draw or _hol.draw)(key)
    except Exception:
        fact = None                  # a broken deck is silence, never a dropped record
    text = _hol.reply_text(key, fact, opener) if fact else None
    if not mark("has_fact", text is not None):
        return no("holiday_no_fact")
    dest = "^all"
    return True, "holiday", dest, ch, text, gates, {"holiday": key, "day": day}


def _wish_gates(cfg, rec, ours, own_ids, flag, gates, no):
    """The gates every scheduled-topic reply shares with plan_holiday: master switch, own flag,
    not self, not a reaction, broadcast, not inside another station's exchange. None = passed."""
    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok
    if not mark("responder_enabled", str(cfg.get("RESPONDER_ENABLED", "false")).lower() == "true"):
        return no("disabled")
    if not mark(flag.lower(), str(cfg.get(flag, "false")).lower() == "true"):
        return no(flag.lower().replace("_enabled", "_disabled"))
    if not mark("not_self", rec.get("from") != ours):
        return no("self")
    if not mark("not_a_reaction", rec.get("reaction") in (None, False)):
        return no("is_reaction")
    if not mark("broadcast", rec.get("to") in ("^all", None)):
        return no("not_broadcast")
    rt = rec.get("reply_to")
    if rt and not mark("reply_not_to_other_station", own_ids is not None and rt in own_ids):
        return no("reply_to_other_station")
    return None


def plan_friday(cfg, st, rec, ours, ts=None, own_ids=None, weekend=None):
    """"Happy Friday" on a Friday gets the wish back with the weekend forecast (2026-12-04).
    Same contract as plan_holiday. `weekend` (friday.weekend, injectable) is the only side
    effect: a cached NWS fetch. No forecast, no reply."""
    import friday as _fri
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    def no(reason):
        return False, reason, None, ch, None, gates, None

    r = _wish_gates(cfg, rec, ours, own_ids, "FRIDAY_REPLY_ENABLED", gates, no)
    if r:
        return r
    today = _holiday_today(cfg, ts)
    if not mark("timezone", today is not None):
        return no("friday_bad_timezone")
    open_ = _fri.match_wish(rec.get("text", ""), today)
    if not mark("friday_wish", open_ is not None):
        return no("not_a_friday_wish")
    day = today.isoformat()
    if not mark("sender_once_a_day", (st.get("friday_per_sender") or {}).get(sender) != day):
        return no("friday_sender_today")
    used = (st.get("friday_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "FRIDAY_MAX_PER_DAY", DEFAULTS["FRIDAY_MAX_PER_DAY"])):
        return no("friday_budget_spent")
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return no("friday_channel_" + why)
    try:
        wx = (weekend or _fri.weekend)(cfg)
    except Exception:
        wx = None
    text = _fri.reply_text(open_, wx)
    if not mark("has_forecast", text is not None):
        return no("friday_no_forecast")
    return True, "friday", "^all", ch, text, gates, {"day": day}


def commit_friday(st, sender, day):
    st.setdefault("friday_per_sender", {})[sender] = day
    d = st.setdefault("friday_day", {})
    d[day] = d.get(day, 0) + 1
    for k in [k for k in d if k < day]:
        del d[k]
    fp = st["friday_per_sender"]
    for s_ in [s_ for s_, v in fp.items() if v < day]:
        del fp[s_]


def plan_chiefs(cfg, st, rec, ours, ts=None, own_ids=None, state=None):
    """"chiefs game?" / "go chiefs" gets the live score, the last result or the next game
    (2026-12-04), from chiefs-state.json -- never a fetch. Same contract as plan_holiday. In a
    game a cheer is silent: the score posts already say it."""
    import chiefs as _chf
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    def no(reason):
        return False, reason, None, ch, None, gates, None

    r = _wish_gates(cfg, rec, ours, own_ids, "CHIEFS_REPLY_ENABLED", gates, no)
    if r:
        return r
    kind = _chf.match_ask(rec.get("text", ""))
    if not mark("chiefs_ask", kind is not None):
        return no("not_a_chiefs_ask")
    today = _holiday_today(cfg, ts)
    if not mark("timezone", today is not None):
        return no("chiefs_bad_timezone")
    day = today.isoformat()
    last = (st.get("chiefs_per_sender") or {}).get(sender)
    gap = _int_cfg(cfg, "CHIEFS_SENDER_GAP_S", DEFAULTS["CHIEFS_SENDER_GAP_S"])
    if not mark("sender_gap", not (isinstance(last, (int, float)) and 0 <= ts - last < gap)):
        return no("chiefs_sender_recent")
    used = (st.get("chiefs_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "CHIEFS_MAX_PER_DAY", DEFAULTS["CHIEFS_MAX_PER_DAY"])):
        return no("chiefs_budget_spent")
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return no("chiefs_channel_" + why)
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(str(cfg.get("HOLIDAY_TZ", DEFAULTS["HOLIDAY_TZ"])))
        stt = state if state is not None else _chf.load_state(os.path.join(BASE, "chiefs-state.json"))
        text = _chf.answer(stt, ts, tz, cheer=(kind == "cheer"))
    except Exception:
        text = None
    if not mark("has_answer", text is not None):
        return no("chiefs_nothing_to_say")
    return True, "chiefs", "^all", ch, text, gates, {"day": day, "kind": kind}


def commit_chiefs(st, sender, day, ts=None):
    ts = time.time() if ts is None else ts
    st.setdefault("chiefs_per_sender", {})[sender] = ts
    d = st.setdefault("chiefs_day", {})
    d[day] = d.get(day, 0) + 1
    for k in [k for k in d if k < day]:
        del d[k]
    cp = st["chiefs_per_sender"]
    for s_ in [s_ for s_, v in cp.items() if not isinstance(v, (int, float)) or ts - v > 86400]:
        del cp[s_]


def plan_thanks(cfg, st, rec, ours, ts=None, own_ids=None, name_of=None):
    """A thank-you said to Cal gets a fixed line back (thanks.py, 2026-12-10). Same contract as
    plan_holiday. "Said to Cal" is the firmware's reply_to against Cal's sent ids, or the text
    naming Cal; a broadcast thanks with neither belongs to someone else. `name_of` (default
    sender_short) is injectable; no name, the anonymous line."""
    import thanks as _thx
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    def no(reason):
        return False, reason, None, ch, None, gates, None

    r = _wish_gates(cfg, rec, ours, own_ids, "THANKS_REPLY_ENABLED", gates, no)
    if r:
        return r
    # A packet id is an int; True == 1 and 111.0 == 111 in Python, so anything else is not a
    # reply to Cal however it compares (review 2026-12-10).
    rt = rec.get("reply_to")
    to_cal = (isinstance(rt, int) and not isinstance(rt, bool) and rt != 0
              and own_ids is not None and rt in own_ids)
    kind = _thx.match(rec.get("text", ""), reply_to_cal=to_cal)
    if not mark("thanks_to_cal", kind is not None):
        return no("not_thanks_to_cal")
    today = _holiday_today(cfg, ts)
    if not mark("timezone", today is not None):
        return no("thanks_bad_timezone")
    day = today.isoformat()
    # State is read defensively: a corrupt state file must refuse, never raise. A count that is
    # not a plain non-negative int reads as the cap spent (fail closed).
    per = st.get("thanks_per_sender")
    per = per if isinstance(per, dict) else {}
    if not mark("sender_once_a_day", per.get(sender) != day):
        return no("thanks_sender_today")
    dd = st.get("thanks_day")
    used = (dd if isinstance(dd, dict) else {}).get(day, 0)
    cap = _int_cfg(cfg, "THANKS_MAX_PER_DAY", DEFAULTS["THANKS_MAX_PER_DAY"])
    ok_used = isinstance(used, int) and not isinstance(used, bool) and used >= 0
    if not mark("daily_budget", ok_used and used < cap):
        return no("thanks_budget_spent")
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return no("thanks_channel_" + why)
    try:
        name = (name_of or sender_short)(sender)
    except Exception:                                          # noqa: BLE001
        name = None
    text = _thx.reply_text(kind, name, st.get("thanks_turn", 0))
    if not mark("has_line", text is not None):
        return no("thanks_no_line")
    return True, "thanks", "^all", ch, text, gates, {"day": day, "kind": kind}


def commit_thanks(st, sender, day):
    """Spend the budget and advance the rotation. Separate so a send that fails costs nothing.

    NEVER RAISES on corrupt state: this runs AFTER the reply is enqueued, so an exception here
    would leave an on-air reply with no decision record and a budget half-spent (review
    2026-12-10). Anything malformed is repaired to the shape this writes."""
    tp = st.get("thanks_per_sender")
    tp = {k: v for k, v in tp.items() if isinstance(v, str) and v >= day} if isinstance(tp, dict) else {}
    tp[sender] = day
    st["thanks_per_sender"] = tp
    d = st.get("thanks_day")
    n = d.get(day) if isinstance(d, dict) else None
    n = n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 0
    st["thanks_day"] = {day: n + 1}
    t = st.get("thanks_turn", 0)
    st["thanks_turn"] = (t if isinstance(t, int) and not isinstance(t, bool) and t >= 0 else 0) + 1


def commit_holiday(st, sender, day):
    """Spend the budget. Separate from plan_holiday so a send that fails costs nothing."""
    st.setdefault("holiday_per_sender", {})[sender] = day
    d = st.setdefault("holiday_day", {})
    d[day] = d.get(day, 0) + 1
    for k in [k for k in d if k < day]:
        del d[k]
    # bounded: one entry per sender, and only today's matter
    hp = st["holiday_per_sender"]
    for s in [s for s, v in hp.items() if v < day]:
        del hp[s]


def commit_greeting(st, sender, ts=None):
    """Spend the budget. Separate from plan_greeting so a send that fails costs nothing."""
    ts = time.time() if ts is None else ts
    st.setdefault("greet_per_sender", {})[sender] = ts
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    d = st.setdefault("greet_day", {})
    d[day] = d.get(day, 0) + 1
    for k in [k for k in d if k < day]:      # keep the counter from growing without bound
        del d[k]


# The only capabilities a stranger can reach. Each answers from Python alone, works with no
# internet, and has no model anywhere in its path. Weather is NOT here: its reply is narrated by a
# model. Nor is the router: it runs a model. Widening this tuple is a decision, not a refactor.
STRANGER_CAPS = ("calc", "sunmoon", "kb", "capabilities")


def plan_stranger(cfg, st, rec, ours, ts=None, plan_fn=None):
    """(should, reason, dest, ch, text, gates, capability) for an OFF-LIST sender.

    Pure, like plan_sigreport: decides, mutates nothing. The ladder runs on a COPY of the config
    with every path that could reach a model or the network switched off, so what comes back can
    only be a fixed reply from calc, sun/moon or the capability list -- and the capability list
    is then composed from that same copy, so it never offers a stranger what he cannot have.
    Anything else -- a model answer, a clarifying question, a refusal from another doer -- is
    silence, and the greeting ack gets its turn."""
    ts = time.time() if ts is None else ts
    ch = rec.get("channel", 0)
    sender = rec.get("from")
    text = rec.get("text", "")
    gates = []

    def mark(name, ok):
        gates.append({"gate": name, "pass": bool(ok)})
        return ok

    def no(reason):
        return False, reason, None, ch, None, gates, None
    if not mark("responder_enabled", str(cfg.get("RESPONDER_ENABLED", "false")).lower() == "true"):
        return no("disabled")
    if not mark("stranger_enabled", str(cfg.get("STRANGER_DOERS_ENABLED", "false")).lower() == "true"):
        return no("stranger_disabled")
    if not mark("not_self", sender != ours):
        return no("self")
    if not mark("not_a_reaction", rec.get("reaction") in (None, False)):
        return no("stranger_is_reaction")
    if not isinstance(text, str) or not text.strip():
        mark("addressed", False)
        return no("stranger_empty")
    to = rec.get("to")
    is_dm = to == ours
    trig = (cfg.get("TRIGGER_WORD") or "").strip()
    named = bool(trig) and re.search(r"\b" + re.escape(trig) + r"\b", text, re.I) is not None
    # Addressed means said to Cal: his name, or a DM. No conversation window and no channel rule
    # for strangers -- a stranger on Cal's own PSK channel is not a case to design for.
    if not mark("addressed", is_dm or (named and to in ("^all", None))):
        return no("stranger_not_addressed")
    safe = dict(cfg)
    safe.update({"WEATHER_ENABLED": "false", "S1_ROUTE_ENABLED": "false",
                 "CLARIFY_FOLLOWUP_ENABLED": "false"})
    plan = (plan_fn or plan_response)(safe, sender, text)
    cap = plan.get("capability")
    reply = plan.get("fixed_reply")
    if not mark("offline_capability", plan.get("mode") == "fixed" and cap in STRANGER_CAPS
                and isinstance(reply, str) and bool(reply.strip())
                and not plan.get("clarify_pending") and not plan.get("flagged")):
        return no("stranger_no_offline_answer")
    # Sun and moon are computed for THIS station's sky. "Sunrise in Paris" would get ours, so a
    # sky question that names somewhere else is not answered for a stranger (review 2026-09-24).
    if not mark("here_only", not (cap == "sunmoon" and re.search(r"\b(?:in|at|for|over)\s+[A-Z]", text))):
        return no("stranger_sunmoon_elsewhere")
    try:
        ch = int(ch)
    except (TypeError, ValueError):
        mark("channel_valid", False)
        return no("stranger_bad_channel")
    busy, util, why = channel_busy(cfg, ts=ts)
    if not mark("channel_quiet", not busy):
        return no("stranger_channel_" + why)
    last = (st.get("stranger_per_sender") or {}).get(sender, 0)
    if not mark("sender_cooldown", ts - last >= _int_cfg(cfg, "STRANGER_SENDER_COOLDOWN_S",
                                                         DEFAULTS["STRANGER_SENDER_COOLDOWN_S"])):
        return no("stranger_sender_cooldown")
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    used = (st.get("stranger_day") or {}).get(day, 0)
    if not mark("daily_budget", used < _int_cfg(cfg, "STRANGER_MAX_PER_DAY",
                                                DEFAULTS["STRANGER_MAX_PER_DAY"])):
        return no("stranger_budget_spent")
    # The answer goes back where the question came from: a public question gets a public answer
    # (it is useful to everyone listening), a DM gets a DM.
    dest = sender if is_dm else "^all"
    # Through the same cleaner as every other reply, so a stranger gets exactly the bytes an
    # allow-listed sender would.
    return True, "stranger_" + cap, dest, ch, clean_reply(reply.strip(), cap=180), gates, cap


def commit_stranger(st, sender, ts=None):
    """Spend the budget. Separate from plan_stranger so a send that fails costs nothing."""
    ts = time.time() if ts is None else ts
    st.setdefault("stranger_per_sender", {})[sender] = ts
    day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
    d = st.setdefault("stranger_day", {})
    d[day] = d.get(day, 0) + 1
    for k in [k for k in d if k < day]:
        del d[k]
    # Bound the cooldown map: a spoofer minting ids must not grow the state file without limit.
    per = st["stranger_per_sender"]
    if len(per) > 500:
        for k in sorted(per, key=per.get)[:len(per) - 500]:
            del per[k]


def send_s1_sigreport(st, rec, d, sig, new_off, enqueue_fn=None, record=None, save=None):
    """The main loop's send for a Jev-routed signal report, pulled out so the eval can drive it.
    Queues the text, SPENDS the budget, records the decision under the packet's own trace and
    advances the offset. The caller must `continue` -- the eval checks the loop does -- or the
    same message would also go to the model."""
    enqueue_fn = enqueue_fn or enqueue
    record = record or record_decision
    save = save or save_state
    (s_ok, s_reason, s_dest, s_ch, s_text, s_gates, s_meta) = sig
    enqueue_fn(s_text, s_dest, s_ch)
    commit_sigreport(st, rec.get("from"))
    save(st)
    d["sigreport_gates"] = s_gates
    d.update({"matched": True, "reason": s_reason, "reply": s_text, "dest": s_dest,
              "capability": "sigreport", "prompt_kind": "fixed", "gen_status": "fixed_sigreport",
              "sigreport": s_meta})
    log(f"SIGREPORT(s1) {rec.get('from')} -> {s_dest}: {s_text!r}")
    record(d)
    st["inbox_offset"] = new_off
    save(st)
    return True


def plan_s1_rescue(cfg, st, rec, ours, plan, replan, classify=None, fallback_classify=None):
    """s1route's one mount point: (plan, sig, trace). PURE apart from the classify call, which
    is injectable, so the whole decision is offline-testable like plan_response.

    Runs AFTER the ladder. If the ladder claimed the message, or it is a private DM, or it was
    flagged, nothing is asked (s1route.eligible). Otherwise Jev's route is acted on only when it
    clears S1_MIN_CONF and names a doer that can still refuse:
      weather / caps -> `replan(hint)` re-runs plan_response with route_hint, so the doer's own
                        guards decide; if the doer declines (flag off), the original plan stands.
      sigreport      -> plan_sigreport(forced=True): every gate but the shape rule still applies.
    Anything else -- below threshold, conversation, greeting, calc, an error -- returns the plan
    untouched, which is exactly today's behaviour. `trace` is None only when the flag is off.
    """
    calch = cal_channel(cfg)
    private = rec.get("to") not in ("^all", None) or (calch is not None
                                                     and rec.get("channel") == calch)
    ok, why = s1route.eligible(cfg, plan, private=private)
    if why == "s1_disabled":
        return plan, None, None
    if not ok:
        return plan, None, {"asked": False, "reason": why}
    res = s1route.consult(cfg, plan["clean"], private=private, primary=classify,
                          fallback=fallback_classify)
    act = s1route.decide(cfg, res)
    rnd = lambda v: round(v, 3) if isinstance(v, float) else v
    trace = {"asked": True, "backend": res.get("backend"), "route": res.get("route"),
             "conf": rnd(res.get("conf")),
             "weather_now": rnd(res.get("weather_now")),
             "other_station": rnd(res.get("other_station")),
             "model": res.get("model"), "ms": res.get("ms"), "error": res.get("error"),
             "acted": None}
    if res.get("fallback_from"):
        # The message LEFT THE HOUSE for this answer; the trace says so and says why.
        trace["fallback_from"] = res["fallback_from"]
    if act in ("weather", "caps"):
        p2 = replan(act)
        if p2.get("capability") is not None:
            trace["acted"] = act
            # The doer that ANSWERED, which is not always the one Jev named: the weather branch
            # hands "is it hotter than 12*8 out" to calc through the collision guard. The trace
            # must name what ran, not what was predicted.
            trace["answered_by"] = p2["capability"]
            return p2, None, trace
        trace["declined"] = "doer_declined"
        return plan, None, trace
    if act == "sigreport":
        sig = plan_sigreport(cfg, st, rec, ours, forced=True, own_ids=own_packet_ids())
        trace["sigreport_gates"] = sig[5]
        if sig[0]:
            trace["acted"] = "sigreport"
            trace["answered_by"] = "sigreport"
            return plan, sig, trace
        trace["declined"] = sig[1]
    return plan, None, trace


def read_new(st):
    """Yield (record_or_None, new_offset) for each complete line since the persisted
    offset. Advances only past complete (newline-terminated) lines — a partial trailing
    line is left for the next pass. On first run (offset None) starts at EOF (skip backlog).
    The CALLER persists new_offset after handling each record, so a failure loses at most
    one record, never a batch."""
    if not os.path.exists(INBOX):
        return
    size = os.path.getsize(INBOX)
    off = st.get("inbox_offset")
    if off is None or off > size:      # first run, or file rotated/truncated
        st["inbox_offset"] = size
        save_state(st)
        return
    if off == size:
        return
    with open(INBOX, "rb") as f:
        f.seek(off)
        data = f.read()
    last_nl = data.rfind(b"\n")
    if last_nl == -1:                  # no complete line yet
        return
    pos = off
    for raw in data[:last_nl + 1].splitlines(keepends=True):
        pos += len(raw)
        line = raw.strip()
        if not line:
            yield None, pos
            continue
        try:
            yield json.loads(line.decode("utf-8", "replace")), pos
        except Exception:
            yield None, pos           # skip malformed but advance past it


def main():
    os.makedirs(OUTBOX, exist_ok=True)

    lf = open(LOCK, "w")              # single-instance guard (mirrors the bridge)
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another responder holds the lock; exiting")
        sys.exit(0)
    lf.write(str(os.getpid()))
    lf.flush()

    st = load_state()
    last_trim = time.time()
    log("cal-mesh responder starting")
    log(f"our node: {our_id()}")
    while True:
        try:
            cfg = load_config()
            ours = our_id()
            if time.time() - last_trim > 300:
                trim_file(DECISIONS, 5000)
                last_trim = time.time()
            for rec, new_off in read_new(st):
                try:
                    if rec is not None:
                        gates = []
                        should, reason, dest, ch = evaluate(cfg, st, rec, ours, trace=gates)
                        # `channel` rides along because `to` alone cannot separate the streams:
                        # a message on Cal's own PSK'd channel is addressed ^all exactly like one
                        # on the public channel, so the distiller counted them as one population
                        # the moment the private channel was armed.
                        # The packet id rides along so the dashboard can bind this decision
                        # to the message it was made about EXACTLY. Without it the only join
                        # available is sender + text + a timestamp window, under which two
                        # identical messages from one node are indistinguishable -- and an
                        # inbox record whose decision was trimmed away could be shown a
                        # neighbour's ladder as if it were its own.
                        d = {"ts": now(), "id": rec.get("id"),
                             "from": rec.get("from"), "to": rec.get("to"),
                             "channel": rec.get("channel", 0),
                             "text": rec.get("text", ""), "matched": should,
                             "reason": reason, "reply": None, "gates": gates}
                        # SIGREPORT sits AHEAD of both ladders, and it is the only doer that
                        # does. Every other capability answers a question the sender chose to
                        # ask Cal; a range test is addressed to whoever can hear it, so the
                        # allow list — which exists to gate GENERATED prose — is the wrong
                        # question to ask about it. One mount point rather than two (a doer
                        # branch for Dean and an off-list branch for strangers) because two
                        # branches are two decisions, and they drift.
                        #
                        # Pre-empting the ladders is safe only because the matcher is narrow,
                        # and that is a MEASUREMENT, not a hope: replayed over all 112 real
                        # inbound messages it fires 9 times, every one of them an actual test,
                        # and collides with calc, weather, sun/moon, capabilities and the
                        # greeting ack zero times. Re-run that replay before widening it.
                        (s_ok, s_reason, s_dest, s_ch, s_text,
                         s_gates, s_meta) = plan_sigreport(cfg, st, rec, ours,
                                                           own_ids=own_packet_ids(),
                                                           presence_ids=presence_packet_ids())
                        # Recorded only when the doer is ON (its own flag passed): the kill
                        # switch now runs first, so "first gate passed" no longer means that.
                        if any(g["gate"] == "sigreport_enabled" and g["pass"] for g in (s_gates or [])):
                            d["sigreport_gates"] = s_gates
                        if s_ok:
                            enqueue(s_text, s_dest, s_ch)
                            commit_sigreport(st, rec.get("from"),
                                             checkin=bool((s_meta or {}).get("checkin")))
                            save_state(st)
                            d.update({"matched": True, "reason": s_reason, "reply": s_text,
                                      "dest": s_dest, "capability": "sigreport",
                                      "prompt_kind": "fixed", "gen_status": "fixed_sigreport",
                                      # what was MEASURED, so the public trace can report the
                                      # readback instead of describing a mechanism.
                                      "sigreport": s_meta})
                            log(f"SIGREPORT {rec.get('from')} -> {s_dest}: {s_text!r}")
                            record_decision(d)
                            st["inbox_offset"] = new_off
                            save_state(st)
                            continue
                        # HOLIDAY WISH (2026-11-26). Ahead of both ladders, like sigreport, so a
                        # wish from anyone gets the sourced fact and never a model's version.
                        h_ok, h_reason, h_dest, h_ch, h_text, h_gates, h_meta = plan_holiday(
                            cfg, st, rec, ours, own_ids=own_packet_ids())
                        if any(g["gate"] == "holiday_reply_enabled" and g["pass"] for g in h_gates):
                            d["holiday_gates"] = h_gates
                        if h_ok:
                            enqueue(h_text, h_dest, h_ch)
                            commit_holiday(st, rec.get("from"), h_meta["day"])
                            save_state(st)
                            d.update({"matched": True, "reason": h_reason, "reply": h_text,
                                      "dest": h_dest, "capability": "holiday",
                                      "prompt_kind": "fixed", "gen_status": "fixed_holiday",
                                      "holiday": h_meta["holiday"]})
                            log(f"HOLIDAY {rec.get('from')} -> {h_dest}: {h_text!r}")
                            record_decision(d)
                            st["inbox_offset"] = new_off
                            save_state(st)
                            continue
                        # FRIDAY WISH and CHIEFS ASK (2026-12-04). Same place and contract as
                        # the holiday wish: fixed answers ahead of both ladders.
                        f_done = False
                        for cap, planner, committer in (
                                ("friday", plan_friday,
                                 lambda m: commit_friday(st, rec.get("from"), m["day"])),
                                ("chiefs", plan_chiefs,
                                 lambda m: commit_chiefs(st, rec.get("from"), m["day"])),
                                # THANKS (2026-12-10): a thank-you said to Cal.
                                ("thanks", plan_thanks,
                                 lambda m: commit_thanks(st, rec.get("from"), m["day"]))):
                            x_ok, x_reason, x_dest, x_ch, x_text, x_gates, x_meta = planner(
                                cfg, st, rec, ours, own_ids=own_packet_ids())
                            if len(x_gates) > 1 and x_gates[1]["pass"]:
                                d[cap + "_gates"] = x_gates
                            if x_ok:
                                enqueue(x_text, x_dest, x_ch)
                                committer(x_meta)
                                save_state(st)
                                d.update({"matched": True, "reason": x_reason, "reply": x_text,
                                          "dest": x_dest, "capability": cap,
                                          "prompt_kind": "fixed", "gen_status": "fixed_" + cap})
                                log(f"{cap.upper()} {rec.get('from')} -> {x_dest}: {x_text!r}")
                                record_decision(d)
                                st["inbox_offset"] = new_off
                                save_state(st)
                                f_done = True
                                break
                        if f_done:
                            continue
                        if should:
                            # P1: does this DM clear the authenticated-sender bar? Content only —
                            # the tool lockdown in _claude_argv is unconditional either way.
                            unl, unl_why, unl_gates = dm_unlock(cfg, rec, ours)
                            if unl_gates and unl_gates[0]["pass"]:
                                d["dm_unlock_gates"] = unl_gates
                                d["dm_unlock"] = unl
                                d["dm_unlock_reason"] = unl_why
                            # Length-only budget, independent of the unlock above.
                            lng, lng_why, lng_gates = dm_longer(cfg, rec, ours)
                            if lng_gates and lng_gates[0]["pass"]:
                                d["dm_longer_gates"] = lng_gates
                                d["dm_longer"] = lng
                                d["dm_longer_reason"] = lng_why
                            # On an unlocked DM, the injected context is the operator-curated
                            # static file PLUS this identity's remembered thread. Memory is inert
                            # unless armed AND the record is the pinned, key-verified identity, so
                            # this adds nothing on any other path.
                            dm_ctx = None
                            if unl:
                                dm_ctx = dm_memory.combine(
                                    load_dm_context(cfg), dm_memory.recall(cfg, rec))
                            # A clarify this sender was given, if it is still live. Consumed
                            # ONE-SHOT: removed here whether or not the splice works, so a stale
                            # answer can never be grafted onto a question two exchanges later.
                            pend = take_pending(st, rec.get("from"),
                                                _int_cfg(cfg, "CLARIFY_TTL_S",
                                                         DEFAULTS["CLARIFY_TTL_S"]))
                            plan = plan_response(cfg, rec.get("from"), rec.get("text", ""),
                                                 unlocked=unl, dm_authed=lng,
                                                 dm_context=dm_ctx, pending=pend)
                            # JEVROUTE (default OFF): a second opinion on the fallthrough only.
                            # Asked when nothing above claimed the message; acted on only into a
                            # doer that can still refuse. Off, ineligible or failed = no change.
                            plan, j_sig, j_trace = plan_s1_rescue(
                                cfg, st, rec, ours, plan,
                                lambda hint: plan_response(
                                    cfg, rec.get("from"), rec.get("text", ""), unlocked=unl,
                                    dm_authed=lng, dm_context=dm_ctx, pending=pend,
                                    route_hint=hint))
                            if j_trace:
                                d["s1_route"] = j_trace
                                if j_trace.get("fallback_from"):
                                    record_fallback(j_trace, d.get("ts"))
                            if j_sig:
                                send_s1_sigreport(st, rec, d, j_sig, new_off)
                                continue
                            if plan.get("clarify_pending"):
                                put_pending(st, rec.get("from"), plan["clarify_pending"])
                            save_state(st)
                            # the public decision trace: how this reply came to exist. Machinery
                            # only — inputs, gates, the injected fact. No model introspection:
                            # generation is `--output-format text`, there is no reasoning to show,
                            # and inventing one would publish narrative as if it were mechanism.
                            d["sanitize"] = sanitize_trace(rec.get("text", ""),
                                                           plan["clean"], plan["flagged"])
                            d["prompt_kind"] = ("fixed" if plan["mode"] == "fixed"
                                                else "weather" if plan["weather_fact"] else "general")
                            if plan["mode"] != "fixed":
                                d["model"] = cfg["RESPONDER_MODEL"]
                            if plan["flagged"]:
                                d["injection_flagged"] = True
                            if plan.get("forecast_asked"):
                                d["forecast_asked"] = True
                            m = plan.get("match") or {}
                            if m.get("via"):
                                d["trigger_match"] = {"via": m["via"], "strong": m["strong"],
                                                      "weak": m["weak"], "question": m["question"]}
                            if plan.get("calc_meta") and plan["calc_meta"].get("handler"):
                                d["calc"] = plan["calc_meta"]
                            # sunmoon's match/meta were computed and returned but never recorded,
                            # so the module's "the shown reason IS the decision" claim was true
                            # inside the module and unwired at the consumer.
                            sm = plan.get("sunmoon_match") or {}
                            if sm.get("via"):
                                d["sunmoon_match"] = {"via": sm["via"], "sun": sm.get("sun"),
                                                      "moon": sm.get("moon"),
                                                      "moon_riseset": sm.get("moon_riseset")}
                            if plan.get("sunmoon_meta"):
                                d["sunmoon"] = plan["sunmoon_meta"]
                            if plan["capability"]:
                                d["capability"] = plan["capability"]
                                d["weather_ok"] = plan["weather_ok"]
                                d["injected_fact"] = public_fact(plan["weather_fact"])
                                wm = plan.get("weather_meta") or {}
                                if wm.get("station"):
                                    d["obs_station"] = wm["station"]
                                if wm.get("obs_age_s") is not None:
                                    d["obs_age_s"] = wm["obs_age_s"]
                            gen_start = time.time()
                            if plan["mode"] == "fixed":
                                # No model runs here. A refusal and a failed fetch are different
                                # events and must not share one status: the first is the design
                                # working, the second is the fail-safe catching something.
                                # clean_reply here too: the generated path gets it, and a
                                # fixed reply is still text going on air. Belt, not exploit.
                                reply = clean_reply(plan["fixed_reply"])
                                kind = plan.get("fixed_kind")
                                # Every fixed_kind needs its own rung. A kind that is missing here
                                # falls to the else and the public trace states a CAUSE THAT DID
                                # NOT HAPPEN — every sun/moon reply was logged as a weather
                                # failure until a review caught it.
                                # DERIVE the status from the kind instead of looking it up.
                                # The lookup's default was "fixed_weather_unavailable", so a
                                # kind nobody added a row for published a WEATHER FAILURE for
                                # a reply that never touched the network -- the exact defect
                                # the comment above records for sun/moon, and "capabilities"
                                # had already been added without a row, so it was queued to
                                # happen again the day that doer is armed. A missing kind can
                                # no longer name the wrong mechanism, because no name is
                                # written down for it to be wrong with.
                                # kind=None IS the weather fallback: that path sets a fixed
                                # reply and no kind, which is why it stays the empty case.
                                why = ("fixed_weather_unavailable" if not kind
                                       else "fixed_" + kind)
                            else:
                                # The budget goes DOWN into run_claude so clean_reply applies
                                # it once, on a word boundary. Clipping here as well would
                                # re-introduce the mid-word cut this replaced.
                                reply, why = run_claude(cfg, plan["prompt"], plan.get("persona"),
                                                        cap=plan.get("max_chars"))
                            gen_ms = round((time.time() - gen_start) * 1000)
                            d["gen_status"] = why
                            if reply:
                                enqueue(reply, dest, ch)
                                ts = time.time()
                                charge(st, rec.get("from"), ts, plan["mode"] == "fixed")
                                d["reply"] = reply
                                d["dest"] = dest
                                d["gen_ms"] = gen_ms
                                # Write-back for DM memory: only the pinned, key-verified identity
                                # (an unlocked exchange) is ever stored, and only the sanitized
                                # question the model saw plus the reply that went on air. No-op
                                # unless armed. Failure here must never break the reply that
                                # already shipped, so it is caught.
                                if unl:
                                    try:
                                        if dm_memory.remember(cfg, rec, plan.get("clean"), reply):
                                            d["dm_memory_stored"] = True
                                    except Exception as e:
                                        log(f"dm_memory write err: {e!r}")
                                log(f"REPLY to {rec.get('from')} -> {dest}: {reply!r} ({gen_ms}ms)")
                            else:
                                d["matched"] = False
                                d["reason"] = why
                                d["gen_ms"] = gen_ms
                                log(f"gen failed for {rec.get('from')}: {why} ({gen_ms}ms)")
                        elif reason == "sender_not_allowed":
                            # Off-list sender. First the offline capabilities, if the message
                            # was said to Cal (plan_stranger); then the greeting ack. Neither
                            # has a model or a fetch anywhere in its path.
                            x_ok, x_reason, x_dest, x_ch, x_text, x_gates, x_cap = plan_stranger(
                                cfg, st, rec, ours)
                            if any(g["gate"] == "stranger_enabled" and g["pass"] for g in x_gates):
                                d["stranger_gates"] = x_gates
                            if x_ok:
                                enqueue(x_text, x_dest, x_ch)
                                commit_stranger(st, rec.get("from"))
                                save_state(st)
                                d.update({"matched": True, "reason": x_reason,
                                          "reply": x_text, "dest": x_dest,
                                          "capability": x_cap, "prompt_kind": "fixed",
                                          "gen_status": "fixed_" + x_cap})
                                log(f"STRANGER {rec.get('from')} -> {x_dest} ({x_cap}): {x_text!r}")
                                record_decision(d)
                                st["inbox_offset"] = new_off
                                save_state(st)
                                continue
                            g_ok, g_reason, g_dest, g_ch, g_text, g_gates = plan_greeting(
                                cfg, st, rec, ours, own_ids=own_packet_ids())
                            d["greeting_gates"] = g_gates
                            if g_ok:
                                enqueue(g_text, g_dest, g_ch)
                                commit_greeting(st, rec.get("from"))
                                save_state(st)
                                d.update({"matched": True, "reason": g_reason,
                                          "reply": g_text, "dest": g_dest,
                                          "capability": "greeting", "prompt_kind": "fixed",
                                          "gen_status": "fixed_greeting_ack"})
                                log(f"GREET {rec.get('from')} -> {g_dest}: {g_text!r}")
                            else:
                                d["greeting_reason"] = g_reason
                                log(f"skip {rec.get('from')}: {reason} / {g_reason}")
                        else:
                            log(f"skip {rec.get('from')}: {reason}")
                        record_decision(d)
                except Exception as e:
                    log(f"record err (skipping): {e!r}")
                # advance past this record regardless — bounds loss to one line, never wedges
                st["inbox_offset"] = new_off
                save_state(st)
        except Exception as e:
            log("loop err: " + repr(e))
        time.sleep(1)


if __name__ == "__main__":
    main()

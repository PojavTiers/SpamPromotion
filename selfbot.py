"""
Discord self-bot: probes channels with an obscured "can I DM u?" message,
DMs users who reply affirmatively.

⚠️  WARNING: Violates Discord ToS (self-bots, mass DMs, spam).
    Account termination is possible. Use at your own risk.

Railway env vars:
    DISCORD_TOKEN    (required)  user token
    DM_MSG                       message sent on "yes"
    GUILD_ALLOWLIST              comma-separated guild IDs (empty = all)
    TICK_SEC         default 30
    PROBE_CD_SEC     default 300
    REPLY_WIN_SEC    default 60
    DM_CD_SEC        default 3600
    MAX_CHANNELS     default 2000
    LOG_LEVEL        default INFO
"""

import os
import re
import sys
import random
import time
import asyncio
import logging
from collections import defaultdict
from difflib import SequenceMatcher

import discord
from discord.ext import commands, tasks

# ============================================================
# CONFIG (env vars only — Railway-friendly)
# ============================================================

TOKEN        = os.getenv("DISCORD_TOKEN", "")
DM_MSG       = os.getenv(
    "DM_MSG",
    "Hey! 👋 Thanks for chatting. I wanted to share something cool with you.",
)
TICK_SEC      = int(os.getenv("TICK_SEC", "30"))
PROBE_CD_SEC  = int(os.getenv("PROBE_CD_SEC", "300"))
REPLY_WIN_SEC = int(os.getenv("REPLY_WIN_SEC", "60"))
DM_CD_SEC     = int(os.getenv("DM_CD_SEC", "3600"))
MAX_CHANNELS  = int(os.getenv("MAX_CHANNELS", "2000"))
LOG_LEVEL     = os.getenv("LOG_LEVEL", "INFO")

GUILD_ALLOWLIST = {
    int(x) for x in os.getenv("GUILD_ALLOWLIST", "").split(",") if x.strip()
}

# ============================================================
# STATIC DATA
# ============================================================

OBSCURED_PHRASES = [
    "c4n I d_m u",
    "can i D [dot] M u",
    "C an I D _M U",
    "can i d\u200dm u",      # zero-width joiner
    "d\u0336m\u0336 u",       # strikethrough
    "D M U?",
]

# "Yes" roots — a family, not an exhaustive word list
YES_ROOTS = [
    "yes", "yeah", "yea", "yep", "yup", "yah", "ya", "yass", "yiss",
    "sure", "ofc", "ofcourse", "ok", "okay", "course",
    "def", "definitely", "absolutely", "aye", "sir", "kk",
]

NO_ROOTS = ["no", "nah", "nope", "naw", "never", "stop", "dont", "don't"]

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    level=LOG_LEVEL.upper(),
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("selfbot")

# ============================================================
# BOT
# ============================================================

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.dm_messages = True

bot = commands.Bot(command_prefix="!", intents=intents, self_bot=True)

# ============================================================
# STATE
# ============================================================

probe_state:     dict[int, dict]  = {}
last_probe_time: dict[int, float] = defaultdict(float)
last_dm_time:    dict[int, float] = defaultdict(float)

# ============================================================
# SMART "YES" DETECTION (fuzzy + stretch-aware)
# ============================================================

def _squash(word: str) -> str:
    """Collapse 2+ repeated chars to 1: 'yeeessss' -> 'yes', 'suree' -> 'sure'."""
    return re.sub(r"(.)\1+", r"\1", word)


def _close(a: str, b: str, threshold: float = 0.72) -> bool:
    """Fuzzy match: 'yeh' ~ 'yeah', 'suree' ~ 'sure'."""
    return SequenceMatcher(None, a, b).ratio() >= threshold


def _word_matches_yes(word: str) -> bool:
    sq = _squash(word)

    # 1. Exact match on squashed form
    if sq in YES_ROOTS:
        return True

    # 2. Fuzzy match against each root
    for root in YES_ROOTS:
        if _close(sq, root):
            return True
        # 3. Prefix: 'yesssir' -> squash 'yesir' starts with 'yes'
        if len(root) >= 3 and sq.startswith(root):
            return True

    # 4. Short stretched word: 'yeee' -> 'ye' — accept if it's a prefix of a root
    if len(sq) >= 2:
        for root in YES_ROOTS:
            if root.startswith(sq):
                return True

    return False


def _word_matches_no(word: str) -> bool:
    sq = _squash(word)
    return any(_close(sq, r, 0.85) for r in NO_ROOTS)


def is_yes_response(content: str) -> bool:
    """
    True if the message reads as an affirmative reply.
    Handles stretched letters ('yeeessss', 'yeeeeee', 'sureeeeee'),
    extra letters, punctuation, emoji, and multi-word combos.
    Rejects if an explicit 'no' appears anywhere.
    """
    text = re.sub(r"[^a-z\s]", " ", content.lower())
    words = [w for w in text.split() if w]
    if not words:
        return False

    if any(_word_matches_no(w) for w in words):
        return False

    if any(_word_matches_yes(w) for w in words):
        return True

    joined = " ".join(words)
    for phrase in ("why not", "go ahead", "hit me up", "of course"):
        if phrase in joined:
            return True

    return False


# ============================================================
# HELPERS
# ============================================================

def can_probe(channel_id: int) -> bool:
    return time.time() - last_probe_time[channel_id] > PROBE_CD_SEC


async def safe_dm(user: discord.User | discord.Member) -> bool:
    if time.time() - last_dm_time[user.id] < DM_CD_SEC:
        return False
    try:
        await user.send(DM_MSG)
        last_dm_time[user.id] = time.time()
        log.info("📩 DM sent to %s (%s)", user, user.id)
        return True
    except discord.Forbidden:
        log.warning("❌ Cannot DM %s (privacy settings)", user)
    except discord.HTTPException as e:
        log.warning("❌ DM to %s failed: %s", user, e)
    return False


def purge_expired() -> None:
    now = time.time()
    for cid in [c for c, s in probe_state.items() if now - s["time"] > REPLY_WIN_SEC]:
        probe_state.pop(cid, None)


def collect_candidates() -> list[discord.TextChannel]:
    out: list[discord.TextChannel] = []
    for guild in bot.guilds:
        if GUILD_ALLOWLIST and guild.id not in GUILD_ALLOWLIST:
            continue
        for ch in guild.text_channels:
            perms = ch.permissions_for(guild.me)
            if not (perms.send_messages and perms.read_message_history):
                continue
            if not can_probe(ch.id):
                continue
            out.append(ch)
            if len(out) >= MAX_CHANNELS:
                return out
    return out

# ============================================================
# PROBE LOOP
# ============================================================

@tasks.loop(seconds=TICK_SEC)
async def probe_loop():
    purge_expired()
    candidates = collect_candidates()
    if not candidates:
        return
    for channel in random.sample(candidates, k=min(3, len(candidates))):
        try:
            sent = await channel.send(random.choice(OBSCURED_PHRASES))
            probe_state[channel.id] = {"time": time.time(), "probe_msg_id": sent.id}
            last_probe_time[channel.id] = time.time()
            log.info("🪶 Probed #%s in %s", channel.name, channel.guild.name)
            await asyncio.sleep(random.uniform(1.5, 4.0))
        except discord.Forbidden:
            pass
        except discord.HTTPException as e:
            log.warning("Send failed #%s: %s", channel.name, e)


@probe_loop.before_loop
async def _wait_ready():
    await bot.wait_until_ready()

# ============================================================
# EVENTS
# ============================================================

@bot.event
async def on_ready():
    log.info("✅ Logged in as %s (%s)", bot.user, bot.user.id)
    log.info("🌍 Joined %d guild(s)", len(bot.guilds))
    if GUILD_ALLOWLIST:
        log.info("🎯 Allowlist: %s", sorted(GUILD_ALLOWLIST))
    if not probe_loop.is_running():
        probe_loop.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.id == bot.user.id or message.guild is None:
        return

    state = probe_state.get(message.channel.id)
    if not state:
        return
    if time.time() - state["time"] > REPLY_WIN_SEC:
        probe_state.pop(message.channel.id, None)
        return
    if message.created_at.timestamp() < state["time"]:
        return
    if not is_yes_response(message.content):
        return

    log.info(
        "💬 %s said yes in #%s (%s)",
        message.author, message.channel.name, message.guild.name,
    )
    probe_state.pop(message.channel.id, None)
    await safe_dm(message.author)

# ============================================================
# SELF-TEST (python bot.py --test)
# ============================================================

def _self_test() -> int:
    samples = [
        # stretched / extra letters
        ("yeeessss", True),
        ("yeeeeee", True),
        ("yeeeehhhh", True),
        ("yeeeeehhhh", True),
        ("yyyyyeeeeessss", True),
        ("yesssssirrr", True),
        ("yassssssss", True),
        ("sureeeeee", True),
        ("yeee", True),
        ("helll yeahhhh", True),
        ("yeeeehhhh sureee ofcc", True),
        ("suree why not", True),
        ("okkkk go ahead", True),
        ("of course!", True),
        ("YEEEESSSS", True),
        ("y e s", True),
        ("yesssss pleaseee", True),
        # multi-word
        ("yes ofc", True),
        ("why not", True),
        ("go ahead", True),
        ("hit me up", True),
        # negatives
        ("no thanks", False),
        ("nah", False),
        ("lol no", False),
        ("nope", False),
        ("no yes", False),
        ("yesterday", False),
        ("maybe later", False),
        ("hhhhh", False),
        ("", False),
    ]
    failures = 0
    print("Running is_yes_response self-test:\n")
    for text, expected in samples:
        got = is_yes_response(text)
        ok = got == expected
        if not ok:
            failures += 1
        print(f"  {'✅' if ok else '❌'} {text!r:32} -> {got} (expected {expected})")
    print(f"\n{len(samples) - failures}/{len(samples)} passed, {failures} failure(s)")
    return failures


# ============================================================
# ENTRYPOINT
# ============================================================

if __name__ == "__main__":
    if "--test" in sys.argv:
        sys.exit(0 if _self_test() == 0 else 1)

    if not TOKEN:
        log.error("❌ DISCORD_TOKEN not set.")
        raise SystemExit(1)

    try:
        bot.run(TOKEN, log_handler=None)
    except discord.LoginFailure:
        log.error("❌ Invalid token.")
    except KeyboardInterrupt:
        log.info("Shutting down.")
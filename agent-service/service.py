"""
Session state machine and turn handling.

Everything n8n used to do happens here: classify the message, resolve the session,
assemble context, call Claude, persist, and close sessions that have gone quiet.
"""

import asyncio
import re

import claude
import config
import db
import memory
import notion
import telegram

_tg: telegram.Telegram | None = None

# One lock per chat. Turns for the same chat are serialised; different chats run
# concurrently. This is the first of the two guards against closing a session twice.
_locks: dict[int, asyncio.Lock] = {}

# Debounce buffers: text waiting to be sent as one turn, and the timer that will send it.
_pending: dict[int, list[str]] = {}
_timers: dict[int, asyncio.Task] = {}

GREETING = (
    "ThoughtPartner.\n\n"
    "Just say what you're thinking and I'll work on it with you.\n\n"
    "/idea to drop a quick thought with no pushback.\n"
    "/quit to end and file the session."
)


def bind(tg: telegram.Telegram) -> None:
    global _tg
    _tg = tg


def _lock(chat_id: int) -> asyncio.Lock:
    return _locks.setdefault(chat_id, asyncio.Lock())


def classify(text: str) -> tuple[str, str, str]:
    """
    Return (command, mode, text).

    /idea carries an optional payload: "/idea some thought" captures it immediately,
    bare "/idea" just opens the window. Either way the window stays open.
    """
    raw = text.strip()
    if re.match(r"^/quit\b", raw, re.I):
        return "quit", "normal", ""
    if re.match(r"^/(start|help)\b", raw, re.I):
        return "start", "normal", ""
    if re.match(r"^/idea\b", raw, re.I):
        payload = re.sub(r"^/idea\b", "", raw, flags=re.I).strip()
        return "message", "idea", payload
    return "message", "normal", raw


# ---------------------------------------------------------------- inbound


async def handle(chat_id: int, text: str) -> None:
    command, mode, body = classify(text)

    if command == "start":
        await _tg.send_message(chat_id, GREETING)
        return

    if command == "quit":
        _cancel_timer(chat_id)
        _pending.pop(chat_id, None)
        async with _lock(chat_id):
            row = await db.open_session_for(chat_id)
            if row is None:
                await _tg.send_message(chat_id, "No session open.")
                return
            await close(row["id"], "quit", chat_id, row["mode"])
        return

    # A bare /idea opens the window without recording an empty turn.
    if mode == "idea" and not body:
        await db.resolve_session(chat_id, "idea")
        await _tg.send_message(chat_id, "Go ahead.")
        return

    _pending.setdefault(chat_id, []).append(body)
    _cancel_timer(chat_id)
    _timers[chat_id] = asyncio.create_task(_debounced(chat_id, mode))


def _cancel_timer(chat_id: int) -> None:
    timer = _timers.pop(chat_id, None)
    if timer and not timer.done():
        timer.cancel()


async def _debounced(chat_id: int, mode: str, attempt: int = 0) -> None:
    """
    Wait briefly for a follow-up, then process everything as one turn.

    Typing three fragments in a row should cost one Claude call and produce one reply,
    not three. This matters most in /idea mode, where that is exactly how thoughts
    arrive.
    """
    try:
        await asyncio.sleep(config.DEBOUNCE_SECONDS)
    except asyncio.CancelledError:
        return

    async with _lock(chat_id):
        parts = _pending.pop(chat_id, [])
        if not parts:
            return
        text = "\n".join(p for p in parts if p).strip()
        if not text:
            return

        session = await db.resolve_session(chat_id, mode)

        # A session mid-close still holds the lock on this chat's history. Rather than
        # drop the message or fold it into a session already being archived, hold it and
        # let it open the next one.
        if session["state"] == "closing":
            if attempt >= 10:
                await _tg.send_message(chat_id, "Still filing the last session. Send that again in a moment.")
                return
            _pending.setdefault(chat_id, []).insert(0, text)
            _timers[chat_id] = asyncio.create_task(_debounced(chat_id, mode, attempt + 1))
            return

        await _turn(session, chat_id, text)


async def _turn(session, chat_id: int, text: str) -> None:
    mode = session["mode"]
    await _tg.typing(chat_id)
    await db.add_turn(session["id"], "user", text)

    system = claude.prompt("idea-mode" if mode == "idea" else "normal-mode")
    raised: list = []

    # Capture mode is a recorder. It gets no memory, no retrieval, and no reason to
    # take longer than it has to.
    if mode != "idea":
        recent = await memory.recent_context(session["id"])
        recalled, raised = await memory.recall(text, session["id"])
        if recent:
            system += "\n\n# Sessions you have had before\n\n" + recent
        if recalled:
            system += (
                "\n\n# Possibly relevant, retrieved from earlier sessions\n\n"
                + recalled
                + "\n\nUse at most one of these, and only if it genuinely fits. "
                "A forced connection is worse than none. Anything marked PENDING "
                "CRITIQUE should be raised early, once, then dropped."
            )

    history = await db.transcript(session["id"])
    try:
        answer = await claude.reply(system, history)
    except Exception as e:
        print(f"[turn] {e}", flush=True)
        await _tg.send_message(chat_id, "Something broke reaching Claude. Say that again?")
        return

    await _tg.send_message(chat_id, answer)
    await db.add_turn(session["id"], "assistant", answer)

    # Only mark a critique raised once it has actually been delivered.
    if raised:
        await db.mark_raised(raised)


# ---------------------------------------------------------------- closing


async def close(session_id, reason: str, chat_id: int, mode: str) -> None:
    """
    Synthesise, archive, remember, and mark the session closed.

    Safe to call twice: claim_session is a conditional update, so the second caller
    matches zero rows and returns here without writing anything.
    """
    claimed = await db.claim_session(session_id, reason)
    if claimed is None:
        return

    transcript = await db.transcript(session_id)
    if not transcript:
        await db.mark_closed(session_id, None)
        return

    try:
        summary = await claude.synthesize(mode, transcript)
    except Exception as e:
        print(f"[close] synthesis failed: {e}", flush=True)
        await db.mark_closed(session_id, None)
        await _tg.send_message(chat_id, "Session closed. Synthesis failed, transcript is saved.")
        return

    await db.save_summary(session_id, summary)
    url = await notion.archive(summary, mode, reason, transcript)
    await memory.remember(session_id, summary)
    await db.mark_closed(session_id, url)

    title = summary.get("title") or "Session"
    note = f"Filed: {title}"
    if url:
        note += f"\n{url}"
    elif config.NOTION_ENABLED:
        note += "\n(Notion write failed, transcript is saved locally.)"
    await _tg.send_message(chat_id, note)


async def reap() -> None:
    """One tick: close everything past its idle limit or the hard cap."""
    try:
        due = await db.due_sessions()
    except Exception as e:
        print(f"[reap] {e}", flush=True)
        return

    for row in due:
        chat_id = int(row["chat_id"])
        async with _lock(chat_id):
            reason = "timeout"
            print(f"[reap] closing {row['id']} ({row['why']})", flush=True)
            try:
                await close(row["id"], reason, chat_id, row["mode"])
            except Exception as e:
                print(f"[reap] close failed: {e}", flush=True)

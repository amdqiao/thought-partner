"""
Telegram Bot API client.

Long-polling, not webhooks. The container calls out to Telegram and holds the
connection open, so there is no inbound port, no public URL, no tunnel, and no DNS.
It works behind NAT on a laptop exactly as it works on a server.
"""

import asyncio
from typing import Any, Awaitable, Callable

import httpx

import config

API = "https://api.telegram.org/bot"
MAX_MESSAGE = 4096  # Telegram's hard limit on a single message
POLL_TIMEOUT = 25  # seconds Telegram holds an empty getUpdates open

Handler = Callable[[int, str], Awaitable[None]]


def scrub(value: Any) -> str:
    """Never let the bot token reach a log line."""
    text = str(value)
    if config.TELEGRAM_BOT_TOKEN:
        text = text.replace(config.TELEGRAM_BOT_TOKEN, "<token>")
    return text


def allowed(chat_id: int | str) -> bool:
    return str(chat_id) in config.ALLOWED_CHAT_IDS


class Telegram:
    def __init__(self) -> None:
        self._base = f"{API}{config.TELEGRAM_BOT_TOKEN}"
        self._http = httpx.AsyncClient(timeout=POLL_TIMEOUT + 10)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, **payload) -> Any:
        r = await self._http.post(f"{self._base}/{method}", json=payload)
        r.raise_for_status()
        body = r.json()
        if not body.get("ok"):
            raise RuntimeError(f"telegram {method}: {scrub(body)}")
        return body.get("result")

    async def send_message(self, chat_id: int, text: str) -> None:
        """Send, splitting on paragraph boundaries when over Telegram's 4096 limit."""
        text = (text or "").strip() or "(no reply)"
        for part in _split(text, MAX_MESSAGE):
            await self._call("sendMessage", chat_id=chat_id, text=part)

    async def typing(self, chat_id: int) -> None:
        """A silent 3 to 8 second wait reads as broken. This is cosmetic but load-bearing."""
        try:
            await self._call("sendChatAction", chat_id=chat_id, action="typing")
        except Exception:
            pass  # never let a cosmetic call break a turn

    async def get_updates(self, offset: int | None) -> list[dict]:
        return await self._call(
            "getUpdates",
            offset=offset,
            timeout=POLL_TIMEOUT,
            allowed_updates=["message"],
        )


def _split(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for para in text.split("\n"):
        candidate = f"{current}\n{para}" if current else para
        if len(candidate) <= limit:
            current = candidate
            continue
        if current:
            parts.append(current)
        # A single paragraph longer than the limit still has to be cut somewhere.
        while len(para) > limit:
            parts.append(para[:limit])
            para = para[limit:]
        current = para
    if current:
        parts.append(current)
    return parts


def text_of(update: dict) -> tuple[int, str] | None:
    """
    Extract (chat_id, text) from an update, or None if it is not usable.

    Non-text messages (photos, stickers, voice) are ignored rather than error out.
    Voice notes are a planned feature; until then silence is the honest response.
    """
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    text = (msg.get("text") or "").strip()
    if chat_id is None or not text:
        return None
    return int(chat_id), text


async def poll_forever(tg: Telegram, handle: Handler, stop: asyncio.Event) -> None:
    """
    Drive getUpdates until stopped.

    Telegram considers an update delivered once the next call passes an offset beyond
    it, so the offset advances only after handle() has been dispatched. A crash mid-turn
    means the message is redelivered rather than lost.
    """
    offset: int | None = None
    while not stop.is_set():
        try:
            updates = await tg.get_updates(offset)
        except Exception as e:
            print(f"[poll] {scrub(e)}", flush=True)
            await asyncio.sleep(3)
            continue

        for update in updates:
            offset = update["update_id"] + 1
            parsed = text_of(update)
            if parsed is None:
                continue
            chat_id, text = parsed
            if not allowed(chat_id):
                # Silence, not a refusal. Confirming the bot exists tells a stranger
                # they found something worth probing.
                print(f"[poll] rejected chat_id={chat_id}", flush=True)
                continue
            try:
                await handle(chat_id, text)
            except Exception as e:
                print(f"[poll] handler failed: {scrub(e)}", flush=True)

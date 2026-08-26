"""
ThoughtPartner entrypoint: Telegram long-poll loop, idle reaper, health endpoint.

Two background tasks and a health check. No inbound traffic: the poll loop calls out to
Telegram, so nothing needs to reach this container from outside.
"""

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI

import config
import db
import service
import telegram

_stop = asyncio.Event()
_tasks: list[asyncio.Task] = []
_tg: telegram.Telegram | None = None


async def _reaper() -> None:
    """
    Close sessions that have gone quiet.

    In-process rather than a scheduled job: the timing is precise, there is nothing to
    configure, and it is about ten lines.
    """
    while not _stop.is_set():
        try:
            await asyncio.wait_for(_stop.wait(), timeout=config.TIMER_TICK_SECONDS)
            return  # stop was set
        except asyncio.TimeoutError:
            pass
        await service.reap()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _tg

    missing = config.missing_required()
    if missing:
        # Fail loudly at startup rather than mysteriously on the first message.
        raise RuntimeError(
            "missing required configuration: "
            + ", ".join(missing)
            + ". Copy .env.example to .env and fill it in."
        )

    await db.connect()
    _tg = telegram.Telegram()
    service.bind(_tg)

    _tasks.append(asyncio.create_task(telegram.poll_forever(_tg, service.handle, _stop)))
    _tasks.append(asyncio.create_task(_reaper()))
    print(
        f"[start] polling telegram, {len(config.ALLOWED_CHAT_IDS)} chat id(s) allowed, "
        f"notion {'on' if config.NOTION_ENABLED else 'off'}",
        flush=True,
    )

    try:
        yield
    finally:
        _stop.set()
        for task in _tasks:
            task.cancel()
        for task in _tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if _tg:
            await _tg.aclose()
        await db.close()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    try:
        async with db.pool().acquire() as con:
            await con.fetchval("SELECT 1")
        database = "ok"
    except Exception as e:
        database = f"error: {e}"
    return {
        "status": "ok" if database == "ok" else "degraded",
        "database": database,
        "notion": "enabled" if config.NOTION_ENABLED else "disabled",
        "model": config.MODEL,
    }

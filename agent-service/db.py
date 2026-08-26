"""
Postgres access. Every SQL statement in the project lives here.

Kept in one module deliberately: the interesting invariants (at most one open session
per chat, close-exactly-once) are enforced by the queries themselves, and they are
easier to audit sitting next to each other.
"""

import json
from typing import Any

import asyncpg

import config

_pool: asyncpg.Pool | None = None


async def connect() -> None:
    global _pool
    _pool = await asyncpg.create_pool(config.DATABASE_URL, min_size=1, max_size=8)


async def close() -> None:
    if _pool:
        await _pool.close()


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("db.connect() was never awaited")
    return _pool


# ---------------------------------------------------------------- sessions

RESOLVE = """
INSERT INTO sessions (chat_id, mode, idle_limit_minutes)
VALUES ($1, $2, $3)
ON CONFLICT (chat_id) WHERE state IN ('active', 'closing')
DO UPDATE SET last_active_at = now()
RETURNING id, chat_id, mode, state, started_at, (xmax = 0) AS was_created;
"""


async def resolve_session(chat_id: int, mode: str) -> asyncpg.Record:
    """
    Resolve or create in one statement.

    The partial unique index sessions_one_open_per_chat is what makes this safe: two
    messages arriving together cannot produce two sessions. On an existing session this
    bumps last_active_at, which is what makes the idle timer restart on every message.

    Note the mode of an existing session is NOT changed. Sending /idea in the middle of
    a normal session does not silently flip it into capture mode.
    """
    async with pool().acquire() as con:
        return await con.fetchrow(RESOLVE, chat_id, mode, config.IDLE_MINUTES[mode])


CLAIM = """
UPDATE sessions
   SET state = 'closing', close_reason = $2
 WHERE id = $1 AND state = 'active'
 RETURNING id, chat_id, mode, started_at;
"""


async def claim_session(session_id, reason: str) -> asyncpg.Record | None:
    """
    Claim a session for closing, exactly once.

    /quit and the reaper can fire in the same instant. Because the check and the write
    are one statement, the loser matches zero rows and gets None back, instead of both
    callers proceeding to write a second Notion page.
    """
    async with pool().acquire() as con:
        return await con.fetchrow(CLAIM, session_id, reason)


async def open_session_for(chat_id: int) -> asyncpg.Record | None:
    async with pool().acquire() as con:
        return await con.fetchrow(
            "SELECT id, mode, state FROM sessions"
            " WHERE chat_id = $1 AND state IN ('active','closing')",
            chat_id,
        )


async def mark_closed(session_id, notion_page_id: str | None) -> None:
    async with pool().acquire() as con:
        await con.execute(
            "UPDATE sessions SET state = 'closed', closed_at = now(),"
            " notion_page_id = $2 WHERE id = $1",
            session_id,
            notion_page_id,
        )


DUE = """
SELECT id, chat_id, mode,
       CASE WHEN now() - started_at > make_interval(mins => $1)
            THEN 'hard_stop' ELSE 'idle' END AS why
  FROM sessions
 WHERE state = 'active'
   AND (
     now() - last_active_at > make_interval(mins => idle_limit_minutes)
     OR now() - started_at   > make_interval(mins => $1)
   );
"""


async def due_sessions() -> list[asyncpg.Record]:
    """Sessions past their idle limit, or past the absolute session cap."""
    async with pool().acquire() as con:
        return await con.fetch(DUE, config.HARD_STOP_MIN)


# ---------------------------------------------------------------- turns


async def add_turn(session_id, role: str, content: str) -> None:
    async with pool().acquire() as con:
        await con.execute(
            "INSERT INTO turns (session_id, role, content) VALUES ($1, $2, $3)",
            session_id,
            role,
            content,
        )


async def transcript(session_id) -> list[dict[str, str]]:
    async with pool().acquire() as con:
        rows = await con.fetch(
            "SELECT role, content FROM turns WHERE session_id = $1"
            " ORDER BY created_at ASC, id ASC",
            session_id,
        )
    return [{"role": r["role"], "content": r["content"]} for r in rows]


async def turn_count(session_id) -> int:
    async with pool().acquire() as con:
        return await con.fetchval(
            "SELECT count(*) FROM turns WHERE session_id = $1", session_id
        )


# ---------------------------------------------------------------- summaries


async def save_summary(session_id, s: dict[str, Any]) -> None:
    async with pool().acquire() as con:
        await con.execute(
            """
            INSERT INTO session_summaries
              (session_id, title, domains, opening_question, key_insights,
               open_threads, sources)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (session_id) DO UPDATE SET
              title = EXCLUDED.title, domains = EXCLUDED.domains,
              opening_question = EXCLUDED.opening_question,
              key_insights = EXCLUDED.key_insights,
              open_threads = EXCLUDED.open_threads, sources = EXCLUDED.sources
            """,
            session_id,
            s.get("title") or "Untitled session",
            list(s.get("domains") or []),
            s.get("opening_question") or "",
            s.get("key_insights") or "",
            s.get("open_threads") or "",
            json.dumps(s.get("sources") or []),
        )


async def recent_summaries(limit: int, exclude_session=None) -> list[asyncpg.Record]:
    async with pool().acquire() as con:
        return await con.fetch(
            """
            SELECT title, domains, key_insights, open_threads, created_at
              FROM session_summaries
             WHERE ($2::uuid IS NULL OR session_id <> $2)
             ORDER BY created_at DESC
             LIMIT $1
            """,
            limit,
            exclude_session,
        )


# ---------------------------------------------------------------- memory


async def save_chunk(session_id, text: str, kind: str, embedding: list[float]) -> None:
    """
    Store retrievable text and its vector.

    Text and vectors live in separate tables on purpose. memory_chunks is permanent and
    model-agnostic; chunk_embeddings is keyed by model, so two embedding models can
    coexist and switching is an insert, a config change, and a delete. No migration.
    """
    vec = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
    async with pool().acquire() as con:
        async with con.transaction():
            chunk_id = await con.fetchval(
                "INSERT INTO memory_chunks (session_id, chunk_text, kind)"
                " VALUES ($1, $2, $3) RETURNING id",
                session_id,
                text,
                kind,
            )
            await con.execute(
                "INSERT INTO chunk_embeddings (chunk_id, model, dim, embedding)"
                " VALUES ($1, $2, $3, $4::vector)"
                " ON CONFLICT (chunk_id, model) DO NOTHING",
                chunk_id,
                config.EMBEDDING_MODEL,
                len(embedding),
                vec,
            )


SEARCH = """
SELECT mc.id, mc.chunk_text, mc.kind, mc.status, mc.created_at,
       ce.embedding <=> $1::vector AS distance
  FROM chunk_embeddings ce
  JOIN memory_chunks mc ON mc.id = ce.chunk_id
 WHERE ce.model = $2
   AND ($4::uuid IS NULL OR mc.session_id <> $4)
 ORDER BY ce.embedding <=> $1::vector
 LIMIT $3;
"""


async def search_chunks(embedding: list[float], k: int, exclude_session=None):
    """Nearest neighbours by cosine distance.

    No ANN index: the embedding column is intentionally unsized so the schema does not
    hardcode one model's dimensions, and pgvector cannot index an unsized column. At a
    few thousand chunks a sequential scan is sub-millisecond. Revisit past ~100k.
    """
    vec = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
    async with pool().acquire() as con:
        return await con.fetch(SEARCH, vec, config.EMBEDDING_MODEL, k, exclude_session)


async def mark_raised(chunk_ids: list) -> None:
    """A deferred critique is raised once, then never brought up again."""
    if not chunk_ids:
        return
    async with pool().acquire() as con:
        await con.execute(
            "UPDATE memory_chunks SET status = 'raised' WHERE id = ANY($1::uuid[])",
            chunk_ids,
        )

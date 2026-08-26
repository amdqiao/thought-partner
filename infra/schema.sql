-- thought-partner schema
-- Runs automatically on first container start (docker-entrypoint-initdb.d).
-- Safe to re-run by hand: every statement is guarded.

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
-- sessions
--
-- Tunables (idle limits, active embedding model, retrieval depth) live in .env,
-- not here. One source of truth, visible to anyone cloning the repo, changed by
-- editing a file rather than by running SQL.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sessions (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  chat_id             bigint      NOT NULL,
  mode                text        NOT NULL DEFAULT 'normal'
                        CHECK (mode IN ('normal', 'idea')),
  state               text        NOT NULL DEFAULT 'active'
                        CHECK (state IN ('active', 'closing', 'closed')),
  -- Stamped at creation from config rather than read live, so changing the default
  -- later never retroactively closes a session already in flight.
  idle_limit_minutes  integer     NOT NULL,
  started_at          timestamptz NOT NULL DEFAULT now(),
  last_active_at      timestamptz NOT NULL DEFAULT now(),
  closed_at           timestamptz,
  close_reason        text        CHECK (close_reason IN ('quit', 'timeout')),
  notion_page_id      text
);

-- At most one open session per chat, enforced by the database rather than by
-- workflow logic. Also kills the "two messages arrive at once, two sessions get
-- created" race for free.
CREATE UNIQUE INDEX IF NOT EXISTS sessions_one_open_per_chat
  ON sessions (chat_id)
  WHERE state IN ('active', 'closing');

-- Drives the reaper. Partial, because closed sessions are never scanned.
CREATE INDEX IF NOT EXISTS sessions_reaper
  ON sessions (last_active_at)
  WHERE state = 'active';

-- ---------------------------------------------------------------------------
-- turns
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS turns (
  id         bigserial PRIMARY KEY,
  session_id uuid        NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  role       text        NOT NULL CHECK (role IN ('user', 'assistant')),
  content    text        NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS turns_by_session
  ON turns (session_id, created_at);

-- ---------------------------------------------------------------------------
-- session_summaries
-- The Opus synthesis, kept locally as well as in Notion. Notion is the archive
-- you read; this is what gets injected into the next session's context, because
-- querying the Notion API on every turn would be far too slow.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS session_summaries (
  session_id       uuid PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  title            text,
  domains          text[],
  opening_question text,
  key_insights     text,
  open_threads     text,
  sources          jsonb,
  created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS session_summaries_recent
  ON session_summaries (created_at DESC);

-- ---------------------------------------------------------------------------
-- memory_chunks
-- Permanent source of truth for retrievable text. Deliberately holds NO vector:
-- see chunk_embeddings below.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS memory_chunks (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  session_id     uuid        NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  chunk_text     text        NOT NULL,
  kind           text        NOT NULL CHECK (kind IN ('insight', 'deferred_pushback')),
  -- Only meaningful for deferred_pushback: 'pending' until raised in a later
  -- normal session, then 'raised' so it is never brought up twice.
  status         text        NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'raised')),
  notion_page_id text,
  created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS memory_chunks_pending_pushback
  ON memory_chunks (created_at)
  WHERE kind = 'deferred_pushback' AND status = 'pending';

-- ---------------------------------------------------------------------------
-- chunk_embeddings
-- Vectors live apart from text, keyed by model. Two models can coexist, so
-- changing embedding model is: insert new rows, UPDATE app_config, delete old
-- rows. No schema migration, no window where memory is unavailable, and rollback
-- is deleting what you just inserted.
--
-- The column is `vector` with no fixed dimension on purpose: pinning it to 768
-- would hardcode today's model into the schema. The cost is that pgvector cannot
-- build an ivfflat/hnsw index on an unsized column, so lookups are sequential
-- scans. At a few thousand chunks that is sub-millisecond and entirely fine.
-- Revisit only if this ever passes ~100k chunks.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS chunk_embeddings (
  chunk_id   uuid        NOT NULL REFERENCES memory_chunks(id) ON DELETE CASCADE,
  model      text        NOT NULL,
  dim        integer     NOT NULL,
  embedding  vector      NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (chunk_id, model)
);

CREATE INDEX IF NOT EXISTS chunk_embeddings_by_model
  ON chunk_embeddings (model);

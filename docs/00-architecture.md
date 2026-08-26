# ThoughtPartner: Architecture

A Telegram thinking partner: one Python service, one Postgres database, Claude doing
the thinking, Notion keeping the record.

Status: **design settled, implementation starting.** The schema is built and tested.
The service is not written yet.

---

## 1. Decisions locked

| Decision | Choice |
|---|---|
| Orchestration | **One Python service.** No n8n (§2) |
| Telegram transport | **Long-polling.** No webhook, no tunnel, no public URL |
| Modes | Two: **normal** (default) and **`/idea`** (fast capture, zero pushback) |
| Dialogue model | Claude Sonnet 5 (`claude-sonnet-5`), direct Messages API |
| Synthesis model | Claude Opus 5 (`claude-opus-5`), one call per session close |
| Anthropic access | **Direct REST.** No Agent SDK, no MCP |
| Storage | Postgres 16 + pgvector |
| Embeddings | Ollama `nomic-embed-text`, local |
| Cross-session memory | Hybrid: recent summaries injected, plus semantic retrieval |
| Retrieval, v1 | Pre-fetch every turn, behind one function so the swap to tool-calling is local |
| Notion record | Structured properties plus full transcript in the page body |
| Idle timeouts | 25 min normal, 9 min idea, both resetting on every message |

### Naming convention

Always a hyphen between the two words. **`thoughtpartner` is never valid.**

| Context | Form | Examples |
|---|---|---|
| Code-facing | `thought-partner-*` | `thought-partner-db`, `thought-partner-agent` |
| Human-facing | `ThoughtPartner` | the Telegram bot, the README title |
| Local folder | unchanged | `DailyThoughts` (legacy, stays) |
| GitHub repo | `thought-partner` | |

---

## 2. Why there is no n8n

The first build of this used n8n. It was replaced before shipping, for four reasons.

1. **Long-polling deletes an entire layer.** A webhook needs a public URL, which needs
   a tunnel, a domain, a DNS record, and re-registration whenever any of those change.
   Polling Telegram outbound needs none of it and works behind NAT, on a laptop, on a
   plane.
2. **This logic is not workflow-shaped.** A session state machine, an atomic race
   guard, semantic retrieval, and a synthesis pass are code. n8n earns its keep gluing
   services together with little logic between them, which is the opposite of this.
3. **Nothing was testable.** Node parameters are version-sensitive JSON, credentials
   are assigned by clicking, and no part of it can be exercised without a running n8n.
4. **Setup cost.** Install n8n, import a 16-node JSON, assign three credentials by
   hand, buy a domain, configure a tunnel. Versus: paste two tokens into `.env` and run
   `docker compose up -d`.

The n8n workflow and its generator are kept locally, gitignored, until the service
lands.

---

## 3. Component map

```
Telegram  <--long-poll (outbound)-->  thought-partner-agent  (Python, asyncio)
                                            |
                                            |--> Anthropic API   Sonnet 5 turns
                                            |                    Opus 5 synthesis
                                            |--> thought-partner-db   Postgres + pgvector
                                            |--> Ollama          local embeddings
                                            |--> Notion API      the archive
```

Two containers, one command. Nothing listens on a public port: the agent contacts
Telegram outbound, and both containers bind to loopback only.

---

## 4. Service layout

```
agent-service/
  main.py        long-poll loop, reaper ticker, /health
  telegram.py    Bot API client, allowlist, update classification
  service.py     session state machine, turn handling, debounce
  claude.py      Anthropic Messages API: dialogue and synthesis
  memory.py      embeddings via Ollama, pgvector retrieval
  notion.py      Notion REST writes
  db.py          asyncpg pool, all SQL in one place
```

Roughly the shape of `case-mentor/agent-service`, deliberately, so both projects read
the same way.

### The reaper is now a ticker, not a cron job

An `asyncio` task waking every 60 seconds, querying for sessions past their per-mode
idle limit. Ten lines, in-process, and precise to the second rather than to whatever
granularity a scheduler offers.

### Debounce

Adopted from CaseMentor: wait a few seconds for a follow-up before answering, so
rapid-fire typing collapses into one turn instead of three. This matters most in
`/idea` mode, where fragments arrive in bursts, and it cuts API calls for free.

---

## 5. Data model

Unchanged from the tested schema in `infra/schema.sql`.

- **`sessions`** id, chat_id, mode, state, idle_limit_minutes, timestamps,
  close_reason, notion_page_id. A partial unique index allows at most one open session
  per chat, which also removes the duplicate-session race.
- **`turns`** session_id, role, content, created_at.
- **`session_summaries`** the Opus output, kept locally as well as in Notion, because
  hitting the Notion API on every turn would be far too slow.
- **`memory_chunks`** the permanent, retrievable text. Deliberately holds no vector.
- **`chunk_embeddings`** vectors keyed by `(chunk_id, model)`, so two embedding models
  can coexist and switching is an insert, a config flip, and a delete.
- **`app_config`** key/value: active embedding model, both idle limits, how many
  summaries to inject.

### Notion database

| Property | Type |
|---|---|
| Title | title |
| Date | date |
| Mode | select: `Normal` / `Idea` |
| Domains | multi-select |
| Opening question | text |
| Key insights | text |
| Open threads | text |
| Sources | url |
| Turn count | number |
| Close reason | select: `Quit` / `Timeout` |
| Related sessions | relation to self (created now, populated later) |
| *page body* | full transcript |

Provisioned by `scripts/notion_provision.py` so anyone cloning gets the right schema
without building it by hand. Notion is optional: a blank `NOTION_TOKEN` disables
archiving, and sessions still work.

Constraint: the Notion API caps rich text at 2000 characters per block and 100 blocks
per request, so transcripts need chunking and a paginated append.

---

## 6. Session lifecycle

```
   (first message)          /quit  or  reaper tick
        |                          |
        v                          v
     active ------------------> closing ------> closed
        ^                                          |
        +--------- next message starts a new ------+
```

`/quit` and the reaper can fire simultaneously. Two guards, deliberately redundant:

1. **An in-process `asyncio` lock per chat**, which handles it in the normal case
2. **A conditional update**, which handles restarts, crashes mid-close, and any future
   second instance:

```sql
UPDATE sessions SET state = 'closing', close_reason = $1
 WHERE id = $2 AND state = 'active'
 RETURNING id;
```

No row returned means someone else claimed it: exit quietly. Verified against the live
database: the first claim returns the session, the second returns nothing.

Messages arriving during `closing` are held and become the first turn of the next
session, never dropped.

---

## 7. Configuration and secrets

Everything sensitive lives in `.env`, which is gitignored. `.env.example` ships with
blanks and comments.

| Variable | Notes |
|---|---|
| `ANTHROPIC_API_KEY` | required |
| `TELEGRAM_BOT_TOKEN` | required, from @BotFather |
| `TELEGRAM_ALLOWED_CHAT_IDS` | **empty means nobody.** Fails closed on purpose |
| `POSTGRES_PASSWORD` | required |
| `NOTION_TOKEN`, `NOTION_DATABASE_ID` | optional; blank disables archiving |
| `ANTHROPIC_MODEL`, `SYNTHESIS_MODEL` | defaults to Sonnet 5 / Opus 5 |
| `DEBOUNCE_SECONDS` | default 4 |
| `OLLAMA_URL` | default `http://host.docker.internal:11434` |

**The allowlist is the security boundary.** Telegram bot usernames are searchable, so
an open bot lets a stranger spend your Anthropic credits and write into your Notion.
Empty allowlist rejects everyone, including you, which is the correct default.

### Public repo, private notes

Same split as case-mentor. Public: README, `docs/00-architecture.md`,
`docs/01-agent-behavior.md`, the prompts, the code. Gitignored as operator notes:
`docs/02-infrastructure.md`, which names a real hostname, a tunnel UUID, and local
absolute paths.

---

## 8. Deferred

- Native web search during a session. Omitted from v1 rather than guessing at the tool
  schema. See `01-agent-behavior.md` §6, flagged for calibration.
- Auto-populating `Related sessions`. The property exists so the schema never migrates.
- Voice notes (Telegram to Whisper to the same pipeline).
- Weekly cross-session digest.

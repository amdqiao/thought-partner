# ThoughtPartner

A Telegram bot for cross-domain, exploratory thinking. It extends your ideas, argues when your reasoning breaks, remembers what you thought months ago, and (optionally) files every session to Notion.

One Python service, one Postgres database, Claude doing the thinking. It long-polls Telegram outbound, so there is no webhook, no tunnel, and no public URL: it runs on a laptop behind NAT exactly as it runs on a server.

Built for one person. If it is useful to you, it is yours to run.


## Two modes

**Normal mode.** Say what you're thinking. It builds on the idea rather than grading it, and pushes back on exactly three things: a broken premise (stated or unstated), a factual error, or an analogy whose causal mapping does not transfer.

Never because something is unconventional or against consensus. Unconventional is the product. Ends on `/quit` or 25 idle minutes.

**`/idea` mode.** Drop a fleeting thought with zero pushback. "Got it." is the whole reply.
The window stays open 9 minutes and resets on every message, so follow-ups and
half-sent thoughts land in one record.

If the closing synthesis finds something genuinely wrong with a captured idea, it is
stored rather than thrown back at you, and raised in a later full session. Frictionless
capture only works if it stays frictionless.


## Setup

**1. Prerequisites.** Docker, and [Ollama](https://ollama.com) on the host for local
embeddings. Nothing you write is sent to an embedding vendor.

```bash
ollama pull nomic-embed-text
```

**2. Configure.**

```bash
cp .env.example .env
```

Fill in four values:

| Variable | Where to get it |
|---|---|
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com) |
| `TELEGRAM_BOT_TOKEN` | [@BotFather](https://t.me/BotFather), `/newbot` |
| `TELEGRAM_ALLOWED_CHAT_IDS` | [@userinfobot](https://t.me/userinfobot) |
| `POSTGRES_PASSWORD` | any long random string |

**3. Notion (optional).** Skip and the bot works fully; sessions still synthesize and still feed cross-session memory. You just get no Notion page.

To enable: create an internal integration at
[notion.so/my-integrations](https://www.notion.so/my-integrations), put its secret in
`.env` as `NOTION_TOKEN`, then share a parent page with that integration and run:

```bash
python3 scripts/notion_provision.py <parent_page_id>
```

It builds the database with all eleven properties and prints the `NOTION_DATABASE_ID`
to paste back into `.env`.

**4. Start.**

```bash
docker compose up -d
```

Message your bot.


## Configuration

| Variable | Default | Notes |
|---|---|---|
| `ANTHROPIC_MODEL` | `claude-sonnet-5` | per-turn dialogue |
| `SYNTHESIS_MODEL` | `claude-opus-5` | one call per session close |
| `DEBOUNCE_SECONDS` | `4` | collapses rapid typing into one turn |
| `IDLE_MINUTES_NORMAL` | `25` | resets on every message |
| `IDLE_MINUTES_IDEA` | `9` | resets on every message |
| `HARD_STOP_MIN` | `240` | absolute session cap |
| `RETRIEVAL_TOP_K` | `4` | chunks injected per turn |
| `HEALTH_PORT` | `8080` | loopback only |

**On the allowlist.** Bot usernames are searchable. An open bot lets a stranger spend
your API credits and write into your Notion, so `TELEGRAM_ALLOWED_CHAT_IDS` fails
closed: empty rejects everyone, including you.


## Design specs

**Appreciation is demonstrated, never stated.** "That's fascinating" costs nothing, so it means nothing. Engaging seriously with an idea is the appreciation. Praise openers
are banned in the prompt.

**Analogies get their mapping checked, not their existence questioned.** The useful question is never "is this analogy imperfect" (they all are) but "is the imperfect part the part you're standing on."

**An anti-pedantry bar on unstated premises.** Every claim rests on unspoken assumptions and naming them all is a tic. The bar: would this premise being false change the conclusion?

**Vectors live apart from text.** `memory_chunks` holds permanent text and no vector; `chunk_embeddings` holds vectors keyed by model. Changing embedding model is an insert, a config change, and a delete, with both models coexisting during the swap.

**Closing is idempotent by construction.** `/quit` and the idle reaper can fire in the same instant. A single conditional `UPDATE ... WHERE state = 'active'` means the loser changes zero rows and exits, instead of writing a second Notion page.

Detail in [docs/00-architecture.md](docs/00-architecture.md) and [docs/01-agent-behavior.md](docs/01-agent-behavior.md). The prompts are plain Markdown in [prompts/](prompts/).


## License

MIT or Apache-2.0, at your option.

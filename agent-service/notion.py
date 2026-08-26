"""
Notion archive.

Entirely optional: with NOTION_TOKEN blank, every function here is a no-op and the
rest of the system carries on. The transcript is safe in Postgres regardless, so a
Notion outage degrades the archive rather than losing a session.
"""

import datetime as dt

import httpx

import config

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"

# Notion caps rich text at 2000 characters per block, and 100 blocks per request.
BLOCK_CHARS = 1900
BLOCKS_PER_REQUEST = 90


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {config.NOTION_TOKEN}",
        "Notion-Version": VERSION,
        "Content-Type": "application/json",
    }


def _rich(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text[:BLOCK_CHARS]}}]


def _paragraph(text: str) -> dict:
    return {
        "object": "block",
        "type": "paragraph",
        "paragraph": {"rich_text": _rich(text)},
    }


def _transcript_blocks(transcript: list[dict[str, str]]) -> list[dict]:
    """One block per turn, splitting any turn longer than Notion's per-block limit."""
    blocks: list[dict] = []
    for turn in transcript:
        who = "You" if turn["role"] == "user" else "ThoughtPartner"
        body = f"{who}: {turn['content']}"
        while body:
            blocks.append(_paragraph(body[:BLOCK_CHARS]))
            body = body[BLOCK_CHARS:]
    return blocks


def _properties(summary: dict, mode: str, close_reason: str, turns: int) -> dict:
    return {
        "Title": {"title": _rich(summary.get("title") or "Untitled session")},
        "Date": {"date": {"start": dt.date.today().isoformat()}},
        "Mode": {"select": {"name": "Idea" if mode == "idea" else "Normal"}},
        "Domains": {
            "multi_select": [
                {"name": str(d)[:100]} for d in (summary.get("domains") or [])[:10]
            ]
        },
        "Opening question": {"rich_text": _rich(summary.get("opening_question") or "")},
        "Key insights": {"rich_text": _rich(summary.get("key_insights") or "")},
        "Open threads": {"rich_text": _rich(summary.get("open_threads") or "")},
        "Turn count": {"number": turns},
        "Close reason": {
            "select": {"name": "Quit" if close_reason == "quit" else "Timeout"}
        },
    }


async def archive(
    summary: dict,
    mode: str,
    close_reason: str,
    transcript: list[dict[str, str]],
) -> str | None:
    """
    Write one session to Notion. Returns the page URL, or None when disabled or failed.

    Never raises: a failed archive should not stop the session from closing cleanly.
    """
    if not config.NOTION_ENABLED:
        return None

    blocks = _transcript_blocks(transcript)
    try:
        async with httpx.AsyncClient(timeout=60) as http:
            r = await http.post(
                f"{API}/pages",
                headers=_headers(),
                json={
                    "parent": {"database_id": config.NOTION_DATABASE_ID},
                    "properties": _properties(summary, mode, close_reason, len(transcript)),
                    "children": blocks[:BLOCKS_PER_REQUEST],
                },
            )
            if r.status_code >= 400:
                print(f"[notion] create failed {r.status_code}: {r.text[:400]}", flush=True)
                return None
            page = r.json()
            page_id = page["id"]

            # Anything past the first request goes on in further batches.
            rest = blocks[BLOCKS_PER_REQUEST:]
            while rest:
                batch, rest = rest[:BLOCKS_PER_REQUEST], rest[BLOCKS_PER_REQUEST:]
                a = await http.patch(
                    f"{API}/blocks/{page_id}/children",
                    headers=_headers(),
                    json={"children": batch},
                )
                if a.status_code >= 400:
                    print(f"[notion] append failed: {a.text[:300]}", flush=True)
                    break

            return page.get("url")
    except Exception as e:
        print(f"[notion] {e}", flush=True)
        return None

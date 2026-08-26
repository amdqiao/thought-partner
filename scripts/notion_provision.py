#!/usr/bin/env python3
"""
Create the ThoughtPartner session database in Notion, with the exact properties the
agent writes to.

Building this by hand means eleven properties with names that have to match the code
character for character. This does it once, correctly.

    python3 scripts/notion_provision.py <parent_page_id>

The parent page id is in its URL: the 32 hex characters at the end, with or without
dashes. Share that page with your integration first, or Notion will refuse.

Reads NOTION_TOKEN from the environment, or from .env in the repo root.
Standard library only: no install step.
"""

import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
ROOT = pathlib.Path(__file__).resolve().parent.parent


def token() -> str:
    value = os.getenv("NOTION_TOKEN", "").strip()
    if not value:
        env = ROOT / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.startswith("NOTION_TOKEN="):
                    value = line.split("=", 1)[1].strip()
                    break
    if not value:
        sys.exit(
            "NOTION_TOKEN is not set.\n"
            "Create an internal integration at https://www.notion.so/my-integrations,\n"
            "then put its secret in .env as NOTION_TOKEN=..."
        )
    return value


def call(method: str, path: str, payload: dict) -> dict:
    request = urllib.request.Request(
        f"{API}{path}",
        data=json.dumps(payload).encode(),
        method=method,
        headers={
            "Authorization": f"Bearer {token()}",
            "Notion-Version": VERSION,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:600]
        if e.code == 404:
            sys.exit(
                f"Notion returned 404.\n{body}\n\n"
                "Most likely the parent page is not shared with your integration.\n"
                "Open the page, click the ... menu, Connections, and add it."
            )
        sys.exit(f"Notion {e.code}: {body}")


PROPERTIES = {
    "Title": {"title": {}},
    "Date": {"date": {}},
    "Mode": {
        "select": {
            "options": [
                {"name": "Normal", "color": "blue"},
                {"name": "Idea", "color": "yellow"},
            ]
        }
    },
    # The payoff property. Filtering on it over months is how you see which
    # combinations of fields you keep circling back to.
    "Domains": {"multi_select": {}},
    "Opening question": {"rich_text": {}},
    "Key insights": {"rich_text": {}},
    "Open threads": {"rich_text": {}},
    "Sources": {"url": {}},
    "Turn count": {"number": {"format": "number"}},
    "Close reason": {
        "select": {
            "options": [
                {"name": "Quit", "color": "green"},
                {"name": "Timeout", "color": "gray"},
            ]
        }
    },
}


def page_id(raw: str) -> str | None:
    """
    Accept a bare id, a dashed UUID, or a pasted Notion URL.

    Anchored at the end rather than scanning the whole string: a page slug can itself
    be valid hex ("Deadbeef-Cafe-<id>"), and an unanchored search would happily match
    32 characters starting in the wrong place.
    """
    tail = raw.split("?")[0].rstrip("/").split("/")[-1].replace("-", "")
    match = re.search(r"([0-9a-fA-F]{32})$", tail)
    return match.group(1).lower() if match else None


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__.strip())

    parent = page_id(sys.argv[1])
    if not parent:
        sys.exit(
            "Could not find a page id in that.\n"
            "Open the page in Notion, copy its URL, and pass the whole thing, or just\n"
            "the 32 characters at the end of it."
        )

    database = call(
        "POST",
        "/databases",
        {
            "parent": {"type": "page_id", "page_id": parent},
            "title": [{"type": "text", "text": {"content": "ThoughtPartner Sessions"}}],
            "description": [
                {
                    "type": "text",
                    "text": {
                        "content": "One row per thinking session. Insights are claims "
                        "arrived at, not meeting minutes."
                    },
                }
            ],
            "properties": PROPERTIES,
        },
    )

    database_id = database["id"]

    # A self-relation cannot be declared until the database exists and has an id.
    # Created now, populated later, so the schema never needs migrating for it.
    call(
        "PATCH",
        f"/databases/{database_id}",
        {
            "properties": {
                "Related sessions": {
                    "relation": {"database_id": database_id, "single_property": {}}
                }
            }
        },
    )

    print("Created 'ThoughtPartner Sessions'")
    print(f"  {database.get('url', '')}")
    print()
    print("Add this to .env:")
    print(f"  NOTION_DATABASE_ID={database_id}")


if __name__ == "__main__":
    main()

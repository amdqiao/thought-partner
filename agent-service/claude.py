"""
Anthropic Messages API, called directly over REST.

No SDK and no MCP: this service needs plain chat plus one structured-output call, and
httpx makes both obvious to read. Fewer layers between the prompt and the wire.
"""

import json
import pathlib
import re
from typing import Any

import httpx

import config

URL = "https://api.anthropic.com/v1/messages"
PROMPTS = pathlib.Path(__file__).parent / "prompts"

_cache: dict[str, str] = {}


def prompt(name: str) -> str:
    """Load a prompt from prompts/*.md, cached after first read."""
    if name not in _cache:
        _cache[name] = (PROMPTS / f"{name}.md").read_text()
    return _cache[name]


def _headers() -> dict[str, str]:
    return {
        "x-api-key": config.ANTHROPIC_API_KEY,
        "anthropic-version": config.ANTHROPIC_VERSION,
        "content-type": "application/json",
    }


async def _post(payload: dict[str, Any], timeout: float) -> dict:
    async with httpx.AsyncClient(timeout=timeout) as http:
        r = await http.post(URL, headers=_headers(), json=payload)
        if r.status_code >= 400:
            # The body carries the actual reason (bad model id, overloaded, rate limit).
            # It never contains the key, which lives in the header.
            raise RuntimeError(f"anthropic {r.status_code}: {r.text[:500]}")
        return r.json()


def _text_of(body: dict) -> str:
    return "\n".join(
        b.get("text", "") for b in body.get("content", []) if b.get("type") == "text"
    ).strip()


async def reply(system: str, messages: list[dict[str, str]]) -> str:
    """One conversational turn."""
    payload = {
        "model": config.MODEL,
        "max_tokens": config.MAX_TOKENS,
        "temperature": 1,
        # The system block is large and byte-identical across every turn of a session,
        # so caching it is a straight cost and latency win for a few lines.
        "system": [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ],
        "messages": messages,
    }
    return _text_of(await _post(payload, timeout=120))


def _loads(raw: str) -> dict:
    """Parse JSON that may arrive wrapped in prose or a code fence."""
    raw = raw.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)\s*```", raw, re.S)
    if fenced:
        raw = fenced.group(1)
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        raw = raw[start : end + 1]
    return json.loads(raw)


async def synthesize(mode: str, transcript: list[dict[str, str]]) -> dict:
    """
    The one Opus call per session.

    Runs once, so slow and expensive is the right trade: this call decides whether the
    archive is worth anything in a year.
    """
    conversation = "\n\n".join(
        f"{'AMANDA' if t['role'] == 'user' else 'AGENT'}: {t['content']}"
        for t in transcript
    )
    payload = {
        "model": config.SYNTHESIS_MODEL,
        "max_tokens": 2048,
        "temperature": 1,
        "system": prompt("synthesis"),
        "messages": [
            {
                "role": "user",
                "content": (
                    f"Session mode: {mode}\n\n"
                    f"Transcript:\n\n{conversation}\n\n"
                    "Return the JSON object now, and nothing else."
                ),
            }
        ],
    }
    raw = _text_of(await _post(payload, timeout=300))
    try:
        data = _loads(raw)
    except Exception as e:
        # A failed synthesis must not cost the session. Fall back to something
        # recoverable: the transcript is already safe in Postgres either way.
        print(f"[synthesis] unparseable, falling back: {e}", flush=True)
        return {
            "title": "Unparsed session",
            "domains": [],
            "opening_question": "",
            "key_insights": raw[:2000],
            "open_threads": "",
            "sources": [],
            "deferred_pushback": "",
        }
    data.setdefault("domains", [])
    data.setdefault("sources", [])
    for key in ("title", "opening_question", "key_insights", "open_threads",
                "deferred_pushback"):
        data.setdefault(key, "")
    # Capture mode must never surface a critique in-channel; it is stored instead.
    if mode != "idea":
        data["deferred_pushback"] = ""
    return data

"""
Embeddings and semantic retrieval.

Embeddings are produced by Ollama on the host, so session text never leaves the
machine. That is the whole reason for choosing a local model over a hosted one: the
content here is private thinking, and the quality difference at one person's corpus
size is not perceptible.
"""

import httpx

import config
import db


async def embed(text: str) -> list[float] | None:
    """
    Embed one string, or None if Ollama is unreachable.

    Returns None rather than raising: losing retrieval degrades the agent, but it
    should never take down a conversation that is otherwise working.
    """
    text = (text or "").strip()
    if not text:
        return None
    async with httpx.AsyncClient(timeout=60) as http:
        # Newer Ollama exposes /api/embed; older builds only have /api/embeddings.
        try:
            r = await http.post(
                f"{config.OLLAMA_URL}/api/embed",
                json={"model": config.EMBEDDING_MODEL, "input": text},
            )
            if r.status_code == 200:
                got = r.json().get("embeddings") or []
                if got and got[0]:
                    return got[0]
        except Exception:
            pass
        try:
            r = await http.post(
                f"{config.OLLAMA_URL}/api/embeddings",
                json={"model": config.EMBEDDING_MODEL, "prompt": text},
            )
            if r.status_code == 200:
                return r.json().get("embedding") or None
        except Exception as e:
            print(f"[embed] ollama unreachable: {e}", flush=True)
    return None


async def remember(session_id, summary: dict) -> None:
    """
    Write a closed session's insights into the retrievable store.

    Insights are embedded, not the raw transcript: a distilled claim retrieves far
    better than the chatter around it.
    """
    insights = (summary.get("key_insights") or "").strip()
    if insights:
        vec = await embed(insights)
        if vec:
            await db.save_chunk(session_id, insights, "insight", vec)

    critique = (summary.get("deferred_pushback") or "").strip()
    if critique:
        vec = await embed(critique)
        if vec:
            # Stored with status 'pending'. Never sent to Telegram at capture time;
            # surfaced in a later normal session when it is relevant.
            await db.save_chunk(session_id, critique, "deferred_pushback", vec)


async def recall(query: str, session_id) -> tuple[str, list]:
    """
    Retrieve context for the current message.

    Pre-fetch on every turn, v1. The alternative (letting the model call retrieval as a
    tool) is better quality but needs a tool loop; keeping this behind one function is
    what makes that upgrade local rather than structural.

    Returns the context block and the ids of any deferred critiques included, so the
    caller can mark them raised once they have actually been shown.
    """
    vec = await embed(query)
    if not vec:
        return "", []

    rows = await db.search_chunks(vec, config.RETRIEVAL_TOP_K, exclude_session=session_id)
    if not rows:
        return "", []

    lines, raised = [], []
    for r in rows:
        # Cosine distance. Past ~0.6 the "match" is usually noise, and a forced
        # connection is worse than no connection at all.
        if r["distance"] > 0.6:
            continue
        when = r["created_at"].strftime("%B %-d")
        if r["kind"] == "deferred_pushback" and r["status"] == "pending":
            lines.append(f"[PENDING CRITIQUE, from your note on {when}] {r['chunk_text']}")
            raised.append(r["id"])
        else:
            lines.append(f"[from {when}] {r['chunk_text']}")

    if not lines:
        return "", []
    return "\n\n".join(lines), raised


async def recent_context(session_id) -> str:
    """The last few session summaries, injected at every turn."""
    rows = await db.recent_summaries(config.SUMMARIES_INJECTED, exclude_session=session_id)
    if not rows:
        return ""
    out = []
    for r in rows:
        domains = ", ".join(r["domains"] or [])
        when = r["created_at"].strftime("%B %-d")
        out.append(
            f"[{when}] {r['title']}"
            + (f" ({domains})" if domains else "")
            + (f"\n{r['key_insights']}" if r["key_insights"] else "")
            + (f"\nOpen: {r['open_threads']}" if r["open_threads"] else "")
        )
    return "\n\n".join(out)

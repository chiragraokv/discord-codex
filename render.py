"""Discord-safe output formatting."""
from __future__ import annotations


def chunks(text: str, limit: int = 1900):
    if not text: return []
    result = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut < limit // 2: cut = text.rfind("\n", 0, limit)
        if cut < limit // 2: cut = limit
        result.append(text[:cut]); text = text[cut:].lstrip("\n")
    if text: result.append(text)
    return result


async def send_long(channel, text, **kwargs):
    messages = []
    for part in chunks(text): messages.append(await channel.send(part, **kwargs))
    return messages

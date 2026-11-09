from __future__ import annotations

import re

_SENTENCE_SPLIT_RE = re.compile(r'''(?<=[.!?])\s+(?=[A-Z0-9"'\u2018\u201c])|\n+''')


def wrap_words(text: str, max_chars: int) -> list[str]:
    """Split on whitespace into chunks of at most `max_chars` (a single longer word stays whole, then is cut)."""
    chunks: list[str] = []
    current = ""
    for word in text.split():
        while len(word) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(word[:max_chars])
            word = word[max_chars:]
        if current and len(current) + 1 + len(word) > max_chars:
            chunks.append(current)
            current = word
        else:
            current = word if not current else f"{current} {word}"
    if current:
        chunks.append(current)
    return chunks


def split_sentences(text: str, max_chars: int = 300) -> list[str]:
    text = text.strip()
    if not text:
        return []
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if part.strip()]
    result: list[str] = []
    for part in parts or [text]:
        result.extend(wrap_words(part, max_chars) if len(part) > max_chars else [part])
    return result

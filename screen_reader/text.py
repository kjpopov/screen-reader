from __future__ import annotations

import re
from collections.abc import Iterator

_SENTENCE_SPLIT_RE = re.compile(r'''(?<=[.!?])\s+(?=[A-Z0-9"'\u2018\u201c])|\n+''')


def _chunks(text: str, max_chars: int) -> Iterator[tuple[int, str]]:
    """Keep the original word index even when a token spans several chunks."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    current = ""
    start = 0
    for index, word in enumerate(text.split()):
        if current and len(current) + 1 + len(word) > max_chars:
            yield start, current
            current = ""
        if not current:
            start = index
        while len(word) > max_chars:
            yield index, word[:max_chars]
            word = word[max_chars:]
        current = f"{current} {word}" if current else word
    if current:
        yield start, current


def wrap_words(text: str, max_chars: int) -> list[str]:
    return [chunk for _, chunk in _chunks(text, max_chars)]


def indexed_sentences(text: str, max_chars: int = 300) -> Iterator[tuple[int, str]]:
    offset = 0
    for part in _SENTENCE_SPLIT_RE.split(text.strip()):
        part = part.strip()
        if not part:
            continue
        if len(part) <= max_chars:
            yield offset, part
        else:
            for index, chunk in _chunks(part, max_chars):
                yield offset + index, chunk
        offset += len(part.split())


def split_sentences(text: str, max_chars: int = 300) -> list[str]:
    return [sentence for _, sentence in indexed_sentences(text, max_chars)]

from __future__ import annotations

import re

_SENTENCE_SPLIT_RE = re.compile(r'''(?<=[.!?])\s+(?=[A-Z0-9"'\u2018\u201c])|\n+''')


def split_sentences(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    parts = [part.strip() for part in _SENTENCE_SPLIT_RE.split(text) if part.strip()]
    return parts or [text]

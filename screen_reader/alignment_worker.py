from __future__ import annotations

import unicodedata

_MODEL = _BUNDLE = _DICTIONARY = _DEVICE = None


def _load():
    global _MODEL, _BUNDLE, _DICTIONARY, _DEVICE
    if _MODEL is not None:
        return
    import torch
    import torchaudio
    _DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    _BUNDLE = torchaudio.pipelines.MMS_FA
    _MODEL = _BUNDLE.get_model(with_star=False).to(_DEVICE).eval()
    _DICTIONARY = _BUNDLE.get_dict(star=None)


def _romanize(word: str) -> str:
    value = unicodedata.normalize("NFKD", word.lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return "".join(c for c in value if c.isalpha() or c == "'")


def align(pcm: bytes, sample_rate: int, channels: int, text: str) -> list[dict]:
    import numpy as np
    import torch
    import torchaudio.functional as F
    _load()
    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    waveform = torch.from_numpy(audio).unsqueeze(0)
    if sample_rate != _BUNDLE.sample_rate:
        waveform = F.resample(waveform, sample_rate, _BUNDLE.sample_rate)
    waveform = waveform.to(_DEVICE)
    with torch.inference_mode():
        emission, _ = _MODEL(waveform)

    original = text.split()
    folded = [_romanize(word) for word in original]
    keep = [(i, word) for i, word in enumerate(folded)
            if word and all(char in _DICTIONARY for char in word)]
    if not keep:
        return []
    tokens = [_DICTIONARY[char] for _, word in keep for char in word]
    targets = torch.tensor([tokens], dtype=torch.int32, device=_DEVICE)
    alignments, scores = F.forced_align(emission, targets, blank=0)
    spans = F.merge_tokens(alignments[0], scores[0].exp())
    ratio = waveform.size(1) / emission.size(1) / _BUNDLE.sample_rate

    result, cursor = [], 0
    for (index, word) in keep:
        word_spans = spans[cursor:cursor + len(word)]
        cursor += len(word)
        if word_spans:
            result.append({"word": original[index], "wordIndex": index,
                           "start": round(word_spans[0].start * ratio, 3),
                           "end": round(word_spans[-1].end * ratio, 3)})
    return result


def worker_main(conn) -> None:
    """Child-process loop: receive jobs over `conn`, send back ("ok", words) or ("error", text)."""
    while True:
        try:
            job = conn.recv()
        except (EOFError, OSError):
            return
        try:
            result = ("ok", align(*job))
        except Exception as exc:
            result = ("error", repr(exc))
        try:
            conn.send(result)
        except (BrokenPipeError, OSError):
            return

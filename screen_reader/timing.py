"""Approximate word onsets in one sentence of mono PCM16 audio."""

import numpy as np


def estimate_word_starts(words: list[str], pcm: bytes, sample_rate: int) -> list[float]:
    # Use 20 ms windows. A relative threshold works across both Woof voices.
    samples = np.frombuffer(pcm, dtype="<i2")
    if not samples.size or not words:
        return []
    window = max(1, round(sample_rate * 0.020))
    amplitudes = np.abs(samples.astype(np.int32))
    peaks = np.maximum.reduceat(amplitudes, np.arange(0, samples.size, window))
    active = np.flatnonzero(peaks > peaks.max() * 0.025)

    # Digits expand into spoken words. Ignore punctuation and give short words
    # a little extra time relative to their letter count.
    weights = [1 + sum(5 if c.isdigit() else int(c.isalpha()) for c in word) for word in words]
    fractions = (np.cumsum(weights) - weights) / sum(weights)
    if not active.size:
        return (fractions * samples.size / sample_rate).tolist()

    # Count brief closures within speech, but skip longer pauses. Map back to
    # the original clock so neither playback nor the downloaded WAV is trimmed.
    breaks = np.flatnonzero(np.diff(active) > 7)  # At least 140 ms quiet.
    starts = np.r_[active[0], active[breaks + 1]] * window
    ends = np.r_[(active[breaks] + 1) * window, min((active[-1] + 1) * window, samples.size)]
    speech = np.cumsum(ends - starts)
    offsets = fractions * speech[-1]
    segments = np.searchsorted(speech, offsets, side="right")
    return ((offsets + (ends - speech)[segments]) / sample_rate).tolist()

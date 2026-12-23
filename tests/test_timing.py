import numpy as np
import pytest

from screen_reader.timing import estimate_word_starts


def test_excludes_silence_and_pauses_without_changing_clock():
    # Two 400 ms phrases with a 300 ms pause, padded at both ends.
    voice = np.full(400, -32768)
    pcm = np.r_[np.zeros(200), voice, np.zeros(300), voice, np.zeros(500)].astype("<i2")
    starts = estimate_word_starts(["go"] * 4, pcm.tobytes(), 1000)
    assert starts == pytest.approx([0.2, 0.4, 0.9, 1.1])


def test_short_closures_count_as_speech():
    pcm = np.ones(400, dtype="<i2")
    pcm[80:180] = 0
    assert estimate_word_starts(["go", "on"], pcm.tobytes(), 1000) == [0, 0.2]


def test_silent_audio_falls_back_to_word_weights():
    starts = estimate_word_starts(["a", "1", "b"], bytes(2000), 1000)
    assert starts == pytest.approx([0, 0.2, 0.8])
    assert estimate_word_starts(["a"], b"", 1000) == []

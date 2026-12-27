import io
import wave

import numpy as np

from screen_reader.engine import float_to_pcm16, pcm16_to_wav


def test_float_to_pcm16_clips_and_rounds():
    pcm = np.frombuffer(
        float_to_pcm16(np.array([0.0, 1.0, -1.0, 2.0, -2.0], dtype=np.float32)),
        dtype="<i2",
    )
    assert pcm.tolist() == [0, 32767, -32767, 32767, -32767]


def test_pcm16_to_wav_roundtrip():
    pcm = b"\x01\x00\x02\x00"
    with wave.open(io.BytesIO(pcm16_to_wav(pcm))) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (
            24000,
            1,
            2,
        )
        assert wav.readframes(wav.getnframes()) == pcm

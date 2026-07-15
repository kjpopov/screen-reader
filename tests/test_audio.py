import struct

import pytest

from pocket_reader.audio import parse_wav
from pocket_reader.errors import InvalidWav


def chunk(
    name: bytes,
    payload: bytes,
) -> bytes:
    padding = (
        b"\0"
        if len(payload) % 2
        else b""
    )

    return (
        name
        + struct.pack("<I", len(payload))
        + payload
        + padding
    )


def pcm_format_chunk(
    sample_rate: int = 24000,
    channels: int = 1,
    bits_per_sample: int = 16,
) -> bytes:
    bytes_per_sample = (
        bits_per_sample + 7
    ) // 8

    block_align = (
        channels * bytes_per_sample
    )

    byte_rate = (
        sample_rate * block_align
    )

    return struct.pack(
        "<HHIIHH",
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
    )


def make_riff(body: bytes) -> bytes:
    wave_body = b"WAVE" + body

    return (
        b"RIFF"
        + struct.pack(
            "<I",
            len(wave_body),
        )
        + wave_body
    )


def test_parse_normal_pcm_wav():
    pcm = b"\x01\x02\x03\x04"

    wav = make_riff(
        chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + chunk(
            b"data",
            pcm,
        )
    )

    parsed = parse_wav(wav)

    assert parsed.sample_rate == 24000
    assert parsed.channels == 1
    assert parsed.bits_per_sample == 16
    assert parsed.pcm == pcm


def test_parse_wav_walks_chunks_instead_of_assuming_44_byte_header():
    pcm = b"\x01\x02"

    wav = make_riff(
        chunk(
            b"JUNK",
            b"abc",
        )
        + chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + chunk(
            b"data",
            pcm,
        )
    )

    parsed = parse_wav(wav)

    assert parsed.sample_rate == 24000
    assert parsed.channels == 1
    assert parsed.bits_per_sample == 16
    assert parsed.pcm == pcm


def test_accepts_streaming_wav_data_size():
    pcm = b"\x01\x02\x03\x04"

    body = (
        chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + b"data"
        + struct.pack(
            "<I",
            0xFFFFFFFF,
        )
        + pcm
    )

    wav = make_riff(body)

    parsed = parse_wav(wav)

    assert parsed.sample_rate == 24000
    assert parsed.channels == 1
    assert parsed.bits_per_sample == 16
    assert parsed.pcm == pcm


def test_accepts_oversized_final_data_chunk():
    pcm = b"\x01\x02\x03\x04"

    body = (
        chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + b"data"
        + struct.pack(
            "<I",
            len(pcm) + 1000,
        )
        + pcm
    )

    wav = make_riff(body)

    parsed = parse_wav(wav)

    assert parsed.pcm == pcm


def test_streaming_data_chunk_logs_debug_message(
    caplog,
):
    pcm = b"\x01\x02\x03\x04"

    body = (
        chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + b"data"
        + struct.pack(
            "<I",
            0xFFFFFFFF,
        )
        + pcm
    )

    wav = make_riff(body)

    with caplog.at_level(
        logging_level := "DEBUG",
        logger="pocket_reader.audio",
    ):
        parsed = parse_wav(wav)

    assert logging_level == "DEBUG"
    assert parsed.pcm == pcm

    assert (
        "Accepting streaming WAV data chunk"
        in caplog.text
    )

    assert (
        "declared_size=4294967295"
        in caplog.text
    )


def test_rejects_non_wav():
    with pytest.raises(
        InvalidWav,
        match="RIFF",
    ):
        parse_wav(b"not wav")


def test_rejects_truncated_non_data_chunk():
    body = (
        b"fmt "
        + struct.pack(
            "<I",
            100,
        )
        + b"\x00\x01"
    )

    wav = make_riff(body)

    with pytest.raises(
        InvalidWav,
        match=r"Truncated.*fmt",
    ):
        parse_wav(wav)


def test_rejects_incomplete_pcm_frame():
    # Mono 16-bit PCM requires two bytes per complete frame.
    pcm = b"\x01\x02\x03"

    wav = make_riff(
        chunk(
            b"fmt ",
            pcm_format_chunk(),
        )
        + chunk(
            b"data",
            pcm,
        )
    )

    with pytest.raises(
        InvalidWav,
        match="incomplete audio frame",
    ):
        parse_wav(wav)


def test_rejects_invalid_block_alignment():
    fmt_payload = struct.pack(
        "<HHIIHH",
        1,
        1,
        24000,
        48000,
        4,
        16,
    )

    wav = make_riff(
        chunk(
            b"fmt ",
            fmt_payload,
        )
        + chunk(
            b"data",
            b"\x00\x00",
        )
    )

    with pytest.raises(
        InvalidWav,
        match="block alignment",
    ):
        parse_wav(wav)


def test_rejects_non_pcm_encoding():
    fmt_payload = struct.pack(
        "<HHIIHH",
        3,
        1,
        24000,
        96000,
        4,
        32,
    )

    wav = make_riff(
        chunk(
            b"fmt ",
            fmt_payload,
        )
        + chunk(
            b"data",
            b"\x00\x00\x00\x00",
        )
    )

    with pytest.raises(
        InvalidWav,
        match="Unsupported WAV encoding",
    ):
        parse_wav(wav)
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass

from .errors import InvalidWav


log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class WavData:
    sample_rate: int
    channels: int
    bits_per_sample: int
    pcm: bytes


def parse_wav(data: bytes) -> WavData:
    """
    Parse an uncompressed PCM RIFF/WAVE response.

    Streaming WAV producers may use an oversized placeholder for the final
    data chunk because its length was not known when the WAV header was
    generated. In that case, all remaining response bytes are treated as PCM.
    """
    if len(data) < 12:
        raise InvalidWav(
            "WAV response is shorter than the RIFF header."
        )

    if data[:4] != b"RIFF":
        raise InvalidWav("Response is not a RIFF file.")

    if data[8:12] != b"WAVE":
        raise InvalidWav("RIFF response is not a WAVE file.")

    offset = 12
    wav_format: tuple[int, int, int] | None = None
    pcm: bytes | None = None

    while offset + 8 <= len(data):
        chunk_id = data[offset : offset + 4]
        declared_size = struct.unpack_from(
            "<I",
            data,
            offset + 4,
        )[0]

        payload_start = offset + 8
        available_size = len(data) - payload_start
        payload_end = payload_start + declared_size

        if chunk_id == b"data":
            if available_size <= 0:
                raise InvalidWav(
                    "WAV data chunk contains no audio."
                )

            if payload_end > len(data):
                log.debug(
                    "Accepting streaming WAV data chunk: "
                    "declared_size=%d available_size=%d "
                    "total_response_size=%d",
                    declared_size,
                    available_size,
                    len(data),
                )

                pcm = data[payload_start:]
                break

            pcm = data[payload_start:payload_end]
            break

        if payload_end > len(data):
            raise InvalidWav(
                f"Truncated {chunk_id!r} WAV chunk: "
                f"declared {declared_size} bytes, "
                f"received {available_size}."
            )

        if chunk_id == b"fmt ":
            if declared_size < 16:
                raise InvalidWav(
                    f"Invalid fmt WAV chunk size: "
                    f"{declared_size}."
                )

            (
                audio_format,
                channels,
                sample_rate,
                _byte_rate,
                block_align,
                bits_per_sample,
            ) = struct.unpack_from(
                "<HHIIHH",
                data,
                payload_start,
            )

            if audio_format != 1:
                raise InvalidWav(
                    f"Unsupported WAV encoding "
                    f"{audio_format}; uncompressed PCM "
                    "is required."
                )

            if channels < 1:
                raise InvalidWav(
                    "WAV channel count must be positive."
                )

            if sample_rate < 1:
                raise InvalidWav(
                    "WAV sample rate must be positive."
                )

            if bits_per_sample not in (8, 16, 24, 32):
                raise InvalidWav(
                    f"Unsupported PCM sample width: "
                    f"{bits_per_sample} bits."
                )

            bytes_per_sample = (bits_per_sample + 7) // 8
            expected_block_align = (
                channels * bytes_per_sample
            )

            if block_align != expected_block_align:
                raise InvalidWav(
                    "Invalid WAV block alignment: "
                    f"expected {expected_block_align}, "
                    f"got {block_align}."
                )

            wav_format = (
                sample_rate,
                channels,
                bits_per_sample,
            )

        # RIFF chunks are padded to an even byte boundary.
        offset = payload_end + (declared_size & 1)

    if wav_format is None:
        raise InvalidWav(
            "WAV response is missing its fmt chunk."
        )

    if pcm is None:
        raise InvalidWav(
            "WAV response is missing its data chunk."
        )

    if not pcm:
        raise InvalidWav(
            "WAV data chunk is empty."
        )

    sample_rate, channels, bits_per_sample = wav_format

    bytes_per_sample = (bits_per_sample + 7) // 8
    bytes_per_frame = channels * bytes_per_sample

    if len(pcm) % bytes_per_frame != 0:
        raise InvalidWav(
            "WAV PCM payload ends in an incomplete "
            "audio frame: "
            f"{len(pcm)} bytes for a "
            f"{bytes_per_frame}-byte frame."
        )

    return WavData(
        sample_rate=sample_rate,
        channels=channels,
        bits_per_sample=bits_per_sample,
        pcm=pcm,
    )
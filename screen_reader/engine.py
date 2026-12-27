from __future__ import annotations

import asyncio
import io
import logging
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import kittencpp
import numpy as np

from .errors import ModelUnavailable, Overloaded, SynthesisFailed, ValidationError

log = logging.getLogger(__name__)

SAMPLE_RATE = 24000
CHANNELS = 1
BITS_PER_SAMPLE = 16


def float_to_pcm16(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1.0, 1.0) * 32767).round().astype("<i2").tobytes()


def pcm16_to_wav(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(CHANNELS)
        out.setsampwidth(BITS_PER_SAMPLE // 8)
        out.setframerate(sample_rate)
        out.writeframes(pcm)
    return buffer.getvalue()


MSG_OVERLOADED = "Server is busy. Please try again shortly."


class KittenEngine:
    """Serialize synthesis on one worker and bound the number of waiting requests."""

    def __init__(self, model_dir: str, max_requests: int, queue_timeout: float):
        self.max_requests = max_requests
        self.queue_timeout = queue_timeout
        self._active = 0
        self.model_dir = model_dir
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kitten")
        self._model = None

    @contextmanager
    def admit(self):
        """Reserve a request slot or raise Overloaded. Call from the event loop thread."""
        if self._active >= self.max_requests:
            raise Overloaded(MSG_OVERLOADED)
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1

    def open(self):
        try:
            self._model = kittencpp.Engine(self.model_dir)
            self.voices = self._model.voices
            if not self.voices or self._model.sample_rate != SAMPLE_RATE:
                raise ValueError("Incompatible Kitten voice pack or sample rate")
            self.default_voice = (
                "eleanor" if "eleanor" in self.voices else self.voices[0]
            )
        except Exception as exc:
            raise ModelUnavailable(
                "Speech model unavailable. Check the kittencpp wheel and Mini bundle."
            ) from exc

    async def stream(self, text, voice, resume_byte, consume):
        """Bridge a blocking native callback to an async PCM consumer, one chunk at a time."""
        loop = asyncio.get_running_loop()
        request = kittencpp.Request()
        deadline = time.monotonic() + self.queue_timeout
        started = loop.create_future()
        stopped = threading.Event()
        ready = threading.Event()
        chunks = asyncio.Queue(maxsize=1)

        def receive(chunk):
            pcm = float_to_pcm16(np.asarray(chunk.samples))
            ready.clear()
            if stopped.is_set():
                return
            loop.call_soon_threadsafe(chunks.put_nowait, (chunk, pcm))
            # Do not let the worker generate unbounded audio for a slow socket.
            ready.wait()

        def produce():
            if time.monotonic() > deadline:
                raise Overloaded(MSG_OVERLOADED)
            loop.call_soon_threadsafe(started.set_result, None)
            try:
                self._model.stream(
                    text, voice, receive, request=request, resume_byte=resume_byte
                )
            except Exception as exc:
                if not stopped.is_set():
                    log.warning("Kitten synthesis failed: %s", type(exc).__name__)
                    raise SynthesisFailed("Speech synthesis failed.") from exc

        job = loop.run_in_executor(self._executor, produce)

        def finished(_):
            if not stopped.is_set():
                chunks.put_nowait(None)

        job.add_done_callback(finished)
        delivered = False
        try:
            # The only worker may be blocked sending another client's audio.
            # Limit the queue wait independently of synthesis and playback time.
            done, _ = await asyncio.wait(
                {started, job},
                timeout=deadline - time.monotonic(),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                raise Overloaded(MSG_OVERLOADED)
            while (item := await chunks.get()) is not None:
                await consume(*item)
                delivered = True
                ready.set()
            await job
            if not delivered:
                raise ValidationError("No speech at the selected position.")
        finally:
            stopped.set()
            if not job.done():
                request.cancel()
                ready.set()
                job.cancel()
            elif not job.cancelled():
                job.exception()  # Observe concurrent failures even on disconnect.

    def close(self):
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self._model is not None:
            self._model.close()

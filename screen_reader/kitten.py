"""Optional native backend. All model access is serialized on one worker."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .engine import (
    MSG_MODEL_UNAVAILABLE,
    MSG_OVERLOADED,
    MSG_SYNTHESIS_FAILED,
    SAMPLE_RATE,
    Admission,
    float_to_pcm16,
)
from .errors import ModelUnavailable, Overloaded, SynthesisFailed, ValidationError

log = logging.getLogger(__name__)


class KittenEngine(Admission):
    def __init__(self, model_dir: str, max_requests: int, queue_timeout: float):
        super().__init__(max_requests, queue_timeout)
        self.model_dir = model_dir
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kitten")
        self._model = None

    def open(self):
        try:
            import kittencpp

            self._request = kittencpp.Request
            self._model = kittencpp.Engine(self.model_dir)
            self.voices = self._model.voices
            if not self.voices or self._model.sample_rate != SAMPLE_RATE:
                raise ValueError("Incompatible Kitten voice pack or sample rate")
            self.default_voice = (
                "eleanor" if "eleanor" in self.voices else self.voices[0]
            )
        except Exception as exc:
            raise ModelUnavailable(MSG_MODEL_UNAVAILABLE) from exc

    async def stream(self, text, voice, resume_byte, consume):
        """Bridge a blocking native callback to an async PCM consumer, one chunk at a time."""
        loop = asyncio.get_running_loop()
        request = self._request()
        deadline = time.monotonic() + self.queue_timeout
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
            try:
                self._model.stream(
                    text, voice, receive, request=request, resume_byte=resume_byte
                )
            except Exception as exc:
                if not stopped.is_set():
                    log.warning("Kitten synthesis failed: %s", type(exc).__name__)
                    raise SynthesisFailed(MSG_SYNTHESIS_FAILED) from exc

        job = loop.run_in_executor(self._executor, produce)

        def finished(_):
            if not stopped.is_set():
                chunks.put_nowait(None)

        job.add_done_callback(finished)
        delivered = False
        try:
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

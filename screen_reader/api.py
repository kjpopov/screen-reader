from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.websockets import WebSocketState

from .alignment import AlignmentRunner
from .config import Settings
from .engine import (
    BITS_PER_SAMPLE,
    CHANNELS,
    SAMPLE_RATE,
    WoofEngine,
    pcm16_to_wav,
)
from .errors import (
    AlignmentFailed,
    ModelUnavailable,
    Overloaded,
    ScreenReaderError,
    ValidationError,
)
from .kitten import KittenEngine
from .text import indexed_sentences, split_sentences
from .timing import estimate_word_starts

log = logging.getLogger(__name__)

router = APIRouter()


def settings_from(scope: Request | WebSocket) -> Settings:
    return scope.app.state.settings


def engine_from(scope: Request | WebSocket) -> WoofEngine | KittenEngine:
    return scope.app.state.engine


def aligner_from(scope: Request | WebSocket) -> AlignmentRunner:
    return scope.app.state.aligner


class ClientDisconnected(Exception):
    pass


async def run_unless_disconnected(
    work: Awaitable,
    disconnected: Callable[[], Awaitable[None]],
):
    """Await `work`, cancelling it (and any queued executor job) if the client goes away first."""
    work_task = asyncio.ensure_future(work)
    watch_task = asyncio.ensure_future(disconnected())
    try:
        await asyncio.wait({work_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
        # Disconnect can be delivered only once. If both tasks finished,
        # avoid starting another sentence for a client that has gone away.
        if watch_task.done():
            raise ClientDisconnected
        return work_task.result()
    finally:
        for task in (work_task, watch_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(work_task, watch_task, return_exceptions=True)


async def wait_for_ws_disconnect(ws: WebSocket) -> None:
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            return


async def wait_for_http_disconnect(request: Request) -> None:
    # The route has consumed the form body. Wait for the ASGI disconnect
    # directly so cancelling this watcher cannot race is_disconnected's cancel scope.
    while True:
        message = await request.receive()
        if message["type"] == "http.disconnect":
            return


def validate_voice(value: object, engine: WoofEngine | KittenEngine) -> str:
    voice = str(value or engine.default_voice).strip().lower()
    if voice not in engine.voices:
        raise ValidationError(f"Unknown voice. Choose one of: {', '.join(engine.voices)}.")

    return voice


def validate_text(
    text: object,
    settings: Settings,
) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("No text provided.")

    if settings.tts_backend == "woof":
        text = text.strip()

    if len(text) > settings.max_text_chars:
        raise ValidationError(
            f"Text exceeds {settings.max_text_chars} characters."
        )

    try:
        size = len(text.encode())
    except UnicodeEncodeError as exc:
        raise ValidationError("Expected valid UTF-8 text.") from exc
    if "\0" in text or (settings.tts_backend == "kitten" and size > 1024 * 1024):
        raise ValidationError("Invalid text or input too large.")
    return text


async def send_json(
    ws: WebSocket,
    payload: dict,
) -> bool:
    """
    Send a WebSocket JSON message if the connection is still usable.

    Returns False if the client has already disconnected or if Starlette
    rejects the send because the WebSocket has started closing.
    """
    if ws.client_state != WebSocketState.CONNECTED:
        return False

    try:
        await ws.send_json(payload)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


@router.get("/voices")
async def voices(request: Request) -> dict[str, list[str] | str]:
    engine = engine_from(request)
    result = {"voices": list(engine.voices), "default": engine.default_voice}
    if isinstance(engine, KittenEngine):
        result["backend"] = "kitten"
    return result


@router.post("/tts")
async def tts(request: Request):
    settings = settings_from(request)

    try:
        form = await request.form()

        engine = engine_from(request)
        text = validate_text(form.get("text"), settings)
        voice = validate_voice(form.get("voice"), engine)
        pcm = bytearray()

        async def collect(_chunk, data):
            pcm.extend(data)

        with engine.admit():
            if isinstance(engine, KittenEngine):
                await run_unless_disconnected(
                    engine.stream(text, voice, 0, collect),
                    lambda: wait_for_http_disconnect(request),
                )
            else:
                for sentence in split_sentences(text):
                    pcm.extend(
                        await run_unless_disconnected(
                            engine.synthesize(sentence, voice),
                            lambda: wait_for_http_disconnect(request),
                        )
                    )

    except ClientDisconnected:
        log.info("HTTP client disconnected during synthesis")
        return Response(status_code=499)

    except ScreenReaderError as exc:
        if isinstance(exc, ValidationError):
            status_code = 400
        elif isinstance(exc, Overloaded):
            status_code = 429
        elif isinstance(exc, ModelUnavailable):
            status_code = 503
        else:
            status_code = 502

        log.warning(
            "TTS request failed: %s",
            exc,
        )

        return JSONResponse(
            {"error": str(exc)},
            status_code=status_code,
        )

    except Exception:
        log.exception(
            "Unexpected error during speech generation"
        )

        return JSONResponse(
            {
                "error": (
                    "Unexpected server error during "
                    "speech generation."
                )
            },
            status_code=500,
        )

    return Response(
        pcm16_to_wav(bytes(pcm)),
        media_type="audio/wav",
        headers={
            "Content-Disposition": (
                "attachment; "
                "filename=generated_speech.wav"
            )
        },
    )


async def _send_bytes(ws: WebSocket, data: bytes) -> bool:
    if ws.client_state != WebSocketState.CONNECTED:
        return False
    try:
        await ws.send_bytes(data)
        return True
    except (RuntimeError, WebSocketDisconnect):
        return False


async def send_kitten_chunk(ws: WebSocket, chunk, pcm: bytes) -> None:
    message = {
        "type": "chunk",
        "sampleOffset": chunk.sample_offset,
        "words": [
            {
                "beginByte": word.begin_byte,
                "endByte": word.end_byte,
                "beginSample": word.begin_sample,
                "endSample": word.end_sample,
            }
            for word in chunk.words
        ],
    }
    if not await send_json(ws, message) or not await _send_bytes(ws, pcm):
        raise ClientDisconnected


@router.websocket("/tts/ws")
async def tts_ws(ws: WebSocket):
    await ws.accept()

    settings = settings_from(ws)

    async def disconnected() -> None:
        await wait_for_ws_disconnect(ws)

    try:
        try:
            init = await ws.receive_json()
        except WebSocketDisconnect:
            log.info(
                "WebSocket client disconnected before "
                "sending initialization data"
            )
            return
        except Exception as exc:
            raise ValidationError(
                "Invalid WebSocket initialization request."
            ) from exc

        if not isinstance(init, dict):
            raise ValidationError(
                "WebSocket initialization request must be "
                "a JSON object."
            )

        engine = engine_from(ws)
        text = validate_text(init.get("text"), settings)
        voice = validate_voice(init.get("voice"), engine)
        resume = init.get("resumeByte", 0)
        if type(resume) is not int or not 0 <= resume <= len(text.encode()):
            raise ValidationError("Invalid resume byte offset.")
        audio_format = {
            "type": "format",
            "sampleRate": SAMPLE_RATE,
            "channels": CHANNELS,
            "bitsPerSample": BITS_PER_SAMPLE,
        }
        if isinstance(engine, KittenEngine):
            with engine.admit():
                if not await send_json(ws, {**audio_format, "backend": "kitten"}):
                    return
                await run_unless_disconnected(
                    engine.stream(text, voice, resume, lambda chunk, pcm: send_kitten_chunk(ws, chunk, pcm)),
                    disconnected,
                )
            if await send_json(ws, {"type": "audio_done"}):
                await send_json(ws, {"type": "done"})
            return

        if resume:
            raise ValidationError("Resuming requires the Kitten backend.")
        all_pcm = bytearray()
        with engine.admit():
            if not await send_json(ws, audio_format):
                return

            for index, (word_start, sentence) in enumerate(indexed_sentences(text)):
                pcm = await run_unless_disconnected(
                    engine.synthesize(sentence, voice),
                    disconnected,
                )

                bytes_per_frame = CHANNELS * BITS_PER_SAMPLE // 8
                duration = len(pcm) / bytes_per_frame / SAMPLE_RATE
                words = sentence.split()

                if not await send_json(
                    ws,
                    {
                        "type": "sentence",
                        "index": index,
                        "text": sentence,
                        "wordStart": word_start,
                        "wordCount": len(words),
                        "wordStarts": estimate_word_starts(words, pcm, SAMPLE_RATE),
                        "duration": duration,
                    },
                ):
                    return

                if not await _send_bytes(ws, pcm):
                    log.info(
                        "WebSocket client disconnected "
                        "while receiving sentence %d",
                        index,
                    )
                    return

                if settings.alignment_enabled:
                    all_pcm.extend(pcm)

        if not await send_json(
            ws,
            {"type": "audio_done"},
        ):
            return

        if not settings.alignment_enabled:
            await send_json(
                ws,
                {
                    "type": "alignment_error",
                    "message": "Forced alignment is disabled.",
                },
            )

        else:
            try:
                words = await run_unless_disconnected(
                    aligner_from(ws).run(
                        bytes(all_pcm),
                        SAMPLE_RATE,
                        CHANNELS,
                        text,
                        settings.alignment_timeout_seconds,
                    ),
                    disconnected,
                )

                await send_json(
                    ws,
                    {
                        "type": "alignment",
                        "words": words,
                    },
                )

            except ClientDisconnected:
                raise

            except AlignmentFailed as exc:
                await send_json(
                    ws,
                    {
                        "type": "alignment_error",
                        "message": str(exc),
                    },
                )

            except Exception:
                log.exception("Forced alignment failed")

                await send_json(
                    ws,
                    {
                        "type": "alignment_error",
                        "message": "Forced alignment failed.",
                    },
                )

        await send_json(
            ws,
            {"type": "done"},
        )

    except (WebSocketDisconnect, ClientDisconnected):
        log.info(
            "WebSocket client disconnected"
        )

    except ScreenReaderError as exc:
        log.warning(
            "WebSocket request failed: %s",
            exc,
        )

        await send_json(
            ws,
            {
                "type": "error",
                "message": str(exc),
            },
        )

    except Exception:
        log.exception(
            "Unexpected WebSocket failure"
        )

        await send_json(
            ws,
            {
                "type": "error",
                "message": (
                    "Unexpected server error."
                ),
            },
        )

    finally:
        if ws.client_state == WebSocketState.CONNECTED:
            try:
                await ws.close()
            except (
                RuntimeError,
                WebSocketDisconnect,
            ):
                pass

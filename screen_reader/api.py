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
    DEFAULT_VOICE,
    SAMPLE_RATE,
    VOICES,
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
from .text import split_sentences


log = logging.getLogger(__name__)

router = APIRouter()


def settings_from(scope: Request | WebSocket) -> Settings:
    return scope.app.state.settings


def engine_from(scope: Request | WebSocket) -> WoofEngine:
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
        if work_task.done():
            return work_task.result()
        raise ClientDisconnected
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
    while not await request.is_disconnected():
        await asyncio.sleep(0.25)


def validate_voice(value: object) -> str:
    voice = str(value or DEFAULT_VOICE).strip().lower()

    if voice not in VOICES:
        raise ValidationError(
            f"Unknown voice {voice!r}. "
            f"Choose one of: {', '.join(VOICES)}."
        )

    return voice


def validate_text(
    text: str,
    settings: Settings,
) -> str:
    text = text.strip()

    if not text:
        raise ValidationError("No text provided.")

    if len(text) > settings.max_text_chars:
        raise ValidationError(
            f"Text exceeds {settings.max_text_chars} characters."
        )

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
async def voices() -> dict[str, list[str] | str]:
    return {"voices": list(VOICES), "default": DEFAULT_VOICE}


@router.post("/tts")
async def tts(request: Request):
    settings = settings_from(request)

    try:
        form = await request.form()

        text = validate_text(
            str(form.get("text") or ""),
            settings,
        )

        voice = validate_voice(form.get("voice"))

        pcm = bytearray()
        engine = engine_from(request)

        with engine.admit():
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

        text = validate_text(
            str(init.get("text") or ""),
            settings,
        )

        voice = validate_voice(init.get("voice"))

        sentences = split_sentences(text)

        if not sentences:
            raise ValidationError(
                "No text provided."
            )

        engine = engine_from(ws)
        all_pcm = bytearray()
        word_cursor = 0

        with engine.admit():
            if not await send_json(
                ws,
                {
                    "type": "format",
                    "sampleRate": SAMPLE_RATE,
                    "channels": CHANNELS,
                    "bitsPerSample": BITS_PER_SAMPLE,
                },
            ):
                return

            for index, sentence in enumerate(sentences):
                pcm = await run_unless_disconnected(
                    engine.synthesize(sentence, voice),
                    disconnected,
                )

                bytes_per_frame = CHANNELS * BITS_PER_SAMPLE // 8
                duration = len(pcm) / bytes_per_frame / SAMPLE_RATE
                word_count = len(sentence.split())

                if not await send_json(
                    ws,
                    {
                        "type": "sentence",
                        "index": index,
                        "text": sentence,
                        "wordStart": word_cursor,
                        "wordCount": word_count,
                        "duration": duration,
                    },
                ):
                    return

                word_cursor += word_count

                if not await _send_bytes(ws, pcm):
                    log.info(
                        "WebSocket client disconnected "
                        "while receiving sentence %d",
                        index,
                    )
                    return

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

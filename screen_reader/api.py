from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.websockets import WebSocketState

from .alignment import run_alignment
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
    ModelUnavailable,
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

        for sentence in split_sentences(text):
            pcm.extend(
                await engine_from(request).synthesize(
                    sentence,
                    voice,
                )
            )

    except ScreenReaderError as exc:
        if isinstance(exc, ValidationError):
            status_code = 400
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


@router.websocket("/tts/ws")
async def tts_ws(ws: WebSocket):
    await ws.accept()

    settings = settings_from(ws)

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
            pcm = await engine.synthesize(
                sentence,
                voice,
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

            try:
                await ws.send_bytes(pcm)
            except (
                RuntimeError,
                WebSocketDisconnect,
            ):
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
                    "message": (
                        "Forced alignment is disabled."
                    ),
                },
            )

        else:
            try:
                words = await run_alignment(
                    bytes(all_pcm),
                    SAMPLE_RATE,
                    CHANNELS,
                    text,
                    settings.alignment_timeout_seconds,
                )

                await send_json(
                    ws,
                    {
                        "type": "alignment",
                        "words": words,
                    },
                )

            except Exception as exc:
                log.exception(
                    "Forced alignment worker failed"
                )

                await send_json(
                    ws,
                    {
                        "type": "alignment_error",
                        "message": str(exc),
                    },
                )

        await send_json(
            ws,
            {"type": "done"},
        )

    except WebSocketDisconnect:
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
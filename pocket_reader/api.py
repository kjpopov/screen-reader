from __future__ import annotations

import base64
import binascii
import logging

import httpx
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.websockets import WebSocketState

from .alignment import run_alignment
from .audio import parse_wav
from .config import Settings
from .errors import (
    PocketReaderError,
    UpstreamFailure,
    ValidationError,
)
from .text import split_sentences
from .upstream import PocketTTSClient


log = logging.getLogger(__name__)

router = APIRouter()

VOICES = [
    "alba",
    "anna",
    "azelma",
    "bill_boerst",
    "caro_davy",
    "charles",
    "cosette",
    "eponine",
    "eve",
    "fantine",
    "george",
    "jane",
    "jean",
    "javert",
    "marius",
    "mary",
    "michael",
    "paul",
    "peter_yearsley",
    "stuart_bell",
    "vera",
]


def settings_from(scope: Request | WebSocket) -> Settings:
    return scope.app.state.settings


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
async def voices() -> dict[str, list[str]]:
    return {"voices": VOICES}


@router.post("/tts")
async def tts(request: Request):
    settings = settings_from(request)

    client: httpx.AsyncClient | None = None
    upstream_response: httpx.Response | None = None

    try:
        form = await request.form()

        text = validate_text(
            str(form.get("text") or ""),
            settings,
        )

        voice_url_value = form.get("voice_url")
        voice_url = (
            str(voice_url_value).strip()
            if voice_url_value
            else None
        )

        upload = form.get("voice_wav")
        voice_bytes: bytes | None = None
        voice_name = "voice.wav"

        if (
            upload is not None
            and getattr(upload, "filename", "")
        ):
            voice_name = upload.filename
            voice_bytes = await upload.read()

            if len(voice_bytes) > settings.max_voice_wav_bytes:
                raise ValidationError(
                    "Voice sample is too large."
                )

        client = httpx.AsyncClient(timeout=None)

        upstream_client = PocketTTSClient(
            settings.pocket_tts_url,
            client,
        )

        upstream_response = await upstream_client.stream(
            text=text,
            voice_url=voice_url,
            voice_wav=voice_bytes,
            voice_name=voice_name,
        )

    except PocketReaderError as exc:
        if upstream_response is not None:
            await upstream_response.aclose()

        if client is not None:
            await client.aclose()

        if isinstance(exc, UpstreamFailure):
            status_code = exc.status_code
        elif isinstance(exc, ValidationError):
            status_code = 400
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
        if upstream_response is not None:
            await upstream_response.aclose()

        if client is not None:
            await client.aclose()

        log.exception(
            "Unexpected error while starting TTS stream"
        )

        return JSONResponse(
            {
                "error": (
                    "Unexpected server error while starting "
                    "speech generation."
                )
            },
            status_code=500,
        )

    async def relay():
        try:
            async for chunk in upstream_response.aiter_bytes():
                yield chunk

        except httpx.HTTPError:
            log.exception(
                "Upstream TTS audio stream failed"
            )
            raise

        finally:
            await upstream_response.aclose()
            await client.aclose()

    return StreamingResponse(
        relay(),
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

        voice_url_value = init.get("voice_url")
        voice_url = (
            str(voice_url_value).strip()
            if voice_url_value
            else None
        )

        voice_wav_name = str(
            init.get("voice_wav_name") or "voice.wav"
        )

        voice_bytes: bytes | None = None
        encoded_voice = init.get("voice_wav_base64")

        if encoded_voice:
            if not isinstance(encoded_voice, str):
                raise ValidationError(
                    "The voice sample must be Base64 text."
                )

            try:
                voice_bytes = base64.b64decode(
                    encoded_voice,
                    validate=True,
                )
            except (binascii.Error, ValueError) as exc:
                raise ValidationError(
                    "Invalid base64 voice sample."
                ) from exc

            if len(voice_bytes) > settings.max_voice_wav_bytes:
                raise ValidationError(
                    "Voice sample is too large."
                )

        sentences = split_sentences(text)

        if not sentences:
            raise ValidationError(
                "No text provided."
            )

        all_pcm = bytearray()
        first_format: tuple[int, int, int] | None = None
        word_cursor = 0

        async with httpx.AsyncClient(timeout=None) as client:
            upstream = PocketTTSClient(
                settings.pocket_tts_url,
                client,
            )

            for index, sentence in enumerate(sentences):
                wav_bytes = await upstream.synthesize(
                    text=sentence,
                    voice_url=voice_url,
                    voice_wav=voice_bytes,
                    voice_name=voice_wav_name,
                )

                wav = parse_wav(wav_bytes)

                current_format = (
                    wav.sample_rate,
                    wav.channels,
                    wav.bits_per_sample,
                )

                if first_format is None:
                    first_format = current_format

                    sent = await send_json(
                        ws,
                        {
                            "type": "format",
                            "sampleRate": wav.sample_rate,
                            "channels": wav.channels,
                            "bitsPerSample": wav.bits_per_sample,
                        },
                    )

                    if not sent:
                        return

                elif current_format != first_format:
                    raise ValidationError(
                        "pocket-tts changed audio format "
                        "between sentences."
                    )

                bytes_per_sample = (
                    wav.bits_per_sample + 7
                ) // 8

                bytes_per_frame = (
                    wav.channels * bytes_per_sample
                )

                if bytes_per_frame <= 0:
                    raise ValidationError(
                        "pocket-tts returned an invalid "
                        "audio frame size."
                    )

                duration = (
                    len(wav.pcm)
                    / bytes_per_frame
                    / wav.sample_rate
                )

                word_count = len(sentence.split())

                sent = await send_json(
                    ws,
                    {
                        "type": "sentence",
                        "index": index,
                        "text": sentence,
                        "wordStart": word_cursor,
                        "wordCount": word_count,
                        "duration": duration,
                    },
                )

                if not sent:
                    return

                word_cursor += word_count

                try:
                    await ws.send_bytes(wav.pcm)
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

                all_pcm.extend(wav.pcm)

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

        elif first_format is None:
            # Defensive guard. This should not normally be reachable because
            # at least one sentence must be synthesized before this point.
            log.error(
                "Cannot run forced alignment because the "
                "audio format was not initialized"
            )

            await send_json(
                ws,
                {
                    "type": "alignment_error",
                    "message": (
                        "Audio format was not initialized."
                    ),
                },
            )

        else:
            (
                sample_rate,
                channels,
                bits_per_sample,
            ) = first_format

            if bits_per_sample != 16:
                log.warning(
                    "Skipping forced alignment for "
                    "unsupported PCM sample width: "
                    "sample_rate=%d channels=%d "
                    "bits_per_sample=%d",
                    sample_rate,
                    channels,
                    bits_per_sample,
                )

                await send_json(
                    ws,
                    {
                        "type": "alignment_error",
                        "message": (
                            "Forced alignment currently "
                            "supports 16-bit PCM audio only. "
                            f"Pocket TTS returned "
                            f"{bits_per_sample}-bit PCM."
                        ),
                    },
                )

            else:
                try:
                    words = await run_alignment(
                        bytes(all_pcm),
                        sample_rate,
                        channels,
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

    except PocketReaderError as exc:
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
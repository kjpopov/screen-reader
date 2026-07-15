"""
Pocket Reader — a screen-reader front end for Kyutai's Pocket TTS.

Serves the static UI and proxies /api/tts requests to a running
`pocket-tts serve` instance (started separately), streaming the
generated audio straight back to the browser as it's produced.

Run pocket-tts first:
    uvx pocket-tts serve --port 8000

Then run this app:
    pip install -r requirements.txt
    uvicorn server:app --port 7860 --reload

Then open http://localhost:7860
"""

import base64
import json
import logging
import os
import re
import struct
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

# Where the actual `pocket-tts serve` instance lives. Override with:
#   POCKET_TTS_URL=http://localhost:8000/tts uvicorn server:app --port 7860
POCKET_TTS_URL = os.environ.get("POCKET_TTS_URL", "http://localhost:8000/tts")

# Built-in voices shipped with pocket-tts.
VOICES = [
    "alba", "anna", "azelma", "bill_boerst", "caro_davy", "charles",
    "cosette", "eponine", "eve", "fantine", "george", "jane", "jean",
    "javert", "marius", "mary", "michael", "paul", "peter_yearsley",
    "stuart_bell", "vera",
]

app = FastAPI(title="Pocket Reader")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ============================================================
# Text + audio helpers
# ============================================================

# Splits after sentence-ending punctuation followed by whitespace + a likely
# new-sentence start, or on blank lines/newlines. Not perfect NLP, but good
# enough to get real per-chunk audio durations without mangling most text.
_SENTENCE_SPLIT_RE = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9"\'\u2018\u201c])|\n+')


def split_sentences(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(text) if p.strip()]
    return parts or [text]


def parse_wav_header(data: bytes):
    """Returns (sample_rate, channels, bits_per_sample, pcm_bytes) for a
    canonical 44-byte-header PCM WAV file, matching what pocket-tts sends."""
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("Not a canonical PCM WAV file")
    channels = struct.unpack("<H", data[22:24])[0] or 1
    sample_rate = struct.unpack("<I", data[24:28])[0] or 24000
    bits_per_sample = struct.unpack("<H", data[34:36])[0] or 16
    return sample_rate, channels, bits_per_sample, data[44:]


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/voices")
async def voices() -> JSONResponse:
    return JSONResponse({"voices": VOICES})


@app.post("/api/tts")
async def tts(request: Request):
    form = await request.form()
    text = (form.get("text") or "").strip()

    if not text:
        return JSONResponse({"error": "No text provided."}, status_code=400)

    data = {"text": text}
    voice_url = form.get("voice_url")
    if voice_url:
        data["voice_url"] = voice_url

    files = None
    voice_wav = form.get("voice_wav")
    if voice_wav is not None and getattr(voice_wav, "filename", ""):
        files = {
            "voice_wav": (
                voice_wav.filename,
                await voice_wav.read(),
                voice_wav.content_type or "audio/wav",
            )
        }

    # Open the upstream connection *before* committing to a response, so a
    # down/unreachable pocket-tts server surfaces as a clean JSON error
    # instead of a broken, headerless audio stream.
    client = httpx.AsyncClient(timeout=httpx.Timeout(connect=5.0, read=None, write=30.0, pool=5.0))
    req = client.build_request("POST", POCKET_TTS_URL, data=data, files=files)

    try:
        upstream = await client.send(req, stream=True)
    except httpx.ConnectError:
        await client.aclose()
        return JSONResponse(
            {
                "error": (
                    f"Could not reach pocket-tts at {POCKET_TTS_URL}. "
                    "Is `pocket-tts serve` running?"
                )
            },
            status_code=502,
        )

    if upstream.status_code >= 400:
        body = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        return JSONResponse(
            {"error": f"pocket-tts returned {upstream.status_code}: {body[:300].decode(errors='replace')}"},
            status_code=upstream.status_code,
        )

    async def relay():
        try:
            async for chunk in upstream.aiter_bytes():
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        relay(),
        media_type="audio/wav",
        headers={"Content-Disposition": "attachment; filename=generated_speech.wav"},
    )


# ============================================================
# Forced alignment (torchaudio's MMS_FA CTC aligner)
# ------------------------------------------------------------
# Runs *after* the full clip is generated: given the audio we just made
# and the exact text we asked for, this tells us precisely when each word
# was actually spoken. Heavy (~1.2GB model, downloaded once and cached by
# torch on first use) and entirely optional — if torch/torchaudio aren't
# installed, or the download can't happen, we degrade gracefully and the
# client just keeps using the sentence-duration estimate.
#
# Note: torchaudio originally planned to remove forced_align/merge_tokens
# in 2.9 while migrating decode/encode to TorchCodec, but reversed course
# after user feedback and kept them (see
# https://github.com/pytorch/audio/issues/3902). They may still emit a
# harmless UserWarning on import/use — that's expected, not a bug.
# ============================================================

import unicodedata  # noqa: E402

_fa_bundle = None
_fa_model = None
_fa_labels = None
_fa_dictionary = None
_fa_device = None


def _load_aligner():
    global _fa_bundle, _fa_model, _fa_labels, _fa_dictionary, _fa_device
    if _fa_model is not None:
        return
    import torch
    import torchaudio

    _fa_device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    _fa_bundle = torchaudio.pipelines.MMS_FA
    _fa_model = _fa_bundle.get_model(with_star=False).to(_fa_device)
    _fa_model.eval()
    _fa_labels = _fa_bundle.get_labels(star=None)
    _fa_dictionary = _fa_bundle.get_dict(star=None)


def _romanize_word(word: str) -> str:
    """Best-effort ASCII folding (e.g. é -> e, ñ -> n) so accented Latin
    text from pocket-tts's non-English voices has a shot at matching the
    aligner's dictionary. Not a substitute for proper uroman, but cheap
    and dependency-free.

    Also strips anything that isn't a plain letter or apostrophe —
    hyphens, digits, and other punctuation aren't in the aligner's
    alphabet, and a literal "-" would collide with the CTC blank token
    (index 0), which forced_align() explicitly rejects in targets."""
    normalized = unicodedata.normalize("NFKD", word.lower())
    ascii_folded = "".join(c for c in normalized if not unicodedata.combining(c))
    return "".join(c for c in ascii_folded if c.isalpha() or c == "'")


def _forced_align_sync(pcm_bytes: bytes, sample_rate: int, channels: int, text: str):
    import numpy as np
    import torch
    import torchaudio.functional as F

    _load_aligner()

    audio = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    waveform = torch.from_numpy(audio).unsqueeze(0)

    if sample_rate != _fa_bundle.sample_rate:
        waveform = F.resample(waveform, sample_rate, _fa_bundle.sample_rate)
    waveform = waveform.to(_fa_device)

    with torch.inference_mode():
        emission, _ = _fa_model(waveform)

    words = text.split()
    romanized = [_romanize_word(w) for w in words]

    # Drop words that romanize to nothing (pure punctuation/emoji/etc.) —
    # keep a mapping back to their original index so we can still report
    # *some* timestamp for them (reuse the neighbor's span) later.
    keep = [(i, w) for i, w in enumerate(romanized) if w and all(c in _fa_dictionary for c in w)]
    if not keep:
        return []

    tokens = [_fa_dictionary[c] for _, w in keep for c in w]
    targets = torch.tensor([tokens], dtype=torch.int32, device=_fa_device)
    alignments, scores = F.forced_align(emission, targets, blank=0)
    alignments, scores = alignments[0], scores[0].exp()
    token_spans = F.merge_tokens(alignments, scores)

    lengths = [len(w) for _, w in keep]
    word_spans, i = [], 0
    for length in lengths:
        word_spans.append(token_spans[i:i + length])
        i += length

    ratio = waveform.size(1) / emission.size(1) / _fa_bundle.sample_rate

    results = []
    for (orig_idx, _), spans in zip(keep, word_spans):
        if not spans:
            continue
        results.append({
            "word": words[orig_idx],
            "wordIndex": orig_idx,
            "start": round(spans[0].start * ratio, 3),
            "end": round(spans[-1].end * ratio, 3),
        })
    return results


async def run_forced_alignment(pcm_bytes: bytes, sample_rate: int, channels: int, text: str):
    import asyncio
    return await asyncio.to_thread(_forced_align_sync, pcm_bytes, sample_rate, channels, text)


# ============================================================
# Sentence-chunked + aligned streaming (WebSocket)
# ------------------------------------------------------------
# Protocol (server -> client JSON text frames, interleaved with raw PCM
# binary frames):
#   {"type": "format", "sampleRate": .., "channels": .., "bitsPerSample": ..}
#   {"type": "sentence", "index": i, "text": .., "wordStart": .., "wordCount": .., "duration": ..}
#   <binary PCM for that sentence>
#   ... (repeated per sentence) ...
#   {"type": "audio_done"}
#   {"type": "alignment", "words": [{"word", "wordIndex", "start", "end"}, ...]}  (or "alignment_error")
#   {"type": "done"}
# ============================================================

async def _synth_sentence(client: httpx.AsyncClient, text: str, voice_url, voice_wav_bytes, voice_wav_name):
    data = {"text": text}
    if voice_url:
        data["voice_url"] = voice_url
    files = None
    if voice_wav_bytes:
        files = {"voice_wav": (voice_wav_name, voice_wav_bytes, "audio/wav")}
    resp = await client.post(
        POCKET_TTS_URL,
        data=data,
        files=files,
        timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0),
    )
    resp.raise_for_status()
    return resp.content


async def _safe_send_json(ws: WebSocket, payload: dict):
    """Best-effort send — never raises, even if the socket is already
    closed/broken, so error-reporting itself can't cause a second,
    unexplained failure."""
    try:
        await ws.send_json(payload)
    except Exception:
        pass


@app.websocket("/api/tts/ws")
async def tts_ws(ws: WebSocket):
    await ws.accept()
    try:
        try:
            init = json.loads(await ws.receive_text())
        except Exception:
            await _safe_send_json(ws, {"type": "error", "message": "Invalid request."})
            return

        text = (init.get("text") or "").strip()
        if not text:
            await _safe_send_json(ws, {"type": "error", "message": "No text provided."})
            return

        voice_url = init.get("voice_url") or None
        voice_wav_bytes = None
        voice_wav_name = init.get("voice_wav_name") or "voice.wav"
        if init.get("voice_wav_base64"):
            try:
                voice_wav_bytes = base64.b64decode(init["voice_wav_base64"])
            except Exception:
                pass

        sentences = split_sentences(text)
        if not sentences:
            await _safe_send_json(ws, {"type": "error", "message": "No text provided."})
            return

        word_cursor = 0
        format_sent = False
        sample_rate = channels = bits = None
        all_pcm = bytearray()

        async with httpx.AsyncClient(timeout=None) as client:
            for i, sentence in enumerate(sentences):
                try:
                    wav_bytes = await _synth_sentence(client, sentence, voice_url, voice_wav_bytes, voice_wav_name)
                    sample_rate, channels, bits, pcm = parse_wav_header(wav_bytes)
                except httpx.ConnectError:
                    await _safe_send_json(ws, {
                        "type": "error",
                        "message": f"Could not reach pocket-tts at {POCKET_TTS_URL}. Is `pocket-tts serve` running?",
                    })
                    return
                except httpx.HTTPError as exc:
                    await _safe_send_json(ws, {"type": "error", "message": f"pocket-tts request failed: {exc}"})
                    return
                except Exception as exc:
                    logging.exception("Failed to synthesize sentence %d", i)
                    await _safe_send_json(ws, {"type": "error", "message": f"Failed to synthesize sentence {i + 1}: {exc}"})
                    return

                if not format_sent:
                    await _safe_send_json(ws, {
                        "type": "format",
                        "sampleRate": sample_rate,
                        "channels": channels,
                        "bitsPerSample": bits,
                    })
                    format_sent = True

                bytes_per_frame = channels * (bits // 8)
                duration = (len(pcm) / bytes_per_frame / sample_rate) if bytes_per_frame and sample_rate else 0.0
                n_words = len(sentence.split())

                await _safe_send_json(ws, {
                    "type": "sentence",
                    "index": i,
                    "text": sentence,
                    "wordStart": word_cursor,
                    "wordCount": n_words,
                    "duration": duration,
                })
                word_cursor += n_words

                await ws.send_bytes(pcm)
                all_pcm.extend(pcm)

        await _safe_send_json(ws, {"type": "audio_done"})

        try:
            words = await run_forced_alignment(bytes(all_pcm), sample_rate, channels, text)
            await _safe_send_json(ws, {"type": "alignment", "words": words})
        except Exception as exc:
            logging.exception("Forced alignment failed")
            await _safe_send_json(ws, {"type": "alignment_error", "message": str(exc)})

        await _safe_send_json(ws, {"type": "done"})

    except WebSocketDisconnect:
        return
    except Exception as exc:
        # Last-resort catch-all: the client always gets an explicit error
        # message instead of the connection just vanishing.
        logging.exception("Unexpected error in /api/tts/ws")
        await _safe_send_json(ws, {"type": "error", "message": f"Unexpected server error: {exc}"})
    finally:
        try:
            await ws.close()
        except Exception:
            pass


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=7860, reload=True)
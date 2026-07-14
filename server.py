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

import os
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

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


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("server:app", host="127.0.0.1", port=7860, reload=True)

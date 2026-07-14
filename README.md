# Pocket Reader

A screen reader front end for [Kyutai's Pocket TTS](https://github.com/kyutai-labs/pocket-tts).
Paste text, pick a voice, and watch it highlight word-by-word in a large-font
reading pane while it's read aloud — with a downloadable WAV once it's done.

## How it works

- `server.py` is a small FastAPI app. It serves the static UI and proxies
  `POST /api/tts` to a running `pocket-tts serve` instance, streaming the
  audio straight through (no files are ever written to disk).
- The browser plays audio the moment the first chunk arrives, using the Web
  Audio API for low latency — same idea as pocket-tts's own demo player.
- Word highlighting during playback is *paced* (words-per-minute, scaled by
  the speed slider) since the server doesn't return word-level timestamps.
  Once the full clip is assembled, replay/seek uses precise
  `currentTime / duration` sync instead.

## Setup

```bash
# 1. Start pocket-tts itself (in one terminal)
uvx pocket-tts serve --port 8000

# 2. Install and run this app (in another terminal)
cd pocket-reader
pip install -r requirements.txt
uvicorn server:app --port 7860 --reload
```

Then open **http://localhost:7860**.

If your `pocket-tts serve` instance runs on a different host/port, point
this app at it:

```bash
POCKET_TTS_URL=http://localhost:8000/tts uvicorn server:app --port 7860
```

## Notes

- Voice cloning: switch to the "clone" tab and upload a `.wav` sample —
  it's forwarded to pocket-tts's `voice_wav` parameter.
- Language is tied to whichever model `pocket-tts serve` was started with
  (`--language`), so it isn't configurable per-request here.
- Nothing is persisted server-side; the generated audio only exists as an
  in-memory Blob in the browser until you hit download.

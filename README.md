# Screen Reader

Read English text and Markdown aloud locally with [kittencpp](https://github.com/kjpopov/kittencpp). Paste a document, choose a voice and select **Generate & read**. The reader highlights the original text using model timings, including phrases like `$12.50` and `3.5 kg`.

- Select **Preview** to hear a short sample of the selected voice. It pauses replay and leaves your text, recording and replay position intact. Samples are reused until you reload the page.
- Choose mono, sans serif or serif, set the font size from 16 to 48 px, and adjust line spacing. **Reset** restores the typography defaults. Collapse the sidebar for more reading space.
- Click a word in a completed recording to replay from there without generating new audio.
- Click during generation or before the start of a resumed recording to stop and read from that position. **Download** saves the current recording, which then contains only the selected suffix.
- The speed slider adjusts replay. Live speech and previews play at the voice’s natural speed.

The browser remembers your voice, replay speed and typography when local storage is available. The app keeps documents and audio out of local storage. Fonts come from your device.

Live reading starts sooner by skipping up to half a second of leading quiet in the first buffer. It keeps 50 ms before the earlier of the first detected signal and the model’s first word. Replay and downloads retain the complete recording.

## Run locally

Use Python 3.10+ and [uv](https://docs.astral.sh/uv/). You need the **kittencpp 0.1.0 platform wheel** and a **verified Mini English model bundle**. The wheel includes the native engine and ONNX Runtime. The model stays separate so you can reuse it across environments.

To build both, follow the [kittencpp prerequisites](https://github.com/kjpopov/kittencpp/blob/main/docs/build.md#prerequisites) and run `./check.sh wheel` in that checkout. Use the exact wheel path it prints. The example assumes sibling `screen-reader` and `kittencpp` directories and Apple Silicon (macOS 14+). On Linux x86-64 (glibc 2.39+), use the corresponding `manylinux` wheel.

From `screen-reader`, in a fresh environment:

```sh
wheel=../kittencpp/build-check/dist/kittencpp-0.1.0-py3-none-macosx_14_0_arm64.whl
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python "$wheel" -r requirements.txt
KITTEN_MODEL_DIR=../kittencpp/build-check/model .venv/bin/uvicorn server:app --host 127.0.0.1 --port 7860
```

Open **http://127.0.0.1:7860**. The server verifies and loads the model at startup. If the bundle is already in the [account cache](https://github.com/kjpopov/kittencpp/blob/main/docs/build.md#offline-model-discovery), omit `KITTEN_MODEL_DIR`.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `KITTEN_MODEL_DIR` | Account cache | Directory containing the verified Mini bundle |
| `MAX_TEXT_CHARS` | `20000` | Maximum document length; the native limit is also 1 MiB of UTF-8 |
| `MAX_CONCURRENT_REQUESTS` | `4` | Total active and queued requests on one synthesis worker |
| `QUEUE_TIMEOUT_SECONDS` | `120` | Maximum wait before the worker starts a request |
| `LOG_LEVEL` | `INFO` | Application log level |

## API

- `GET /api/voices` lists installed voices and the default (Eleanor when available).
- `POST /api/tts` accepts form fields `text` and optional `voice` and returns a 24 kHz mono PCM16 WAV.
- `WS /api/tts/ws` accepts one JSON object with `text`, optional `voice` and optional `resumeByte` (a UTF-8 byte offset into the original document). Close the socket to cancel.

The stream starts with `format`. Each `chunk` message precedes one binary PCM16 little-endian message. Word ranges `[beginByte, endByte)` refer to the original UTF-8 text. Add the chunk’s `sampleOffset` to `[beginSample, endSample)` for positions in the current recording. A resumed recording starts at sample zero. The server sends `audio_done` and `done` on success, or `error` on failure.

## Tests

Use the same wheel as above and Node.js 20+. The Python tests use a fake model and run without model weights.

```sh
uv pip install --python .venv/bin/python "$wheel" -e '.[test]'
.venv/bin/python -m pytest -q
node --test tests/*.mjs
```

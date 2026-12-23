# Screen Reader

A screen reader front end for [Underdog Woof](https://huggingface.co/ConwayResearch/Underdog-Woof),
a small English TTS model that runs on CPU with numpy only.
Paste text, pick a voice, and watch it highlight word-by-word in a large-font
reading pane while it's read aloud — with a downloadable WAV once it's done.

## How word-follow sync works

Woof doesn't return word-level timestamps. This app compensates with two layers, both driven over a WebSocket
(`/api/tts/ws`) instead of a plain HTTP stream:

1. **Live estimates.** For each sentence the server detects speech in 20 ms
   windows and distributes words across it by length, allowing extra time for
   digits. Silence and longer pauses stay in the audio. The `sentence` message
   includes `wordStarts` in seconds relative to that sentence and `wordStart`,
   the first word's zero-based index in the original text.
2. **Optional forced alignment.** After generation, `torchaudio`'s `MMS_FA`
   aligner can refine the timings for words it recognizes. If alignment fails
   or is disabled, the estimates remain available.

Live playback, replay and seeking use the same word timings. The highlight
follows the playback clock, so it waits during buffering and tracks changes
in replay speed.

## Setup

```bash
cd screen-reader

# Create and activate a virtual environment (Python 3.12 recommended; 3.13 works)
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

# Upgrade pip first, before installing the requirements
python -m pip install --upgrade pip

pip install -r requirements.txt
pip install huggingface_hub   # provides the `hf` CLI

# Download the model (~41 MB, both voices) next to the app
hf download ConwayResearch/Underdog-Woof --local-dir underdog-woof

uvicorn server:app --port 7860 --reload
```

Then open **http://localhost:7860**.

Woof runs inside the server process (no separate TTS server). If the model lives
elsewhere, point the app at it:

```bash
WOOF_MODEL_DIR=~/models/underdog-woof uvicorn server:app --port 7860
```

Other settings (environment variables): `MAX_TEXT_CHARS` (default 20000),
`MAX_CONCURRENT_REQUESTS` (default 4; extra requests get HTTP 429 / a WebSocket
error), `QUEUE_TIMEOUT_SECONDS` (default 120), and the alignment settings below.

Voices are `juno` (default, faster) and `mira` (more accurate, slower). Each is
loaded on first use. Voice cloning is not supported by Woof, so the app offers
only these two voices.

### License

Underdog Woof is free for **non-commercial** use with credit; commercial use
needs a license from Underdog (license@conway.tech). You may not use its audio to
train other speech models. See the
[model license](https://huggingface.co/ConwayResearch/Underdog-Woof/blob/main/LICENSE).
The UI shows "Voice by Underdog Woof" linked to underdog.ai, as the license requires.

### About the forced-alignment dependency

Alignment is **off by default**. To install `torch` and `torchaudio` and enable it:

```bash
python -m pip install -e '.[alignment]'
ALIGNMENT_ENABLED=1 uvicorn server:app --port 7860
```

`ALIGNMENT_TIMEOUT_SECONDS` (default 180) limits each job. On timeout the server
terminates the alignment worker.

- **First run downloads ~1.2GB** (the `MMS_FA` model), cached by torch
  afterward. Runs on CPU fine, just takes a few seconds per generation.
- **Non-English text** gets a lightweight ASCII-folding pass (é→e, ñ→n,
  etc.) instead of proper [uroman](https://github.com/isi-nlp/uroman)
  romanization, since `MMS_FA` expects Latin-script input. This is good
  enough for accented French/German/Spanish/Italian/Portuguese text but
  isn't a full romanizer — a real uroman pass would improve accuracy
  further if this matters for your use case.
- **Unmatched words** (such as numbers) use estimated timings between
  neighboring matches.

## Tests

The browser timeline tests use Node.js's built-in test runner (Node 20+).

```bash
python -m pip install -e '.[test]'
python -m pytest -q
node --test tests/timeline.test.mjs
```

## Notes

- Woof is English-only and has two built-in voices; voice cloning and
  custom voice URLs are not supported.
- Synthesis runs on a single worker thread inside the server (Woof shares a
  global RNG), so concurrent requests are queued.
- Nothing is persisted server-side; the generated audio only exists as an
  in-memory Blob in the browser until you hit download.
- The reading-speed slider adjusts *replay* speed only, using the browser's
  `preservesPitch` so speeding up doesn't turn the voice into a chipmunk.
  Live playback always runs at the voice's natural pace.

# Pocket Reader

A screen reader front end for [Kyutai's Pocket TTS](https://github.com/kyutai-labs/pocket-tts).
Paste text, pick a voice, and watch it highlight word-by-word in a large-font
reading pane while it's read aloud — with a downloadable WAV once it's done.

## How word-follow sync works

Pocket TTS doesn't return word-level timestamps (there's an open request for
this: [kyutai-labs/pocket-tts#66](https://github.com/kyutai-labs/pocket-tts/issues/66)).
This app compensates with two layers, both driven over a WebSocket
(`/api/tts/ws`) instead of a plain HTTP stream:

1. **Sentence-chunked synthesis (live tier).** The server splits your text
   into sentences and synthesizes each one as its own request, so it knows
   the *real, measured* duration of every sentence as it streams back — not
   a guess. Word position within a sentence is interpolated by character
   length. This drives highlighting the moment audio starts playing.
2. **Forced alignment (precise tier).** Once the full clip is generated,
   the server runs it through `torchaudio`'s `MMS_FA` CTC forced aligner
   against your exact input text, producing true per-word start/end
   timestamps. As soon as those arrive (usually a few seconds after audio
   finishes), highlighting snaps to frame-accurate sync — live if you're
   still listening, or for replay/scrubbing afterwards.

If torch/torchaudio aren't installed, or alignment fails for any reason, the
app degrades gracefully to tier 1 only — nothing breaks, sync is just less
precise.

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

### About the forced-alignment dependency

`torch` + `torchaudio` are in `requirements.txt` for the precise-sync tier.
They're optional in practice — the app runs fine without them, just with
sentence-level pacing instead of word-perfect sync. Things worth knowing:

- **First run downloads ~1.2GB** (the `MMS_FA` model), cached by torch
  afterward. Runs on CPU fine, just takes a few seconds per generation.
- **No version pin needed.** torchaudio originally planned to remove the
  `forced_align`/`merge_tokens` API in 2.9 while migrating decode/encode
  to TorchCodec, but reversed course after user feedback and kept them
  ([tracking issue](https://github.com/pytorch/audio/issues/3902)). You
  may see a harmless deprecation `UserWarning` — that's expected.
- **Non-English text** gets a lightweight ASCII-folding pass (é→e, ñ→n,
  etc.) instead of proper [uroman](https://github.com/isi-nlp/uroman)
  romanization, since `MMS_FA` expects Latin-script input. This is good
  enough for accented French/German/Spanish/Italian/Portuguese text but
  isn't a full romanizer — a real uroman pass would improve accuracy
  further if this matters for your use case.
- **If a word can't be matched** (numbers, symbols, anything outside the
  aligner's character set), it's skipped in the alignment results —
  highlighting just holds on the previous word through that gap rather
  than jumping incorrectly.

> **Testing note:** the sentence-chunking + streaming protocol was verified
> end-to-end against a stub TTS server. The forced-alignment inference
> itself follows torchaudio's official `MMS_FA` tutorial pattern closely,
> but couldn't be runtime-tested in the environment this was built in
> (no room to install torch there) — worth double-checking once you have
> it running locally.

## Notes

- Voice cloning: switch to the "clone" tab and upload a `.wav` sample —
  it's forwarded to pocket-tts's `voice_wav` parameter.
- Language is tied to whichever model `pocket-tts serve` was started with
  (`--language`), so it isn't configurable per-request here.
- Nothing is persisted server-side; the generated audio only exists as an
  in-memory Blob in the browser until you hit download.
- The reading-speed slider adjusts *replay* speed only, using the browser's
  `preservesPitch` so speeding up doesn't turn the voice into a chipmunk.
  Live playback always runs at the voice's natural pace.
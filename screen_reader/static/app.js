import {SourceText, WordTimeline} from "./timeline.mjs";

/* Screen Reader frontend for /api/tts/ws.
 * Binary WebSocket messages are raw interleaved PCM, not WAV files.
 */

// ---------- DOM ----------
const workspace = document.getElementById("workspace");
const sidebarToggle = document.getElementById("sidebar-toggle");
const form = document.getElementById("config-form");
const textInput = document.getElementById("text-input");
const wordCountEl = document.getElementById("word-count");
const charCountEl = document.getElementById("char-count");
const voiceSelect = document.getElementById("voice-select");
const speedSlider = document.getElementById("speed-slider");
const speedValueEl = document.getElementById("speed-value");
const generateBtn = document.getElementById("generate-btn");
const stopBtn = document.getElementById("stop-btn");
const formError = document.getElementById("form-error");
const readerEmpty = document.getElementById("reader-empty");
const readerLines = document.getElementById("reader-lines");
const readerScroll = document.getElementById("reader-scroll");
const statusDot = document.getElementById("status-dot");
const statusText = document.getElementById("status-text");
const statusStats = document.getElementById("status-stats");
const playBtn = document.getElementById("play-btn");
const playIcon = document.getElementById("play-icon");
const pauseIcon = document.getElementById("pause-icon");
const timeDisplay = document.getElementById("time-display");
const seekSlider = document.getElementById("seek-slider");
const downloadLink = document.getElementById("download-link");
const finalAudio = document.getElementById("final-audio");

// ---------- State ----------
let wordSpans = [];
let activeIndex = -1;
let readCount = 0;
let currentSpeed = 1.0;
let ws = null;
let player = null;
let sharedAudioContext = null;
let objectUrl = null;
let generating = false;
let cancelled = false;
let protocolDone = false;
let audioDone = false;
let failed = false;
let highlightFrame = null;
let scrubbing = false;
let timeline = new WordTimeline();
let source = null;
let tail = null;
let readingVoice = "";

// ---------- Init ----------
async function loadVoices() {
  try {
    const response = await fetch("/api/voices");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.backend === "kitten") {
      const credit = document.getElementById("voice-credit");
      credit.href = "https://github.com/kjpopov/kittencpp";
      credit.textContent = "Voice by kittencpp";
      readerEmpty.lastElementChild.textContent = "click a word in the reader to play from there";
    }
    voiceSelect.replaceChildren();
    for (const voice of data.voices || []) {
      const option = document.createElement("option");
      option.value = voice;
      option.textContent = voice;
      voiceSelect.appendChild(option);
    }
    if (data.default) voiceSelect.value = data.default;
  } catch (error) {
    console.error("Could not load voices", error);
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "(could not load voices)";
    voiceSelect.replaceChildren(option);
  }
}
loadVoices();

sidebarToggle.addEventListener("click", () => {
  const collapsed = workspace.classList.toggle("collapsed");
  sidebarToggle.setAttribute("aria-expanded", String(!collapsed));
  sidebarToggle.setAttribute("aria-label", collapsed ? "Expand sidebar" : "Collapse sidebar");
});

textInput.addEventListener("input", () => {
  const text = textInput.value;
  const words = text.trim() ? text.trim().split(/\s+/) : [];
  wordCountEl.textContent = `${words.length} word${words.length === 1 ? "" : "s"}`;
  charCountEl.textContent = `${text.length} chars`;
});

speedSlider.addEventListener("input", () => {
  currentSpeed = Number.parseFloat(speedSlider.value);
  speedValueEl.textContent = `${currentSpeed.toFixed(2)}×`;
  finalAudio.playbackRate = currentSpeed;
});
speedValueEl.textContent = `${currentSpeed.toFixed(2)}×`;

function setPreservesPitch(element, value) {
  element.preservesPitch = value;
  element.mozPreservesPitch = value;
  element.webkitPreservesPitch = value;
}
setPreservesPitch(finalAudio, true);

async function ensureAudioContext() {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) throw new Error("This browser does not support Web Audio.");
  if (!sharedAudioContext || sharedAudioContext.state === "closed") sharedAudioContext = new AudioContextClass();
  if (sharedAudioContext.state === "suspended") await sharedAudioContext.resume();
  if (sharedAudioContext.state !== "running") throw new Error(`AudioContext is ${sharedAudioContext.state}.`);
  return sharedAudioContext;
}

// ---------- Reader ----------
function renderReader(text, native = false) {
  readerLines.replaceChildren();
  wordSpans = [];
  activeIndex = -1;
  readCount = 0;
  source = native ? new SourceText(text) : null;
  tail = null;
  readerEmpty.style.display = "none";
  readerLines.classList.add("visible");
  if (native) {
    tail = document.createElement("div");
    tail.className = "line-content source-text";
    tail.title = "Click to read from here";
    tail.textContent = text;
    readerLines.append(tail);
    return;
  }
  const paragraphs = text.split(/\n+/).map(value => value.trim()).filter(Boolean);
  paragraphs.forEach((paragraph, index) => {
    const row = document.createElement("div");
    row.className = "reader-line";
    const gutter = document.createElement("span");
    gutter.className = "line-num";
    gutter.textContent = String(index + 1);
    const content = document.createElement("span");
    content.className = "line-content";
    for (const word of paragraph.split(/\s+/).filter(Boolean)) {
      const span = document.createElement("span");
      span.className = "word";
      span.textContent = word;
      content.append(span, document.createTextNode(" "));
      wordSpans.push(span);
    }
    row.append(gutter, content);
    readerLines.appendChild(row);
  });
}

// Keep unspoken Markdown as text nodes. Each chunk replaces only the remaining suffix.
function appendWords(words) {
  let cursor = source.text.length - tail.lastChild.length;
  const fragment = document.createDocumentFragment();
  for (const word of words) {
    const begin = source.indexAt(word.beginByte);
    const end = source.indexAt(word.endByte);
    if (begin < cursor || end <= begin) throw new Error("Invalid word range.");
    if (begin > cursor) fragment.append(source.text.slice(cursor, begin));
    const span = document.createElement("span");
    span.className = "word";
    span.dataset.index = String(wordSpans.length);
    span.dataset.byte = String(word.beginByte);
    span.textContent = source.text.slice(begin, end);
    fragment.append(span);
    wordSpans.push(span);
    cursor = end;
  }
  fragment.append(document.createTextNode(source.text.slice(cursor)));
  tail.lastChild.replaceWith(fragment);
}

function highlightAt(seconds) {
  const {active: index, read} = timeline.positionAt(seconds);
  if (index === activeIndex && read === readCount) return;
  wordSpans[activeIndex]?.classList.remove("active");
  // Only touch words crossed by the playhead, in either direction.
  for (let i = Math.min(readCount, read); i < Math.max(readCount, read); i++) {
    wordSpans[i].classList.toggle("read", i < read);
  }
  readCount = read;
  activeIndex = index;
  if (index < 0) {
    if (!read) readerScroll.scrollTop = 0;
    return;
  }
  const next = wordSpans[index];
  next.classList.add("active");
  const word = next.getBoundingClientRect();
  const pane = readerScroll.getBoundingClientRect();
  if (word.top < pane.top || word.bottom > pane.bottom) {
    readerScroll.scrollTop += word.top - pane.top - Math.max(0, (pane.height - word.height) / 2);
  }
}

// ---------- UI helpers ----------
function setStatus(text, mode = null) {
  statusText.textContent = text;
  statusDot.className = "status-dot" + (mode ? ` ${mode}` : "");
}
function setStats(text) { statusStats.textContent = text ? `· ${text}` : ""; }
function showError(text) { formError.textContent = text; formError.hidden = false; }
function clearError() { formError.textContent = ""; formError.hidden = true; }
function setUiGenerating(value) {
  generating = value;
  generateBtn.hidden = value;
  stopBtn.hidden = !value;
  textInput.disabled = value;
}
function setPlayIcon(playing) {
  playIcon.hidden = playing;
  pauseIcon.hidden = !playing;
  playBtn.setAttribute("aria-label", playing ? "Pause" : "Play");
}
function formatTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

// ---------- Word tracking ----------
function startHighlight(clock) {
  stopHighlight();
  const tick = () => {
    highlightAt(clock());
    highlightFrame = requestAnimationFrame(tick);
  };
  tick();
}

function stopHighlight() {
  if (highlightFrame !== null) cancelAnimationFrame(highlightFrame);
  highlightFrame = null;
}

// ---------- Raw PCM player ----------
class StreamingPlayer {
  constructor(audioContext) {
    this.audioContext = audioContext;
    this.sampleRate = null;
    this.channels = null;
    this.bitsPerSample = null;
    this.nextStartTime = 0;
    this.audioSecondsScheduled = 0;
    this.segments = [];
    this.segmentIndex = 0;
    this.activeSources = new Set();
    this.streamEnded = false;
    this.completed = false;
    this.firstAudioFired = false;
    this.stopped = false;
    this.onFirstAudio = null;
    this.onComplete = null;
  }

  setFormat(sampleRate, channels, bitsPerSample) {
    if (bitsPerSample !== 16) throw new Error(`Browser playback supports 16-bit PCM, got ${bitsPerSample}-bit.`);
    if (sampleRate <= 0 || channels <= 0) throw new Error("Invalid audio format.");
    this.sampleRate = sampleRate;
    this.channels = channels;
    this.bitsPerSample = bitsPerSample;
  }

  push(chunk) {
    if (this.stopped) return;
    if (!this.sampleRate) throw new Error("PCM arrived before the format message.");
    // The server sends one complete PCM message per synthesis chunk.
    if (chunk.length % (this.channels * 2)) throw new Error("Incomplete PCM frame.");
    if (chunk.length) this.schedule(chunk);
  }

  finish() {
    if (this.stopped) return;
    this.streamEnded = true;
    this.maybeComplete();
  }

  stop() {
    this.stopped = true;
    for (const source of this.activeSources) {
      try { source.stop(); } catch {}
      try { source.disconnect(); } catch {}
    }
    this.activeSources.clear();
  }

  // Seconds of audio actually played so far; holds position during buffering gaps.
  playedAudioSeconds() {
    const now = this.audioContext.getOutputTimestamp?.().contextTime ?? this.audioContext.currentTime;
    while (this.segments[this.segmentIndex + 1]?.start <= now) this.segmentIndex++;
    const segment = this.segments[this.segmentIndex];
    return segment.offset + Math.max(0, Math.min(now, segment.end) - segment.start);
  }

  schedule(bytes) {
    const frameSize = this.channels * 2;
    const frames = bytes.length / frameSize;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const buffer = this.audioContext.createBuffer(this.channels, frames, this.sampleRate);
    for (let channel = 0; channel < this.channels; channel++) {
      const output = buffer.getChannelData(channel);
      for (let frame = 0; frame < frames; frame++) {
        const offset = (frame * this.channels + channel) * 2;
        const value = view.getInt16(offset, true);
        const sample = value < 0 ? value / 32768 : value / 32767;
        output[frame] = sample;
      }
    }
    const source = this.audioContext.createBufferSource();
    source.buffer = buffer;
    source.connect(this.audioContext.destination);
    const startTime = Math.max(this.audioContext.currentTime + 0.04, this.nextStartTime);
    this.nextStartTime = startTime + buffer.duration;
    this.segments.push({start: startTime, end: startTime + buffer.duration, offset: this.audioSecondsScheduled});
    this.audioSecondsScheduled += buffer.duration;
    this.activeSources.add(source);
    source.addEventListener("ended", () => {
      this.activeSources.delete(source);
      try { source.disconnect(); } catch {}
      this.maybeComplete();
    }, {once: true});
    source.start(startTime);
    if (!this.firstAudioFired) {
      this.firstAudioFired = true;
      this.onFirstAudio?.();
    }
  }

  maybeComplete() {
    if (this.completed || this.stopped || !this.streamEnded || this.activeSources.size) return;
    this.completed = true;
    this.onComplete?.();
  }
}

// ---------- WAV assembly ----------
function pcmToWavBlob(chunks, sampleRate, channels, bitsPerSample) {
  const length = chunks.reduce((sum, chunk) => sum + chunk.length, 0);
  if (!length) throw new Error("The server returned no audio data.");
  const bytesPerSample = bitsPerSample / 8;
  const blockAlign = channels * bytesPerSample;
  const header = new ArrayBuffer(44);
  const view = new DataView(header);
  const write = (offset, text) => {
    for (let index = 0; index < text.length; index++) view.setUint8(offset + index, text.charCodeAt(index));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + length, true);
  write(8, "WAVE");
  write(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * blockAlign, true);
  view.setUint16(32, blockAlign, true);
  view.setUint16(34, bitsPerSample, true);
  write(36, "data");
  view.setUint32(40, length, true);
  return new Blob([header, ...chunks], {type: "audio/wav"});
}

// ---------- Generation ----------
function socketUrl(path) {
  return `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}${path}`;
}

function closeSocket() {
  const current = ws;
  ws = null;
  if (current && (current.readyState === WebSocket.OPEN || current.readyState === WebSocket.CONNECTING)) {
    try { current.close(1000, "Client cleanup"); } catch {}
  }
}

function resetForNewRun() {
  source = null;
  tail = null;
  clearError();
  stopHighlight();
  closeSocket();
  player?.stop();
  player = null;
  if (objectUrl) URL.revokeObjectURL(objectUrl);
  objectUrl = null;
  finalAudio.pause();
  finalAudio.removeAttribute("src");
  finalAudio.load();
  timeline = new WordTimeline();
  scrubbing = false;
  cancelled = false;
  protocolDone = false;
  audioDone = false;
  failed = false;
  playBtn.disabled = true;
  seekSlider.disabled = true;
  seekSlider.value = 0;
  downloadLink.removeAttribute("href");
  downloadLink.setAttribute("aria-disabled", "true");
  timeDisplay.textContent = "0:00 / 0:00";
  setPlayIcon(false);
  setStats("");
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (generating) return;
  const text = textInput.value;
  if (!text.trim()) {
    showError("Paste some text first.");
    return;
  }
  try {
    // Resume inside the user gesture before network work begins.
    await ensureAudioContext();
    readingVoice = voiceSelect.value;
    generate(text);
  } catch (error) {
    console.error(error);
    failRun(error.message || "Could not start audio.");
  }
});

stopBtn.addEventListener("click", () => cancelGeneration());

readerLines.addEventListener("click", async event => {
  if (!source || !tail.contains(event.target) || !window.getSelection().isCollapsed) return;
  const span = event.target.closest(".word");
  try {
    if (span && audioDone && objectUrl) {
      // The assembled WAV is already in memory, even if live playback is still running.
      player.stop();
      if (generating) stopHighlight();
      setUiGenerating(false);
      playBtn.disabled = seekSlider.disabled = false;
      finalAudio.currentTime = timeline.starts[Number(span.dataset.index)];
      updateReplayHighlight();
      if (finalAudio.paused) await finalAudio.play();
      return;
    }
    let byte;
    if (span) {
      byte = Number(span.dataset.byte);
    } else {
      // For text ahead of synthesis, convert the clicked caret to a source offset.
      const {clientX: x, clientY: y} = event;
      const caret = document.caretPositionFromPoint?.(x, y);
      const range = caret ? null : document.caretRangeFromPoint?.(x, y);
      const node = caret?.offsetNode ?? range?.startContainer;
      if (node?.parentNode !== tail || node.nodeType !== Node.TEXT_NODE) return;
      const offset = caret?.offset ?? range.startOffset;
      const before = document.createRange();
      before.setStart(tail, 0);
      before.setEnd(node, offset);
      let index = before.toString().length;
      if (offset && !/\s/.test(source.text[index - 1]) && !/\w/.test(source.text[index] ?? "")) index--;
      byte = source.byteAt(index);
    }
    const selected = source;
    await ensureAudioContext();
    if (selected === source) generate(selected.text, byte);
  } catch (error) {
    failRun(error.message || "Could not seek.");
  }
});

function generate(text, resumeByte = 0) {
  resetForNewRun();
  if (!resumeByte) readerScroll.scrollTop = 0;
  setUiGenerating(true);
  setStatus("Connecting…", "busy");

  const request = {text};
  if (readingVoice) request.voice = readingVoice;
  if (resumeByte) request.resumeByte = resumeByte;

  player = new StreamingPlayer(sharedAudioContext);
  const run = player;
  const startedAt = performance.now();
  let firstAudioAt = null;
  let format = null;
  const pcmChunks = [];

  player.onFirstAudio = () => {
    firstAudioAt = (performance.now() - startedAt) / 1000;
    setStatus("Playing live", "playing");
    startHighlight(() => player.playedAudioSeconds());
  };
  player.onComplete = () => {
    if (failed || cancelled) return;
    stopHighlight();
    highlightAt(run.audioSecondsScheduled);
    finishRun();
  };

  const socket = new WebSocket(socketUrl("/api/tts/ws"));
  socket.binaryType = "arraybuffer";
  ws = socket;

  socket.addEventListener("open", () => {
    if (ws !== socket) return;
    setStatus("Generating…", "busy");
    socket.send(JSON.stringify(request));
  });

  socket.addEventListener("message", event => {
    if (ws !== socket || failed || cancelled) return;
    try {
      if (typeof event.data !== "string") {
        const chunk = new Uint8Array(event.data);
        pcmChunks.push(chunk);
        player.push(chunk);
        return;
      }

      const message = JSON.parse(event.data);
      switch (message.type) {
        case "format":
          format = message;
          renderReader(text, message.backend === "kitten");
          player.setFormat(Number(message.sampleRate), Number(message.channels), Number(message.bitsPerSample));
          break;
        case "chunk":
          appendWords(message.words);
          timeline.appendChunk(message, format.sampleRate);
          break;
        case "sentence":
          timeline.append(message);
          break;
        case "audio_done": {
          audioDone = true;
          if (!format) throw new Error("Audio ended without a format message.");
          const blob = pcmToWavBlob(pcmChunks, format.sampleRate, format.channels, format.bitsPerSample);
          pcmChunks.length = 0;
          objectUrl = URL.createObjectURL(blob);
          finalAudio.src = objectUrl;
          finalAudio.playbackRate = currentSpeed;
          setPreservesPitch(finalAudio, true);
          downloadLink.href = objectUrl;
          downloadLink.setAttribute("aria-disabled", "false");
          finalAudio.addEventListener("loadedmetadata", () => {
            if (player !== run) return;
            const elapsed = (performance.now() - startedAt) / 1000;
            const stats = [];
            if (firstAudioAt !== null) stats.push(`first audio ${firstAudioAt.toFixed(2)}s`);
            stats.push(`generated ${elapsed.toFixed(2)}s`);
            setStats(stats.join(" · "));
            timeDisplay.textContent = `0:00 / ${formatTime(finalAudio.duration)}`;
          }, {once: true});
          finalAudio.load();
          player.finish();
          break;
        }
        case "alignment":
          if (Array.isArray(message.words)) timeline.align(message.words);
          if (!generating && finalAudio.paused && finalAudio.currentTime > 0) updateReplayHighlight();
          break;
        case "alignment_error":
          console.info("Forced alignment unavailable:", message.message);
          break;
        case "done":
          protocolDone = true;
          break;
        case "error":
          failRun(message.message || "The server reported an error.");
          break;
        default:
          console.warn("Unknown server message", message);
      }
    } catch (error) {
      console.error("WebSocket message failed", error);
      failRun(error.message || "Could not process the server response.");
    }
  });

  socket.addEventListener("close", event => {
    if (ws !== socket) return;
    ws = null;
    console.debug("WebSocket closed", {code: event.code, wasClean: event.wasClean, protocolDone, audioDone});
    // After audio_done only optional alignment remains. Losing it must not
    // interrupt scheduled playback or an active replay highlight.
    if (cancelled || failed || protocolDone || audioDone) return;
    failRun("Connection closed before the server completed the request.");
  });
}

function failRun(message) {
  if (failed) return;
  failed = true;
  protocolDone = true;
  stopHighlight();
  player?.stop();
  closeSocket();
  setUiGenerating(false);
  setStatus("Error", "error");
  showError(message || "Something went wrong.");
}

function cancelGeneration() {
  cancelled = true;
  protocolDone = true;
  closeSocket();
  stopHighlight();
  player?.stop();
  finalAudio.pause();
  setUiGenerating(false);
  setStatus("Cancelled");
}

function finishRun() {
  if (failed || cancelled) return;
  setUiGenerating(false);
  setStatus("Finished — ready to replay");
  playBtn.disabled = !finalAudio.src;
  seekSlider.disabled = !finalAudio.src;
}

// ---------- Replay controls ----------
playBtn.addEventListener("click", async () => {
  try {
    if (finalAudio.paused) {
      finalAudio.playbackRate = currentSpeed;
      await finalAudio.play();
    } else {
      finalAudio.pause();
    }
  } catch (error) {
    console.error("Replay failed", error);
    showError("The browser could not start replay.");
  }
});

function updateReplayHighlight() {
  highlightAt(finalAudio.currentTime);
}

finalAudio.addEventListener("play", () => {
  if (generating || finalAudio.paused) return;
  startHighlight(() => finalAudio.currentTime);
  setPlayIcon(true);
  setStatus("Playing", "playing");
});
finalAudio.addEventListener("pause", () => {
  if (generating || !finalAudio.paused) return;
  stopHighlight();
  updateReplayHighlight();
  setPlayIcon(false);
  if (!finalAudio.ended) setStatus("Paused");
});
finalAudio.addEventListener("ended", () => {
  if (generating || !finalAudio.ended) return;
  stopHighlight();
  updateReplayHighlight();
  setPlayIcon(false);
  setStatus("Finished — ready to replay");
});
finalAudio.addEventListener("timeupdate", () => {
  if (generating || !Number.isFinite(finalAudio.duration) || finalAudio.duration <= 0) return;
  timeDisplay.textContent = `${formatTime(finalAudio.currentTime)} / ${formatTime(finalAudio.duration)}`;
  if (!scrubbing) seekSlider.value = String(Math.round(finalAudio.currentTime / finalAudio.duration * 1000));
});
seekSlider.addEventListener("input", () => {
  if (!Number.isFinite(finalAudio.duration) || finalAudio.duration <= 0) return;
  scrubbing = true;
  finalAudio.currentTime = Number(seekSlider.value) / 1000 * finalAudio.duration;
  updateReplayHighlight();
});
seekSlider.addEventListener("change", () => { scrubbing = false; });

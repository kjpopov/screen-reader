"use strict";

/* Pocket Reader frontend for /api/tts/ws.
 * Binary WebSocket messages are raw interleaved PCM, not WAV files.
 */

// ---------- DOM ----------
const workspace = document.getElementById("workspace");
const sidebarToggle = document.getElementById("sidebar-toggle");
const form = document.getElementById("config-form");
const textInput = document.getElementById("text-input");
const wordCountEl = document.getElementById("word-count");
const charCountEl = document.getElementById("char-count");
const voiceTabs = document.getElementById("voice-tabs");
const voiceSelect = document.getElementById("voice-select");
const voiceUrlInput = document.getElementById("voice-url");
const voiceFileInput = document.getElementById("voice-file");
const fileDropLabel = document.getElementById("file-drop-label");
const speedSlider = document.getElementById("speed-slider");
const speedValueEl = document.getElementById("speed-value");
const generateBtn = document.getElementById("generate-btn");
const stopBtn = document.getElementById("stop-btn");
const formError = document.getElementById("form-error");
const readerEmpty = document.getElementById("reader-empty");
const readerLines = document.getElementById("reader-lines");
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
let activeSpan = null;
let activeTab = "builtin";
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
let estimateRafId = null;
let scrubbing = false;
let sentenceTimeline = [];
let cumulativeDuration = 0;
let alignmentWords = null;
let alignmentPointer = 0;

// ---------- Init ----------
async function loadVoices() {
  try {
    const response = await fetch("/api/voices");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    voiceSelect.replaceChildren();
    for (const voice of data.voices || []) {
      const option = document.createElement("option");
      option.value = voice;
      option.textContent = voice;
      voiceSelect.appendChild(option);
    }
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

voiceTabs.addEventListener("click", event => {
  const button = event.target.closest(".tab");
  if (!button) return;
  activeTab = button.dataset.tab;
  for (const tab of voiceTabs.querySelectorAll(".tab")) tab.classList.toggle("active", tab === button);
  for (const panel of document.querySelectorAll(".tab-panel")) panel.hidden = panel.dataset.panel !== activeTab;
});

voiceFileInput.addEventListener("change", () => {
  const file = voiceFileInput.files[0];
  fileDropLabel.textContent = file ? file.name : "choose a .wav sample to clone";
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

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(reader.error || new Error("Could not read file"));
    reader.readAsDataURL(file);
  });
}

async function ensureAudioContext() {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  if (!AudioContextClass) throw new Error("This browser does not support Web Audio.");
  if (!sharedAudioContext || sharedAudioContext.state === "closed") sharedAudioContext = new AudioContextClass();
  if (sharedAudioContext.state === "suspended") await sharedAudioContext.resume();
  if (sharedAudioContext.state !== "running") throw new Error(`AudioContext is ${sharedAudioContext.state}.`);
  return sharedAudioContext;
}

// ---------- Reader ----------
function renderReader(text) {
  readerLines.replaceChildren();
  wordSpans = [];
  activeSpan = null;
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
  readerEmpty.style.display = paragraphs.length ? "none" : "";
  readerLines.classList.toggle("visible", paragraphs.length > 0);
}

function highlightWord(index) {
  if (index < 0 || index >= wordSpans.length) return;
  const next = wordSpans[index];
  if (next === activeSpan) return;
  if (activeSpan) {
    activeSpan.classList.remove("active");
    activeSpan.classList.add("read");
  }
  next.classList.remove("read");
  next.classList.add("active");
  activeSpan = next;
  next.scrollIntoView({block: "center", behavior: "smooth"});
}

function clearHighlight() {
  for (const span of wordSpans) span.classList.remove("active", "read");
  activeSpan = null;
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

// ---------- Timelines ----------
function resetTimeline() {
  sentenceTimeline = [];
  cumulativeDuration = 0;
  alignmentWords = null;
  alignmentPointer = 0;
}

function addSentenceToTimeline(message) {
  const words = message.text.split(/\s+/).filter(Boolean);
  let offset = 0;
  const entries = words.map(word => {
    const entry = {charStart: offset};
    offset += word.length + 1;
    return entry;
  });
  sentenceTimeline.push({
    wordStart: message.wordStart,
    duration: message.duration,
    cumulativeStart: cumulativeDuration,
    totalChars: Math.max(1, offset - 1),
    words: entries,
  });
  cumulativeDuration += message.duration;
}

function wordIndexFromSentenceTimeline(elapsed) {
  if (!sentenceTimeline.length) return null;
  let segment = sentenceTimeline[sentenceTimeline.length - 1];
  for (const candidate of sentenceTimeline) {
    if (elapsed < candidate.cumulativeStart + candidate.duration) {
      segment = candidate;
      break;
    }
  }
  const inside = Math.max(0, elapsed - segment.cumulativeStart);
  const fraction = segment.duration > 0 ? Math.min(1, inside / segment.duration) : 1;
  const target = fraction * segment.totalChars;
  let localIndex = 0;
  for (let index = 0; index < segment.words.length; index++) {
    if (segment.words[index].charStart <= target) localIndex = index;
    else break;
  }
  return segment.wordStart + localIndex;
}

function wordIndexFromAlignment(elapsed) {
  if (!alignmentWords?.length) return null;
  while (alignmentPointer < alignmentWords.length - 1 && alignmentWords[alignmentPointer + 1].start <= elapsed) alignmentPointer++;
  while (alignmentPointer > 0 && alignmentWords[alignmentPointer].start > elapsed) alignmentPointer--;
  return alignmentWords[alignmentPointer].wordIndex;
}

function wordIndexForElapsed(elapsed) {
  return wordIndexFromAlignment(elapsed) ?? wordIndexFromSentenceTimeline(elapsed);
}

function startLiveHighlight() {
  stopLiveHighlight();
  const tick = () => {
    if (!player || player.stopped || player.playbackStartTime === null) return;
    const elapsed = Math.max(0, player.audioContext.currentTime - player.playbackStartTime);
    const index = wordIndexForElapsed(Math.min(elapsed, player.audioSecondsScheduled));
    if (index !== null && wordSpans.length) highlightWord(Math.min(index, wordSpans.length - 1));
    estimateRafId = requestAnimationFrame(tick);
  };
  estimateRafId = requestAnimationFrame(tick);
}

function stopLiveHighlight() {
  if (estimateRafId !== null) cancelAnimationFrame(estimateRafId);
  estimateRafId = null;
}

// ---------- Raw PCM player ----------
class StreamingPlayer {
  constructor(audioContext) {
    this.audioContext = audioContext;
    this.sampleRate = null;
    this.channels = null;
    this.bitsPerSample = null;
    this.pending = new Uint8Array(0);
    this.nextStartTime = 0;
    this.playbackStartTime = null;
    this.audioSecondsScheduled = 0;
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
    const merged = new Uint8Array(this.pending.length + chunk.length);
    merged.set(this.pending);
    merged.set(chunk, this.pending.length);
    this.pending = merged;
    this.flush(false);
  }

  finish() {
    if (this.stopped) return;
    this.streamEnded = true;
    this.flush(true);
    this.maybeComplete();
  }

  stop() {
    this.stopped = true;
    this.pending = new Uint8Array(0);
    for (const source of this.activeSources) {
      try { source.stop(); } catch {}
      try { source.disconnect(); } catch {}
    }
    this.activeSources.clear();
  }

  flush(force) {
    if (!this.sampleRate || this.stopped) return;
    const frameSize = this.channels * 2;
    const threshold = 16384 - (16384 % frameSize);
    while (this.pending.length >= threshold || (force && this.pending.length >= frameSize)) {
      const available = this.pending.length - (this.pending.length % frameSize);
      const length = force ? available : Math.min(available, threshold);
      if (length <= 0) break;
      const bytes = this.pending.slice(0, length);
      this.pending = this.pending.slice(length);
      this.schedule(bytes);
    }
    if (force && this.pending.length) {
      console.warn("Discarding incomplete PCM frame", this.pending.length);
      this.pending = new Uint8Array(0);
    }
  }

  schedule(bytes) {
    const frameSize = this.channels * 2;
    const frames = bytes.length / frameSize;
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const buffer = this.audioContext.createBuffer(this.channels, frames, this.sampleRate);
    let peak = 0;
    for (let channel = 0; channel < this.channels; channel++) {
      const output = buffer.getChannelData(channel);
      for (let frame = 0; frame < frames; frame++) {
        const offset = (frame * this.channels + channel) * 2;
        const value = view.getInt16(offset, true);
        const sample = value < 0 ? value / 32768 : value / 32767;
        output[frame] = sample;
        peak = Math.max(peak, Math.abs(sample));
      }
    }
    const source = this.audioContext.createBufferSource();
    source.buffer = buffer;
    source.connect(this.audioContext.destination);
    const startTime = Math.max(this.audioContext.currentTime + 0.04, this.nextStartTime);
    if (this.playbackStartTime === null) this.playbackStartTime = startTime;
    this.nextStartTime = startTime + buffer.duration;
    this.audioSecondsScheduled += buffer.duration;
    this.activeSources.add(source);
    source.addEventListener("ended", () => {
      this.activeSources.delete(source);
      try { source.disconnect(); } catch {}
      this.maybeComplete();
    }, {once: true});
    console.debug("PCM scheduled", {bytes: bytes.length, frames, duration: buffer.duration, peak, contextState: this.audioContext.state});
    source.start(startTime);
    if (!this.firstAudioFired) {
      this.firstAudioFired = true;
      this.onFirstAudio?.();
    }
  }

  maybeComplete() {
    if (this.completed || this.stopped || !this.streamEnded || this.activeSources.size || this.pending.length) return;
    this.completed = true;
    this.onComplete?.();
  }
}

// ---------- WAV assembly ----------
function concatenate(arrays) {
  const total = arrays.reduce((sum, item) => sum + item.length, 0);
  const result = new Uint8Array(total);
  let offset = 0;
  for (const item of arrays) {
    result.set(item, offset);
    offset += item.length;
  }
  return result;
}

function pcmToWavBlob(pcm, sampleRate, channels, bitsPerSample) {
  const bytesPerSample = bitsPerSample / 8;
  const blockAlign = channels * bytesPerSample;
  const header = new ArrayBuffer(44 + pcm.length);
  const view = new DataView(header);
  const write = (offset, text) => {
    for (let index = 0; index < text.length; index++) view.setUint8(offset + index, text.charCodeAt(index));
  };
  write(0, "RIFF");
  view.setUint32(4, 36 + pcm.length, true);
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
  view.setUint32(40, pcm.length, true);
  new Uint8Array(header, 44).set(pcm);
  return new Blob([header], {type: "audio/wav"});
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
  clearError();
  stopLiveHighlight();
  closeSocket();
  player?.stop();
  player = null;
  if (objectUrl) URL.revokeObjectURL(objectUrl);
  objectUrl = null;
  finalAudio.pause();
  finalAudio.removeAttribute("src");
  finalAudio.load();
  clearHighlight();
  resetTimeline();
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
  const text = textInput.value.trim();
  if (!text) {
    showError("Paste some text first.");
    return;
  }
  try {
    // Resume inside the user gesture before network work begins.
    await ensureAudioContext();
    await generate(text);
  } catch (error) {
    console.error(error);
    failRun(error.message || "Could not start audio.");
  }
});

stopBtn.addEventListener("click", () => cancelGeneration());

async function generate(text) {
  resetForNewRun();
  renderReader(text);
  setUiGenerating(true);
  setStatus("Connecting…", "busy");

  const request = {text};
  if (activeTab === "builtin" && voiceSelect.value) request.voice_url = voiceSelect.value;
  if (activeTab === "url" && voiceUrlInput.value.trim()) request.voice_url = voiceUrlInput.value.trim();
  if (activeTab === "upload") {
    const file = voiceFileInput.files[0];
    if (!file) throw new Error("Choose a WAV voice sample first.");
    request.voice_wav_base64 = await fileToBase64(file);
    request.voice_wav_name = file.name;
  }

  const context = await ensureAudioContext();
  player = new StreamingPlayer(context);
  const startedAt = performance.now();
  let firstAudioAt = null;
  let format = null;
  const pcmChunks = [];

  player.onFirstAudio = () => {
    firstAudioAt = (performance.now() - startedAt) / 1000;
    setStatus("Playing live", "playing");
    startLiveHighlight();
  };
  player.onComplete = () => {
    if (failed || cancelled) return;
    stopLiveHighlight();
    if (wordSpans.length) highlightWord(wordSpans.length - 1);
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

  socket.addEventListener("message", async event => {
    if (ws !== socket || failed || cancelled) return;
    try {
      if (typeof event.data !== "string") {
        const buffer = event.data instanceof ArrayBuffer ? event.data : await event.data.arrayBuffer();
        const chunk = new Uint8Array(buffer);
        pcmChunks.push(chunk.slice());
        player.push(chunk);
        return;
      }

      const message = JSON.parse(event.data);
      switch (message.type) {
        case "format":
          format = message;
          player.setFormat(Number(message.sampleRate), Number(message.channels), Number(message.bitsPerSample));
          break;
        case "sentence":
          addSentenceToTimeline(message);
          break;
        case "audio_done": {
          audioDone = true;
          player.finish();
          if (!format) throw new Error("Audio ended without a format message.");
          const pcm = concatenate(pcmChunks);
          if (!pcm.length) throw new Error("The server returned no audio data.");
          const blob = pcmToWavBlob(pcm, format.sampleRate, format.channels, format.bitsPerSample);
          objectUrl = URL.createObjectURL(blob);
          finalAudio.src = objectUrl;
          finalAudio.playbackRate = currentSpeed;
          setPreservesPitch(finalAudio, true);
          downloadLink.href = objectUrl;
          downloadLink.setAttribute("aria-disabled", "false");
          finalAudio.addEventListener("loadedmetadata", () => {
            const elapsed = (performance.now() - startedAt) / 1000;
            const stats = [];
            if (firstAudioAt !== null) stats.push(`first audio ${firstAudioAt.toFixed(2)}s`);
            stats.push(`generated ${elapsed.toFixed(2)}s`);
            setStats(stats.join(" · "));
            timeDisplay.textContent = `0:00 / ${formatTime(finalAudio.duration)}`;
          }, {once: true});
          finalAudio.load();
          break;
        }
        case "alignment":
          alignmentWords = Array.isArray(message.words) && message.words.length ? message.words : null;
          alignmentPointer = 0;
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
    if (ws === socket) ws = null;
    console.debug("WebSocket closed", {code: event.code, wasClean: event.wasClean, protocolDone, audioDone});
    // A normal close after done must never stop scheduled Web Audio playback.
    if (cancelled || failed || protocolDone || (audioDone && event.code === 1000)) return;
    failRun("Connection closed before the server completed the request.");
  });
}

function failRun(message) {
  if (failed) return;
  failed = true;
  protocolDone = true;
  stopLiveHighlight();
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
  stopLiveHighlight();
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

finalAudio.addEventListener("play", () => {
  setPlayIcon(true);
  setStatus("Playing", "playing");
});
finalAudio.addEventListener("pause", () => {
  setPlayIcon(false);
  if (!finalAudio.ended) setStatus("Paused");
});
finalAudio.addEventListener("ended", () => {
  setPlayIcon(false);
  setStatus("Finished — ready to replay");
});
finalAudio.addEventListener("timeupdate", () => {
  if (!Number.isFinite(finalAudio.duration) || finalAudio.duration <= 0) return;
  timeDisplay.textContent = `${formatTime(finalAudio.currentTime)} / ${formatTime(finalAudio.duration)}`;
  if (!scrubbing) seekSlider.value = String(Math.round(finalAudio.currentTime / finalAudio.duration * 1000));
  const index = wordIndexForElapsed(finalAudio.currentTime);
  if (index !== null && wordSpans.length) highlightWord(Math.min(index, wordSpans.length - 1));
});
seekSlider.addEventListener("input", () => {
  scrubbing = true;
  if (!Number.isFinite(finalAudio.duration) || finalAudio.duration <= 0) return;
  finalAudio.currentTime = Number(seekSlider.value) / 1000 * finalAudio.duration;
  const index = wordIndexForElapsed(finalAudio.currentTime);
  if (index !== null && wordSpans.length) highlightWord(Math.min(index, wordSpans.length - 1));
});
seekSlider.addEventListener("change", () => { scrubbing = false; });

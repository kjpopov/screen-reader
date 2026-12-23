import assert from "node:assert/strict";
import test from "node:test";
import {WordTimeline} from "../screen_reader/static/timeline.mjs";

test("silence, sentence boundaries and backward seeks use the same clock", () => {
  const timeline = new WordTimeline();
  timeline.append({wordStart: 0, wordCount: 2, duration: 2, wordStarts: [0.3, 1]});
  timeline.append({wordStart: 2, wordCount: 1, duration: 1, wordStarts: [0.25]});
  assert.deepEqual([0, 0.3, 2, 2.25, 3, 1, 0.1].map(t => timeline.indexAt(t)), [-1, 0, 1, 2, 2, 1, -1]);
});

test("a word split across chunks keeps its original start", () => {
  const timeline = new WordTimeline();
  timeline.append({wordStart: 0, wordCount: 1, duration: 2, wordStarts: [0.2]});
  timeline.append({wordStart: 0, wordCount: 2, duration: 1, wordStarts: [0.1, 0.5]});
  assert.deepEqual(timeline.starts, [0.2, 2.5]);
});

test("alignment retains skipped words and corrects out-of-order estimates", () => {
  const timeline = new WordTimeline();
  timeline.append({wordStart: 0, wordCount: 5, duration: 3, wordStarts: [0.1, 0.4, 1, 2, 2.5]});
  timeline.align([{wordIndex: 1, start: 0.5, end: 1.2}, {wordIndex: 3, start: 1.8, end: 2}]);
  assert.deepEqual(timeline.starts, [0.1, 0.5, 1.2, 1.8, 2.5]);
});

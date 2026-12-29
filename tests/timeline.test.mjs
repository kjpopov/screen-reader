import assert from 'node:assert/strict';
import test from 'node:test';
import {SourceText, WordTimeline, liveStartOffset} from '../screen_reader/static/timeline.mjs';

test('Kitten byte ranges preserve the original Markdown and UTF-16 click positions', () => {
  const text = '  🍏 Café. Pay **$12.50** now.\n3.5 kg';
  const source = new SourceText(text);
  for (const word of ['🍏', 'Café', '$12.50', '3.5 kg']) {
    const begin = text.indexOf(word);
    const bytes = new TextEncoder().encode(text.slice(0, begin)).length;
    assert.equal(source.byteAt(begin), bytes);
    assert.equal(source.indexAt(bytes), begin);
    assert.equal(source.indexAt(source.byteAt(begin + word.length)), begin + word.length);
  }
  assert.equal(source.byteAt(3), 2); // The second half of the emoji.
  assert.throws(() => source.indexAt(3));
});

test('Kitten timings are sample-based across chunks, gaps and backwards seeks', () => {
  const timeline = new WordTimeline();
  for (const sampleOffset of [0, 48000]) {
    timeline.appendChunk({sampleOffset, words: [{beginSample: 6000, endSample: 36000}]}, 24000);
  }
  assert.deepEqual(timeline.starts, [0.25, 2.25]);
  assert.deepEqual(timeline.positionAt(4), {active: -1, read: 2});
  assert.deepEqual(timeline.positionAt(2.25), {active: 1, read: 1});
  assert.deepEqual(timeline.positionAt(1.5), {active: -1, read: 1});
  assert.deepEqual(timeline.positionAt(0.25), {active: 0, read: 0});
  assert.deepEqual([0, 0.25, 1.5, 2, 2.25, 4, 1].map(t => timeline.positionAt(t).active), [-1, 0, -1, -1, 1, -1, 0]);
});

test('live startup keeps 50 ms before a quiet onset and preserves the original samples', () => {
  const samples = new Float32Array(24000);
  samples[7200] = -0.0003;
  samples[9500] = 0.7;
  const original = samples.slice();
  assert.equal(liveStartOffset(samples, 24000, 0.4), 0.25);
  assert.equal(liveStartOffset(samples, 24000, 0.2), 0.15);
  assert.equal(liveStartOffset(samples, 24000, 0), 0);
  assert.deepEqual(samples, original);
  samples[24] = 0.01;
  assert.equal(liveStartOffset(samples, 24000, 0.4), 0);
  samples.fill(0);
  assert.equal(liveStartOffset(samples, 24000, 0.4), 0);
  samples[20000] = 0.7;
  assert.equal(liveStartOffset(samples, 24000, 0.9), 0.5);
});

test('live onset ignores exactly eight PCM16 counts of either sign', () => {
  for (const scale of [1 / 32767, -1 / 32768]) {
    const samples = new Float32Array(24000);
    samples[0] = 8 * scale;
    samples[7200] = 9 * scale;
    assert.equal(liveStartOffset(samples, 24000, 0.4), 0.25);
    samples[0] = 9 * scale;
    assert.equal(liveStartOffset(samples, 24000, 0.4), 0);
  }
});

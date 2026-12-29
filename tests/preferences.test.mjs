import assert from 'node:assert/strict';
import test from 'node:test';
import {preferences, loadPreferences, savePreferences} from '../screen_reader/static/preferences.mjs';

test('preferences keep only valid reader settings and exclude document content', () => {
  const settings = {voice: 'iris', font: 'serif', size: 32, spacing: 2.1, speed: 1.25};
  assert.deepEqual(preferences({...settings, text: 'private', audio: 'blob:'}), settings);
  const defaults = {voice: '', font: 'mono', size: 26, spacing: 1.75, speed: 1};
  assert.deepEqual(preferences(null), defaults);
  assert.deepEqual(preferences({voice: {}, font: 'url(x)', size: 1000, spacing: -1, speed: '2'}), defaults);
  assert.deepEqual(preferences({size: 17, speed: 1.23, spacing: 1.8}), defaults);
});

test('invalid or unavailable storage leaves preferences usable', t => {
  const original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  t.after(() => {
    if (original) Object.defineProperty(globalThis, 'localStorage', original);
    else delete globalThis.localStorage;
  });
  const store = new Map();
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value)},
  });
  savePreferences({voice: 'otis', font: 'serif', text: 'private'});
  assert.deepEqual(loadPreferences(), preferences({voice: 'otis', font: 'serif'}));
  assert.ok(![...store.values()][0].includes('private'));
  store.set([...store.keys()][0], '{');
  assert.deepEqual(loadPreferences(), preferences());
  Object.defineProperty(globalThis, 'localStorage', {get() { throw new Error('blocked'); }});
  assert.deepEqual(loadPreferences(), preferences());
  assert.doesNotThrow(() => savePreferences({size: 30}));
});

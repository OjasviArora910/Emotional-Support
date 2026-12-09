import assert from 'node:assert/strict';
import test from 'node:test';

import { createSpeechSession } from './speechRecognition.ts';

function result(transcript, isFinal = false) {
  return Object.assign([{ transcript }], { isFinal });
}

class FakeRecognizer {
  lang = '';
  continuous = false;
  interimResults = false;
  onend = null;
  onerror = null;
  onresult = null;
  starts = 0;
  stops = 0;
  aborts = 0;

  start() { this.starts += 1; }
  stop() { this.stops += 1; }
  abort() { this.aborts += 1; }
  end() { this.onend?.(); }
  error(error) { this.onerror?.({ error }); }
  results(...results) { this.onresult?.({ results }); }
}

function setup(language = 'en-IN', originalDraft = '') {
  const runs = [];
  const errors = [];
  const listeningChanges = [];
  let draft = originalDraft;
  const session = createSpeechSession({
    createRecognition: () => {
      const recognizer = new FakeRecognizer();
      runs.push(recognizer);
      return recognizer;
    },
    language,
    originalDraft,
    onDraft: (value) => { draft = value; },
    onListeningChange: (value) => listeningChanges.push(value),
    onError: (message) => errors.push(message),
  });
  session.start();
  return {
    runs, errors, session, listeningChanges,
    get draft() { return draft; },
    clearDraft() { draft = ''; },
  };
}

test('a pause resumes continuous listening and keeps both finalized sentences once', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup('hi-IN', 'Typed intro:');
  const first = voice.runs[0];
  assert.equal(first.continuous, true);
  assert.equal(first.interimResults, true);
  assert.equal(first.lang, 'hi-IN');
  first.results(result('First sentence.', true), result('unfinished'));
  first.end();
  assert.equal(voice.draft, 'Typed intro: First sentence.');
  assert.equal(voice.session.listening, true);
  t.mock.timers.tick(200);
  const second = voice.runs[1];
  assert.equal(second.lang, 'hi-IN');
  assert.equal(second.continuous, true);
  second.results(result('Second sentence.', true));
  assert.equal(voice.draft, 'Typed intro: First sentence. Second sentence.');
  voice.session.stop();
  second.end();
  t.mock.timers.tick(3000);
  assert.equal(voice.draft, 'Typed intro: First sentence. Second sentence.');
  assert.deepEqual(voice.listeningChanges, [true, false]);
  assert.equal(voice.runs.length, 2);
});

test('no speech restarts once even if the retired recognizer also ends', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  const first = voice.runs[0];
  const lateEnd = first.onend;
  t.mock.timers.tick(3000);
  first.error('no-speech');
  lateEnd();
  t.mock.timers.tick(200);
  assert.equal(first.aborts, 1);
  assert.equal(voice.runs.length, 2);
  assert.equal(voice.runs[1].lang, 'en-IN');
  assert.deepEqual(voice.errors, []);
});

test('interim revisions replace earlier text and final results do not duplicate', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  const recognizer = voice.runs[0];
  recognizer.results(result('First.', true), result('second par'));
  assert.equal(voice.draft, 'First. second par');
  recognizer.results(result('First.', true), result('second part'));
  assert.equal(voice.draft, 'First. second part');
  recognizer.results(result('First.', true), result('Second part.', true));
  assert.equal(voice.draft, 'First. Second part.');
  recognizer.results(result('First.', true), result('Second part.', true));
  assert.equal(voice.draft, 'First. Second part.');
});

test('Stop accepts the final event and prevents an automatic restart', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  const recognizer = voice.runs[0];
  recognizer.results(result('Finishing my'));
  voice.session.stop();
  assert.equal(recognizer.stops, 1);
  assert.equal(voice.session.listening, false);
  recognizer.results(result('Finishing my sentence.', true));
  recognizer.end();
  t.mock.timers.tick(3000);
  assert.equal(voice.draft, 'Finishing my sentence.');
  assert.equal(voice.runs.length, 1);
  assert.equal(recognizer.aborts, 0);
});

test('Send can clear the draft before late result, error and end callbacks', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  const recognizer = voice.runs[0];
  recognizer.results(result('Send this', true));
  const lateResult = recognizer.onresult;
  const lateError = recognizer.onerror;
  const lateEnd = recognizer.onend;
  const submitted = voice.draft;
  voice.session.cancel();
  voice.clearDraft();

  lateResult({ results: [result('Late words', true)] });
  lateError({ error: 'aborted' });
  lateEnd();
  t.mock.timers.tick(3000);
  assert.equal(submitted, 'Send this');
  assert.equal(voice.draft, '');
  assert.deepEqual(voice.errors, []);
  assert.equal(voice.runs.length, 1);
  assert.equal(recognizer.aborts, 1);
});

test('Stop and navigation each cancel a pending restart', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  for (const action of ['stop', 'cancel']) {
    const voice = setup();
    voice.runs[0].end();
    voice.session[action]();
    t.mock.timers.tick(3000);
    assert.equal(voice.runs.length, 1);
    assert.equal(voice.session.listening, false);
  }
});

test('permission denial and recognition failure stop with an actionable error', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  const recognizer = voice.runs[0];
  const lateEnd = recognizer.onend;
  recognizer.error('not-allowed');
  lateEnd();
  t.mock.timers.tick(3000);
  assert.match(voice.errors[0], /permission was denied/i);
  assert.equal(voice.errors.length, 1);
  assert.equal(voice.session.listening, false);
  assert.equal(voice.runs.length, 1);

  const errors = [];
  const failed = createSpeechSession({
    createRecognition: () => { throw new DOMException('Permission denied', 'NotAllowedError'); },
    language: 'en-IN',
    originalDraft: '',
    onDraft() {},
    onListeningChange() {},
    onError: (message) => errors.push(message),
  });
  failed.start();
  assert.equal(failed.listening, false);
  assert.match(errors[0], /permission was denied/i);
});

test('repeated immediate end events stop with an error', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] });
  const voice = setup();
  for (let index = 0; index < 3; index += 1) {
    voice.runs[index].end();
    t.mock.timers.tick(200);
  }
  assert.equal(voice.session.listening, false);
  assert.equal(voice.runs.length, 3);
  assert.match(voice.errors[0], /stopped unexpectedly/i);
});

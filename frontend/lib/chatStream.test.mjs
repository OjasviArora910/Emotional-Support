import assert from 'node:assert/strict';
import test from 'node:test';

import { readChatStream } from './chatStream.ts';

const reply = (...chunks) => new Response(new ReadableStream({
  start(controller) {
    for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk));
    controller.close();
  },
}));

test('shows deltas, even when split mid-line, and returns the final body', async () => {
  const seen = [];
  const body = await readChatStream(reply(
    '{"type":"delta","text":"One. "}\n{"type":"del',
    'ta","text":"Two."}\n{"type":"final","body":{"reply":"Final."}}\n',
  ), (text) => seen.push(text));
  assert.deepEqual(seen, ['One. ', 'One. Two.']);
  assert.deepEqual(body, { reply: 'Final.' });
});

test('rejects on an error event or a cut-off stream', async () => {
  await assert.rejects(readChatStream(reply('{"type":"error","detail":"Nope."}\n'), () => {}), /Nope\./);
  await assert.rejects(readChatStream(reply('{"type":"delta","text":"Half"}\n'), () => {}), /could not finish/);
});

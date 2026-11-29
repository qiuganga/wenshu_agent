import test from 'node:test';
import assert from 'node:assert/strict';
import { effectScope, nextTick, watch } from 'vue';
import { readQueryStream } from '../src/lib/query.js';
import { useQuery } from '../src/composables/useQuery.js';

function response(text, chunkSize = 1) {
  const bytes = new TextEncoder().encode(text);
  return new Response(new ReadableStream({
    start(controller) {
      for (let i = 0; i < bytes.length; i += chunkSize) controller.enqueue(bytes.slice(i, i + chunkSize));
      controller.close();
    },
  }), { headers: { 'Content-Type': 'text/event-stream' } });
}
const event = (data) => 'data: ' + JSON.stringify(data) + '\n\n';

test('SSE handles split Chinese UTF-8, CRLF, comments, and multiline data', async () => {
  const received = [];
  await readQueryStream(response(': heartbeat\r\n\r\nevent: stage\r\ndata: {"message":\r\ndata: "正在查询"}\r\n\r\n'), e => received.push(e));
  assert.deepEqual(received, [{ event: 'stage', message: '正在查询' }]);
});
test('HTTP, non-SSE and malformed responses fail explicitly', async () => {
  await assert.rejects(readQueryStream(new Response('', { status: 503 }), () => {}), /503/);
  await assert.rejects(readQueryStream(new Response('{}'), () => {}), /非流式/);
  await assert.rejects(readQueryStream(response('data: invalid\n\n'), () => {}), /无效/);
});

async function withQuery(mockFetch, run) {
  const original = globalThis.fetch;
  globalThis.fetch = mockFetch;
  const scope = effectScope();
  try { await run(scope.run(() => useQuery())); }
  finally { scope.stop(); globalThis.fetch = original; }
}
test('streamed state is reactive and all completed stages are marked successful', async () => {
  await withQuery(async () => response(
    event({ event: 'stage', message: '召回' }) +
    event({ event: 'stage', message: '查询' }) +
    event({ event: 'result', data: { final_answer: '完成', result_summary: { row_count: 0, columns: [], sample: [] } } }) +
    event({ event: 'done' })
  ), async q => {
    let changes = 0;
    watch(q.messages, () => changes++, { deep: true, flush: 'sync' });
    await q.send('问题');
    await nextTick();
    assert.ok(changes > 4);
    assert.equal(q.messages.value[1].status, 'done');
    assert.ok(q.messages.value[1].steps.every(s => s.status === 'success'));
    assert.equal(q.messages.value[2].content, '完成');
    assert.equal(q.loading.value, false);
  });
});
test('premature EOF reports failure and backend error survives done', async () => {
  await withQuery(async () => response(event({ event: 'stage', message: '查询' })), async q => {
    await q.send('问题');
    assert.equal(q.messages.value[1].status, 'error');
    assert.match(q.messages.value[2].content, /提前结束/);
  });
  await withQuery(async () => response(event({ event: 'error', message: '拒绝查询' }) + event({ event: 'done' })), async q => {
    await q.send('问题');
    assert.equal(q.messages.value[1].status, 'error');
    assert.equal(q.messages.value.filter(m => m.type === 'error').length, 1);
  });
});
test('stop aborts request and prevents a second concurrent submission', async () => {
  let calls = 0;
  await withQuery((_url, { signal }) => new Promise((_resolve, reject) => {
    calls++;
    signal.addEventListener('abort', () => reject(new DOMException('Stopped', 'AbortError')), { once: true });
  }), async q => {
    const pending = q.send('问题');
    await q.send('第二个问题');
    q.stop();
    await pending;
    assert.equal(calls, 1);
    assert.equal(q.messages.value[1].status, 'cancelled');
    assert.equal(q.loading.value, false);
  });
});

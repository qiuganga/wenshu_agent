import { createParser } from 'eventsource-parser';

export async function readQueryStream(response, onEvent) {
  if (!response.ok) {
    throw new Error(`请求失败（HTTP ${response.status}），请检查后端状态后重试`);
  }
  if (!response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('服务端返回了非流式响应');
  }
  if (!response.body) throw new Error('服务端未返回流式响应');
  const parser = createParser({
    onEvent(event) {
      if (event.data === '[DONE]') return;
      let data;
      try {
        data = JSON.parse(event.data);
      } catch {
        throw new Error('服务端返回了无效的流式数据');
      }
      if (!data || typeof data !== 'object' || Array.isArray(data)) {
        throw new Error('服务端返回了无效的事件');
      }
      onEvent({ ...data, event: data.event || event.event });
    },
    maxBufferSize: 1024 * 1024,
  });
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let completed = false;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    parser.feed(decoder.decode());
    completed = true;
  } finally {
    if (!completed) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

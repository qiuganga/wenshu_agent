import { onScopeDispose, reactive, ref } from 'vue';
import { readQueryStream } from '../lib/query.js';

export function useQuery() {
  const messages = ref([]);
  const loading = ref(false);
  const lastQuery = ref('');
  let controller;
  let disposed = false;

  function stop() {
    controller?.abort();
  }

  onScopeDispose(() => {
    disposed = true;
    stop();
  });

  async function send(query) {
    const text = query.trim();
    if (!text || loading.value) return;
    if (text.length > 2000) throw new Error('问题不能超过 2000 个字符');
    loading.value = true;
    lastQuery.value = text;
    const requestId = crypto.randomUUID();
    messages.value.push({ id: crypto.randomUUID(), role: 'user', type: 'text', content: text });
    // Mutate the proxy so streamed updates are visible before the request ends.
    const run = reactive({ id: requestId, role: 'assistant', type: 'run', status: 'running', steps: [], sqlInfo: null });
    messages.value.push(run);
    controller = new AbortController();
    const activeController = controller;
    let timedOut = false;
    let terminal = false;
    let answer;
    const timer = setTimeout(() => {
      timedOut = true;
      activeController.abort();
    }, 180000);

    function finishSteps(status) {
      for (const step of run.steps) {
        if (step.status === 'running') step.status = status;
      }
    }
    function fail(message) {
      if (run.status === 'error') return;
      run.status = 'error';
      finishSteps('error');
      messages.value.push({ id: crypto.randomUUID(), role: 'assistant', type: 'error', content: message, query: text, requestId });
    }

    try {
      const response = await fetch('/api/v1/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify({ query: text, request_id: requestId, user_id: 'frontend-user' }),
        signal: activeController.signal,
      });
      await readQueryStream(response, (data) => {
        if (disposed) return;
        if (['started', 'stage'].includes(data.event)) {
          finishSteps('success');
          run.steps.push({ sequence: data.sequence ?? run.steps.length + 1, event: data.event, node: data.node, message: data.message || '', status: 'running' });
        }
        if (data.event === 'sql_generated') run.sqlInfo = data.data || {};
        if (['result', 'final'].includes(data.event)) {
          const payload = data.data || {};
          if (payload.final_answer || payload.result_summary) {
            if (!answer) {
              answer = reactive({ id: crypto.randomUUID(), role: 'assistant', type: 'answer', content: '', summary: null });
              messages.value.push(answer);
            }
            answer.content = payload.final_answer || answer.content;
            answer.summary = payload.result_summary || answer.summary;
          }
        }
        if (data.event === 'error') {
          terminal = true;
          fail(`${data.message || '查询失败'}${data.data?.code ? `（${data.data.code}）` : ''}`);
        }
        if (data.event === 'cancelled') {
          terminal = true;
          if (run.status !== 'error') {
            run.status = 'cancelled';
            finishSteps('cancelled');
          }
        }
        if (data.event === 'done') {
          terminal = true;
          if (data.status === 'error') fail(data.message || '查询失败');
          else if (run.status === 'running') {
            run.status = data.status === 'cancelled' ? 'cancelled' : 'done';
            finishSteps(run.status === 'done' ? 'success' : 'cancelled');
          }
        }
      });
      if (!terminal) throw new Error('连接提前结束，未收到完成事件，请重试');
    } catch (error) {
      if (!disposed) {
        if (activeController.signal.aborted && !timedOut && run.status === 'running') {
          run.status = 'cancelled';
          finishSteps('cancelled');
        } else if (!activeController.signal.aborted || timedOut) {
          fail(timedOut ? '查询超时（180 秒），请重试' : error.message || '请求失败');
        }
      }
    } finally {
      clearTimeout(timer);
      if (controller === activeController) controller = null;
      loading.value = false;
    }
  }

  return { messages, loading, lastQuery, send, stop };
}

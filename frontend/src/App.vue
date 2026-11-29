<template>
  <main class="app-shell">
    <aside class="sidebar">
      <div>
        <p class="eyebrow">Data Agent</p>
        <h1>智能数据问答</h1>
      </div>

      <section class="status-panel">
        <div class="status-row">
          <span class="status-dot" :class="{ ok: backendReady }"></span>
          <span role="status">{{ healthLabel }}</span>
        </div>
        <button class="secondary-button icon-button" type="button" @click="checkReady" title="刷新状态" aria-label="刷新状态"><RotateCw :size="16" /></button>
      </section>

      <section class="examples">
        <p class="section-title">示例问题</p>
        <button
          v-for="item in examples"
          :key="item"
          class="example-button"
          type="button"
          :disabled="loading"
          @click="question = item"
        >
          {{ item }}
        </button>
      </section>
    </aside>

    <section class="chat-panel">
      <header class="chat-header">
        <div>
          <p class="eyebrow">Query Console</p>
          <h2>实时执行链路</h2>
        </div>
        <button class="secondary-button icon-button" type="button" @click="clearMessages" :disabled="loading" title="清空对话" aria-label="清空对话">
          <Trash2 :size="18" />
        </button>
      </header>

      <div ref="messagesEl" class="messages" role="region" aria-label="查询记录" tabindex="0" @scroll.passive="trackScroll">
        <div v-if="messages.length === 0" class="empty-state">
          <h3>输入一个业务问题开始查询</h3>
        </div>

        <article v-for="msg in messages" :key="msg.id" :class="['message', msg.role]">
          <div class="avatar">{{ msg.role === "user" ? "你" : "AI" }}</div>
          <div class="bubble">
            <p v-if="msg.type === 'text'" class="message-text">{{ msg.content }}</p>

            <div v-else-if="msg.type === 'run'" class="run-card">
              <div class="run-title" role="status">
                <span>执行进度</span>
                <span class="run-state" :class="msg.status">{{ statusText(msg.status) }}</span>
              </div>
              <ol class="steps">
                <li v-for="(step, stepIndex) in msg.steps" :key="stepIndex" :class="step.status">
                  <span class="step-index">{{ step.sequence }}</span>
                  <div>
                    <strong>{{ step.node || step.event }}</strong>
                    <p>{{ step.message }}</p>
                  </div>
                </li>
              </ol>
              <div v-if="msg.sqlInfo" class="sql-info">
                SQL 已生成，长度 {{ msg.sqlInfo.sql_length }} 字符。
              </div>
            </div>

            <div v-else-if="msg.type === 'answer'" class="answer-card">
              <h3>查询结果</h3>
              <p>{{ msg.content }}</p>
              <dl v-if="msg.summary" class="summary-grid">
                <div>
                  <dt>行数</dt>
                  <dd>{{ msg.summary.row_count ?? "-" }}</dd>
                </div>
                <div>
                  <dt>字段数</dt>
                  <dd>{{ msg.summary.columns?.length ?? 0 }}</dd>
                </div>
                <div>
                  <dt>是否截断</dt>
                  <dd>{{ msg.summary.truncated ? "是" : "否" }}</dd>
                </div>
              </dl>
              <div v-if="tableRows(msg.summary).length" class="table-wrap">
                <table aria-label="查询结果样本">
                  <caption>结果样本 · {{ tableRows(msg.summary).length }} 行{{ msg.summary.truncated ? '（已截断）' : '' }}</caption>
                  <thead>
                    <tr>
                      <th v-for="col in msg.summary.columns" :key="col">{{ col }}</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(row, index) in tableRows(msg.summary)" :key="index">
                      <td v-for="col in msg.summary.columns" :key="col">{{ row[col] }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </div>

            <div v-else-if="msg.type === 'error'" role="alert">
              <p class="error-text">{{ msg.content }}</p>
              <small>请求 ID：{{ msg.requestId }}</small>
              <button class="secondary-button retry" type="button" :disabled="loading" @click="retry(msg.query)"><RotateCw :size="14" /> 重试</button>
            </div>
          </div>
        </article>
      </div>

      <form class="composer" @submit.prevent="sendQuestion">
        <input
          v-model.trim="question"
          aria-label="业务问题"
          maxlength="2000"
          @keydown.enter.prevent="sendQuestion"
          :disabled="loading"
          placeholder="输入问题，例如：查询各地区销售额"
        />
        <button v-if="loading" type="button" @click="stop" title="停止接收" aria-label="停止接收"><Square :size="18" /></button>
        <button v-else type="submit" :disabled="!question.trim()" title="发送问题" aria-label="发送问题">
          <ArrowUp :size="20" />
        </button>
      </form>
    </section>
  </main>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { ArrowUp, Square, RotateCw, Trash2 } from '@lucide/vue';
import { useQuery } from './composables/useQuery.js';

const examples = ['查询各地区销售额', '查询各地区订单数量', '统计各品类销售额'];
const question = ref('');
const health = ref('checking');
const backendReady = computed(() => health.value === 'ready');
const healthLabel = computed(() => ({ checking: '正在检查后端', ready: '后端依赖正常', offline: '后端暂不可用' })[health.value]);
const { messages, loading, send, stop } = useQuery();
const messagesEl = ref(null);
const follow = ref(true);
let healthController;

function trackScroll() {
  const el = messagesEl.value;
  if (el) follow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
}
watch(messages, async () => {
  if (!follow.value) return;
  await nextTick();
  const el = messagesEl.value;
  if (el) el.scrollTop = el.scrollHeight;
}, { deep: true, flush: 'post' });

function statusText(status) {
  return { error: '失败', done: '完成', cancelled: '已停止', running: '运行中' }[status] || status;
}
function tableRows(summary) {
  return Array.isArray(summary?.sample) ? summary.sample : [];
}
function clearMessages() {
  if (!loading.value) messages.value = [];
}
async function checkReady() {
  healthController?.abort();
  const active = new AbortController();
  healthController = active;
  health.value = 'checking';
  const timer = setTimeout(() => active.abort(), 5000);
  try {
    const response = await fetch('/health/ready', { signal: active.signal, cache: 'no-store' });
    const data = await response.json();
    if (healthController === active) health.value = response.ok && data.status === 'ok' ? 'ready' : 'offline';
  } catch {
    if (healthController === active) health.value = 'offline';
  } finally {
    clearTimeout(timer);
  }
}
function sendQuestion(event) {
  if (event?.isComposing || loading.value || !question.value.trim()) return;
  const text = question.value.trim();
  question.value = '';
  follow.value = true;
  void send(text);
}
function retry(query) {
  follow.value = true;
  void send(query);
}
onMounted(checkReady);
onUnmounted(() => healthController?.abort());
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  background: #f7f8fa;
  color: #202327;
}

.sidebar {
  padding: 32px 24px;
  border-right: 1px solid #dfe6ef;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 24px;
}

.eyebrow {
  margin: 0 0 6px;
  color: #57708f;
  font-size: 12px;
  font-weight: 700;
  text-transform: uppercase;
}

h1,
h2,
h3,
p {
  margin-top: 0;
}

h1 {
  font-size: 30px;
  line-height: 1.15;
  margin-bottom: 12px;
}

h2 {
  font-size: 22px;
  margin-bottom: 0;
}

.description {
  color: #5d6b7c;
  font-size: 14px;
}

.status-panel,
.examples {
  border-top: 1px solid #dfe6ef;
  padding-top: 18px;
}

.status-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  font-size: 14px;
}

.status-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: #f59e0b;
}

.status-dot.ok {
  background: #16a34a;
}

.section-title {
  font-size: 13px;
  color: #5d6b7c;
  margin-bottom: 10px;
}

.example-button,
.secondary-button {
  width: 100%;
  border: 1px solid #cad6e4;
  background: #ffffff;
  color: #1f3552;
  border-radius: 6px;
  padding: 8px 10px;
  text-align: left;
  cursor: pointer;
}

.example-button + .example-button {
  margin-top: 8px;
}

.secondary-button {
  text-align: center;
}

.chat-panel {
  min-width: 0;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  height: 100dvh;
}

.chat-header {
  padding: 22px 28px;
  border-bottom: 1px solid #dfe6ef;
  background: rgba(255, 255, 255, 0.92);
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.chat-header .secondary-button {
  width: auto;
  min-width: 76px;
}

.messages {
  overflow-y: auto;
  padding: 28px;
}

.empty-state {
  padding: 28px 0;
  color: #5d6b7c;
}

.message {
  display: flex;
  gap: 12px;
  margin-bottom: 18px;
}

.message.user {
  flex-direction: row-reverse;
}

.avatar {
  width: 34px;
  height: 34px;
  flex: 0 0 34px;
  border-radius: 8px;
  background: #dbeafe;
  color: #1d4ed8;
  display: grid;
  place-items: center;
  font-size: 13px;
  font-weight: 700;
}

.message.user .avatar {
  background: #e0f2fe;
  color: #0369a1;
}

.bubble {
  min-width: 0;
  max-width: min(860px, 82%);
  background: #ffffff;
  border: 1px solid #dfe6ef;
  border-radius: 8px;
  padding: 14px 16px;
  box-shadow: 0 8px 20px rgba(28, 45, 70, 0.06);
}

.message.user .bubble {
  background: #eff6ff;
}

.message-text {
  margin: 0;
  white-space: pre-wrap;
}

.run-card,
.answer-card {
  min-width: 0;
  overflow-wrap: anywhere;
}

.run-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
  font-weight: 700;
  margin-bottom: 12px;
}

.run-state {
  color: #2563eb;
  font-size: 13px;
}

.run-state.done {
  color: #16a34a;
}

.run-state.error {
  color: #dc2626;
}

.steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.steps li {
  display: grid;
  grid-template-columns: 26px 1fr;
  gap: 10px;
}

.step-index {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  background: #dbeafe;
  color: #1d4ed8;
  display: grid;
  place-items: center;
  font-size: 12px;
  font-weight: 700;
}

.steps strong {
  display: block;
  font-size: 13px;
}

.steps p {
  margin: 2px 0 0;
  color: #64748b;
  font-size: 13px;
}

.steps li.error .step-index {
  background: #fee2e2;
  color: #b91c1c;
}

.sql-info {
  margin-top: 12px;
  color: #475569;
  font-size: 13px;
}

.answer-card h3 {
  margin-bottom: 8px;
}

.answer-card p {
  white-space: pre-wrap;
  color: #26364d;
}

.summary-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin: 14px 0;
}

.summary-grid div {
  border-left: 2px solid #dfe6ef;
  padding: 4px 10px;
}

.summary-grid dt {
  color: #64748b;
  font-size: 12px;
}

.summary-grid dd {
  margin: 2px 0 0;
  font-weight: 700;
}

.table-wrap {
  overflow-x: auto;
  border: 1px solid #dfe6ef;
  border-radius: 6px;
}

table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

th,
td {
  padding: 8px 10px;
  border-bottom: 1px solid #e5edf6;
  white-space: nowrap;
}

th {
  background: #f8fafc;
  text-align: left;
}

.error-text {
  margin: 0;
  color: #b91c1c;
  font-weight: 700;
}

.composer {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 12px;
  padding: 18px 28px 24px;
  background: rgba(246, 248, 251, 0.92);
  border-top: 1px solid #dfe6ef;
}

.composer input {
  min-width: 0;
  height: 44px;
  border: 1px solid #c9d6e5;
  border-radius: 8px;
  padding: 0 14px;
  font-size: 15px;
  background: #ffffff;
  color: #182235;
}

.composer button {
  height: 44px;
  min-width: 92px;
  border: none;
  border-radius: 8px;
  background: #166b54;
  color: #ffffff;
  font-weight: 700;
  cursor: pointer;
}

.composer button:disabled,
.secondary-button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

@media (max-width: 860px) {
  .app-shell {
    grid-template-columns: 1fr;
  }

  .sidebar {
    display: none;
  }

  .chat-panel {
    height: 100dvh;
  }

  .bubble {
    max-width: calc(100% - 46px);
  }
  .messages { padding: 16px; }
  .chat-header { padding: 16px; }
  .composer { padding: 12px 16px max(16px, env(safe-area-inset-bottom)); gap: 8px; }
  .composer button { min-width: 44px; }
  .summary-grid { gap: 4px; }
  .summary-grid div { padding: 4px; }
}

.icon-button { display: inline-grid; place-items: center; width: 36px !important; min-width: 36px !important; height: 36px; padding: 0; }
.composer button { display: grid; place-items: center; }
.retry { display: flex; align-items: center; gap: 6px; width: auto; margin-top: 10px; }
small { overflow-wrap: anywhere; color: #5d6b7c; }
caption { text-align: left; padding: 8px 10px; color: #5d6b7c; }
.step-index { flex-shrink: 0; }
.steps li.success .step-index { background: #dcfce7; color: #166534; }
.run-state.cancelled { color: #6b7280; }
.status-row { flex-wrap: wrap; }
:focus-visible { outline: 2px solid #166b54; outline-offset: 3px; }
button:disabled { cursor: not-allowed; opacity: .55; }
</style>

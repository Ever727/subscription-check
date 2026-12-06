// Exercise the shipped HTML and chat controller with simulated HTTP responses.
// This verifies DOM state and interactions, not browser layout or real APIs.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const root = path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'web/index.html'), 'utf8');
const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8').replace(/^import .*;\n/gm, '');
const identifier = 'a'.repeat(32);
const token = 't'.repeat(43);
const text = '帮我查一下 B 站大会员的取消和退款条件';
const event = { stage: 'searching', message: '正在查找相关订阅条款…', seconds: 2 };
const answer = { direct_answer: { intro: '查询完成', items: [], next_steps: [] }, facts: [], questions: [],
  analysis_process: [event], search: { status: 'no_sources', message: '没有更多可读的页面。' } };
const savedTurn = { number: 1, message: text, model_label: '测试模型', attachments: [], answer };

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}
async function waitFor(check, label = 'expected state') {
  for (let n = 0; n < 300; n++) {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail('Timed out waiting for ' + label);
}
async function boot(t, options = {}) {
  const dom = new JSDOM(html, { url: 'http://127.0.0.1:8765/' + (options.restore ? '?chat=' + identifier : ''), runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const window = dom.window;
  const q = selector => window.document.querySelector(selector);
  const state = { previews: [], starts: 0, previewCancelled: 0, stopCalls: 0, previewOK: true,
    startStatus: 200, progress: { status: 'running', message: event.message, events: [event] },
    gate: deferred(), saved: options.saved || [], id: identifier, revoked: new Set(), blobCount: 0,
    pollFailures: 0, pollCalls: 0, previewGate: null };
  window.matchMedia = () => ({ matches: false, addEventListener() {} });
  window.HTMLElement.prototype.scrollIntoView = function () {};
  window.HTMLElement.prototype.scrollTo = function () {};
  window.confirm = () => true;
  window.URL.createObjectURL = () => 'blob:test-' + ++state.blobCount;
  window.URL.revokeObjectURL = url => state.revoked.add(url);
  const timeout = window.setTimeout.bind(window);
  window.setTimeout = (fn, ms, ...args) => timeout(fn, Math.min(ms, 10), ...args);
  const response = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
  window.fetch = async (url, request = {}) => {
    const body = request.body ? JSON.parse(request.body) : {};
    if (url === '/api/config') return response({ file_types: { '.png': { kind: 'image', mime: 'image/png' }, '.txt': { kind: 'text', mime: 'text/plain' } },
      max_files: 8, max_file_bytes: 8000000, max_total_bytes: 20000000, max_message_chars: 24000 });
    if (url === '/examples.json') return response([]);
    if (url === '/api/conversations') return response({ conversations: state.saved.length ? [{ id: state.id, title: text }] : [] });
    if (url.startsWith('/api/conversations/')) return response({ turns: state.saved, revision: state.saved.length, saved: Boolean(state.saved.length) });
    if (url === '/api/preview') { state.previews.push(body); state.id = body.conversation_id; return response({ preview_id: 'preview-' + state.previews.length }); }
    if (url === '/api/preview/cancel') { state.previewCancelled++; return response({}); }
    if (url === '/api/chat/start') {
      state.starts++;
      return response(state.startStatus === 200 ? { job_id: token } : { error: '提交失败，请重试。' }, state.startStatus);
    }
    if (url === '/api/jobs/cancel') {
      state.stopCalls++;
      state.progress = { status: 'cancelled', message: '已停止，本轮结果未写入历史。', events: [event] };
      state.gate.resolve();
      return response(state.progress);
    }
    if (url.startsWith('/api/jobs/')) {
      state.pollCalls++;
      if (state.pollFailures-- > 0) throw new Error('test disconnection');
      await state.gate.promise;
      return response(state.progress);
    }
    assert.fail('Unexpected request ' + url);
  };
  window.testingAdapters = {
    setupModels: () => ({ selected: () => ({ id: 'fake', label: '测试模型', ready: true, images: true, pdf: true }), disable() {}, update() { state.configLoaded = true; }, open() {} }),
    editImage: async file => file,
    previewDialog: async () => state.previewGate ? state.previewGate.promise : state.previewOK,
  };
  if (options.restore) {
    window.sessionStorage.setItem('subscription-active-jobs', JSON.stringify([[identifier, token, 1]]));
    state.progress = { status: 'complete', message: '完成', events: [event], result: {} };
    state.gate.resolve();
  }
  window.eval('const { setupModels, editImage, previewDialog } = window.testingAdapters;\n' + source);
  await waitFor(() => state.configLoaded, 'configuration');
  const submit = (value = text) => {
    q('#message').value = value;
    q('#message').dispatchEvent(new window.Event('input'));
    q('#composer').requestSubmit();
  };
  const finish = async () => {
    const preview = state.previews.at(-1);
    state.saved = [{ ...savedTurn, message: preview?.message || text,
      attachments: (preview?.attachments || []).map(file => ({ name: file.name, kind: 'image', suffix: '.png', url: '/api/conversations/' + state.id + '/1/1' })) }];
    state.progress = { status: 'complete', message: '完成', events: [event], result: {} };
    state.gate.resolve();
    await waitFor(() => q('.answer-brief'), 'saved answer');
  };
  return { window, q, state, submit, finish };
}

test('accepted send clears the composer before completion; progress is expandable in the message', async t => {
  const h = await boot(t);
  h.submit();
  await waitFor(() => h.q('#message').value === '', 'cleared composer');
  assert.equal(h.state.starts, 1);
  assert.equal(h.q('.user-text').textContent, text);
  assert.equal(h.q('.composer-wrap .analysis-process'), null);
  assert.equal(h.q('#form-error').hidden, true);
  const details = h.q('.assistant .analysis-process');
  assert.equal(details.open, false);
  details.open = true;
  h.state.gate.resolve();
  await waitFor(() => details.textContent.includes(event.message), 'live steps');
  assert.equal(details.open, true);
  await h.finish();
  assert.equal(h.q('#message').value, '');
  assert.equal(h.window.document.querySelectorAll('.message.user').length, 1);
  assert.equal(h.q('.analysis-process').open, false);
  assert.match(h.q('.analysis-process').textContent, /正在查找相关订阅条款/);
});

test('cancelling preview retains the draft and never starts an analysis', async t => {
  const h = await boot(t);
  h.state.previewOK = false;
  h.submit();
  await waitFor(() => h.state.previewCancelled === 1 && !h.q('#message').readOnly);
  assert.equal(h.state.starts, 0);
  assert.equal(h.q('#message').value, text);
  assert.equal(h.q('#thread').children.length, 0);
});

test('rejected submission retains the draft', async t => {
  const h = await boot(t);
  h.state.startStatus = 503;
  h.submit();
  await waitFor(() => !h.q('#form-error').hidden);
  assert.equal(h.q('#message').value, text);
  assert.equal(h.q('#thread').children.length, 0);
});

test('sent image remains available after its composer thumbnail is cleared', async t => {
  const h = await boot(t);
  const file = new h.window.File(['png test data'], 'terms.png', { type: 'image/png' });
  const drop = new h.window.Event('drop', { bubbles: true, cancelable: true });
  Object.defineProperty(drop, 'dataTransfer', { value: { files: [file] } });
  h.q('#composer').dispatchEvent(drop);
  await waitFor(() => h.q('#draft-files img'));
  const original = h.q('#draft-files img').src;
  h.submit();
  await waitFor(() => h.q('#message').value === '' && h.q('.sent-files img'));
  const sent = h.q('.sent-files img').src;
  assert.equal(h.q('#draft-files').hidden, true);
  assert.notEqual(sent, original);
  assert.equal(h.state.revoked.has(original), true);
  assert.equal(h.state.revoked.has(sent), false);
  await h.finish();
  assert.equal(h.state.revoked.has(sent), true);
  assert.match(h.q('.sent-files img').src, /\/api\/conversations\//);
});

test('analysis failure stays in the message; retry requires another preview', async t => {
  const h = await boot(t);
  h.submit();
  await waitFor(() => h.q('#message').value === '');
  h.state.progress = { status: 'error', message: '模型请求失败。', events: [event], error_status: 502 };
  h.state.gate.resolve();
  await waitFor(() => !h.q('.process-actions .secondary').hidden);
  assert.match(h.q('.assistant .error').textContent, /模型请求失败/);
  assert.equal(h.q('#form-error').hidden, true);
  assert.equal(h.q('#message').value, '');
  h.state.previewGate = deferred();
  h.q('.process-actions .secondary').click();
  await waitFor(() => h.state.previews.length === 2);
  assert.equal(h.state.starts, 1);
  assert.equal(h.q('#message').value, text);
  h.state.previewGate.resolve(false);
  await waitFor(() => h.state.previewCancelled === 1);
});

test('stop is attached to the pending message and does not write a result', async t => {
  const h = await boot(t);
  h.submit();
  await waitFor(() => h.q('.process-actions .quiet'));
  h.q('.process-actions .quiet').click();
  await waitFor(() => h.q('.analysis-process summary').textContent.includes('已停止'));
  assert.equal(h.state.stopCalls, 1);
  assert.equal(h.state.saved.length, 0);
  assert.equal(h.q('#message').value, '');
  assert.equal(h.q('.user-text').textContent, text);
});

test('switching conversations preserves an in-flight message without duplicates', async t => {
  const h = await boot(t);
  h.submit();
  await waitFor(() => h.q('#message').value === '');
  const id = h.state.id;
  h.q('#new-chat').click();
  assert.equal(h.q('#thread').children.length, 0);
  h.window.history.pushState(null, '', '/?chat=' + id);
  h.window.dispatchEvent(new h.window.PopStateEvent('popstate'));
  await waitFor(() => h.q('.user-text'));
  assert.equal(h.q('.user-text').textContent, text);
  assert.equal(h.window.document.querySelectorAll('.message.user').length, 1);
  await h.finish();
  assert.equal(h.window.document.querySelectorAll('.message.user').length, 1);
});

test('refresh restores saved progress without duplicating the completed turn', async t => {
  const h = await boot(t, { restore: true, saved: [savedTurn] });
  await waitFor(() => h.q('.answer-brief') && h.window.sessionStorage.getItem('subscription-active-jobs') === '[]');
  assert.equal(h.state.starts, 0);
  assert.equal(h.window.document.querySelectorAll('.message.user').length, 1);
  assert.equal(h.window.document.querySelectorAll('.message.assistant').length, 1);
  assert.equal(h.q('.analysis-process').open, false);
});

test('reconnecting interrupted progress does not resend a paid request', async t => {
  const h = await boot(t);
  h.state.pollFailures = 3;
  h.submit();
  await waitFor(() => h.q('.analysis-process summary')?.textContent.includes('连接中断'));
  const reconnect = [...h.window.document.querySelectorAll('.process-actions button')].find(button => button.textContent === '重新连接进度');
  assert.equal(reconnect.hidden, false);
  reconnect.click();
  await h.finish();
  assert.equal(h.state.starts, 1);
  assert.equal(h.state.previews.length, 1);
});

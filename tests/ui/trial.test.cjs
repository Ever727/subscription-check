// Real login, composer, model picker and consent dialog, with simulated HTTP.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const read = name => fs.readFileSync(path.resolve(__dirname, '../../web', name), 'utf8');
const jobKey = 'subscription-active-jobs';
const modelKey = 'subscription-check.selected-model';
const notice = '会话仅保留在试用服务器内存，使用同一邀请码可查看。';
const config = {
  trial: true, storage_notice: notice, remaining_turns: 1,
  default_model_id: 'host', models: [{ id: 'host', label: '试用模型', ready: true }],
  file_types: { '.txt': { kind: 'text', mime: 'text/plain' }, '.md': { kind: 'text', mime: 'text/markdown' } },
  max_files: 1, max_file_bytes: 16384, max_total_bytes: 16384, max_message_chars: 8000,
};

async function waitFor(check) {
  for (let n = 0; n < 200; n++) {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail('Timed out waiting for ' + check);
}

function page(t, login = false) {
  const { window } = new JSDOM(read(login ? 'trial.html' : 'index.html'),
    { url: 'https://trial.example/', runScripts: 'outside-only' });
  t.after(() => window.close());
  const q = selector => window.document.querySelector(selector);
  const calls = [];
  const state = { loginStatus: 401, logoutStatus: 200, previewStatus: 200, settings: { ...config }, conversations: [] };
  window.navigationStub = { search: '', replace(url) { state.destination = url; } };
  window.matchMedia = () => ({ matches: false, addEventListener() {} });
  window.HTMLElement.prototype.scrollTo = window.HTMLElement.prototype.scrollIntoView = function () {};
  window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  window.HTMLDialogElement.prototype.close = function () {
    this.open = false;
    this.dispatchEvent(new window.Event('close'));
  };
  window.URL.createObjectURL = () => 'blob:mock';
  window.URL.revokeObjectURL = () => {};
  window.localStorage.setItem(modelKey, 'personal');
  window.sessionStorage.setItem('other', 'unchanged');
  window.fetch = async (url, request = {}) => {
    const body = request.body ? JSON.parse(request.body) : undefined;
    calls.push({ url, method: request.method || 'GET', body });
    const reply = (data, status = 200) => ({ status, ok: status < 400, json: async () => data });
    if (url === '/api/login') return reply({ error: '<b>邀请码无效</b>' }, state.loginStatus);
    if (url === '/api/logout') return reply({ error: '暂时无法退出' }, state.logoutStatus);
    if (url === '/api/config') return reply({ ...state.settings });
    if (url === '/examples.json') return reply(JSON.parse(read('examples.json')));
    if (url === '/api/conversations') return reply({ conversations: state.conversations });
    if (url === '/api/conversations/delete') {
      state.conversations = [];
      return reply({});
    }
    if (url.startsWith('/api/conversations/')) return reply({ saved: true, turns: [], revision: 1 });
    if (url === '/api/preview') return reply({
      preview_id: 'preview', recipient: '演示服务', model: '试用模型',
      storage_notice: notice, web_mode: 'disabled', content: [{ type: 'input_text', text: body.message }],
    }, state.previewStatus);
    if (url === '/api/preview/cancel') return reply({});
    if (url === '/api/chat/start') return reply({ job_id: 'x'.repeat(43), remaining_turns: 0 });
    if (url.startsWith('/api/jobs/')) return reply({ status: 'cancelled', message: '已停止。' });
    assert.fail('Unexpected route ' + url);
  };
  // Keep the module-local helpers isolated, replacing only imports and navigation.
  const moduleSource = (name, exports) =>
    'const {' + exports + '} = (() => {\n' + read(name).replace(/^export /gm, '') + '\nreturn {' + exports + '};})();\n';
  const scripts = login ? read('trial.js')
    : moduleSource('models.js', 'setupModels') + moduleSource('privacy.js', 'editImage, previewDialog')
    + read('app.js').replace(/^import .*;\r?\n/gm, '');
  const start = () => window.eval('((location) => {\n' + scripts + '\n})(window.navigationStub);');
  return { window, q, state, calls, start };
}

test('login validates, masks and posts the invitation once, rendering server errors as plain text', async t => {
  const { window, q, state, calls, start } = page(t, true);
  start();
  const code = q('#invite-code');
  const submit = () => q('#invite-form').requestSubmit();
  window.sessionStorage.setItem(jobKey, 'expired');
  code.value = '   ';
  submit();
  assert.equal(calls.length, 0);
  assert.equal(q('#invite-error').hidden, false);
  code.value = '  demo  ';
  q('#show-code').click();
  assert.equal(code.type, 'text');
  submit();
  submit();
  assert.equal(code.type, 'password');
  await waitFor(() => !q('#invite-submit').disabled);
  assert.deepEqual(calls, [{ url: '/api/login', method: 'POST', body: { code: 'demo' } }]);
  assert.equal(q('#invite-error').textContent, '<b>邀请码无效</b>');
  assert.equal(q('#invite-error b'), null);
  assert.equal(state.destination, undefined);
  state.loginStatus = 200;
  submit();
  await waitFor(() => state.destination === '/');
  assert.equal(window.sessionStorage.getItem(jobKey), null);
  assert.equal(window.sessionStorage.getItem('other'), 'unchanged');
  assert.equal(window.localStorage.length, 1);
  assert.equal(code.value, '');
});

test('trial fixes the model, filters dropped files and counts only accepted sends', async t => {
  const { window, q, state, calls, start } = page(t);
  start();
  await waitFor(() => !q('#trial-quota').hidden);
  assert.match(q('#trial-quota').textContent, /剩余 1 轮/);
  assert.equal(q('#storage-notice').textContent, notice);
  assert.match(q('#welcome-description').textContent, /不联网/);
  assert.equal(q('#open-model-settings').hidden, true);
  q('#open-model-settings').click();
  assert.equal(q('#model-settings').open, false);
  assert.equal(q('#chat-model').hidden, true);
  assert.equal(q('#chat-model').disabled, true);
  assert.equal(q('#chat-model option[value=manage]'), null);
  assert.equal(window.localStorage.getItem(modelKey), 'personal');
  assert.equal(q('#files').accept, '.txt,.md');
  assert.equal(q('#files').multiple, false);
  assert.equal(q('#message').maxLength, 8000);
  const drop = (name, size = 12) => {
    const e = new window.Event('drop', { bubbles: true, cancelable: true });
    const file = new window.File(['a'.repeat(size)], name);
    Object.defineProperty(e, 'dataTransfer', { value: { files: [file] } });
    q('#composer').dispatchEvent(e);
  };
  drop('screenshot.png');
  assert.match(q('#form-error').textContent, /仅支持 TXT/);
  drop('terms.txt', 16385);
  assert.match(q('#form-error').textContent, /16 KiB/);
  assert.equal(q('#draft-files').hidden, true);
  drop('terms.MD');
  drop('second.txt');
  assert.match(q('#form-error').textContent, /最多可加 1/);
  assert.equal(q('#draft-files').children.length, 1);
  q('.example').click();
  q('#composer').requestSubmit();
  await waitFor(() => q('.privacy-dialog'));
  assert.equal(calls.at(-1).body.model_id, 'host');
  assert.equal(calls.at(-1).body.attachments[0].name, 'attachment-1.md');
  assert.ok(q('.privacy-dialog').textContent.includes(notice));
  assert.match(q('.privacy-dialog').textContent, /不联网/);
  assert.equal(q('.privacy-dialog .primary').disabled, true);
  q('.privacy-dialog .secondary').click();
  await waitFor(() => !q('#message').readOnly);
  assert.equal(calls.at(-1).url, '/api/preview/cancel');
  assert.match(q('#trial-quota').textContent, /剩余 1 轮/);
  q('#composer').requestSubmit();
  await waitFor(() => q('.privacy-dialog'));
  q('.review-consent input').click();
  q('.privacy-dialog .primary').click();
  await waitFor(() => q('#trial-quota').textContent.includes('用完') && q('.assistant .error')?.textContent);
  assert.equal(q('#send').disabled, true);
  assert.equal(q('#attach').disabled, true);
  assert.equal(q('.process-actions .secondary').hidden, true);
  q('#message').value = '试试再发一次';
  q('#composer').requestSubmit();
  assert.equal(calls.filter(call => call.url === '/api/preview').length, 2);
  const starts = calls.filter(call => call.url === '/api/chat/start');
  assert.equal(starts.length, 1);
  assert.deepEqual(starts[0].body, { preview_id: 'preview', consent: true, model_id: 'host' });
  assert.equal(state.destination, undefined);
});

test('logout fails visibly and clears only trial progress after a successful retry', async t => {
  const { window, q, state, calls, start } = page(t);
  start();
  await waitFor(() => !q('#trial-logout').hidden);
  window.sessionStorage.setItem(jobKey, 'pending');
  q('#message').value = '演示草稿';
  state.logoutStatus = 503;
  q('#trial-logout').click();
  await waitFor(() => !q('#trial-logout-error').hidden);
  assert.equal(state.destination, undefined);
  assert.equal(window.sessionStorage.getItem(jobKey), 'pending');
  assert.equal(q('#message').value, '演示草稿');
  state.logoutStatus = 200;
  q('#trial-logout').click();
  await waitFor(() => state.destination === '/');
  assert.deepEqual(calls.at(-1), { url: '/api/logout', method: 'POST', body: {} });
  assert.equal(window.sessionStorage.getItem(jobKey), null);
  assert.equal(window.sessionStorage.getItem('other'), 'unchanged');
  assert.equal(q('#message').value, '');
});

test('expired trial redirects to login without resubmitting the draft', async t => {
  const { window, q, state, calls, start } = page(t);
  state.previewStatus = 401;
  start();
  await waitFor(() => !q('#trial-logout').hidden);
  window.sessionStorage.setItem(jobKey, 'pending');
  q('.example').click();
  q('#composer').requestSubmit();
  await waitFor(() => state.destination === '/');
  assert.equal(window.sessionStorage.getItem(jobKey), null);
  assert.equal(calls.filter(call => call.url === '/api/preview').length, 1);
  assert.equal(calls.some(call => call.url === '/api/chat/start'), false);
});

test('quota consumed elsewhere refreshes on focus without blocking access to history or deletion', async t => {
  const { window, q, state, calls, start } = page(t);
  const id = 'a'.repeat(32);
  state.conversations = [{ id, title: '演示记录' }];
  start();
  await waitFor(() => !q('#trial-logout').hidden && q('.history-link'));
  state.settings.remaining_turns = 0;
  window.dispatchEvent(new window.Event('focus'));
  await waitFor(() => q('#trial-quota').textContent.includes('用完'));
  assert.equal(q('#examples').hidden, true);
  assert.equal(q('#attach').disabled, true);
  q('.history-link').click();
  await waitFor(() => !q('#delete-chat').hidden);
  assert.equal(q('#delete-chat').textContent, '删除会话');
  window.confirm = () => true;
  q('#delete-chat').click();
  await waitFor(() => !q('.history-link'));
  assert.deepEqual(calls.find(call => call.url === '/api/conversations/delete').body, { conversation_id: id, revision: 1 });
  assert.equal(window.document.body.textContent.includes('这台电脑'), false);
  assert.equal(q('#send').disabled, true);
});

test('a quota rejection refreshes the remaining count without retrying the question', async t => {
  const { q, state, calls, start } = page(t);
  state.previewStatus = 429;
  start();
  await waitFor(() => !q('#trial-logout').hidden);
  state.settings.remaining_turns = 0;
  q('.example').click();
  q('#composer').requestSubmit();
  await waitFor(() => q('#trial-quota').textContent.includes('用完'));
  assert.equal(calls.filter(call => call.url === '/api/preview').length, 1);
  assert.equal(q('#send').disabled, true);
  assert.equal(q('#message').readOnly, true);
});

test('ordinary mode keeps model management and local history notices', async t => {
  const { q, state, start } = page(t);
  state.settings = { ...config, trial: false, max_files: 8, models: [{ id: 'personal', label: '我的模型', ready: true }] };
  start();
  await waitFor(() => !q('#open-model-settings').hidden);
  assert.equal(q('#trial-quota').hidden, true);
  assert.equal(q('#trial-logout').hidden, true);
  assert.equal(q('#chat-model').hidden, false);
  assert.equal(q('#chat-model').value, 'personal');
  assert.equal(q('#files').multiple, true);
  assert.match(q('#storage-notice').textContent, /这台电脑/);
  q('#open-model-settings').click();
  assert.equal(q('#model-settings').open, true);
});

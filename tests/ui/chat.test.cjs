// Exercise the shipped HTML and chat controller with simulated HTTP responses.
// This verifies DOM state and interactions, not browser layout or real APIs.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const root = path.resolve(__dirname, '../..');
const html = fs.readFileSync(path.join(root, 'web/index.html'), 'utf8');
const source = fs.readFileSync(path.join(root, 'web/app.js'), 'utf8').replace(/^import .*;\r?\n/gm, '');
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
    pollFailures: 0, pollCalls: 0, previewGate: null, confirmations: [] };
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
    if (url === '/api/confirm') {
      state.confirmations.push(body);
      state.saved = state.saved.map(turn => turn.number === body.turn ? { ...turn,
        answer: options.reviewAnswer?.(turn.answer, body) ?? { ...turn.answer, reviews: [] } } : turn);
      return response({ revision: 2 });
    }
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

function formatFixture() {
  const evidence = { id: 'policy-evidence', source: '示例视频会员协议', source_id: 'W1', turn: 1,
    url: 'https://example.org/terms', quote: '取消自动续费后，本期权益保留至到期日。',
    scope_quote: '适用于已支付本期费用的用户。', conditional: true, requires_review: true };
  const value = { text: evidence.quote, sources: [evidence] };
  const specific = { field: 'entitlement_terms', label: '取消后的权益规则', status: 'review', values: [value] };
  const generic = { ...specific, field: 'policy_terms', label: '与你的问题相关的条款' };
  return { evidence, specific, data: {
    direct_answer: { intro: '根据当前材料，相关条款如下：', items: [generic, specific], next_steps: ['请确认购买渠道。'] },
    facts: [], questions: [], presentation: { focus: 'refund', lead: 'terms' },
    task: { title: '订阅条件核对', scope: { service: '示例视频' }, items: [generic, specific] },
    reviews: [{ evidence_id: evidence.id, field: specific.field, label: specific.label, value: evidence.quote, evidence }],
    analysis_process: [event], search: { status: 'complete', results: [
      { text: '搜索摘要不是经过核对的回答', citations: [{ title: evidence.source, url: evidence.url }] },
      { text: '同一页面的另一条搜索摘要', citations: [{ title: evidence.source, url: evidence.url }] },
    ], research: { queries: [{ query: '示例视频取消条件', status: 'complete' }], reads: [], source_count: 1 } },
  } };
}

test('reply has one reading flow, deduplicated citations, and a single evidence panel', async t => {
  const fixture = formatFixture();
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-evidence'));
  assert.equal(h.q('.answer-brief').querySelectorAll('.answer-paragraph').length, 1);
  assert.equal(h.q('.answer-brief h3').textContent, '取消后的权益规则');
  assert.equal(h.q('.assistant-body > h2'), null);
  assert.equal(h.q('.task-cards'), null);
  assert.equal(h.q('.assistant-body details details'), null);
  assert.equal(h.q('.assistant-body').querySelectorAll(':scope > details').length, 2);
  assert.equal(h.q('.evidence-list').children.length, 1);
  assert.equal(h.q('.process-sources').children.length, 1);
  assert.equal(h.q('.analysis-process').textContent.includes('搜索摘要不是经过核对的回答'), false);
  const details = h.q('.answer-evidence');
  assert.equal(details.open, false);
  h.q('.answer-brief .reference-link').click();
  assert.equal(details.open, true);
  assert.equal(h.window.document.activeElement, h.q('.evidence-list li'));
  assert.match(h.q('.evidence-list').textContent, /适用于已支付本期费用的用户/);
  assert.equal(h.state.starts, 0);
});

test('equal prices stay separate and conflicting qualifications retain distinct references', async t => {
  const fixture = formatFixture();
  const first = { field: 'first_price', label: '首期价格', status: 'found', values: [{ text: '10 元', sources: [fixture.evidence] }] };
  const renewal = { ...first, field: 'renewal_price', label: '续费价格' };
  const cutoff = { field: 'cutoff', label: '取消截止时间', status: 'conflict', values: [
    { text: '24 小时', sources: [{ ...fixture.evidence, quote: '请提前 24 小时取消。', scope_quote: '仅适用于试用期。' }] },
    { text: '24 小时', sources: [{ ...fixture.evidence, quote: '请提前 24 小时取消。', scope_quote: '仅适用于指定套餐。' }] },
  ] };
  const data = { ...fixture.data, direct_answer: { intro: '核对结果', items: [first, renewal, cutoff], next_steps: [] },
    facts: [first, renewal, cutoff], task: { items: [], scope: {} }, reviews: [] };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: data }] });
  await waitFor(() => h.q('.answer-evidence'));
  assert.equal(h.q('.answer-brief [data-field="first_price"] .answer-paragraph').textContent, '10 元[1]');
  assert.equal(h.q('.answer-brief [data-field="renewal_price"] .answer-paragraph').textContent, '10 元[1]');
  assert.match(h.q('[data-field="cutoff"] h3').textContent, /依据存在差异/);
  assert.equal(h.q('[data-field="cutoff"]').querySelectorAll('.answer-paragraph').length, 2);
  assert.equal(h.q('.evidence-list').children.length, 3);
  assert.match(h.q('.evidence-list').textContent, /仅适用于试用期/);
  assert.match(h.q('.evidence-list').textContent, /仅适用于指定套餐/);
  assert.equal(h.q('.answer-evidence .answer-sections'), null);
});

test('cost questions show the available estimate in the main reply', async t => {
  const fixture = formatFixture();
  const data = { ...fixture.data, presentation: { focus: 'cost', lead: 'cost' }, duration_explicit: true, months: 3,
    estimate: { months: 3, amount: '51.00 元', formula: '1 + 25 × 2', notes: ['费用示例不代表账户剩余账单。'] } };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: data }] });
  await waitFor(() => h.q('.answer-brief .estimate'));
  assert.equal(h.q('.answer-brief .amount').textContent, '51.00 元');
  assert.equal(h.q('.estimate').closest('details'), null);
  assert.match(h.q('.estimate').textContent, /费用示例不代表账户剩余账单/);
});

test('moving review controls preserves explicit confirmation and latest-turn protection', async t => {
  const fixture = formatFixture();
  const turns = [1, 2].map(number => ({ ...savedTurn, number, answer: fixture.data }));
  const h = await boot(t, { restore: true, saved: turns });
  await waitFor(() => h.q('[data-review-turn="2"]'));
  const old = h.q('[data-review-turn="1"]');
  const latest = h.q('[data-review-turn="2"]');
  assert.equal(old.disabled, true);
  assert.equal(latest.disabled, false);
  assert.equal(latest.closest('details').className, 'answer-evidence');
  latest.closest('details').open = true;
  h.window.confirm = () => false;
  latest.click();
  assert.equal(h.state.confirmations.length, 0);
  h.window.confirm = () => true;
  latest.click();
  await waitFor(() => h.state.confirmations.length === 1 && !h.q('[data-review-turn="2"]'));
  assert.equal(h.state.confirmations[0].turn, 2);
  assert.deepEqual(h.state.confirmations[0].decisions, [{ evidence_id: 'policy-evidence', action: 'confirm' }]);
  assert.equal(h.state.starts, 0);
});

test('a failed search does not display empty result sections or unrelated price prompts', async t => {
  const data = { facts: [], questions: [], cost_questions: ['请补充首期价格'], task: { title: '订阅条件核对', items: [], scope: {} },
    direct_answer: { intro: '这次联网查找没有取得可引用的条款。', items: [], next_steps: ['来源页面暂时无法读取。'] },
    presentation: { focus: 'refund', lead: 'search' }, search: { status: 'no_sources', message: '来源页面暂时无法读取。' } };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: data }] });
  await waitFor(() => h.q('.answer-brief'));
  assert.match(h.q('.answer-brief').textContent, /来源页面暂时无法读取/);
  assert.equal(h.q('.answer-evidence'), null);
  assert.equal(h.q('.assistant-body > h2'), null);
  assert.equal(h.q('.assistant-body').textContent.includes('请补充首期价格'), false);
});

test('legacy results still render and source markup remains inert text', async t => {
  const fixture = formatFixture();
  const literal = '<img src=x onerror="window.sourceExecuted=true"> **原文中的符号**';
  const evidence = { ...fixture.evidence, quote: literal };
  const data = { service: '示例视频', facts: [{ field: 'policy_terms', label: '相关条款', status: 'review',
    values: [{ text: literal, sources: [evidence] }] }], questions: [] };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: data }] });
  await waitFor(() => h.q('.answer-evidence'));
  assert.match(h.q('.answer-brief').textContent, /示例视频/);
  assert.equal(h.q('.answer-brief .answer-paragraph').textContent, literal + '[1]');
  assert.equal(h.q('.assistant-body img'), null);
  assert.equal(h.window.sourceExecuted, undefined);
  assert.equal(h.q('.evidence-list blockquote p').textContent, literal);
});

function writtenFixture(language = 'zh-CN') {
  const fixture = formatFixture();
  const source = { ...fixture.evidence, quote: 'Example Plus costs USD 20 per month, billed monthly.',
    scope_quote: 'Personal subscriptions only.' };
  fixture.data.reply = { status: 'complete', language, sources: { R1: source }, follow_up: '', paragraphs: [
    { text: language === 'en' ? 'Example Plus costs USD 20 per month, billed monthly.' : 'Example Plus 每月 20 美元，按月付费。', citations: ['R1'] },
    { text: language === 'en' ? 'This price applies to personal subscriptions.' : '这一价格适用于个人订阅。', citations: ['R1'] },
  ] };
  return fixture;
}

function plannedCostFixture() {
  const fixture = writtenFixture();
  fixture.data.estimate = { engine: 'model_plan_decimal', purpose: 'period_cost', title: '指定期间费用',
    coverage: 'subtotal', coverage_label: '已知费用小计', currency: 'CNY', amount: '102.00 元', months: 6,
    inputs: [{ id: 'price', value: '9' }, { id: 'months', value: '3' }],
    lines: [{ label: '优惠期', expression: 'price * months', amount: '27.00 元', sources: [fixture.evidence] },
      { label: '后续期', expression: '25 * 3', amount: '75.00 元', sources: [fixture.evidence] }],
    notes: ['税费未明确；此结果不代表账户未付账单。'] };
  return fixture;
}

test('a complete written reply also shows calculated line items, subtotal label and references', async t => {
  const fixture = plannedCostFixture();
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.cost-line'));
  assert.equal(h.q('.amount').textContent, '102.00 元');
  assert.match(h.q('.estimate').textContent, /已知费用小计/);
  assert.equal(h.q('.estimate').querySelectorAll('.cost-line').length, 2);
  assert.match(h.q('.cost-line .hint').textContent, /9 \* 3 = 27.00 元/);
  h.q('.cost-line .reference-link').click();
  assert.equal(h.q('.answer-evidence').open, true);
});

test('failed writer keeps exactly one calculated breakdown and escapes model labels', async t => {
  const fixture = plannedCostFixture();
  fixture.data.reply.status = 'unavailable';
  fixture.data.estimate.lines[0].label = '<img src=x onerror="window.costExecuted=true">';
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.cost-line'));
  assert.equal(h.q('.answer-brief').querySelectorAll('.estimate').length, 1);
  assert.equal(h.q('.cost-line img'), null);
  assert.equal(h.window.costExecuted, undefined);
});

test('English calculation breakdown retains currency and subtotal meaning', async t => {
  const fixture = plannedCostFixture();
  fixture.data.reply = writtenFixture('en').data.reply;
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.estimate'));
  assert.doesNotMatch(h.q('.estimate').textContent, /[\u3400-\u9fff]/);
  assert.match(h.q('.estimate').textContent, /Known subtotal/);
  assert.equal(h.q('.amount').textContent, '102.00 CNY');
});

test('pending cash calculation offers evidence confirmation without a month request', async t => {
  const fixture = writtenFixture();
  fixture.data.calculation_status = 'awaiting_confirmation';
  fixture.data.duration_explicit = false;
  fixture.data.calculation_review_ids = ['cost-image'];
  fixture.data.reviews = [
    { field: 'cost_input', label: '费用计算依据', value: '年费120元，全额预付',
      evidence_id: 'cost-image', replace: false, evidence: fixture.evidence },
    { field: 'cost_input', label: '与本次计算无关', value: '不使用此依据',
      evidence_id: 'unrelated-cost-image', replace: false, evidence: fixture.evidence },
  ];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.review-section'));
  assert.match(h.q('.review-section').textContent, /年费120元/);
  assert.equal(h.q('.review-section').querySelectorAll('button').length, 1);
  assert.doesNotMatch(h.q('.review-section').textContent, /与本次计算无关/);
  h.q('.review-section button').click();
  await waitFor(() => h.state.confirmations.length === 1 && !h.q('[data-review-turn="1"]'));
  assert.deepEqual(h.state.confirmations[0].decisions, [{ evidence_id: 'cost-image', action: 'confirm' }]);
  assert.equal(h.state.starts, 0);
});

test('written replies show price and all conclusions immediately; only original evidence is collapsed', async t => {
  const fixture = writtenFixture();
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  const main = h.q('.answer-brief');
  assert.match(main.firstElementChild.textContent, /每月 20 美元/);
  assert.equal(main.querySelectorAll('.answer-paragraph').length, 2);
  assert.equal(main.querySelector('details'), null);
  assert.doesNotMatch(main.textContent, /USD|Personal subscriptions|适用条件原文|待核对/);
  assert.equal(h.q('.review-section'), null);
  assert.equal(h.q('.evidence-list').children.length, 1);
  assert.equal(h.q('.answer-evidence').open, false);
  assert.doesNotMatch(h.q('.answer-evidence > summary').textContent, /待核对/);
  assert.equal(h.q('.answer-evidence .answer-sections'), null);
  main.querySelector('.reference-link').click();
  assert.equal(h.q('.answer-evidence').open, true);
  assert.match(h.q('.evidence-list').textContent, /Personal subscriptions only/);
  assert.equal(h.state.starts, 0);
});

test('English reply body stays English even with Chinese extraction labels', async t => {
  const fixture = writtenFixture('en');
  fixture.data.search.research = { reads: [{ status: 'error' }] };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.equal(h.q('.answer-brief').lang, 'en');
  assert.doesNotMatch(h.q('.answer-brief').textContent, /[\u3400-\u9fff]/);
  assert.match(h.q('.answer-brief').textContent, /Some pages could not be read/);
});

test('calculation confirmations remain explicit, visible, and limited to calculation data', async t => {
  const fixture = writtenFixture();
  fixture.data.presentation = { focus: 'cost' };
  fixture.data.duration_explicit = true;
  fixture.data.reviews.push({ evidence_id: 'price-id', field: 'first_price', label: '首期价格', evidence: fixture.evidence });
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.review-section button'));
  assert.equal(h.q('.review-section').querySelectorAll('button').length, 1);
  assert.equal(h.q('.review-section').closest('details'), null);
  h.window.confirm = () => false;
  h.q('.review-section button').click();
  assert.equal(h.state.confirmations.length, 0);
  h.window.confirm = () => true;
  h.q('.review-section button').click();
  await waitFor(() => h.state.confirmations.length === 1 && !h.q('.review-section button'));
  assert.equal(h.state.confirmations[0].decisions[0].evidence_id, 'price-id');
});

test('asking a price without a calculation duration needs no calculation approval', async t => {
  const fixture = writtenFixture();
  fixture.data.presentation = { focus: 'cost' };
  fixture.data.duration_explicit = false;
  fixture.data.reviews.push({ evidence_id: 'cycle-id', field: 'cycle', label: '周期', evidence: fixture.evidence });
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.equal(h.q('.review-section'), null);
});

test('genuine conflicting prices can still be selected without a duration', async t => {
  const fixture = writtenFixture();
  fixture.data.duration_explicit = false;
  fixture.data.reviews.push({ evidence_id: 'conflict-price', field: 'renewal_price', label: '续费价格', replace: true, evidence: fixture.evidence });
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.match(h.q('.review-section').textContent, /选用这条依据/);
});

test('partial replies preserve supported prose and distinguish extraction failure', async t => {
  const fixture = writtenFixture('en');
  fixture.data.reply.status = 'partial';
  fixture.data.search.analysis = { status: 'error' };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.match(h.q('.answer-written').textContent, /Only the supported paragraphs/);
  assert.match(h.q('.answer-written').textContent, /Public pages were retrieved/);
  assert.ok(h.q('.answer-written').textContent.includes(fixture.data.reply.paragraphs[0].text));
});

test('written replies retain genuine obligation decisions and evidence audit history', async t => {
  const fixture = writtenFixture();
  fixture.data.presentation = { focus: 'cancel' };
  fixture.data.task.items.push({ field: 'obligation', values: [{ text: '仍有付款义务', sources: [fixture.evidence] }] });
  fixture.data.cautions = [{ id: 'fee-risk', message: '材料提到了额外费用。', affects: ['obligation'], evidence: fixture.evidence }];
  fixture.data.review_history = [{ action: 'user_confirmed', selected_record: ['entitlement', 'retained', fixture.evidence] }];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.equal(h.q('.review-section').querySelectorAll('button').length, 1);
  assert.equal(h.q('.review-section').closest('details'), null);
  assert.match(h.q('.review-history').textContent, /用户核对识别结果/);
  assert.equal(h.q('.review-history').closest('details'), h.q('.answer-evidence'));
});

test('written markup remains plain text and a failed editor preserves references', async t => {
  const fixture = writtenFixture();
  fixture.data.reply.status = 'unavailable';
  fixture.data.reply.paragraphs = [{ text: '<img src=x onerror=alert(1)> 回答未完成。', citations: [] }];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.equal(h.q('.answer-written img'), null);
  assert.match(h.q('.answer-written').textContent, /<img/);
  assert.equal(h.q('.evidence-list').children.length, 1);
  assert.equal(h.q('.answer-written').textContent.includes(fixture.evidence.quote), false);
});

function calculationFixture() {
  const fixture = writtenFixture();
  const source = { ...fixture.evidence, id: 'price-source', quote: '首月9元，第2至4个月每月19元，此后每月29元。',
    scope_quote: '', requires_review: false, method: '公开网页摘录' };
  const calculation = { id: 'C1', label: '半年使用费用', expression: 'first + promotional * intro_months + renewal * regular_months',
    formula: '9 + 19 × 3 + 29 × 2', result: '124.00', unit: 'CNY', purpose: 'planned_cost',
    assumptions: ['使用六个月，价格在测算期间不变。'], source_ids: ['R1'], status: 'complete' };
  fixture.data.analysis_mode = 'model';
  fixture.data.duration_explicit = true;
  fixture.data.presentation = { focus: 'cost' };
  fixture.data.calculations = [calculation];
  fixture.data.reply = { status: 'complete', language: 'zh-CN', follow_up: '', sources: {
    R1: source,
    C1: { source: '计算工具', source_id: 'C1', quote: '9 + 19 × 3 + 29 × 2 = 124.00 CNY', method: '计算工具', requires_review: false },
  }, paragraphs: [{ text: '按这些阶段价格，使用半年共124.00元。', citations: ['C1'] }] };
  return { ...fixture, source, calculation };
}

test('model calculation restores public formula and assumptions inside the existing evidence panel', async t => {
  const fixture = calculationFixture();
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.calculation-evidence'));
  assert.equal(h.q('.answer-written').querySelectorAll('.answer-paragraph').length, 1);
  assert.equal(h.q('.answer-written .calculation-evidence'), null);
  assert.doesNotMatch(h.q('.answer-written').textContent, /first|promotional|regular_months/);
  assert.equal(h.q('.calculation-evidence').closest('details'), h.q('.answer-evidence'));
  assert.equal(h.q('.answer-evidence').open, false);
  assert.equal(h.q('.answer-evidence details'), null);
  assert.match(h.q('.calculation-formula').textContent, /9 \+ 19 × 3 \+ 29 × 2 = 124\.00 人民币元/);
  assert.match(h.q('.calculation-assumptions').textContent, /使用六个月/);
  assert.match(h.q('.evidence-list').textContent, /首月9元/);
  h.q('.calculation-record .reference-link').click();
  assert.equal(h.q('.answer-evidence').open, true);
  assert.equal(h.state.starts, 0);
});

test('model calculations ignore legacy estimates and confirmation flags', async t => {
  const fixture = calculationFixture();
  fixture.data.estimate = plannedCostFixture().data.estimate;
  fixture.data.calculation_status = 'awaiting_confirmation';
  fixture.data.calculation_review_ids = ['price-source', 'legacy-cost-input'];
  fixture.data.reviews = [
    { evidence_id: 'price-source', field: 'cycle', label: '周期', evidence: { ...fixture.source, requires_review: true } },
    { evidence_id: 'legacy-cost-input', field: 'cost_input', label: '旧费用依据', value: '旧估算', evidence: fixture.source },
  ];
  fixture.data.cautions = [{ id: 'phase-risk', message: '分阶段价格', affects: ['cost'], evidence: fixture.source }];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.answer-written'));
  assert.equal(h.q('.review-section'), null);
  assert.equal(h.q('.estimate'), null);
  assert.doesNotMatch(h.q('.answer-written').textContent, /102\.00|旧费用依据/);
});

test('model calculation failures and pending confirmations never display a tentative result or the legacy estimate', async t => {
  const fixture = calculationFixture();
  fixture.data.reply.status = 'partial';
  fixture.data.reply.paragraphs = [];
  fixture.data.reply.sources = {};
  fixture.data.estimate = { amount: '999.00 元', months: 6, notes: [], formula: '旧公式', extra_period: null };
  fixture.data.calculations = [
    { ...fixture.calculation, label: '未完成的计算', status: 'error', result: '888.00', expression: '888', error: 'untrusted 888', source_ids: [] },
    { ...fixture.calculation, label: '需确认的计算', status: 'needs_confirmation', result: '777.00', expression: '777', source_ids: [] },
  ];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.calculation-evidence'));
  assert.doesNotMatch(h.q('.assistant-body').textContent, /999|888|777|旧公式|untrusted/);
  assert.equal(h.q('.calculation-formula'), null);
  assert.equal(h.q('.estimate'), null);
  assert.match(h.q('.calculation-evidence').textContent, /本次计算未完成/);
  assert.match(h.q('.calculation-evidence').textContent, /确认相关识别结果/);
  assert.equal(h.q('.answer-evidence .evidence-section').hidden, true);
});

test('pending model calculation exposes only related image and PDF evidence confirmations', async t => {
  const fixture = calculationFixture();
  const imageSource = { ...fixture.source, id: 'image-price', source_id: 'F1', method: '模型读图', requires_review: true };
  const pdfSource = { ...fixture.source, id: 'pdf-policy', source_id: 'F2', method: '模型读文档', requires_review: true, quote: '每年预付99元。' };
  fixture.data.reply.sources = { R1: imageSource, R2: pdfSource, R3: fixture.source };
  fixture.data.reply.paragraphs = [{ text: '确认图片和文件中的价格后即可计算。', citations: ['R1', 'R2'] }];
  fixture.data.calculations = [{ ...fixture.calculation, status: 'needs_confirmation', source_ids: ['R1', 'R2', 'R3'] }];
  fixture.data.reviews = [
    { evidence_id: 'image-price', field: 'pricing_terms', label: '图片价格', evidence: imageSource },
    { evidence_id: 'pdf-policy', field: 'policy_terms', label: '文件计费条款', evidence: pdfSource },
    { evidence_id: 'unrelated-image', field: 'minimum', label: '无关图片', evidence: { ...imageSource, id: 'unrelated-image', quote: '另一份无关材料' } },
    { evidence_id: 'price-source', field: 'cycle', label: '网页周期', evidence: { ...fixture.source, requires_review: true } },
  ];
  const originalQuestion = '请按截图和文件中的价格比较年付与月付。';
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, message: originalQuestion, answer: fixture.data,
    attachments: [{ name: 'masked.png', kind: 'image', url: '/api/conversations/' + identifier + '/1/1' }] }],
    reviewAnswer: (previous, body) => {
      const reviews = previous.reviews.filter(row => row.evidence_id !== body.decisions[0].evidence_id);
      const review_ids = reviews.filter(row => ['image-price', 'pdf-policy'].includes(row.evidence_id)).map(row => row.evidence_id);
      const updated = { ...previous, reviews, recalculation: { review_ids },
        reply: { ...previous.reply, status: 'outdated', paragraphs: [{ text: '依据已更新。', citations: [] }] } };
      delete updated.calculations;
      return updated;
    } });
  await waitFor(() => h.q('.review-section'));
  assert.equal(h.q('.review-section').querySelectorAll('button').length, 2);
  assert.match(h.q('.review-section').textContent, /图片价格/);
  assert.match(h.q('.review-section').textContent, /文件计费条款/);
  assert.doesNotMatch(h.q('.review-section').textContent, /无关图片|网页周期/);
  assert.equal(h.q('.review-section').closest('details'), null);
  h.q('.review-section button').click();
  await waitFor(() => h.state.confirmations.length === 1 && h.q('.review-section')?.querySelectorAll('button').length === 1);
  assert.equal(h.state.confirmations[0].decisions[0].evidence_id, 'image-price');
  assert.match(h.q('.review-section').textContent, /文件计费条款/);
  assert.equal(h.q('.preview-recalculation'), null);
  h.q('.review-section button').click();
  await waitFor(() => h.state.confirmations.length === 2 && h.q('.preview-recalculation'));
  assert.equal(h.state.confirmations[1].decisions[0].evidence_id, 'pdf-policy');
  assert.equal(h.q('.review-section'), null);
  assert.equal(h.state.previews.length, 0);
  assert.equal(h.state.starts, 0);
  h.state.previewOK = false;
  h.q('.preview-recalculation').click();
  await waitFor(() => h.state.previewCancelled === 1);
  assert.equal(h.state.previews[0].message, originalQuestion);
  assert.equal(h.state.previews[0].update_kind, 'supplement');
  assert.deepEqual(h.state.previews[0].attachments, []);
  assert.equal(h.state.starts, 0);
  assert.equal(h.q('#message').value, originalQuestion);
  h.q('#message').value = '另一条草稿';
  h.q('.preview-recalculation').click();
  assert.equal(h.state.previews.length, 1);
  assert.equal(h.q('#message').value, '另一条草稿');
});

test('only the latest reviewed question can be previewed again after reopening history', async t => {
  const fixture = calculationFixture();
  fixture.data.recalculation = { review_ids: [] };
  fixture.data.reply.status = 'outdated';
  delete fixture.data.calculations;
  const h = await boot(t, { restore: true, saved: [
    { ...savedTurn, answer: fixture.data }, { ...savedTurn, number: 2, message: '', answer: fixture.data },
  ] });
  await waitFor(() => h.q('.preview-recalculation'));
  assert.equal(h.window.document.querySelectorAll('.preview-recalculation').length, 1);
  const preview = h.q('.preview-recalculation');
  assert.equal(preview.dataset.reviewTurn, '2');
  h.state.previewGate = deferred();
  preview.click();
  await waitFor(() => h.state.previews.length === 1);
  assert.equal(h.state.previews[0].after_turn, 2);
  assert.match(h.state.previews[0].message, /按刚核对的依据/);
  assert.equal(h.state.starts, 0);
  h.q('#new-chat').click();
  h.state.previewGate.resolve(true);
  await waitFor(() => h.state.previewCancelled === 1);
  assert.equal(h.state.starts, 0);
  assert.equal(h.q('#message').value, '');
});

test('older variable expressions use checked inputs and show the source of each quantity', async t => {
  const fixture = calculationFixture();
  delete fixture.calculation.formula;
  fixture.calculation.inputs = [
    { name: 'first', value: '9', unit: 'CNY', source_id: 'R1', quote: '首月9元' },
    { name: 'promotional', value: '19', unit: 'CNY', source_id: 'R1', quote: '每月19元' },
    { name: 'intro_months', value: '3', unit: 'month', source_id: 'R1', quote: '第2至4个月' },
    { name: 'renewal', value: '29', unit: 'CNY', source_id: 'R1', quote: '此后每月29元' },
    { name: 'regular_months', value: '2', unit: 'month', source_id: 'user', quote: '以原价续费两个月' },
  ];
  fixture.data.reply.paragraphs = [
    { kind: 'comparison', text: '比较结果', citations: ['C1'] },
    { kind: 'risk', text: '续费有变化', citations: ['R1'] },
  ];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.calculation-inputs'));
  assert.match(h.q('.calculation-formula').textContent, /9 \+ 19 × 3 \+ 29 × 2 = 124\.00/);
  assert.doesNotMatch(h.q('.calculation-evidence').textContent, /regular_months|promotional/);
  assert.match(h.q('.calculation-inputs').textContent, /本轮提问「以原价续费两个月」 → 2 个月/);
  assert.equal(h.q('.calculation-inputs').querySelectorAll('.reference-link').length, 4);
  for (const kind of ['risk', 'comparison']) {
    assert.ok(h.q('.answer-paragraph.answer-' + kind + ' .reference-link'));
  }
});

test('model-led answers retain genuine conflict and correction choices', async t => {
  const fixture = calculationFixture();
  fixture.data.reviews = [
    { evidence_id: 'conflict', field: 'renewal_price', label: '价格冲突', replace: true, evidence: fixture.source },
    { evidence_id: 'correction', field: 'minimum', label: '用户更正', evidence: { ...fixture.source, provenance: 'user_correction' } },
  ];
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.review-section'));
  assert.equal(h.q('.review-section').querySelectorAll('button').length, 2);
  assert.match(h.q('.review-section').textContent, /选用这条依据/);
  assert.match(h.q('.review-section').textContent, /用户更正/);
});

test('legacy written answers still expose their previously computed estimate on editor failure', async t => {
  const fixture = writtenFixture();
  fixture.data.reply.status = 'unavailable';
  fixture.data.estimate = { amount: '51.00 元', months: 3, notes: [], formula: '1 + 2 × 25', extra_period: null };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.estimate'));
  assert.match(h.q('.estimate').textContent, /51\.00 元/);
});

if (process.env.SUBSCRIPTION_WRITTEN_SAMPLE) {
  test('saved real GPT policy reply keeps its price, Chinese prose and citations on restore', async t => {
    const sample = JSON.parse(fs.readFileSync(process.env.SUBSCRIPTION_WRITTEN_SAMPLE, 'utf8'));
    const h = await boot(t, { restore: true, saved: [sample] });
    await waitFor(() => h.q('.answer-written'));
    assert.match(h.q('.answer-written').textContent, /20\s*美元/);
    assert.doesNotMatch(h.q('.answer-written').textContent, /适用条件原文|待核对/);
    assert.equal(h.q('.answer-written details'), null);
    assert.equal(h.q('.review-section'), null);
    for (const paragraph of sample.answer.reply.paragraphs) {
      assert.ok(h.q('.answer-written').textContent.includes(paragraph.text));
      for (const ref of paragraph.citations) assert.ok(h.q('.evidence-list').textContent.includes(sample.answer.reply.sources[ref].quote));
    }
    assert.equal(h.state.starts, 0);
  });
}

// Optional local model-run artifacts: a JSON array of paths, or objects with
// { file, absentAmounts: ["180"] } for scenario-specific negative expectations.
// These replay the saved HTTP result in memory; no model or history API is used.
if (process.env.SUBSCRIPTION_CALCULATION_SAMPLES) {
  const samples = JSON.parse(process.env.SUBSCRIPTION_CALCULATION_SAMPLES);
  assert.ok(Array.isArray(samples), 'SUBSCRIPTION_CALCULATION_SAMPLES must be a JSON array');
  for (const entry of samples) {
    const specification = typeof entry === 'string' ? { file: entry } : entry;
    test('saved model calculations restore their reply and evidence: ' + path.basename(specification.file), async t => {
      const sample = JSON.parse(fs.readFileSync(specification.file, 'utf8'));
      const result = sample.job.result;
      const data = result.answer;
      const restoredTurn = sample.restored.turns.find(turn => turn.number === result.number);
      assert.deepEqual(restoredTurn.answer, data, 'the saved turn retains the actual model result');
      assert.equal(data.analysis_mode, 'model');
      assert.ok(data.calculations.some(calculation => calculation.status === 'complete'));
      const h = await boot(t, { restore: true, saved: sample.restored.turns });
      await waitFor(() => h.q('.calculation-evidence'), 'restored calculation evidence');
      const main = h.q('.answer-written');
      const details = h.q('.answer-evidence');
      const paragraphs = [...main.querySelectorAll('.answer-paragraph')];
      assert.equal(main.closest('details'), null);
      assert.equal(details.open, false);
      assert.equal(h.q('.assistant-body details details'), null);
      assert.equal(h.q('.answer-written .calculation-evidence'), null);
      assert.equal(h.q('.calculation-evidence').closest('details'), details);
      assert.equal(h.q('.estimate'), null, 'model results never acquire a legacy estimate block');
      assert.equal(h.q('.review-section'), null, 'ordinary model calculations need no extra confirmation');
      assert.equal(paragraphs.length, data.reply.paragraphs.length);
      assert.equal(new Set(paragraphs.map(paragraph => paragraph.textContent)).size, paragraphs.length);
      const assertCitations = (node, references) => {
        const targets = [...node.querySelectorAll('.reference-link')]
          .map(link => h.window.document.getElementById(link.hash.slice(1)));
        assert.ok(targets.every(target => target && details.contains(target)), 'citations open evidence in this answer');
        for (const reference of references || []) {
          const source = data.reply.sources[reference];
          assert.ok(source, 'the referenced original or calculation exists: ' + reference);
          assert.ok(targets.some(target => target.textContent.includes(source.quote)), 'the citation retains its original quote: ' + reference);
        }
      };
      data.reply.paragraphs.forEach((paragraph, index) => {
        assert.equal(paragraphs[index].firstChild.textContent, paragraph.text);
        assertCitations(paragraphs[index], paragraph.citations);
      });
      const records = [...h.window.document.querySelectorAll('.calculation-record')];
      assert.equal(records.length, data.calculations.length);
      data.calculations.forEach((calculation, index) => {
        const record = records[index];
        if (calculation.status === 'complete') {
          const amount = calculation.result.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '');
          assert.ok(main.textContent.includes(amount), 'the successful amount is visible without opening details');
          assert.ok(record.querySelector('.calculation-formula').textContent.includes(calculation.result));
          const displayedFormula = record.querySelector('.calculation-formula').textContent;
          if (calculation.formula) assert.ok(displayedFormula.includes(calculation.formula));
          if (calculation.inputs?.length) {
            for (const input of calculation.inputs) {
              assert.ok(displayedFormula.includes(input.value), 'checked values appear in the numeric formula');
              assert.ok(record.querySelector('.calculation-inputs').textContent.includes(input.value));
            }
          }
          for (const assumption of calculation.assumptions || []) {
            assert.ok(record.querySelector('.calculation-assumptions').textContent.includes(assumption));
          }
          // Calculation inputs cite the original R sources; the prose may cite C results.
          assertCitations(record, calculation.source_ids);
        } else {
          assert.equal(record.querySelector('.calculation-formula'), null, 'an unsuccessful operation has no displayed amount');
          assert.equal(data.reply.sources[calculation.id], undefined, 'failed tool output cannot become a factual citation');
          assert.ok(data.reply.paragraphs.every(paragraph => !(paragraph.citations || []).includes(calculation.id)));
        }
      });
      for (const amount of specification.absentAmounts || []) {
        assert.equal(h.q('.assistant-body').textContent.includes(amount), false, 'no uncomputed amount appears: ' + amount);
      }
      h.q('.calculation-record .reference-link').click();
      assert.equal(details.open, true);
      assert.equal(h.state.starts, 0);
      assert.equal(h.state.previews.length, 0);
      assert.equal(h.state.confirmations.length, 0);
    });
  }
}

if (process.env.SUBSCRIPTION_REPLY_SAMPLE) {
  test('the locally saved reply renders without repeated main clauses or nested accordions', async t => {
    const sample = JSON.parse(fs.readFileSync(process.env.SUBSCRIPTION_REPLY_SAMPLE, 'utf8'));
    const h = await boot(t, { restore: true, saved: [sample] });
    await waitFor(() => h.q('.answer-evidence'));
    const paragraphs = [...h.q('.answer-brief').querySelectorAll('.answer-paragraph')].map(node => node.textContent);
    assert.ok(paragraphs.length > 0);
    assert.equal(new Set(paragraphs).size, paragraphs.length);
    assert.equal(h.q('.assistant-body details details'), null);
    for (const item of sample.answer.direct_answer.items) for (const value of item.values) {
      assert.ok(h.q('.answer-brief').textContent.includes(value.text));
      for (const source of value.sources) assert.ok(h.q('.evidence-list').textContent.includes(source.quote));
    }
    assert.equal(h.state.starts, 0);
  });
}


test('risk and comparison remain visible while the supplementary search trail can be expanded', async t => {
  const fixture = writtenFixture();
  fixture.data.reply.paragraphs[0].kind = 'comparison';
  fixture.data.reply.paragraphs[1].kind = 'risk';
  fixture.data.search = { status: 'complete', analysis: { scope_mismatches: 2, follow_up: { status: 'no_new_evidence' } },
    research: { queries: [{ query: 'public refund policy', by: 'model', topic: '退款条件' }], source_count: 1 } };
  const h = await boot(t, { restore: true, saved: [{ ...savedTurn, answer: fixture.data }] });
  await waitFor(() => h.q('.research-details'));
  assert.ok(h.q('.answer-written .answer-risk'));
  assert.ok(h.q('.answer-written .answer-comparison'));
  assert.equal(h.q('.analysis-process').open, false);
  assert.match(h.q('.research-details').textContent, /补查退款条件/);
  assert.match(h.q('.research-details').textContent, /已排除 2 页/);
  assert.match(h.q('.research-details').textContent, /补查未取得可用/);
});

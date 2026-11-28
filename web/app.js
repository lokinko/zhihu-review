'use strict';

const $ = (id) => document.getElementById(id);
const views = { report: '回顾报告', tasks: '导入任务', settings: '连接与设置' };
const numbers = new Intl.NumberFormat('zh-CN');
const dates = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', dateStyle: 'short' });
const times = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', dateStyle: 'short', timeStyle: 'short' });
const labels = {
  queued: ['排队中', 'active'], running: ['进行中', 'active'], complete: ['已完成', 'ok'],
  partial: ['部分完成', 'waiting'], failed: ['失败', 'bad'], cancelled: ['已取消', 'neutral'],
  paused: ['已暂停', 'waiting'], unavailable: ['正文不可用', 'bad'],
  listing: ['枚举中', 'active'], verifying: ['复查中', 'active'], scanned: ['已枚举', 'ok'], waiting_quota: ['等待知乎额度', 'waiting'],
  waiting_credential: ['等待知乎凭证', 'waiting'], waiting_provider_quota: ['等待模型服务额度', 'waiting'],
  waiting_model: ['等待模型服务', 'waiting'], waiting_input: ['等待正文', 'waiting'], idle: ['未开始', 'neutral'],
};
const state = {
  ready: false, csrf: '', connection: null, config: null, runs: [], frameworks: [], view: 'report', runId: '', analysisId: '',
  detail: null, report: null, detailError: '', reportError: '', bootError: '', loading: false, refreshing: false,
  creationBusy: false, mutationBusy: false, connectionBusy: false, configBusy: false, exportingImage: false,
  readVersion: 0, workVersion: 0, pollTimer: 0, reauthorizeId: '', lastCreate: null, refreshAgain: false, writeVersion: 0,
};
const renderKeys = new Map();

function node(tag, className, ...children) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  element.append(...children.filter((child) => child !== null && child !== undefined));
  return element;
}

function text(value) { return typeof value === 'string' ? value : ''; }
function list(value) { return Array.isArray(value) ? value : []; }
function count(value) { return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0; }
function formatCount(value) { return numbers.format(count(value)); }
function formatDate(value, withTime = false) {
  const date = new Date(Number(value) * 1000);
  return value && Number.isFinite(date.getTime()) ? (withTime ? times : dates).format(date) : '—';
}
function rangeLabel(range) { return range === 'rolling_year' ? '近一年' : '今年以来'; }
function rangeDate(run) { return `${formatDate(run.start)} 至 ${formatDate(run.end)}`; }
function runLabel(run) { return `${run.mode === 'demo' ? '演示' : '我的创作'} · ${rangeLabel(run.range)}`; }
function workKind(kind) { return ({ answer: '回答', article: '文章' })[kind] || '作品'; }
function fresh(status) { return status === 'queued' || status === 'running'; }
function canResume(status) {
  return ['paused', 'partial', 'failed', 'waiting_quota', 'waiting_credential', 'waiting_provider_quota', 'waiting_model', 'waiting_input'].includes(status);
}
function canCancel(status) { return fresh(status) || status === 'paused' || status?.startsWith('waiting_'); }
function runPath(id) { return `/api/runs/${encodeURIComponent(id)}`; }
function analysisPath(runId, id) { return `${runPath(runId)}/analyses/${encodeURIComponent(id)}`; }
function connectionPath(id) { return `/api/connections/${encodeURIComponent(id)}`; }
function reportPath(runId, analysisId, html = false) {
  const query = new URLSearchParams();
  if (analysisId) query.set('analysis_id', analysisId);
  return `${runPath(runId)}/report${html ? '.html' : ''}${query.size ? `?${query}` : ''}`;
}

function button(label, className, action, key) {
  const control = node('button', `button ${className}`, label);
  control.type = 'button';
  control.addEventListener('click', action);
  if (key) control.dataset.focusKey = key;
  return control;
}

function link(label, href, className) {
  const control = node('a', className, label);
  control.href = href;
  return control;
}

function onlineLink(label, url, className = 'text-link external') {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    if (!['http:', 'https:'].includes(parsed.protocol)) return null;
    const control = link(label, parsed.href, className);
    control.target = '_blank';
    control.rel = 'noopener noreferrer';
    return control;
  } catch { return null; }
}

function notice(target, message, tone = 'info') {
  target.textContent = message;
  target.dataset.tone = tone;
  target.hidden = !message;
}

function flash(message, tone) { notice($('global-message'), message, tone); }
function feedback(message, tone = 'info') {
  const box = node('p', 'notice inline-notice', message);
  box.dataset.tone = tone;
  return box;
}

function pill(status, prefix = '') {
  const [label, tone] = Object.hasOwn(labels, status) ? labels[status] : ['状态未知', 'neutral'];
  const badge = node('span', 'pill', `${prefix}${label}`);
  badge.dataset.tone = tone;
  return badge;
}

function sectionHeading(title, detail, action) {
  return node('div', 'section-heading', node('div', '', node('h2', '', title), detail ? node('p', '', detail) : null), action);
}

function empty(title, detail, action, tag = 'h2') {
  return node('div', 'empty surface', node(tag, '', title), node('p', '', detail), action ? node('div', 'form-actions', action) : null);
}

async function api(path, { method = 'GET', body, idempotencyKey } = {}) {
  const headers = { Accept: 'application/json' };
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;
  if (method !== 'GET') headers['X-CSRF-Token'] = state.csrf;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, { method, headers, credentials: 'same-origin', cache: 'no-store', body: body === undefined ? undefined : JSON.stringify(body) });
  if (response.status === 204) return {};
  const raw = await response.text();
  let result;
  try { result = raw ? JSON.parse(raw) : {}; } catch { result = null; }
  if (!response.ok) {
    const error = new Error(text(result?.error) || `本地服务请求失败（HTTP ${response.status}）。`);
    error.status = response.status;
    throw error;
  }
  if (!result || typeof result !== 'object' || (raw && !response.headers.get('Content-Type')?.includes('json'))) {
    throw new Error('本地服务返回了无法识别的响应。');
  }
  return result;
}

function messageFor(error) {
  return error instanceof TypeError ? '无法连接本地服务。请确认应用仍在运行后重试。' : String(error.message || error);
}

function currentRun() { return state.detail?.run || state.runs.find((run) => String(run.id) === state.runId); }
function sortRuns(runs) { return list(runs).slice().sort((a, b) => (b.created_at || 0) - (a.created_at || 0)); }
function defaultRun(view) {
  if (view === 'report') {
    const finished = state.runs.find((run) => ['complete', 'partial'].includes(run.analysis_state));
    if (finished) return String(finished.id);
  }
  return state.runs.length ? String(state.runs[0].id) : '';
}

function hrefFor(view, runId, analysisId) {
  return `#${[view, runId, analysisId].filter(Boolean).map(encodeURIComponent).join('/')}`;
}

function navigate(view, runId = state.runId, analysisId = '', replace = false) {
  const href = hrefFor(view, view === 'settings' ? '' : runId, view === 'report' ? analysisId : '');
  if (location.hash !== href) history[replace ? 'replaceState' : 'pushState'](null, '', href);
  applyRoute();
}

function visit(view, runId, analysisId = '') {
  navigate(view, runId, analysisId);
  window.scrollTo(0, 0);
}

function goToNew() {
  notice($('run-form-message'), '');
  const dialog = $('new-run-dialog');
  if (dialog && !dialog.open) dialog.showModal();
}

function applyRoute(force = false) {
  let parts;
  try { parts = location.hash.slice(1).split('/').map(decodeURIComponent); } catch { parts = []; }
  const view = Object.hasOwn(views, parts[0]) ? parts[0] : 'report';
  const runId = view === 'settings' ? state.runId : (parts[1] || defaultRun(view));
  const analysisId = view === 'report' ? (parts[2] || '') : '';
  const updated = force || view !== state.view || runId !== state.runId || analysisId !== state.analysisId;
  if (!updated) return;
  if (runId !== state.runId) state.detail = null;
  if (runId !== state.runId || analysisId !== state.analysisId) state.report = null;
  state.view = view;
  if (view !== 'settings') state.reauthorizeId = '';
  state.runId = runId;
  state.analysisId = analysisId;
  state.detailError = '';
  state.reportError = '';
  state.readVersion += 1;
  state.loading = Boolean(state.ready && runId && view !== 'settings');
  for (const name of Object.keys(views)) $(`view-${name}`).hidden = name !== view;
  $('location-label').textContent = views[view];
  document.querySelectorAll('.side-nav a').forEach((control) => {
    if (control.dataset.nav === view) control.setAttribute('aria-current', 'page');
    else control.removeAttribute('aria-current');
  });
  render();
  if (state.loading) refreshSelection();
}

async function loadBootstrap() {
  state.bootError = '';
  render();
  try {
    const result = await api('/api/bootstrap');
    if (!text(result.csrf)) throw new Error('本地服务未返回会话，请重新打开应用。');
    state.csrf = result.csrf;
    state.connection = result.connection || null;
    state.config = result.config || null;
    state.runs = sortRuns(result.runs);
    state.frameworks = list(result.frameworks);
    populateFrameworks();
    state.ready = true;
    $('remember').checked = Boolean(state.connection?.remember);
    populateConfig();
    applyRoute(true);
    schedulePoll();
  } catch (error) {
    state.bootError = messageFor(error);
    render();
  }
}

async function refreshSelection() {
  if (!state.runId || state.view === 'settings') return;
  const { runId, analysisId, view } = state;
  const version = ++state.readVersion;
  const requests = [api(runPath(runId) + (view === 'tasks' ? '?include_works=1' : ''))];
  if (view === 'report') requests.push(api(reportPath(runId, analysisId)));
  const [detail, report] = await Promise.allSettled(requests);
  if (version !== state.readVersion) return;
  if (detail.status === 'fulfilled') {
    state.detail = detail.value;
    state.detailError = '';
    if (detail.value.run) {
      const id = String(detail.value.run.id);
      state.runs = sortRuns([detail.value.run, ...state.runs.filter((run) => String(run.id) !== id)]);
    }
  } else {
    state.detailError = messageFor(detail.reason);
  }
  if (report) {
    if (report.status === 'fulfilled') {
      state.report = report.value.report || null;
      state.reportError = '';
    } else state.reportError = messageFor(report.reason);
  }
  state.loading = false;
  render();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(state.pollTimer);
  if (!state.ready || document.hidden || state.mutationBusy || state.creationBusy || state.refreshing) return;
  const versions = list(state.detail?.analyses);
  const active = state.runs.some((run) => fresh(run.state) || fresh(run.analysis_state)) || versions.some((item) => fresh(item.state));
  const isWaiting = (status) => status === 'waiting_quota' || status === 'waiting_input';
  const waiting = state.runs.some((run) => isWaiting(run.state) || isWaiting(run.analysis_state)) || versions.some((item) => isWaiting(item.state));
  if (active || waiting) state.pollTimer = setTimeout(refreshRuns, active ? 1600 : 30000);
}

async function refreshRuns(manual = false) {
  if (!state.ready || state.mutationBusy || state.creationBusy) return;
  if (state.refreshing) {
    state.refreshAgain ||= manual;
    return;
  }
  const version = state.writeVersion;
  clearTimeout(state.pollTimer);
  state.refreshing = true;
  $('refresh-runs').disabled = true;
  try {
    const result = await api('/api/runs');
    if (version !== state.writeVersion) return;
    state.runs = sortRuns(result.runs);
    if (!state.runId && state.runs.length) applyRoute();
    if (manual || state.view !== 'settings') await refreshSelection();
  } catch (error) {
    if (manual) flash(messageFor(error), 'error');
  } finally {
    state.refreshing = false;
    render();
    if (state.refreshAgain) {
      state.refreshAgain = false;
      await refreshRuns(true);
    } else schedulePoll();
  }
}

function renderWhen(id, data, create) {
  const target = $(id);
  const key = JSON.stringify(data);
  if (renderKeys.get(id) === key) return;
  renderKeys.set(id, key);
  const active = document.activeElement;
  const focusKey = target.contains(active) ? active.dataset.focusKey : '';
  const expanded = new Set([...target.querySelectorAll('details[open][data-focus-key]')].map((details) => details.dataset.focusKey));
  const filters = new Map([...target.querySelectorAll('select[data-filter]')].map((select) => [select.name, select.value]));
  target.replaceChildren(create());
  for (const entry of target.querySelectorAll('[data-focus-key]')) {
    if (entry.dataset.focusKey === focusKey) entry.focus({ preventScroll: true });
    if (entry.tagName === 'DETAILS' && expanded.has(entry.dataset.focusKey)) entry.open = true;
  }
  for (const entry of target.querySelectorAll('select[data-filter]')) {
    if (filters.has(entry.name)) {
      entry.value = filters.get(entry.name);
      if (entry.value) entry.dispatchEvent(new Event('change'));
    }
  }
}

function render() {
  const connected = Boolean(state.connection?.available);
  const status = $('connection-status');
  status.dataset.state = connected ? 'connected' : state.connection ? 'waiting' : 'disconnected';
  status.lastChild.textContent = connected ? '知乎已连接' : state.connection ? '知乎凭证待验证' : state.bootError ? '本地服务不可用' : state.ready ? '未连接知乎' : '正在连接本地服务';
  $('top-new').disabled = !state.ready;
  $('start-demo').disabled = !state.ready || state.creationBusy;
  $('start-real').disabled = !state.ready || !connected || state.creationBusy;
  $('go-connect').hidden = !state.ready || connected;
  $('refresh-runs').disabled = !state.ready || state.refreshing;
  $('run-form-hint').textContent = !connected ? '连接知乎后可导入自己的创作，也可直接运行演示。' : state.config ? '导入后将使用已保存的模型设置分析。' : '可先导入正文，保存推理设置后再分析。';
  const needsOriginal = Boolean(state.reauthorizeId || state.connection && !connected);
  $('connect').disabled = !state.ready || state.connectionBusy;
  $('connect').className = `button ${needsOriginal ? 'secondary' : 'primary'}`;
  $('connect').textContent = state.connectionBusy ? '正在处理…' : state.connection || needsOriginal ? '验证并连接新凭证' : '验证并连接';
  $('reauthorize').hidden = !needsOriginal;
  $('reauthorize').disabled = !needsOriginal || state.connectionBusy;
  $('clear-connection').hidden = !state.connection;
  $('clear-connection').disabled = state.connectionBusy;
  $('credential-state').textContent = state.reauthorizeId ? '请提供所选任务使用的原凭证。' : connected ? (state.connection.remember ? '已连接知乎 · 已在本机记住' : '已连接知乎 · 本次应用运行期间有效') : state.connection ? '连接需要重新验证。若要继续旧任务，请提交该任务使用的原凭证。' : '当前未连接知乎。';
  $('save-config').disabled = !state.ready || state.configBusy;
  $('test-config').disabled = !state.ready || state.configBusy;
  updateModelHints();
  $('clear-model').hidden = !state.config;
  $('clear-model').disabled = state.configBusy;
  if (state.view === 'tasks') {
    $('history-summary').textContent = state.runs.length ? `共 ${formatCount(state.runs.length)} 次导入` : '查看每次导入的范围与状态。';
    $('task-overview').hidden = !state.runId;
    if (state.runId) renderWhen('task-overview', [currentRun(), state.detail, state.detailError, state.loading, state.config?.id, state.connection?.available, state.mutationBusy], renderTaskOverview);
    renderWhen('task-list', [state.runs, state.runId, state.ready, state.bootError], renderTaskList);
    $('task-works').hidden = !state.runId;
    if (state.runId) renderWhen('task-works', [currentRun(), state.detail, state.loading], renderTaskWorks);
  }
  if (state.view === 'report') {
    $('report-content').setAttribute('aria-busy', String(!state.ready && !state.bootError || state.loading));
    renderWhen('report-content', [state.ready, state.bootError, state.runId, state.analysisId, state.loading, state.detail, state.detailError, state.reportError, state.report, currentRun(), state.creationBusy, state.exportingImage, connected], renderReport);
  }
  if (state.bootError && state.view !== 'report') flash(state.bootError, 'error');
}

function actionDialog(title, description, confirmLabel, destructive = false) {
  const dialog = $('action-dialog');
  dialog.returnValue = '';
  $('action-title').textContent = title;
  $('action-description').textContent = description;
  $('action-confirm').textContent = confirmLabel;
  $('action-confirm').className = `button ${destructive ? 'danger' : 'primary'}`;
  dialog.showModal();
  return new Promise((resolve) => dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), { once: true }));
}

function endpointHost(value) {
  try { return new URL(value).hostname.toLowerCase().replace(/\.$/, ''); } catch { return ''; }
}

function isRemote(value) {
  const host = endpointHost(value);
  return Boolean(host) && host !== 'localhost' && host !== '[::1]' && !/^127(?:\.\d{1,3}){3}$/.test(host);
}

function remoteConsent(config) {
  const billing = config.provider === 'zhida' ? '\n请求使用本次导入关联的知乎账号。直答按次计量，免费额度用完后可能从知乎账户余额扣费。' : '';
  return actionDialog('将创作发送到远程模型？', `接收地址：${config.base_url}\n模型：${config.model}\n逐篇分析会发送所需的作品正文。综合分析会发送相关摘要、引用和发布日期。${billing}`, '同意并继续');
}

function frameworkName(id) {
  if (!id || id === 'auto') return '智能匹配';
  return state.frameworks.find((fw) => fw.id === id)?.name || id;
}

function populateFrameworks() {
  const select = $('run-framework');
  if (!select) return;
  const previous = select.value || 'auto';
  select.replaceChildren();
  const autoOpt = node('option', '', '智能匹配内容趋势（推荐）');
  autoOpt.value = 'auto';
  select.append(autoOpt);
  for (const fw of state.frameworks) {
    const opt = node('option', '', `${fw.name} · ${fw.tagline}`);
    opt.value = fw.id;
    select.append(opt);
  }
  select.value = [...select.options].some((opt) => opt.value === previous) ? previous : 'auto';
  updateFrameworkHint();
}

function updateFrameworkHint() {
  const select = $('run-framework');
  const hint = $('run-framework-hint');
  if (!select || !hint) return;
  const chosen = state.frameworks.find((fw) => fw.id === select.value);
  hint.textContent = chosen
    ? `${chosen.audience}`
    : '系统会根据这一年的主题演变与写作形态，自动挑选最契合的温暖长文框架。';
}

async function startRun(mode, origin) {
  if (!state.ready || state.creationBusy || state.mutationBusy || (mode === 'real' && !state.connection?.available)) return;
  const formData = new FormData($('run-form'));
  const selectedRange = formData.get('range');
  const range = origin === 'intro' ? 'year_to_date' : selectedRange;
  const frameworkId = origin === 'intro' ? 'auto' : (String(formData.get('framework_id') || 'auto'));
  const needsConsent = mode === 'real' && isRemote(state.config?.base_url);
  if (needsConsent && !await remoteConsent(state.config)) return;
  const body = { mode, range, framework_id: frameworkId, remote_consent: needsConsent };
  const signature = JSON.stringify([body, mode === 'real' ? state.connection?.id : '', mode === 'real' ? state.config?.id : '']);
  const key = state.lastCreate?.signature === signature ? state.lastCreate.key : crypto.randomUUID();
  state.lastCreate = { signature, key };
  state.creationBusy = true;
  state.writeVersion += 1;
  state.readVersion += 1;
  flash('');
  notice($('run-form-message'), '');
  render();
  try {
    const { run } = await api('/api/runs', { method: 'POST', body, idempotencyKey: key });
    if (!run?.id) throw new Error('本地服务未返回任务编号。');
    state.lastCreate = null;
    state.runs = sortRuns([run, ...state.runs.filter((item) => item.id !== run.id)]);
    if ($('new-run-dialog')?.open) $('new-run-dialog').close();
    visit('report', String(run.id));
  } catch (error) {
    if (error.status >= 400 && error.status < 500) state.lastCreate = null;
    if (origin === 'intro') flash(messageFor(error), 'error');
    else notice($('run-form-message'), messageFor(error), 'error');
  } finally {
    state.creationBusy = false;
    render();
    schedulePoll();
  }
}

async function connect(useOld) {
  const form = $('connection-form');
  if (!state.ready || state.connectionBusy || !form.reportValidity()) return;
  const secret = $('secret').value.trim();
  if (!secret) {
    notice($('connection-message'), '请输入 Access Secret。', 'error');
    $('secret').focus();
    return;
  }
  const connectionId = state.reauthorizeId || state.connection?.id;
  if (useOld && !connectionId) return;
  const path = useOld ? `${connectionPath(connectionId)}/reauthorize` : '/api/connections';
  const remember = $('remember').checked;
  $('secret').value = '';
  state.connectionBusy = true;
  notice($('connection-message'), '正在验证知乎连接…');
  render();
  try {
    const { connection } = await api(path, { method: 'POST', body: { secret, remember } });
    state.connection = connection;
    state.reauthorizeId = '';
    notice($('connection-message'), useOld ? '原凭证已验证。可到任务页查看导入进度。' : '知乎连接已验证。可以导入公开创作。', 'success');
    refreshRuns();
  } catch (error) {
    notice($('connection-message'), messageFor(error), 'error');
  } finally {
    state.connectionBusy = false;
    render();
  }
}

async function clearConnection() {
  if (!state.connection || state.connectionBusy) return;
  if (!await actionDialog('清除本机知乎凭证？', '清除后需要重新提供凭证才能导入。现有任务与报告仍可查看。', '清除凭证', true)) return;
  state.connectionBusy = true;
  notice($('connection-message'), '');
  render();
  try {
    await api(connectionPath(state.connection.id), { method: 'DELETE' });
    state.connection = null;
    state.reauthorizeId = '';
    $('secret').value = '';
    $('remember').checked = false;
    notice($('connection-message'), '已清除本机知乎凭证。', 'success');
  } catch (error) {
    notice($('connection-message'), messageFor(error), 'error');
  } finally {
    state.connectionBusy = false;
    render();
  }
}

function updateModelHints() {
  const fields = $('config-form').elements;
  const zhida = fields.provider.value === 'zhida';
  $('custom-model-fields').hidden = zhida;
  $('custom-model-fields').disabled = zhida;
  $('zhida-hint').hidden = !zhida;
  const unusable = !state.ready || state.configBusy || (zhida && !state.connection?.available);
  $('save-config').disabled = unusable;
  $('test-config').disabled = unusable;
  if (zhida) {
    $('model-test-hint').textContent = state.connection?.available ? '测试会向知乎发送一段内置文本，成功时计入一次直答请求。' : '请先在上方连接知乎。';
    return;
  }
  const address = fields.base_url.value.trim();
  const saved = state.config?.provider === 'custom' ? state.config.base_url?.replace(/\/+$/, '') : '';
  const stillSaved = state.config?.has_key && saved === address.replace(/\/+$/, '');
  $('key-hint').textContent = stillSaved ? '该地址已有 API Key，留空会沿用已保存的密钥。' : '使用本机服务时可留空。';
  $('model-test-hint').textContent = '测试发送一段内置文本，用于检查连接和输出格式。';
}

function populateConfig() {
  if (state.config) {
    const fields = $('config-form').elements;
    fields.provider.value = state.config.provider || 'custom';
    if (fields.provider.value === 'custom') {
      fields.base_url.value = state.config.base_url;
      fields.model.value = state.config.model;
    }
    fields.timeout.value = state.config.timeout;
    fields.concurrency.value = state.config.concurrency;
  }
  updateModelHints();
}

async function submitConfig(test) {
  const form = $('config-form');
  if (!state.ready || state.configBusy || !form.reportValidity()) return;
  const data = new FormData(form);
  const body = { provider: data.get('provider'), timeout: Number(data.get('timeout')), concurrency: Number(data.get('concurrency')) };
  const zhida = body.provider === 'zhida';
  let testAddress = 'https://developer.zhihu.com/v1';
  if (!zhida) {
    for (const key of ['base_url', 'model', 'api_key']) body[key] = String(data.get(key)).trim();
    if (!test) body.remember_key = data.has('remember_key');
    testAddress = body.base_url;
  }
  const testNote = zhida ? '测试成功会计入一次直答请求。' : '使用该模型服务的 API Key 鉴权。';
  if (test && isRemote(testAddress) && !await actionDialog('测试远程模型？', `接收地址：${testAddress}\n测试仅发送内置测试文本。${testNote}`, '开始测试')) return;
  state.configBusy = true;
  notice($('config-message'), test ? '正在测试模型连接与输出格式…' : '正在保存推理设置…');
  render();
  try {
    if (test) {
      await api('/api/inference-config/test', { method: 'POST', body });
      notice($('config-message'), '测试通过，可以直接保存这组设置。', 'success');
    } else {
      const result = await api('/api/inference-config', { method: 'PUT', body });
      state.config = result.config;
      form.elements.api_key.value = '';
      populateConfig();
      notice($('config-message'), zhida ? '已启用知乎直答，可在导入任务中开始分析。' : `已保存推理模型 ${state.config.model}。`, 'success');
    }
  } catch (error) {
    notice($('config-message'), messageFor(error), 'error');
  } finally {
    state.configBusy = false;
    render();
  }
}

async function clearModel() {
  if (!state.config || state.configBusy) return;
  const confirmed = await actionDialog('清除推理设置与密钥？', '应用将移除当前推理设置和本机保存的模型密钥。正在执行的分析可能暂停，已生成的报告仍可查看。', '确认清除', true);
  if (!confirmed) return;
  state.configBusy = true;
  notice($('config-message'), '');
  render();
  try {
    await api('/api/inference-config', { method: 'DELETE' });
    state.config = null;
    $('config-form').reset();
    updateModelHints();
    notice($('config-message'), '已清除推理设置与密钥。', 'success');
    refreshRuns();
  } catch (error) {
    notice($('config-message'), messageFor(error), 'error');
  } finally {
    state.configBusy = false;
    render();
  }
}

function tokenStatsText(run) {
  if (run.mode === 'demo') return 'Token：离线演示（0）';
  const current = count(run.used_tokens);
  const total = count(run.total_tokens);
  const versions = count(run.analysis_count);
  if (!versions) return 'Token：尚未分析';
  const base = `本次 ${formatCount(current)} Token`;
  if (versions > 1 && total > current) return `${base} · 累计 ${formatCount(total)}（${formatCount(versions)} 版）`;
  return base;
}

function cacheStatsNode(run) {
  const cache = run.cache || {};
  const total = count(cache.total_jobs);
  const hits = count(cache.hit_jobs);
  const workHits = count(cache.work_hits);
  const workTotal = count(cache.work_total);
  const groupHits = count(cache.group_hits);
  const groupTotal = count(cache.group_total);
  if (run.mode === 'demo') return node('span', 'stat-chip muted', '缓存：离线演示');
  if (!total) return node('span', 'stat-chip muted', '缓存：暂无记录');
  const pct = Math.round((hits / total) * 100);
  const parts = [];
  if (workTotal) parts.push(`作品 ${formatCount(workHits)}/${formatCount(workTotal)}`);
  if (groupTotal) parts.push(`分组 ${formatCount(groupHits)}/${formatCount(groupTotal)}`);
  const detail = parts.length ? `（${parts.join(' · ')}）` : '';
  if (hits > 0) {
    return node('span', 'stat-chip hit', `缓存命中 ${pct}%${detail}`);
  }
  return node('span', 'stat-chip miss', `缓存未命中 0/${formatCount(total)}${detail}`);
}

function renderTaskList() {
  if (!state.ready) return empty(state.bootError ? '暂时无法打开历史任务' : '正在读取任务', state.bootError || '请稍候。', state.bootError ? button('重试', 'secondary', loadBootstrap) : null);
  if (!state.runs.length) return empty('还没有导入任务', '创建一次导入，或先运行演示查看报告示例。', button('新建导入', 'secondary small', goToNew));
  const history = node('div', 'task-list');
  for (const run of state.runs) {
    const id = String(run.id);
    const meta = node('div', 'task-stats',
      node('span', 'stat-chip', tokenStatsText(run)),
      cacheStatsNode(run));
    const row = node('article', 'task-row surface',
      node('div', 'task-row-main',
        node('div', 'task-row-title', node('h3', '', runLabel(run)), node('div', 'pills', pill(run.state, '导入 · '), pill(run.analysis_state, '分析 · '))),
        node('p', '', `${rangeDate(run)} · 已分析 ${formatCount(run.analyzed)} / 已发现 ${formatCount(run.discovered)}`),
        meta),
      node('div', 'form-actions',
        button(id === state.runId ? '当前查看' : '查看作品', 'secondary small', () => {
          navigate('tasks', id);
          $('task-works').scrollIntoView({ block: 'start', behavior: 'smooth' });
        }, `task-${id}`),
        button('查看报告', 'quiet small', () => visit('report', id), `report-${id}`)));
    row.dataset.selected = String(id === state.runId);
    history.append(row);
  }
  return history;
}

async function mutate(path, success, { method = 'POST', body, onSuccess, confirmation } = {}) {
  if (state.mutationBusy || state.creationBusy) return;
  if (confirmation && !await actionDialog(...confirmation)) return;
  state.mutationBusy = true;
  state.writeVersion += 1;
  state.readVersion += 1;
  clearTimeout(state.pollTimer);
  flash('');
  render();
  try {
    const result = await api(path, { method, body });
    if (onSuccess) onSuccess(result);
    flash(success, 'success');
  } catch (error) {
    flash(messageFor(error), 'error');
  } finally {
    state.mutationBusy = false;
    await refreshRuns(true);
    if (!$('global-message').hidden && !$('work-dialog').open) $('global-message').scrollIntoView({ block: 'nearest' });
    render();
    schedulePoll();
  }
}

function mutationButton(label, key, action, style = 'secondary small') {
  const control = button(label, style, action, key);
  control.disabled = state.mutationBusy;
  return control;
}

function statusActions(status, path, stage, key) {
  const actions = node('div', 'form-actions');
  if (fresh(status) || ['waiting_quota', 'waiting_input'].includes(status)) {
    actions.append(mutationButton(`暂停${stage}`, `${key}-pause`, () => mutate(`${path}/pause`, `已暂停${stage}。`)));
  }
  if (canResume(status)) actions.append(mutationButton(`继续${stage}`, `${key}-resume`, () => mutate(`${path}/resume`, `已提交${stage}续跑。`), 'primary small'));
  if (canCancel(status)) actions.append(mutationButton(`取消${stage}`, `${key}-cancel`, () => mutate(`${path}/cancel`, `已取消${stage}。`, {
    confirmation: [`取消${stage}？`, `取消会停止这次${stage}。已经取得的资料和可用报告仍可查看。`, `取消${stage}`, true],
  }), 'quiet small danger-text'));
  return actions.childElementCount ? actions : null;
}

function removeRun(run) {
  const id = String(run.id);
  return mutate(runPath(id), '已删除导入及其报告。', {
    method: 'DELETE',
    confirmation: ['删除这次导入？', `将删除「${runLabel(run)}」关联的作品、分析和报告。此操作无法撤销。`, '确认删除', true],
    onSuccess: () => {
      state.runs = state.runs.filter((item) => String(item.id) !== id);
      if (state.runId === id) navigate('tasks', defaultRun('tasks'), '', true);
    },
  });
}

async function newAnalysis(run, frameworkId = 'auto') {
  if (run.mode !== 'demo' && !state.config) {
    visit('settings');
    $('config-form').elements.base_url.focus();
    return;
  }
  const needsConsent = run.mode !== 'demo' && isRemote(state.config?.base_url);
  if (needsConsent && !await remoteConsent(state.config)) return;
  await mutate(`${runPath(run.id)}/analyses`, '已创建新的分析版本。', {
    body: { remote_consent: needsConsent, framework_id: frameworkId || 'auto' },
  });
}

function reauthorizeFromTask(run, connectionId) {
  state.reauthorizeId = connectionId ? String(connectionId) : '';
  visit('settings');
  render();
  notice($('connection-message'), `请提交「${runLabel(run)}」使用的原凭证。`);
  $('secret').focus();
}

function currentAnalysis(run) { return list(state.detail?.analyses).find((item) => String(item.id) === String(run.analysis_id)); }

function retryWork(run, analysisId, workId) {
  return mutate(`${analysisPath(run.id, analysisId)}/resume`, '已提交该作品的重试。', { body: { work_id: workId } });
}

function renderTaskOverview() {
  const run = currentRun();
  if (!run) return empty(state.loading ? '正在读取任务' : '未找到任务', state.detailError || '请从历史任务选择一个导入。');
  const active = currentAnalysis(run);
  const canAnalyze = count(run.fetched) > 0 && !fresh(run.analysis_state);
  let frameworkSelect = null;
  if (canAnalyze && state.frameworks.length) {
    frameworkSelect = node('select', 'filter-select');
    frameworkSelect.name = 'detail-framework';
    frameworkSelect.dataset.filter = 'true';
    frameworkSelect.dataset.focusKey = 'detail-framework';
    frameworkSelect.setAttribute('aria-label', '选择年终总结框架');
    const autoOpt = node('option', '', '框架：智能匹配');
    autoOpt.value = 'auto';
    frameworkSelect.append(autoOpt);
    for (const fw of state.frameworks) {
      const opt = node('option', '', `框架：${fw.name}`);
      opt.value = fw.id;
      frameworkSelect.append(opt);
    }
  }
  const actions = node('div', 'form-actions',
    button('查看报告', 'secondary small', () => visit('report', String(run.id)), 'detail-report'),
    frameworkSelect,
    canAnalyze ? mutationButton(run.mode !== 'demo' && !state.config ? '配置推理模型' : run.analysis_id ? '重新分析' : '开始分析', 'new-analysis', () => newAnalysis(run, frameworkSelect?.value || 'auto'), 'primary small') : null,
    mutationButton('删除任务', 'delete-run', () => removeRun(run), 'quiet small danger-text'));

  // Only show pause/resume/cancel or credential/model recovery controls when needed
  const syncControls = statusActions(run.state, runPath(run.id), '导入', 'sync');
  const analysisControls = run.analysis_id ? statusActions(run.analysis_state, analysisPath(run.id, run.analysis_id), '分析', 'analysis') : null;
  const recovery = node('div', 'form-actions');
  if (run.state === 'waiting_credential') recovery.append(button('验证原凭证', 'secondary small', () => reauthorizeFromTask(run, run.connection_id)));
  if (run.analysis_state === 'waiting_model') recovery.append(button('检查推理设置', 'secondary small', () => visit('settings')));
  const errorText = state.detailError || (text(active?.error) ? active.error : (text(run.error) ? run.error : ''));

  return node('section', 'surface section-panel task-overview-card',
    node('div', 'task-overview-head',
      node('div', '',
        node('div', 'pills', node('h2', '', runLabel(run)), pill(run.state, '导入 · '), pill(run.analysis_state, '分析 · ')),
        node('p', 'field-hint', `${rangeDate(run)} · 共 ${formatCount(run.discovered)} 篇作品`),
        node('div', 'task-stats', node('span', 'stat-chip', tokenStatsText(run)), cacheStatsNode(run))),
      actions),
    errorText ? feedback(errorText, 'error') : null,
    syncControls,
    analysisControls,
    recovery.childElementCount ? recovery : null);
}

function renderTaskWorks() {
  const run = currentRun();
  if (!run) return null;
  if (!state.detail?.works) {
    return state.loading ? empty('正在读取作品清单', '请稍候。', null, 'h3') : null;
  }
  return renderWorks(run, state.detail.works);
}

function heroArt() {
  const art = node('div', 'hero-art', node('div', 'art-bars', ...Array.from({ length: 6 }, () => node('i', ''))));
  art.setAttribute('aria-hidden', 'true');
  return art;
}

function renderIntro() {
  const demo = button('运行演示 →', 'primary', () => startRun('demo', 'intro'), 'run-demo');
  demo.disabled = state.creationBusy;
  if (state.creationBusy) demo.textContent = '正在创建演示…';
  const steps = [
    ['连接知乎', '通过开放平台获取 Access Secret。'],
    ['导入作品', '选择今年以来或近一年。'],
    ['阅读回顾', '在原文的细节里重读这段创作。'],
  ];
  return node('div', '',
    node('section', 'hero', node('div', 'hero-copy',
      node('h1', '', '知乎创作回顾'),
      node('p', 'hero-lead', '重读写过的回答和文章，看看哪些想法一路变了，哪些细节还值得再看一眼。'),
      node('div', 'form-actions hero-actions', demo, state.connection?.available ? button('新建导入', 'secondary', goToNew) : button('连接我的知乎', 'secondary', () => visit('settings')))), heroArt()),
    node('section', 'section-spaced', sectionHeading('开始回顾'), node('div', 'intro-steps', ...steps.map(([title, description], index) =>
      node('article', 'intro-step surface', node('span', 'step-mark', String(index + 1)), node('div', '', node('h3', '', title), node('p', '', description)))))));
}

function reportToolbar(run, madeReport) {
  const analyses = list(state.detail?.analyses);
  const tools = node('div', 'report-tools');
  if (analyses.length > 1) {
    const select = node('select', 'filter-select');
    select.dataset.focusKey = 'analysis-choice';
    const automatic = node('option', '', '当前版本');
    automatic.value = '';
    select.append(automatic);
    for (const item of analyses) {
      const fwLabel = item.framework_id && item.framework_id !== 'auto' ? ` · ${frameworkName(item.framework_id)}` : '';
      const option = node('option', '', `${item.model || '分析'}${fwLabel} · ${formatDate(item.created_at, true)}`);
      option.value = String(item.id);
      select.append(option);
    }
    select.value = state.analysisId;
    select.addEventListener('change', () => navigate('report', String(run.id), select.value));
    tools.append(node('label', '', '分析版本', select));
  }
  if (madeReport) {
    const exportImg = button(state.exportingImage ? '正在导出…' : '导出', 'primary small', () => exportReportImage(run, state.report), 'export-image');
    exportImg.disabled = state.exportingImage;
    tools.append(exportImg);
    const exportLink = link('下载 HTML', reportPath(run.id, state.analysisId, true), 'button secondary small');
    exportLink.download = '';
    tools.append(exportLink);
  }
  tools.append(button('任务详情', 'secondary small', () => visit('tasks', String(run.id)), 'report-task'));
  const selected = analyses.find((item) => String(item.id) === state.analysisId);
  return node('div', 'report-toolbar', node('div', 'report-identity', node('strong', '', runLabel(run)), pill(selected?.state || run.analysis_state)), tools);
}

function renderReportPending(run) {
  const selected = list(state.detail?.analyses).find((item) => String(item.id) === state.analysisId);
  const status = selected?.state || run.analysis_state;
  let heading = '报告尚未生成';
  let description = '打开任务详情，查看进度、处理问题或开始分析。';
  if (fresh(status) || fresh(run.state) || status === 'waiting_input') {
    heading = run.mode === 'demo' ? '正在生成演示报告' : '正在整理创作';
    description = '任务已提交，进度会自动更新。';
  } else if (status === 'idle' && count(run.fetched)) {
    description = '正文已保存。请在任务详情中选择开始分析。';
  } else if (status === 'complete') {
    heading = '暂无可读的回顾';
    description = '这次导入没有生成可引用原文的回顾。';
  }
  return node('div', '', reportToolbar(run, false), empty(heading, description,
    button('查看任务详情', 'primary', () => visit('tasks', String(run.id)))));
}

function findingNode(finding, run, workById) {
  const observation = text(finding) || text(finding?.text);
  if (!observation) return null;
  const refs = node('div', 'ref-list');
  for (const reference of list(finding?.refs)) {
    if (!reference.work_id) continue;
    const work = workById.get(String(reference.work_id));
    const id = reference.paragraph;
    const label = work?.title || '引用作品';
    const control = node('button', 'ref-link', id === undefined || id === null ? label : `${label} · ${id}`);
    control.type = 'button';
    control.addEventListener('click', () => openWork(run.id, reference.work_id, id, state.analysisId || run.analysis_id));
    refs.append(control);
  }
  return node('article', 'finding', node('p', 'finding-text', observation), refs.childElementCount ? refs : null);
}

function selectFilter(name, options, change) {
  const select = node('select', 'filter-select');
  select.name = name;
  select.dataset.filter = 'true';
  select.dataset.focusKey = `filter-${name}`;
  for (const [value, label] of options) {
    const option = node('option', '', label);
    option.value = value;
    select.append(option);
  }
  select.addEventListener('change', change);
  return select;
}

function renderWorkCard(run, work) {
  const open = node('button', 'work-open', work.title || '未命名作品');
  open.type = 'button';
  open.addEventListener('click', () => openWork(run.id, work.id, undefined, state.analysisId || run.analysis_id));
  const needsFetch = work.fetch_state && !['complete', 'idle'].includes(work.fetch_state);
  const needsAnalysis = work.analysis_state && !['complete', 'idle'].includes(work.analysis_state);
  const counter = [['赞同', work.likes], ['评论', work.comments], ['收藏', work.favorites]].filter(([, value]) => typeof value === 'number');
  return node('article', 'surface work-card',
    node('div', 'work-meta', `${workKind(work.kind)} · ${formatDate(work.created_at)}`, needsFetch ? pill(work.fetch_state, '正文 · ') : null, needsAnalysis ? pill(work.analysis_state, '分析 · ') : null),
    node('h3', '', open),
    text(work.summary) ? node('p', '', work.summary) : null,
    text(work.error) ? feedback(work.error, 'error') : null,
    list(work.topics).length ? node('div', 'pills', ...list(work.topics).map((item) => node('span', 'pill', text(item))).filter((item) => item.textContent)) : null,
    counter.length ? node('div', 'work-meta', counter.map(([label, value]) => `${label} ${formatCount(value)}`).join(' · ')) : null,
    run.mode !== 'demo' ? node('div', 'form-actions', onlineLink('查看知乎原文 ↗', work.url)) : null);
}

function renderWorks(run, works) {
  const filters = node('div', 'works-heading-actions');
  const container = node('div', 'works-grid');
  const footer = node('div', 'form-actions');
  const status = node('p', 'works-count');
  const failure = (work) => ['failed', 'partial', 'unavailable'].includes(work.fetch_state) || ['failed', 'partial'].includes(work.analysis_state);
  const initial = 12;
  let visible = initial;
  const kind = selectFilter('work-kind', [['all', '全部类型'], ['answer', '回答'], ['article', '文章'], ['failed', '有失败记录']], reset);
  const order = selectFilter('work-order', [['recent', '最新发布'], ['old', '最早发布'], ['likes', '赞同最多']], reset);
  kind.setAttribute('aria-label', '筛选作品类型或状态');
  order.setAttribute('aria-label', '排序作品');
  filters.append(kind, order);
  function reset() { visible = initial; update(); }
  function update() {
    const selected = works.filter((work) => kind.value === 'all' || (kind.value === 'failed' ? failure(work) : work.kind === kind.value));
    selected.sort((a, b) => {
      if (order.value === 'old') return (a.created_at || 0) - (b.created_at || 0);
      if (order.value === 'likes') return (b.likes || 0) - (a.likes || 0) || (b.created_at || 0) - (a.created_at || 0);
      return (b.created_at || 0) - (a.created_at || 0);
    });
    container.replaceChildren(...selected.slice(0, visible).map((work) => renderWorkCard(run, work)));
    status.textContent = !selected.length ? '没有符合条件的作品。' : `显示 ${formatCount(Math.min(visible, selected.length))} / ${formatCount(selected.length)} 篇`;
    footer.replaceChildren();
    if (selected.length > visible) footer.append(button('显示更多作品', 'secondary small', () => {
      const previous = visible;
      visible += initial;
      update();
      container.children[previous]?.querySelector('button')?.focus({ preventScroll: true });
    }));
    footer.hidden = !footer.childElementCount;
  }
  update();
  return node('section', 'section-spaced', sectionHeading('作品清单', '', works.length ? filters : null),
    works.length ? container : empty('此范围内没有作品', '换一个时间范围可以发起新的导入。', button('新建导入', 'secondary small', goToNew), 'h3'), works.length ? status : null, footer);
}

function renderReport() {
  if (state.bootError) return empty('工作区暂时不可用', state.bootError, button('重新连接', 'primary', loadBootstrap), 'h1');
  if (!state.ready) return empty('正在打开工作区', '正在读取本地任务与报告。', null, 'h1');
  if (!state.runId) return renderIntro();
  const run = currentRun();
  if (!run) return empty(state.loading ? '正在读取报告' : '找不到这份报告', state.detailError || '请从历史任务选择一次导入。', state.loading ? null : button('查看历史任务', 'secondary', () => visit('tasks', defaultRun('tasks'))), 'h1');
  if (state.loading && !state.report) return node('div', '', reportToolbar(run, false), empty('正在读取报告', '正在加载所选分析版本。', null, 'h1'));
  const report = state.report;
  if (!report) {
    if (state.reportError) return node('div', '', reportToolbar(run, false), empty('无法读取报告', state.reportError, button('重试', 'secondary', refreshSelection), 'h1'));
    return renderReportPending(run);
  }
  const workById = new Map(list(report.works).map((work) => [String(work.id), work]));
  const analysisId = report.analysis_id || state.analysisId || run.analysis_id;
  const sources = new Map();
  let citationCounter = 0;

  function citedParagraph(item) {
    const body = text(item) || text(item?.text);
    if (!body) return null;
    const paragraph = node('p', '', body);
    const cited = new Set();
    const index = citationCounter++;
    for (const ref of list(item?.refs)) {
      const id = String(ref.work_id);
      const work = workById.get(id);
      if (!work) continue;
      if (!sources.has(id)) sources.set(id, { work, number: sources.size + 1, paragraphs: new Set() });
      const source = sources.get(id);
      if (ref.paragraph) source.paragraphs.add(ref.paragraph);
      if (cited.has(id)) continue;
      cited.add(id);
      const control = button(`[${source.number}]`, 'article-citation', () => openWork(run.id, id, ref.paragraph, analysisId), `citation-${index}-${source.number}`);
      control.setAttribute('aria-label', `查看原文《${work.title || '未命名作品'}》${ref.paragraph ? `的段落 ${ref.paragraph}` : ''}`);
      paragraph.append(node('sup', '', control));
    }
    return paragraph;
  }

  const sections = list(report.sections);
  const preface = list(report.preface);
  const epilogue = list(report.epilogue);
  const isLongform = Boolean(sections.length || preface.length || epilogue.length);

  const proseChildren = [];
  if (isLongform) {
    const prefaceNodes = preface.map(citedParagraph).filter(Boolean);
    if (prefaceNodes.length) {
      proseChildren.push(node('section', 'article-preface', ...prefaceNodes));
    }
    for (const sec of sections) {
      const bodyNodes = list(sec?.paragraphs).map(citedParagraph).filter(Boolean);
      if (!bodyNodes.length) continue;
      proseChildren.push(node('section', 'article-chapter',
        text(sec.kicker) ? node('p', 'chapter-kicker', sec.kicker) : null,
        text(sec.heading) ? node('h2', '', sec.heading) : null,
        text(sec.lead) ? node('p', 'chapter-lead', sec.lead) : null,
        ...bodyNodes,
        text(sec.highlight) ? node('blockquote', 'chapter-highlight', sec.highlight) : null));
    }
    const epilogueNodes = epilogue.map(citedParagraph).filter(Boolean);
    if (epilogueNodes.length) {
      proseChildren.push(node('section', 'article-epilogue',
        node('p', 'chapter-kicker', '终章 · 写给明年'),
        ...epilogueNodes));
    }
  } else {
    proseChildren.push(...list(report.overview).map(citedParagraph).filter(Boolean));
  }

  if (!proseChildren.length) return renderReportPending(run);
  const notes = node('details', 'article-sources', node('summary', '', `原文出处（${formatCount(sources.size)} 篇）`));
  notes.dataset.focusKey = 'article-sources';
  if (sources.size) notes.append(node('ol', '', ...Array.from(sources.values(), ({ work, paragraphs }) =>
    node('li', '', button(work.title || '未命名作品', 'article-source-title',
      () => openWork(run.id, work.id, paragraphs.values().next().value, analysisId)),
      paragraphs.size > 1 ? node('div', 'ref-list', ...Array.from(paragraphs, (id) =>
        button(id, 'ref-link', () => openWork(run.id, work.id, id, analysisId)))) : null))));

  const framework = report.framework;
  const keywords = list(report.keywords).filter((kw) => text(kw));
  const charCount = count(report.char_count) || list(report.overview).reduce((sum, item) => sum + text(item?.text || item).length, 0);
  const metaItems = [];
  if (framework?.name) metaItems.push(node('span', 'article-badge', `年度框架 · ${framework.name}`));
  if (report.mode === 'demo') metaItems.push(node('span', 'article-sample-tag', '样例数据'));
  if (isLongform && charCount) metaItems.push(node('span', 'article-length', `${rangeDate(run)} · 约 ${formatCount(charCount)} 字`));

  const cleanReason = text(framework?.reason) && text(framework?.id) && text(framework?.name)
    ? text(framework.reason).replaceAll(framework.id, `「${framework.name}」`)
    : text(framework?.reason);
  const trendCard = text(report.trend_summary)
    ? node('aside', 'article-trend-card',
      node('strong', '', '年度内容趋势'),
      node('p', '', report.trend_summary),
      cleanReason ? node('small', '', cleanReason) : null)
    : null;

  return node('div', '', reportToolbar(run, true), state.reportError ? feedback(state.reportError, 'error') : null,
    node('article', `review-article${isLongform ? ' review-longform' : ''}`,
      node('header', 'article-header',
        metaItems.length ? node('div', 'article-meta-row', ...metaItems) : null,
        node('h1', '', report.title || '知乎创作回顾'),
        text(report.subtitle) ? node('p', 'article-subtitle', report.subtitle) : null,
        keywords.length ? node('div', 'article-keywords', ...keywords.map((kw) => node('span', '', `#${kw}`))) : null),
      trendCard,
      node('div', 'article-prose', ...proseChildren),
      sources.size ? notes : null));
}

function drawRoundedRect(ctx, x, y, w, h, r) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

function wrapCanvasText(ctx, content, maxWidth) {
  const noLineStart = new Set([...'，。！？；：、》」】）"\'.,!?;:)']);
  const rawParagraphs = String(content || '').split('\n');
  const lines = [];
  for (const para of rawParagraphs) {
    if (!para) {
      lines.push('');
      continue;
    }
    // Tokenize into ASCII words/numbers or individual CJK/other chars so English words stay intact
    const tokens = para.match(/[A-Za-z0-9._:/+-]+|[\s]|./gu) || [];
    let current = '';
    for (const tok of tokens) {
      const candidate = current + tok;
      if (current && ctx.measureText(candidate).width > maxWidth) {
        if (noLineStart.has(tok) && ctx.measureText(candidate).width <= maxWidth + 16) {
          lines.push(candidate.trimEnd());
          current = '';
          continue;
        }
        lines.push(current.trimEnd());
        current = tok.trimStart();
      } else {
        current = candidate;
      }
    }
    if (current) lines.push(current.trimEnd());
  }
  return lines.length ? lines : [''];
}

function buildReportExportModel(run, report) {
  const workById = new Map(list(report.works).map((work) => [String(work.id), work]));
  const sources = new Map();
  function formatParagraph(item) {
    const body = text(item) || text(item?.text);
    if (!body) return '';
    const marks = [];
    const seen = new Set();
    for (const ref of list(item?.refs)) {
      const id = String(ref.work_id);
      const work = workById.get(id);
      if (!work) continue;
      if (!sources.has(id)) sources.set(id, { work, number: sources.size + 1 });
      if (seen.has(id)) continue;
      seen.add(id);
      marks.push(`[${sources.get(id).number}]`);
    }
    return marks.length ? `${body} ${marks.join('')}` : body;
  }

  const sections = list(report.sections);
  const preface = list(report.preface).map(formatParagraph).filter(Boolean);
  const epilogue = list(report.epilogue).map(formatParagraph).filter(Boolean);
  const isLongform = Boolean(sections.length || preface.length || epilogue.length);
  const chapters = [];
  if (isLongform) {
    for (const sec of sections) {
      const paragraphs = list(sec?.paragraphs).map(formatParagraph).filter(Boolean);
      if (!paragraphs.length) continue;
      chapters.push({
        kicker: text(sec.kicker),
        heading: text(sec.heading),
        lead: text(sec.lead),
        paragraphs,
        highlight: text(sec.highlight),
      });
    }
  } else {
    const overview = list(report.overview).map(formatParagraph).filter(Boolean);
    if (overview.length) chapters.push({ kicker: '', heading: '', lead: '', paragraphs: overview, highlight: '' });
  }

  const framework = report.framework || null;
  const cleanReason = text(framework?.reason) && text(framework?.id) && text(framework?.name)
    ? text(framework.reason).replaceAll(framework.id, `「${framework.name}」`)
    : text(framework?.reason);
  const charCount = count(report.char_count) || list(report.overview).reduce((sum, item) => sum + text(item?.text || item).length, 0);

  return {
    title: text(report.title) || '知乎创作回顾',
    subtitle: text(report.subtitle),
    frameworkName: text(framework?.name),
    isDemo: report.mode === 'demo',
    metaLine: `${rangeDate(run)}${charCount ? ` · 约 ${formatCount(charCount)} 字` : ''}`,
    keywords: list(report.keywords).map((kw) => text(kw)).filter(Boolean),
    trendSummary: text(report.trend_summary),
    trendReason: cleanReason,
    preface,
    chapters,
    epilogue,
    sources: Array.from(sources.values()),
  };
}

function renderReportLongImage(run, report) {
  const model = buildReportExportModel(run, report);
  const SERIF = '"Songti SC", "STSong", "Noto Serif SC", "Source Han Serif SC", Georgia, serif';
  const SANS = '-apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif';
  const W = 820;
  const OUTER = 28;
  const CARD_X = OUTER;
  const CARD_W = W - OUTER * 2;
  const PAD_X = 48;
  const CONTENT_X = CARD_X + PAD_X;
  const CONTENT_W = CARD_W - PAD_X * 2;

  const measureCanvas = document.createElement('canvas');
  const mctx = measureCanvas.getContext('2d');
  if (!mctx) throw new Error('当前浏览器不支持长图绘制。');

  function layoutPass(ctx, draw) {
    let y = OUTER + 44;

    // 1. Header meta badge & date
    ctx.font = `600 13px ${SANS}`;
    let metaX = CONTENT_X;
    if (model.frameworkName) {
      const badgeText = `年度框架 · ${model.frameworkName}`;
      const bw = ctx.measureText(badgeText).width + 24;
      if (draw) {
        drawRoundedRect(ctx, metaX, y, bw, 28, 14);
        ctx.fillStyle = '#F3EAD7';
        ctx.fill();
        ctx.fillStyle = '#875F24';
        ctx.fillText(badgeText, metaX + 12, y + 19);
      }
      metaX += bw + 12;
    }
    if (model.isDemo) {
      const tagText = '样例数据';
      const tw = ctx.measureText(tagText).width + 18;
      if (draw) {
        drawRoundedRect(ctx, metaX, y, tw, 28, 14);
        ctx.fillStyle = '#EFECE5';
        ctx.fill();
        ctx.fillStyle = '#6A6156';
        ctx.fillText(tagText, metaX + 9, y + 19);
      }
      metaX += tw + 12;
    }
    if (model.metaLine) {
      ctx.font = `400 13px ${SANS}`;
      if (draw) {
        ctx.fillStyle = '#7C7267';
        ctx.fillText(model.metaLine, metaX, y + 19);
      }
    }
    y += 46;

    // 2. Title
    ctx.font = `700 34px ${SERIF}`;
    const titleLines = wrapCanvasText(ctx, model.title, CONTENT_W);
    for (const line of titleLines) {
      if (draw) {
        ctx.fillStyle = '#1E1A16';
        ctx.fillText(line, CONTENT_X, y + 32);
      }
      y += 46;
    }

    // 3. Subtitle
    if (model.subtitle) {
      y += 6;
      ctx.font = `400 17px ${SERIF}`;
      const subLines = wrapCanvasText(ctx, model.subtitle, CONTENT_W);
      for (const line of subLines) {
        if (draw) {
          ctx.fillStyle = '#5D544A';
          ctx.fillText(line, CONTENT_X, y + 17);
        }
        y += 28;
      }
    }

    // 4. Keywords
    if (model.keywords.length) {
      y += 14;
      ctx.font = `500 13px ${SANS}`;
      let kx = CONTENT_X;
      let ky = y;
      for (const kw of model.keywords) {
        const label = `#${kw}`;
        const kwW = ctx.measureText(label).width + 20;
        if (kx > CONTENT_X && kx + kwW > CONTENT_X + CONTENT_W) {
          kx = CONTENT_X;
          ky += 34;
        }
        if (draw) {
          drawRoundedRect(ctx, kx, ky, kwW, 26, 7);
          ctx.fillStyle = '#F6F0E4';
          ctx.fill();
          ctx.fillStyle = '#6E5A3E';
          ctx.fillText(label, kx + 10, ky + 17.5);
        }
        kx += kwW + 8;
      }
      y = ky + 38;
    } else {
      y += 14;
    }

    // Divider
    if (draw) {
      ctx.fillStyle = '#EAE2D4';
      ctx.fillRect(CONTENT_X, y, CONTENT_W, 1);
    }
    y += 26;

    // 5. Trend card
    if (model.trendSummary) {
      const boxPadX = 22;
      const boxPadY = 18;
      const innerW = CONTENT_W - boxPadX * 2 - 4;
      ctx.font = `500 15px ${SANS}`;
      const summaryLines = wrapCanvasText(ctx, model.trendSummary, innerW);
      ctx.font = `400 13px ${SANS}`;
      const reasonLines = model.trendReason ? wrapCanvasText(ctx, model.trendReason, innerW) : [];
      const boxH = boxPadY * 2 + 24 + summaryLines.length * 25 + (reasonLines.length ? 10 + reasonLines.length * 22 : 0);
      if (draw) {
        drawRoundedRect(ctx, CONTENT_X, y, CONTENT_W, boxH, 12);
        ctx.fillStyle = '#FAF5EB';
        ctx.fill();
        drawRoundedRect(ctx, CONTENT_X, y, 4, boxH, 2);
        ctx.fillStyle = '#B8863B';
        ctx.fill();
        let ty = y + boxPadY;
        ctx.font = `700 13px ${SANS}`;
        ctx.fillStyle = '#8A6228';
        ctx.fillText('年度内容趋势', CONTENT_X + boxPadX, ty + 13);
        ty += 26;
        ctx.font = `500 15px ${SANS}`;
        ctx.fillStyle = '#2B241D';
        for (const line of summaryLines) {
          ctx.fillText(line, CONTENT_X + boxPadX, ty + 15);
          ty += 25;
        }
        if (reasonLines.length) {
          ty += 8;
          ctx.font = `400 13px ${SANS}`;
          ctx.fillStyle = '#786D60';
          for (const line of reasonLines) {
            ctx.fillText(line, CONTENT_X + boxPadX, ty + 13);
            ty += 22;
          }
        }
      }
      y += boxH + 30;
    }

    function renderBodyParagraphs(paragraphs) {
      ctx.font = `400 17px ${SERIF}`;
      for (const para of paragraphs) {
        const lines = wrapCanvasText(ctx, para, CONTENT_W);
        for (const line of lines) {
          if (draw) {
            ctx.fillStyle = '#2B2520';
            ctx.fillText(line, CONTENT_X, y + 18);
          }
          y += 32;
        }
        y += 14;
      }
    }

    // 6. Preface
    if (model.preface.length) {
      renderBodyParagraphs(model.preface);
      y += 6;
    }

    // 7. Chapters
    for (let idx = 0; idx < model.chapters.length; idx += 1) {
      const ch = model.chapters[idx];
      if (idx > 0 || model.preface.length) {
        if (draw) {
          ctx.fillStyle = '#ECE4D7';
          ctx.fillRect(CONTENT_X, y, CONTENT_W, 1);
        }
        y += 30;
      }
      if (ch.kicker) {
        ctx.font = `600 13px ${SANS}`;
        if (draw) {
          ctx.fillStyle = '#9D7132';
          ctx.fillText(ch.kicker, CONTENT_X, y + 13);
        }
        y += 24;
      }
      if (ch.heading) {
        ctx.font = `700 23px ${SERIF}`;
        const headLines = wrapCanvasText(ctx, ch.heading, CONTENT_W);
        for (const line of headLines) {
          if (draw) {
            ctx.fillStyle = '#1E1A16';
            ctx.fillText(line, CONTENT_X, y + 23);
          }
          y += 34;
        }
        y += 4;
      }
      if (ch.lead) {
        ctx.font = `400 15px ${SERIF}`;
        const leadLines = wrapCanvasText(ctx, ch.lead, CONTENT_W);
        for (const line of leadLines) {
          if (draw) {
            ctx.fillStyle = '#6F6458';
            ctx.fillText(line, CONTENT_X, y + 16);
          }
          y += 26;
        }
        y += 14;
      }
      renderBodyParagraphs(ch.paragraphs);
      if (ch.highlight) {
        const qPadX = 22;
        const qPadY = 16;
        ctx.font = `500 16px ${SERIF}`;
        const qLines = wrapCanvasText(ctx, ch.highlight, CONTENT_W - qPadX * 2);
        const qH = qPadY * 2 + qLines.length * 28;
        if (draw) {
          drawRoundedRect(ctx, CONTENT_X, y, CONTENT_W, qH, 10);
          ctx.fillStyle = '#F5EFE2';
          ctx.fill();
          let qy = y + qPadY;
          ctx.fillStyle = '#4B3C29';
          for (const line of qLines) {
            ctx.fillText(line, CONTENT_X + qPadX, qy + 17);
            qy += 28;
          }
        }
        y += qH + 22;
      }
    }

    // 8. Epilogue
    if (model.epilogue.length) {
      y += 8;
      const ePadX = 26;
      const ePadY = 24;
      const eW = CONTENT_W - ePadX * 2;
      ctx.font = `400 17px ${SERIF}`;
      const epiBlocks = model.epilogue.map((para) => wrapCanvasText(ctx, para, eW));
      const linesTotal = epiBlocks.reduce((sum, lines) => sum + lines.length, 0);
      const eH = ePadY * 2 + 28 + linesTotal * 32 + Math.max(0, epiBlocks.length - 1) * 14;
      if (draw) {
        drawRoundedRect(ctx, CONTENT_X, y, CONTENT_W, eH, 14);
        ctx.fillStyle = '#FBF7EE';
        ctx.fill();
        ctx.strokeStyle = '#EAE0CE';
        ctx.lineWidth = 1;
        ctx.stroke();
        let ey = y + ePadY;
        ctx.font = `700 13px ${SANS}`;
        ctx.fillStyle = '#9D7132';
        ctx.fillText('终章 · 写给明年', CONTENT_X + ePadX, ey + 13);
        ey += 30;
        ctx.font = `400 17px ${SERIF}`;
        ctx.fillStyle = '#2B2520';
        for (const lines of epiBlocks) {
          for (const line of lines) {
            ctx.fillText(line, CONTENT_X + ePadX, ey + 18);
            ey += 32;
          }
          ey += 14;
        }
      }
      y += eH + 30;
    }

    // 9. Sources footnote
    if (model.sources.length) {
      if (draw) {
        ctx.fillStyle = '#ECE4D7';
        ctx.fillRect(CONTENT_X, y, CONTENT_W, 1);
      }
      y += 22;
      ctx.font = `600 13px ${SANS}`;
      if (draw) {
        ctx.fillStyle = '#7D7164';
        ctx.fillText(`原文出处（${formatCount(model.sources.length)} 篇）`, CONTENT_X, y + 13);
      }
      y += 26;
      ctx.font = `400 13px ${SANS}`;
      for (const item of model.sources) {
        const lineText = `${item.number}. ${item.work.title || '未命名作品'}`;
        const lines = wrapCanvasText(ctx, lineText, CONTENT_W);
        for (const line of lines) {
          if (draw) {
            ctx.fillStyle = '#6E6459';
            ctx.fillText(line, CONTENT_X, y + 13);
          }
          y += 21;
        }
      }
      y += 14;
    }

    // 10. Colophon footer
    y += 8;
    ctx.font = `400 12px ${SANS}`;
    const footerText = `知乎创作回顾 · 生成于 ${dates.format(new Date())}`;
    if (draw) {
      ctx.fillStyle = '#9B9083';
      const fw = ctx.measureText(footerText).width;
      ctx.fillText(footerText, CONTENT_X + (CONTENT_W - fw) / 2, y + 12);
    }
    y += 38;

    return y;
  }

  const cardBottom = layoutPass(mctx, false);
  const totalHeight = cardBottom + OUTER;
  const maxPhysicalHeight = 14800;
  const dpr = Math.min(2, Math.max(1, Math.floor((maxPhysicalHeight / totalHeight) * 2) / 2));

  const canvas = document.createElement('canvas');
  canvas.width = Math.round(W * dpr);
  canvas.height = Math.round(totalHeight * dpr);
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('无法初始化长图画布。');
  ctx.scale(dpr, dpr);
  ctx.textBaseline = 'alphabetic';

  // Warm linen page backdrop
  ctx.fillStyle = '#F3EFE6';
  ctx.fillRect(0, 0, W, totalHeight);

  // Main ivory editorial card
  const cardH = totalHeight - OUTER * 2;
  ctx.save();
  ctx.shadowColor = 'rgba(42, 32, 18, 0.06)';
  ctx.shadowBlur = 24;
  ctx.shadowOffsetY = 8;
  drawRoundedRect(ctx, CARD_X, OUTER, CARD_W, cardH, 20);
  ctx.fillStyle = '#FFFDF9';
  ctx.fill();
  ctx.restore();

  drawRoundedRect(ctx, CARD_X, OUTER, CARD_W, cardH, 20);
  ctx.strokeStyle = '#E8E0D1';
  ctx.lineWidth = 1;
  ctx.stroke();

  // Subtle warm gold top accent bar clipped to card corners
  ctx.save();
  drawRoundedRect(ctx, CARD_X, OUTER, CARD_W, cardH, 20);
  ctx.clip();
  const accent = ctx.createLinearGradient(CARD_X, OUTER, CARD_X + CARD_W, OUTER);
  accent.addColorStop(0, '#C99E5C');
  accent.addColorStop(0.5, '#E3C794');
  accent.addColorStop(1, '#C99E5C');
  ctx.fillStyle = accent;
  ctx.fillRect(CARD_X, OUTER, CARD_W, 5);
  ctx.restore();

  layoutPass(ctx, true);
  return { canvas, title: model.title, width: canvas.width, height: canvas.height };
}

async function exportReportImage(run, report) {
  if (!report || state.exportingImage) return;
  state.exportingImage = true;
  render();
  await new Promise((resolve) => requestAnimationFrame(resolve));
  try {
    const { canvas, title } = renderReportLongImage(run, report);
    const safeName = title.replace(/[\\/:*?"<>|\s]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 48) || '知乎创作回顾';
    const filename = `${safeName}-年度长图.png`;
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
    const url = blob ? URL.createObjectURL(blob) : canvas.toDataURL('image/png');
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    if (blob) setTimeout(() => URL.revokeObjectURL(url), 4000);
    flash(`已导出长图「${filename}」。`, 'success');
  } catch (error) {
    flash(`导出长图失败：${messageFor(error)}`, 'error');
  } finally {
    state.exportingImage = false;
    render();
  }
}

async function openWork(runId, workId, paragraphId, analysisId) {
  const dialog = $('work-dialog');
  if (!dialog.open) dialog.showModal();
  const version = ++state.workVersion;
  const target = $('work-dialog-content');
  $('work-dialog-title').textContent = '正在读取作品';
  $('work-dialog-meta').textContent = '';
  target.replaceChildren(node('p', '', '正在从本机加载作品和正文。'));
  dialog.scrollTop = 0;
  const query = new URLSearchParams();
  if (analysisId) query.set('analysis_id', analysisId);
  try {
    const path = `${runPath(runId)}/works/${encodeURIComponent(workId)}`;
    const { work } = await api(`${path}${query.size ? `?${query}` : ''}`);
    if (version !== state.workVersion) return;
    if (!work) throw new Error('未找到作品。');
    $('work-dialog-title').textContent = work.title || '未命名作品';
    $('work-dialog-meta').textContent = `${workKind(work.kind)} · ${formatDate(work.created_at)}`;
    const related = new Map([[String(workId), work]]);
    const findings = list(work.findings).map((finding) => findingNode(finding, { id: runId, analysis_id: analysisId }, related)).filter(Boolean);
    const items = node('div', 'paragraph-list');
    let anchor = null;
    for (const paragraph of list(work.paragraphs)) {
      const section = node('section', 'paragraph', node('small', '', `段落 ${paragraph.id}`), node('p', '', text(paragraph.text)));
      if (String(paragraph.id) === String(paragraphId)) {
        section.classList.add('referenced');
        section.tabIndex = -1;
        anchor = section;
      }
      items.append(section);
    }
    const original = (work.mode || currentRun()?.mode) === 'demo' ? null : onlineLink('查看知乎原文 ↗', work.url);
    const retry = analysisId && ['failed', 'partial'].includes(work.analysis_state)
      ? button('重试这篇作品的分析', 'secondary small', () => {
        dialog.close();
        retryWork({ id: runId }, analysisId, workId);
      }) : null;
    target.replaceChildren(...[
      original || retry || text(work.angle) ? node('div', 'pills', text(work.angle) ? node('span', 'pill', work.angle) : null, original, retry) : null,
      text(work.error) ? feedback(work.error, 'error') : null,
      text(work.summary) ? node('section', '', node('h3', '', '作品摘要'), node('p', '', work.summary)) : null,
      text(work.reader_value) ? node('section', '', node('h3', '', '带给读者的价值'), node('p', '', work.reader_value)) : null,
      findings.length ? node('section', '', node('h3', '', '作品发现'), ...findings) : null,
      node('section', '', node('h3', '', '正文'), items.childElementCount ? items : node('p', 'section-empty', '本机暂无可用正文。')),
    ].filter(Boolean));
    requestAnimationFrame(() => {
      if (!dialog.open || version !== state.workVersion) return;
      if (anchor) {
        anchor.focus({ preventScroll: true });
        anchor.scrollIntoView({ block: 'start' });
      } else if (paragraphId !== undefined && paragraphId !== null) {
        target.prepend(feedback('这条引用指向的段落目前不可用。', 'warning'));
        target.focus({ preventScroll: true });
      }
    });
  } catch (error) {
    if (version !== state.workVersion) return;
    $('work-dialog-title').textContent = '无法读取作品';
    target.replaceChildren(feedback(messageFor(error), 'error'), button('重试', 'secondary small', () => openWork(runId, workId, paragraphId, analysisId)));
  }
}

$('work-dialog').addEventListener('close', () => { state.workVersion += 1; });
$('top-new').addEventListener('click', goToNew);
$('run-form').addEventListener('submit', (event) => { event.preventDefault(); startRun('real', 'form'); });
$('run-framework')?.addEventListener('change', updateFrameworkHint);
$('start-demo').addEventListener('click', () => startRun('demo', 'form'));
$('refresh-runs').addEventListener('click', () => refreshRuns(true));
$('connection-form').addEventListener('submit', (event) => { event.preventDefault(); connect(event.submitter?.id === 'reauthorize'); });
$('clear-connection').addEventListener('click', clearConnection);
$('clear-model').addEventListener('click', clearModel);
$('config-form').elements.base_url.addEventListener('input', updateModelHints);
$('config-form').elements.provider.addEventListener('change', updateModelHints);
$('config-form').addEventListener('submit', (event) => { event.preventDefault(); submitConfig(false); });
$('test-config').addEventListener('click', () => submitConfig(true));
for (const control of document.querySelectorAll('[data-nav]')) {
  control.addEventListener('click', (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if ($('new-run-dialog')?.open) $('new-run-dialog').close();
    visit(control.dataset.nav);
  });
}
window.addEventListener('hashchange', () => applyRoute());
window.addEventListener('popstate', () => applyRoute());
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refreshRuns();
  else schedulePoll();
});
applyRoute(true);
loadBootstrap();

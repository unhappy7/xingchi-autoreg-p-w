'use strict';
const $ = id => document.getElementById(id);
const all = selector => document.querySelectorAll(selector);
const text = (el, value) => {
  const next = String(value ?? '—');
  if (el.textContent !== next) el.textContent = next;
};
const set = (id, value) => text($(id), value);
const icon = (button, name) => button.querySelector('use').setAttribute('href', '#' + name);
const number = value => Number.isFinite(value) ? value.toLocaleString('ru-RU') : '—';
const tone = (id, value) => $(id).dataset.tone = value;
let view, state, toastTimer, sending = false, importing = false, connected = false;
let logSource = 'pool', frozen = false, logSequence = 0, refreshSequence = 0;
let modelIds = [], providerVersion = '', resultVersion = '';

const themes = ['violet','mono','light'];
const themeNames = ['Фиолетовая','Ч/Б','Светлая'];
function theme(name) {
  const i = Math.max(0, themes.indexOf(name));
  document.documentElement.dataset.theme = themes[i];
  $('theme').title = `Тема: ${themeNames[i]}. Переключить на «${themeNames[(i+1) % themes.length]}»`;
  $('theme').setAttribute('aria-label', $('theme').title);
  text($('theme').querySelector('span'), themeNames[i]);
}
try { theme(localStorage.getItem('panel-theme')); } catch { theme('violet'); }
$('theme').onclick = () => {
  theme(themes[(themes.indexOf(document.documentElement.dataset.theme)+1) % themes.length]);
  try { localStorage.setItem('panel-theme', document.documentElement.dataset.theme); } catch {}
};

$('skip')?.addEventListener('click', () => document.querySelector('main').focus());
const wrapLog = $('wrap-log');
if (wrapLog) {
  try { wrapLog.checked = localStorage.getItem('panel-log-wrap') !== 'off'; } catch {}
  wrapLog.onchange = () => {
    try { localStorage.setItem('panel-log-wrap', wrapLog.checked ? 'on' : 'off'); } catch {}
  };
}

function navigate() {
  const hash = location.hash.slice(1);
  view = hash === 'provider-title' ? 'providers' : ['actions','providers','scanner','logs'].includes(hash) ? hash : 'overview';
  for (const section of all('[data-view]')) section.hidden = section.dataset.view !== view;
  for (const link of all('nav a')) {
    if (link.hash === '#' + view) {
      link.setAttribute('aria-current','page');
      document.title = link.textContent + ' · Xingchi Pool';
    } else link.removeAttribute('aria-current');
  }
  window.scrollTo(0, 0);
  loadLog();
  if (view === 'scanner') loadScan();
  else if (isDirect()) resetCatalog(true);
}
window.addEventListener('hashchange', navigate);
function toast(message) {
  clearTimeout(toastTimer);
  set('toast', message);
  $('toast').hidden = false;
  toastTimer = setTimeout(() => $('toast').hidden = true, 4000);
}
async function copy(el, label) {
  try {
    await navigator.clipboard.writeText(el.textContent);
    toast(label + ' скопирован');
  } catch {
    window.getSelection().selectAllChildren(el);
    toast('Текст выделен. Нажмите Ctrl+C');
  }
}
$('copy-url').onclick = () => copy($('base-url'), 'Адрес');
async function request(path, options = {}) {
  const response = await fetch('/api/' + path, {cache:'no-store', redirect:'error', ...options});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `Ошибка HTTP ${response.status}`);
  return result;
}
function post(path, payload) {
  return request(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
}
function item(parent, value) {
  const el = document.createElement('li');
  if (value) el.textContent = value;
  parent.append(el);
  return el;
}
function showModels() {
  const filter = $('model-search').value.toLowerCase().trim();
  const list = $('models');
  list.replaceChildren();
  for (const name of modelIds) {
    if (!name.toLowerCase().includes(filter)) continue;
    const button = document.createElement('button');
    const code = document.createElement('code');
    code.textContent = name;
    button.append(code, $('copy-url').firstElementChild.cloneNode(true));
    button.title = 'Скопировать ID модели';
    button.onclick = () => copy(code, 'ID модели');
    item(list).append(button);
  }
  list.nextElementSibling.hidden = !list.childElementCount;
  if (!list.childElementCount) item(list, filter ? 'Ничего не найдено' : 'Каталог пока недоступен');
}
$('model-search').oninput = showModels;
function providers(rows) {
  const version = JSON.stringify(rows ?? null);
  if (version === providerVersion) return;
  providerVersion = version;
  set('provider-count', rows ? number(rows.reduce((total, row) => total + row.count, 0)) : '—');
  set('provider-detail', rows ? `Провайдеров в базе: ${rows.length}` : 'Нет данных');
  set('providers-count', rows?.length);
  const list = $('providers-list');
  list.replaceChildren();
  if (!rows?.length) item(list, rows ? 'Внешних провайдеров пока нет' : 'Не удалось прочитать базу');
  for (const row of rows || []) {
    const url = document.createElement('code'), info = document.createElement('p');
    url.textContent = row.base_url;
    info.textContent = `Ключей: ${number(row.count)} · ${row.models.join(' · ')}`;
    item(list).append(url, info);
  }
}
function renderAff(aff) {
  const sources = {environment: 'окружение панели', file: 'autoreg/.env', default: 'значение по умолчанию'};
  const code = aff?.code;
  set('aff-code', code === '' ? 'не задан' : code ?? (aff ? 'скрыт или недоступен' : '—'));
  set('aff-source', sources[aff?.source] ?? (aff ? 'недоступен' : '—'));
  $('aff-running').hidden = !aff || !state?.procs.autoreg;
}
function controls() {
  renderAff(connected ? state?.aff : null);
  if (!state) return;
  const {pending, procs, pool} = state;
  const online = pool.status === 'ok';
  const running = Boolean(procs.pool || online);
  const busy = sending || importing || pending.length > 0 || !connected;
  const restarting = pending.includes('restart');
  const stopping = pending.includes('stop');
  const registering = Boolean(procs.autoreg);
  const status = !connected ? 'Нет связи' : stopping ? 'Остановка' : restarting ? 'Перезапуск' : online ? 'Работает' : running ? 'Нет ответа' : 'Выключен';
  const color = !connected || stopping || restarting || (!online && running) ? 'warn' : online ? 'ok' : '';
  set('pool-status', status);
  tone('pool-status', color);
  set('pool-title', !connected ? 'Нет связи с панелью' : stopping ? 'Останавливаем пул…' : restarting ? 'Запускаем пул…' : online ? 'Пул работает' : running ? 'Пул не отвечает' : 'Пул выключен');
  tone('led', color);
  const restartName = running ? 'Перезагрузить пул' : 'Включить пул';
  for (const button of all('[data-restart]')) {
    button.disabled = busy;
    text(button.querySelector('span'), restarting ? 'Запуск…' : restartName);
    icon(button, running ? 'refresh' : 'power');
  }
  set('restart-help', running ? 'Заново запустит пул и загрузит ключи и модели из базы. Текущие запросы прервутся.' : 'Запустит пул с ключами и моделями из базы.');
  $('ingest').disabled = busy;
  $('stop').disabled = busy || (!running && !registering);
  const stopTitle = running && registering ? 'Остановить пул и авторегистрацию' : registering ? 'Остановить авторегистрацию' : 'Остановить пул';
  text($('stop').querySelector('span'), stopping ? 'Остановка…' : stopTitle);
  set('stop-help', running || registering ? 'Панель останется доступной. Если работают оба процесса, остановятся оба.' : 'Пул и авторегистрация уже остановлены.');
  $('reg-fields').disabled = !connected || pending.includes('reg') || registering || stopping || sending;
  $('reg').disabled = busy || registering;
  text($('reg').querySelector('span'), registering ? 'Регистрация выполняется' : 'Запустить авторегистрацию');
  set('reg-status', registering ? 'Работает' : pending.includes('reg') ? 'Запуск' : 'Ожидает');
  tone('reg-status', registering ? 'ok' : '');
  set('proc-pool', procs.pool ? `PID ${procs.pool}` : status);
  set('proc-reg', registering ? `PID ${procs.autoreg}` : 'Остановлена');
  $('provider-fields').disabled = busy;
  scanControls();
}
const labels = {reg:'Авторегистрация', restart:'Запуск пула', ingest:'Передача в пул', stop:'Остановка'};
let period = 'today';
function showUsage() {
  const stats = state?.usage;
  const row = stats?.[period];
  for (const field of ['total', 'input', 'output']) {
    set('tokens-' + field, number(row?.[field]));
  }
  const split = row ? Math.max(row.total, row.input + row.output) : 0;
  const percent = value => value.toLocaleString('ru-RU', {style:'percent', maximumFractionDigits:1});
  const incoming = split > 0 ? row.input / split : 0;
  set('dial-value', split > 0 ? percent(incoming) : '—');
  $('ring-out').style.strokeDashoffset = String(-incoming * 100);
  const counted = row ? row.requests - row.missing : 0;
  const average = $('tokens-average');
  if (average) text(average, counted > 0 && Number.isFinite(row.total)
    ? `В среднем ${number(Math.round(row.total / counted))} на учтённый ответ` : '');
  for (const field of ['input','output']) {
    const fraction = split > 0 ? row[field] / split : 0;
    $(field === 'input' ? 'ring-in' : 'ring-out').style.strokeDasharray = `${fraction * 100} 100`;
    const label = $(field + '-percent');
    if (label) text(label, split > 0 ? percent(fraction) + ' от общего числа' : '');
  }
  set('coverage', row ? `Учтено ответов: ${number(row.requests - row.missing)} из ${number(row.requests)}` : 'Статистика недоступна');
  set('since', stats?.since ? `Начало учёта — ${stats.since.split('-').reverse().join('.')}` : '');
  const notes = [];
  if (state?.pool?.status === 'ok' && !state.pool.usage_enabled) notes.push('Перезагрузите пул, чтобы включить учёт токенов.');
  if (row?.missing) notes.push(`Ответов без данных о расходе: ${number(row.missing)}. Их токены не вошли в итог.`);
  if (!notes.length && row && !row.requests) notes.push('За этот период пока нет завершённых запросов.');
  $('usage-note').hidden = !notes.length;
  set('usage-note', notes.join(' '));
  showSpeed(stats?.speed?.[period] ?? []);
}
function showSpeed(rows) {
  const list = $('speed-rows');
  $('speed-empty').hidden = rows.length > 0;
  const format = (v, unit) => Number.isFinite(v)
    ? v.toLocaleString('ru-RU', {maximumFractionDigits:1}) + ' ' + unit : '—';
  list.replaceChildren(...rows.map(row => {
    const line = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = row.model;
    line.append(name);
    for (const [label, value] of [
      ['TTFS', format(row.ttfs,'мс')], ['TTFT', format(row.ttft,'мс')],
      ['TPS', format(row.tps,'ток/с')], ['Полное время',format(row.duration/1000,'с')],
      ['Ответы', number(row.requests)], ['Замеры TPS',number(row.rates)]
    ]) {
      const cell = document.createElement('div');
      const caption = document.createElement('span');
      caption.textContent = label;
      cell.append(caption,value);
      line.append(cell);
    }
    return line;
  }));
}
for (const button of all('[data-period]')) button.onclick = () => {
  period = button.dataset.period;
  for (const option of all('[data-period]')) option.setAttribute('aria-pressed', String(option === button));
  showUsage();
};
const samples = [];
function sampleLoad(value) {
  const now = performance.now();
  while (samples.length && now - samples[0].time > 60000) samples.shift();
  samples.push({time:now, value});
  const values = samples.map(s => s.value).filter(Number.isFinite);
  const peak = values.length ? Math.max(...values) : null;
  set('peak', number(peak));
  set('mean', values.length ? (values.reduce((a,b) => a+b,0)/values.length).toLocaleString('ru-RU',{maximumFractionDigits:1}) : '—');
  const span = Math.min(60000, Math.max(10000, Math.ceil((now-samples[0].time)/10000)*10000));
  set('trace-window', !values.length ? 'Нет данных' : values.length === 1 ? 'Первый замер · собираем историю' : `Последние ${span/1000} с`);
  let previous = null, path = '', tip = '';
  for (const point of samples) {
    if (!Number.isFinite(point.value)) { previous = null; continue; }
    const x = 286 - (now-point.time)*272/span;
    const y = 47 - point.value*42/Math.max(1,peak);
    path += previous && point.time-previous.time < 5000 ? `L${x} ${y}` : `M${x} ${y}h.01`;
    previous = point;
    tip = `M${x} ${y}h.01`;
  }
  $('trace').setAttribute('d',path);
  $('trace-tip').setAttribute('d',previous ? tip : '');
}
function render(data, proxy) {
  state = data;
  showUsage();
  const {pool, db, procs, pending, results} = data;
  const online = pool.status === 'ok';
  set('base-url', pool.base_url || '—');
  $('copy-url').disabled = !pool.base_url;
  set('pool-acc', online ? number(pool.accounts) : '—');
  set('capacity', online ? `Всего слотов: ${number(pool.slots)}` : 'Пул недоступен');
  set('flight', online ? number(pool.in_flight) : '—');
  const active = online && Number.isFinite(pool.in_flight) && pool.in_flight >= 0 ? pool.in_flight : null;
  sampleLoad(active);
  const load = active !== null && pool.slots > 0 ? active / pool.slots * 100 : null;
  set('load', load === null ? 'Нет данных' : `Занято ${load.toLocaleString('ru-RU',{maximumFractionDigits:2})}% · свободно ${number(Math.max(0,pool.slots-active))}`);
  document.querySelector('.meter div').style.width = Math.min(100,load ?? 0) + '%';
  set('db-acc', number(db.accounts));
  set('db-fresh', `Новых сегодня: ${number(db.new_today)}`);
  providers(data.providers);
  const merge = online && proxy?.pid === procs.pool ? proxy.merge : null;
  set('merge', merge == null ? 'Нет данных' : merge ? 'Включена' : 'Выключена');
  tone('merge', merge ? 'ok' : '');
  set('merge-detail', merge ? `Порог склейки — ${proxy.max_items}. Без склейки в конце истории — ${proxy.keep_recent}.` : merge === false ? 'История передаётся целиком.' : '');
  const problem = pool.catalog_error || (procs.pool && pool.error) || '';
  set('catalog-error', problem);
  $('catalog-error').hidden = !problem;
  const ids = online ? pool.models || (pool.model ? [pool.model] : []) : [];
  if (!$('models').childElementCount || JSON.stringify(ids) !== JSON.stringify(modelIds)) {
    modelIds = ids;
    set('models-count', modelIds.length);
    $('model-search').hidden = modelIds.length < 6;
    if ($('model-search').hidden) $('model-search').value = '';
    showModels();
    if (!isDirect()) scanModels();
  }
  controls();
  const version = JSON.stringify([results,pending]);
  if (resultVersion !== version) {
    resultVersion = version;
    const list = $('result');
    list.replaceChildren();
    for (const key of pending) item(list, labels[key] + '…');
    for (const [key, value] of Object.entries(results)) {
      if (!pending.includes(key)) item(list, `${labels[key]} — ${value}`);
    }
    $('results').hidden = !list.childElementCount;
  }
  set('updated', 'Обновлено в ' + new Date().toLocaleTimeString('ru-RU'));
}
async function refresh() {
  const seq = ++refreshSequence;
  try {
    const [data, proxy] = await Promise.all([request('state'), request('proxy').catch(() => null)]);
    if (seq !== refreshSequence) return;
    connected = true;
    $('connection-error').hidden = true;
    render(data,proxy);
  } catch {
    if (seq !== refreshSequence) return;
    connected = false;
    sampleLoad(null);
    $('connection-error').hidden = false;
    controls();
  }
}
function confirmAction(title, body, danger) {
  const dialog = $('confirm');
  set('confirm-title', title + '?');
  set('confirm-body', body);
  set('accept', title);
  $('accept').className = danger ? 'danger' : 'primary';
  dialog.returnValue = '';
  return new Promise(resolve => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'yes'), {once:true});
    dialog.showModal();
  });
}
async function act(action, payload = {}) {
  if (!connected || sending || importing || state.pending.length) return;
  const {procs,pool} = state;
  const running = procs.pool || pool.status === 'ok';
  const warning = pool.in_flight ? `Запросов в работе: ${pool.in_flight}. Они прервутся.` : 'Незавершённые запросы могут прерваться.';
  if (action === 'restart' && running && !await confirmAction('Перезагрузить пул', `Пул загрузит ключи и модели из базы. ${warning}`)) return;
  if (action === 'ingest' && !await confirmAction('Передать в пул', `После добавления аккаунтов пул ${running ? 'перезапустится. ' + warning : 'включится автоматически.'}`)) return;
  if (action === 'stop' && !await confirmAction($('stop').textContent.trim(), `Панель останется доступной. ${running ? warning : ''}`, true)) return;
  if (sending || !connected || state.pending.length || state.procs.pool !== procs.pool ||
      (action === 'stop' && state.procs.autoreg !== procs.autoreg)) {
    return toast('Состояние изменилось. Проверьте команду ещё раз.');
  }
  sending = true;
  controls();
  try {
    await post(action === 'restart' ? 'pool/restart' : action, payload);
    toast(labels[action] + ' — команда принята');
    await refresh();
  } catch (error) { toast(error.message); }
  finally { sending = false; controls(); }
}
for (const button of all('[data-restart]')) button.onclick = () => act('restart');
$('ingest').onclick = () => act('ingest');
$('stop').onclick = () => act('stop');
function validateRange() {
  $('pmax').setCustomValidity($('pmax').valueAsNumber < $('pmin').valueAsNumber ? 'Верхняя граница должна быть не меньше нижней.' : '');
}
$('pmin').oninput = $('pmax').oninput = validateRange;
$('reg-form').onsubmit = event => {
  event.preventDefault();
  validateRange();
  if (!event.target.reportValidity()) return;
  act('reg', {count:$('count').valueAsNumber, conc:Number(event.target.elements.conc.value),
    pause_min:$('pmin').valueAsNumber, pause_max:$('pmax').valueAsNumber});
};
const keys = $('provider-keys'), fileInput = $('provider-file'), base = $('provider-url');
const urlHelp = $('url-help').textContent;
const maxBytes = 5 * 1024 * 1024;
function message(value, color = '') {
  set('import-status', value);
  tone('import-status', color);
  $('import-status').hidden = !value;
}
function countKeys() {
  const n = keys.value.split(/\r?\n/).filter(line => line.trim()).length;
  set('key-count', `Строк: ${n}`);
  keys.setCustomValidity(n > 1000 ? 'Разделите ключи на группы до 1000 строк.' : n ? '' : 'Добавьте хотя бы один ключ.');
}
function validateUrl() {
  const value = base.value.trim();
  let error = '', warning = '';
  if (value) {
    try {
      const url = new URL(value);
      const local = ['localhost','127.0.0.1','[::1]'].includes(url.hostname);
      if (!/^https?:\/\//i.test(value) || url.port === '0' || /[\s\\]/.test(value)) {
        error = 'Проверьте адрес API и порт.';
      } else if (url.username || url.password || /[?#]/.test(value)) {
        error = 'Укажите адрес без логина, пароля, параметров и фрагмента.';
      } else if (url.protocol === 'http:' && !local) {
        // URL.port пуст для :80. Проверяем явный порт в исходной строке.
        const match = /^http:\/\/(\d+\.\d+\.\d+\.\d+):\d+(?:\/|$)/i.exec(value);
        if (match?.[1] !== url.hostname) error = 'Для внешнего HTTP укажите публичный IPv4 и порт.';
        else warning = 'По HTTP ключи и содержимое запросов передаются без шифрования.';
      }
    } catch { error = 'Введите полный адрес API с https:// или http://'; }
  }
  base.setCustomValidity(error);
  tone('url-help', error ? 'bad' : warning ? 'warn' : '');
  set('url-help', error || warning || urlHelp);
}
base.oninput = validateUrl;
keys.oninput = countKeys;
$('choose-file').onclick = () => fileInput.click();
fileInput.onchange = async () => {
  const file = fileInput.files[0];
  fileInput.value = '';
  if (!file) return;
  if (file.size > maxBytes) return message('Размер файла превышает 5 МиБ.', 'bad');
  importing = true;
  controls();
  try {
    const content = await file.text();
    if (!content.trim()) return message('Файл пуст.', 'bad');
    keys.value = content;
    countKeys();
    message('Файл прочитан. Проверьте адрес перед сохранением.');
  } catch { message('Не удалось прочитать TXT.', 'bad'); }
  finally { importing = false; controls(); }
};
$('provider-form').onsubmit = async event => {
  event.preventDefault();
  if (importing || !connected || sending || state.pending.length) return;
  countKeys(); validateUrl();
  if (!event.target.reportValidity()) return;
  const body = {base_url:base.value.trim(), keys:keys.value, models:$('provider-models').value};
  if (new TextEncoder().encode(JSON.stringify(body)).length > maxBytes) return message('Размер запроса превышает 5 МиБ.', 'bad');
  importing = true;
  controls();
  message('Сохраняем ключи…');
  try {
    const result = await post('providers/import', body);
    keys.value = ''; countKeys();
    const apply = state.procs.pool || state.pool.status === 'ok' ? 'Перезагрузите пул' : 'Включите пул';
    message(`Добавлено: ${result.added} · обновлено: ${result.updated} · дубли: ${result.duplicates}.` +
      (result.added || result.updated ? ` ${apply}, чтобы применить изменения.` : ''), 'ok');
    await refresh();
  } catch (error) { message(error.message, 'bad'); }
  finally { importing = false; controls(); }
};
async function loadLog() {
  const seq = ++logSequence;
  if (view !== 'logs' || frozen) return;
  try {
    const {log} = await request('log?name=' + logSource);
    if (seq !== logSequence) return;
    const box = $('log');
    const follow = box.scrollHeight - box.clientHeight - box.scrollTop < 30;
    text(box, log || 'В журнале пока нет записей.');
    if (follow) box.scrollTop = box.scrollHeight;
  } catch { if (seq === logSequence) set('log', 'Журнал недоступен.'); }
}
function pauseLog(value) {
  frozen = value;
  text($('freeze').querySelector('span'), value ? 'Продолжить' : 'Приостановить');
  icon($('freeze'), value ? 'play' : 'pause');
  loadLog();
}
$('freeze').onclick = () => pauseLog(!frozen);
for (const button of all('[data-log]')) button.onclick = () => {
  if (logSource === button.dataset.log) return;
  logSource = button.dataset.log;
  $('log-mask-note').hidden = logSource !== 'autoreg';
  for (const other of all('[data-log]')) other.setAttribute('aria-pressed', String(other === button));
  set('log','');
  pauseLog(false);
};
// Model scanner. The panel owns the job, including while the browser is closed.
const scanForm = $('scan-form');
const scanProtocols = {
  openai: {name:'OpenAI-совместимый API', example:'https://api.example.com/v1'},
  anthropic: {name:'Anthropic Messages', example:'https://api.anthropic.com/v1'},
  gemini: {name:'Gemini', example:'https://generativelanguage.googleapis.com/v1beta'}
};
const scanApi = api => ({chat:'Chat', responses:'Responses'})[api] || scanProtocols[api]?.name || '—';
const scanProtocol = $('scan-protocol');
let selectedModels = new Set(), scanReport = null, scanVersion = '', scanSequence = 0;
let scanBusy = false, scanUnavailable = false, scanInitialized = false;
let scanUpdated = '';
const scanUrl = $('scan-base-url'), scanKey = $('scan-api-key');
const isDirect = () => $('scan-direct').checked;
const scanIds = () => isDirect() ? directModels : modelIds;
function resolvedProtocol() {
  if (!isDirect()) return 'openai';
  if (scanProtocol.value !== 'auto') return scanProtocol.value;
  try {
    const {hostname, pathname} = new URL(scanUrl.value.trim());
    if (hostname === 'api.anthropic.com') return 'anthropic';
    if (hostname === 'generativelanguage.googleapis.com' && !/\/openai(?:\/|$)/i.test(pathname)) return 'gemini';
  } catch { /* URL is still being typed. */ }
  return 'openai';
}
const selectedApi = (protocol = resolvedProtocol()) => protocol === 'openai' ? scanForm.elements.api.value : protocol;
const credentials = () => ({base_url:scanUrl.value.trim(), api_key:scanKey.value.trim(), protocol:resolvedProtocol()});
const httpWarning = () => /^http:/i.test(scanUrl.value.trim()) || location.protocol === 'http:'
  ? 'При передаче по HTTP ключ не шифруется. ' : '';
let directModels = [], catalogSequence = 0, catalogBusy = false, catalogError = '';

function resetCatalog(clearFields) {
  catalogSequence++;
  catalogBusy = scanInitialized = false;
  catalogError = $('scan-search').value = '';
  directModels = [];
  selectedModels.clear();
  if (clearFields) scanUrl.value = scanKey.value = '';
  $('scan-credentials').hidden = $('scan-credentials').disabled = !isDirect();
  $('scan-pool-hint').hidden = isDirect();
  scanModels();
}
$('scan-mode').onchange = () => resetCatalog(true);
scanUrl.oninput = scanKey.oninput = scanProtocol.onchange = () => resetCatalog(false);
window.addEventListener('pagehide', () => resetCatalog(true));
$('scan-load').onclick = async () => {
  if (!isDirect() || catalogBusy || !scanUrl.reportValidity() || !scanKey.reportValidity()) return;
  const seq = catalogSequence;
  if (httpWarning() && !await confirmAction('Загрузить модели', httpWarning() + 'Отправить ключ для загрузки каталога?')) return;
  if (seq !== catalogSequence || scanReport?.running) return;
  resetCatalog(false);
  const requestId = catalogSequence;
  catalogBusy = true;
  scanModels();
  try {
    const {models} = await post('scan/models', credentials());
    if (requestId !== catalogSequence) return;
    if (!Array.isArray(models) || !models.length || models.some(id => typeof id !== 'string' || !id.trim())) throw new Error();
    directModels = [...new Set(models)];
    catalogBusy = false;
  } catch {
    if (requestId !== catalogSequence) return;
    resetCatalog(true);
    catalogError = 'Не удалось получить модели. Проверьте адрес и ключ и введите их заново.';
  }
  scanModels();
};

function scanModels() {
  const modelIds = scanIds();
  if (!scanInitialized && modelIds.length) {
    if (modelIds.length === 1) selectedModels.add(modelIds[0]);
    scanInitialized = true;
  }
  if (modelIds.length) selectedModels = new Set(modelIds.filter(id => selectedModels.has(id)));
  const search = $('scan-search');
  search.hidden = modelIds.length < 6;
  if (search.hidden) search.value = '';
  const filter = search.value.toLowerCase().trim();
  const list = $('scan-models');
  list.replaceChildren();
  for (const id of modelIds) {
    if (!id.toLowerCase().includes(filter)) continue;
    const label = document.createElement('label'), checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.value = id;
    checkbox.checked = selectedModels.has(id);
    label.append(checkbox, id);
    item(list).append(label);
  }
  $('scan-bulk').hidden = modelIds.length < 2;
  set('scan-all', filter ? 'Выбрать найденные' : 'Выбрать все');
  $('scan-all').disabled = !list.childElementCount;
  $('scan-empty').hidden = !!list.childElementCount;
  set('scan-empty', filter ? 'Ничего не найдено' : !isDirect() ? 'Каталог пока недоступен'
    : catalogBusy ? 'Загрузка каталога…' : catalogError || 'Адрес и ключ будут очищены при запуске проверки.');
  scanControls();
}
function scanControls() {
  const modelIds = scanIds(), direct = isDirect();
  const running = !!scanReport?.running;
  const n = modelIds.length ? selectedModels.size : 0;
  const repeats = $('scan-repeats').valueAsNumber;
  const protocol = resolvedProtocol();
  $('scan-api-switch').hidden = $('scan-api-label').hidden = protocol !== 'openai';
  scanUrl.placeholder = scanProtocols[protocol].example;
  set('scan-url-hint', scanProtocols[protocol].name);
  const total = n * repeats * (selectedApi(protocol) === 'both' ? 2 : 1);
  const valid = $('scan-repeats').validity.valid;
  set('scan-selected', `${n} из ${modelIds.length}`);
  set('scan-count', `Запросов: ${valid ? number(total) : '—'}`);
  const message = scanUnavailable ? 'Нет связи со сканером. Проверьте, что панель обновлена.'
    : !direct && (!connected || !state) ? ''
    : !direct && state.pool.status !== 'ok' ? 'Для проверки запустите пул в разделе «Действия».'
    : (!direct && state.pool.catalog_error) || (total > 500 ? 'Лимит серии — 500 запросов. Уменьшите число повторов или моделей.' : '');
  set('scan-message', message);
  $('scan-message').hidden = !message;
  $('scan-picker').disabled = $('scan-options').disabled = scanBusy || running;
  $('scan-load').disabled = catalogBusy || !scanUrl.value.trim() || !scanKey.value.trim();
  $('scan-clear').disabled = !n;
  $('scan-start').hidden = running;
  $('scan-start').disabled = !scanReport || scanBusy || running || !!message || !valid || !n ||
    (direct ? $('scan-load').disabled : sending || importing || !connected || !!state?.pending.length);
  $('scan-stop').hidden = !running;
  $('scan-stop').disabled = scanBusy;
}
$('scan-models').onchange = ({target}) => {
  if (target.checked) selectedModels.add(target.value);
  else selectedModels.delete(target.value);
  scanControls();
};
$('scan-search').oninput = scanModels;
$('scan-search').onkeydown = event => { if (event.key === 'Enter') event.preventDefault(); };
$('scan-all').onclick = () => {
  for (const input of all('#scan-models input')) selectedModels.add(input.value);
  scanModels();
};
$('scan-clear').onclick = () => { selectedModels.clear(); scanModels(); };
$('scan-options').oninput = scanControls;

const scanMetrics = [
  ['headers_ms','Заголовки'], ['first_byte_ms','Первый байт тела'], ['ttfs_ms','TTFS'],
  ['ttft_ms','TTFT'], ['last_text_ms','Последний текст'], ['total_ms','Полное время'],
  ['max_gap_ms','Макс. пауза'], ['tpot_ms','TPOT'], ['tps','TPS, ток/с']
];
const scanValue = value => Number.isFinite(value)
  ? value.toLocaleString('ru-RU', {maximumFractionDigits: value < 10 ? 3 : 1}) : '—';
function scanElement(tag, value, className) {
  const element = document.createElement(tag);
  if (value != null) element.textContent = value;
  if (className) element.className = className;
  return element;
}
function scanCell(label, value, note) {
  const cell = scanElement('span', null, 'scan-cell');
  cell.append(scanElement('span', label), scanElement('b', value));
  if (note) cell.append(scanElement('span', note));
  return cell;
}
function scanDetail(group, samples) {
  const body = scanElement('div', null, 'scan-detail');
  const path = {
    chat:'/v1/chat/completions', responses:'/v1/responses', anthropic:'/v1/messages',
    gemini:`/v1beta/models/${group.model.replace(/^models\//, '')}:streamGenerateContent?alt=sse`
  }[group.api] || '—';
  body.append(scanElement('code', `POST ${path}`), scanElement('p', 'Время в мс · медиана / p95 · число замеров', 'hint'));
  const stats = scanElement('div', null, 'scan-grid');
  for (const [key, label] of scanMetrics) {
    const {median, p95, count} = group[key];
    stats.append(scanCell(label, count ? `${scanValue(median)} / ${scanValue(p95)}` : '—', `n = ${count}`));
  }
  body.append(stats);
  for (const s of samples) {
    if (s.model !== group.model || s.api !== group.api) continue;
    const head = scanElement('div', null, 'spread scan-attempt');
    const result = scanElement('strong', s.error || (s.verified ? 'Верно' : 'Ответ не совпал с заданием'));
    result.dataset.tone = !s.ok ? 'bad' : s.verified ? 'ok' : 'warn';
    const protocol = s.status === 200 ? (s.stream ? ' · SSE' : ' · JSON') : '';
    head.append(scanElement('span', `№${s.repeat} · ${new Date(s.started * 1000).toLocaleTimeString('ru-RU')} · HTTP ${s.status ?? '—'}${protocol}`), result);
    const grid = scanElement('div', null, 'scan-grid');
    for (const [key, label] of scanMetrics) grid.append(scanCell(label, scanValue(s[key])));
    grid.append(scanCell('Вход / выход', `${number(s.input_tokens)} / ${number(s.output_tokens)}`),
      scanCell('Рассуждения', number(s.reasoning_tokens)), scanCell('Символы / фрагменты', `${number(s.chars)} / ${number(s.chunks)}`));
    body.append(head, grid);
  }
  return body;
}
function scanRows() {
  const {summary, samples} = scanReport;
  const order = $('scan-order').value;
  const score = group => {
    if (order === 'verified') return -group.verified / group.attempts;
    const value = group[order].median;
    return value == null ? Infinity : order === 'tps' ? -value : value;
  };
  const longest = Math.max(...summary.map(g => g.total_ms.median || 0));
  const opened = new Set(Array.from(all('#scan-rows details[open]'), el => el.dataset.key));
  const focused = document.activeElement.closest('#scan-rows details')?.dataset.key;
  const rows = [...summary].sort((a, b) => score(a) - score(b)).map(group => {
    const details = scanElement('details');
    details.dataset.key = JSON.stringify([group.model, group.api]);
    const head = scanElement('summary');
    const name = scanElement('span', null, 'scan-name');
    name.append(scanElement('code', group.model), scanElement('span', scanApi(group.api), 'badge'));
    head.append(name);
    for (const [label, count] of [['Ответы',group.ok], ['Верно',group.verified]]) {
      const cell = scanCell(label, `${count}/${group.attempts}`);
      cell.dataset.tone = count === group.attempts ? 'ok' : count || group.ok ? 'warn' : 'bad';
      head.append(cell);
    }
    for (const [key, label] of [['tps','TPS, ток/с'], ['ttft_ms','TTFT, мс'], ['total_ms','Всего, мс']]) {
      const stat = group[key];
      const cell = scanCell(label, scanValue(stat.median), `p95 ${scanValue(stat.p95)}`);
      if (key !== 'total_ms') cell.classList.add('scan-focus');
      head.append(cell);
    }
    const track = scanElement('span', null, 'scan-track');
    const duration = group.total_ms.median, first = group.ttft_ms.median;
    if (duration && longest) {
      const bar = scanElement('span');
      bar.style.width = 100 * duration / longest + '%';
      if (first == null || group.ttft_ms.count !== group.total_ms.count) bar.className = 'no-ttft';
      else bar.style.setProperty('--first', 100 * Math.min(1, first / duration) + '%');
      track.append(bar);
    }
    head.append(track);
    details.append(head);
    details.ontoggle = () => {
      if (details.open && details.childElementCount === 1) details.append(scanDetail(group, samples));
    };
    details.open = opened.has(details.dataset.key);
    return details;
  });
  $('scan-rows').replaceChildren(...rows);
  if (focused) rows.find(row => row.dataset.key === focused)?.firstElementChild.focus({preventScroll:true});
}
$('scan-order').onchange = scanRows;

function reportProtocol(data) {
  const protocol = data.protocol || data.api;
  return protocol === 'anthropic' || protocol === 'gemini' ? protocol : 'openai';
}
function showScan(data) {
  delete data.base_url;
  delete data.api_key;
  if (data.source === 'direct') {
    if (data.error) data.error = 'Проверка прервана из-за ошибки.';
    for (const sample of data.samples || []) {
      if (sample.error) sample.error = 'Ошибка запроса';
    }
  }
  const newJob = data.id !== scanReport?.id;
  scanReport = data;
  $('scan-report').hidden = !data.id;
  if (newJob) {
    $('scan-rows').replaceChildren();
    if (data.running && data.source === 'direct') {
      $('scan-direct').checked = true;
      scanProtocol.value = reportProtocol(data);
      if (scanProtocol.value === 'openai') scanForm.elements.api.value = data.api;
      $('scan-repeats').value = data.repeats;
      resetCatalog(true);
    } else if (data.running && !isDirect()) {
      scanInitialized = true;
      selectedModels = new Set(data.models);
      scanForm.elements.api.value = data.api;
      $('scan-repeats').value = data.repeats;
      scanModels();
    }
  }
  if (!data.id) return;
  set('scan-source', data.source === 'direct' ? `Напрямую · ${scanApi(reportProtocol(data))}` : 'Через пул');
  const count = data.samples.length, current = data.current;
  set('scan-status', data.error ? 'Серия прервана' : data.cancelled ? 'Проверка остановлена' : data.running ? 'Идёт проверка' : 'Проверка завершена');
  set('scan-done', `${count} из ${data.total}`);
  $('scan-progress').max = data.total;
  $('scan-progress').value = count;
  set('scan-current', current ? `${current.model} · ${scanApi(current.api)} · повтор ${current.repeat} из ${data.repeats}`
    : `Ответов: ${data.samples.filter(s => s.ok).length} · Верно: ${data.samples.filter(s => s.verified).length} · Ошибок: ${data.samples.filter(s => !s.ok).length}`);
  set('scan-error', data.error);
  $('scan-error').hidden = !data.error;
  $('scan-comparison').hidden = !count;
  $('scan-export').disabled = !count;
  const version = `${data.id}:${count}`;
  if (version !== scanVersion) {
    scanRows();
    scanVersion = version;
  }
}
async function loadScan() {
  if (view !== 'scanner' || scanBusy) return;
  const seq = ++scanSequence;
  try {
    const data = await request('scan');
    if (seq !== scanSequence) return;
    scanUnavailable = false;
    showScan(data);
    scanUpdated = new Date().toLocaleTimeString('ru-RU');
  } catch {
    if (seq !== scanSequence) return;
    scanUnavailable = true;
    if (scanReport?.id) {
      set('scan-status', `Нет связи · данные на ${scanUpdated}`);
      $('scan-export').disabled = true;
    }
  }
  scanControls();
}
async function scanCommand(action, payload) {
  if (scanBusy) return;
  scanBusy = true;
  scanSequence++;
  scanControls();
  const direct = action === 'start' && isDirect();
  try {
    const pending = post('scan/' + action, direct ? {...payload, ...credentials()} : payload);
    if (direct) resetCatalog(true);
    await pending;
  } catch (error) { toast(direct ? 'Не удалось запустить проверку. Загрузите модели заново.' : error.message); }
  finally {
    scanBusy = false;
    await loadScan();
    scanControls();
  }
}
scanForm.onsubmit = async event => {
  event.preventDefault();
  if ($('scan-start').disabled || !scanForm.reportValidity()) return;
  const models = [...selectedModels], api = selectedApi(), repeats = $('scan-repeats').valueAsNumber;
  const total = models.length * repeats * (api === 'both' ? 2 : 1);
  const seq = catalogSequence, route = isDirect() ? 'напрямую' : 'через пул';
  const warning = isDirect() ? httpWarning() : '';
  if (!await confirmAction('Запустить проверку', `${warning}Моделей: ${models.length}. Запросов ${route}: ${total}. Они расходуют токены по тарифу провайдера.${scanReport.id ? ' Предыдущий отчёт будет заменён.' : ''}`)) return;
  if (seq === catalogSequence && !$('scan-start').disabled) await scanCommand('start', {models, api, repeats});
};
$('scan-stop').onclick = () => scanCommand('stop', {id:scanReport.id});
$('scan-export').onclick = () => {
  const link = document.createElement('a');
  link.href = URL.createObjectURL(new Blob([JSON.stringify(scanReport, null, 2)], {type:'application/json'}));
  link.download = `xingchi-scan-${scanReport.id}.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};

$('provider-fields').disabled = true;
navigate();
async function tick() {
  if (!document.hidden) await Promise.all([refresh(), loadLog(), loadScan()]);
  setTimeout(tick, 2000);
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) { refresh(); loadScan(); } });
tick();

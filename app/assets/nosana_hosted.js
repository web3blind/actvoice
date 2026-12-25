'use strict';
(() => {
  const el = id => document.getElementById(id);
  let lang = new URLSearchParams(location.search).get('lang') === 'en' ? 'en' : 'ru';
  let csrf = '', connected = false, prepared = null, sessionId = null, state = null;
  let timer = null, approvalTimer = null, busy = false, consumed = false, blobURL = null;
  let revision = 0, refreshing = false, lastMessage = null;
  const messages = {
    idle: ['Подключено. Подготовьте сценарий.', 'Connected. Prepare your script.'],
    prepared: ['Котировка готова. Подтвердите оплату в течение 3 минут.', 'Quote ready. Approve within 3 minutes.'],
    running: ['Запуск и озвучка. Остановка выполняется автоматически.', 'Starting and rendering. The rental is stopped automatically.'],
    publishing: ['Публикация технического задания.', 'Publishing the technical job definition.'],
    starting: ['Запуск GPU.', 'Starting the GPU.'],
    rendering: ['Идёт озвучка.', 'Rendering speech.'],
    stopping: ['Запрошена остановка. Ожидаем подтверждения.', 'Stop requested. Waiting for verification.'],
    reconciling: ['Проверяем остановку и расчёты.', 'Checking stop and settlement.'],
    accounting_pending: ['Аренда завершена; расчёты ещё не подтверждены.', 'Rental finished; settlement is still pending.'],
    stopped_billing_unverified: ['Итоговые списания ещё не подтверждены. Проверьте счёт Nosana.', 'Final charges are not yet verified. Check your Nosana account.'],
    account_delta_over_cap: ['Расход превысил ограничение котировки. Новый запуск заблокирован.', 'Account spending exceeds the quote limit. New launch is blocked.'],
    reconciliation_required: ['Исход операции требует проверки. Не запускайте новую аренду.', 'The operation outcome needs reconciliation. Do not start a new rental.'],
    failed: ['Операция завершилась с ошибкой. Проверьте остановку и расчёты.', 'Operation failed. Check stop and settlement.'],
    cancelled: ['Подготовка отменена.', 'Preparation cancelled.'],
    stopped: ['Обработка завершена. Проверьте подтверждение остановки ниже.', 'Processing finished. Check stop verification below.'],
    done: ['Обработка завершена. Проверьте подтверждение остановки ниже.', 'Processing finished. Check stop verification below.']
  };
  function say(ru, en) {
    lastMessage = [ru, en];
    el('status').textContent = lastMessage[lang === 'ru' ? 0 : 1];
  }
  function invalidate() {
    revision += 1;
    clearTimeout(approvalTimer); prepared = null;
    el('review').hidden = true; el('consent').checked = false; el('start').disabled = true;
  }
  function controls() {
    el('fields').disabled = busy || consumed || !connected;
    el('key').disabled = busy || connected;
    el('connect').disabled = busy || connected || !csrf;
    el('disconnect').disabled = busy || !connected || (consumed && (!state || state.teardown_verified !== true));
    el('start').disabled = busy || consumed || !prepared || !el('consent').checked;
    el('refresh').disabled = busy || !connected;
    const hasAttempt = connected && !!sessionId && consumed;
    el('stop').disabled = busy || !hasAttempt || state?.teardown_verified === true;
    el('reconcile').disabled = busy || !hasAttempt;
  }
  function clearAudio() {
    if (blobURL) URL.revokeObjectURL(blobURL);
    blobURL = null; el('save').hidden = true; el('save').removeAttribute('href');
    el('download').hidden = true;
  }
  async function request(path, body) {
    const response = await fetch('/nosana/api/' + path, {
      method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin',
      cache: 'no-store', redirect: 'error',
      headers: body === undefined ? {} : {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
      ...(body === undefined ? {} : {body: JSON.stringify(body)})
    });
    if (!response.ok) throw response.status;
    return response;
  }
  function failure(code, mutation = false) {
    if (code === 401 || code === 403) {
      invalidate(); connected = false; csrf = ''; clearTimeout(timer); clearAudio();
      say('Доступ отклонён. Перезагрузите страницу для восстановления сессии. Запуск не повторяется автоматически.', 'Access rejected. Reload the page to recover the session. A launch is never replayed automatically.');
    } else if (mutation) {
      say('Ответ не получен или операция отклонена. Обновите состояние и проверьте остановку; не повторяйте запуск.', 'Response missing or operation rejected. Refresh status and check stop; do not repeat the launch.');
    } else {
      say('Запрос не выполнен. Проверьте соединение и данные. Для проверки аренды используйте «Обновить состояние».', 'Request failed. Check connection and input. Use Refresh status to check the rental.');
    }
    controls();
  }
  function showState() {
    if (!state) return;
    const labels = messages[state.phase];
    if (consumed && ['idle', 'prepared'].includes(state.phase)) {
      say('Исход запуска не подтверждён. Проверьте остановку и счёт Nosana; не повторяйте запуск.', 'Launch outcome is not confirmed. Check stop and your Nosana account; do not repeat the launch.');
    } else if (labels) say(...labels);
    else say('Состояние требует проверки.', 'Status needs verification.');
    const stopped = state.teardown_verified === true;
    el('verification').textContent = stopped
      ? (lang === 'ru' ? 'Остановка аренды подтверждена.' : 'Rental stop verified.')
      : (lang === 'ru' ? 'Остановка аренды пока не подтверждена.' : 'Rental stop not yet verified.');
    if (state.account_spending_delta_usd != null) {
      el('verification').textContent += (lang === 'ru' ? ' Изменение расходов счёта, USD: ' : 'Account spending delta, USD: ') + String(state.account_spending_delta_usd)
        + (lang === 'ru' ? '. Это не подтверждённый счёт за задание.' : '. This is not a verified per-job bill.');
    }
    el('download').hidden = !(state.download_ready === true && state.render_succeeded === true);
  }
  async function refresh() {
    if (refreshing || !connected) return;
    refreshing = true; clearTimeout(timer);
    try {
      state = await (await request('status')).json();
      sessionId = state.session_id || sessionId;
      if (!['idle', 'prepared'].includes(state.phase)) { consumed = true; invalidate(); }
      showState(); controls();
      if (['running', 'publishing', 'starting', 'rendering', 'stopping', 'reconciling', 'accounting_pending', 'reconciliation_required'].includes(state.phase)) {
        timer = setTimeout(refresh, state.phase === 'reconciliation_required' ? 15000 : 3000);
      }
    } catch (error) { failure(error); }
    finally { refreshing = false; }
  }
  async function loadConnected() {
    const markets = await (await request('markets')).json();
    el('market').replaceChildren();
    for (const market of markets) {
      const option = document.createElement('option'); option.value = market.address;
      option.textContent = market.name; el('market').append(option);
    }
    await refresh();
    if (!consumed) el('title').focus();
  }
  function project() {
    const source = el('text').value.split(/\r?\n/).filter(line => line.trim());
    if (!source.length || source.length > 100) throw 400;
    const lines = source.map((line, i) => {
      const match = /^(Ryan|Vivian):\s*(.+)$/.exec(line);
      if (!match) throw 400;
      return {id: 'line-' + i, speaker_id: match[1].toLowerCase(), text: match[2], pause_after_ms: 500};
    });
    return {title: el('title').value, language: el('language').value,
      characters: ['Ryan', 'Vivian'].map(name => ({id: name.toLowerCase(), name, provider: 'nosana', voice: name})),
      scenes: [{id: 'scene', title: el('title').value, ambience: null, cues: [], lines}]};
  }
  function showQuote() {
    if (!prepared) return;
    const quote = prepared.quote;
    el('quote').textContent = lang === 'ru'
      ? `Котировка с комиссиями: USD ${quote.maximum_quoted_usd}. Аренда: ${quote.timeout || el('seconds').value} с. Рынок: ${quote.name || el('market').selectedOptions[0]?.textContent}.`
      : `Quote including fees: USD ${quote.maximum_quoted_usd}. Rental: ${quote.timeout || el('seconds').value} s. Market: ${quote.name || el('market').selectedOptions[0]?.textContent}.`;
  }
  function translate() {
    document.documentElement.lang = lang;
    document.querySelectorAll('[data-ru]').forEach(node => { node.textContent = node.dataset[lang]; });
    document.querySelectorAll('[data-lang]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.lang === lang)));
    el('home').href = '/?lang=' + lang; el('guide').href = '/mcp-guide?lang=' + lang;
    showQuote();
    if (state) showState();
    if (lastMessage) el('status').textContent = lastMessage[lang === 'ru' ? 0 : 1];
  }
  document.querySelectorAll('[data-lang]').forEach(button => button.onclick = () => {
    lang = button.dataset.lang;
    history.replaceState(null, '', '/nosana?lang=' + lang);
    translate();
  });
  el('connect').onclick = async () => {
    if (busy || connected || !csrf) return;
    invalidate(); clearTimeout(timer); clearAudio();
    let key = el('key').value; el('key').value = '';
    if (!key || key.length > 4096 || !/^[\x21-\x7e]+$/.test(key)) {
      key = ''; say('Введите временный ключ API Nosana.', 'Enter a temporary Nosana API key.'); return;
    }
    busy = true; controls();
    try {
      const pending = request('connect', {key}); key = '';
      await pending; connected = true; await loadConnected();
    } catch (error) { failure(error); }
    finally { key = ''; busy = false; controls(); }
  };
  el('editor').addEventListener('input', invalidate);
  el('editor').addEventListener('change', invalidate);
  el('editor').onsubmit = async event => {
    event.preventDefault(); if (busy || consumed || !connected) return;
    invalidate(); const version = revision; busy = true; controls();
    try {
      const currentProject = project();
      const quote = await (await request('preview', {project: currentProject, market: el('market').value,
        seconds: Number(el('seconds').value), cap_usd: el('cap').value})).json();
      if (version !== revision) return;
      prepared = quote; sessionId = quote.session_id;
      showQuote(); el('script').textContent = el('text').value;
      approvalTimer = setTimeout(() => {
        invalidate(); say('Подтверждение истекло. Получите новую котировку.', 'Approval expired. Request a new quote.');
      }, 180000);
      el('review').hidden = false; el('review-heading').focus(); say(...messages.prepared);
    } catch (error) { failure(error); }
    finally { busy = false; controls(); }
  };
  el('consent').onchange = controls;
  el('start').onclick = async () => {
    if (!prepared || !el('consent').checked || busy || consumed) return;
    const payload = {session_id: prepared.session_id, approval: prepared.approval, consent: 'publish-and-charge-my-nosana-account'};
    consumed = true; invalidate(); busy = true; controls(); say(...messages.running);
    try { await request('start', payload); await refresh(); }
    catch (error) { failure(error, true); }
    finally { busy = false; controls(); }
  };
  el('refresh').onclick = refresh;
  for (const action of ['stop', 'reconcile']) {
    el(action).onclick = async () => {
      if (!sessionId || busy || !connected) return;
      busy = true; controls();
      try { await request(action, {session_id: sessionId}); await refresh(); }
      catch (error) { failure(error, true); }
      finally { busy = false; controls(); }
    };
  }
  el('download').onclick = async () => {
    el('download').disabled = true;
    try {
      const response = await request('download');
      if (!(response.headers.get('content-type') || '').startsWith('audio/mpeg')) throw 502;
      if (blobURL) URL.revokeObjectURL(blobURL);
      blobURL = URL.createObjectURL(await response.blob());
      el('save').href = blobURL; el('save').hidden = false; el('save').focus();
    } catch (error) { failure(error); }
    finally { el('download').disabled = false; }
  };
  el('disconnect').onclick = async () => {
    if (busy || !connected) return;
    busy = true; controls();
    try {
      await request('disconnect', {}); connected = false; clearTimeout(timer); invalidate(); clearAudio();
      say('Сессия завершена. Отзовите временный ключ в Nosana.', 'Session disconnected. Revoke the temporary key in Nosana.');
      el('key').disabled = false; el('key').focus();
    } catch (error) { failure(error); }
    finally { busy = false; controls(); }
  };
  async function initialize() {
    if (location.protocol !== 'https:') {
      say('Для подключения ключа требуется HTTPS.', 'HTTPS is required to connect a key.'); return;
    }
    busy = true;
    try {
      const session = await (await request('session')).json();
      csrf = session.csrf; connected = session.authenticated === true;
      if (connected) await loadConnected();
      else say('Введите временный ключ своего счёта Nosana.', 'Enter a temporary key for your own Nosana account.');
    } catch (error) { failure(error); }
    finally { busy = false; controls(); }
  }
  window.addEventListener('pagehide', () => {
    csrf = ''; connected = false; el('key').value = ''; clearTimeout(timer); invalidate(); clearAudio();
  });
  window.addEventListener('pageshow', event => { if (event.persisted) initialize(); });
  translate(); initialize();
})();

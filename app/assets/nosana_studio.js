'use strict';
(() => {
  const el = id => document.getElementById(id);
  let lang = 'ru', capability = '', prepared = null, sessionId = null, timer = null, approvalTimer = null, busy = false, consumed = false, blobURL = null;
  const say = (ru, en) => { el('status').textContent = lang === 'ru' ? ru : en; };
  const phaseNames = {
    prepared:['Котировка готова. Подтвердите оплату в течение 3 минут.','Quote ready. Approve within 3 minutes.'],
    running:['Публикация, запуск и озвучка. Остановка и проверка расчётов выполняются автоматически.','Publishing, starting and rendering. Stop and reconciliation are automatic.'],
    stopped_billing_unverified:['Аренда остановлена; окончательные списания ещё не подтверждены. Проверьте счёт Nosana.','Rental stopped; final charges are not yet verified. Check your Nosana account.'],
    account_delta_over_cap:['Расход превысил ограничение котировки. Проверьте расчёты; новый запуск заблокирован.','Account spending exceeds the quote limit. Check settlement; new launch is blocked.'],
    failed:['Операция завершилась с ошибкой. Проверьте остановку и расчёты. Не запускайте повторно.','Operation failed. Check stop and settlement. Do not start again.'],
    stopped:['Аренда остановлена.','Rental stopped.'],
    done:['Обработка завершена.','Processing complete.'],
    idle:['Подключено. Подготовьте сценарий.','Connected. Prepare your script.']
  };
  function invalidate() {
    clearTimeout(approvalTimer);
    prepared = null;
    el('review').hidden = true; el('consent').checked = false; el('start').disabled = true;
  }
  function lock(value) {
    busy = value; el('fields').disabled = value || consumed || !capability;
    el('connect').disabled = value;
    el('start').disabled = value || !prepared || !el('consent').checked;
  }
  async function request(path, body) {
    const response = await fetch('/nosana/api/' + path, {method:body === undefined ? 'GET' : 'POST',
      credentials:'same-origin', cache:'no-store', redirect:'error',
      headers:{'X-ActVoice-Session':capability, ...(body === undefined ? {} : {'Content-Type':'application/json'})},
      ...(body === undefined ? {} : {body:JSON.stringify(body)})});
    if (!response.ok) throw response.status;
    return response;
  }
  function failure(code, mutation = false) {
    if (code === 401 || code === 403) {
      invalidate(); capability = ''; el('fields').disabled = true;
      clearTimeout(timer); el('refresh').disabled = true; el('stop').disabled = true;
      say('Доступ отклонён. Введите код сессии заново. Запуск не повторяется автоматически.', 'Access rejected. Enter the session code again. A launch is never replayed automatically.');
    } else if (mutation) say('Ответ не получен или операция отклонена. Обновите состояние и проверьте расчёты; не повторяйте запуск.', 'Response missing or operation rejected. Refresh status and check charges; do not repeat the launch.');
    else say('Запрос не выполнен. Проверьте соединение и введённые данные. Для состояния используйте «Обновить».', 'Request failed. Check connection and input. Use Refresh to check status.');
  }
  async function refresh() {
    clearTimeout(timer);
    try {
      const state = await (await request('status')).json();
      sessionId = state.session_id || sessionId;
      const labels = phaseNames[state.phase];
      if (labels) say(...labels);
      else say('Состояние: ' + state.phase, 'Status: ' + state.phase);
      el('download').hidden = !state.download_ready;
      const active = ['running','publishing','starting','rendering','stopping','reconciling'].includes(state.phase);
      el('stop').disabled = !sessionId || ['idle','cancelled','done','stopped'].includes(state.phase);
      if (!['idle','prepared'].includes(state.phase)) { consumed = true; invalidate(); lock(false); }
      if (state.phase === 'stopped_billing_unverified' && !state.download_ready) {
        say('Аренда остановлена, готового аудио нет. Проверьте списания; не повторяйте запуск.', 'Rental stopped without completed audio. Check charges; do not repeat the launch.');
      }
      if (active) timer = setTimeout(refresh, 3000);
    } catch (error) { failure(error); }
  }
  function project() {
    const lines = el('text').value.split(/\r?\n/).filter(line => line.trim()).map((line, i) => {
      const match = /^(Ryan|Vivian):\s*(.+)$/.exec(line);
      if (!match) throw 400;
      return {id:'line-' + i, speaker_id:match[1].toLowerCase(), text:match[2], pause_after_ms:500};
    });
    if (!lines.length) throw 400;
    return {title:el('title').value, language:el('language').value,
      characters:['Ryan','Vivian'].map(name => ({id:name.toLowerCase(), name, provider:'nosana', voice:name})),
      scenes:[{id:'scene', title:el('title').value, ambience:null, cues:[], lines}]};
  }
  document.querySelectorAll('[data-lang]').forEach(button => button.onclick = () => {
    lang = button.dataset.lang; document.documentElement.lang = lang;
    document.querySelectorAll('[data-ru]').forEach(node => { node.textContent = node.dataset[lang]; });
    document.querySelectorAll('[data-lang]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.lang === lang)));
  });
  el('connect').onclick = async () => {
    invalidate(); clearTimeout(timer);
    if (blobURL) URL.revokeObjectURL(blobURL);
    blobURL = null; el('save').hidden = true; el('save').removeAttribute('href'); el('download').hidden = true;
    capability = el('session').value; el('session').value = ''; lock(true);
    try {
      const markets = await (await request('markets')).json();
      el('market').replaceChildren();
      for (const market of markets) {
        const option = document.createElement('option'); option.value = market.address || market.market || market.id;
        option.textContent = market.name; el('market').append(option);
      }
      el('refresh').disabled = false; await refresh();
    } catch (error) { failure(error); capability = ''; }
    finally { lock(false); }
  };
  el('editor').addEventListener('input', invalidate);
  el('editor').onsubmit = async event => {
    event.preventDefault(); if (busy || consumed) return; invalidate(); lock(true);
    try {
      const currentProject = project();
      const quote = await (await request('preview', {project:currentProject, market:el('market').value,
        seconds:Number(el('seconds').value), cap_usd:el('cap').value})).json();
      prepared = quote; sessionId = quote.session_id;
      el('quote').textContent = (lang === 'ru'
        ? `Котировка: USD ${quote.quote.maximum_quoted_usd}. Аренда: ${quote.quote.timeout || el('seconds').value} с. Рынок: ${quote.quote.name || el('market').selectedOptions[0].textContent}.`
        : `Quote: USD ${quote.quote.maximum_quoted_usd}. Rental: ${quote.quote.timeout || el('seconds').value} s. Market: ${quote.quote.name || el('market').selectedOptions[0].textContent}.`);
      approvalTimer = setTimeout(() => {
        invalidate(); say('Подтверждение истекло. Получите новую котировку.', 'Approval expired. Request a new quote.');
      }, 180000);
      el('publication').textContent = quote.publication_notice;
      el('script').textContent = el('text').value;
      el('review').hidden = false; el('review-heading').focus(); say(...phaseNames.prepared);
    } catch (error) { failure(error); }
    finally { lock(false); }
  };
  el('consent').onchange = () => { el('start').disabled = busy || !prepared || !el('consent').checked; };
  el('start').onclick = async () => {
    if (!prepared || !el('consent').checked || busy || consumed) return;
    const payload = {session_id:prepared.session_id, approval:prepared.approval, consent:'publish-and-charge-my-nosana-account'};
    consumed = true; invalidate(); lock(true); say(...phaseNames.running);
    try { await request('start', payload); await refresh(); }
    catch (error) { failure(error, true); }
    finally { el('refresh').disabled = !capability; lock(false); }
  };
  el('refresh').onclick = refresh;
  el('stop').onclick = async () => {
    if (!sessionId || busy) return; lock(true); el('stop').disabled = true;
    try { await request('stop', {session_id:sessionId}); await refresh(); }
    catch (error) { failure(error, true); }
    finally { lock(false); }
  };
  el('download').onclick = async () => {
    el('download').disabled = true;
    try {
      const result = await request('download');
      if (!(result.headers.get('content-type') || '').startsWith('audio/mpeg')) throw 502;
      if (blobURL) URL.revokeObjectURL(blobURL);
      blobURL = URL.createObjectURL(await result.blob());
      el('save').href = blobURL; el('save').hidden = false; el('save').focus();
    } catch (error) { failure(error); }
    finally { el('download').disabled = false; }
  };
  window.addEventListener('pagehide', () => { capability = ''; clearTimeout(timer); invalidate(); if (blobURL) URL.revokeObjectURL(blobURL); });
})();

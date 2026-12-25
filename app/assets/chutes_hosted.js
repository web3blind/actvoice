'use strict';
const el = id => document.getElementById(id);
let nonce = null, timer = null, ui = 'ru', active = false, audioURL = null;
const tr = (ru, en) => ui === 'en' ? en : ru;
function clearApproval() {
  nonce = null;
  clearTimeout(timer);
  el('api-key').value = '';
  el('key-scope').checked = el('consent').checked = false;
  el('render').disabled = true;
  el('review').hidden = true;
  el('quote-text').textContent = '';
}
function clearDownload() {
  if (audioURL) URL.revokeObjectURL(audioURL);
  audioURL = null;
  el('download').removeAttribute('href');
  el('download').hidden = true;
}
function reset() {
  clearApproval(); clearDownload(); el('status').textContent = '';
}
function busy(value) {
  active = value;
  for (const id of ['text', 'language', 'preview', 'disconnect', 'api-key', 'key-scope', 'consent']) el(id).disabled = value;
  document.querySelectorAll('[data-lang]').forEach(button => {button.disabled = value;});
  update();
}
function update() {
  el('render').disabled = active || !nonce || !el('consent').checked || !el('key-scope').checked ||
    !/^cpk_[a-f0-9]{32}\.[a-f0-9]{32}\.[A-Za-z0-9]{32}$/.test(el('api-key').value);
}
async function post(path, body) {
  const response = await fetch('/chutes/' + path, {method: 'POST', credentials: 'same-origin',
    redirect: 'error', cache: 'no-store', headers: {'Content-Type': 'application/json',
      'X-CSRF-Token': document.querySelector('meta[name=csrf]').content}, body: JSON.stringify(body)});
  if (!response.ok) throw response.status;
  return response;
}
for (const id of ['api-key', 'consent', 'key-scope']) el(id).addEventListener('input', update);
el('text').oninput = el('language').onchange = reset;
document.querySelectorAll('[data-lang]').forEach(button => button.onclick = () => {
  reset(); ui = button.dataset.lang; document.documentElement.lang = ui;
  document.title = tr('ActVoice — Chutes с вашим ключом', 'ActVoice — Chutes with your key');
  document.querySelectorAll('[data-ru]').forEach(node => {node.textContent = node.dataset[ui];});
  document.querySelectorAll('[data-lang]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.lang === ui)));
});
const initialLocale = new URLSearchParams(location.search).get('lang');
if (initialLocale === 'ru' || initialLocale === 'en') {
  document.querySelector(`[data-lang="${initialLocale}"]`).click();
  el('language').value = initialLocale;
}
el('preview').onclick = async () => {
  reset(); busy(true);
  try {
    const response = await post('preview', {text: el('text').value, language: el('language').value});
    const quote = await response.json(); nonce = quote.nonce;
    el('quote-info').textContent = tr(`Язык: ${quote.language}. Не более ${quote.calls} платных запросов.`, `Language: ${quote.language}. At most ${quote.calls} billable requests.`);
    el('quote-text').textContent = quote.text;
    el('pricing').textContent = tr(
      `Ориентировочный тариф USD: $${quote.tariff.usd_per_compute_second} за вычислительную секунду, $${quote.tariff.usd_per_compute_hour}/час. Снимок: ${quote.tariff.as_of}. Это не точная цена сцены.`,
      `Estimated USD tariff: $${quote.tariff.usd_per_compute_second} per compute second, $${quote.tariff.usd_per_compute_hour}/hour. Snapshot: ${quote.tariff.as_of}. Not an exact scene price.`);
    el('review').hidden = false; el('review-heading').focus();
    timer = setTimeout(() => {clearApproval(); el('status').textContent = tr('Подтверждение истекло. Проверьте сцену снова.', 'Approval expired. Preview the scene again.');}, quote.expires_seconds * 1000);
  } catch (error) {
    el('status').textContent = error === 400 ? tr('Проверьте формат и длину строк.', 'Check line format and length.') : tr('Проверка недоступна. Обновите страницу или попробуйте позже. Озвучка не запускалась.', 'Preview unavailable. Reload or try later. Rendering was not started.');
  } finally {busy(false);}
};
el('render').onclick = async () => {
  update(); if (el('render').disabled) return;
  const body = {nonce, consent: 'approve-exact-scene-and-charge-my-chutes-account',
    api_key: el('api-key').value, key_scope: 'my-temporary-invocation-only-key'};
  clearApproval(); clearDownload(); busy(true);
  el('status').textContent = tr('Идёт озвучка. Не закрывайте страницу.', 'Rendering. Keep this page open.');
  try {
    // fetch serializes synchronously; discard the temporary object immediately afterwards.
    const pending = post('render', body); body.api_key = '';
    const response = await pending;
    if (!(response.headers.get('content-type') || '').startsWith('audio/mpeg')) throw Error();
    const blob = await response.blob();
    if (blob.size > 30000000 || blob.size === 0) throw Error();
    audioURL = URL.createObjectURL(blob);
    el('download').href = audioURL;
    const partial = response.headers.get('X-ActVoice-Result') === 'partial';
    el('download').download = partial ? 'scene-partial.mp3' : 'scene.mp3';
    el('download').hidden = false;
    el('status').textContent = partial ? tr(
      `Сохранены ${response.headers.get('X-ActVoice-Completed-Lines')} из ${response.headers.get('X-ActVoice-Total-Lines')} реплик. Скачайте готовую часть и проверьте списания в Chutes. Автоматического повтора нет.`,
      `Saved ${response.headers.get('X-ActVoice-Completed-Lines')} of ${response.headers.get('X-ActVoice-Total-Lines')} lines. Download the completed part and check Chutes charges. No automatic retry.`) : tr('Сцена готова.', 'Scene ready.');
    el('download').focus();
  } catch (error) {
    el('status').textContent = error === 409 ? tr('Подтверждение истекло, сервис занят или запуск был недавно. Проверьте списания перед новой попыткой.', 'Approval expired, service busy or a recent launch exists. Check charges before trying again.') : tr('Результат не получен. Возможны списания. Проверьте Chutes перед новым запуском; автоматического повтора нет.', 'Result not received. Charges are possible. Check Chutes before another launch; no automatic retry.');
  } finally {body.api_key = ''; busy(false);}
};
el('disconnect').onclick = async () => {
  reset(); busy(true);
  try {await post('disconnect', {}); location.replace('/chutes');}
  catch {el('status').textContent = tr('Сессия не очищена. Обновите страницу. Отзовите ключ в Chutes.', 'Session not cleared. Reload and revoke your key in Chutes.'); busy(false);}
};
window.addEventListener('pageshow', () => {if (!active) reset();});
window.addEventListener('pagehide', () => {el('api-key').value = ''; clearApproval(); clearDownload();});

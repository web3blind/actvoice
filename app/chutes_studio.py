"""Private single-worker sidecar; reverse proxy only the explicit OAuth routes."""

import asyncio
import html
import json
from contextlib import asynccontextmanager
import os
import sqlite3
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.responses import HTMLResponse

from app import chutes_oauth as oauth
from app.chutes_limits import Allowance, LimitError, ledger_path
from app.chutes_render import (AuthorizationRejected, ChutesRenderError, PartialRenderError,
                               TARIFF, parse_script, preflight, render_script)


def _unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('Duplicate JSON field')
        obj[key] = value
    return obj


async def payload(request, fields):
    if request.headers.get('content-type') != 'application/json' or request.query_params:
        raise HTTPException(400, 'Invalid request')
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 100_000:
            raise HTTPException(413, 'Scene too large')
        data.extend(chunk)
    try:
        # Ambiguous text/consent fields must not be resolved by last-value wins.
        obj = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_fields)
        if type(obj) is not dict or set(obj) != fields or not all(type(v) is str for v in obj.values()):
            raise ValueError
        for value in obj.values():
            value.encode('utf-8')
        return obj
    except (ValueError, RecursionError):
        raise HTTPException(400, 'Invalid request') from None


def create_app():
    if os.getenv('ACTVOICE_CHUTES_ENABLE') != '1':
        raise RuntimeError('Chutes is disabled')
    state = Path(os.environ['ACTVOICE_CHUTES_STATE'])
    if not state.is_absolute() or state.is_symlink() or not state.is_dir() or state.stat().st_mode & 0o077:
        raise RuntimeError('Use a private state directory')
    app = oauth.create_app()
    allowance = Allowance(ledger_path(state))
    in_flight = set()
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def drain(application):
        async with previous(application) as context:
            try:
                yield context
            finally:
                if in_flight:
                    await asyncio.gather(*(asyncio.shield(t) for t in in_flight), return_exceptions=True)

    app.router.lifespan_context = drain

    @app.middleware('http')
    async def privacy(request, call_next):
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        return response

    @app.get('/studio')
    async def studio(request: Request):
        oauth.identity(request)
        return HTMLResponse(PAGE.replace('CSRF_VALUE', html.escape(oauth.csrf(request))), headers={
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'Content-Security-Policy': "default-src 'none'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })

    @app.get('/studio.js')
    async def script():
        return Response(JS, media_type='application/javascript')

    @app.post('/studio/preview')
    async def preview(request: Request):
        sub, _ = oauth.identity(request)
        # Authenticate/rate-limit before parsing a body or spawning a media probe.
        if hasattr(app.state, 'chutes_oauth'):
            app.state.chutes_oauth.rate(('preview', oauth.csrf(request)), 12)
            app.state.chutes_oauth.rate(('preview-global',), 60)
        item = await payload(request, {'text', 'language'})
        text, lang = item['text'], item['language']
        if lang not in ('ru', 'en'):
            raise HTTPException(400, 'Invalid language')
        try:
            lines = parse_script(text)
            budget = await asyncio.to_thread(preflight, text, lang)
        except ChutesRenderError:
            raise HTTPException(503, "Audio processing unavailable; no request sent") from None
        except ValueError:
            raise HTTPException(400, 'Invalid script') from None
        try:
            nonce = allowance.preview(sub, oauth.csrf(request), text, lang, len(lines))
        except LimitError:
            raise HTTPException(429, 'Busy') from None
        asyncio.get_running_loop().call_later(180, allowance.expire, allowance.owner(sub), nonce)
        return {'nonce': nonce, 'calls': len(lines), 'language': lang, 'text': text,
                'tariff': TARIFF, 'budget_seconds': budget}

    @app.post('/studio/render')
    async def render(request: Request):
        sub, _ = oauth.identity(request)
        item = await payload(request, {'nonce', 'consent'})
        if item['consent'] != 'charge-my-chutes-account':
            raise HTTPException(400, 'Approval required')
        try:
            text, lang = allowance.inspect(sub, oauth.csrf(request), item['nonce'])
            budget = await asyncio.to_thread(preflight, text, lang)
            authorized_sub, token = await oauth.ensure_access(request, minimum_seconds=budget)
            if authorized_sub != sub:
                raise HTTPException(401, 'Sign in again and approve a new preview')
            text, lang = allowance.admit(sub, oauth.csrf(request), item['nonce'])
        except LimitError:
            raise HTTPException(409, 'Expired approval, busy or recent request') from None
        except sqlite3.Error:
            raise HTTPException(503, 'Accounting unavailable') from None
        except ChutesRenderError:
            raise HTTPException(503, 'Audio processing unavailable; no request sent') from None
        async def supervised():
            try:
                return await asyncio.to_thread(allowance.run_reserved, sub, render_script, text, lang, token)
            except PartialRenderError as partial:
                headers = {'X-ActVoice-Result': 'partial',
                           'X-ActVoice-Completed-Lines': str(partial.completed),
                           'X-ActVoice-Total-Lines': str(partial.total),
                           'Content-Disposition': 'attachment; filename="scene-partial.mp3"'}
                if partial.authorization_rejected:
                    allowance.pending.pop(allowance.owner(sub), None)
                    invalidation = await oauth.invalidate(request)
                    # Keep session deletion cookies while returning already-completed audio.
                    result = Response(partial.audio, media_type='audio/mpeg', headers=headers)
                    for key, value in invalidation.raw_headers:
                        if key.lower() == b'set-cookie':
                            result.raw_headers.append((key, value))
                    return result
                return Response(partial.audio, media_type='audio/mpeg', headers=headers)
            except AuthorizationRejected:
                allowance.pending.pop(allowance.owner(sub), None)
                return await oauth.invalidate(request)
            except Exception:
                return None

        # Keep authorization cleanup alive even if the HTTP caller disconnects.
        task = asyncio.create_task(supervised())
        in_flight.add(task)
        task.add_done_callback(in_flight.discard)
        try:
            mp3 = await asyncio.shield(task)
            if isinstance(mp3, Response):
                return mp3
            if not mp3:
                raise ValueError
        except Exception:
            raise HTTPException(502, 'Charge possible. Check usage before another request.') from None
        return Response(mp3, media_type='audio/mpeg', headers={
            'Content-Disposition': 'attachment; filename="scene.mp3"', 'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff',
        })

    return app


PAGE = '''<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf" content="CSRF_VALUE"><title>Озвучить сцену — ActVoice</title>
<main><nav aria-label="Language / Язык"><button type="button" data-ui-lang="ru" aria-pressed="true">Русский</button> <button type="button" data-ui-lang="en" aria-pressed="false">English</button></nav><h1 data-ru="Озвучить сцену через Chutes" data-en="Render a scene with Chutes">Озвучить сцену через Chutes</h1>
<p data-ru="Используйте только согласованный текст. Каждая строка начинается с Ryan: или Vivian: и содержит одну реплику. До 64 строк, 240 символов в строке с именем и 12000 символов речи на сцену; до 30 минут аудио." data-en="Use approved text only. Start each line with Ryan: or Vivian:. Up to 64 lines, 240 characters per line including the speaker, 12000 speech characters per scene and 30 minutes of audio.">Используйте только согласованный текст. Каждая строка начинается с Ryan: или Vivian: и содержит одну реплику. До 64 строк, 240 символов в строке с именем и 12000 символов речи на сцену; до 30 минут аудио.</p>
<label for="text" data-ru="Сценарий" data-en="Script">Сценарий</label><br><textarea id="text" rows="9" cols="26" maxlength="30848" spellcheck="false" autocomplete="off"></textarea><br>
<label for="language" data-ru="Язык" data-en="Speech language">Язык</label> <select id="language"><option value="ru">Русский</option><option value="en">English</option></select>
<button type="button" id="preview" data-ru="Проверить без озвучки" data-en="Preview without rendering">Проверить без озвучки</button>
<p data-ru="Модель AudioDojo Qwen3-TTS. При запуске реплики получит Chutes. Оплата с вашего аккаунта по фактическому использованию. Дневной квоты запусков и реплик нет. Одновременно доступен один запуск на аккаунт и два на сервис; не чаще раза в минуту. При сбое возможны списания; автоматического повтора нет." data-en="AudioDojo Qwen3-TTS. Chutes receives your dialogue when rendering starts. Your account is charged for actual usage. No daily launch or line quota. One concurrent launch per account, two per service, no more than once per minute. A failure may still incur charges; there is no automatic retry.">Модель AudioDojo Qwen3-TTS. При запуске реплики получит Chutes. Оплата с вашего аккаунта по фактическому использованию. Дневной квоты запусков и реплик нет. Одновременно доступен один запуск на аккаунт и два на сервис; не чаще раза в минуту. При сбое возможны списания; автоматического повтора нет.</p>
<a href="https://chutes.ai/models/d6c66e0a-3e04-595b-825c-f3a65e50b2c7" target="_blank" rel="noreferrer" data-ru="Тариф модели (новая вкладка)" data-en="Model pricing (new tab)">Тариф модели (новая вкладка)</a>
<p data-ru="Ориентировочный тариф USD: $0.000625 за вычислительную секунду ($2.25/час), снимок 24.12.2026. Это оценка тарифа, не счёт и не цена секунды аудио. Время вычислений и итоговая сумма заранее неизвестны; тариф может измениться." data-en="Indicative USD rate: $0.000625 per compute second ($2.25/hour), snapshot 24 Dec 2026. This is not an invoice or a price per second of audio. Compute time and the final total are unknown; rates may change.">Ориентировочный тариф USD: $0.000625 за вычислительную секунду ($2.25/час), снимок 24.12.2026. Это оценка тарифа, не счёт и не цена секунды аудио. Время вычислений и итоговая сумма заранее неизвестны; тариф может измениться.</p>
<p><a href="https://chutes.ai/account/usage/" target="_blank" rel="noreferrer" data-ru="Использование и фактические списания Chutes (новая вкладка)" data-en="Chutes usage and actual charges (new tab)">Использование и фактические списания Chutes (новая вкладка)</a></p>
<section hidden id="review"><h2 tabindex="-1" id="heading" data-ru="Проверка перед оплатой" data-en="Review before spending">Проверка перед оплатой</h2><div id="summary"></div>
<label><input type="checkbox" id="consent"> <span data-ru="Разрешаю списание с моего счёта Chutes за эти реплики." data-en="I approve charging my Chutes account for these lines.">Разрешаю списание с моего счёта Chutes за эти реплики.</span></label>
<button type="button" id="render" disabled data-ru="Озвучить за мой счёт" data-en="Render and charge my account">Озвучить за мой счёт</button></section>
<p id="status" role="status"></p><a id="download" download="scene.mp3" hidden data-ru="Скачать MP3" data-en="Download MP3">Скачать MP3</a>
<p><a href="/chutes-login" id="signin" data-ru="Вернуться к входу в Chutes" data-en="Return to Chutes sign-in">Вернуться к входу в Chutes</a> · <a href="/" data-ru="На главную" data-en="ActVoice home">На главную</a></p>
<p><button type="button" id="disconnect" data-ru="Отключить Chutes" data-en="Disconnect Chutes">Отключить Chutes</button></p>
<noscript data-ru="Для проверки и подтверждения требуется JavaScript." data-en="JavaScript is required for preview and approval.">Для проверки и подтверждения требуется JavaScript.</noscript></main><script src="/studio.js"></script></html>'''

JS = ''''use strict';
const el = id => document.getElementById(id);
let nonce = null;
let uiLanguage = 'ru';
const tr = (ru, en) => uiLanguage === 'en' ? en : ru;
document.querySelectorAll('[data-ui-lang]').forEach(button => button.onclick = () => {
  uiLanguage = button.dataset.uiLang;
  document.documentElement.lang = uiLanguage;
  document.title = tr('Озвучить сцену — ActVoice', 'Render a scene — ActVoice');
  document.querySelectorAll('[data-ru]').forEach(node => { node.textContent = node.dataset[uiLanguage]; });
  document.querySelectorAll('[data-ui-lang]').forEach(node => node.setAttribute('aria-pressed', String(node.dataset.uiLang === uiLanguage)));
  reset();
});
function reset() {
  nonce = null;
  el('consent').checked = false;
  el('render').disabled = true;
  el('review').hidden = true;
  el('summary').replaceChildren();
  if (el('download').href) URL.revokeObjectURL(el('download').href);
  el('download').removeAttribute('href');
  el('download').hidden = true;
  el('status').textContent = '';
}
function busy(value) {
  for (const id of ['text','language','preview','disconnect']) el(id).disabled = value;
  document.querySelectorAll('[data-ui-lang]').forEach(node => { node.disabled = value; });
}
async function post(path, body) {
  const r = await fetch(path, {method:'POST', redirect:'error', cache:'no-store',
    headers:{'Accept':'application/json','Content-Type':'application/json','X-CSRF-Token':document.querySelector('meta[name=csrf]').content},
    body:JSON.stringify(body)});
  if (!r.ok) throw r.status;
  return r;
}
function recover(e) {
  if (e !== 401 && e !== 403) return false;
  reset();
  el('status').textContent = tr('Сеанс завершён или проверка запроса не пройдена. Войдите снова и заново проверьте текст; автоматической озвучки не будет.', 'Session ended or request verification failed. Sign in again and preview the text; rendering will not restart automatically.');
  el('signin').focus();
  return true;
}
el('text').oninput = el('language').onchange = reset;
el('preview').onclick = async () => {
  reset(); busy(true);
  try {
    const r = await post('/studio/preview',{text:el('text').value,language:el('language').value});
    const p = await r.json();
    nonce = p.nonce;
    for (const line of [tr(`Язык: ${p.language}. Запросов: до ${p.calls}. Подтверждение действует 3 минуты.`, `Language: ${p.language}. Up to ${p.calls} requests. Approval expires in 3 minutes.`),
      tr(`Оценка тарифа USD: $${p.tariff.usd_per_compute_second}/вычислительную секунду ($${p.tariff.usd_per_compute_hour}/час). Не счёт; итоговая сумма неизвестна.`, `Indicative USD rate: $${p.tariff.usd_per_compute_second}/compute second ($${p.tariff.usd_per_compute_hour}/hour). Not an invoice; final total unknown.`), ...p.text.split('\\n')]) {
      const para = document.createElement('p'); para.textContent = line; el('summary').append(para);
    }
    el('review').hidden = false; el('heading').focus();
  } catch (e) {if (!recover(e)) el('status').textContent = e === 400 ? tr('Проверьте длину и формат строк. Пример: Ryan: Привет.', 'Check line length and format. Example: Ryan: Hello.') : tr('Проверка недоступна. Проверьте подключение и войдите снова.', 'Preview unavailable. Check connection and sign in again.');}
  finally {busy(false);}
};
el('consent').onchange = () => {el('render').disabled = !nonce || !el('consent').checked;};
el('render').onclick = async () => {
  if (!nonce || !el('consent').checked) return;
  const body = {nonce,consent:'charge-my-chutes-account'};
  reset(); busy(true); el('status').textContent = tr('Идёт озвучка. Не закрывайте страницу.', 'Rendering. Keep this page open.');
  try {
    const r = await post('/studio/render',body);
    if (!(r.headers.get('content-type') || '').startsWith('audio/mpeg')) throw Error();
    el('download').href = URL.createObjectURL(await r.blob());
    el('download').hidden = false; el('status').textContent = r.headers.get('X-ActVoice-Result') === 'partial'
      ? tr(`Озвучка прервана. Сохранены ${r.headers.get('X-ActVoice-Completed-Lines')} из ${r.headers.get('X-ActVoice-Total-Lines')} реплик. Скачайте готовую часть. Проверьте списания в Chutes; автоматического повтора нет.`, `Rendering interrupted. Saved ${r.headers.get('X-ActVoice-Completed-Lines')} of ${r.headers.get('X-ActVoice-Total-Lines')} lines. Download the completed part and check Chutes charges; no automatic retry.`)
      : tr('Сцена готова.', 'Scene ready.');
    el('download').download = r.headers.get('X-ActVoice-Result') === 'partial' ? 'scene-partial.mp3' : 'scene.mp3';
    el('download').focus();
  } catch(e) {if (!recover(e)) el('status').textContent = e === 409 ? tr('Истекло подтверждение, сервис занят или предыдущий запуск был недавно. Проверьте историю запросов.', 'Approval expired, service busy or a recent launch exists. Check request history.') : tr('Результат не получен. Не повторяйте запуск до проверки списаний в Chutes.', 'Result not received. Do not retry until you check Chutes charges.');}
  finally {busy(false);}
};
el('disconnect').onclick = async () => {
  reset(); busy(true);
  try {await post('/disconnect',{}); location.replace('/chutes-login?signin=signedout');}
  catch(e) {
    if (e === 502) location.replace('/chutes-login?signin=unconfirmed');
    else if (e === 401) location.replace('/chutes-login?signin=required');
    else {el('status').textContent=tr('Отключение не подтверждено. Проверьте разрешения в Chutes.', 'Disconnect not confirmed. Check Chutes permissions.'); busy(false);}
  }
};
window.addEventListener('pageshow', reset);
'''

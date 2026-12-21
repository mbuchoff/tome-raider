import {escape} from './flowchart.js';

export function date(value) {
  return value ? value.slice(0, 16).replace('T', ' ') + ' UTC' : '';
}
export const versionURL = id => '/flowcharts?version=' + encodeURIComponent(id);
export const discussURL = (kind, id, book, run) => '/conversations?' + new URLSearchParams({
  add: kind === 'book' ? `book/${id}/${book}` : `${kind}/${id}`,
  ...(run ? {run} : {}),
});
export function outcomeDiscussion(link, capture, book, run, mark) {
  if (!link) return;
  link.hidden = !book || !(mark?.note || mark?.should_pull != null);
  if (!link.hidden) link.href = discussURL('book', capture, book, run);
}
export const runURL = (id, spine) => '/runs?' + new URLSearchParams(spine ? {run: id, spine_scan: spine} : {run: id});
export const readRun = (id, spine) => json('/runs/' + encodeURIComponent(id) + '.json' +
  (spine ? '?' + new URLSearchParams({spine}) : ''));
export const versionText = (id, versions) => versions.get(id)?.label || (id ? `${id} · not on main` : 'Version unavailable');
export const versionLink = (id, versions) => versions.has(id)
  ? `<a href="${versionURL(id)}">Flowchart ${escape(versionText(id, versions))}</a>`
  : escape(versionText(id, versions));
export const pulled = outcome => outcome === 'pull' || outcome === 'lead';
export const gapNames = {awaiting: 'Awaiting replay', missing: 'Not found', ambiguous: 'Ambiguous'};
export const decision = (outcome, value) => `${escape(outcome || 'Awaiting replay')}${value == null ? '' : ` · $${escape(value)}`}`;

export function agreement(shouldPull, outcome) {
  if (shouldPull == null || !['pull', 'lead', 'not pulled', 'skipped'].includes(outcome)) return '';
  return pulled(outcome) === shouldPull ? 'Agrees with mark' : 'Disagrees with mark';
}

export function replayWarnings(changes = [], steps = []) {
  return steps.map(step => changes.find(change => change.step === step)?.text || step);
}

export async function json(url, payload, method = payload === undefined ? 'GET' : 'POST') {
  const options = {method, cache: 'no-store'};
  if (payload !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(payload);
  }
  const response = await fetch(url, options);
  if (response.redirected && new URL(response.url).pathname === '/login') {
    throw new Error('Sign in again to use Tome Raider.');
  }
  if (!response.ok || response.redirected) {
    const detail = response.headers.get('Content-Type')?.includes('application/json') ? await response.json() : {};
    throw new Error(detail.error || `Request failed (${response.status}).`);
  }
  return response.json();
}

export function publicationDate(value) {
  if (!value) return '';
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2})(\d{2})(\d{2})(?:\.\d+)?(?:\+0000|Z)(?:-[a-f0-9]+)?$/.exec(value);
  return match ? date(`${match[1]}:${match[2]}:${match[3]}`) : date(value);
}

export function markEditor(run, scan, mark = {}, starred = false) {
  return `<form class="feedback stack" data-run="${escape(run)}" data-scan="${escape(scan)}">
    <div class="controls" aria-label="Book mark">
      <button type="button" data-answer="true" aria-pressed="${mark.should_pull === true}">Should pull</button>
      <button type="button" data-answer="false" aria-pressed="${mark.should_pull === false}">Should not pull</button>
      <button type="button" data-answer="clear">Clear</button>
      <button type="button" data-star aria-pressed="${starred}">${starred ? 'Unstar book' : 'Star book'}</button>
    </div>
    <label>Note<textarea maxlength="500">${escape(mark.note)}</textarea></label>
    <div><button type="submit">Save note</button></div>
    <p class="status" role="status"></p>
  </form>`;
}

export function wireFeedback(root, onChange = () => {}) {
  root.querySelectorAll('form.feedback').forEach(form => {
    const text = form.querySelector('textarea');
    const status = form.querySelector('[role="status"]');
    const star = form.querySelector('[data-star]');
    const path = `/runs/${encodeURIComponent(form.dataset.run)}/spine-scans/${encodeURIComponent(form.dataset.scan)}`;
    let pending = Promise.resolve();
    let queued = 0;
    const enqueue = (kind, payload) => {
      form.dataset.saving = 'true';
      queued += 1;
      pending = pending.then(() => save(kind, payload())).finally(() => {
        queued -= 1;
        if (queued === 0) delete form.dataset.saving;
      });
    };
    text.addEventListener('input', () => { text.dataset.dirty = 'true'; });
    async function save(kind, payload) {
      status.textContent = 'Saving…';
      try {
        const result = kind === 'mark' ? await json(path + '/mark', payload, 'PATCH') :
          await json(path + '/star', undefined, payload.starred ? 'PUT' : 'DELETE');
        if (kind === 'mark') {
          form.querySelectorAll('button[aria-pressed][data-answer]').forEach(button =>
            button.setAttribute('aria-pressed', String(String(result.should_pull) === button.dataset.answer)));
          if ('note' in payload && text.value === payload.note) {
            text.value = result.note;
            delete text.dataset.dirty;
          }
        } else {
          star.setAttribute('aria-pressed', String(result.starred));
          star.textContent = result.starred ? 'Unstar book' : 'Star book';
        }
        status.textContent = 'Saved';
        onChange(kind, result);
      } catch (error) {
        status.textContent = error.message;
      }
    }
    form.addEventListener('submit', event => { event.preventDefault(); const note = text.value; enqueue('mark', () => ({note})); });
    form.addEventListener('click', event => {
      const target = event.target.closest('button');
      if (!target) return;
      if (target.dataset.answer) enqueue('mark', () => ({
        should_pull: target.dataset.answer === 'clear' ? null : target.dataset.answer === 'true',
      }));
      if (target === star) enqueue('star', () => ({starred: star.getAttribute('aria-pressed') !== 'true'}));
    });
  });
}

export function maybeRefresh() {
  setInterval(() => {
    if (!document.activeElement.matches('textarea') && !document.querySelector('textarea[data-dirty], form[data-saving]')) location.reload();
  }, 4000);
}

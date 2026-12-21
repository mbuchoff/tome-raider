import {date, decision, json, publicationDate, runURL, versionURL} from './common.js';
import {escape, renderFlowchart, wireFlowchart} from './flowchart.js';
import {initialConversations, refreshConversations} from './live.js';

const params = new URLSearchParams(location.search);
let cid = params.get('id');
const adding = params.has('new') || params.has('add');
const nav = document.querySelector('.conversation-list');
const body = document.querySelector('.conversation-body');
const sidebar = document.querySelector('.conversation-references');
const status = document.querySelector('#conversation-status');
const saveStatus = document.querySelector('#conversation-save-status');
const dialog = document.querySelector('#conversation-drawing');
const types = {book: 'Books', run: 'Runs', flowchart: 'Flowcharts'};
const route = id => '/conversations/' + encodeURIComponent(id);
const link = id => '/conversations?' + new URLSearchParams({id});
const refKey = ref => ref.kind === 'book' ? `book/${ref.capture}/${ref.book}` : `${ref.kind}/${ref.id}`;
const refFromKey = key => {
  const [kind, first, second] = key.split('/');
  if (kind === 'book' && first && second) return {kind, capture: first, book: second};
  if (['run', 'flowchart'].includes(kind) && first && !second) return {kind, id: first};
  return null;
};
const markAnswer = mark => mark?.should_pull === true ? 'Should pull' :
  mark?.should_pull === false ? 'Should not pull' : '';
const time = at => `<time datetime="${escape(at)}">${escape(date(at))}</time>`;
const names = {sme: 'You', agent: 'Agent'};
let current, refs = [], summaries = [], active = 'book', selecting = false;
let referenceRead = 0, seen = '', wantedSeen = '', seenInFlight = false, seenRetries = 0, seenTimer;
let pendingCards, cardsMarkup, cardDrawings = new Map();
let ordered = Promise.resolve(), draftSaving = false, saveRevision = 0, savedRefresh;

function say(text, error = false) {
  status.classList.toggle('error', error);
  status.textContent = text;
  if (error) {
    saveStatus.textContent = '';
    saveRevision += 1;
  }
}

function turn(row) {
  const label = row.status === 'closed' ? 'Closed' : row.last_from === 'agent' ? 'Agent replied' : 'Waiting for the agent';
  return `<span class="turn${row.unread ? ' unread' : ''}">${label}${row.unread ? ' · Unread' : ''}</span>`;
}

function list(rows) {
  summaries = rows;
  const open = rows.filter(row => row.status === 'open');
  const closed = rows.filter(row => row.status === 'closed');
  const entry = row => `<a href="${escape(link(row.id))}"${row.id === cid ? ' aria-current="page"' : ''}>
    <strong>${escape(row.title)}</strong><small>${turn(row)} ${row.last_at ? time(row.last_at) : ''}</small></a>`;
  const focused = nav.contains(document.activeElement) && document.activeElement.getAttribute('href');
  const markup = `<h2>Open</h2>${open.map(entry).join('') || '<p>No open conversations.</p>'}
    ${closed.length ? `<h2>Closed</h2>${closed.map(entry).join('')}` : ''}`;
  if (nav.innerHTML !== markup && !focused) nav.innerHTML = markup;
}

nav.addEventListener('focusout', () => queueMicrotask(() => {
  if (!nav.contains(document.activeElement)) list(summaries);
}));

function readList() {
  return refreshConversations().then(list);
}

function versions() {
  return json('/versions.json').then(result => new Map(result.versions.map(row => [row.id, row])));
}

function markedBooks(conversation) {
  const query = conversation ? '?' + new URLSearchParams({conversation}) : '';
  return json('/marked.json' + query).then(result => result.books);
}

function availableRuns() {
  return json('/runs.json').then(result => result.runs);
}

function inOrder(work) {
  const next = ordered.then(work);
  ordered = next.catch(() => {});
  return next;
}

function cardData(references) {
  let catalogue, marked, listed;
  const runs = new Map();
  return {
    references,
    versions: () => catalogue ??= versions(),
    books: () => marked ??= markedBooks(cid),
    listedRuns: () => listed ??= availableRuns().then(rows => new Map(rows.map((run, index) =>
      [run.id, {capture: run.capture, index}]))).catch(() => new Map()),
    run: id => {
      if (!runs.has(id)) runs.set(id, json('/runs/' + encodeURIComponent(id) + '.json').catch(() => null));
      return runs.get(id);
    },
  };
}

function removeButton(ref) {
  return current?.status === 'closed' ? '' :
    `<button type="button" class="remove-reference" data-remove="${escape(refKey(ref))}" aria-label="Remove ${ref.kind}">×</button>`;
}

function bookLink(ref) {
  return '/marked?' + new URLSearchParams({capture: ref.capture, book: ref.book});
}

async function bookCard(ref, data) {
  const all = await data.books();
  const book = all.find(row => row.capture === ref.capture && row.book === ref.book);
  const attached = data.references.filter(row => row.kind === 'run');
  const details = await Promise.all(attached.map(row => data.run(row.id)));
  const listed = details.some(detail => !detail) ? await data.listedRuns() : null;
  const linked = details.map((detail, index) => ({detail, id: attached[index].id}))
    .filter(row => (row.detail?.run.capture_id ?? listed?.get(row.id)?.capture) === ref.capture)
    .map(row => ({...row, scan: row.detail?.spine_scans.find(scan => scan.book === ref.book)}));
  linked.sort((a, b) => {
    const first = listed?.get(a.id), second = listed?.get(b.id);
    return first && second ? first.index - second.index : orderRuns(a.detail, b.detail);
  });
  const outcomes = [...linked];
  if (!linked.some(row => row.scan) && book) {
    const detail = await data.run(book.run_id);
    const scan = detail?.spine_scans.find(scan => scan.id === book.spine_scan);
    if (scan && !linked.some(row => row.id === detail.run.id)) {
      outcomes.push({detail, id: detail.run.id, scan, latest: Boolean(linked.length)});
    }
  }
  const catalogue = await data.versions();
  const renderOutcome = ({detail, id, scan, latest}) => scan
    ? `<p><small>${latest ? 'Latest Outcome · ' : ''}<a href="${escape(runURL(id, scan.id))}">${time(detail.run.created)}</a>
      · ${escape(catalogue.get(detail.run.version)?.label || 'Flowchart unavailable')} · ${decision(scan.outcome, scan.value)}${scan.reason ? ` · ${escape(scan.reason)}` : ''}</small></p>`
    : `<p><small><a href="${escape(runURL(id))}">${detail ? time(detail.run.created) : 'Attached Run'}</a>
      · Outcome unavailable</small></p>`;
  const outcomeCards = outcomes.map(renderOutcome).join('');
  const first = outcomes.find(row => row.scan);
  if (!book && !first) {
    return `<div class="reference-card"><div><p>Book or mark unavailable</p>${outcomeCards}</div>${removeButton(ref)}</div>`;
  }
  const photo = first?.detail.photos[first.scan.photo - 1];
  const crop = first?.scan.thumb && first.detail.run
    ? `/captures/${encodeURIComponent(ref.capture)}/runs/${encodeURIComponent(first.detail.run.id)}/files/${encodeURIComponent(first.scan.thumb)}`
    : photo?.address;
  return `<div class="reference-card">${crop ? `<img class="reference-image" src="${escape(crop)}" alt="">` : ''}<div>
    <a href="${escape(bookLink(ref))}">${escape(book?.title || first?.scan.title || 'Unreadable spine')}</a>
    <p><small>${escape(book?.author || first?.scan.author)}</small></p>
    ${book?.mark ? `<p><small>${escape(markAnswer(book.mark))}</small></p>
      ${book.mark?.note ? `<p class="reference-note"><small>${escape(book.mark.note)}</small></p>` : ''}` : '<p><small>Mark unavailable</small></p>'}
    ${outcomeCards}
    </div>${removeButton(ref)}</div>`;
}

function orderRuns(a, b) {
  if (!a || !b) return Number(Boolean(b)) - Number(Boolean(a));
  for (const [index, value] of a.order.entries()) {
    if (value !== b.order[index]) return value > b.order[index] ? -1 : 1;
  }
  return 0;
}

async function runCard(ref, data) {
  const detail = await data.run(ref.id);
  if (!detail) return `<div class="reference-card"><a href="${escape(runURL(ref.id))}">Run unavailable</a>${removeButton(ref)}</div>`;
  const {run, photos} = detail;
  const version = (await data.versions()).get(run.version);
  return `<div class="reference-card">${photos[0] ? `<img class="reference-image" src="${escape(photos[0].address)}" alt="">` : ''}
    <div><a href="${escape(runURL(run.id))}">Run of ${time(run.created)}</a><p><small>${escape(version?.label)}
    · ${run.pulls || 0} pulls · ${run.marked || 0} marked</small></p></div>${removeButton(ref)}</div>`;
}

async function candidateCard(listed, latest, catalogue, drawings, references) {
  const query = new URLSearchParams({before: latest.id, after: listed.id});
  const report = await json('/compare.json?' + query).catch(() => null);
  const chart = report?.drawings?.[listed.id];
  const side = chart && report.sides.find(side => side.id === listed.id && side.version === listed.version);
  if (!side) return `<div class="reference-card"><a href="/compare?${escape(query)}">Candidate comparison unavailable</a></div>`;
  const key = `${side.id}/${side.made}`;
  drawings.set(key, {side, chart});
  const start = catalogue.get(side.started_from);
  const {score, marked: books = []} = report;
  const here = books.filter(book => references.some(ref => ref.kind === 'book' && ref.capture === book.capture && ref.book === book.book));
  const outcome = (row, gap) => row ? decision(row.outcome, row.value) : gap === 'awaiting' ? 'Awaiting replay' : 'Unavailable';
  return `<article class="reference-card"><div><h3>${escape(side.candidate)}
    <span class="candidate-badge">Candidate</span></h3>
    <p><small>${escape(publicationDate(side.made))} · ${start ? `Started from ${escape(start.label)}` : 'Starting release unknown'}</small></p>
    ${start && start.id !== latest.id ? `<p>Started from ${escape(start.label)}. Latest release is ${escape(latest.label)}.</p>` : ''}
    ${(side.changes || []).map(change => `<p class="candidate-changes">${escape(change.text)}</p>`).join('')}
    ${score ? `<p><strong>${score.before} → ${score.after}</strong> of ${score.of} marks right</p>
      <p><small>${score.fixed} fixed · ${score.broken} broken · ${score.unscored} marked ${score.unscored === 1 ? 'book' : 'books'} not scored yet</small></p>` : '<p>Score unavailable</p>'}
    ${here.length ? `<ul aria-label="Books in this conversation">${here.map(book =>
      `<li>${escape(book.title)} · ${outcome(book.before, book.before_gap)} → ${outcome(book.after, book.after_gap)}</li>`).join('')}</ul>` : ''}
    <div class="controls"><button type="button" data-draw="${escape(key)}">See flowchart</button>
    <a href="/compare?${escape(query)}">Compare with ${escape(latest.label)}</a></div></div></article>`;
}

async function flowchartCards(items, drawings, data) {
  if (!items.length) return [];
  const [catalogue, {sides: comparisons}] = await Promise.all([data.versions(), json('/compare.json')]);
  const latest = comparisons.find(side => side.latest) || [...catalogue.values()].at(-1);
  const candidates = comparisons.filter(side => side.id.startsWith('candidate:'));
  const byVersion = new Map(candidates.map((side, i) => [side.version, {side, i}]));
  const ordered = [...items].sort((a, b) => (byVersion.get(a.id)?.i ?? candidates.length) - (byVersion.get(b.id)?.i ?? candidates.length));
  return Promise.all(ordered.map(ref => {
    const entry = catalogue.get(ref.id);
    if (entry) return `<div class="reference-card"><div><a href="${escape(versionURL(entry.id))}">Flowchart ${escape(entry.label)}</a>
      <p>${escape(entry.what)}</p></div>${removeButton(ref)}</div>`;
    const candidate = byVersion.get(ref.id)?.side;
    return candidate && latest ? candidateCard(candidate, latest, catalogue, drawings, data.references) :
      '<div class="reference-card">Flowchart no longer available</div>';
  }));
}

function setupSidebar() {
  sidebar.hidden = false;
  sidebar.innerHTML = `<div class="reference-tabs" role="tablist" aria-label="Reference types">
    ${Object.entries(types).map(([kind, label]) => `<button type="button" role="tab" id="reference-${kind}" aria-controls="references-panel"
      data-tab="${kind}">${label} <span></span></button>`).join('')}</div>
    <section id="references-panel" role="tabpanel"><div class="reference-actions">
      <button type="button" data-add>Add</button></div><div data-picker></div><div data-cards></div></section>`;
  sidebar.addEventListener('click', sidebarClick);
  sidebar.addEventListener('focusout', () => queueMicrotask(() => {
    if (pendingCards) showCards(...pendingCards);
  }));
  sidebar.addEventListener('keydown', event => {
    if (!event.target.matches('[role=tab]') || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const keys = Object.keys(types);
    const index = keys.indexOf(active);
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? keys.length - 1 :
      (index + (event.key === 'ArrowRight' ? 1 : -1) + keys.length) % keys.length;
    event.preventDefault();
    sidebar.querySelector(`[data-tab="${keys[next]}"]`).focus();
    chooseTab(keys[next]);
  });
}

function showCards(cards, markup, seq, drawings = new Map()) {
  if (seq !== referenceRead || markup === cardsMarkup) return;
  if (cards.contains(document.activeElement)) {
    pendingCards = [cards, markup, seq, drawings];
    return;
  }
  pendingCards = undefined;
  cardsMarkup = markup;
  cardDrawings = drawings;
  cards.innerHTML = markup;
}

async function updateSidebar() {
  const seq = ++referenceRead;
  const items = refs.filter(ref => ref.kind === active);
  const data = cardData(refs);
  const cards = sidebar.querySelector('[data-cards]');
  if (!cards) return;
  sidebar.querySelectorAll('[data-tab]').forEach(tab => {
    const chosen = tab.dataset.tab === active;
    tab.setAttribute('aria-selected', String(chosen));
    tab.tabIndex = chosen ? 0 : -1;
    tab.querySelector('span').textContent = String(refs.filter(ref => ref.kind === tab.dataset.tab).length);
  });
  sidebar.querySelector('#references-panel').setAttribute('aria-labelledby', `reference-${active}`);
  sidebar.querySelector('[data-add]').hidden = current?.status === 'closed';
  try {
    const drawings = new Map();
    const render = active === 'book' ? bookCard : runCard;
    const html = active === 'flowchart' ? await flowchartCards(items, drawings, data) :
      await Promise.all(items.map(ref => render(ref, data)));
    showCards(cards, html.join('') || `<p>No ${types[active].toLowerCase()} attached.</p>`, seq, drawings);
  } catch {
    showCards(cards, '<p>References could not be loaded.</p>', seq);
  }
}

function chooseTab(kind) {
  if (active === kind) return;
  active = kind;
  closePicker();
  cardsMarkup = undefined;
  sidebar.querySelector('[data-cards]').textContent = 'Loading…';
  updateSidebar();
}

function closePicker() {
  selecting = false;
  sidebar.querySelector('[data-picker]').replaceChildren();
  sidebar.querySelector('[data-add]').textContent = 'Add';
}

async function options() {
  if (active === 'book') return (await markedBooks()).map(book => [
    {kind: 'book', capture: book.capture, book: book.book}, book.title || 'Unreadable spine', book.author,
  ]);
  if (active === 'run') return (await availableRuns()).map(run => [
    {kind: 'run', id: run.id}, `Run of ${date(run.created)}`, run.cats?.join(', '),
  ]);
  return [...(await versions()).values()].reverse().map(entry => [
    {kind: 'flowchart', id: entry.id}, `Flowchart ${entry.label}`, entry.what,
  ]);
}

function duplicateLabels(labels) {
  const seen = new Set();
  const repeated = new Set();
  for (const label of labels) {
    if (seen.has(label)) repeated.add(label);
    seen.add(label);
  }
  return repeated;
}

function shortId(id, others) {
  const short = id.slice(0, 8);
  return others.some(other => other !== id && other.startsWith(short)) ? id : short;
}

function referenceLabel(ref, available) {
  const choices = available.map(([candidate]) => candidate);
  if (ref.kind === 'book') {
    const capture = shortId(ref.capture, choices.map(row => row.capture));
    const otherBooks = choices.filter(row => row.capture === ref.capture).map(row => row.book);
    return `Capture ${capture} · Book ${shortId(ref.book, otherBooks)}`;
  }
  return shortId(ref.id, choices.map(row => row.id));
}

async function togglePicker() {
  if (selecting) return closePicker();
  const container = sidebar.querySelector('[data-picker]');
  const kind = active;
  selecting = true;
  sidebar.querySelector('[data-add]').textContent = 'Cancel';
  container.textContent = 'Loading…';
  const rows = await options();
  if (!selecting || active !== kind) return;
  const attached = new Set(refs.map(refKey));
  const available = rows.filter(([ref]) => !attached.has(refKey(ref)));
  const duplicates = duplicateLabels(available.map(([, label, note]) => JSON.stringify([label, note || ''])));
  container.innerHTML = available.length ? `<form class="reference-picker">
    <div class="reference-options">${available.map(([ref, label, note]) => `<label><input type="checkbox" name="reference" value="${escape(refKey(ref))}">
      <span>${escape(label)} ${note ? `<small>${escape(note)}</small>` : ''}
      ${duplicates.has(JSON.stringify([label, note || ''])) ? `<small>${escape(referenceLabel(ref, available))}</small>` : ''}</span></label>`).join('')}</div>
    <button type="submit">Attach selected</button></form>` : '<p>No more references of this type.</p>';
  const form = container.querySelector('form');
  form?.addEventListener('submit', event => {
    event.preventDefault();
    const keys = new FormData(form).getAll('reference');
    if (keys.length) saveFrom(form.querySelector('button'), async () => {
      if (current) await addTo(cid, keys);
      else {
        for (const key of keys) if (!refs.some(ref => refKey(ref) === key)) refs.push(refFromKey(key));
        updateSidebar();
      }
      closePicker();
      if (current) say('Added. Send a message to ask about it.');
      sidebar.querySelector('[data-add]').focus();
    });
  });
}

async function writeReference(id, key, method) {
  const result = await json(route(id) + '/references/' + key.split('/').map(encodeURIComponent).join('/'), undefined, method);
  if (id === cid) refs = result.references;
}

function addTo(id, keys) {
  return inOrder(async () => {
    const before = refs;
    try {
      for (const [index, key] of keys.entries()) {
        try {
          await writeReference(id, key, 'PUT');
        } catch (error) {
          if (id !== cid && index > 0) {
            throw new Error(`${error.message} ${index} of ${keys.length} references attached.`);
          }
          throw error;
        }
      }
    } finally {
      if (id === cid && refs !== before) updateSidebar();
    }
  });
}

function sidebarClick(event) {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.tab) chooseTab(button.dataset.tab);
  else if (button.hasAttribute('data-add')) togglePicker().catch(error => say(error.message, true));
  else if (button.dataset.remove) saveFrom(button, async () => {
    const key = button.dataset.remove;
    if (cid) await inOrder(async () => {
      await writeReference(cid, key, 'DELETE');
      updateSidebar();
    });
    else {
      refs = refs.filter(ref => refKey(ref) !== key);
      updateSidebar();
    }
    sidebar.querySelector(`[data-tab="${active}"]`).focus();
  });
  else if (button.dataset.draw) saveFrom(button, async () => {
    const {side, chart} = cardDrawings.get(button.dataset.draw);
    dialog.querySelector('#drawing-title').textContent = side.candidate;
    dialog.querySelector('[data-drawing]').innerHTML = renderFlowchart(chart, {
      changes: side.changes,
    });
    wireFlowchart(dialog);
    dialog.showModal();
    const step = side.changes?.find(change => change.step)?.step;
    if (step) dialog.querySelector('tome-flowchart')?.focusStep(step, false);
  });
}

async function saveFrom(button, work) {
  if (button.disabled) return;
  button.disabled = true;
  try { await work(); }
  catch (error) { say(error.message, true); }
  finally { button.disabled = false; }
}

async function saveDraft(work) {
  if (draftSaving) return;
  draftSaving = true;
  const focused = document.activeElement;
  const controls = [...body.querySelectorAll('input, textarea, select, button')].filter(control => !control.disabled);
  sidebar.inert = true;
  for (const control of controls) control.disabled = true;
  try { await work(); }
  catch (error) {
    say(error.message, true);
    sidebar.inert = false;
    for (const control of controls) control.disabled = false;
    draftSaving = false;
    if (focused instanceof HTMLElement) focused.focus();
  }
}

const draftKey = id => 'conversation-draft/' + id;

function composer(label, button) {
  return `<form data-message><label>${label}<textarea name="text" required></textarea></label>
    <button class="primary" type="submit">${button}</button></form>`;
}

function newConversation() {
  const initial = refFromKey(params.get('add') || '');
  const associated = params.get('run');
  if (associated && initial?.kind === 'book') refs.push({kind: 'run', id: associated});
  if (initial) refs.push(initial);
  const open = summaries.filter(row => row.status === 'open');
  const duplicates = duplicateLabels(open.map(row => row.title));
  const ids = open.map(row => row.id);
  body.innerHTML = `<h2>New conversation</h2><form data-start>
    <label>Title<input name="title" required></label>
    <label>Message<textarea name="text" required></textarea></label>
    <button class="primary" type="submit">Start conversation</button></form>
    ${initial && open.length ? `<form data-join>
      <label>Or add to an open conversation<select name="conversation">
      ${open.map(row => {
        const context = duplicates.has(row.title) ? ` · ${row.last_at ? date(row.last_at) + ' · ' : ''}${shortId(row.id, ids)}` : '';
        return `<option value="${escape(row.id)}">${escape(row.title + context)}</option>`;
      }).join('')}</select></label>
      <button type="submit">Add to conversation</button></form>` : ''}`;
  setupSidebar();
  updateSidebar();
  body.querySelector('[data-start]').addEventListener('submit', event => {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = {title: form.elements.title.value, text: form.elements.text.value, references: [...refs]};
    saveDraft(async () => {
      const {id} = await json('/conversations', payload);
      location.href = link(id);
    });
  });
  body.querySelector('[data-join]')?.addEventListener('submit', event => {
    event.preventDefault();
    const form = event.currentTarget;
    const id = form.elements.conversation.value;
    const message = body.querySelector('[data-start]').elements.text.value;
    const keys = refs.map(refKey);
    saveDraft(async () => {
      await addTo(id, keys);
      if (message) sessionStorage.setItem(draftKey(id), message);
      location.href = link(id) + '&added=1';
    });
  });
}

function visibleText(text) {
  const bounds = text.getBoundingClientRect();
  if (bounds.bottom <= 0 || bounds.top >= innerHeight || bounds.right <= 0 || bounds.left >= innerWidth) return false;
  const node = text.firstChild;
  if (!(node instanceof Text)) return false;
  const range = document.createRange();
  for (const word of node.data.matchAll(/\S+/gu)) {
    range.setStart(node, word.index);
    range.setEnd(node, word.index + word[0].length);
    for (const rect of range.getClientRects()) {
      const height = Math.min(rect.bottom, innerHeight) - Math.max(rect.top, 0);
      if (rect.right > 0 && rect.left < innerWidth && rect.height > 0 && height >= Math.min(rect.height, 16)) return true;
    }
  }
  return false;
}

function newestVisibleReply() {
  if (document.visibilityState !== 'visible' || dialog.open) return '';
  for (const text of [...body.querySelectorAll('.message[data-from="agent"] > p')].reverse()) {
    const at = text.parentElement.dataset.at;
    if (at <= seen) break;
    if (visibleText(text)) return at;
  }
  return '';
}

function checkVisibleReplies() {
  const at = newestVisibleReply();
  if (at <= seen) return;
  if (at > wantedSeen) {
    wantedSeen = at;
    seenRetries = 0;
    clearTimeout(seenTimer);
    seenTimer = undefined;
  }
  if (at >= wantedSeen && seenRetries <= 3) acknowledge();
}

async function acknowledge() {
  if (seenInFlight || seenTimer !== undefined || wantedSeen <= seen) return;
  const at = wantedSeen;
  seenInFlight = true;
  try {
    await json(route(cid), {seen: at}, 'PATCH');
    if (at > seen) seen = at;
    readList().catch(() => {});
  } catch {
    if (at === wantedSeen && ++seenRetries <= 3) {
      seenTimer = setTimeout(() => {
        seenTimer = undefined;
        checkVisibleReplies();
      }, 500 * seenRetries);
    }
  } finally {
    seenInFlight = false;
    if (wantedSeen > at) checkVisibleReplies();
  }
}

window.addEventListener('scroll', checkVisibleReplies, {passive: true});
window.addEventListener('resize', checkVisibleReplies);
dialog.addEventListener('close', checkVisibleReplies);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    seenRetries = 0;
    checkVisibleReplies();
  }
});

const messageObserver = new IntersectionObserver(checkVisibleReplies, {threshold: [0, .01, .1, 1]});

function renderMessages(messages) {
  const section = body.querySelector('.messages');
  const existing = new Map([...section.children].map(node => [node.dataset.at, node]));
  for (const message of messages) {
    if (existing.delete(message.at)) continue;
    const item = document.createElement('li');
    item.className = 'message';
    item.dataset.at = message.at;
    item.dataset.from = message.from;
    item.innerHTML = `<small>${names[message.from]} · ${time(message.at)}</small><p>${escape(message.text)}</p>`;
    section.append(item);
    if (message.from === 'agent') messageObserver.observe(item.querySelector('p'));
  }
  for (const item of existing.values()) {
    messageObserver.unobserve(item.querySelector('p'));
    item.remove();
  }
}

function setupConversation() {
  body.innerHTML = `<h2 data-title></h2><div class="controls">
    <span data-turn></span><button type="button" data-rename>Rename</button>
    <button type="button" data-toggle></button><button type="button" data-delete>Delete</button></div>
    <form data-title-form hidden class="inline-form"><label>Title<input name="title" required></label>
      <div class="controls"><button type="submit">Save title</button><button type="button" data-cancel>Cancel</button></div></form>
    <ol class="messages" aria-label="Messages"></ol>${composer('Write to the agent', 'Send')}`;
  const form = body.querySelector('[data-message]');
  if (params.has('added')) {
    form.elements.text.value = sessionStorage.getItem(draftKey(cid)) || '';
    sessionStorage.removeItem(draftKey(cid));
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    saveFrom(form.querySelector('button'), async () => {
      const text = form.elements.text.value;
      await json(route(cid) + '/messages', {text});
      if (form.elements.text.value === text) form.elements.text.value = '';
      await refreshSaved('Message sent.');
    });
  });
  const titleForm = body.querySelector('[data-title-form]');
  titleForm.addEventListener('submit', event => {
    event.preventDefault();
    saveFrom(titleForm.querySelector('button'), async () => {
      const title = titleForm.elements.title.value;
      await json(route(cid), {title}, 'PATCH');
      current.title = title.trim();
      body.querySelector('[data-title]').textContent = current.title;
      titleForm.hidden = true;
      await refreshSaved('Title saved.');
      body.querySelector('[data-rename]').focus();
    });
  });
  body.querySelector('[data-rename]').onclick = () => {
    titleForm.hidden = false;
    titleForm.elements.title.value = current.title;
    titleForm.elements.title.focus();
  };
  titleForm.querySelector('[data-cancel]').onclick = () => {
    titleForm.hidden = true;
    body.querySelector('[data-rename]').focus();
  };
  const toggle = body.querySelector('[data-toggle]');
  toggle.onclick = () => saveFrom(toggle, async () => {
    const next = current.status === 'open' ? 'closed' : 'open';
    await json(route(cid), {status: next}, 'PATCH');
    current.status = next;
    showConversationStatus();
    await refreshSaved(next === 'open' ? 'Conversation reopened.' : 'Conversation closed.');
  });
  const remove = body.querySelector('[data-delete]');
  remove.onclick = () => {
    if (!confirm('Delete this conversation and all its messages?')) return;
    saveFrom(remove, async () => {
      await json(route(cid), undefined, 'DELETE');
      location.href = '/conversations';
    });
  };
  setupSidebar();
}

async function refreshSaved(message) {
  clearTimeout(savedRefresh);
  const notice = ++saveRevision;
  if (status.classList.contains('error')) say('');
  saveStatus.textContent = message;
  try {
    await refreshDetail();
  } catch {
    if (saveRevision !== notice) return;
    saveStatus.textContent = `${message} The view could not refresh yet.`;
    savedRefresh = setTimeout(async () => {
      try {
        await refreshDetail();
        if (saveRevision === notice) saveStatus.textContent = message;
      } catch { /* A later refresh can still recover the view. */ }
    }, 750);
  }
}

async function refreshDetail({updateList = true} = {}) {
  await inOrder(async () => applyDetail(await json(route(cid) + '.json')));
  if (updateList) await readList();
}

function showConversationStatus() {
  const open = current.status === 'open';
  body.querySelector('[data-toggle]').textContent = open ? 'Close' : 'Reopen';
  body.querySelector('[data-delete]').hidden = open;
  body.querySelector('[data-message]').hidden = !open;
  sidebar.querySelector('[data-add]').hidden = !open;
  if (!open) closePicker();
  const last = current.messages.at(-1);
  body.querySelector('[data-turn]').innerHTML = turn({status: current.status, last_from: last?.from});
}

function applyDetail(data) {
  const previous = current;
  current = data;
  if (!previous) setupConversation();
  body.querySelector('[data-title]').textContent = data.title;
  showConversationStatus();
  renderMessages(data.messages);
  checkVisibleReplies();
  const previousAt = previous?.messages.at(-1)?.at || '';
  const replyArrived = data.messages.some(message => message.from === 'agent' && message.at > previousAt);
  if (previous && replyArrived) say('New agent reply.');
  refs = data.references;
  updateSidebar();
}

document.addEventListener('conversation-update', ({detail}) => {
  detail.rows.then(list).catch(() => {});
  if (!cid || (detail.conversation && detail.conversation !== cid)) return;
  refreshDetail({updateList: false}).catch(error => say(error.message, true));
});

const initialList = initialConversations.then(list);

async function openConversation() {
  try {
    await refreshDetail({updateList: false});
    if (params.has('added')) say('Added. Send a message to ask about it.');
  } catch (error) {
    if (!current) body.textContent = error.message;
    else say(error.message, true);
  }
}

if (cid) {
  initialList.catch(() => readList().catch(error => say(error.message, true)));
  await openConversation();
} else {
  try {
    await initialList;
    if (!adding) {
      cid = (summaries.find(row => row.status === 'open' && row.unread) ||
             summaries.find(row => row.status === 'open') || summaries[0])?.id;
      if (cid) list(summaries);
    }
    if (cid) await openConversation();
    else if (adding) newConversation();
    else body.innerHTML = '<p>Open a conversation or start a new one.</p>';
  } catch (error) {
    if (!current) body.textContent = error.message;
    else say(error.message, true);
  }
}

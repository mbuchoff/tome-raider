import {json} from './common.js';

const badge = document.querySelector('[data-conversation-count]');
const tab = document.querySelector('[data-conversations-tab]');
const initialDelay = Number(tab?.dataset.liveDelay || 0);
const startAt = Date.now() + initialDelay;
const retryMinimum = 5000;
const retryMaximum = 300000;
const renewAfter = 25 * 60 * 1000;
let socket, timer, renewal, openedAt;
let delay = retryMinimum;
let connecting = false;
let pendingList = Promise.resolve([]);

export function refreshConversations() {
  // Serialize reads so a slow request can't overwrite the count after a newer notice.
  pendingList = pendingList.catch(() => {}).then(async () => {
    const {conversations} = await json('/conversations.json');
    if (badge) {
      const unread = conversations.filter(row => row.unread).length;
      badge.hidden = !unread;
      badge.textContent = unread ? String(unread) : '';
      if (unread) tab.setAttribute('aria-label', `Conversations, ${unread} unread`);
      else tab.removeAttribute('aria-label');
    }
    return conversations;
  });
  return pendingList;
}

function caughtUp(conversation) {
  const rows = refreshConversations();
  document.dispatchEvent(new CustomEvent('conversation-update', {detail: {conversation, rows}}));
  rows.catch(() => {});
}

function schedule(ms) {
  clearTimeout(timer);
  if (document.visibilityState === 'visible') {
    timer = setTimeout(connect, Math.max(ms, startAt - Date.now()));
  }
}

function reconnect() {
  schedule(delay);
  delay = Math.min(delay * 2, retryMaximum);
}

async function connect() {
  if (connecting || socket || document.visibilityState !== 'visible') return;
  connecting = true;
  try {
    const {url} = await json('/live.json');
    if (!url || document.visibilityState !== 'visible') return;
    const ws = new WebSocket(url);
    socket = ws;
    openedAt = null;
    ws.onopen = () => {
      openedAt = Date.now();
      caughtUp();
      renewal = setTimeout(() => ws.close(1000, 'Renew connection'), renewAfter);
    };
    ws.onmessage = event => {
      try {
        const {conversation} = JSON.parse(event.data);
        if (typeof conversation === 'string') caughtUp(conversation);
        delay = retryMinimum;
      } catch { /* Ignore notices that have no conversation ID. */ }
    };
    ws.onclose = () => {
      if (socket !== ws) return;
      socket = null;
      clearTimeout(renewal);
      if (openedAt && Date.now() - openedAt >= renewAfter) {
        delay = retryMinimum;
        schedule(0);
      } else {
        if (openedAt && Date.now() - openedAt >= 10000) delay = retryMinimum;
        reconnect();
      }
    };
  } catch {
    reconnect();
  } finally {
    connecting = false;
  }
}

export const initialConversations = tab && !initialDelay ? refreshConversations() : Promise.resolve([]);

if (tab) {
  initialConversations.catch(() => {});
  if (initialDelay) setTimeout(() => refreshConversations().catch(() => {}), initialDelay);
  schedule(initialDelay);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'visible') {
      clearTimeout(timer);
      return;
    }
    caughtUp();
    schedule(0);
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) {
      caughtUp();
      schedule(0);
    }
  });
}

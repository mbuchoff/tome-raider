"""Exercise the SME's conversation page and a reply sent through the Web PubSub SDK."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

from shelfscan import books, conversations, flowchart, replay, repo, version
from tests import emulator
from tests.browser_fixture import seed_run
from tests.browser_journey import check_accessibility
from tests.browser_regressions import running_app, sign_in
from tests.live_service import live_service

LITERAL = '<img src=x onerror="window.scriptRan=true">'


def cli_reply(home, cid, at, text, *options):
    called = subprocess.run([sys.executable, '-m', 'tools.talk', '--azure', '--files', str(home / 'agent'),
                             'reply', cid, '--after', at, '--text', text, '--send', *options],
                            text=True, capture_output=True, timeout=25)
    assert called.returncode == 0, called.stderr
    return json.loads(called.stdout)


def exercise_page(browser, root, passcode, store, axe):
    run = seed_run(store, '#cadac9')
    book = books.update(store, run, '1-1', starred=True)['book']
    page = sign_in(browser, root, passcode)
    page.set_viewport_size({'width': 390, 'height': 800})
    page.goto('/runs?' + urlencode({'run': run['id'], 'spine_scan': '1-1'}))
    discuss = page.get_by_role('link', name='Discuss this outcome')
    expect(discuss).to_have_count(0)
    page.get_by_role('button', name='Should pull', exact=True).click()
    expect(discuss).to_be_visible()
    page.get_by_role('button', name='Clear', exact=True).click()
    expect(discuss).to_have_count(0)
    page.get_by_role('textbox', name='Note').fill('Fixture note only')
    page.get_by_role('button', name='Save note').click()
    expect(discuss).to_be_visible()
    discuss.click()
    expect(page.get_by_role('tab', name='Books 1')).to_have_attribute('aria-selected', 'true')
    expect(page.get_by_role('tab', name='Runs 1')).to_be_visible()
    page.get_by_role('textbox', name='Title').fill(LITERAL)
    page.get_by_role('textbox', name='Message').fill('First line\n' + LITERAL)
    page.get_by_role('button', name='Start conversation').click()
    expect(page).to_have_url(re.compile(r'/conversations\?id=[a-f0-9]+$'))
    cid = page.url.rsplit('=', 1)[-1]
    expect(page.get_by_role('heading', name=LITERAL, exact=True)).to_be_visible()
    message = page.get_by_role('list', name='Messages').locator('p').first
    expect(message).to_have_text('First line\n' + LITERAL)
    assert not page.evaluate('Boolean(window.scriptRan)')
    detail = conversations.detail(store, cid)
    assert detail['references'] == [
        {'kind': 'book', 'capture': run['capture_id'], 'book': book},
        {'kind': 'run', 'id': run['id']},
    ]
    expect(page.get_by_text('Fixture note only')).to_be_visible()
    expect(page.get_by_text('Should not pull', exact=True)).to_have_count(0)
    check_accessibility(page, axe)
    assert page.get_by_role('complementary').bounding_box()['y'] > page.get_by_role('region', name='Conversation', exact=True).bounding_box()['y']

    page.get_by_role('button', name='Rename', exact=True).click()
    page.get_by_role('textbox', name='Title').fill('Revised fixture')
    page.get_by_role('button', name='Save title').click()
    expect(page.get_by_role('heading', name='Revised fixture')).to_be_visible()
    draft = page.get_by_role('textbox', name='Write to the agent')
    draft.fill('A follow-up')
    page.context.clear_cookies()
    page.get_by_role('button', name='Send', exact=True).click()
    expect(page.locator('#conversation-status')).to_contain_text('Sign in again')
    expect(draft).to_have_value('A follow-up')
    restored = page.request.post('/login', form={'passcode': passcode})
    assert restored.ok
    page.get_by_role('button', name='Send', exact=True).click()
    expect(page.get_by_text('A follow-up', exact=True)).to_be_visible()
    page.get_by_role('button', name='Close', exact=True).click()
    expect(page.get_by_role('textbox', name='Write to the agent')).to_have_count(0)
    page.get_by_role('button', name='Reopen', exact=True).click()
    expect(page.get_by_role('textbox', name='Write to the agent')).to_be_visible()
    page.get_by_role('button', name='Close', exact=True).click()
    page.once('dialog', lambda confirm: confirm.dismiss())
    page.get_by_role('button', name='Delete', exact=True).click()
    expect(page.get_by_role('heading', name='Revised fixture')).to_be_visible()
    page.once('dialog', lambda confirm: confirm.accept())
    page.get_by_role('button', name='Delete', exact=True).click()
    expect(page).to_have_url(root + '/conversations')
    assert not list(store.tables.rows('messages', cid))
    page.get_by_role('link', name='New conversation', exact=True).click()
    title, text = '📚' * 100, '📚' * 10000
    page.get_by_role('textbox', name='Title').fill(title)
    page.get_by_role('textbox', name='Message').fill(text)
    page.get_by_role('button', name='Start conversation').click()
    expect(page).to_have_url(re.compile(r'/conversations\?id=[a-f0-9]+$'))
    cid = page.url.rsplit('=', 1)[-1]
    saved = conversations.detail(store, cid)
    assert saved['title'] == title
    assert saved['messages'][0]['text'] == text
    conversations.change(store, cid, 'status', 'closed')
    conversations.delete(store, cid)
    page.close()


def check_live(browser, root, passcode, store, home, service):
    cid = conversations.start(store, 'Live fixture', 'Opening message\n' + 'Keep the reply off screen.\n' * 80, [])
    at = conversations.messages(store, cid)[-1]['at']
    chat = sign_in(browser, root, passcode)
    other = sign_in(browser, root, passcode)
    chat.set_viewport_size({'width': 1280, 'height': 800})
    sockets = set()

    def record(page, ws):
        path = urlsplit(ws.url).path
        if path == '/client/hubs/conversations_test':
            sockets.add(page)

    chat.on('websocket', lambda ws: record('chat', ws))
    other.on('websocket', lambda ws: record('other', ws))
    chat.goto(f'/conversations?id={cid}')
    other.goto('/runs')
    expect(chat.get_by_role('heading', name='Live fixture')).to_be_visible()
    deadline = monotonic() + 10
    while len(sockets) < 2 and monotonic() < deadline:
        chat.wait_for_timeout(50)
    assert sockets == {'chat', 'other'}, f'Pages connected: {sockets}'
    if service:
        deadline = monotonic() + 10
        while len(service.sockets) < 2 and monotonic() < deadline:
            chat.wait_for_timeout(50)
        assert len(service.sockets) >= 2
    tab = chat.get_by_role('tab', name='Runs 0')
    tab.focus()
    chat.evaluate('window.documentMarker = true')
    sent = cli_reply(home, cid, at, 'A live reply for the fixture.')
    assert sent['sent'] and sent['notified'], sent
    reply = chat.get_by_text('A live reply for the fixture.', exact=True)
    expect(reply).to_be_attached()
    expect(chat.locator('#conversation-status')).to_have_text('New agent reply.')
    expect(tab).to_be_focused()
    expect(other.get_by_role('link', name='Conversations, 1 unread')).to_be_visible()
    assert chat.evaluate('window.documentMarker')
    reply.scroll_into_view_if_needed()
    expect(other.get_by_role('link', name='Conversations', exact=True)).to_be_visible()
    if service:
        assert service.notices[-1] == {'conversation': cid}
        service.allow_connections = False
        service.allow_send = False
        service.drop()
        unsuccessful_notice = cli_reply(home, cid, sent['at'], 'A saved reply during a disconnect.')
        assert unsuccessful_notice['sent'] and not unsuccessful_notice['notified']
        assert conversations.messages(store, cid)[-1]['text'] == 'A saved reply during a disconnect.'
        service.allow_send = True
        service.allow_connections = True
        expect(chat.get_by_text('A saved reply during a disconnect.', exact=True)).to_be_attached(timeout=12000)
    chat.close()
    other.close()
    conversations.change(store, cid, 'status', 'closed')
    conversations.delete(store, cid)



def candidate_page(browser, root, passcode, store, home, axe):
    started_from = version.entry('binding-closeup')
    latest = version.current()
    older_run = seed_run(store, '#ece7ce', entry=started_from)
    book = books.update(store, older_run, '1-1', mark_fields={'should_pull': True})['book']
    release_rows = {f"{older_run['id']}_1-1": {'outcome': 'skipped'}}
    replay.publish(store, latest, release_rows)
    late_run = seed_run(store, '#ece0ca')
    books.update(store, late_run, '1-1', mark_fields={'should_pull': False})
    branch = 'browser-proposal'
    candidate = dict(latest, id=branch, flowchart=flowchart.presentation(latest)['flowchart'],
                     changes=[{'step': 'g_match', 'type': 'rule', 'text': LITERAL}])
    replay.publish(store, candidate, {f"{older_run['id']}_1-1": {'outcome': 'pull'}},
                   branch=branch, started_from=started_from['id'])
    cid = conversations.start(store, 'Proposal fixture', 'How could the result improve?', [
        {'kind': 'book', 'capture': older_run['capture_id'], 'book': book},
    ])
    first, = conversations.messages(store, cid)
    chat = sign_in(browser, root, passcode)
    scores = []
    chat.on('request', lambda request: scores.append(request.url) if '/compare.json?' in request.url else None)
    chat.goto(f'/conversations?id={cid}')
    expect(chat.get_by_role('tab', name='Books 1')).to_have_attribute('aria-selected', 'true')
    sent = cli_reply(home, cid, first['at'], 'The candidate changes the value check.', '--candidate', branch)
    assert sent['notified']
    partition = replay.candidate_key(branch)
    raw = store.tables.get('compare', partition, 'about')
    store.tables.put('compare', partition, 'about', dict(raw, candidate=LITERAL))
    expect(chat.get_by_role('heading', name='Proposal fixture')).to_be_visible()
    graph = chat.get_by_role('tab', name='Flowcharts 1')
    expect(graph).to_be_visible()
    expect(chat.get_by_role('tab', name='Books 1')).to_have_attribute('aria-selected', 'true')
    assert scores == []
    graph.click()
    panel = chat.get_by_role('tabpanel')
    expect(panel.get_by_text('Candidate', exact=True)).to_be_visible()
    expect(panel.get_by_text(LITERAL, exact=True)).to_be_visible()
    expect(panel.get_by_text(re.compile(r'1 marked book not scored yet'))).to_be_visible()
    expect(panel.get_by_text(re.compile(r'Latest release is'))).to_be_visible()
    expect(panel.get_by_role('button', name='Remove flowchart')).to_have_count(0)
    assert scores and not chat.evaluate('Boolean(window.scriptRan)')
    check_accessibility(chat, axe)
    panel.get_by_role('button', name='See flowchart').click()
    drawing = chat.get_by_role('dialog')
    expect(drawing).to_be_visible()
    expect(drawing.locator('[data-step="g_match"].changed.selected')).to_be_visible()
    drawing.get_by_role('button', name='Close', exact=True).click()
    chat.close()
    conversations.change(store, cid, 'status', 'closed')
    conversations.delete(store, cid)



def busy_note_keeps_the_live_badge(browser, root, passcode, store, home):
    run = seed_run(store, '#dedfc9')
    capture = run['capture_id']
    busy = repo.start_run(store, capture, 2, paid_job='browser-fixture')
    repo.save_run(store, dict(busy, status='running'))
    cid = conversations.start(store, 'Busy page fixture', 'A made-up question', [])
    first, = conversations.messages(store, cid)
    page = sign_in(browser, root, passcode)
    page.add_init_script("""
      const OriginalSocket = window.WebSocket;
      window.WebSocket = class extends OriginalSocket {
        constructor(...args) {
          super(...args);
          sessionStorage.liveAttempts = String(Number(sessionStorage.liveAttempts || 0) + 1);
          this.addEventListener('open', () => { window.liveConnected = true; });
        }
      };
    """)
    page.clock.install()
    try:
        page.goto(f"/captures/{capture}/images/1?run={run['id']}")
        for _ in range(3):
            page.locator('#busy-run').wait_for(state='attached')
            with page.expect_navigation():
                page.clock.run_for(4000)
        assert page.evaluate('Number(sessionStorage.liveAttempts || 0)') == 0
        page.get_by_text('Glass Meridian · skipped', exact=True).click()
        note = page.get_by_role('textbox', name='Note')
        note.fill('Keep this unsaved note')
        note.blur()
        page.clock.run_for(10001)
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if page.evaluate('window.liveConnected === true'):
                break
            sleep(.025)
        else:
            raise AssertionError('The page with the draft did not open a live connection')
        sent = cli_reply(home, cid, first['at'], 'An answer while the image is busy.')
        assert sent['notified']
        expect(page.get_by_role('link', name='Conversations, 1 unread')).to_be_visible()
        expect(note).to_have_value('Keep this unsaved note')
    finally:
        page.close()
        store.tables.delete('runs', 'run', busy['id'])
        conversations.change(store, cid, 'status', 'closed')
        conversations.delete(store, cid)

def retry_spacing(browser, root, passcode, service):
    page = sign_in(browser, root, passcode)
    page.add_init_script("""
      const OriginalSocket = window.WebSocket;
      window.fixtureSockets = [];
      window.WebSocket = class extends OriginalSocket {
        constructor(...args) {
          super(...args);
          const observed = {closed: false, opened: false};
          window.fixtureSockets.push(observed);
          this.addEventListener('close', () => { observed.closed = true; });
          this.addEventListener('open', () => { observed.opened = true; });
        }
      };
    """)
    instant = datetime.now(timezone.utc)
    page.clock.install(time=instant)
    page.clock.pause_at(instant + timedelta(seconds=1))
    service.allow_connections = False

    def count():
        return page.evaluate('window.fixtureSockets.length')

    def wait_for_socket(index, event):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if page.evaluate('([index, event]) => window.fixtureSockets[index]?.[event]', [index, event]):
                return
            sleep(.025)
        raise AssertionError(f'WebSocket attempt {index + 1} never reported {event}')

    try:
        page.goto('/runs')
        page.clock.run_for(1)
        wait_for_socket(0, 'closed')
        delays = [5000, 10000, 20000, 40000, 80000, 160000, *([300000] * 11)]
        assert sum(delays) > 3600000
        for attempt, delay in enumerate(delays, 1):
            page.clock.run_for(delay - 1)
            assert count() == attempt, f'WebSocket retried before {delay} ms'
            page.clock.run_for(1)
            wait_for_socket(attempt, 'closed')

        page.evaluate("""() => {
          Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true});
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        attempts = count()
        page.clock.run_for(360000)
        assert count() == attempts
        service.allow_connections = True
        page.evaluate("""() => {
          delete document.visibilityState;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.clock.run_for(1)
        wait_for_socket(attempts, 'opened')
    finally:
        service.allow_connections = True
        page.close()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--axe', type=Path, required=True)
    parser.add_argument('--real-service', action='store_true')
    args = parser.parse_args()
    try:
        store = emulator.store()
    except ValueError as exc:
        parser.error(str(exc))
    if args.real_service and (os.environ.get('SHELFSCAN_WEB_PUBSUB_HUB') != 'conversations_test'
                              or not os.environ.get('SHELFSCAN_WEB_PUBSUB', '').startswith(
                                  'Endpoint=https://norris-shelfscan-pubsub-fdaad4.webpubsub.azure.com;')):
        parser.error('The real service run requires the approved conversations_test hub')
    Path('var').mkdir(exist_ok=True)
    with TemporaryDirectory(dir='var') as directory, (nullcontext() if args.real_service else live_service()) as service:
        if not store.container.exists():
            store.container.create_container()
        store.tables.create()
        home = Path(directory).resolve()
        passcode = secrets.token_hex(8)
        os.environ.update(SHELFSCAN_HOME=str(home), SHELFSCAN_PASSCODE=passcode,
                          SHELFSCAN_SECRET=secrets.token_hex(16), SHELFSCAN_INSECURE_COOKIE='1',
                          ANTHROPIC_API_KEY='browser-fixture', SHELFSCAN_WEB_PUBSUB_HUB='conversations_test')
        os.environ.pop('ANTHROPIC_ADMIN_KEY', None)
        if service:
            os.environ['SHELFSCAN_WEB_PUBSUB'] = service.connection
        with running_app(home, 'conversations') as root, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            if service:
                exercise_page(browser, root, passcode, store, args.axe)
                candidate_page(browser, root, passcode, store, home, args.axe)
            check_live(browser, root, passcode, store, home, service)
            if service:
                retry_spacing(browser, root, passcode, service)
                busy_note_keeps_the_live_badge(browser, root, passcode, store, home)
            browser.close()
    print('Browser conversations passed with the real test hub.' if args.real_service else
          'Browser conversations passed with the local Web PubSub service.')


if __name__ == '__main__':
    main()

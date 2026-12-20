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
from urllib.parse import parse_qs, urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

from shelfscan import books, conversations, flowchart, live, replay, repo, version
from tests import emulator
from tests.browser_done_when import pull
from tests.browser_fixture import SPINE, seed_competing_books, seed_run
from tests.browser_journey import check_accessibility
from tests.browser_regressions import running_app, sign_in
from tests.candidate_fixture import publish_candidate, git, new_checkout, pin_drawing, sales_data, tool
from tests.live_service import live_service

LITERAL = '<img src=x onerror="window.scriptRan=true">'


def cli_reply(home, cid, at, text, *options):
    called = subprocess.run([sys.executable, '-m', 'tools.talk', '--azure', '--files', str(home / 'agent'),
                             'reply', cid, '--after', at, '--text', text, '--send', *options],
                            text=True, capture_output=True, timeout=25)
    assert called.returncode == 0, called.stderr
    return json.loads(called.stdout)


def the_sme_can_start_rename_close_reopen_and_delete_a_conversation(browser, root, passcode, store, axe):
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
    expect(page.locator('#conversation-save-status')).to_have_text('Message sent.')
    expect(page.locator('#conversation-status')).not_to_contain_text('Sign in again')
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


def discuss_this_outcome_keeps_its_run_and_retry_adds_the_missing_book_without_losing_the_draft(browser, root, passcode, store):
    older = seed_run(store, '#e8ddc1', old=True)
    capture = repo.load_capture(store, older['capture_id'])
    book = books.update(store, older, '1-1', mark_fields={'note': 'Check the edition'})['book']
    newer = seed_run(store, '#e8ddc1', capture=capture, pulls=[pull(SPINE)])
    oldest = {'kind': 'run', 'id': older['id']}
    latest = {'kind': 'run', 'id': newer['id']}
    attached_book = {'kind': 'book', 'capture': capture['id'], 'book': book}
    page = sign_in(browser, root, passcode)
    page.goto('/runs?' + urlencode({'run': older['id'], 'spine_scan': '1-1'}))
    page.get_by_role('link', name='Discuss this outcome').click()
    page.get_by_role('textbox', name='Title').fill('The older outcome')
    page.get_by_role('textbox', name='Message').fill('Which outcome fits this book?')
    page.get_by_role('button', name='Start conversation').click()
    expect(page).to_have_url(re.compile(r'/conversations\?id=[a-f0-9]+$'))
    cid = parse_qs(urlsplit(page.url).query)['id'][0]
    assert conversations.references(store, cid) == [attached_book, oldest]

    for selected, expected in (('', newer), (older['version'], older)):
        page.goto('/marked?' + urlencode({'capture': capture['id'], 'book': book, 'version': selected}))
        link = page.get_by_role('link', name='Discuss this outcome')
        expect(link).to_be_visible()
        assert parse_qs(urlsplit(link.get_attribute('href')).query)['run'] == [expected['id']]
        link.click()
        draft = 'Keep this unsent draft while attaching.'
        page.get_by_role('textbox', name='Message').fill(draft)
        page.get_by_role('combobox', name='Or add to an open conversation').select_option(cid)
        add = page.get_by_role('button', name='Add to conversation', exact=True)
        if not selected:
            path = f"/conversations/{cid}/references/book/{capture['id']}/{book}"
            assert page.request.delete(path).ok
            page.route('**/conversations/*/references/book/**', lambda route: route.fulfill(
                status=503, json={'error': 'The book could not be saved'}), times=1)
            add.click()
            expect(page.locator('#conversation-status')).to_have_text(
                'The book could not be saved 1 of 2 references attached.')
            expect(page.get_by_role('textbox', name='Message')).to_have_value(draft)
            assert conversations.references(store, cid) == sorted([oldest, latest], key=lambda ref: ref['id'])
        add.click()
        expect(page.get_by_role('heading', name='The older outcome')).to_be_visible()
        expect(page.get_by_role('textbox', name='Write to the agent')).to_have_value(draft)
        assert len(conversations.messages(store, cid)) == 1
        assert conversations.references(store, cid) == [attached_book, *sorted([oldest, latest], key=lambda ref: ref['id'])]

    outcomes = page.get_by_role('tabpanel')
    expect(outcomes.get_by_text('made-up sale', exact=False)).to_be_visible()
    expect(outcomes.get_by_text(re.compile(r' · skipped$'))).to_be_visible()
    expect(outcomes.get_by_text(re.compile(r' · pull\b'))).to_be_visible()
    assert outcomes.locator('time').evaluate_all('nodes => nodes.map(node => node.dateTime)') == [
        newer['created'], older['created'],
    ]

    for url, label, ref in (
        ('/runs?' + urlencode({'run': older['id']}), 'Discuss this run', oldest),
        ('/flowcharts?' + urlencode({'version': older['version']}), 'Discuss this flowchart',
         {'kind': 'flowchart', 'id': older['version']}),
    ):
        page.goto(url)
        page.get_by_role('link', name=label, exact=True).click()
        page.get_by_role('textbox', name='Title').fill(label)
        page.get_by_role('textbox', name='Message').fill('A question about the linked item')
        page.get_by_role('button', name='Start conversation').click()
        expect(page).to_have_url(re.compile(r'/conversations\?id=[a-f0-9]+$'))
        linked = parse_qs(urlsplit(page.url).query)['id'][0]
        assert conversations.references(store, linked) == [ref]
    page.close()


def unavailable_references_are_labelled_and_the_sme_can_still_send_a_message(browser, root, passcode, store):
    run = seed_run(store, '#dfecec')
    capture = run['capture_id']
    book = books.update(store, run, '1-1', mark_fields={'note': 'Fixture note'}, starred=True)['book']
    cid = conversations.start(store, 'References removed', 'The conversation stays available', [
        {'kind': 'book', 'capture': capture, 'book': book}, {'kind': 'run', 'id': run['id']},
    ])
    store.tables.delete('marks', 'mark', f'{capture}_{book}')
    page = sign_in(browser, root, passcode)
    page.goto(f'/conversations?id={cid}')
    panel = page.get_by_role('tabpanel')
    expect(panel.get_by_text('Mark unavailable', exact=True)).to_be_visible()

    store.tables.delete('books', capture, book)
    store.tables.delete('runs', 'run', run['id'])
    store.tables.put('references', cid, 'flowchart:removed-fixture-version', {})
    page.reload()
    expect(panel.get_by_text('Book or mark unavailable')).to_be_visible()
    panel.get_by_role('button', name='Remove book').click()
    expect(page.get_by_role('tab', name='Books 0')).to_be_visible()
    page.get_by_role('tab', name='Runs 1').click()
    expect(panel.get_by_text('Run unavailable')).to_be_visible()
    panel.get_by_role('button', name='Remove run').click()
    expect(page.get_by_role('tab', name='Runs 0')).to_be_visible()
    page.get_by_role('tab', name='Flowcharts 1').click()
    expect(panel.get_by_text('Flowchart no longer available')).to_be_visible()
    page.get_by_role('textbox', name='Write to the agent').fill('A message after the references disappeared')
    page.get_by_role('button', name='Send', exact=True).click()
    expect(page.get_by_text('A message after the references disappeared', exact=True)).to_be_visible()
    page.close()


def a_live_reply_appears_without_reload_and_reading_it_clears_the_conversations_badge_on_runs(browser, root, passcode, store, home, service):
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
        for page in (chat, other):
            page.route('**/live.json', lambda route: route.fulfill(json={'url': None}))
        live.disconnect_clients(service.connection, service.hub)
        assert all(socket.closed for socket in service.sockets)
        offline = cli_reply(home, cid, unsuccessful_notice['at'], 'A reply while live updates are off.')
        assert offline['sent']
        expect(chat.get_by_text('A reply while live updates are off.', exact=True)).to_have_count(0)
        chat.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(chat.get_by_text('A reply while live updates are off.', exact=True)).to_be_attached()
    chat.close()
    other.close()
    conversations.change(store, cid, 'status', 'closed')
    conversations.delete(store, cid)



def after_candidate_replacement_the_open_card_keeps_its_drawing_until_the_flowcharts_tab_reopens(browser, root, passcode, store, home, axe):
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
    publish_candidate(store, candidate, {f"{older_run['id']}_1-1": {'outcome': 'pull'}},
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

    alternative = flowchart.presentation(version.entry('author-and-edition-lookup'))['flowchart']
    replacement = dict(candidate, flowchart=alternative, changes=[])
    publish_candidate(store, replacement, {f"{older_run['id']}_1-1": {'outcome': 'skipped'}},
                   branch=branch, started_from=started_from['id'])
    panel.get_by_role('button', name='See flowchart').click()
    expect(drawing.locator('[data-step="g_match"].changed.selected')).to_be_visible()
    drawing.get_by_role('button', name='Close', exact=True).click()
    chat.get_by_role('tab', name='Books 1').click()
    graph.click()
    expect(panel.get_by_role('heading', name=re.compile(branch))).to_be_visible()
    expect(panel.get_by_text(LITERAL, exact=True)).to_have_count(0)
    panel.get_by_role('button', name='See flowchart').click()
    expect(drawing.locator('[data-step="binding"]')).to_have_count(0)
    expect(drawing.locator('tome-flowchart')).to_be_visible()
    drawing.get_by_role('button', name='Close', exact=True).click()

    store.tables.delete('compare', partition, 'about')
    chat.reload()
    chat.get_by_role('tab', name='Flowcharts 1').click()
    expect(panel.get_by_text('Flowchart no longer available')).to_be_visible()
    chat.close()
    conversations.change(store, cid, 'status', 'closed')
    conversations.delete(store, cid)


def after_candidate_promotion_the_sme_can_remove_the_released_flowchart_reference(browser, store, home, passcode):
    checkout = home / 'release-checkout'
    new_checkout(checkout)
    branch = 'candidate/browser-release'
    git(checkout, 'checkout', '-qb', branch)

    released = version.current()
    candidate = dict(released, id='browser-released-proposal', fingerprint=version.expected_fingerprint(released),
                     changes=[{'step': 'g_match', 'type': 'rule', 'text': 'Use the revised edition sales'}])
    pin_drawing(checkout, candidate, released)
    (checkout / 'data' / 'versions.json').write_text(json.dumps([*version.entries(), candidate]))
    git(checkout, 'add', 'data')
    git(checkout, 'commit', '-qm', 'Add the fixture candidate')

    sales_data(store, version.sales_data_id(released), 150, home)
    run = seed_run(store, '#decfb7', old=True)
    book = books.update(store, run, '1-1', mark_fields={'should_pull': True})['book']
    publication = tool(checkout, 'replay', '--azure', '--candidate', branch)
    assert publication.returncode == 0, publication.stdout + publication.stderr
    partition = replay.candidate_key(branch)
    assert replay.read(store, partition)[1][f"{run['id']}_1-1"]['outcome'] == 'pull'

    cid = conversations.start(store, 'Review this proposal', 'Could the outcome improve?', [
        {'kind': 'book', 'capture': run['capture_id'], 'book': book},
    ])
    first, = conversations.messages(store, cid)
    reply = cli_reply(home, cid, first['at'], 'Here is the candidate for review.', '--candidate', branch)
    assert reply['sent']
    catalog = checkout / 'data' / 'versions.json'
    catalog.write_text(json.dumps(version.entries()))
    with running_app(home, 'candidate-before-release', checkout=checkout) as root:
        page = sign_in(browser, root, passcode)
        page.goto(f'/conversations?id={cid}')
        page.get_by_role('tab', name='Flowcharts 1').click()
        panel = page.get_by_role('tabpanel')
        expect(panel.get_by_text('Candidate', exact=True)).to_be_visible()
        expect(panel.get_by_role('button', name='Remove flowchart')).to_have_count(0)
        page.evaluate('window.beforePromotion = true')

        catalog.write_text(json.dumps([*version.entries(), candidate]))
        released_replay = tool(checkout, 'replay', '--azure', SHELFSCAN_CANDIDATE=branch)
        assert released_replay.returncode == 0, released_replay.stdout + released_replay.stderr
        promotion = tool(checkout, 'promote_candidate', '--candidate', branch)
        assert promotion.returncode == 0, promotion.stdout + promotion.stderr
        assert replay.about(store, partition) is None

        page.get_by_role('tab', name='Books 1').click()
        page.get_by_role('tab', name='Flowcharts 1').click()
        expect(panel.get_by_role('link', name=re.compile(r'^Flowchart v\d'))).to_have_attribute(
            'href', f"/flowcharts?version={candidate['id']}")
        assert page.evaluate('window.beforePromotion')
        expect(panel.get_by_text('Candidate', exact=True)).to_have_count(0)
        panel.get_by_role('button', name='Remove flowchart').click()
        expect(page.get_by_role('tab', name='Flowcharts 0')).to_be_visible()
        page.close()



def start_conversation_disables_title_message_and_reference_edits_and_keeps_the_draft_if_saving_fails(browser, root, passcode, store):
    run = seed_run(store, '#d6bca4')
    existing = conversations.start(store, 'Existing thread', 'Example question', [])
    page = sign_in(browser, root, passcode)
    page.goto('/conversations?' + urlencode({'add': 'run/' + run['id']}))
    title = page.get_by_role('textbox', name='Title')
    message = page.get_by_role('textbox', name='Message')
    title.fill('Fixture draft')
    message.fill('Keep these words')
    pending = []
    page.route('**/conversations', lambda route: pending.append(route), times=1)
    with page.expect_request(lambda request: request.method == 'POST'):
        page.get_by_role('button', name='Start conversation').click()
    expect(title).to_be_disabled()
    expect(message).to_be_disabled()
    expect(page.get_by_role('button', name='Add to conversation')).to_be_disabled()
    assert page.locator('.conversation-references').evaluate('node => node.inert')
    assert len(pending) == 1
    pending[0].fulfill(status=503, json={'error': 'Synthetic save failure'})
    expect(page.locator('#conversation-status')).to_have_text('Synthetic save failure')
    expect(title).to_have_value('Fixture draft')
    expect(message).to_have_value('Keep these words')
    assert not page.locator('.conversation-references').evaluate('node => node.inert')
    assert conversations.references(store, existing) == []
    page.get_by_role('button', name='Start conversation').click()
    expect(page.get_by_role('heading', name='Fixture draft')).to_be_visible()
    page.close()


def send_and_rename_show_a_saved_confirmation_even_if_refresh_fails_and_keep_the_next_draft(browser, root, passcode, store):
    cid = conversations.start(store, 'Saved messages', 'Example question', [])
    page = sign_in(browser, root, passcode)
    page.goto(f'/conversations?id={cid}')
    draft = page.get_by_role('textbox', name='Write to the agent')
    draft.fill('Persist this message')
    page.route(f'**/conversations/{cid}.json', lambda route: route.fulfill(status=503), times=1)
    page.get_by_role('button', name='Send', exact=True).click()
    expect(page.locator('#conversation-save-status')).to_contain_text('Message sent. The view could not refresh yet.')
    draft.fill('The next draft')
    expect(page.get_by_text('Persist this message', exact=True)).to_be_visible()
    expect(draft).to_have_value('The next draft')

    previous = conversations.messages(store, cid)[-1]['at']
    conversations.reply(store, cid, previous, 'An agent reply during rename')
    page.get_by_role('button', name='Rename').click()
    page.get_by_role('textbox', name='Title').fill('Saved title')
    page.route('**/conversations.json', lambda route: route.fulfill(status=503), times=1)
    page.get_by_role('button', name='Save title').click()
    expect(page.locator('#conversation-save-status')).to_contain_text('Title saved. The view could not refresh yet.')
    expect(page.get_by_role('heading', name='Saved title')).to_be_visible()
    expect(page.locator('#conversation-status')).to_have_text('New agent reply.')
    expect(page.get_by_role('button', name='Rename')).to_be_focused()
    expect(page.locator('.conversation-list').get_by_text('Saved title', exact=True)).to_be_visible()
    expect(draft).to_have_value('The next draft')
    assert [item['text'] for item in conversations.messages(store, cid)] == [
        'Example question', 'Persist this message', 'An agent reply during rename',
    ]
    page.close()


def when_the_conversation_list_fails_the_open_conversation_and_draft_stay_visible(browser, root, passcode, store):
    cid = conversations.start(store, 'Recovered thread', 'Example question', [])
    page = sign_in(browser, root, passcode)
    page.add_init_script('''
      const realFetch = window.fetch.bind(window);
      let delay = true;
      window.fetch = (url, options) => {
        if (location.pathname === '/conversations' && url === '/conversations.json' && delay) {
          delay = false;
          return new Promise(resolve => {
            window.failInitialList = () => resolve(new Response('', {status: 503}));
          });
        }
        return realFetch(url, options);
      };
    ''')
    page.goto(f'/conversations?id={cid}', wait_until='domcontentloaded')
    page.wait_for_function('typeof window.failInitialList === "function"')
    expect(page.get_by_role('heading', name='Recovered thread')).to_be_visible()
    draft = page.get_by_role('textbox', name='Write to the agent')
    draft.fill('Draft survives the list failure')
    with page.expect_response(lambda response: response.url.endswith(f'/conversations/{cid}.json') and response.ok):
        page.evaluate('''id => document.dispatchEvent(new CustomEvent('conversation-update', {
            detail: {conversation: id, rows: Promise.resolve([])}
        }))''', cid)
    with page.expect_response(lambda response: response.url.endswith('/conversations.json') and response.ok):
        page.evaluate('window.failInitialList()')
    expect(page.get_by_role('heading', name='Recovered thread')).to_be_visible()
    expect(draft).to_have_value('Draft survives the list failure')
    page.close()


def attach_selected_loads_each_selected_run_only_once(browser, root, passcode, store):
    first, second = [seed_run(store, tone) for tone in ('#e0c1c5', '#c5e0c1')]
    cid = conversations.start(store, 'Several runs', 'Example question', [])
    page = sign_in(browser, root, passcode)
    page.goto(f'/conversations?id={cid}')
    page.get_by_role('tab', name='Runs 0').click()
    page.get_by_role('button', name='Add', exact=True).click()
    for run in (first, second):
        page.locator(f'input[value="run/{run["id"]}"]').check()
    loads = []
    page.on('request', lambda request: loads.append(urlsplit(request.url).path)
            if re.search(r'/runs/[^/]+\.json$', request.url) else None)
    page.get_by_role('button', name='Attach selected').click()
    expect(page.get_by_role('tabpanel').get_by_role('link', name=re.compile('Run of'))).to_have_count(2)
    assert sorted(loads) == sorted(f'/runs/{run["id"]}.json' for run in (first, second)), loads
    page.close()


def save_note_on_the_image_page_updates_the_note_for_the_same_book_shown_on_the_conversation_card(browser, root, passcode, store):
    run, marked, retained = seed_competing_books(store)
    rid, capture = run['id'], marked['capture']
    cid = conversations.start(store, 'Discuss the marked copy', 'Fixture message', [marked, {'kind': 'run', 'id': rid}])
    exact_book = retained['book']
    exact_anchor = store.tables.get('books', capture, exact_book)
    page = sign_in(browser, root, passcode)
    page.goto(f'/conversations?id={cid}')
    card = page.get_by_role('tabpanel')
    expect(card.get_by_text('Check the edition')).to_be_visible()
    expect(card.get_by_text('Made-up sale', exact=False)).to_be_visible()
    expect(card.locator(f'a[href="/runs?run={rid}&spine_scan=1-2"]')).to_be_visible()

    page.goto(f'/captures/{capture}/images/1?run={rid}')
    correct = page.locator('details').filter(has_text='Glass Meridian revised · pull')
    correct.locator('summary').click()
    note = correct.get_by_role('textbox', name='Note')
    expect(note).to_have_value('Check the edition')
    note.fill('Check the binding')
    with page.expect_response(lambda response: response.request.method == 'PATCH' and response.url.endswith('/1-2/mark')) as saved:
        correct.get_by_role('button', name='Save note').click()
    assert saved.value.ok and saved.value.json()['book'] == marked['book']
    assert store.tables.get('marks', 'mark', f"{capture}_{marked['book']}")['note'] == 'Check the binding'
    assert store.tables.get('books', capture, exact_book) == exact_anchor
    assert (capture, exact_book) not in books.feedback(store, capture)
    page.close()


def when_a_runs_outcomes_fail_to_load_its_link_stays_under_the_book_from_its_capture(browser, root, passcode, store):
    earlier = seed_run(store, '#aadaef')
    capture = repo.load_capture(store, earlier['capture_id'])
    retry = seed_run(store, '#aadaef', capture=capture, pulls=[pull(SPINE)])
    repo.save_run(store, dict(retry, order_at='2001-01-01T00:00:00+00:00'))
    book = books.update(store, earlier, '1-1', mark_fields={'should_pull': True})['book']
    other = seed_run(store, '#cadeee', readings=[dict(SPINE, title='Different shelf')])
    other_book = books.update(store, other, '1-1', mark_fields={'should_pull': False})['book']
    unknown = repo.start_run(store, other['capture_id'], 2)['id']
    cid = conversations.start(store, 'Outcome attribution', 'Synthetic question', [
        {'kind': 'book', 'capture': capture['id'], 'book': book},
        {'kind': 'book', 'capture': other['capture_id'], 'book': other_book},
        {'kind': 'run', 'id': earlier['id']}, {'kind': 'run', 'id': retry['id']},
        {'kind': 'run', 'id': unknown},
    ])
    store.tables.delete('runs', 'run', unknown)
    page = sign_in(browser, root, passcode)
    blocked = f"**/runs/{earlier['id']}.json"
    page.route(blocked, lambda route: route.fulfill(status=503))
    page.goto(f'/conversations?id={cid}')
    panel = page.get_by_role('tabpanel')
    related = panel.locator('.reference-card').filter(has=page.get_by_role('link', name='Glass Meridian', exact=True))
    unrelated = panel.locator('.reference-card').filter(has=page.get_by_role('link', name='Different shelf', exact=True))
    expect(related.get_by_text('Outcome unavailable', exact=False)).to_be_visible()
    expect(related.get_by_role('link', name='Attached Run')).to_have_attribute('href', f"/runs?run={earlier['id']}")
    expect(related.get_by_text('made-up sale', exact=False)).to_be_visible()
    expect(unrelated.get_by_text('Outcome unavailable', exact=False)).to_have_count(0)
    expect(unrelated.locator(f'a[href="/runs?run={other["id"]}&spine_scan=1-1"]')).to_be_visible()
    page.unroute(blocked)
    page.get_by_role('tab', name='Runs 3').click()
    expect(panel.get_by_role('link', name='Run unavailable')).to_have_attribute('href', f'/runs?run={unknown}')
    page.get_by_role('tab', name='Books 2').click()
    expect(panel.get_by_text('Outcome unavailable', exact=False)).to_have_count(0)
    expect(related.locator('time')).to_have_count(2)
    assert related.locator('time').evaluate_all('nodes => nodes.map(node => node.dateTime)') == [
        earlier['created'], retry['created'],
    ]
    page.close()


def the_sme_can_choose_the_intended_conversation_and_book_when_titles_match(browser, root, passcode, store):
    first, second = [conversations.start(store, 'Matching title', 'Synthetic question', []) for _ in range(2)]
    runs = [seed_run(store, tone) for tone in ('#cbc9f1', '#c9efcb')]
    selected = books.update(store, runs[1], '1-1', mark_fields={'should_pull': True})['book']
    books.update(store, runs[0], '1-1', mark_fields={'should_pull': True})
    page = sign_in(browser, root, passcode)
    page.goto('/conversations?' + urlencode({'add': 'run/' + runs[0]['id']}))
    picker = page.get_by_role('combobox', name='Or add to an open conversation')
    options = picker.get_by_role('option').filter(has_text='Matching title').all_text_contents()
    assert len(set(options)) == 2
    picker.select_option(label=next(text for text in options if second[:8] in text))
    page.get_by_role('button', name='Add to conversation').click()
    expect(page).to_have_url(re.compile(rf'id={second}'))
    page.get_by_role('button', name='Add', exact=True).click()
    only_second = page.get_by_role('checkbox', name=re.compile(r'Capture ' + runs[1]['capture_id'][:8]))
    only_second.check()
    page.get_by_role('button', name='Attach selected').click()
    expect(page.get_by_role('tab', name='Books 1')).to_be_visible()
    assert conversations.references(store, first) == []
    assert {'kind': 'book', 'capture': runs[1]['capture_id'], 'book': selected} in conversations.references(store, second)
    page.close()


def an_incoming_reply_updates_the_badge_and_keeps_the_unsaved_note_while_a_run_is_in_progress(browser, root, passcode, store, home):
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

def a_seen_update_waits_for_visible_reply_words_and_a_closed_dialog_then_retries_on_failure(browser, root, passcode, store):
    cid = conversations.start(store, 'Visible replies', 'A fixture question', [])
    [question] = conversations.messages(store, cid)
    conversations.reply(store, cid, question['at'], 'An earlier reply')
    latest, _ = conversations.reply(store, cid, question['at'], '\n' * 8 + 'The newest reply')
    page = sign_in(browser, root, passcode)
    try:
        page.add_init_script("Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true})")
        page.goto('/conversations?' + urlencode({'id': cid}))
        expect(page.get_by_text('The newest reply', exact=True)).to_be_attached()
        requests = []
        page.route(f'**/conversations/{cid}', lambda route: route.fulfill(
            status=503, json={'error': 'Fixture interruption'}), times=1)

        def capture(request):
            if request.method == 'PATCH':
                requests.append(request.post_data_json['seen'])

        page.on('request', capture)
        page.evaluate("""() => {
          for (const item of document.querySelectorAll('.message[data-from="agent"]')) {
            const offset = item.textContent.includes('The newest reply') ? 75 : 30;
            Object.assign(item.style, {position: 'fixed', top: (innerHeight - offset) + 'px'});
          }
          delete document.visibilityState;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        assert not requests
        page.evaluate("""() => {
          document.querySelector('dialog').showModal();
          for (const item of document.querySelectorAll('.message[data-from="agent"]')) item.removeAttribute('style');
          window.dispatchEvent(new Event('resize'));
        }""")
        assert not requests
        with page.expect_response(lambda response: response.request.method == 'PATCH' and response.ok):
            page.evaluate("document.querySelector('dialog').close()")
        assert requests == [latest, latest], requests
        assert conversations.conversation(store, cid)['seen'] == latest
    finally:
        page.close()
        conversations.change(store, cid, 'status', 'closed')
        conversations.delete(store, cid)


def live_retries_back_off_from_five_seconds_to_five_minutes_and_pause_while_the_tab_is_hidden(browser, root, passcode):
    page = sign_in(browser, root, passcode)
    # Chromium throttles failed handshakes on its own clock. Control negotiation
    # and socket events here so the application timers can be checked to the millisecond.
    page.add_init_script("""
      const realFetch = window.fetch.bind(window);
      window.fetch = async (url, options) => url === '/live.json'
        ? Response.json({url: 'wss://fixture.invalid'})
        : realFetch(url, options);
      window.fixtureSockets = [];
      window.WebSocket = class {
        constructor() { window.fixtureSockets.push(this); }
        close() { this.onclose(); }
      };
    """)
    instant = datetime.now(timezone.utc)
    page.clock.install(time=instant)
    page.clock.pause_at(instant + timedelta(seconds=1))

    def count():
        return page.evaluate('window.fixtureSockets.length')

    def reject_attempt(attempt):
        assert count() == attempt, f'Expected WebSocket attempt {attempt}'
        page.evaluate('window.fixtureSockets.at(-1).close()')

    try:
        page.goto('/runs')
        page.clock.run_for(1)
        reject_attempt(1)
        delays = [5000, 10000, 20000, 40000, 80000, 160000, *([300000] * 11)]
        assert sum(delays) > 3600000
        for attempt, delay in enumerate(delays, 1):
            page.clock.run_for(delay - 1)
            assert count() == attempt, f'WebSocket retried before {delay} ms'
            page.clock.run_for(1)
            reject_attempt(attempt + 1)

        page.evaluate("""() => {
          Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true});
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        attempts = count()
        page.clock.run_for(360000)
        assert count() == attempts, 'WebSocket retried while the page was hidden'
        page.evaluate("""() => {
          delete document.visibilityState;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.clock.run_for(1)
        assert count() == attempts + 1, 'WebSocket did not reconnect on resume'
        page.evaluate('window.fixtureSockets.at(-1).onopen()')
    finally:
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
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            with running_app(home, 'conversations') as root:
                if service:
                    the_sme_can_start_rename_close_reopen_and_delete_a_conversation(browser, root, passcode, store, args.axe)
                    discuss_this_outcome_keeps_its_run_and_retry_adds_the_missing_book_without_losing_the_draft(browser, root, passcode, store)
                    unavailable_references_are_labelled_and_the_sme_can_still_send_a_message(browser, root, passcode, store)
                    after_candidate_replacement_the_open_card_keeps_its_drawing_until_the_flowcharts_tab_reopens(browser, root, passcode, store, home, args.axe)
                    start_conversation_disables_title_message_and_reference_edits_and_keeps_the_draft_if_saving_fails(browser, root, passcode, store)
                    send_and_rename_show_a_saved_confirmation_even_if_refresh_fails_and_keep_the_next_draft(browser, root, passcode, store)
                    when_the_conversation_list_fails_the_open_conversation_and_draft_stay_visible(browser, root, passcode, store)
                    attach_selected_loads_each_selected_run_only_once(browser, root, passcode, store)
                    the_sme_can_choose_the_intended_conversation_and_book_when_titles_match(browser, root, passcode, store)
                    save_note_on_the_image_page_updates_the_note_for_the_same_book_shown_on_the_conversation_card(
                        browser, root, passcode, store)
                    when_a_runs_outcomes_fail_to_load_its_link_stays_under_the_book_from_its_capture(
                        browser, root, passcode, store)
                a_live_reply_appears_without_reload_and_reading_it_clears_the_conversations_badge_on_runs(
                    browser, root, passcode, store, home, service)
                if service:
                    a_seen_update_waits_for_visible_reply_words_and_a_closed_dialog_then_retries_on_failure(browser, root, passcode, store)
                    live_retries_back_off_from_five_seconds_to_five_minutes_and_pause_while_the_tab_is_hidden(browser, root, passcode)
                    an_incoming_reply_updates_the_badge_and_keeps_the_unsaved_note_while_a_run_is_in_progress(browser, root, passcode, store, home)
            if service:
                after_candidate_promotion_the_sme_can_remove_the_released_flowchart_reference(browser, store, home, passcode)
            browser.close()
    print('Browser conversations passed with the real test hub.' if args.real_service else
          'Browser conversations passed with the local Web PubSub service.')


if __name__ == '__main__':
    main()

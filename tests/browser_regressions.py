"""The paid reread, candidate promotion and replay publication journeys."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.parse import urlencode
from urllib.request import urlopen

from playwright.sync_api import expect

from shelfscan import books, claude, pipeline, reader, replay, repo, reread, version
from shelfscan.store import Conflict
from tools.promote_candidate import promote
from tests.browser_fixture import read_shelf, refuse_provider, seed_run
from tests.candidate_fixture import publish_candidate


@contextmanager
def running_app(home, name, *, checkout=None):
    port = home / f'{name}.port'
    log = home / f'{name}.log'
    with log.open('w') as output:
        process = subprocess.Popen([sys.executable, '-m', 'tests.browser_fixture', str(port)],
                                   cwd=checkout, stdout=output, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline and process.poll() is None:
                if port.is_file() and port.stat().st_size:
                    root = f'http://127.0.0.1:{port.read_text()}'
                    with urlopen(root + '/healthz', timeout=2) as response:
                        assert response.read() == b'ok'
                    break
                time.sleep(.05)
            else:
                raise AssertionError('The synthetic app did not start')
            yield root
        except Exception:
            print('\n'.join(log.read_text().splitlines()[-20:]), file=sys.stderr)
            raise
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def sign_in(browser, root, passcode):
    page = browser.new_page(base_url=root, viewport={'width': 640, 'height': 800})
    page.goto('/login')
    page.locator('input[name="passcode"]').fill(passcode)
    page.get_by_role('button', name='Sign in').click()
    expect(page).to_have_url(root + '/')
    return page


def ledger_costs(home):
    return [json.loads(line)['cost'] for line in (home / 'spend.jsonl').read_text().splitlines()]


def paid_panel(browser, store, home, passcode):
    entry = version.current()
    runs = [seed_run(store, tone, old=True) for tone in ('#ededc0', '#eadbc0')]
    for run in runs:
        books.update(store, run, '1-1', mark_fields={'should_pull': False})
    path = '/compare?' + urlencode({'before': 'asran', 'after': entry['id']})
    ledger = home / 'spend.jsonl'
    ledger.write_text(json.dumps({'at': time.time(), 'cost': 9.90}) + '\n')
    replay.publish(store, entry, {})
    with running_app(home, 'before-restart') as root:
        page = sign_in(browser, root, passcode)
        page.goto(path)
        card = page.get_by_role('region', name='Paid rerun')
        start = card.get_by_role('button', name='Start paid rerun')
        comparisons, posts = [], []
        changed = re.compile(r'/compare\.json\?before=asran&after=asran$')

        def hold_first_comparisons(route):
            if len(comparisons) < 2:
                comparisons.append(route)
            else:
                route.continue_()

        page.route(changed, hold_first_comparisons)

        def refuse_old_quote(route):
            posts.append(route.request.post_data)
            route.fulfill(status=409, json={'error': 'The old quote must not be sent'})

        page.route('**/compare/rerun', refuse_old_quote)
        expect(start).to_be_enabled()
        with page.expect_request(changed):
            page.get_by_role('combobox', name='After').select_option('asran')
        expect(start).to_be_disabled()
        start.dispatch_event('click')
        comparisons[0].fulfill(status=503, json={'error': 'Comparison unavailable'})
        expect(page.locator('#compare-status')).to_have_text('Comparison unavailable')
        expect(start).to_be_disabled()
        start.dispatch_event('click')
        page.get_by_role('combobox', name='After').select_option(entry['id'])
        expect(start).to_be_enabled()
        assert not posts
        page.unroute('**/compare/rerun', refuse_old_quote)

        page.evaluate("""() => {
          const json = Response.prototype.json;
          Response.prototype.json = async function () {
            const data = await json.call(this);
            if (data.error === 'Earlier comparison failed') setTimeout(() => { window.earlierFailureRead = true; });
            return data;
          };
        }""")
        selection = page.get_by_role('combobox', name='After')
        with page.expect_request(changed):
            selection.select_option('asran')
        selection.select_option(entry['id'])
        expect(start).to_be_enabled()
        with page.expect_request(changed):
            selection.select_option('asran')
        status = page.locator('#compare-status')
        expect(status).to_contain_text('Comparison updated')
        comparisons[1].fulfill(status=503, json={'error': 'Earlier comparison failed'})
        page.wait_for_function('window.earlierFailureRead === true')
        expect(status).to_contain_text('Comparison updated')
        selection.select_option(entry['id'])
        expect(start).to_be_enabled()

        card.get_by_role('button', name='Start paid rerun').click()
        expect(card.get_by_text('Reread so far: 1 of 2 captures · paused: limit')).to_be_visible(timeout=10000)
        expect(card.get_by_role('button', name='Resume paid rerun')).to_be_enabled()
        assert sorted(len(repo.list_runs(store, run['capture_id'])) for run in runs) == [1, 2]
        assert ledger_costs(home) == [9.9, .25]
        page.close()

    earlier = [dict(json.loads(line), at=time.time() - 86400) for line in ledger.read_text().splitlines()]
    ledger.write_text(''.join(json.dumps(row) + '\n' for row in earlier))
    with running_app(home, 'after-restart') as root:
        page = sign_in(browser, root, passcode)
        page.goto(path)
        card = page.get_by_role('region', name='Paid rerun')
        expect(card.get_by_text('Reread so far: 1 of 2 captures · paused: limit')).to_be_visible()
        card.get_by_role('button', name='Resume paid rerun').click()
        expect(card.get_by_text('Reread so far: 2 of 2 captures · done')).to_be_visible(timeout=10000)
        assert sorted(len(repo.list_runs(store, run['capture_id'])) for run in runs) == [2, 2]
        assert ledger_costs(home) == [9.9, .25, .25]
        after = page.get_by_role('combobox', name='After')
        expect(after.get_by_role('option', name=re.compile('rerun'))).to_have_count(1)
        after.select_option('rerun:' + entry['id'])
        expect(page.get_by_role('heading', name='Marked books', exact=True)).to_be_visible()
        expect(page.get_by_role('region', name='Version flowcharts')).to_be_visible()
        page.close()

    for run in runs:
        books.update(store, run, '1-1', mark_fields={'should_pull': None, 'note': ''})


def paid_candidate_reads_appear_in_runs_only_after_a_matching_release_and_complete_files(page, store, home):
    run = seed_run(store, '#d9e0dc', count=2, old=True)
    cid = run['capture_id']
    books.update(store, run, '1-1', mark_fields={'should_pull': False})
    branch = 'fixture-' + secrets.token_hex(4)
    partition = 'rerun:' + replay.candidate_key(branch)
    mac = home / 'mac'
    mac.mkdir()
    read_capture = pipeline.read_capture
    first_file = 'fixture-photo-thumbnail-000.jpg'

    def read_with_large_manifest(store, capture, run, client, directory, write_file, write_json):
        for index in range(400):
            write_file(f'fixture-photo-thumbnail-{index:03d}.jpg', str(index).encode())
        return read_capture(store, capture, run, client, directory, write_file, write_json)

    with (patch.object(reader, 'read_photo', read_shelf), patch.object(claude.Claude, 'ask', refuse_provider),
          patch.object(pipeline, 'read_capture', side_effect=read_with_large_manifest) as read):
        client = claude.Claude(str(mac / 'cache'), ledger=str(mac / 'spend.jsonl'))
        assert reread.start(store, partition, mac, 10, 2, branch=branch,
                            quote=reread.status(store, partition, mac, 10, 2)['quote'])
        with patch.object(store.tables, 'write_batch', side_effect=InterruptedError('Fixture stopped after reading')):
            try:
                reread.work(store, partition, mac, 10, 2, client, mac / 'work')
            except InterruptedError:
                pass
            else:
                raise AssertionError('Expected the result publication to stop')
        reread.work(store, partition, mac, 10, 2, client, mac / 'work')
        assert read.call_count == 1
    key, job = next(iter(reread.rows(store, partition).items()))
    assert job['state'] == 'done'
    assert ledger_costs(mac) == [.25, .25]
    assert len(repo.list_runs(store, cid)) == 1
    entry = version.current()
    inputs = version.inputs(store, entry, verify_bytes=True)
    sibling = 'sibling-' + secrets.token_hex(4)
    publish_candidate(store, dict(entry, id=sibling), {}, branch=sibling, inputs=inputs)
    try:
        promote(store, branch)
    except Conflict:
        pass
    else:
        raise AssertionError('Candidate promotion requires a corresponding release replay')
    assert reread.rows(store, partition)[key] == job
    replay.publish(store, entry, {}, inputs=inputs, selected_candidate=branch)
    rid = job['new_run']
    prefix = reread._candidate_prefix(partition, job, rid)
    completion_key = f'{prefix}/completion.json'
    receipt = store.get_json(completion_key)[0]
    saved_job = store.tables.get('compare', partition, key)
    inline_artifacts = {name: value for name, value in receipt['artifacts'].items()
                        if not name.startswith('files/fixture-photo-thumbnail-')}
    inline_job = dict(saved_job, run=json.dumps(dict(receipt, artifacts=inline_artifacts)))
    inline_job.pop('receipt')
    store.tables.put('compare', partition, key, inline_job)
    store.delete(completion_key)
    promote(store, branch)
    assert len(repo.list_runs(store, cid)) == 1
    store.put_json(completion_key, receipt)
    promote(store, branch)
    assert len(repo.list_runs(store, cid)) == 1
    store.tables.put('compare', partition, key, saved_job)
    store.put_json(completion_key, dict(receipt, cap=0))
    promote(store, branch)
    assert len(repo.list_runs(store, cid)) == 1
    store.put_json(completion_key, receipt)
    artifact = f'{prefix}/files/{first_file}'
    payload = store.get_bytes(artifact)
    store.delete(artifact)
    promote(store, branch)
    assert len(repo.list_runs(store, cid)) == 1
    store.put_bytes(artifact, b'changed')
    promote(store, branch)
    assert len(repo.list_runs(store, cid)) == 1
    store.put_bytes(artifact, payload)
    promote(store, branch)
    promote(store, branch)
    assert replay.about(store, replay.candidate_key(sibling))
    promoted = repo.load_run(store, cid, rid)
    assert promoted['read_on_mac'] and promoted['version'] == version.current()['id']
    assert repo.get_run_file(store, cid, rid, first_file) == payload
    assert len(repo.list_runs(store, cid)) == 2
    assert ledger_costs(mac) == [.25, .25]
    assert replay.about(store, partition) is None
    page.goto('/runs?' + urlencode({'run': rid}))
    expect(page.get_by_text('Read on the Mac', exact=False)).to_be_visible()
    for index, name in enumerate(('fixture.jpg', 'second fixture.jpg'), 1):
        page.goto(f'/captures/{cid}/images/{index}?run={rid}')
        expect(page.get_by_role('heading', name=f'Image {index}: {name}')).to_be_visible()
        photo = page.locator('img.photo')
        expect(photo).to_have_js_property('naturalWidth', 240)

    books.update(store, run, '1-1', mark_fields={'should_pull': None, 'note': ''})


def compare_keeps_showing_the_previous_candidate_when_publishing_its_replacement_is_interrupted(page, store):
    run = seed_run(store, '#d4d4e3')
    cid, rid = run['capture_id'], run['id']
    marked = books.update(store, run, '1-1', mark_fields={'should_pull': False})
    book = marked['book']
    branch = 'publication-' + secrets.token_hex(4)
    partition = replay.candidate_key(branch)
    entry = dict(version.current(), id=branch)
    ids = [f'{rid}_1-1'] + [f'20000101T000000Z-0001_1-{i}' for i in range(1, 130)]

    def rows(reason):
        return {key: {'outcome': 'skipped', 'why': reason, 'path': ['rules', 'final', 'skipped']} for key in ids}

    def expect_generation(reason):
        about, saved = replay.read(store, partition)
        assert about and len(saved) == 130
        assert {row['why'] for row in saved.values()} == {reason}
        page.goto('/compare?' + urlencode({'before': 'asran', 'after': partition, 'capture': cid, 'book': book}))
        expect(page.get_by_text(reason, exact=True)).to_be_visible()
        expect(page.get_by_role('region', name='Version flowcharts')).to_be_visible()

    publish_candidate(store, entry, rows('First generation'), branch=branch)
    expect_generation('First generation')
    after = page.get_by_role('combobox', name='After')
    after.focus()
    page.evaluate('window.compareWasAlreadyOpen = true')
    after.select_option('asran')
    expect(page.get_by_role('status')).to_contain_text('Comparison updated')
    expect(after).to_be_focused()
    assert page.evaluate('window.compareWasAlreadyOpen')
    expect(page.get_by_role('heading', name='Glass Meridian')).to_be_visible()
    after.select_option(partition)
    expect(page.get_by_text('First generation', exact=True)).to_be_visible()
    expect(after).to_be_focused()

    writer = store.tables.write_batch

    def interrupt(name, key, values):
        writer(name, key, values[:100])
        raise InterruptedError('Fixture stopped after the first Azure transaction')

    with patch.object(store.tables, 'write_batch', side_effect=interrupt):
        try:
            publish_candidate(store, entry, rows('Interrupted generation'), branch=branch)
        except InterruptedError:
            pass
        else:
            raise AssertionError('Expected the synthetic interruption')
    expect_generation('First generation')
    publish_candidate(store, entry, rows('Second generation'), branch=branch)
    expect_generation('Second generation')
    books.update(store, run, '1-1', mark_fields={'should_pull': None, 'note': ''})

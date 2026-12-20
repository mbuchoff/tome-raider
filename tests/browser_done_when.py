"""Browser checks in Azurite for the plan lines on Unanswered pulls/leads, Awaiting replay, untested paid steps,
a deploy that adds a box, newly reached paid steps and the Flowcharts page. Every Run and mark is made up."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from urllib.parse import urlencode

from playwright.sync_api import expect, sync_playwright

from shelfscan import books, compare, flowchart, sale_files, replay, repo, reread, version
from shelfscan.sale_prices import DATA
from tests import emulator
from tests.browser_fixture import SPINE, add_fixture_versions, seed_run
from tests.browser_journey import check_accessibility
from tests.browser_regressions import running_app, sign_in

BOX = {'step': 'binding', 'type': 'new', 'text': 'Made-up box: read the binding close-up'}


def spine(title, x0, **extra):
    return dict(SPINE, title=title, x0=x0, x1=x0 + 20, pos=1 + x0 // 30, **extra)


def pull(book):
    return {'book': book, 'copies': [], 'assessment': {'decision': 'pull', 'value': 120, 'reason': 'made-up sale'}}


def box_version():
    current = version.current()
    entry = {key: value for key, value in current.items() if key != 'history'}
    entry.update(id='fixture-binding-box', kind='minor', changes=[BOX], fingerprint=version.expected_fingerprint(current))
    return entry


def row(scope, title):
    """The list row, inside a page or a region, that links to the Book with this title."""
    page = getattr(scope, 'page', scope)
    return scope.locator('.row', has=page.get_by_role('link', name=title, exact=True))


def finish_paid_rerun(store, added, capture, title):
    """A stubbed paid rerun that finishes one capture: an ordinary Run on the new version plus its outcomes."""
    group = next(group for group in reread.targets(compare.Scope(store)).values() if group['capture'] == capture['id'])
    reading = spine(title, 30)
    observed = seed_run(store, '#c8d0c0', capture=capture, entry=added, readings=[reading], pulls=[pull(reading)])
    results = repo.load_results(store, capture['id'], observed['id'])
    outcomes = reread._outcomes(store, group, observed, flowchart.spine_scans(capture['photos'], results), {}, 'job_first_box')
    partition = f"rerun:{added['id']}"
    store.tables.write_batch('compare', partition, [('result_first_' + key, fields) for key, fields in outcomes])
    reread._set(store, partition, 'job_first_box', dict(group, state='done', result='first', outcome_count=len(outcomes),
                                                        new_run=observed['id'], finished=observed['finished']))
    about = reread._get(store, partition, 'about') or {}
    reread._set(store, partition, 'about', dict(about, generations=['first'], version=added['id'], reads_done=1,
                                                done=1, total=2, made=repo.now_iso('microseconds')))
    return observed


def box_deploy_journey(page, store, axe, released, added):
    captures = {}
    for title, tone in (('First Boxed', '#c0c8d8'), ('Second Boxed', '#d8c0c8')):
        run = seed_run(store, tone, entry=released, readings=[spine(title, 30)])
        books.update(store, run, '1-1', mark_fields={'should_pull': True})
        captures[title] = run
    late_books = [spine('Late Book', 30), spine('Noted Shelfmate', 60), spine('Unanswered Pull', 90)]
    late = seed_run(store, '#d0d8c0', entry=released, readings=late_books, pulls=[pull(late_books[2])])
    books.update(store, late, '1-1', mark_fields={'should_pull': True})
    books.update(store, late, '1-2', mark_fields={'note': 'Only a note'})

    skipped = dict(outcome='skipped', path=['rules', 'final', 'skipped'])
    replay.publish(store, released, {f"{run['id']}_1-1": dict(skipped, untested=[]) for run in captures.values()})
    replay.publish(store, added, {f"{run['id']}_1-1": dict(skipped, untested=['binding']) for run in captures.values()})
    labels = {entry['id']: entry['label'] for entry in page.request.get('/versions.json').json()['versions']}

    # Awaiting replay on Now, and a box named as untested on the free replay.
    page.goto('/marked')
    expect(row(page, 'First Boxed').get_by_text('Now · skipped', exact=True)).to_be_visible()
    row(page, 'First Boxed').get_by_role('link').click()
    now = page.locator('section:has(> h3:text-is("Now"))')
    expect(now.get_by_text('Saved spine scan · Flowchart ' + labels[added['id']], exact=True)).to_be_visible()
    expect(now.get_by_text('Not tested: ' + BOX['text'], exact=True)).to_be_visible()
    check_accessibility(page, axe)

    # Compare: the replay is on saved spine scans, the paid step is untested and the paid rerun is priced.
    page.goto('/compare?' + urlencode({'before': released['id'], 'after': added['id']}))
    expect(page.get_by_text(re.compile('replay their rules for free on saved spine scans'))).to_be_visible()
    expect(page.get_by_text(f"{labels[added['id']]} · Not tested: {BOX['text']}", exact=True)).to_be_visible()
    expect(page.get_by_text('0 → 0 correct out of 2', exact=True)).to_be_visible()
    marked = page.get_by_role('region', name='Marked books')
    expect(row(marked, 'Late Book').get_by_text('Awaiting replay → Awaiting replay', exact=True)).to_be_visible()
    expect(page.get_by_role('heading', name='Newly reached paid steps')).to_be_visible()
    expect(page.get_by_text('2 books (2 marked)', exact=True)).to_be_visible()
    expect(page.get_by_role('listitem').filter(has_text='First Boxed · binding')).to_have_count(1)
    awaiting = page.locator('details', has=page.locator('summary', has_text=re.compile(r'^Awaiting \(\d+\)$')))
    expect(awaiting.get_by_text('Late Book')).to_have_count(1)
    rerun = page.get_by_role('region', name='Paid rerun')
    expect(rerun.locator('#rerun-estimate')).to_have_text(re.compile(r'^Estimated remaining cost \$\d+\.\d\d · '))
    check_accessibility(page, axe)

    # The four counts, with note-only marks apart, after a reload.
    page.reload()
    scores = page.locator('.row', has=page.get_by_role('link', name='Flowchart ' + labels[released['id']], exact=True))
    expect(scores.locator('small')).to_have_text(re.compile(
        r'^0 agree · 3 disagree · 0 not found ·\s+1 Unanswered pulls/leads · 1 note-only$'))

    # A stubbed paid rerun finishes the first capture: Now switches to it, and Compare lists both sides.
    observed = finish_paid_rerun(store, added, repo.load_capture(store, captures['First Boxed']['capture_id']), 'First Boxed')
    page.goto('/marked')
    expect(row(page, 'First Boxed').get_by_text('Now · pull · $120', exact=True)).to_be_visible()
    expect(row(page, 'Second Boxed').get_by_text('Now · skipped', exact=True)).to_be_visible()
    row(page, 'First Boxed').get_by_role('link').click()
    expect(now.get_by_text('Not tested:')).to_have_count(0)
    row(page, 'Second Boxed').get_by_role('link').click()
    expect(now.get_by_text('Not tested: ' + BOX['text'], exact=True)).to_be_visible()
    page.goto('/compare')
    options = page.get_by_role('combobox', name='After').locator('option')
    expect(options.filter(has_text=re.compile('^' + re.escape(labels[added['id']]) + '$'))).to_have_count(1)
    expect(options.filter(has_text=labels[added['id']] + ' · rerun (1 of 2)')).to_have_count(1)
    page.goto('/compare?' + urlencode({'before': 'asran', 'after': added['id']}))
    scores = page.locator('.row', has=page.get_by_role('link', name='Flowchart ' + labels[added['id']], exact=True))
    expect(scores.locator('small')).to_have_text(re.compile(r'^1 agree · 0 disagree · 0 not found ·\s+0 Unanswered'))

    # The book marked on a Run without a replay row still awaits replay on Now, never skipped.
    page.goto('/marked')
    expect(row(page, 'Late Book').get_by_text('Now · Awaiting replay', exact=True)).to_be_visible()
    expect(row(page, 'Late Book').get_by_text('Now · skipped', exact=True)).to_have_count(0)
    row(page, 'Late Book').get_by_role('link').click()
    expect(now.locator('> p')).to_have_text(re.compile('^Awaiting replay'))
    return observed


def flowcharts_journey(page, store, axe):
    first, minor = version.entries()[:2]
    sources = ('Open Library', 'Internet Archive', 'another copy on this photo')
    twice = seed_run(store, '#c0d8d0', entry=first, readings=[spine('Twice Read', 30)])
    capture = repo.load_capture(store, twice['capture_id'])
    newer = seed_run(store, '#c0d8d0', entry=first, readings=[spine('Twice Read', 30)], capture=capture)
    books.update(store, twice, '1-1', mark_fields={'should_pull': True})
    readings = [spine(title, x0, lookup={'author': 'Ada Fox', 'source': source})
                for title, x0, source in zip(('Read Once', 'Only Starred', 'Third Source'), (30, 60, 90), sources)]
    other = seed_run(store, '#d0c0d8', entry=minor, readings=readings)
    books.update(store, other, '1-1', mark_fields={'should_pull': False})
    labels = {entry['id']: entry['label'] for entry in page.request.get('/versions.json').json()['versions']}
    assert labels[minor['id']].split('.')[0] == labels[first['id']]

    page.goto('/flowcharts?' + urlencode({'version': first['id']}))
    panel = page.locator('section.panel', has=page.get_by_role('heading', name='Flowchart ' + labels[first['id']], exact=True))
    expect(panel.get_by_role('link', name='Runs (2)', exact=True)).to_be_visible()
    expect(panel.get_by_role('link', name='Marked books (1)', exact=True)).to_be_visible()
    expect(page.get_by_role('region', name='Flowchart', exact=True)).to_be_visible()
    check_accessibility(page, axe)
    panel.get_by_role('link', name='Marked books (1)', exact=True).click()
    expect(page).to_have_url(re.compile(r'/marked\?version=' + re.escape(first['id']) + '$'))
    listed = page.get_by_role('region', name='Matching books').locator('.row')
    expect(listed).to_have_count(1)
    listed.get_by_role('link', name='Twice Read', exact=True).click()
    expect(page.get_by_role('link', name='Open spine scan')).to_have_attribute(
        'href', re.compile(re.escape(urlencode({'run': newer['id'], 'spine_scan': '1-1'}))))
    expect(page.get_by_role('heading', name='As it ran · Flowchart ' + labels[first['id']], exact=True)).to_be_visible()
    page.get_by_role('button', name='Star book').click()
    expect(page.get_by_role('button', name='Unstar book')).to_have_attribute('aria-pressed', 'true')

    page.goto('/flowcharts?' + urlencode({'version': minor['id']}))
    expect(page.get_by_role('link', name='Marked books (1)', exact=True)).to_be_visible()
    page.goto('/flowcharts?' + urlencode({'version': first['id']}))
    expect(page.get_by_role('link', name='Marked books (1)', exact=True)).to_be_visible()

    # The whole-number filter and All each list a Book once, whatever number of its runs read it.
    listed = page.get_by_role('region', name='Matching books')
    for choice in (labels[first['id']], ''):
        page.goto('/marked')
        page.get_by_role('combobox', name='Flowchart').select_option(value=choice)
        page.get_by_role('button', name='Apply filters').click()
        expect(page).to_have_url(re.compile(r'version=' + re.escape(choice) + '&'))
        for title in ('Read Once', 'Twice Read'):
            expect(listed.get_by_role('link', name=title, exact=True)).to_have_count(1)
        expect(listed.get_by_role('link', name='Only Starred', exact=True)).to_have_count(0)

    for number, source in enumerate(sources, 1):
        page.goto('/runs?' + urlencode({'run': other['id'], 'spine_scan': f'1-{number}'}))
        expect(page.get_by_text(f'Author lookup · Ada Fox · {source}', exact=True)).to_be_visible()
    page.get_by_role('link', name='Flowchart ' + labels[minor['id']], exact=True).first.click()
    expect(page).to_have_url(re.compile(r'/flowcharts\?version=' + re.escape(minor['id']) + '$'))


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--axe', type=Path, required=True)
    options = args.parse_args()
    try:
        store = emulator.store()
    except ValueError as exc:
        args.error(str(exc))
    added = box_version()
    os.environ['SHELFSCAN_FIXTURE_VERSIONS'] = json.dumps([added])
    add_fixture_versions()
    released = version.entries()[-2]

    Path('var').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir='var') as directory:
        home = Path(directory).resolve()
        passcode = secrets.token_hex(8)
        os.environ.update(SHELFSCAN_HOME=str(home), SHELFSCAN_PASSCODE=passcode,
                          SHELFSCAN_SECRET=secrets.token_hex(16), SHELFSCAN_INSECURE_COOKIE='1',
                          ANTHROPIC_API_KEY='browser-fixture')
        os.environ.pop('ANTHROPIC_ADMIN_KEY', None)
        if not store.container.exists():
            store.container.create_container()
        store.tables.create()
        store.put_bytes('sales-data/browser-fixture.csv', b'Title,Sold Price\nCloud Orchard by Ada Fox,90\n')
        store.put_json('sales-data/browser-catalogue.json', {'works': []})
        sale_files.write(store, version.sales_data_id(added), [('browser-fixture.csv', 'sales'), ('browser-catalogue.json', 'catalogue')],
                      home / 'cache', data_dir=DATA)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            with running_app(home, 'done-when') as root:
                page = sign_in(browser, root, passcode)
                page.set_viewport_size({'width': 1280, 'height': 800})
                flowcharts_journey(page, store, options.axe)
                box_deploy_journey(page, store, options.axe, released, added)
            browser.close()
    print('Browser checks passed: Awaiting replay, untested paid steps, a box-adding deploy, newly reached paid steps, '
          'Unanswered pulls/leads and the Flowcharts page')


if __name__ == '__main__':
    main()

"""Browser checks for Runs, feedback, replay publication and paid rereads in Azurite."""
import argparse
import os
import re
from pathlib import Path
import secrets
import tempfile
from urllib.parse import parse_qs, urlencode, urlparse

from playwright.sync_api import expect, sync_playwright

from shelfscan import books, refsets, repo, version
from shelfscan.refdata import DATA
from tests import emulator
from tests.browser_fixture import seed_run
from tests.browser_regressions import candidate_promotion, paid_panel, replay_publication, running_app, sign_in


def check_accessibility(page, axe):
    page.add_script_tag(path=axe)
    violations = page.evaluate('async () => (await axe.run({runOnly: ["wcag2a", "wcag2aa"]})).violations.map(v => v.id)')
    assert not violations, violations
    assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')


def tab_to(page, link):
    expect(link).to_be_visible()
    for _ in range(40):
        if link.evaluate('node => document.activeElement === node'):
            return
        page.keyboard.press('Tab')
    raise AssertionError('The spine link was not reachable by Tab')


def feedback_journey(page, store, axe):
    run = seed_run(store, '#cbd3bc', rotated=True)
    rid, cid = run['id'], run['capture_id']
    page.goto('/runs?' + urlencode({'run': rid}))
    spine = page.locator('.list').get_by_role('link', name='Glass Meridian', exact=True)
    tab_to(page, spine)
    page.keyboard.press('Enter')
    expect(page).to_have_url(re.compile(rf'/runs\?run={rid}&spine_scan=1-1$'))

    photo = page.get_by_role('img', name='Shelf photo')
    expect(photo).to_have_js_property('naturalWidth', 160)
    expect(photo).to_have_js_property('naturalHeight', 240)
    box = page.locator('.spine.selected').bounding_box()
    thumbnail = photo.bounding_box()
    assert box and thumbnail
    assert abs((box['x'] - thumbnail['x']) / thumbnail['width'] - 51 / 160) < .01
    assert abs((box['y'] - thumbnail['y']) / thumbnail['height'] - 15 / 240) < .01
    expect(page.get_by_role('img', name='Selected spine crop')).to_be_visible()

    button = page.get_by_role('button', name='Should pull', exact=True)
    button.click()
    expect(button).to_have_attribute('aria-pressed', 'true')
    expect(button).to_be_focused()
    check_accessibility(page, axe)

    background = repo.start_run(store, cid, 2)
    repo.save_run(store, dict(background, status='running'))
    try:
        page.get_by_role('link', name='Open image page').click()
        expect(page.get_by_role('heading', name='Image 1: fixture.jpg')).to_be_visible()
        page.locator('#busy-run').wait_for(state='attached')
        page.get_by_text('Glass Meridian · skipped · Marked', exact=True).click()
        note = page.get_by_role('textbox', name='Note')
        note.fill('Check the first printing')
        note.blur()
        # The draft must survive an actual four-second refresh interval after losing focus.
        page.wait_for_timeout(4500)
        expect(note).to_have_value('Check the first printing')
        page.get_by_role('button', name='Save note').click()
        expect(page.get_by_role('status')).to_have_text('Saved')
    finally:
        store.tables.delete('runs', 'run', background['id'])

    page.goto('/marked?' + urlencode({'version': run['version']}))
    link = page.locator(f'a[href*="capture={cid}"]').get_by_text('Glass Meridian')
    tab_to(page, link)
    page.keyboard.press('Enter')
    expect(page.get_by_role('textbox', name='Note')).to_have_value('Check the first printing')
    expect(page.get_by_text('Awaiting replay', exact=True)).to_have_count(0)
    check_accessibility(page, axe)
    page.get_by_role('textbox', name='Note').fill('')
    page.get_by_role('button', name='Save note').click()
    expect(page.get_by_role('status')).to_have_text('Saved')
    page.get_by_role('button', name='Clear', exact=True).click()
    expect(page).to_have_url(re.compile(r'/marked\?version=[^&]+$'))
    expect(page.locator(f'.row[data-capture="{cid}"]')).to_be_hidden()
    page.get_by_role('button', name='Should not pull', exact=True).click()
    expect(page).to_have_url(re.compile(rf'/marked\?.*capture={cid}.*&book=[^&]+$'))
    expect(page.locator(f'.row[data-capture="{cid}"]')).to_be_visible()
    selection = parse_qs(urlparse(page.url).query)
    saved_book = selection['book'][0]
    page.reload()
    expect(page.get_by_role('button', name='Should not pull', exact=True)).to_have_attribute('aria-pressed', 'true')
    expect(page.locator(f'.row[data-book="{saved_book}"][data-capture="{cid}"]')).to_be_visible()
    books.update(store, run, '1-1', mark_fields={'should_pull': None, 'note': ''})


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--axe', type=Path, required=True)
    options = args.parse_args()
    try:
        store = emulator.store()
    except ValueError as exc:
        args.error(str(exc))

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
        store.put_bytes('reference/browser-fixture.csv', b'Title,Sold Price\nCloud Orchard by Ada Fox,90\n')
        store.put_json('reference/browser-catalogue.json', {'works': []})
        refsets.write(store, version.current()['reference'],
                      [('browser-fixture.csv', 'sales'), ('browser-catalogue.json', 'catalogue')],
                      home / 'cache', data_dir=DATA)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            paid_panel(browser, store, home, passcode)
            with running_app(home, 'review') as root:
                page = sign_in(browser, root, passcode)
                candidate_promotion(page, store, home)
                replay_publication(page, store)
                feedback_journey(page, store, options.axe)
            browser.close()
    print('Browser checks passed: paid resume, candidate promotion, interrupted replay and feedback')


if __name__ == '__main__':
    main()

"""Browser test of Run, Flowchart and feedback transitions against Azurite."""
import argparse
from io import BytesIO
import os
from pathlib import Path
import secrets
import tempfile
import threading

from PIL import Image
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from shelfscan import flowchart, refsets, repo, version
from shelfscan.refdata import DATA
from shelfscan.store import open_store


def run_fixture(store):
    jpg = BytesIO()
    Image.new('RGB', (240, 160), '#cbd3bc').save(jpg, 'JPEG')
    capture = repo.create_capture(store, [('fixture.jpg', jpg.getvalue())], {'category': 'rare'})
    cid = capture['id']
    run = repo.start_run(store, cid, 2)
    spine = {'title': 'Glass Meridian', 'author': 'Ivy Hill', 'shelf': 1, 'x0': 51, 'y0': 15, 'x1': 75, 'y1': 140}
    result = {'photos': [{'file': 'upload1.jpg', 'readings': [spine], 'books': 1, 'unreadable': 0,
                          'shelves': [], 'pulls': [], 'leads': [], 'not_pulled': [], 'skipped': {'no signal': 1},
                          'annotated': 'photo1.jpg'}]}
    store.put_json(repo.results_key(cid, run['id']), result)
    store.put_json(repo.paths_key(cid, run['id']), flowchart.freeze(
        capture['photos'], result, version.current()['flowchart']))
    repo.put_run_file(store, cid, run['id'], 'photo1.jpg', jpg.getvalue())
    run.update(status='done', finished=repo.now_iso('microseconds'), **repo.run_counts(result))
    repo.save_run(store, run)
    return run['id'], cid


def journey(root, run, capture, passcode, axe):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(base_url=root, viewport={'width': 640, 'height': 800})
        page.goto('/login')
        page.locator('input[name="passcode"]').fill(passcode)
        page.get_by_role('button', name='Sign in').click()
        page.goto(f'/runs?run={run}')
        spine = page.get_by_role('link', name='Glass Meridian', exact=True).last
        spine.focus()
        page.keyboard.press('Enter')
        expect(page).to_have_url(f'{root}/runs?run={run}&spine_scan=1-1')
        button = page.get_by_role('button', name='Should pull', exact=True)
        button.click()
        expect(button).to_have_attribute('aria-pressed', 'true')
        expect(button).to_be_focused()
        page.add_script_tag(path=axe)
        violations = page.evaluate('async () => (await axe.run({runOnly: ["wcag2a", "wcag2aa"]})).violations.map(v => v.id)')
        assert not violations, violations
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.get_by_role('link', name='Open image page').click()
        expect(page.get_by_role('heading', name='Image 1: fixture.jpg')).to_be_visible()
        page.get_by_text('Glass Meridian · skipped · Marked', exact=True).click()
        note = page.get_by_role('textbox', name='Note')
        note.fill('Check the first printing')
        page.get_by_role('button', name='Save note').click()
        expect(page.get_by_role('status')).to_have_text('Saved')
        page.goto('/marked')
        page.locator(f'a[href*="capture={capture}"]').get_by_text('Glass Meridian').click()
        expect(page.get_by_role('textbox', name='Note')).to_have_value('Check the first printing')
        expect(page.get_by_text('Awaiting replay', exact=True)).to_have_count(0)
        browser.close()


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--axe', type=Path, required=True)
    options = args.parse_args()
    if os.environ.get('SHELFSCAN_TEST_AZURITE') != '1' or '127.0.0.1' not in os.environ.get('AZURE_STORAGE_CONNECTION_STRING', ''):
        args.error('The browser check requires an isolated loopback Azurite account')
    Path('var').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir='var') as directory:
        passcode = secrets.token_hex(8)
        os.environ.update(SHELFSCAN_HOME=str(Path(directory).resolve()), SHELFSCAN_PASSCODE=passcode, SHELFSCAN_INSECURE_COOKIE='1')
        os.environ.pop('ANTHROPIC_API_KEY', None)
        os.environ.pop('ANTHROPIC_ADMIN_KEY', None)
        store = open_store()
        store.put_bytes('reference/browser-fixture.csv', b'Title,Sold Price\nGlass Meridian by Ivy Hill,90\n')
        store.put_json('reference/browser-catalogue.json', {'works': []})
        refsets.write(store, version.current()['reference'],
                     [('browser-fixture.csv', 'sales'), ('browser-catalogue.json', 'catalogue')],
                     Path(directory) / 'cache', data_dir=DATA)
        rid, cid = run_fixture(store)
        from app import app
        server = make_server('127.0.0.1', 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            journey(f'http://127.0.0.1:{server.server_port}', rid, cid, passcode, options.axe)
        finally:
            server.shutdown()
            thread.join()


if __name__ == '__main__':
    main()

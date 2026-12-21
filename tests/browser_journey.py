"""Browser checks for Runs, feedback, replay publication and paid rereads in Azurite."""
import argparse
import os
import re
from pathlib import Path
import secrets
import tempfile
from urllib.parse import parse_qs, urlencode, urlparse

from playwright.sync_api import expect, sync_playwright

from shelfscan import books, flowchart, sale_files, replay, repo, version
from shelfscan.sale_prices import DATA
from tests import emulator
from tests.browser_fixture import seed_run
from tests.browser_regressions import (
    compare_keeps_showing_the_previous_candidate_when_publishing_its_replacement_is_interrupted,
    paid_candidate_reads_appear_in_runs_only_after_a_matching_release_and_complete_files,
    paid_panel, running_app, sign_in,
)
from tests.candidate_fixture import publish_candidate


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


def main_navigation_highlights_the_open_section_and_leaves_all_tabs_unhighlighted_on_image_and_collections(page, store, axe):
    tabs = [('Scan', '/'), ('Runs', '/runs'), ('Flowcharts', '/flowcharts'),
            ('Marked books', '/marked'), ('Compare', '/compare'), ('Conversations', '/conversations')]
    page.goto('/')
    origin = urlparse(page.url)
    header = page.get_by_role('banner')
    main_tabs = header.get_by_role('navigation', name='Main')
    links = main_tabs.get_by_role('link')
    for name, path in tabs:
        if path != '/':
            main_tabs.get_by_role('link', name=name, exact=True).click()
        expect(page).to_have_url(f'{origin.scheme}://{origin.netloc}{path}')
        expect(header.get_by_role('link', name='Tome Raider')).to_have_attribute('href', '/')
        expect(links).to_have_text([label for label, _ in tabs])
        assert links.evaluate_all("links => links.map(link => link.getAttribute('href'))") == [href for _, href in tabs]
        expect(main_tabs.locator('[aria-current="page"]')).to_have_text(name)

    run = seed_run(store, '#bcd3cb', count=2)
    capture = '/captures/' + run['capture_id']
    page.goto(capture)
    expect(main_tabs.locator('[aria-current="page"]')).to_have_text('Scan')
    check_accessibility(page, axe)
    for path in (capture + '/images/1', '/collections'):
        page.goto(path)
        expect(main_tabs.get_by_role('link')).to_have_text([label for label, _ in tabs])
        expect(main_tabs.locator('[aria-current]')).to_have_count(0)
    page.goto('/login')
    expect(main_tabs).to_have_count(0)


def compare_shows_flowcharts_for_the_selected_versions_and_candidates(page, store, axe, before, after):
    earlier = version.entry('author-and-edition-lookup')
    distinct = version.entry('binding-closeup')
    seed_run(store, '#ddd3b8', entry=earlier)
    candidate = dict(after, id='fixture-drawing', flowchart=earlier['flowchart'], changes=earlier['changes'])
    publish_candidate(store, candidate, {}, branch='fixture-drawing')
    run = seed_run(store, '#bed9c2')
    books.update(store, run, '1-1', mark_fields={'should_pull': False})
    for entry, outcome in ((before, 'skipped'), (after, 'lead')):
        about = replay.about(store, entry['id'])
        replay.publish(store, entry, {f"{run['id']}_1-1": dict(outcome=outcome)},
                       inputs=about.get('inputs'))
    query = urlencode({'before': before['id'], 'after': after['id']})
    page.goto('/compare?' + query)
    overview = page.get_by_role('region', name='Version flowcharts')
    charts = overview.get_by_role('region', name='Flowchart', exact=True)
    before_menu = page.get_by_role('combobox', name='Before')
    after_menu = page.get_by_role('combobox', name='After')
    expect(page.get_by_role('combobox')).to_have_count(2)
    catalogue = page.request.get('/versions.json').json()['versions']
    labels = {entry['id']: entry['label'] for entry in catalogue}
    expected = ['asran', *[entry['id'] for entry in reversed(catalogue)]]
    for menu in (before_menu, after_menu):
        actual = menu.locator('option').evaluate_all('options => options.map(option => option.value)')
        assert actual[:len(expected)] == expected, (actual, expected)
    unavailable = page.get_by_text(labels[earlier['id']] +
                                   " can't be scored: only the latest version, the one before it and candidates are replayed.",
                                   exact=True)
    before_is_scorable = before['id'] in {entry['id'] for entry in version.entries()[-2:]}
    if before_is_scorable:
        expect(page.get_by_text('1 → 0 correct out of 1', exact=True)).to_be_visible()
    else:
        expect(page.get_by_text(labels[before['id']] + " can't be scored", exact=False)).to_be_visible()
    expect(unavailable).to_have_count(0)
    expect(page.get_by_role('heading', name='Scores by flowchart')).to_be_visible()
    expect(charts).to_have_count(1)

    before_menu.select_option(distinct['id'])
    after_menu.select_option(before['id'])
    expect(charts).to_have_count(2)
    rules = charts.locator('[data-step="rules"] .box')
    expect(rules).to_have_count(2)
    expect(rules.first).to_have_attribute('aria-expanded', 'false')
    expect(rules.last).to_have_attribute('aria-expanded', 'false')
    expect(rules.first).to_contain_text('Contains changes')
    expect(rules.last).to_contain_text('Contains changes')
    expect(charts.locator('[data-step="g_match"]')).to_have_count(0)

    fork = charts.last.locator('.chart-arrow[data-from="second?"]')
    yes = fork.filter(has_text='Yes')
    no = fork.filter(has_text='No')
    expect(yes).to_have_attribute('data-to', 'second')
    expect(no).to_have_attribute('data-to', 'dedupe')
    assert yes.locator('path').get_attribute('d') != no.locator('path').get_attribute('d')
    expect(charts.last.locator('.chart-arrow[data-from="second"][data-to="dedupe"] path')).to_be_attached()
    expect(charts.last.locator('.chart-arrow.return[data-from="binding_rerun?"][data-to="rules"] path')).to_be_attached()
    zoom = overview.get_by_role('group', name='Flowchart zoom').last
    level = zoom.locator('.chart-zoom-level')
    initial = int(level.inner_text().rstrip('%'))
    zoom.get_by_role('button', name='Zoom in').click()
    assert int(level.inner_text().rstrip('%')) > initial
    zoom.get_by_role('button', name='Fit to width').click()
    assert int(level.inner_text().rstrip('%')) <= initial

    change = before['changes'][0]
    overview.get_by_role('button', name=change['text'], exact=True).click()
    expect(rules.first).to_have_attribute('aria-expanded', 'true')
    expect(rules.last).to_have_attribute('aria-expanded', 'true')
    expect(charts.first.locator('[data-step="g_main_match?"] .box')).to_contain_text('Did the main search return any raw title matches?')
    expect(charts.last.locator('[data-step="g_match"] .box')).to_contain_text('Search all ordinary title files, including Specialty Genres')
    changed = charts.locator(f'[data-step="{change["step"]}"].changed.selected')
    expect(changed).to_have_count(2)
    expect(changed.first.locator('.box')).to_be_focused()
    rules.first.click()
    expect(rules.first).to_have_attribute('aria-expanded', 'false')
    expect(charts.first.locator('[data-step="g_match"]')).to_have_count(0)

    before_menu.select_option(before['id'])
    if before_is_scorable:
        expect(page.get_by_text('1 → 1 correct out of 1', exact=True)).to_be_visible()
    expect(page.get_by_role('region', name='Paid rerun')).to_have_count(0)
    after_menu.select_option(after['id'])
    if before_is_scorable:
        expect(page.get_by_text('1 → 0 correct out of 1', exact=True)).to_be_visible()

    before_menu.select_option(earlier['id'])
    expect(charts).to_have_count(2)
    expect(unavailable).to_have_count(1)
    expect(page.get_by_role('heading', name='Marked books', exact=True)).to_have_count(0)
    old_query = urlencode({'before': earlier['id'], 'after': after['id']})
    response = page.request.get('/compare.json?' + old_query)
    assert response.ok
    assert not {'score', 'marked', 'moved', 'reach', 'apart'} & response.json().keys()
    expect(charts.nth(0).locator('[data-step="binding"]')).to_have_count(0)
    expect(charts.nth(1).locator('[data-step="binding"].changed')).to_be_visible()
    expect(charts.nth(1).locator('[data-step="rules"].changed .box')).to_contain_text('Contains changes')
    assert charts.nth(1).bounding_box()['y'] > charts.nth(0).bounding_box()['y']
    check_accessibility(page, axe)
    page.set_viewport_size({'width': 1280, 'height': 800})
    assert abs(charts.nth(1).bounding_box()['y'] - charts.nth(0).bounding_box()['y']) < 1
    assert charts.nth(1).bounding_box()['x'] > charts.nth(0).bounding_box()['x']
    check_accessibility(page, axe)
    page.set_viewport_size({'width': 640, 'height': 800})

    after_menu.select_option(before['id'])
    expect(overview.get_by_role('heading', name='After · ' + labels[before['id']], exact=True)).to_be_visible()
    expect(unavailable).to_have_count(1)
    expect(charts).to_have_count(2)
    after_menu.select_option(after['id'])
    expect(unavailable).to_have_count(1)

    if after['id'] not in {entry['id'] for entry in version.entries()[-2:]}:
        score_side = dict(after, id='fixture-score', flowchart=flowchart.presentation(after)['flowchart'])
        publish_candidate(store, score_side, {f"{run['id']}_1-1": {'outcome': 'lead'}}, branch='fixture-score')
        response = page.request.get('/compare.json?' + urlencode({'before': 'asran', 'after': 'candidate:fixture-score'}))
        assert response.ok and 'score' in response.json()
        page.reload()
        after_menu.select_option('candidate:fixture-score')
    before_menu.focus()
    before_menu.select_option('asran')
    expect(overview.get_by_text(re.compile('As it ran.*mixes versions'))).to_be_visible()
    expect(charts).to_have_count(1)
    expect(page.get_by_role('heading', name='Marked books', exact=True)).to_be_visible()
    expect(before_menu).to_be_focused()

    before_menu.select_option('candidate:fixture-drawing')
    expect(charts).to_have_count(2)
    expect(charts.nth(0).locator('[data-step="binding"]')).to_have_count(0)
    expect(page.get_by_role('heading', name='Marked books', exact=True)).to_be_visible()
    expect(unavailable).to_have_count(0)


def feedback_journey(page, store, axe):
    run = seed_run(store, '#cbd3bc', rotated=True)
    rid, cid = run['id'], run['capture_id']
    page.goto('/runs?' + urlencode({'run': rid}))
    spine = page.locator('.list').get_by_role('link', name='Glass Meridian', exact=True)
    tab_to(page, spine)
    page.keyboard.press('Enter')
    expect(page).to_have_url(re.compile(rf'/runs\?run={rid}&spine_scan=1-1$'))

    page.get_by_text('Path taken', exact=True).click()
    path = page.locator('.chart-path')
    expect(path.get_by_text('Find the shelves', exact=True)).to_be_visible()
    expect(path.get_by_text('Assess the copy · Unknown', exact=True)).to_be_visible()
    expect(path.get_by_text('Record the last rules outcome · skipped', exact=True)).to_be_visible()
    chart = page.get_by_role('region', name='Flowchart', exact=True)
    expect(chart.locator('[data-step="rules"] .box')).to_have_attribute('aria-expanded', 'true')
    expect(chart.locator('.chart-arrow.active[data-from="final"][data-to="skipped"] path')).to_be_attached()
    uncertain = chart.locator('.chart-arrow.unknown path').first
    expect(uncertain).to_have_css('stroke-dasharray', '5px, 4px')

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
        store.put_bytes('sales-data/browser-fixture.csv', b'Title,Sold Price\nCloud Orchard by Ada Fox,90\n')
        store.put_json('sales-data/browser-catalogue.json', {'works': []})
        sale_files.write(store, version.sales_data_id(version.current()),
                      [('browser-fixture.csv', 'sales'), ('browser-catalogue.json', 'catalogue')],
                      home / 'cache', data_dir=DATA)
        earlier = version.entry('binding-closeup')
        before = version.entry('specialty-genres-always')
        after = version.entry('sales-data-storage')
        seed_run(store, '#bdcbd3', entry=earlier)
        for label, key in (('v4', 'author-and-edition-lookup'), ('v5', earlier['id']),
                           ('v6', before['id']), ('v6.1', after['id'])):
            store.tables.put('compare', 'labels', label, {'version': key})
        for entry in (before, after):
            replay.publish(store, entry, {})

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            paid_panel(browser, store, home, passcode)
            with running_app(home, 'review') as root:
                page = sign_in(browser, root, passcode)
                paid_candidate_reads_appear_in_runs_only_after_a_matching_release_and_complete_files(page, store, home)
                compare_keeps_showing_the_previous_candidate_when_publishing_its_replacement_is_interrupted(page, store)
                feedback_journey(page, store, options.axe)
                main_navigation_highlights_the_open_section_and_leaves_all_tabs_unhighlighted_on_image_and_collections(
                    page, store, options.axe)
                compare_shows_flowcharts_for_the_selected_versions_and_candidates(page, store, options.axe, before, after)
            browser.close()
    print('Browser checks passed: paid resume, candidate promotion, interrupted replay, feedback, main tabs and Compare flowcharts')


if __name__ == '__main__':
    main()

"""A disposable checkout for running the real candidate and release commands."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from shelfscan import flowchart, replay, sale_files, version


def git(checkout, *args):
    return subprocess.check_output(['git', *args], cwd=checkout, text=True, stderr=subprocess.PIPE).strip()


def tool(checkout, name, *args, **settings):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', **settings)
    return subprocess.run([sys.executable, '-m', f'tools.{name}', *map(str, args)], cwd=checkout,
                          env=env, text=True, capture_output=True, timeout=30)


def new_checkout(checkout):
    checkout.mkdir()
    source = Path(version.HERE)
    paths = git(source, 'ls-files', '-z', '--', 'data', 'pages', 'shelfscan', 'templates', 'tools',
                'app.py', 'tests/browser_fixture.py')
    for name in filter(None, paths.split('\0')):
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, path)
    (checkout / 'tests' / '__init__.py').touch()
    git(checkout, 'init', '-qb', 'main')
    git(checkout, 'config', 'user.name', 'Fixture')
    git(checkout, 'config', 'user.email', 'fixture@example.invalid')
    git(checkout, 'config', 'core.hooksPath', str(checkout / '.git' / 'hooks'))
    git(checkout, 'add', '.')
    git(checkout, 'commit', '-qm', 'Released fixtures')
    git(checkout, 'remote', 'add', 'origin', str(checkout))
    git(checkout, 'fetch', '-q', 'origin', 'main')


def pin_drawing(checkout, entry, release):
    revisions = checkout / 'data' / 'flowchart-revisions.json'
    pinned = json.loads(revisions.read_text())
    pinned[entry['id']] = {'flowchart': flowchart.presentation(release)['flowchart']}
    revisions.write_text(json.dumps(pinned))


def sales_data(store, key, price, home):
    sales, catalogue = f'{key}-sales.csv', f'{key}-catalogue.json'
    store.put_bytes(f'sales-data/{sales}', f'Title,Author,Binding,Sold Price\nGlass Meridian,Ivy Hill,Hardcover,{price}\n'.encode())
    store.put_json(f'sales-data/{catalogue}', {'works': []})
    sale_files.write(store, key, [(sales, 'sales'), (catalogue, 'catalogue')], home / 'cache',
                     data_dir=Path(version.HERE, 'data'))


def publish_candidate(store, entry, rows, *, branch, **options):
    history = tuple(release['id'] for release in version.entries())
    return replay.publish(store, entry, rows, branch=branch, candidate_history=history, **options)

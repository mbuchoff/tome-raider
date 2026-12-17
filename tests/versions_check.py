"""Check that rule changes are versioned and published drawings stay frozen."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from shelfscan import flowchart, version

ROOT = Path(version.HERE)
LOGIC_FILES = sorted([
    'data/rules.json', 'data/given-names.txt', 'data/frequent-authors.tsv', 'data/watchlist.txt',
    'shelfscan/anthologies.py', 'shelfscan/catalogs.py', 'shelfscan/claude.py', 'shelfscan/edition_check.py',
    'shelfscan/images.py', 'shelfscan/notes.py', 'shelfscan/pipeline.py', 'shelfscan/reader.py',
    'shelfscan/refdata.py', 'shelfscan/rules.py', 'shelfscan/scan_note.py', 'shelfscan/xlsx_read.py',
])


def fingerprint():
    digest = hashlib.sha256()
    for name in LOGIC_FILES:
        digest.update(name.encode() + b'\0' + (ROOT / name).read_bytes() + b'\0')
    return 'sha256:' + digest.hexdigest()


def git_file(ref, path):
    return subprocess.run(['git', '-C', ROOT, 'show', f'{ref}:{path}'], capture_output=True).stdout


def errors(main=None):
    entries = version.entries()
    files = {f.stem: f for f in flowchart.DATA.glob('*.json')}
    if len({entry['id'] for entry in entries}) != len(entries):
        yield 'Version ids must be unique'
    expected = fingerprint()
    if entries[-1]['fingerprint'] != expected:
        yield f'Logic files changed. Add a version entry with fingerprint {expected}'
    for entry in entries:
        if entry['flowchart'] not in files:
            yield f"{entry['id']} names an unavailable flowchart {entry['flowchart']}"
    for key, file in files.items():
        chart = flowchart.read(key)
        ids = {node['id'] for node in chart['nodes']}
        if len(ids) != len(chart['nodes']) or chart['start'] not in ids or chart['id'] != key:
            yield f'Invalid node ids or start in {file.name}'
        for node in chart['nodes']:
            target = node['next']
            destinations = target.values() if isinstance(target, dict) else [target]
            if any(edge not in ids and edge not in flowchart.OUTCOMES for edge in destinations):
                yield f"Unknown destination at {key}/{node['id']}"
    if not main:
        return
    subprocess.run(['git', '-C', ROOT, 'rev-parse', '--verify', main], check=True, capture_output=True)
    previous = git_file(main, 'data/versions.json')
    if not previous:
        return
    previous = json.loads(previous)
    if entries[:len(previous)] != previous:
        yield 'Published versions are immutable. Append new versions to the list.'
    for name in subprocess.check_output(['git', '-C', ROOT, 'ls-tree', '-r', '--name-only', main,
                                         '--', 'data/flowcharts/'], text=True).splitlines():
        candidate = ROOT / name
        if not candidate.is_file() or candidate.read_bytes() != git_file(main, name):
            yield f'Published flowchart changed or was removed: {name}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--main', help='Previously published git ref')
    args = parser.parse_args()
    violations = list(errors(args.main))
    for violation in violations:
        print(violation, file=sys.stderr)
    sys.exit(bool(violations))

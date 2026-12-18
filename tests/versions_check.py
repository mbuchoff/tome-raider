"""Check that rule changes are versioned and published drawings stay frozen."""
import argparse
import ast
import json
from pathlib import Path
import subprocess
import sys

from shelfscan import flowchart, version

ROOT = Path(version.HERE)
LOGIC_FILES = version.LOGIC_FILES
fingerprint = version.fingerprint
SEMANTIC_PYTHON = (3, 12)


def git_file(ref, path):
    return subprocess.run(['git', '-C', ROOT, 'show', f'{ref}:{path}'], capture_output=True).stdout


def _same_logic(main):
    for name in LOGIC_FILES:
        previous = git_file(main, name)
        current = (ROOT / name).read_bytes()
        if previous == current:
            continue
        try:
            if name.endswith('.py') and ast.dump(ast.parse(previous)) == ast.dump(ast.parse(current)):
                continue
            if name.endswith('.json') and json.loads(previous) == json.loads(current):
                continue
        except (SyntaxError, ValueError):
            pass
        return False
    return True


def _without_fingerprint(entry):
    return {key: value for key, value in entry.items() if key != 'fingerprint'}


def errors(main=None):
    if sys.version_info[:2] != SEMANTIC_PYTHON:
        yield (f'The version guard requires Python {SEMANTIC_PYTHON[0]}.{SEMANTIC_PYTHON[1]} '
               f'for the published replay digests. This interpreter is {sys.version_info.major}.{sys.version_info.minor}.')
        return
    entries = version.entries()
    current = entries[-1]
    revisions = flowchart.revisions()
    files = {f.stem: f for f in flowchart.DATA.glob('*.json')}
    if len({entry['id'] for entry in entries}) != len(entries):
        yield 'Version ids must be unique'
    if any(not version.valid_id(entry['id']) for entry in entries):
        yield 'Version ids must be supported and must not use reserved names'
    expected = fingerprint()
    if version.expected_fingerprint(current) != expected:
        override = revisions.get(current['id'], {}).get('fingerprint')
        path = 'data/flowchart-revisions.json' if override else 'data/versions.json'
        yield (f'Logic files changed. Fingerprint: {expected}. Add a version for changed logic. '
               f'For an outcome-neutral edit, update the fingerprint in {path}.')
    receipt = revisions.get(current['id'], {}).get('receipt_logic')
    if receipt and version.outcome_digest() != receipt:
        yield 'Outcome logic differs from the published replay receipt. Add a version for changed logic.'
    for entry in entries:
        if entry['flowchart'] not in files:
            yield f"{entry['id']} names an unavailable flowchart {entry['flowchart']}"
    for key, revision in revisions.items():
        if key not in {entry['id'] for entry in entries}:
            yield f'Presentation revision names an unknown version {key}'
        for chart in (revision['flowchart'], *revision.get('baseline_flowcharts', {}).values()):
            if chart not in files or flowchart.read(chart).get('revision') != 2:
                yield f'{key} names an unavailable revised drawing {chart}'
        for commit, omitted in revision.get('baseline_omissions', {}).items():
            chart = revision.get('baseline_flowcharts', {}).get(commit, revision['flowchart'])
            if chart in files and set(omitted) - {node['id'] for node in flowchart.read(chart)['nodes']}:
                yield f'{key} names an unavailable omitted step at {commit}'
        if revision.get('receipt_logic') and not revision.get('fingerprint'):
            yield f'{key} needs a source fingerprint to use an earlier replay receipt'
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
        tidy = (len(entries) == len(previous) and entries[:-1] == previous[:-1] and
                _without_fingerprint(entries[-1]) == _without_fingerprint(previous[-1]) and _same_logic(main))
        if not tidy:
            yield 'Published versions are immutable. Append new versions to the list for logic changes.'
    previous_revisions = json.loads(git_file(main, 'data/flowchart-revisions.json') or '{}')
    for key, former in previous_revisions.items():
        receipt = former.get('receipt_logic')
        # The current source fingerprint may follow a tidy-up that keeps the published outcome logic.
        tidy = key == current['id'] and version.outcome_digest() == receipt
        frozen = ('receipt_logic',) if tidy else ('receipt_logic', 'fingerprint')
        if receipt and any(former.get(field) != revisions.get(key, {}).get(field) for field in frozen):
            yield f'Published replay receipt or source fingerprint changed for {key}'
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

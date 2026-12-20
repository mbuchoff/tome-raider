"""Build and publish a free replay over stored spine scans."""
import argparse
import fcntl
import os
import json
import subprocess
from pathlib import Path

from shelfscan import compare, flowchart, replay, repo, reread, version
from shelfscan.claude import Claude
from shelfscan.store import NotFound, open_store
from tools.copy_tables import FINAL_COPY



def candidate_base(branch, entry):
    replay.candidate_key(branch)
    def git(*args):
        return subprocess.check_output(['git', '-C', version.HERE, *args], text=True, stderr=subprocess.DEVNULL).strip()

    try:
        if branch == 'main' or git('branch', '--show-current') != branch:
            raise ValueError('Check out the candidate branch before publishing its replay')
        split = git('merge-base', 'HEAD', 'refs/remotes/origin/main')
        previous = json.loads(git('show', f'{split}:data/versions.json'))
        main = json.loads(git('show', 'refs/remotes/origin/main:data/versions.json'))
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise ValueError('The candidate branch needs a common release history with origin/main') from exc
    entries = version.entries()
    if not previous or len(entries) != len(previous) + 1 or entries[:-1] != previous or entries[-1] != entry:
        raise ValueError('A candidate must append exactly one Version entry to its release history')
    if entry['id'] in {row['id'] for row in (*previous, *main)}:
        raise ValueError('The candidate Version id already belongs to release history')
    drawing = flowchart.revisions().get(entry['id'], {}).get('flowchart')
    if not drawing or not flowchart.read(drawing).get('revision') == 2:
        raise ValueError('The candidate Version needs its own detailed flowchart entry')
    return tuple(row['id'] for row in previous)

def main():
    args = argparse.ArgumentParser(description=__doc__)
    target = args.add_mutually_exclusive_group()
    target.add_argument('--local')
    target.add_argument('--azure', action='store_true', help='Use the explicitly configured Azure store')
    args.add_argument('--version')
    args.add_argument('--candidate')
    args.add_argument('--verify-own', action='store_true')
    args.add_argument('--paid', metavar='BRANCH')
    args.add_argument('--confirm-paid', action='store_true')
    args.add_argument('--quote', help='Quotation printed by the paid planning command')
    args.add_argument('--paid-home', type=Path, default=Path('var/paid-replay'))
    args.add_argument('--daily-limit', type=float, default=10.0)
    args.add_argument('--photo-cap', type=float, default=2.0)
    args.add_argument('--prepare', type=Path)
    args.add_argument('--publish', type=Path)
    args.add_argument('--by', default='replay tool')
    options = args.parse_args()
    if options.azure and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        args.error('--azure requires AZURE_STORAGE_CONNECTION_STRING')
    store = open_store(options.local)
    entries = {row['id']: row for row in version.entries()}
    entry = entries[options.version] if options.version else version.current()
    if options.paid:
        try:
            reread._validate_caps(options.daily_limit, options.photo_cap)
        except ValueError as exc:
            args.error(str(exc))
        branch = options.paid
        partition = 'rerun:' + replay.candidate_key(branch)
        try:
            active = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
        except subprocess.CalledProcessError:
            args.error('Check out the candidate branch before pricing a reread')
        if active != branch or entry != version.current():
            args.error('Paid rereads must use the candidate branch and its current version')
        version.inputs(store, entry, verify_bytes=True)
        home = options.paid_home
        home.mkdir(parents=True, exist_ok=True)
        state = reread.status(store, partition, home, options.daily_limit, options.photo_cap)
        print(json.dumps(state), flush=True)
        if options.confirm_paid:
            with (home / 'worker.lock').open('a') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    args.error('A paid worker is already using this ledger')
                state = reread.status(store, partition, home, options.daily_limit, options.photo_cap)
                if state['state'] != 'running':
                    reread.start(store, partition, home, options.daily_limit, options.photo_cap, branch=branch,
                                 quote=options.quote)
                client = Claude(str(home / 'cache'), ledger=str(home / 'spend.jsonl'))
                reread.work(store, partition, home, options.daily_limit, options.photo_cap, client, home / 'work')
                print(json.dumps(reread.status(store, partition, home, options.daily_limit, options.photo_cap)))
        return
    try:
        history = candidate_base(options.candidate, entry) if options.candidate else None
        started_from = history[-1] if history else None
    except (ValueError, FileNotFoundError) as exc:
        args.error(str(exc))
    replay.verify_published_drawings(store)
    partition = replay.candidate_key(options.candidate) if options.candidate else entry['id']
    _, etag = replay.publication(store, partition)
    inputs = version.inputs(store, entry, verify_bytes=True)
    try:
        final = store.get_json(FINAL_COPY)[0]
    except NotFound:
        final = {}
    cutover = final.get('token')
    source = replay.source_signature(store)
    receipt = dict(store=store.identity, partition=partition, expected=etag, version=entry['id'], inputs=inputs,
                   cutover=cutover, source=source)
    selected_candidate = os.environ.get('SHELFSCAN_CANDIDATE') if not options.candidate else None
    if selected_candidate:
        receipt['selected_candidate'] = selected_candidate
    if started_from:
        receipt['started_from'] = started_from
    if options.publish:
        document = json.loads(options.publish.read_text())
        rows = document.pop('rows')
        if document.pop('rows_digest', None) != replay.digest(rows):
            args.error('Prepared replay rows do not match their receipt')
        if document != receipt:
            args.error('Prepared replay has stale publication metadata or different storage or effective inputs')
    else:
        rows, checked = replay.build(store, entry, verify_own=options.verify_own or 'replay_evaluator' in entry)
        print(f"{entry['id']}: {len(rows)} replayed spine scans, own comparisons {dict(checked)}")
    if options.prepare:
        options.prepare.write_text(json.dumps(dict(receipt, rows=rows, rows_digest=replay.digest(rows))))
    else:
        if final.get('source_signature') == source and not options.candidate and final.get('coverage') != replay.coverage(rows):
            args.error('Replay is missing spine coverage from the drained cutover')
        fields = replay.publish(store, entry, rows, branch=options.candidate, by=options.by, inputs=inputs, expected=etag, cutover=cutover, source=source, started_from=started_from,
                                candidate_history=history, selected_candidate=selected_candidate)
        label = fields['candidate'] if options.candidate else compare.label_map(store, repo.all_runs(store))[entry['id']]
        print(f"Published {label}")


if __name__ == '__main__':
    main()

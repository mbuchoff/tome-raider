"""Build and publish a free replay over stored spine scans."""
import argparse
import fcntl
import json
import subprocess
from pathlib import Path

from shelfscan import replay, reread, version
from shelfscan.claude import Claude
from shelfscan.store import NotFound, open_store
from tools.copy_tables import FINAL_COPY


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--local')
    args.add_argument('--version')
    args.add_argument('--candidate')
    args.add_argument('--verify-own', action='store_true')
    args.add_argument('--paid', metavar='BRANCH')
    args.add_argument('--confirm-paid', action='store_true')
    args.add_argument('--paid-home', type=Path, default=Path('var/paid-replay'))
    args.add_argument('--daily-limit', type=float, default=10.0)
    args.add_argument('--photo-cap', type=float, default=2.0)
    args.add_argument('--prepare', type=Path)
    args.add_argument('--publish', type=Path)
    args.add_argument('--by', default='replay tool')
    options = args.parse_args()
    store = open_store(options.local)
    entries = {row['id']: row for row in version.entries()}
    entry = entries[options.version] if options.version else version.current()
    if options.paid:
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
                with store.mutate():
                    state = reread.status(store, partition, home, options.daily_limit, options.photo_cap)
                    if state['state'] != 'running':
                        reread.start(store, partition, home, options.daily_limit, options.photo_cap, branch=branch)
                    client = Claude(str(home / 'cache'), ledger=str(home / 'spend.jsonl'))
                    reread.work(store, partition, home, options.daily_limit, options.photo_cap, client, home / 'work')
                print(json.dumps(reread.status(store, partition, home, options.daily_limit, options.photo_cap)))
        return
    with store.mutate():
        partition = replay.candidate_key(options.candidate) if options.candidate else entry['id']
        _, etag = replay.publication(store, partition)
        inputs = version.inputs(store, entry, verify_bytes=True)
        try:
            cutover = store.get_json(FINAL_COPY)[0]['token']
        except NotFound:
            cutover = None
        receipt = dict(store=store.identity, partition=partition, expected=etag, version=entry['id'], inputs=inputs, cutover=cutover)
        if options.publish:
            document = json.loads(options.publish.read_text())
            rows = document.pop('rows')
            if document != receipt:
                args.error('Prepared replay has stale publication metadata or different storage or effective inputs')
        else:
            rows, checked = replay.build(store, entry, verify_own=options.verify_own or 'replay_evaluator' in entry)
            print(f"{entry['id']}: {len(rows)} replayed spine scans, own comparisons {dict(checked)}")
        if options.prepare:
            options.prepare.write_text(json.dumps(dict(receipt, rows=rows)))
        else:
            fields = replay.publish(store, entry, rows, branch=options.candidate, by=options.by, inputs=inputs, expected=etag, cutover=cutover)
            print(f"Published {fields.get('label') or fields['candidate']}")


if __name__ == '__main__':
    main()

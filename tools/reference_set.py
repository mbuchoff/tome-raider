"""Register an ordered immutable reference set, or validate a set's pinned files."""
import argparse
from pathlib import Path

from shelfscan import refsets
from shelfscan.refdata import DATA
from shelfscan.store import open_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('set')
    parser.add_argument('--local')
    parser.add_argument('--cache', default='var/reference')
    parser.add_argument('--file', action='append', metavar='ROLE:NAME')
    args = parser.parse_args()
    store = open_store(args.local)
    cache = Path(args.cache)
    if args.file:
        files = [(name, kind) for kind, name in (value.split(':', 1) for value in args.file)]
        rows = refsets.write(store, args.set, files, cache, data_dir=DATA)
    else:
        rows = refsets.read(store, args.set)
        for row in rows:
            refsets.fetch(store, row, cache, DATA, check_store=True)
    print(f'{args.set}: {len(rows)} verified reference files')


if __name__ == '__main__':
    main()

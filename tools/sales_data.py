"""Register an ordered immutable sales data, or validate a set's pinned files."""
import argparse
from pathlib import Path

from shelfscan import sale_files
from shelfscan.sale_prices import DATA
from shelfscan.store import open_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('set')
    parser.add_argument('--local')
    parser.add_argument('--cache', default='var/sales-data')
    parser.add_argument('--file', action='append', metavar='ROLE:NAME')
    args = parser.parse_args()
    store = open_store(args.local)
    cache = Path(args.cache)
    if args.file:
        files = [(name, kind) for kind, name in (value.split(':', 1) for value in args.file)]
        rows = sale_files.write(store, args.set, files, cache, data_dir=DATA)
    else:
        rows = sale_files.read(store, args.set)
        for row in rows:
            sale_files.fetch(store, row, cache, DATA, check_store=True)
    print(f'{args.set}: {len(rows)} verified Sales files')


if __name__ == '__main__':
    main()

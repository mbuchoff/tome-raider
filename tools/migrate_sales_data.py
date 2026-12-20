"""Copy the legacy Sales data, or verify the migration receipt before deploying."""
import argparse
import hashlib
import json
import os

from shelfscan import replay
from shelfscan.store import Conflict, NotFound, open_store
from shelfscan.tables import LEGACY_SALES_TABLE

RECEIPT = 'migration/sales-data-copy.json'
SOURCE = 'reference/'
DESTINATION = 'sales-data/'
TABLE = 'salesdata'


def _rows(store, table):
    return {(partition, name): row for partition, name, row in store.tables.rows(table)}


def _report(rows, files):
    return {
        'rows': {'count': len(rows), 'sha256': replay.digest([[*key, rows[key]] for key in sorted(rows)])},
        'files': {'count': len(files), 'sha256': replay.digest(files)},
    }


def verify(store):
    try:
        receipt = store.get_json(RECEIPT)[0]
        available = _rows(store, TABLE)
        rows = {tuple(key): available[tuple(key)] for key in receipt['row_keys']}
        files = {name: hashlib.sha256(store.get_bytes(DESTINATION + name)).hexdigest() for name in receipt['file_names']}
    except (KeyError, NotFound) as exc:
        raise Conflict('The Sales data copy or its receipt is missing. Copy Sales data before deploying.') from exc
    report = _report(rows, files)
    if receipt['store'] != store.identity or report != receipt['report']:
        raise Conflict('The copied Sales data differs from its receipt')
    return report


def copy(store):
    with store.mutate() as own:
        source = _rows(store, LEGACY_SALES_TABLE)
        names = [key.removeprefix(SOURCE) for key in store.list(SOURCE)]
        if not source or not names:
            raise Conflict('No legacy Sales data was found to copy')
        store.tables.create_named((TABLE,))
        existing = _rows(store, TABLE)
        if any(key in existing and row != existing[key] for key, row in source.items()):
            raise Conflict('A Sales data row already exists with different fields')
        files = {}
        for name in names:
            data = store.get_bytes(SOURCE + name)
            key = DESTINATION + name
            if store.exists(key):
                if store.get_bytes(key) != data:
                    raise Conflict('A Sales file already exists with different bytes')
            else:
                own()
                store.put_bytes(key, data, if_none_match=True)
            files[name] = hashlib.sha256(data).hexdigest()
        for (partition, name), row in source.items():
            if (partition, name) not in existing:
                own()
                store.tables.put(TABLE, partition, name, row, create=True)
        report = _report(source, files)
        own()
        store.put_json(RECEIPT, {
            'store': store.identity, 'row_keys': sorted(source), 'file_names': names, 'report': report,
        })
        return verify(store)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument('--local')
    target.add_argument('--azure', action='store_true')
    parser.add_argument('--verify', action='store_true', help='Only read the copied data and verify it against the receipt')
    args = parser.parse_args()
    if args.azure and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('--azure requires AZURE_STORAGE_CONNECTION_STRING')
    store = open_store(args.local)
    try:
        print(json.dumps(verify(store) if args.verify else copy(store), sort_keys=True))
    except Conflict as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()

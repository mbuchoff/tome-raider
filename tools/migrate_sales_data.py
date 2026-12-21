"""Copy the legacy Sales data, or verify the migration receipt before deploying."""
import argparse
import hashlib
import json
import os

from azure.core.exceptions import ResourceNotFoundError

from shelfscan import replay
from shelfscan.store import Conflict, NotFound, open_store
from shelfscan.tables import LEGACY_SALES_TABLE

RECEIPT = 'migration/sales-data-copy.json'
SOURCE = 'reference/'
DESTINATION = 'sales-data/'
TABLE = 'salesdata'


def _rows(store, table):
    return {(partition, name): row for partition, name, row in store.tables.rows(table)}


def _partitions(rows, names):
    return {key: row for key, row in rows.items() if key[0] in names}


def _report(rows, files):
    return {
        'rows': {'count': len(rows), 'sha256': replay.digest([[*key, rows[key]] for key in sorted(rows)])},
        'files': {'count': len(files), 'sha256': replay.digest(files)},
    }


def verify(store):
    try:
        receipt = store.get_json(RECEIPT)[0]
        expected_keys = {tuple(key) for key in receipt['row_keys']}
        rows = _partitions(_rows(store, TABLE), {partition for partition, _ in expected_keys})
        if rows.keys() != expected_keys:
            raise Conflict('The copied Sales data set membership differs from its receipt')
        files = {name: hashlib.sha256(store.get_bytes(DESTINATION + name)).hexdigest() for name in receipt['file_names']}
    except (KeyError, NotFound) as exc:
        raise Conflict('The Sales data copy or its receipt is missing. Copy Sales data before deploying.') from exc
    report = _report(rows, files)
    if receipt['store'] != store.identity or report != receipt['report']:
        raise Conflict('The copied Sales data differs from its receipt')
    return report


def copy(store):
    with store.mutate() as own:
        try:
            receipt = store.get_json(RECEIPT)[0]
        except NotFound:
            receipt = None
        try:
            source = _rows(store, LEGACY_SALES_TABLE)
        except ResourceNotFoundError as exc:
            raise Conflict('The legacy Sales table is unavailable. Use --verify to check the completed copy.') from exc
        names = sorted(key.removeprefix(SOURCE) for key in store.list(SOURCE))
        if receipt is not None:
            if ({tuple(key) for key in receipt['row_keys']} != source.keys()
                    or set(receipt['file_names']) != set(names)):
                raise Conflict('The legacy Sales inventory differs from the completed copy')
            files = {name: hashlib.sha256(store.get_bytes(SOURCE + name)).hexdigest() for name in names}
            if _report(source, files) != receipt['report']:
                raise Conflict('The legacy Sales content differs from the completed copy')
            return verify(store)
        if not source or not names:
            raise Conflict('No legacy Sales data was found to copy')
        pins = {}
        for (_, name), row in source.items():
            checksum = row.get('sha256')
            if name not in names or not isinstance(checksum, str) or pins.get(name, checksum) != checksum:
                raise Conflict('A legacy Sales row has a missing file or inconsistent checksum')
            pins[name] = checksum
        store.tables.create_named((TABLE,))
        existing = _partitions(_rows(store, TABLE), {partition for partition, _ in source})
        if any(key not in source or source[key] != row for key, row in existing.items()):
            raise Conflict('A migrated Sales data set already contains a different row')
        files = {}
        for name in names:
            try:
                data = store.get_bytes(SOURCE + name)
            except NotFound as exc:
                raise Conflict('A legacy Sales file disappeared during the copy') from exc
            checksum = hashlib.sha256(data).hexdigest()
            if name in pins and checksum != pins[name]:
                raise Conflict('A legacy Sales file does not match its pinned checksum')
            key = DESTINATION + name
            if store.exists(key):
                if store.get_bytes(key) != data:
                    raise Conflict('A Sales file already exists with different bytes')
            else:
                own()
                store.put_bytes(key, data, if_none_match=True)
            files[name] = checksum
        for (partition, name), row in source.items():
            if (partition, name) not in existing:
                own()
                store.tables.put(TABLE, partition, name, row, create=True)
        report = _report(source, files)
        own()
        store.put_json(RECEIPT, {
            'store': store.identity, 'row_keys': sorted(source), 'file_names': names, 'report': report,
        }, if_none_match=True)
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

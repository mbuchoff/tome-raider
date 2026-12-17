"""Immutable reference sets pin byte content, file roles and sale-file order."""
import hashlib
import json
from pathlib import Path
import secrets

from .store import Conflict, NotFound

SALES = ('sales', 'supplementary', 'editions')


def read(store, key):
    rows = sorted((dict(fields, name=name) for _, name, fields in store.tables.rows('refsets', key)),
                  key=lambda row: row['order'])
    if not rows or sum(row['kind'] == 'catalogue' for row in rows) != 1:
        raise NotFound(f'reference set {key}')
    return rows


def fetch(store, row, cache, data_dir):
    name, checksum = row['name'], row['sha256']
    if Path(name).name != name or name in ('', '.', '..') or '\\' in name:
        raise ValueError(f'invalid reference file name {name!r}')
    override = Path(data_dir, name)
    if override.exists():
        if hashlib.sha256(override.read_bytes()).hexdigest() != checksum:
            raise ValueError(f'reference file {name} does not match its pinned SHA-256')
        return override
    path = Path(cache, checksum, name)
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum:
        return path
    data = store.get_bytes(f'reference/{name}')
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f'reference file {name} does not match its pinned SHA-256')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f'.{secrets.token_hex(6)}.tmp')
    temp.write_bytes(data)
    temp.replace(path)
    return path


def write(store, key, files, cache, *, data_dir):
    """Register files already uploaded to this store. Retrying the same set is safe."""
    from .refdata import Reference
    from .tables import encode

    names = [name for name, _ in files]
    if len(names) != len(set(names)) or sum(kind == 'catalogue' for _, kind in files) != 1:
        raise ValueError('A set needs one catalogue and unique reference file names')
    rows = []
    paths = []
    for i, (name, kind) in enumerate(files):
        if kind not in (*SALES, 'catalogue'):
            raise ValueError(f'unknown reference role {kind!r}')
        data = store.get_bytes(f'reference/{name}')
        row = dict(order=i, kind=kind, sha256=hashlib.sha256(data).hexdigest(), name=name)
        path = fetch(store, row, cache, data_dir)
        if kind == 'catalogue':
            row['rows'] = len(json.loads(data).get('works') or [])
        else:
            paths.append(path)
        rows.append(row)
    ref = Reference(data_dir=str(data_dir), price_files=paths)
    for row in rows:
        if row['kind'] == 'catalogue':
            continue
        sales = [sale for sale in ref.prices if sale['file'] == row['name']]
        dates = [sale['date'] for sale in sales if sale['date']]
        row.update(rows=len(sales), first_sale=min(dates, default=None), last_sale=max(dates, default=None))
    expected = {row['name']: encode({k: v for k, v in row.items() if k != 'name'}) for row in rows}
    existing = {name: fields for _, name, fields in store.tables.rows('refsets', key)}
    if any(fields != expected.get(name) for name, fields in existing.items()):
        raise Conflict(f'reference set {key} already has different files')
    for name, fields in expected.items():
        if name not in existing:
            try:
                store.tables.put('refsets', key, name, fields, create=True)
            except Conflict:
                if store.tables.get('refsets', key, name) != fields:
                    raise
    return rows

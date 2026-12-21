"""An immutable Sales data set pins each file's bytes, role and order."""
import hashlib
import json
from pathlib import Path
import secrets

from .store import Conflict, NotFound

SALES = ('sales', 'supplementary', 'editions')


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def read(store, key):
    rows = sorted((dict(fields, name=name) for _, name, fields in store.tables.rows('salesdata', key)),
                  key=lambda row: row['order'])
    if (len(rows) < 2 or [row['order'] for row in rows] != list(range(len(rows)))
            or sum(row['kind'] == 'catalogue' for row in rows) != 1):
        raise NotFound(f'sales data {key}')
    return rows


def fetch(store, row, cache, data_dir, *, check_store=False):
    name, checksum = row['name'], row['sha256']
    if Path(name).name != name or name in ('', '.', '..') or '\\' in name:
        raise ValueError(f'invalid sales file name {name!r}')
    override = Path(data_dir, name)
    if override.exists() and hashlib.sha256(override.read_bytes()).hexdigest() != checksum:
        raise ValueError(f'sales file {name} does not match its pinned SHA-256')
    path = Path(cache, checksum, name)
    if not check_store:
        if override.exists():
            return override
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == checksum:
            return path
    data = store.get_bytes(f'sales-data/{name}')
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f'sales file {name} does not match its pinned SHA-256')
    if override.exists():
        return override
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f'.{secrets.token_hex(6)}.tmp')
    temp.write_bytes(data)
    temp.replace(path)
    return path


def write(store, key, files, cache, *, data_dir):
    """Register files already uploaded to this store. Retrying the same set is safe."""
    from .sale_prices import SalePrices

    names = [name for name, _ in files]
    if not 2 <= len(names) <= 100 or len(names) != len(set(names)) or sum(kind == 'catalogue' for _, kind in files) != 1:
        raise ValueError('A set needs one catalogue and 1–99 unique sales files')
    if any(Path(name).name != name or name in ('', '.', '..') or '\\' in name for name in names):
        raise ValueError('Use a file name without a directory for each Sales data file')
    rows = []
    paths = []
    for i, (name, kind) in enumerate(files):
        if kind not in (*SALES, 'catalogue'):
            raise ValueError(f'unknown sales file role {kind!r}')
        data = store.get_bytes(f'sales-data/{name}')
        row = dict(order=i, kind=kind, sha256=hashlib.sha256(data).hexdigest(), name=name)
        path = fetch(store, row, cache, data_dir)
        if kind == 'catalogue':
            row['rows'] = len(json.loads(data).get('works') or [])
        else:
            paths.append(path)
        rows.append(row)
    ref = SalePrices(data_dir=str(data_dir), price_files=paths)
    for row in rows:
        if row['kind'] == 'catalogue':
            continue
        sales = [sale for sale in ref.prices if sale['file'] == row['name']]
        dates = [sale['date'] for sale in sales if sale['date']]
        row.update(rows=len(sales), first_sale=min(dates, default=None), last_sale=max(dates, default=None))
    register(store, key, rows)
    return rows


def register(store, key, rows):
    from .tables import encode

    expected = {row['name']: encode({k: v for k, v in row.items() if k != 'name'}) for row in rows}
    with store.mutate(scope=f'sales-data:{key}', maintenance=True) as guard:
        existing = {name: fields for _, name, fields in store.tables.rows('salesdata', key)}
        if existing and existing != expected:
            raise Conflict(f'sales data {key} already has different files')
        if not existing:
            guard()
            store.tables.create_partition('salesdata', key, expected)

"""Load the sale roles and catalogue pinned by a version."""
from functools import lru_cache
import json
import os
from pathlib import Path

from . import refsets, version
from .anthologies import Collections
from .refdata import DATA, Reference


@lru_cache(maxsize=3)
def _reference(store, set_id, title_supplementary, cache):
    rows = refsets.read(store, set_id)
    paths = {row['name']: refsets.fetch(store, row, cache, DATA) for row in rows}
    sales = [paths[row['name']] for row in rows if row['kind'] in refsets.SALES]
    supplementary = [row['name'] for row in rows if row['kind'] == 'supplementary']
    catalogue = next(paths[row['name']] for row in rows if row['kind'] == 'catalogue')
    ref = Reference(price_files=sales, supplementary=supplementary, title_supplementary=title_supplementary)
    ref._collections = Collections(None, ref.rules.get('collection_whitelist'), catalogue=json.loads(catalogue.read_text()))
    return ref


def open_reference(store, entry=None, cache=None):
    entry = entry or version.current()
    cache = cache or Path(os.environ.get('SHELFSCAN_HOME', 'var'), 'reference')
    return _reference(store, entry['reference'], entry.get('title_supplementary', True), str(cache))

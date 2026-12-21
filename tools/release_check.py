"""Check that an App Service settings payload points at the selected migration store."""
import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from shelfscan import replay
from shelfscan.store import BlobStore, MIGRATING, NotFound, rollout_owner
from tools.copy_tables import CUTOVER


def verify(settings, connection, container, rollback=None, *, resume=None):
    if not connection:
        raise ValueError('Set the Azure connection used for the cutover before releasing')
    selected = BlobStore(connection, container)
    configured = BlobStore(settings['AZURE_STORAGE_CONNECTION_STRING'], settings['SHELFSCAN_CONTAINER'])
    def table_endpoint(store):
        endpoint = urlsplit(store.tables.service.url)
        return endpoint.scheme, endpoint.netloc.lower(), endpoint.path.rstrip('/')

    if selected.identity != configured.identity or table_endpoint(selected) != table_endpoint(configured):
        raise ValueError('Release settings select a different account or container from the cutover')
    configured.tables.verify()
    if configured.get_json(CUTOVER)[0].get('target') != configured.identity:
        raise ValueError('This paired store has no completed table activation')
    try:
        maintenance = configured.get_json(MIGRATING)[0]
    except NotFound:
        maintenance = None
    if rollback is not None:
        if (not maintenance or rollback.get('target') != configured.identity
                or rollback.get('source') != configured.identity
                or rollback.get('interval') != maintenance.get('interval')
                or replay.digest(rollback) != maintenance.get('snapshot_digest')):
            raise ValueError('Rollback needs the current private inventory for this in-place store')
    elif resume is not None:
        if rollout_owner(configured, maintenance) != resume:
            raise ValueError('The supplied deployment does not own this store’s rollout')
    elif maintenance:
        raise ValueError('Finish the current migration or resume its rollout before releasing')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('settings', type=Path)
    parser.add_argument('--rollback', type=Path)
    parser.add_argument('--resume-rollout')
    args = parser.parse_args()
    settings = {row['name']: row['value'] for row in json.loads(args.settings.read_text())}
    rollback = json.loads(args.rollback.read_text()) if args.rollback else None
    verify(settings, os.environ.get('AZURE_STORAGE_CONNECTION_STRING'),
           os.environ.get('SHELFSCAN_CONTAINER') or 'shelfscan', rollback, resume=args.resume_rollout)


if __name__ == '__main__':
    main()

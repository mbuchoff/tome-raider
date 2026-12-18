"""Use an explicitly configured disposable Azurite account for mutating fixtures."""
import os
from urllib.parse import urlsplit

from shelfscan.store import open_store


def store():
    connection = dict(part.split('=', 1) for part in os.environ.get('AZURE_STORAGE_CONNECTION_STRING', '').split(';')
                      if '=' in part)
    account = connection.get('AccountName')
    configured = dict(pair.split(':', 1) for pair in os.environ.get('AZURITE_ACCOUNTS', '').split(';') if ':' in pair)
    endpoints = [urlsplit(connection.get(key, '')) for key in ('BlobEndpoint', 'TableEndpoint')]
    if (os.environ.get('SHELFSCAN_TEST_AZURITE') != '1' or not account or account not in configured
            or connection.get('AccountKey') not in configured[account].split(':')
            or any(url.scheme != 'http' or url.hostname != '127.0.0.1' or url.path.rstrip('/') != f'/{account}'
                   or url.username or url.query or url.fragment for url in endpoints)):
        raise ValueError('Mutating tests require explicit loopback endpoints for a disposable Azurite account')
    return open_store()

"""Azure Web PubSub sends conversation IDs. The app serves the conversation data."""
from functools import lru_cache
import logging
import os
from pathlib import Path
import re

from azure.core.exceptions import AzureError
from azure.messaging.webpubsubservice import WebPubSubServiceClient

HUB = 'conversations'
TOKEN_MINUTES = 30
log = logging.getLogger(__name__)


@lru_cache(maxsize=4)
def _client(connection, hub):
    try:
        return WebPubSubServiceClient.from_connection_string(
            connection, hub=hub, retry_total=0, connection_timeout=5, read_timeout=10,
        )
    except (KeyError, ValueError) as exc:
        log.warning('Invalid Web PubSub configuration (%s)', type(exc).__name__)
        return None


def client():
    connection = os.environ.get('SHELFSCAN_WEB_PUBSUB', '').strip()
    if not connection or connection.lower() == 'off':
        return None
    return _client(connection, os.environ.get('SHELFSCAN_WEB_PUBSUB_HUB') or HUB)


def connection_from_file(path):
    match = re.search(r'^SHELFSCAN_WEB_PUBSUB=(\S+)$', Path(path).read_text(), re.MULTILINE)
    if not match or not _client(match[1], HUB):
        raise ValueError('web-pubsub.md needs a valid SHELFSCAN_WEB_PUBSUB connection string')
    return match[1]


def disconnect_clients(connection, hub=HUB):
    service = _client(connection, hub)
    if not service:
        raise ValueError('The Web PubSub connection is unavailable')
    service.close_all_connections(reason='Live updates are switched off')


def access_url():
    try:
        service = client()
        return service.get_client_access_token(minutes_to_expire=TOKEN_MINUTES)['url'] if service else None
    except (AzureError, KeyError, ValueError) as exc:
        log.warning('Web PubSub connection unavailable (%s)', type(exc).__name__)
        return None


def notify(cid):
    """Report notification failures separately from the saved reply."""
    try:
        service = client()
        if service:
            service.send_to_all({'conversation': cid}, content_type='application/json')
            return True
    except (AzureError, KeyError, ValueError) as exc:
        log.warning('Web PubSub notification failed (%s)', type(exc).__name__)
    return False

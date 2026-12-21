"""Table rows for a store. The same store configuration selects both blob and table backends."""
import errno
import json
import os
import tempfile
from pathlib import Path
import re

from .store import Conflict, LocalStore, NotFound

CONVERSATION_TABLES = ('conversations', 'messages', 'references')
NAMES = ('captures', 'runs', 'books', 'marks', 'stars', 'salesdata', 'compare', *CONVERSATION_TABLES)
LEGACY_SALES_TABLE = 'refsets'
_OWNER = ('store', 'container')


def _component(value):
    if (not isinstance(value, str) or value in ('', '.', '..') or len(value.encode('utf-16-le')) > 1024
            or re.search(r'[/\\#?\x00-\x1f\x7f-\x9f]', value)):
        raise ValueError('Invalid table key')
    return value


def _keys(name, partition=None, row=None):
    if name not in (*NAMES, LEGACY_SALES_TABLE):
        raise ValueError('Unknown storage table')
    if partition is not None:
        _component(partition)
    if row is not None:
        _component(row)


class LocalTables:
    def __init__(self, root):
        self.files = LocalStore(root)

    def create(self):
        self.create_named(NAMES)

    def create_named(self, names):
        for name in names:
            _keys(name)
            Path(self.files.root, name).mkdir(exist_ok=True)

    def verify(self):
        # The folder and its sibling tables share one canonical path.
        return None

    def create_partition(self, name, partition, rows):
        _keys(name, partition)
        for row in rows:
            _component(row)
        with tempfile.TemporaryDirectory(dir=self.files.root) as scratch:
            staged = Path(scratch, 'partition')
            staged.mkdir()
            for row, fields in rows.items():
                (staged / f'{row}.json').write_text(json.dumps(fields))
            destination = Path(self.files._p(f'{name}/{partition}'))
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(staged, destination)
            except OSError as exc:
                if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                    raise Conflict((name, partition)) from exc
                raise

    def get(self, name, partition, row):
        _keys(name, partition, row)
        return self.files.get_json(f'{name}/{partition}/{row}.json')[0]

    def read(self, name, partition, row):
        _keys(name, partition, row)
        return self.files.get_json(f'{name}/{partition}/{row}.json')

    def put(self, name, partition, row, properties, *, create=False, match=None):
        _keys(name, partition, row)
        self.files.put_json(f'{name}/{partition}/{row}.json', properties, if_none_match=create, if_match=match)

    def write_batch(self, name, partition, rows):
        _keys(name, partition)
        for key, _ in rows:
            _component(key)
        for key, fields in rows:
            self.put(name, partition, key, fields)

    def delete(self, name, partition, row, *, match=None):
        _keys(name, partition, row)
        self.files.delete(f'{name}/{partition}/{row}.json', if_match=match)

    def delete_batch(self, name, partition, keys):
        _keys(name, partition)
        for key in keys:
            _component(key)
        for key in keys:
            self.delete(name, partition, key)

    def rows(self, name, partition=None, *, prefix=None, row_key=None, field=None, partition_prefix=None,
             columns=None, after=None):
        _keys(name, partition, row_key)
        if after is not None:
            _component(after)
        if prefix is not None:
            _component(prefix)
        base = f'{name}/{partition}/' if partition is not None else f'{name}/'
        for key in self.files.list(base):
            _, part, file = key.split('/')
            row = file.removesuffix('.json')
            if (prefix is None or row.startswith(prefix)) and (row_key is None or row == row_key) and (
                    partition_prefix is None or part.startswith(partition_prefix)) and (after is None or row > after):
                try:
                    values = self.files.get_json(key)[0]
                    if field is None or values.get(field[0]) == field[1]:
                        yield part, row, values if columns is None else {k: values[k] for k in columns if k in values}
                except NotFound:
                    continue


class AzureTables:
    def __init__(self, connection_string, owner, guard=lambda: None):
        from azure.data.tables import TableServiceClient
        self.service = TableServiceClient.from_connection_string(
            connection_string, retry_total=0, connection_timeout=5, read_timeout=10
        )
        self.owner = owner
        self.guard = guard
        self._verified = False

    def verify(self):
        from azure.core.exceptions import ResourceNotFoundError
        if self._verified:
            return
        control = self.service.get_table_client('captures')
        try:
            row = control.get_entity(*_OWNER)
        except ResourceNotFoundError as exc:
            raise Conflict('Storage tables must be bound to their blob container during setup') from exc
        if row['owner'] != self.owner:
            raise Conflict('The configured blob container does not own these tables')
        self._verified = True

    def create(self):
        from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
        self.service.create_table_if_not_exists('captures')
        control = self.service.get_table_client('captures')
        try:
            control.get_entity(*_OWNER)
        except ResourceNotFoundError:
            try:
                control.create_entity(dict(PartitionKey=_OWNER[0], RowKey=_OWNER[1], owner=self.owner))
            except ResourceExistsError:
                pass
        self.verify()
        self.create_named(NAMES[1:])

    def create_named(self, names):
        self.verify()
        for name in names:
            _keys(name)
            self.service.create_table_if_not_exists(name)

    def _table(self, name):
        self.verify()
        return self.service.get_table_client(name)

    def create_partition(self, name, partition, rows):
        _keys(name, partition)
        for row in rows:
            _component(row)
        self.guard()
        from azure.data.tables import TableTransactionError
        try:
            self._table(name).submit_transaction([
                ('create', dict(fields, PartitionKey=partition, RowKey=key)) for key, fields in rows.items()
            ])
        except TableTransactionError as exc:
            if exc.status_code == 409:
                raise Conflict((name, partition)) from exc
            raise

    def get(self, name, partition, row):
        _keys(name, partition, row)
        return self.read(name, partition, row)[0]

    def read(self, name, partition, row):
        _keys(name, partition, row)
        from azure.core.exceptions import ResourceNotFoundError
        try:
            entity = self._table(name).get_entity(partition, row)
            return _properties(entity), entity.metadata['etag']
        except ResourceNotFoundError as exc:
            raise NotFound((name, partition, row)) from exc

    def put(self, name, partition, row, properties, *, create=False, match=None):
        _keys(name, partition, row)
        self.guard()
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
        from azure.data.tables import UpdateMode
        table = self._table(name)
        entity = dict(properties, PartitionKey=partition, RowKey=row)
        try:
            if create:
                table.create_entity(entity)
            elif match is not None:
                table.update_entity(entity, mode=UpdateMode.REPLACE, etag=match, match_condition=MatchConditions.IfNotModified)
            else:
                table.upsert_entity(entity, mode=UpdateMode.REPLACE)
        except (ResourceExistsError, ResourceModifiedError, ResourceNotFoundError) as exc:
            raise Conflict((name, partition, row)) from exc

    def write_batch(self, name, partition, rows):
        _keys(name, partition)
        for key, _ in rows:
            _component(key)
        self.guard()
        from azure.data.tables import UpdateMode
        table = self._table(name)
        for offset in range(0, len(rows), 100):
            self.guard()
            table.submit_transaction([('upsert', dict(fields, PartitionKey=partition, RowKey=key), {'mode': UpdateMode.REPLACE})
                                      for key, fields in rows[offset:offset + 100]])

    def delete(self, name, partition, row, *, match=None):
        _keys(name, partition, row)
        self.guard()
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
        options = {'etag': match, 'match_condition': MatchConditions.IfNotModified} if match is not None else {}
        try:
            self._table(name).delete_entity(partition, row, **options)
        except ResourceNotFoundError as exc:
            if match is not None:
                raise Conflict((name, partition, row)) from exc
        except ResourceModifiedError as exc:
            raise Conflict((name, partition, row)) from exc

    def delete_batch(self, name, partition, keys):
        _keys(name, partition)
        for key in keys:
            _component(key)
        self.guard()
        from azure.data.tables import TableTransactionError
        table = self._table(name)
        for offset in range(0, len(keys), 100):
            self.guard()
            batch = keys[offset:offset + 100]
            try:
                table.submit_transaction([('delete', dict(PartitionKey=partition, RowKey=key)) for key in batch])
            except TableTransactionError as exc:
                if exc.status_code != 404:
                    raise
                for key in batch:
                    self.delete(name, partition, key)

    def rows(self, name, partition=None, *, prefix=None, row_key=None, field=None, partition_prefix=None,
             columns=None, after=None):
        _keys(name, partition, row_key)
        if after is not None:
            _component(after)
        if prefix is not None:
            _component(prefix)
        table = self._table(name)
        filters, params = [], {}
        if partition is not None:
            filters.append('PartitionKey eq @part')
            params['part'] = partition
        if row_key is not None:
            filters.append('RowKey eq @row')
            params['row'] = row_key
        if field is not None:
            filters.append(f'{field[0]} eq @value')
            params['value'] = field[1]
        if partition_prefix:
            _component(partition_prefix)
            filters.append('PartitionKey ge @pLow and PartitionKey lt @pHigh')
            params.update(pLow=partition_prefix, pHigh=partition_prefix[:-1] + chr(ord(partition_prefix[-1]) + 1))
        if after is not None:
            filters.append('RowKey gt @after')
            params['after'] = after
        if prefix:
            filters.append('RowKey ge @low and RowKey lt @high')
            params.update(low=prefix, high=prefix[:-1] + chr(ord(prefix[-1]) + 1))
        options = {} if columns is None else {'select': ['PartitionKey', 'RowKey', *columns]}
        entities = (table.query_entities(' and '.join(filters), parameters=params, **options)
                    if filters else table.list_entities(**options))
        for entity in entities:
            yield entity['PartitionKey'], entity['RowKey'], _properties(entity)


def _properties(entity):
    return {k: v for k, v in entity.items() if k not in ('PartitionKey', 'RowKey', 'Timestamp')}


def encode(fields, json_fields=()):
    encoded = {k: json.dumps(v, separators=(',', ':'), ensure_ascii=False) if k in json_fields else v
               for k, v in fields.items() if v is not None}
    for key, value in encoded.items():
        if isinstance(value, str) and len(value.encode('utf-16-le')) > 65536:
            raise ValueError(f'{key} exceeds the table property size limit')
    return encoded


def decode(fields, json_fields=()):
    return {k: json.loads(v) if k in json_fields else v for k, v in fields.items()}

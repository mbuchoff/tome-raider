"""Table rows for a store. The same store configuration selects both blob and table backends."""
import errno
import json
import os
import tempfile
from pathlib import Path

from .store import Conflict, LocalStore, NotFound

NAMES = ('captures', 'runs', 'books', 'marks', 'stars', 'refsets', 'compare')
_OWNER = ('store', 'container')


class LocalTables:
    def __init__(self, root):
        self.files = LocalStore(root)

    def create(self):
        for name in NAMES:
            Path(self.files.root, name).mkdir(exist_ok=True)

    def verify(self):
        # The folder and its sibling tables share one canonical path.
        return None

    def create_partition(self, name, partition, rows):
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
        return self.files.get_json(f'{name}/{partition}/{row}.json')[0]

    def read(self, name, partition, row):
        return self.files.get_json(f'{name}/{partition}/{row}.json')

    def put(self, name, partition, row, properties, *, create=False, match=None):
        self.files.put_json(f'{name}/{partition}/{row}.json', properties, if_none_match=create, if_match=match)

    def write_batch(self, name, partition, rows):
        for key, fields in rows:
            self.put(name, partition, key, fields)

    def delete(self, name, partition, row, *, match=None):
        self.files.delete(f'{name}/{partition}/{row}.json', if_match=match)

    def rows(self, name, partition=None, *, prefix=None, row_key=None, field=None):
        base = f'{name}/{partition}/' if partition is not None else f'{name}/'
        for key in self.files.list(base):
            _, part, file = key.split('/')
            row = file.removesuffix('.json')
            if (prefix is None or row.startswith(prefix)) and (row_key is None or row == row_key):
                try:
                    values = self.files.get_json(key)[0]
                    if field is None or values.get(field[0]) == field[1]:
                        yield part, row, values
                except NotFound:
                    continue


class AzureTables:
    def __init__(self, connection_string, owner):
        from azure.data.tables import TableServiceClient
        self.service = TableServiceClient.from_connection_string(connection_string)
        self.owner = owner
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
        for name in NAMES[1:]:
            self.service.create_table_if_not_exists(name)

    def _table(self, name):
        self.verify()
        return self.service.get_table_client(name)

    def create_partition(self, name, partition, rows):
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
        return self.read(name, partition, row)[0]

    def read(self, name, partition, row):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            entity = self._table(name).get_entity(partition, row)
            return _properties(entity), entity.metadata['etag']
        except ResourceNotFoundError as exc:
            raise NotFound((name, partition, row)) from exc

    def put(self, name, partition, row, properties, *, create=False, match=None):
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
        from azure.data.tables import UpdateMode
        table = self._table(name)
        for offset in range(0, len(rows), 100):
            table.submit_transaction([('upsert', dict(fields, PartitionKey=partition, RowKey=key), {'mode': UpdateMode.REPLACE})
                                      for key, fields in rows[offset:offset + 100]])

    def delete(self, name, partition, row, *, match=None):
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError
        options = {'etag': match, 'match_condition': MatchConditions.IfNotModified} if match is not None else {}
        try:
            self._table(name).delete_entity(partition, row, **options)
        except (ResourceModifiedError, ResourceNotFoundError) as exc:
            raise Conflict((name, partition, row)) from exc

    def rows(self, name, partition=None, *, prefix=None, row_key=None, field=None):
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
        if prefix:
            filters.append('RowKey ge @low and RowKey lt @high')
            params.update(low=prefix, high=prefix[:-1] + chr(ord(prefix[-1]) + 1))
        entities = table.query_entities(' and '.join(filters), parameters=params) if filters else table.list_entities()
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

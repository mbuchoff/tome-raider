"""Table rows for a store. The same store configuration selects both blob and table backends."""
import json
from pathlib import Path

from .store import Conflict, LocalStore, NotFound

NAMES = ('captures', 'runs', 'books', 'marks', 'stars', 'refsets', 'compare')


class LocalTables:
    def __init__(self, root):
        self.files = LocalStore(root)

    def create(self):
        for name in NAMES:
            Path(self.files.root, name).mkdir(exist_ok=True)

    def get(self, name, partition, row):
        return self.files.get_json(f'{name}/{partition}/{row}.json')[0]

    def read(self, name, partition, row):
        return self.files.get_json(f'{name}/{partition}/{row}.json')

    def put(self, name, partition, row, properties, *, create=False, match=None):
        self.files.put_json(f'{name}/{partition}/{row}.json', properties, if_none_match=create, if_match=match)

    def write_batch(self, name, partition, rows):
        for key, fields in rows:
            self.put(name, partition, key, fields)

    def delete(self, name, partition, row):
        self.files.delete(f'{name}/{partition}/{row}.json')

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
    def __init__(self, connection_string):
        from azure.data.tables import TableServiceClient
        self.service = TableServiceClient.from_connection_string(connection_string)

    def create(self):
        for name in NAMES:
            self.service.create_table_if_not_exists(name)

    def get(self, name, partition, row):
        return self.read(name, partition, row)[0]

    def read(self, name, partition, row):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            entity = self.service.get_table_client(name).get_entity(partition, row)
            return _properties(entity), entity.metadata['etag']
        except ResourceNotFoundError as exc:
            raise NotFound((name, partition, row)) from exc

    def put(self, name, partition, row, properties, *, create=False, match=None):
        from azure.core import MatchConditions
        from azure.core.exceptions import ResourceExistsError, ResourceModifiedError, ResourceNotFoundError
        from azure.data.tables import UpdateMode
        table = self.service.get_table_client(name)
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
        table = self.service.get_table_client(name)
        for offset in range(0, len(rows), 100):
            table.submit_transaction([('upsert', dict(fields, PartitionKey=partition, RowKey=key), {'mode': UpdateMode.REPLACE})
                                      for key, fields in rows[offset:offset + 100]])

    def delete(self, name, partition, row):
        self.service.get_table_client(name).delete_entity(partition, row)

    def rows(self, name, partition=None, *, prefix=None, row_key=None, field=None):
        table = self.service.get_table_client(name)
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
    return {k: json.dumps(v, separators=(',', ':'), ensure_ascii=False) if k in json_fields else v
            for k, v in fields.items() if v is not None}


def decode(fields, json_fields=()):
    return {k: json.loads(v) if k in json_fields else v for k, v in fields.items()}

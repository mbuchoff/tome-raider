"""Conversation state shared by the SME's page and the agent's storage command."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from azure.core.exceptions import AzureError

from . import repo, replay, version
from .store import Conflict, NotFound

PARTITION = 'conversation'
REF_FIELDS = {'book': ('capture', 'book'), 'run': ('id',), 'flowchart': ('id',)}


def conversation(store, cid):
    if not repo.valid_id(cid):
        raise NotFound('Conversation not found')
    return store.tables.get('conversations', PARTITION, cid)


def message_time(value):
    if not isinstance(value, str) or len(value) != 32 or not value.endswith('+00:00'):
        raise ValueError('Use the exact time of a saved message')
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('Use the exact time of a saved message') from None
    if when.isoformat(timespec='microseconds') != value:
        raise ValueError('Use the exact time of a saved message')
    return when


def messages(store, cid, *, at=None, after=None):
    if at is not None:
        message_time(at)
        return [dict(store.tables.get('messages', cid, at), at=at)]
    if after is not None:
        message_time(after)
    return sorted((dict(fields, at=key) for _, key, fields in store.tables.rows('messages', cid, after=after)),
                  key=lambda row: row['at'])


def reference_key(ref):
    if not isinstance(ref, dict) or not isinstance(ref.get('kind'), str):
        raise ValueError('Choose a book, run or flowchart')
    kind = ref['kind']
    fields = REF_FIELDS.get(kind)
    if not fields or set(ref) != {'kind', *fields}:
        raise ValueError('Choose a book, run or flowchart')
    valid = version.valid_id if kind == 'flowchart' else repo.valid_id
    if not all(valid(ref[field]) for field in fields):
        raise ValueError('Invalid reference identifier')
    return ':'.join([kind, *(ref[field] for field in fields)])


def _reference(key):
    kind, *values = key.split(':')
    return dict(kind=kind, **dict(zip(REF_FIELDS[kind], values, strict=True)))


def references(store, cid):
    return [_reference(row) for _, row, _ in store.tables.rows('references', cid)]


def recorded_releases(store):
    return (replay.released_publications(store).keys() |
            {row['version'] for _, _, row in store.tables.rows('compare', 'labels')})


def active_candidates(store):
    published = candidates(store)
    return {key: row for key, row in published.items() if key not in recorded_releases(store)}


def candidates(store):
    return {fields['version']: replay.decode(fields, replay.ABOUT_JSON)
            for _, _, fields in store.tables.rows('compare', row_key='about', partition_prefix='candidate:')
            if fields.get('version') and fields.get('candidate')}


def _book_exists(store, cid, book):
    if repo.resolve_alias(store, cid):
        raise NotFound('This book moved. Open it from its current Capture')
    repo.load_capture(store, cid)
    fields = store.tables.get('marks', 'mark', f'{cid}_{book}')
    if not (fields.get('note') or isinstance(fields.get('should_pull'), bool)):
        raise NotFound('Only a marked book can be attached')
    store.tables.get('books', cid, book)


def _sme_reference(store, key, *, adding):
    ref = _reference(key)
    kind = ref['kind']
    if kind == 'flowchart':
        if ref['id'] not in {entry['id'] for entry in version.entries()} | recorded_releases(store):
            if ref['id'] in candidates(store):
                raise Conflict('Candidates are managed by the agent')
            if adding:
                raise NotFound('Flowchart is unavailable')
    elif adding and kind == 'run':
        repo.get_run(store, ref['id'])
    elif adding:
        _book_exists(store, ref['capture'], ref['book'])


def _text(value, label, maximum):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Enter {label}')
    if len(value) > maximum:
        raise ValueError(f'{label.capitalize()} must be at most {maximum:,} characters')
    try:
        value.encode('utf-16-le')
    except UnicodeEncodeError:
        raise ValueError(f'Enter valid Unicode in {label}') from None
    return value


def _message(store, cid, text, author, *, latest=None):
    now = message_time(repo.now_iso('microseconds'))
    when = max(now, message_time(latest) + timedelta(microseconds=1)) if latest else now
    at = when.isoformat(timespec='microseconds')
    store.tables.put('messages', cid, at, {'from': author, 'text': text}, create=True)
    return at


def list_rows(store):
    rows = {cid: dict(row, id=cid, last_from=None, last_at=None, unread=False)
            for _, cid, row in store.tables.rows('conversations', PARTITION)}
    for cid, at, fields in store.tables.rows('messages', columns=('from',)):
        row = rows.get(cid)
        if row is None:
            continue
        if row['last_at'] is None or at > row['last_at']:
            row.update(last_at=at, last_from=fields['from'])
        if fields['from'] == 'agent' and at > row.get('seen', ''):
            row['unread'] = True
    for row in rows.values():
        row.pop('seen', None)
    return sorted(rows.values(), key=lambda row: (row['last_at'] or '', row['id']), reverse=True)


def detail(store, cid, *, at=None, after=None):
    row = conversation(store, cid)
    return dict(title=row['title'], status=row['status'], seen=row.get('seen'), messages=messages(store, cid, at=at, after=after),
                references=references(store, cid))


def start(store, title, text, refs):
    title = _text(title, 'a title', 100).strip()
    text = _text(text, 'a message', 10000)
    if not isinstance(refs, list) or len(refs) > 100:
        raise ValueError('Choose up to 100 references')
    keys = list(dict.fromkeys(reference_key(ref) for ref in refs))
    cid = uuid4().hex
    with store.mutate():
        for key in keys:
            _sme_reference(store, key, adding=True)
        _message(store, cid, text, 'sme')
        if keys:
            store.tables.write_batch('references', cid, [(key, {}) for key in keys])
        store.tables.put('conversations', PARTITION, cid, {'title': title, 'status': 'open'}, create=True)
    return cid


def require_open(row):
    if row['status'] != 'open':
        raise Conflict('The conversation is closed')


def write(store, cid, text):
    text = _text(text, 'a message', 10000)
    with store.mutate():
        require_open(conversation(store, cid))
        last = max((at for _, at, _ in store.tables.rows('messages', cid, columns=())), default=None)
        return _message(store, cid, text, 'sme', latest=last)


def change(store, cid, field, value):
    with store.mutate():
        row = conversation(store, cid)
        if field == 'title':
            value = _text(value, 'a title', 100).strip()
        elif field == 'status':
            if value not in ('open', 'closed'):
                raise ValueError('Choose open or closed')
        elif field == 'seen':
            message_time(value)
            seen = store.tables.get('messages', cid, value)
            if seen['from'] != 'agent':
                raise ValueError('Choose the time of an agent reply')
            if value <= row.get('seen', ''):
                return False
        else:
            raise ValueError('Choose title, status or seen')
        if row.get(field) == value:
            return False
        store.tables.put('conversations', PARTITION, cid, dict(row, **{field: value}))
        return True


def change_reference(store, cid, ref, *, adding):
    key = reference_key(ref)
    with store.mutate():
        require_open(conversation(store, cid))
        _sme_reference(store, key, adding=adding)
        if adding:
            store.tables.put('references', cid, key, {})
        else:
            store.tables.delete('references', cid, key)
        return references(store, cid)


def delete(store, cid):
    with store.mutate():
        row = conversation(store, cid)
        if row['status'] != 'closed':
            raise Conflict('Close the conversation before deleting it')
        for table in ('messages', 'references'):
            keys = [key for _, key, _ in store.tables.rows(table, cid, columns=())]
            if keys:
                store.tables.delete_batch(table, cid, keys)
        store.tables.delete('conversations', PARTITION, cid)


def move_books(store, capture, destination, mapping):
    for cid, key, _ in list(store.tables.rows('references', prefix=f'book:{capture}:', columns=())):
        ref = _reference(key)
        target = reference_key(dict(ref, capture=destination, book=mapping.get(ref['book'], ref['book'])))
        store.tables.put('references', cid, target, {})
        store.tables.delete('references', cid, key)


@dataclass
class ReplyPlan:
    conversation: dict
    text: str
    last_at: str
    keys: set[str]
    additions: set[str]
    removals: set[str]

    def references(self):
        return [_reference(key) for key in sorted(self.keys)]


def reply_plan(store, cid, after, text, add, drop):
    """Validate the reply against the current storage snapshot."""
    message_time(after)
    text = _text(text, 'a message', 10000)
    row = conversation(store, cid)
    require_open(row)
    last_at = None
    found = newer_sme = False
    for _, at, fields in store.tables.rows('messages', cid, columns=('from',)):
        found |= at == after
        newer_sme |= at > after and fields['from'] == 'sme'
        last_at = max(last_at or at, at)
    if not found:
        raise Conflict('The message you read is unavailable. Read the conversation again.')
    if newer_sme:
        raise Conflict('The SME sent a newer message. Read it before replying.')
    present = {key for _, key, _ in store.tables.rows('references', cid, columns=())}
    added, removed = set(), set()
    if add or drop:
        active = active_candidates(store)
        by_name = {row['candidate']: row for row in active.values()}
        for name in add:
            if name not in by_name:
                raise NotFound('Publish the candidate before attaching it')
            added.add('flowchart:' + by_name[name]['version'])
        for name in drop:
            candidate = by_name.get(name) or active.get(name)
            if not candidate:
                raise NotFound('Choose a published candidate to drop')
            removed.add('flowchart:' + candidate['version'])
        if added & removed:
            raise ValueError('Choose either add or drop for each candidate')
    return ReplyPlan(row, text, last_at, present - removed | added, added - present, removed & present)


class UnconfirmedReply(Exception):
    pass


def reply(store, cid, after, text, add=(), drop=()):
    with store.mutate():
        plan = reply_plan(store, cid, after, text, add, drop)
        for key in sorted(plan.additions):
            store.tables.put('references', cid, key, {})
        for key in sorted(plan.removals):
            store.tables.delete('references', cid, key)
        try:
            at = _message(store, cid, plan.text, 'agent', latest=plan.last_at)
        except AzureError as exc:
            raise UnconfirmedReply('Azure did not confirm the send. Read the conversation before trying again.') from exc
    return at, plan.references()

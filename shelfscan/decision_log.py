"""The questions visited during a scan, in the order each copy reached them."""
from collections import defaultdict
from contextvars import ContextVar

_active = ContextVar('decision_log', default=None)
_book = ContextVar('decision_book', default=None)
_matching = ContextVar('decision_matching', default=False)


class PhotoLog:
    def __init__(self):
        self.routes = defaultdict(list)
        self.books = ()
        self.first_candidates = ()
        self.phase = None

    def visit(self, book, step, answer=None):
        self.routes[id(book)].append([step, answer])

    def group(self, step, answer=None):
        for book in self.books:
            self.visit(book, step, answer)

    def select(self, step, selected):
        members = {id(book) for book in selected}
        for book in self.books:
            self.visit(book, step, 'yes' if id(book) in members else 'no')

    def call(self, fn, *args, phase=None, **kwargs):
        tag = _active.set(self)
        self.phase = phase
        try:
            return fn(*args, **kwargs)
        finally:
            self.phase = None
            _active.reset(tag)


def current():
    return _active.get()


def visit(step, answer=None, *, when=True):
    log = current()
    book = _book.get()
    if when and log is not None and book is not None:
        log.visit(book, step, answer)


def answer(step, value, *, invert=False):
    visit(step, 'yes' if bool(value) != invert else 'no')
    return value


def reached(step, result):
    visit(step)
    return result


def lookup(fn, *args, **kwargs):
    tag = _matching.set(True)
    try:
        return fn(*args, **kwargs)
    finally:
        _matching.reset(tag)


def match(step, result, answer=None):
    if _matching.get():
        visit(step, answer)
    return result


def assess(fn, book, *args):
    log = current()
    if log is None:
        return fn(book, *args)
    tag = _book.set(book)
    try:
        visit('rules', log.phase)
        result = fn(book, *args)
        visit('g_decision', 'skipped' if result['decision'] == 'skip' else result['decision'])
        visit('g_assessed', log.phase)
        return result
    finally:
        _book.reset(tag)


def for_book(fn, book, *args):
    tag = _book.set(book)
    try:
        return fn(book, *args)
    finally:
        _book.reset(tag)


def photos(indexed_photos):
    return {number: PhotoLog() for number, _ in indexed_photos}


def call(fn, *args, timeline, phase=None, **kwargs):
    return timeline.call(fn, *args, phase=phase, **kwargs)


def after(result, observe, *args):
    observe(result, *args)
    return result


def unrecorded(fn, *args):
    token = _book.set(None)
    try:
        return fn(*args)
    finally:
        _book.reset(token)


def record(book, step, result=None):
    log = current()
    if log is not None:
        log.visit(book, step, result)


def record_answer(book, step, value, *, invert=False):
    record(book, step, 'yes' if bool(value) != invert else 'no')
    return value


def record_catalog(book, name, result):
    record(book, 'catalog' if name == 'Open Library' else 'catalog_ia', result)


def record_selection(step, books):
    log = current()
    if log is not None:
        log.select(step, books)


def revise(book, step, answer, *, pending=None):
    log = current()
    if log is not None:
        visit = next((item for item in reversed(log.routes[id(book)]) if item[0] == step), None)
        if visit is not None and (pending is None or visit[1] == pending):
            visit[1] = answer


def record_readings(books, wants_second):
    log = current()
    if log is not None:
        log.books = books
        for book in books:
            for step, answer in (('shelves', None), ('usable_shelf?', 'yes'), ('read', None)):
                log.visit(book, step, answer)
            second = wants_second(book['shelf'])
            log.visit(book, 'second?', 'yes' if second else 'no')
            if second:
                log.visit(book, 'second')
            log.visit(book, 'dedupe')
            log.visit(book, 'second_add?', 'yes' if book['source'] == 'second read' else 'no')


def record_kept(books):
    log = current()
    if log is not None:
        log.books = books
        log.group('dedupe_after')


def record_sheets(sheets, step, selected, candidates=None):
    log = current()
    if log is not None:
        included = {id(selected[index]) for _, indices in sheets for index in indices}
        for book in log.books if candidates is None else candidates:
            log.visit(book, step, 'yes' if id(book) in included else 'no')


def record_publishers(log, books):
    log.books = books
    for book in books:
        origin = (book.get('publisher_hint') or {}).get('from', '')
        source = 'none'
        if origin == 'the shelf setting':
            source = 'shelf setting'
        elif origin.startswith("the shelf's sign"):
            source = 'shelf sign'
        log.visit(book, 'publisher', source)


def record_note(log, photo, note_applied):
    noted = bool((photo.get('note') or '').strip())
    log.group('note?', 'yes' if noted else 'no')
    if noted:
        for book in log.books:
            origin = (book.get('publisher_hint') or {}).get('from', '')
            tag = book.get('from_note') or ('publisher' if origin == "the scan's note" else 'none')
            log.visit(book, 'note', 'no answer' if not note_applied or note_applied.get('error') else tag)


def group_answer(result, log, step):
    log.group(step, 'yes' if result else 'no')


def binding_queue(books, log):
    if not books:
        log.group('binding?', 'no')
        log.group('binding_rerun?', 'no')


def edition_queue(wants, log):
    log.select('edition?', (book for book, _ in wants))
    if not wants:
        log.group('edition_rerun?', 'no')


def edition_results(compared, log, wants):
    for book, _ in wants:
        attempt = book.get('edition_attempts', {}).get('edition_check', {})
        check = book.get('edition_check')
        if attempt.get('attempted'):
            log.visit(book, 'edition_photos?', 'yes')
            log.visit(book, 'edition', 'no answer' if check is None else 'matched' if check['matched'] else 'no match')
        else:
            log.visit(book, 'edition_photos?', 'no' if check is not None else 'unavailable')
    group_answer(compared, log, 'edition_rerun?')


def candidates(books, log, step):
    log.select(step, books)


def record_first_candidates(log, items):
    copies = (copy for item in items for copy in [item] + item['copies'])
    log.first_candidates = [
        copy['book'] for copy in copies if copy['assessment'].get('on_firsts') and 'first_photos' not in copy['book']
    ]
    log.select('firsts?', log.first_candidates)


def record_first_results(log):
    for book in log.first_candidates:
        check = book.get('first_photos')
        log.visit(book, 'firsts', 'no answer' if check is None else 'comparison saved' if check['compared'] else 'no photos')


def export(log):
    return [log.routes[id(book)] for book in log.books]

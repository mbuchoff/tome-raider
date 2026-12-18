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


def visit(step, answer=None):
    log = current()
    book = _book.get()
    if log is not None and book is not None:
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

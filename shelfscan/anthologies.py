"""Story collections, anthologies and omnibuses (the SME's rule, 23 October 2026): most aren't worth pulling, so they are
treated like paperbacks and left out unless their title is on the whitelist.

A book counts as one when the notes call classifies it so (the notes, from Opus with the book in front of it, have the
last word either way), when its title or spine says so ("stories", "anthology", "omnibus", "five novels"...), or, failing
the notes, when its title is a story collection or anthology found in the price file (sales-data/collections.json,
classified once from listing titles). The whitelist comes from rules.json."""
import re
from .sale_prices import surnames

KINDS = ('story', 'anthology', 'omnibus')
KIND_NAMES = {'story': 'story collection', 'anthology': 'anthology', 'omnibus': 'omnibus', 'poetry': 'poetry collection', 'essays': 'essays'}
FORMS = {'story collection': 'story', 'anthology': 'anthology', 'omnibus': 'omnibus'}       # the notes' form -> kind
CUE = re.compile(r"\b(short stories|stories|anthology|omnibus|novellas|novelettes|novels|and other tales|collected (tales|fiction)|"
                 r"complete (tales|short fiction)|the best of)\b", re.I)


def norm(t):
    """'The Bachman Books: Four Early Novels' -> 'bachman books four early novels'."""
    t = re.sub(r'\(.*?\)|\?|\.\.\.|…', ' ', (t or '').lower().replace('&', ' and '))
    return re.sub(r'^(the|a|an) ', '', re.sub(r'\s+', ' ', re.sub(r"[^a-z0-9 ]", ' ', t)).strip())


def main_title(t):
    return norm(re.split(r'\s*[:;]|\s+-\s+', t or '')[0])


def key(work, author):
    s = surnames(author)
    return f'{main_title(work)}|{s[0] if s else ""}'


def _same_author(a, b):
    sa, sb = set(surnames(a)), set(surnames(b))
    return not sa or not sb or bool(sa & sb)


class Collections:
    """The pinned catalogue and the rules' collection whitelist."""

    def __init__(self, defaults, *, catalogue):
        if catalogue.get('whitelist'):
            raise ValueError('Collection whitelist entries belong in rules.json')
        self._catalog = tuple(catalogue.get('works') or [])
        self.defaults = list(defaults or [])

    def catalog(self):
        return self._catalog

    def whitelist(self):
        return [dict(entry, source='default') for entry in self.defaults]

    def kind(self, b):
        """(kind, how it was recognised) for a story collection, anthology or omnibus; (None, None) otherwise."""
        title, author = b.get('title') or '', b.get('author') or ''
        form = (b.get('form') or '').lower()
        if form: return (FORMS[form], 'the notes') if form in FORMS else (None, None)
        m = CUE.search(' '.join([title, b.get('spine_text') or '']))
        if m: return ('omnibus' if 'novel' in m.group(0).lower() else 'story'), f'"{m.group(0).lower()}" in the title'
        t = main_title(title)
        if len(t) >= 4 and b.get('notes_tried'):            # only once the notes have had their say and given no form
            for w in self.catalog():
                if w['kind'] in ('story', 'anthology') and main_title(w['work']) == t and _same_author(w.get('author'), author):
                    return w['kind'], 'a collection in the price file'
        return None, None

    def whitelisted(self, b):
        """The whitelist entry that covers this book's title, or None."""
        t, author = norm(b.get('title') or ''), b.get('author') or ''
        for e in self.whitelist():
            w = main_title(e['work'])
            if w and w in t and _same_author(e.get('author'), author): return e
        return None

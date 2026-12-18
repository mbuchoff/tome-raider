"""Match feedback on the legacy archive for migration verification."""
from shelfscan.books import _overlap, _similar


def book_key(photo, b):
    return f"{photo}:{b['shelf']}:{b['x0']}"


def books(results):
    """Every book a run read, as dict(key, photo, book, item, status, group): status is 'pull' or 'lead' (also for their
    other copies), 'not_pulled', or 'skipped' for books left out silently; group is the key of the entry's first copy, which
    carries the mark buttons on the page. Old results without readings give only the listed books."""
    out = []
    for pi, ph in enumerate(results.get('photos') or [], 1):
        listed = {}
        for status in ('pull', 'lead'):
            for x in ph.get(status + 's') or []:
                for c in [x] + (x.get('copies') or []):
                    listed[book_key(pi, c['book'])] = dict(book=c['book'], item=c, status=status, group=book_key(pi, x['book']))
        for x in ph.get('not_pulled') or []:
            listed.setdefault(book_key(pi, x['book']), dict(book=x['book'], item=x, status='not_pulled', group=book_key(pi, x['book'])))
        for b in ph.get('readings') or []:
            k = book_key(pi, b)
            if k not in listed: listed[k] = dict(book=b, item=None, status='skipped', group=k)
        out += [dict(v, key=k, photo=pi) for k, v in listed.items()]
    return out


def match(marks, candidates):
    """{mark id -> book key}: same photo, same or neighbouring shelf, boxes overlapping by half the narrower box across and a
    third of the shorter one down, similar titles or one unread. The best overlap wins; a book takes at most one mark."""
    pairs = []
    for mid, m in marks.items():
        mb = m.get('book') or {}
        if mb.get('x0') is None or mb.get('x1') is None: continue
        for c in candidates:
            b = c['book']
            if c['photo'] != mb.get('photo') or abs(b['shelf'] - mb.get('shelf', b['shelf'])) > 1: continue
            fx, fy = _overlap(mb, b)
            if fx >= 0.5 and fy >= 1 / 3 and _similar(mb.get('title'), b.get('title')):
                pairs.append((fx + fy + (0.5 if b['shelf'] == mb.get('shelf') else 0), mid, c['key']))
    out, taken = {}, set()
    for _, mid, k in sorted(pairs, reverse=True):
        if mid not in out and k not in taken: out[mid] = k; taken.add(k)
    return out

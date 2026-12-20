"""Checks the bookshop's rules of 28 October 2026 on the books its notes named: whole author names, books about a person,
titles with no author, first editions and later printings, one signature reminder, partial sets, and an author the notes
identify; the follow-up fixes of 29 October (given and middle names on every path, signed, first-edition and set wordings);
and that evening's: later editions, lots, partial titles, limited collections, the paperback and book-club list, and a copy's
printed years; and the checks of the page that night (facsimiles and bundles with no other sale, a year on the spine, sales
dated before the book was first published). Small made-up sales; no shop data, no Claude calls (a fake one for the dates).
usage: python tests/rules_check.py"""
import csv, os, sys, tempfile
os.environ['SHELFSCAN_HOME'] = tempfile.mkdtemp()
for k in ('AZURE_STORAGE_CONNECTION_STRING',): os.environ.pop(k, None)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
from PIL import Image
from shelfscan import reader, sale_prices, rules


def check(name, got, want=True):
    ok = got == want
    print(('ok  ' if ok else 'FAIL'), name, '' if ok else f'got {got!r}, want {want!r}')
    if not ok: check.failed = True
check.failed = False

d = tempfile.mkdtemp()
def sheet(name, head, rows):
    p = os.path.join(d, name)
    with open(p, 'w', newline='') as f: csv.writer(f).writerows([head] + rows)
    return p

core = sheet('core.csv', ['Title', 'Sale Price', 'Sale Date', 'Author'], [          # made-up sales, worded like listings
    ['Peter Rabbit, Beatrix Potter, first edition 1902', '$5,000.00', 'Jun 1, 2026', ''],
    ['Harry Potter Chamber of Secrets, Rowling, first printing', '$3,000.00', 'Jun 2, 2021', ''],
    ['Surgery of the Head and Neck by Levi Cooper Lane, 1896, first edition', '$140.00', 'Nov 1, 2023', ''],
    ['Clint Lane in Korea, Red Reeder, 1961 first edition', '$120.00', 'Aug 1, 2024', ''],
    ['Orthodoxy, G. K. Chesterton, John Lane Company, 1909 first edition', '$90.00', 'Apr 1, 2026', ''],
    ["Sinclair Lewis, It Can't Happen Here, first edition 1935", '$260.00', 'Sep 1, 2024', 'Sinclair Lewis'],
    ['Main Street, Sinclair Lewis, first edition, first printing 1920', '$240.00', 'May 1, 2026', 'Sinclair Lewis'],
    ['Huey Long, My First Days in the White House, 1935 first edition', '$190.00', 'Oct 1, 2024', ''],
    ['My First Days in the White House by Huey Long, 1st ed 1935', '$170.00', 'Oct 2, 2023', ''],
    ["Who's Who in Indian Relics no. 3, first edition", '$110.00', 'Oct 1, 2026', ''],
    ["Who's Who in Indian Relics no. 4, first edition", '$100.00', 'Mar 1, 2024', ''],
    ["Who's Who in Colored America, 1927 first edition", '$180.00', 'Feb 1, 2025', ''],
    ['German Research in World War II, Leslie Simon, 1947 first edition', '$1,000.00', 'May 1, 2021', ''],
    ['Army Air Forces in World War II set, first edition', '$250.00', 'Sep 1, 2024', ''],
    ['30th Infantry Regiment in World War II, 1947 first edition', '$180.00', 'Jul 1, 2021', ''],
    ['The Prophet, Kahlil Gibran, 1923 first edition, Knopf', '$2,500.00', 'Jan 1, 2025', ''],
    ['The Prophet by Kahlil Gibran, first edition 1923', '$1,600.00', 'Feb 1, 2025', ''],
    ['The Prophet, Kahlil Gibran, 1923, first printing', '$1,400.00', 'Mar 1, 2025', ''],
    ['Ulysses, James Joyce, 1922 first edition', '$4,000.00', 'Sep 1, 2024', ''],
    ['Ulysses by James Joyce, first American edition 1934', '$1,800.00', 'Jan 1, 2024', ''],
    ["The Pilgrim's Progress, John Bunyan, 1760, calf", '$500.00', 'Jun 1, 2026', ''],
    ["John Bunyan, The Pilgrim's Progress, 1766", '$200.00', 'Sep 1, 2026', ''],
    ['The Second World War, Winston Churchill, 6 volume set, first editions', '$400.00', 'Sep 1, 2024', ''],
    ['Winston Churchill, The Second World War, all first editions 1948-54', '$800.00', 'Feb 1, 2026', ''],
    ["A Brief History of Children's Literature by Brian Doyle 1968", '$90.00', 'Jan 2, 2025', ''],
    ['The Ring and the Book, Robert Browning, first edition, first printing', '$200.00', 'Aug 1, 2026', ''],
    ['The Iliad, Homer, Franklin Library, leather', '$180.00', 'Feb 1, 2026', ''],
])
easton = sheet('easton.csv', ['Title', 'Condition', 'Signed', 'Publisher', 'Sold Price', 'Sale Date'], [
    ['Fahrenheit 451 Ray Bradbury Easton Press 1990', 'Used', 'No', 'Easton Press', '$120.00', 'Apr 24, 2026'],
    ['Fahrenheit 451 Ray Bradbury Easton Press Collector Edition', 'Used', 'No', 'Easton Press', '$125.00', 'Apr 18, 2024'],
    ['Fahrenheit 451 Ray Bradbury Easton Press', 'Used', 'No', 'Easton Press', '$130.00', 'Mar 3, 2026'],
    ['Fahrenheit 451 by Ray Bradbury SIGNED EDITION Easton Press', 'Used', 'Yes', 'Easton Press', '$300.00', 'Dec 16, 2025'],
    ['Fahrenheit 451 Ray Bradbury Easton Press 1998', 'Used', 'Yes', 'Easton Press', '$330.00', 'Aug 12, 2024'],
    ['Fahrenheit 451 signed by Ray Bradbury Easton Press with COA', 'Like New', 'Yes', 'Easton Press', '$360.00', 'Jun 17, 2026'],
])
ref = sale_prices.SalePrices(price_files=[core, easton])


def book(title, author='', **kw):
    b = dict(shelf=1, pos=1, x0=0, x1=10, y0=0, y1=100, title=title, author=author, imprint='', format='hardcover', look='old',
             marks='', spine_text=f'{title} / {author}', appearance='', legibility='clear', confidence=0.9)
    b.update(kw)
    return b

# whole author names
check('"Potter?" alone values nothing by any Potter', ref.author_comps('Potter?'), [])
check('"Charles Lane" finds no Cooper, Clint or John Lane', ref.author_comps('Charles Lane?'), [])
a = rules.assess(book('Istar of Babylon', 'Potter?', look='antique'), 'extreme', ref, 0)
check('Istar of Babylon: no value from Beatrix Potter or Harry Potter', (a['value'], a['basis']), (None, ''))
check('Matching author names keeps T. Harry Williams and Tennessee Williams separate', sale_prices.same_person('Tennessee Williams', 'T. Harry Williams'), False)

# books about a person
a = rules.assess(book('Sinclair Lewis', 'Mark Schorer', imprint='McGraw-Hill'), 'cheap', ref, 50)
check("Schorer's Sinclair Lewis: not valued from Lewis's novels", (a['decision'] == 'pull', a['value']), (False, None))
check('and says why', any(s.startswith('about Sinclair Lewis') for s in a['signals']))
a = rules.assess(book('Huey Long', 'T. Harry Williams', imprint='Alfred A. Knopf'), 'cheap', ref, 50)
check("without notes, Huey Long's title still finds his memoir (the notes are the catch)", a['value'] is not None)
a = rules.assess(book('Huey Long', 'T. Harry Williams', imprint='Alfred A. Knopf', notes={'about': 'Huey Long', 'confidence': 'high'}), 'cheap', ref, 50)
check('with the notes saying who it is about, no value from his memoir', a['value'], None)

# titles with no author
check("Who's Who in Children's Books finds no Who's Who in Indian Relics", ref.comps('', "Who's Who in Children's Books", old=True)[0], [])
check('World War II finds nothing on its words alone', ref.comps('', 'World War II', old=True)[0], [])
a = rules.assess(book("Who's Who in Children's Books", '', notes={'author': 'Brian Doyle', 'confidence': 'high'}), 'cheap', ref, 50)
check('an author the notes identify is used, and said', (a.get('identified'), any('identified by the notes as Brian Doyle' in s for s in a['signals'])),
      ('Brian Doyle', True))

# first editions and later printings
a = rules.assess(book('The Prophet', 'Kahlil Gibran', imprint='Knopf'), 'cheap', ref, 50)
check('The Prophet, no sign of the 1923 first: not valued from $1,400-$2,500 firsts', (a['value'], a['decision'] == 'pull'), (None, False))
a = rules.assess(book('The Prophet', 'Kahlil Gibran', imprint='Knopf', marks='first edition stated', look='old'), 'cheap', ref, 50)
check('marked first edition on the copy: valued from them', a['value'] is not None and a['value'] >= 1000)
cheap = sale_prices.SalePrices(price_files=[sheet('prophet.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['The Prophet, Kahlil Gibran, 1923 first edition, Knopf', '$2,500.00', 'Jan 1, 2025'],
    ['The Prophet, Kahlil Gibran, first edition 1923 later printing', '$120.00', 'Feb 1, 2025'],
    ['The Prophet, Kahlil Gibran, first edition, 1931 printing', '$90.00', 'Mar 1, 2025'],
    ['The Prophet, Kahlil Gibran, Knopf 1940', '$60.00', 'Apr 1, 2025']])])
a = rules.assess(book('The Prophet', 'Kahlil Gibran', imprint='Knopf'), 'cheap', cheap, 50)
check('each $500+ first-edition sale is left out, even when cheaper "first edition" listings keep the median low',
      ([h['price'] for h in a['comps']], a['value']), ([120.0, 90.0, 60.0], 90.0))
ulysses = dict(imprint='Modern Library', notes={'first': '1922, Shakespeare and Company, Paris; US: Random House, 1934', 'confidence': 'high'})
a = rules.assess(book('Ulysses', 'James Joyce', **ulysses), 'cheap', ref, 50)
check('a Modern Library Ulysses: no value from the 1922 and 1934 firsts', a['value'], None)
a = rules.assess(book("The Pilgrim's Progress", 'John Bunyan', look='old'), 'cheap', ref, 50)
check("an old Pilgrim's Progress: no value from 1760s sales", (a['value'], a['decision'] == 'pull'), (None, False))
a = rules.assess(book("The Pilgrim's Progress", 'John Bunyan', look='antique'), 'rare', ref, 75)
check('an antique copy may be an 18th-century one: valued from those sales', a['value'], 350.0)
a = rules.assess(book("The Pilgrim's Progress", 'John Bunyan', spine_text="The Pilgrim's Progress / John Bunyan / 1950"), 'rare', ref, 75)
check('a quality hardcover dated 1950 is no 1760 edition: a lead to check, said once', (a['decision'], a['value'], sum('check whether this is one' in c for c in a['checks'])),
      ('lead', None, 1))
a = rules.assess(book("The Pilgrim's Progress", 'John Bunyan', look='antique', format='paperback'), 'rare', ref, 75)
check('never a paperback', a['decision'] in ('lead', 'pull'), False)

a = rules.assess(book('The Ring and the Book', 'Browning', imprint='?', notes={'first': '1868-69, Smith, Elder, London, 4 vols.', 'author': 'Robert Browning',
                 'confidence': 'high'}), 'cheap', ref, 50)
check("an undated first edition takes the notes' year: no 1868 value for an old copy", (a['value'], a['decision'] == 'pull'), (None, False))
check('a lone surname is replaced by the author the notes identify', a.get('identified'), 'Robert Browning')
a = rules.assess(book('The Iliad', 'Homer', imprint='Franklin Library', look='modern', notes={'author': 'Richmond Lattimore', 'confidence': 'high'}), 'cheap', ref, 50)
check('but a single-name author like Homer is never replaced by a translator', (a.get('identified'), a['value']), (None, 180.0))

a = rules.assess(book('World War II?', '?', notes={'author': '', 'confidence': 'low'}), 'cheap', ref, 50)
check('an author read as "?" alone is no name, and no crash', a['decision'] in ('skip', 'not pulled'))

# one signature reminder, from the signed sales
a = rules.assess(book('Fahrenheit 451', 'Ray Bradbury', imprint='Easton Press', look='modern'), 'cheap', ref, 50)
check('an Easton copy: valued from unsigned Easton sales', a['value'], 125.0)
check('and one signature line with the signed median', [c for c in a['checks'] if 'signature' in c],
      ['Check for a signature: signed copies sold for a median of $330'])
check('and no generic signature text', [q for q in a['quick'] if 'sign' in q.lower()], [])
a = rules.assess(book('Fahrenheit 451', 'Ray Bradbury', imprint='Easton Press', look='modern', marks='signed'), 'cheap', ref, 50)
check('a copy marked signed gets no reminder', [c for c in a['checks'] if 'signature' in c], [])

# partial sets
a = rules.assess(book('The Second World War', 'Winston S. Churchill', look='old'), 'cheap', ref, 50)
check('two volumes of Churchill: still a pull', a['decision'], 'pull')
check('with the set note, from sets of its own edition (the $800 set of first editions needs a sign of one on the copy)',
      [c for c in a['checks'] if 'partial set' in c], ['Complete sets sold for a median of $400; a partial set is worth much less'])

# whole names on the title path, middle names and initials (made-up authors and titles)
names = sale_prices.SalePrices(price_files=[sheet('names.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['The Quiet Orchard by Jane Smith, 1950 first edition', '$300.00', 'Jun 1, 2025'],
    ['The Quiet Orchard, John Smith, 1950', '$80.00', 'Jul 1, 2025'],
    ['The Quiet Orchard, Smith, 1951, cloth', '$60.00', 'Aug 1, 2025'],
    ['Lanterns of the Bayou, Tennessee Williams, 1958', '$400.00', 'Mar 1, 2025'],
    ['Letters Home by John Paul Adams, 1940', '$500.00', 'Jan 1, 2025'],
    ['Letters Home by John Quincy Adams, 1940', '$90.00', 'Feb 1, 2025'],
    ['Letters Home by John Q. Adams 1941', '$70.00', 'Mar 1, 2025'],
    ['Harbor Songs, Christopher Tolkien, 1960', '$150.00', 'Apr 1, 2025'],
    ['Harbor Songs, J.R.R. Tolkien, 1960', '$95.00', 'May 1, 2025'],
    ['Night Garden by Steven Kingsford, 1977 first edition', '$170.00', 'Jun 1, 2025']])])
hits = names.comps('John Smith', 'The Quiet Orchard')[0]
check("John Smith's copy: no value from Jane Smith's same-title sale, but the surname alone still counts",
      sorted(h['price'] for h in hits), [60.0, 80.0])
check("T. Harry Williams's copy: no value from Tennessee Williams's same-title sale", names.comps('T. Harry Williams', 'Lanterns of the Bayou')[0], [])
check('John Quincy Adams: not John Paul Adams, but John Q. Adams', sorted(h['price'] for h in names.comps('John Quincy Adams', 'Letters Home')[0]), [70.0, 90.0])
check('J. R. R. Tolkien: not Christopher Tolkien', [h['price'] for h in names.comps('J. R. R. Tolkien', 'Harbor Songs')[0]], [95.0])
check('nor in the author-wide sales', [h['price'] for h in names.author_comps('John Quincy Adams')], [90.0, 70.0])
check("a seller's spelling still counts (Steven for Stephen)", [h['price'] for h in names.comps('Stephen Kingsford', 'Night Garden')[0]], [170.0])
check('C. S. Lewis is not Sinclair Lewis', names.names_fit('C. S. Lewis', 'mere words, sinclair lewis, 1930'), False)
check('a title word before the surname is no given name ("Emma Austen")', names.names_fit('Jane Austen', 'emma austen 1816', 'Emma'), True)

# signed wording, first-edition wording and set listings
check('"with Signature" is a signed sale', rules.is_signed({'title': 'Some Novel 1953 First Print with Signature'}))
check('"Single Signature" (a binding term) is not', rules.is_signed({'title': 'Some Novel 1957 First State Single Signature'}), False)
check('first-edition wordings', [bool(rules.FIRST_EDITION_SALE.search(t)) for t in
      ('First Retail Edition, First Print', 'First UK Retail Edition', '1st Print 1984', 'First US Printing', 'Second Printing 1960')],
      [True, True, True, True, False])
retail = sale_prices.SalePrices(price_files=[sheet('retail.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Glass Harbor, Ray Bradbury, 1953 First Retail Edition, First Print', '$700.00', 'Jan 1, 2025'],
    ['Glass Harbor, Ray Bradbury, 1960s printing', '$40.00', 'Feb 1, 2025']])])
a = rules.assess(book('Glass Harbor', 'Ray Bradbury', look='old'), 'cheap', retail, 30)
check('a $700 "First Retail Edition" sale is no value for an unmarked copy', a['value'], 40.0)
check('set wordings', [bool(rules.SET_LISTING.search(t)) for t in
      ('The Long War in 6 first edition volumes', 'Border Trilogy, first editions', 'Franklin Library Signed First Editions', 'Some Novel, first edition',
       'Some Novel, First Editions Library facsimile')],
      [True, True, False, False, False])
sets = sale_prices.SalePrices(price_files=[sheet('sets.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['A Set of Nine, Joseph Conrad, 1908 first edition', '$300.00', 'Jan 1, 2025']])])
a = rules.assess(book('A Set of Nine', 'Joseph Conrad', look='antique'), 'rare', sets, 75)
check('a title with "set" in it is one book, not a partial set', (a['value'], [c for c in a['checks'] if 'partial set' in c]), (300.0, []))

multi = sale_prices.SalePrices(price_files=[sheet('multi.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['The Long Winter War, Hugh Marsh, Complete First Edition 1931-1936', '$400.00', 'Jan 1, 2025'],
    ['The Long Winter War, Hugh Marsh, volume 2, first edition 1932', '$40.00', 'Feb 1, 2025']])])
war = dict(look='old', notes={'first': 'Four vols, London: Harrap, 1931-36.', 'confidence': 'high'})
a = rules.assess(book('The Long Winter War', 'Hugh Marsh', **war), 'cheap', multi, 30)
check('a work first published in several volumes: "Complete ... 1931-1936" is a set', a['value'], 40.0)
check('a range alone dates one book otherwise', bool(rules.SET_LISTING.search('The Hobbit, first edition 1937-1966')), False)
check('"Harpers" on the spine is Harper & Brothers in the notes', rules.same_imprint('Harpers', {'first': '1904, Harper & Brothers, London'}), True)

# specialty publishers: a Modern Library or Folio copy is valued only from its publisher's sales, an ordinary copy from neither
houses = sale_prices.SalePrices(price_files=[sheet('houses.csv', ['Title', 'Sale Price', 'Sale Date', 'Publisher'], [
    ['Quiet Meridian, Ada Wexford, Modern Library 1950', '$40.00', 'Jan 1, 2025', ''],
    ['Quiet Meridian, Ada Wexford, Modern Library', '$50.00', 'Feb 1, 2025', ''],
    ['Quiet Meridian by Ada Wexford, illustrated, slipcase', '$150.00', 'Mar 1, 2025', 'Folio Society'],
    ['Quiet Meridian, Ada Wexford, 1951 Knopf', '$90.00', 'Apr 1, 2025', ''],
    ['Quiet Meridian, Ada Wexford, Knopf 1952', '$110.00', 'May 1, 2025', ''],
    ['Long Thaw, Ada Wexford, Modern Library 1st edition 1934', '$75.00', 'Jun 1, 2025', '']])])
a = rules.assess(book('Quiet Meridian', 'Ada Wexford', imprint='Modern Library', look='old'), 'cheap', houses, 30)
check('a Modern Library copy: only Modern Library sales', a['value'], 45.0)
a = rules.assess(book('Quiet Meridian', 'Ada Wexford', imprint='?', look='old', foot={'foot_text': 'GIANT / G 41', 'imprint': 'Giant'}), 'cheap', houses, 30)
check('a Modern Library Giant known by its foot: the same', a['value'], 45.0)
a = rules.assess(book('Quiet Meridian', 'Ada Wexford', imprint='', look='old', foot={'logo': 'gold circular emblem', 'imprint': 'Easton Press'}), 'cheap', houses, 30)
check("a foot's guess from an emblem, with no publisher read as text, doesn't make it a publisher's copy", a['value'], 100.0)
a = rules.assess(book('Quiet Meridian', 'Ada Wexford', imprint='The Folio Society', look='modern'), 'cheap', houses, 30)
check('a Folio copy: its Folio sale, which the Publisher column names', a['value'], 150.0)
a = rules.assess(book('Quiet Meridian', 'Ada Wexford', imprint='Knopf', look='old'), 'cheap', houses, 30)
check('an ordinary copy: neither publisher\'s sales', a['value'], 100.0)
a = rules.assess(book('Long Thaw', 'Ada Wexford', imprint='Modern Library', look='old', notes={'first': '1921, Harrap, London', 'confidence': 'high'}), 'cheap', houses, 30)
check("a Modern Library \"1st edition\" is Modern Library's first printing, not the work's first from another publisher", a['value'], 75.0)

# a book first published well after the latest year in its author's sales: no value from the author's other books
late = sale_prices.SalePrices(price_files=[sheet('late.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Copper Moon by Hollis Prentiss, 1895 first edition', '$200.00', 'Jan 1, 2025'], ['Glass Tide, Hollis Prentiss, 1902', '$180.00', 'Feb 1, 2025'],
    ['Hollis Prentiss, The Iron Orchard, 1910', '$220.00', 'Mar 1, 2025']])])
def prentiss(first): return book('Late Harvest', 'Hollis Prentiss', notes={'first': f'{first}, Harrap, London', 'confidence': 'high'})
check('off unless rules.json sets late_book_years', (late.rules.get('late_book_years'), rules.assess(prentiss(1933), 'extreme', late, 0)['basis']),
      (None, "this author's other books (a rough guide)"))
late.rules['late_book_years'] = 10
a = rules.assess(prentiss(1933), 'extreme', late, 0)
check('on: a book first published 23 years after the latest year in the sales gets no rough value', (a['value'], a['decision']), (None, 'skip'))
check('and says why', any('23 years after the latest year' in x for x in a['signals']))
check('one within the years still does', rules.assess(prentiss(1915), 'extreme', late, 0)['basis'], "this author's other books (a rough guide)")

# a book about someone gets no author-wide value on extremely rare and signed shelves
about = sale_prices.SalePrices(price_files=[sheet('about.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Winter Novel by Mark Schorer, 1950', '$200.00', 'Jan 1, 2025'], ['Spring Stories by Mark Schorer, 1952', '$220.00', 'Feb 1, 2025'],
    ['Autumn Essays by Mark Schorer, 1955', '$240.00', 'Mar 1, 2025'], ['Summer Poems, Mark Schorer, signed, 1956', '$600.00', 'Apr 1, 2025']])])
a = rules.assess(book('Sinclair Lewis', 'Mark Schorer', notes={'about': 'Sinclair Lewis', 'confidence': 'high'}), 'extreme', about, 0)
check("about someone, on an extremely rare shelf: no rough value from the author's other books", (a['value'], a['basis']), (None, ''))
a = rules.assess(book('Sinclair Lewis', 'Mark Schorer', notes={'about': 'Sinclair Lewis', 'confidence': 'high'}), 'signed', about, 0)
check("nor, on a signed shelf, from the author's other signed books", (a['value'], a['basis']), (None, ''))
a = rules.assess(book('Harvest Moon', 'Mark Schorer'), 'extreme', about, 0)
check('a book of his own still gets the rough value', a['basis'], "this author's other books (a rough guide)")

# a title on its own: two sales must share a word besides the title's, and one sale won't value a trimmed title
alone = sale_prices.SalePrices(price_files=[sheet('alone.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Lighthouse Keepers, Hollis Prentiss, 1931', '$150.00', 'Jan 1, 1965'],
    ['Lighthouse Keepers of Maine, Ada Wexford, 1902', '$150.00', 'Feb 1, 1966'],
    ['Copper Weathervanes, Orrin Blake, 1910', '$120.00', 'Jan 1, 1966'],
    ['Copper Weathervanes by Orrin Blake, 1910', '$140.00', 'Feb 1, 1966'],
    ['The Velvet Orchard, 1888', '$90.00', 'Mar 1, 1966']])])
check('two unrelated sales of a short title found on its own: nothing', alone.comps('', 'Lighthouse Keepers', old=True)[0], [])
check('two sales naming the same author: found', len(alone.comps('', 'Copper Weathervanes', old=True)[0]), 2)
check("one sale won't value a trimmed title (The Velvet Orchard Stories, as The Velvet Orchard)", alone.comps('', 'The Velvet Orchard Stories', old=True)[0], [])
check('but does value the whole title', len(alone.comps('', 'The Velvet Orchard', old=True)[0]), 1)

# the notes say nothing about signed copies
a = rules.assess(book('Fahrenheit 451', 'Ray Bradbury', look='modern', notes={'first': '1953, Ballantine; also 200 signed copies in asbestos.',
                 'points': 'Price $1.50 on the jacket. A limited issue was signed by the author.', 'confidence': 'high'}), 'cheap', ref, 50)
check('notes: sentences about signed copies left out', (a['notes']['first'], a['notes']['points']), ('1953, Ballantine;', 'Price $1.50 on the jacket.'))

# the 29 October evening fixes, from tracing the marks the rules still disagreed with
fixes = sale_prices.SalePrices(price_files=[sheet('fixes.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ["Orrin Blake / The Tin Lantern; Harbor Nights; Low Tide 1st Edition 1922", '$150.00', 'Jan 1, 2025'],
    ['Orrin Blake, The Tin Lantern, 1930s printing', '$40.00', 'Feb 1, 2025'],
    ['4 FRANKLIN LIBRARY LEATHER Paine RIGHTS OF MAN Hollis Prentiss Collected Plays SEA WOLF', '$90.00', 'Mar 1, 2025'],
    ['A Little Boy Was Painting, Ada Wexford 1932 first edition', '$300.00', 'Apr 1, 2025'],
    ['A Little Boy Was Painting by Ada Wexford, 1932', '$110.00', 'May 1, 2025']])])
a = rules.assess(book('The Tin Lantern', 'Orrin Blake', spine_text='Orrin Blake / The Tin Lantern / 6th Edition', look='old'), 'cheap', fixes, 30)
check('a spine that says "6th Edition": no value from a first-edition sale', [h['price'] for h in a['comps']], [40.0])
check('and says why', any('the spine says 6th Edition' in s for s in a['signals']))
a = rules.assess(book('Collected Plays', 'Hollis Prentiss', imprint='The Franklin Library', marks='leather'), 'cheap', fixes, 30)
check('a lot of four Franklin Library books values none of them', (a['value'], a['comps']), (None, []))
check('"…a Little Boy", read in part: nothing on its two words', fixes.comps('?', '…a Little Boy', old=True)[0], [])
check('the whole title still finds its sales', len(fixes.comps('?', 'A Little Boy Was Painting', old=True)[0]), 2)
a = rules.assess(book('The Lost Stories', 'Orrin Blake', look='modern', form='story collection', marks='limited press, numbered'), 'extreme', fixes, 0)
check('a limited, numbered story collection is kept, like a fine-press one', a['reason'] != 'collection or anthology not on the whitelist')
a = rules.assess(book('The Lost Stories', 'Orrin Blake', look='modern', form='story collection'), 'extreme', fixes, 0)
check('an ordinary one is still left out', a['reason'], 'collection or anthology not on the whitelist')
check('"red-lettered" is no lettered edition', fixes.rx['collectible_marks'].search('red-lettered black spine'), None)
fel = sale_prices.SalePrices(price_files=[sheet('fel.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Harbor Nights, Hollis Prentiss, First Edition Library FEL 1931', '$160.00', 'Jan 1, 2025'],
    ['Harbor Nights by Hollis Prentiss, Grosset & Dunlap 1935', '$40.00', 'Feb 1, 2025']])])
check('a First Edition Library facsimile values no real copy', [h['price'] for h in rules.assess(book('Harbor Nights', 'Hollis Prentiss'), 'rare', fel, 30)['comps']], [40.0])
fel_only = sale_prices.SalePrices(price_files=[sheet('fel_only.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Harbor Nights, Hollis Prentiss, First Edition Library FEL 1931', '$160.00', 'Jan 1, 2025'],
    ['Low Tide, Hollis Prentiss, 1931 first edition in a FEL dust jacket', '$120.00', 'Feb 1, 2025']])])
check('not even when it is the only sale', rules.assess(book('Harbor Nights', 'Hollis Prentiss'), 'rare', fel_only, 30)['comps'], [])
check('a real first in a facsimile jacket still counts', [h['price'] for h in rules.assess(book('Low Tide', 'Hollis Prentiss'), 'rare', fel_only, 30)['comps']], [120.0])
bundles = sale_prices.SalePrices(price_files=[sheet('bundles.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Orrin Blake 3 Books The Tin Lantern Copper Weathervanes Low Tide', '$90.00', 'Jan 1, 2025'],
    ['Easton Press bundle of three: Dry Wells, The Tin Lantern, Odd Hours', '$150.00', 'Feb 1, 2025'],
    ['The Tin Lantern and Its Sequel, Orrin Blake, 2 books in 1', '$30.00', 'Mar 1, 2025']])])
a = rules.assess(book('The Tin Lantern', 'Orrin Blake'), 'cheap', bundles, 10)
check('"3 Books" or a bundle values none of its books; "2 books in 1" is one book', [h['price'] for h in a['comps']], [30.0])
check('a set of one work is no bundle: the set rules handle it', rules.several_books('The Tin Lantern, Orrin Blake, 3 books set'), False)
check('"First Edn" and a reissue\'s "First (1st) Harrow Press Edition" are first-edition wordings; a first book-club edition is not',
      [bool(rules.FIRST_EDITION_SALE.search(t)) for t in ('Low Tide, First Edn, First Issue', 'Low Tide - First ( 1st ) Harrow Press Edition 1948',
                                                          'Low Tide, First Book Club Edition')], [True, True, False])
reissue = sale_prices.SalePrices(price_files=[sheet('reissue.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Low Tide by Hollis Prentiss - First ( 1st ) Harrow Press Edition 1948', '$695.00', 'Jan 1, 2025'],
    ['Low Tide, Hollis Prentiss, 1950 printing', '$60.00', 'Feb 1, 2025']])])
a = rules.assess(book('Low Tide', 'Hollis Prentiss'), 'rare', reissue, 30)
check("so a reissue's $695 first doesn't value a copy with nothing to say it is one", [h['price'] for h in a['comps']], [60.0])

# the bookshop's paperback and book-club list: its sales value only paperbacks and book-club copies
kinds = sale_prices.SalePrices(price_files=[
    sheet('ordinary.csv', ['Title', 'Sale Price', 'Sale Date'], [['Copper Weathervanes, Orrin Blake, 1950', '$60.00', 'Jan 1, 2025']]),
    sheet('kinds.csv', ['Image Link', 'Title', 'Book Type', 'Sold Price', 'Sale Date'], [
        ['', 'Copper Weathervanes Orrin Blake Book Club Edition 1951', 'Book Club Edition', '$80.00', 'Feb 1, 2025'],
        ['', 'Copper Weathervanes Orrin Blake BCE', 'Book Club Edition', '$70.00', 'Mar 1, 2025'],
        ['', 'Copper Weathervanes, Orrin Blake, 1950', 'Book Club Edition', '$60.00', 'Jan 1, 2025'],
        ['', 'Harbor Nights Hollis Prentiss first paperback edition', 'Paperback', '$45.00', 'Apr 1, 2025']])])
a = rules.assess(book('Copper Weathervanes', 'Orrin Blake'), 'cheap', kinds, 30)
check('an ordinary copy: only the ordinary sale, never book-club ones', [h['price'] for h in a['comps']], [60.0])
check('a book-club sale that repeats an ordinary one stays in its own pool', len(kinds.comps('Orrin Blake', 'Copper Weathervanes', kind='book club')[0]), 3)
club = dict(foot={'foot_text': '', 'logo': 'bca', 'imprint': '', 'book_club': 'yes', 'reprint': ''})
a = rules.assess(book('Copper Weathervanes', 'Orrin Blake', **club), 'cheap', kinds, 30)
check('a book-club copy on the list: valued from its book-club sales', (a['decision'], a['value'], a['basis']), ('pull', 70.0, 'book-club sales of this title'))
a = rules.assess(book('The Tin Lantern', 'Orrin Blake', **club), 'cheap', fixes, 30)
check('one not on the list is left out, as before', (a['decision'], a['reason']), ('not pulled', 'book-club copy (club logo at the foot of the spine)'))
a = rules.assess(book('Harbor Nights', 'Hollis Prentiss', format='paperback', look='modern'), 'cheap', kinds, 30)
check('a paperback on the list is considered and valued from it', (a['decision'], a['value']), ('pull', 45.0))
a = rules.assess(book('Low Tide', 'Hollis Prentiss', format='paperback', look='modern'), 'cheap', kinds, 30)
check('one on neither list is skipped', a['reason'], 'paperback not on the whitelist')

# an edition's years, from its whole spine: valued from sales of those years (the bookshop: "versions will come out many years apart")
class FakeClaude:
    def ask(self, model, image, prompt, *a):
        self.prompt = prompt
        return 'n\tfrom\tto\tclues\n1\t1965\t1955\tgreen cloth, Prentice house logo\n2\t""\t""\t""\n'
fake, im = FakeClaude(), Image.new('RGB', (300, 900), 'white')
spines = [book('Harbor Nights', 'Hollis Prentiss', x0=10, x1=60, y0=50, y1=850), book('Low Tide', 'Hollis Prentiss', x0=100, x1=150, y0=50, y1=850)]
check('two spines asked about, one dated', reader.date_copies(fake, im, spines, None), 1)
check('a range read either way round, with its clues', spines[0]['printed'], {'from': 1955, 'to': 1965, 'clues': 'green cloth, Prentice house logo'})
check("one it can't tell is marked as tried", spines[1]['printed'], {})
check('the prompt says what was read from each spine', '1. Harbor Nights; Hollis Prentiss' in fake.prompt and '2. Low Tide' in fake.prompt)
years = sale_prices.SalePrices(price_files=[sheet('years.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Harbor Nights, Hollis Prentiss, 1925 first edition', '$400.00', 'Jan 1, 2025'],
    ['Harbor Nights, Hollis Prentiss, 1931', '$300.00', 'Feb 1, 2025'],
    ['Harbor Nights, Hollis Prentiss, 1958 reissue', '$40.00', 'Mar 1, 2025'],
    ['Harbor Nights, Hollis Prentiss, 1961', '$50.00', 'Apr 1, 2025']])])
check('undated, an old-looking copy counts every sale', rules.assess(book('Harbor Nights', 'Hollis Prentiss'), 'rare', years, 30)['value'], 175.0)
a = rules.assess(dict(spines[0]), 'rare', years, 30)
check('printed 1955-1965: only the 1958 and 1961 sales', [h['price'] for h in a['comps']], [50.0, 40.0])
check('and says why', any(s.startswith('looks printed 1955–1965 (green cloth, Prentice house logo), so 2 sales not dated to those years') for s in a['signals']))
vellum = sale_prices.SalePrices(price_files=[sheet('vellum.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Harbor Nights, Hollis Prentiss, 1925 first edition', '$400.00', 'Jan 1, 2025'],
    ['Harbor Nights, Hollis Prentiss, deluxe vellum edition', '$900.00', 'Feb 1, 2025']])])
a = rules.assess(dict(spines[0]), 'rare', vellum, 30)
check("its years known, an undated sale doesn't value it when the title's dated sales are all from other years", (a['value'], a['comps']), (None, []))
check('an undated sale still counts for a copy whose years are unknown', rules.assess(book('Harbor Nights', 'Hollis Prentiss'), 'rare', vellum, 30)['value'], 650.0)
a = rules.assess(book('Harbor Nights', 'Hollis Prentiss', spine_text='Harbor Nights / Prentiss / 1927'), 'rare', vellum, 30)
check('a year on the spine counts as known years too', (a['value'], [h['price'] for h in a['comps']]), (400.0, [400.0]))
check('and says why', any(s.startswith('the spine says 1927, so 1 sale not dated to those years left out') for s in a['signals']))
older = sale_prices.SalePrices(price_files=[sheet('older.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Harbor Nights, incunable leaf, printed 1497, woodcut', '$395.00', 'Jan 1, 2025']])])     # found on its title alone
check('found on the title alone', rules.assess(book('Harbor Nights', 'Hollis Prentiss', look='antique'), 'rare', older, 30)['value'], 395.0)
a = rules.assess(book('Harbor Nights', 'Hollis Prentiss', look='antique', notes={'first': '1925, Harrap, London', 'confidence': 'high'}), 'rare', older, 30)
check('but dated centuries before the book was first published, it is another book', (a['value'], a['comps']), (None, []))
check('and says why', any(s.startswith('first published 1925, so 1 sale dated long before then left out') for s in a['signals']))
check('no limitation number, span, century or year of the title is a printing date',
      [rules.listing_year(t, 'Stoke Field in 1487') for t in ('#804/1400 signed', '1478-1978 anniversary', 'Magic 1400s–1950s', 'Stoke Field in 1487, 1825')],
      [None, None, None, 1825])
a = rules.assess(book('Harbor Nights', 'Hollis Prentiss', look='unclear', spine_text='Harbor Nights / Prentiss / ISBN 0-12-345678-9'), 'rare', years, 30)
check('an ISBN on the spine: printed 1966 or later, so none of these sales', (a['value'], any('1966 or later (ISBN on the spine)' in s for s in a['signals'])), (None, True))

# signed copies (the bookshop, 8 November 2026): a signed shelf or a signed label on the spine is valued from signed sales of
# its title, else from its unsigned sales, which a signed copy always outsells; a copy not clearly signed is never pulled for
# a title that sold only signed
signed = sale_prices.SalePrices(price_files=[sheet('signed.csv', ['Title', 'Signed?', 'Sale Price', 'Sale Date'], [
    ['Copper Bay by Ada Wren, first edition 1951', 'No', '$80.00', 'Jan 1, 2025'], ['Copper Bay, Ada Wren, 1951 first edition', 'No', '$90.00', 'Feb 1, 2025'],
    ['Ada Wren / Copper Bay / first printing 1951', 'No', '$100.00', 'Mar 1, 2025'],
    ['Copper Bay SIGNED by Ada Wren 1951 first edition', 'Yes', '$400.00', 'Apr 1, 2025'], ['Copper Bay, Ada Wren, inscribed 1951', 'No', '$500.00', 'May 1, 2025'],
    ['Tin Harbor by Ada Wren, first edition 1953', 'No', '$70.00', 'Jan 2, 2025'], ['Tin Harbor, Ada Wren, 1953', 'No', '$75.00', 'Feb 2, 2025'],
    ['Ada Wren, Tin Harbor, first printing 1953', 'No', '$80.00', 'Mar 2, 2025'],
    ['Glass Orchard by Ada Wren, signed first edition 1955', 'Yes', '$300.00', 'Jan 3, 2025'], ['Glass Orchard, Ada Wren, autographed 1955', 'Yes', '$320.00', 'Feb 3, 2025'],
    ['The Sign of the Lantern by Ada Wren, first edition 1957', 'Yes', '$500.00', 'Jan 4, 2025'],
    ['Salt Road by Ivo Marsh, first edition, first printing 1960', 'No', '$150.00', 'Jan 5, 2025'], ['Salt Road, Ivo Marsh, 1960 first edition', 'No', '$160.00', 'Feb 5, 2025'],
    ['Ivo Marsh / Salt Road / true first 1960', 'No', '$170.00', 'Mar 5, 2025'],
    ['Salt Road, Ivo Marsh, signed', 'Yes', '$90.00', 'Apr 5, 2025'], ['Salt Road signed by Ivo Marsh', 'Yes', '$110.00', 'May 5, 2025']])])
check("a 'Signed?' Yes on a listing that doesn't say signed is not a signed sale (the column flags any \"sign\")",
      [rules.is_signed(r) for r in signed.prices if 'Lantern' in r['title']], [False])
check('an inscribed sale the column calls No is signed', [rules.is_signed(r) for r in signed.prices if 'inscribed' in r['title']], [True])
for marks in ('signed copy sticker', 'yellow price sticker "$150 signed"', 'signed limited edition, slipcase'):
    a = rules.assess(book('Copper Bay', 'Ada Wren', marks=marks), 'cheap', signed, 50)
    check(f'"{marks}" on a cheap shelf: valued from signed sales of the title', (a['value'], a['basis']), (450.0, 'signed copies of this title'))
a = rules.assess(book('Copper Bay', 'Ada Wren'), 'signed', signed, 0)
check('on a signed shelf: the same', (a['value'], a['basis']), (450.0, 'signed copies of this title'))
a = rules.assess(book('Salt Road', 'Ivo Marsh'), 'signed', signed, 0)
check('where signed copies of its title sold for less than unsigned ones: the unsigned value, which a signature adds to',
      (a['value'], a['basis']), (160.0, 'unsigned copies of this title; a signature adds to it'))
a = rules.assess(book('Tin Harbor', 'Ada Wren', marks='signed copy sticker'), 'cheap', signed, 50)
check('with no signed sales of its title: its unsigned sales, which a signature adds to',
      (a['value'], a['basis'], a['decision']), (75.0, 'unsigned copies of this title; a signature adds to it', 'pull'))
a = rules.assess(book('Tin Harbor', 'Ada Wren', marks='signed sticker'), 'extreme', signed, 0)
check("and not from the author's other signed books", (a['value'], a['basis']), (75.0, 'unsigned copies of this title; a signature adds to it'))
for marks in ('signed?', 'possibly signed first edition', 'appears signed copy', '"signed 1st" price label ($45) on adjacent book'):
    a = rules.assess(book('Copper Bay', 'Ada Wren', marks=marks), 'cheap', signed, 50)
    check(f'"{marks}" is not clearly signed: valued from unsigned sales, with the signature line', (a['value'], a['checks']),
          (90.0, ['Check for a signature: signed copies sold for a median of $450']))
for cat, look in (('extreme', 'modern'), ('rare', 'antique')):
    a = rules.assess(book('Glass Orchard', 'Ada Wren', look=look), cat, signed, 0 if cat == 'extreme' else 50)
    check(f'not clearly signed, on a {cat} shelf, and its title sold only signed: not pulled', (a['decision'], a['reason']),
          ('not pulled', 'this title sold for over $50 only when signed'))
a = rules.assess(book('Glass Orchard', 'Ada Wren', look='old'), 'cheap', signed, 50)
check('one with nothing else to list it is skipped as before, not added to the not-pulled list', (a['decision'], a['reason']), ('skip', 'no signal'))
a = rules.assess(book('Glass Orchard', 'Ada Wren', marks='signed sticker'), 'extreme', signed, 0)
check('signed, it is valued from them', (a['value'], a['decision']), (310.0, 'pull'))
a = rules.assess(book('Rope Ladder', 'Ada Wren', marks='signed sticker'), 'extreme', signed, 0)
check("a signed copy of a title with no sales: the lower quartile of the author's signed sales",
      (a['value'], a['basis']), (320.0, 'signed copies by this author (a rough guide)'))

# what the scan's note says a book is (scan_note): signed, not signed or a book-club copy
a = rules.assess(book('Copper Bay', 'Ada Wren', from_note='signed'), 'rare', signed, 100)
check("in a section the note calls signed: valued from signed sales, and says so", (a['value'], a['basis'], a['signals'][0]),
      (450.0, 'signed copies of this title', "signed, as the scan's note says"))
a = rules.assess(book('Copper Bay', 'Ada Wren', from_note='not signed'), 'signed', signed, 0)
check("one the note calls not signed, on a signed shelf: unsigned sales, and no signature reminder", (a['value'], a['checks']), (90.0, []))
a = rules.assess(book('Copper Bay', 'Ada Wren', from_note='not signed', marks='signed sticker'), 'extreme', signed, 0)
check('the note outranks a signed sticker', a['value'], 90.0)
pulls, leads, not_pulled, skipped = rules.evaluate([book('Rope Ladder', 'Ada Wren', from_note='signed')], lambda s: 'rare', signed,
                                                   lambda c: {'rare': 100, 'signed': None}[c])
check("a book the note calls signed is on a signed shelf: no minimum, and the author's signed sales value a title with none",
      [(x['category'], x['assessment']['value']) for x in pulls], [('signed', 320.0)])
a = rules.assess(book('Copper Weathervanes', 'Orrin Blake', from_note='book club'), 'cheap', kinds, 30)
check("one the note calls a book-club copy: valued from its book-club sales", (a['decision'], a['value'], a['basis']), ('pull', 70.0, 'book-club sales of this title'))

# a modern leatherbound copy that names no publisher (8 November 2026): most are Easton Press or Franklin Library, in one of
# several editions, so it is valued only from the sales whose listing photos show its edition (edition_check)
photo = 'https://i.ebayimg.com/images/g/{}/s-l1600.jpg'
leather = sale_prices.SalePrices(price_files=[sheet('leather.csv', ['Title', 'Condition', 'Signed', 'Publisher', 'Sold Price', 'Sale Date', 'Image Link'], [
    ['The Salt Road Ada Wren Easton Press Collector Edition', 'Used', 'No', 'Easton Press', '$150.00', 'Apr 1, 2026', photo.format('EAST1aaaaaaa')],
    ['The Salt Road Ada Wren Easton Press Deluxe Limited', 'Used', 'No', 'Easton Press', '$600.00', 'May 1, 2026', photo.format('EAST2bbbbbbb')],
    ['The Salt Road Ada Wren Franklin Library leather', 'Used', 'No', 'Franklin Library', '$90.00', 'Jun 1, 2026',
     'https://i.ebayimg.com/00/s/MTAwWDEwMA==/z/FRAN1ccccccc/$_57.JPG?set_id=1'],
    ['The Salt Road by Ada Wren, Odhams Press, 1950', '', '', '', '$70.00', 'Jul 1, 2025', photo.format('ODHA1ddddddd')],
    ['Bleak House Charles Dickens Easton Press', 'Used', 'No', 'Easton Press', '$200.00', 'Mar 1, 2026', photo.format('EAST3eeeeeee')],
])])
salt = dict(look='modern', marks='leather, gilt', spine_text='The Salt Road / Ada Wren')
wants = []
pulls, leads, not_pulled, skipped = rules.evaluate([book('The Salt Road', 'Ada Wren', **salt)], lambda s: 'rare', leather, lambda c: 100, wants)
check('not dropped as a decorative reprint: listed to check, with no value until its edition is known',
      [(x['assessment']['decision'], x['assessment']['value']) for x in pulls + leads + not_pulled], [('lead', None)])
check("its title's sale photos are offered for comparing: one Easton and one Franklin, more of theirs, then another edition",
      [rules.photo_id(h) for h in wants[0][1]] if wants else None, ['EAST2bbbbbbb', 'FRAN1ccccccc', 'EAST1aaaaaaa', 'ODHA1ddddddd'])
check('and says to check it', any('check whether it is Easton Press or Franklin Library' in q for q in (leads + not_pulled + pulls)[0]['assessment']['quick']))
checked = dict(compared=[{'id': i} for i in ('EAST2bbbbbbb', 'FRAN1ccccccc', 'EAST1aaaaaaa', 'ODHA1ddddddd')], matched=['EAST1aaaaaaa'])
a = rules.assess(book('The Salt Road', 'Ada Wren', edition_check=checked, **salt), 'rare', leather, 100)
check('its photo matches the Easton collector edition: valued from that sale alone, not the deluxe one or Franklin',
      (a['decision'], a['value'], [h['price'] for h in a['comps']]), ('pull', 150.0, [150.0]))
check('and says so', any('its edition matches 1 of 4 sale photos' in s for s in a['signals']))
a = rules.assess(book('The Salt Road', 'Ada Wren', edition_check=dict(checked, matched=[]), **salt), 'rare', leather, 100)
check('no photo matches: no value, and a line to check the edition', (a['value'], any('none of 4 sale photos' in q for q in a['quick'])), (None, True))
wants = []
pulls, *_ = rules.evaluate([book('The Salt Road', 'Ada Wren', edition_check=checked, **salt)], lambda s: 'rare', leather, lambda c: 100, wants)
check('a copy already compared is not offered again', wants, [])
hint = {'publisher': 'Easton Press', 'from': 'the shelf setting'}
wants = []
pulls, *_ = rules.evaluate([book('The Salt Road', 'Ada Wren', publisher_hint=hint, **salt)], lambda s: 'rare', leather, lambda c: 100, wants)
check('on a shelf the user calls Easton Press: valued from Easton sales, with no photo comparison',
      ([x['assessment']['value'] for x in pulls], wants), ([375.0], []))
check('and says where the publisher came from', any(s == 'Easton Press, from the shelf setting' for s in pulls[0]['assessment']['signals']))
a = rules.assess(book('Bleak House', 'Charles Dickens', publisher_hint=hint, **dict(salt, spine_text='Bleak House / Charles Dickens')), 'rare', leather, 100)
check("an Easton Dickens is not dropped as a common author's ordinary copy", (a['decision'], a['value']), ('pull', 200.0))
a = rules.assess(book('The Salt Road', 'Ada Wren', edition_check=dict(checked, matched=[]), **salt), 'thrift', leather, 50)
check('on a thrift shelf too, when Easton or Franklin sold its title', a['decision'], 'lead')
a = rules.assess(book('Family Album', look='modern', marks='leather', spine_text='Family Album'), 'thrift', leather, 50)
check('but not a leather album no one sold in those editions', a['decision'] in ('lead', 'pull'), False)
for name, kw in (('an old leatherbound copy', dict(salt, look='old')), ('one whose spine names another publisher', dict(salt, imprint='Odhams Press'))):
    wants = []
    rules.evaluate([book('The Salt Road', 'Ada Wren', **kw)], lambda s: 'rare', leather, lambda c: 100, wants)
    check(f'{name} is not compared with sale photos', wants, [])

# an ordinary copy valued from first-edition sales: its spine is compared with their photos, for a line on the card; the
# value doesn't change (8 November 2026)
firsts = sale_prices.SalePrices(price_files=[sheet('firsts.csv', ['Title', 'Sale Price', 'Sale Date', 'Image Link'], [
    ['The Iron Gate, Orrin Blake, first edition 1952, Scribner', '$400.00', 'Apr 1, 2025', photo.format('FIRS1aaaaaaa')],
    ['Orrin Blake The Iron Gate 1st edition, 1st printing', '$300.00', 'May 1, 2025', photo.format('FIRS2bbbbbbb')],
    ['The Iron Gate by Orrin Blake, first edition', '$250.00', 'Jun 1, 2025', photo.format('FIRS3ccccccc')],
    ['The Iron Gate by Orrin Blake, first edition, near fine', '$200.00', 'Jul 1, 2025', photo.format('FIRS4ddddddd')],
    ['The Iron Gate Orrin Blake First Edition Library facsimile, slipcase', '$60.00', 'Aug 1, 2025', photo.format('FELX1eeeeeee')],
    ['The Iron Gate, Orrin Blake, 1970 reprint', '$20.00', 'Sep 1, 2025', photo.format('LATE1fffffff')],
])])
gate = dict(look='old', spine_text='The Iron Gate / Orrin Blake / Scribner', imprint='Scribner')
want_firsts = []
pulls, *_ = rules.evaluate([book('The Iron Gate', 'Orrin Blake', marks='first edition', **gate)], lambda s: 'rare', firsts, lambda c: 100, firsts=want_firsts)
check('a copy valued from first-edition sales is offered for comparing', [(k, rules.photo_id(h)) for k, h in want_firsts[0][1]] if want_firsts else None,
      [('first', 'FIRS4ddddddd'), ('first', 'FIRS2bbbbbbb'), ('first', 'FIRS1aaaaaaa'), ('facsimile', 'FELX1eeeeeee'), ('later', 'LATE1fffffff')])
value = pulls[0]['assessment']['value']
def answers(*same): return {'compared': [dict(id=i, kind=k, same=a, why='green cloth, not the red jacket' if a == 'no' else 'same jacket')
                                         for (i, k), a in zip([('FIRS4ddddddd', 'first'), ('FIRS2bbbbbbb', 'first'), ('FIRS1aaaaaaa', 'first'),
                                                               ('FELX1eeeeeee', 'facsimile'), ('LATE1fffffff', 'later')], same)]}
for same, line in ((('no', 'no', 'no', 'no', 'yes'), "The spine doesn't look like the first editions in the sale photos: green cloth, not the red jacket"),
                   (('no', 'no', 'no', 'yes', 'no'), "The spine looks like a facsimile (such as the First Edition Library's) in a sale photo: same jacket"),
                   (('unsure', 'yes', 'no', 'no', 'no'), "The spine looks like a first edition's in the sale photos: check the printing"),
                   (('no', 'no', 'unsure', 'no', 'no'), None)):
    a = rules.assess(book('The Iron Gate', 'Orrin Blake', marks='first edition', first_photos=answers(*same), **gate), 'rare', firsts, 100)
    lines = [q for q in a['quick'] if q.startswith('The spine')]
    check(f"photo answers {same}: {line or 'no line'}, and the same value", (lines, a['value']), ([line] if line else [], value))
want_firsts = []
rules.evaluate([book('The Iron Gate', 'Orrin Blake', marks='first edition', first_photos=answers('no', 'no', 'no', 'no', 'no'), **gate)],
               lambda s: 'rare', firsts, lambda c: 100, firsts=want_firsts)
check('a copy already compared is not offered again', want_firsts, [])
want_firsts = []
rules.evaluate([book('The Iron Gate', 'Orrin Blake', look='modern', spine_text='The Iron Gate / Orrin Blake', marks='')], lambda s: 'thrift', firsts, lambda c: 100,
               firsts=want_firsts)
check('a copy that is not listed is not compared', want_firsts, [])

# a hardcover without its jacket, read as a paperback: titles that sell as hardcovers get a close-up of their binding (the
# bookshop, 19 November 2026: Moonraker and a UK Harry Potter, both hardcovers the app skipped as paperbacks)
bound = sale_prices.SalePrices(price_files=[sheet('bound.csv', ['Title', 'Sale Price', 'Sale Date'], [
    ['Orrin Blake The Glass Harbor 1958 first edition hardcover', '$400.00', 'Jan 1, 2025'],
    ['The Glass Harbor by Orrin Blake 1958', '$250.00', 'Feb 1, 2025'],
    ['The Salt Road, Orrin Blake, paperback', '$150.00', 'Mar 1, 2025'],
    ['The Salt Road, Orrin Blake, mass market paperback', '$140.00', 'Mar 2, 2025'],
    ['Copper Lane by Orrin Blake 1961', '$60.00', 'Apr 1, 2025']])])
def pb(title, author='Orrin Blake', **kw): return book(title, author, format='paperback', look='old', **kw)
def rare(s): return 'rare'
def bound_min(cat): return 100
glass = pb('The Glass Harbor', x0=10, x1=60, y0=50, y1=850)
picked = rules.binding_candidates([glass, pb('The Salt Road'), pb('Copper Lane'), pb('The Glass Harbor', author='')], rare, bound, bound_min)
check('only the paperback whose title sells as a hardcover at the minimum is looked at again', [b['title'] for b in picked], ['The Glass Harbor'])
check('not on a cheap shelf', rules.binding_candidates([pb('The Glass Harbor')], lambda s: 'cheap', bound, lambda c: 50), [])
check('not a hardcover already', rules.binding_candidates([book('The Glass Harbor', 'Orrin Blake')], rare, bound, bound_min), [])
class BindingClaude:
    calls = 0
    def ask(self, model, image, prompt, *a):
        BindingClaude.calls += 1
        self.prompt = prompt
        return 'n\tbinding\tjacket\tclues\n1\thardcover\tno\tboard edges proud of the pages, printed boards\n2\tpaperback\tno\tcreased card cover\n'
salt = pb('The Salt Road', x0=100, x1=150, y0=50, y1=850)
copper = pb('Copper Lane', x0=200, x1=250, y0=50, y1=850)
fake_b = BindingClaude()
check('three spines asked about, one a hardcover', reader.check_bindings(fake_b, im, [glass, salt, copper], None), 1)
check('the hardcover is read as one now, with what was read first',
      (glass['format'], glass['binding']), ('hardcover', {'binding': 'hardcover', 'jacket': 'no', 'clues': 'board edges proud of the pages, printed boards', 'read_as': 'paperback'}))
check('a paperback stays one', (salt['format'], salt['binding']['binding']), ('paperback', 'paperback'))
check('one with no answer is marked as asked', copper['binding'], {})
check('spines already asked about are not asked again', (reader.check_bindings(fake_b, im, [glass, salt, copper], None), BindingClaude.calls), (0, 1))
check('nor picked again', rules.binding_candidates([glass, salt, copper], rare, bound, bound_min), [])
pulls, leads, *_ = rules.evaluate([glass, salt], rare, bound, bound_min)
check('as a hardcover it is valued from its sales and pulled', [(x['book']['title'], x['assessment']['value']) for x in pulls], [('The Glass Harbor', 325.0)])
sys.exit(1 if check.failed else 0)

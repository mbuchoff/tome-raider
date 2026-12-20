"""Read and reply to Tome Raider conversations directly in the paired store."""
import argparse
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from azure.core.exceptions import AzureError

from shelfscan import books, compare, conversations, flowchart, images, live, replay, repo, version
from shelfscan.store import BlobStore, Conflict, NotFound, open_store

DEFAULT_EXPORT = Path(version.HERE, 'var', 'conversations')


def _git(*args):
    return subprocess.check_output(['git', '-C', version.HERE, *args], text=True, stderr=subprocess.DEVNULL).strip()


def _emulator(store):
    urls = (urlsplit(store.container.url), urlsplit(store.tables.service.url))
    return all(url.scheme == 'http' and url.hostname in ('127.0.0.1', '::1') for url in urls)


def require_main_for_azure(store):
    if not isinstance(store, BlobStore) or _emulator(store):
        return
    try:
        remote, ref = _git('ls-remote', '--exit-code', 'origin', 'refs/heads/main').split()
        ok = ref == 'refs/heads/main' and _git('rev-parse', 'HEAD') == remote and not _git('status', '--porcelain')
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise Conflict('Could not verify origin/main. Check Git access before sending to Azure.') from exc
    if not ok:
        raise Conflict('Sending to Azure requires a clean checkout of origin/main')


def _run(store, rid):
    try:
        return repo.get_run(store, rid)
    except NotFound:
        return None


def _book_placements(store, cid, attached):
    records = books.feedback(store, cid, include=attached)
    runs = repo.list_runs(store, cid)
    sources = books.sources(store, cid, records, {run['id']: run for run in runs})
    placements = []
    for run in runs:
        mapped, _ = books.placed(store, run, records, sources)
        scans = {scan['id']: scan for scan in books.scans(store, run)} if mapped else {}
        placements.append((run, {bid: scans[sid] for bid, sid in mapped.items()}))
    return records, sources, placements


def _book(ref, linked_runs, placement):
    cid, bid = ref['capture'], ref['book']
    records, sources, placements = placement
    record = records.get((cid, bid))
    if not record:
        return dict(ref, unavailable=True)
    if bid not in sources:
        return dict(ref, unavailable=True, mark=record['mark'])
    source, source_rid = sources[bid]
    outcomes, latest = [], None
    titles = {source['title']} if source.get('title') else set()
    title, author = source['title'], source['author']
    for run, scans in placements:
        attached = run['id'] in linked_runs
        scan = scans.get(bid)
        result = dict(run=run['id'], date=run['created'], version=run['version'])
        if scan is None:
            if attached:
                outcomes.append(dict(result, unavailable=True))
            continue
        if latest and not attached:
            continue
        if scan.get('title'):
            titles.add(scan['title'])
        result.update(scan=scan['id'], outcome=scan['outcome'], value=scan.get('value'), reason=scan.get('reason'))
        if latest is None:
            latest = result
            title, author = scan['title'] or title, scan['author']
        if attached:
            outcomes.append(result)
    outcomes.extend({'run': rid, 'unavailable': True} for rid, run in sorted(linked_runs.items()) if run is None)
    return dict(ref, title=title, titles=sorted(titles), author=author, mark=record['mark'],
                source_run=source_rid, spine_scan=source['id'],
                outcomes=outcomes or ([latest] if latest else []), latest_outcome=latest)


def describe_books(store, refs):
    requested = [ref for ref in refs if ref['kind'] == 'book']
    if not requested:
        return []
    linked = {ref['id']: _run(store, ref['id']) for ref in refs if ref['kind'] == 'run'}
    attached = {}
    for ref in requested:
        attached.setdefault(ref['capture'], set()).add(ref['book'])
    placements = {cid: _book_placements(store, cid, ids) for cid, ids in attached.items()}
    return [_book(ref, linked, placements[ref['capture']]) for ref in requested]


def describe_references(store, refs, publications=None):
    resolved_books = iter(describe_books(store, refs))
    includes_flowchart = any(ref['kind'] == 'flowchart' for ref in refs)
    if includes_flowchart and publications is None:
        publications = conversations.flowchart_publications(store)
    published, available = publications if publications is not None else ({}, {})
    entries = {entry['id']: flowchart.presentation(entry) for entry in version.entries()} if includes_flowchart else {}
    result = []
    for ref in refs:
        if ref['kind'] == 'book':
            result.append(next(resolved_books))
        elif ref['kind'] == 'run':
            run = _run(store, ref['id'])
            result.append(dict(ref, run=run) if run else dict(ref, unavailable=True))
        else:
            key = ref['id']
            candidate = available.get(key)
            release = published.get(key) or entries.get(key)
            result.append(dict(ref, candidate=candidate) if candidate else
                          dict(ref, release=release) if release else dict(ref, unavailable=True))
    return result


def _photos_and_steps(store, run, scan, folder, *, photos, steps):
    cid, rid = run['capture_id'], run['id']
    capture = repo.load_capture(store, cid)
    if photos:
        if scan:
            index = scan['photo']
            photo = capture['photos'][index - 1]
            raw = repo.get_photo(store, cid, photo['file'])
            image = images.load(BytesIO(raw))
            folder.joinpath(f'shelf-{index}.jpg').write_bytes(images.jpeg(image))
            if all(coordinate is not None for coordinate in scan['box']):
                folder.joinpath(f"spine-{scan['id']}.jpg").write_bytes(images.jpeg(image.crop(scan['box'])))
        else:
            for index, photo in enumerate(capture['photos'], 1):
                raw = repo.get_photo(store, cid, photo['file'])
                folder.joinpath(f'shelf-{index}.jpg').write_bytes(images.jpeg(images.load(BytesIO(raw))))
    if steps:
        try:
            paths = store.get_json(repo.paths_key(cid, rid))[0]
        except NotFound:
            paths = {}
        scans = [scan] if scan else list(books.scans(store, run))
        results = repo.load_results(store, cid, rid) or {}
        observed = {row['file']: row for row in results.get('photos', [])}
        output = {}
        entry = next((entry for entry in version.entries() if entry['id'] == run['version']), None)
        for row in scans:
            if not entry:
                output[row['id']] = paths.get('spine_scans', {}).get(row['id'])
                continue
            photo = capture['photos'][row['photo'] - 1]
            chart, visits = flowchart.present(run, row, observed.get(photo['file'], {}), paths)
            output[row['id']] = dict(flowchart=chart['id'], visits=visits)
        folder.joinpath('steps.json').write_text(json.dumps(output, indent=2, ensure_ascii=False))


def _private_export(store, cid, refs, folder, *, photos, steps, run_books):
    root = folder / cid
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        staged = Path(scratch, 'copy')
        staged.mkdir()
        staged.joinpath('.tome-raider-export').write_text(store.identity)
        selections = set()
        failures = []
        for ref in refs:
            if ref.get('unavailable') or ref['kind'] == 'flowchart':
                continue
            if ref['kind'] == 'run':
                selections.add((ref['id'], None))
            else:
                selections.add((ref['source_run'], ref['spine_scan']))
                for outcome in ref['outcomes']:
                    if not outcome.get('unavailable'):
                        selections.add((outcome['run'], outcome['scan']))
                if latest := ref.get('latest_outcome'):
                    selections.add((latest['run'], latest['scan']))
        for rid, sid in sorted(selections, key=lambda item: (item[0], item[1] or '')):
            run = _run(store, rid)
            if not run:
                continue
            scans = list(books.scans(store, run))
            scan = next((row for row in scans if row['id'] == sid), None)
            destination = staged / (rid if not sid else f'{rid}-{sid}')
            destination.mkdir()
            try:
                _photos_and_steps(store, run, scan, destination, photos=photos, steps=steps)
                if run_books:
                    fields = ('id', 'title', 'author', 'photo', 'outcome', 'value', 'reason')
                    destination.joinpath('books.json').write_text(json.dumps([
                        {key: row.get(key) for key in fields} for row in scans
                    ], indent=2, ensure_ascii=False))
            except (NotFound, OSError):
                failures.append({'run': rid, 'spine_scan': sid, 'error': 'Saved material is unavailable'})
        conversations.conversation(store, cid)
        if root.exists():
            if not owns_export(root, store):
                raise Conflict('Choose a private folder for this conversation export')
            previous = Path(scratch, 'previous')
            root.rename(previous)
            try:
                staged.rename(root)
            except OSError:
                previous.rename(root)
                raise
        else:
            staged.rename(root)
    return {'directory': str(root.resolve()), 'unavailable': failures}


def owns_export(directory, store):
    marker = directory / '.tome-raider-export'
    return (directory.is_dir() and not directory.is_symlink() and marker.is_file()
            and not marker.is_symlink() and marker.read_bytes() == store.identity.encode())


def remove_deleted_exports(store, folder):
    if not folder.is_dir():
        return
    for directory in folder.iterdir():
        if repo.valid_id(directory.name) and owns_export(directory, store):
            try:
                conversations.conversation(store, directory.name)
            except NotFound:
                shutil.rmtree(directory)



def _latest_release(store, releases=None):
    if releases is None:
        releases = replay.released_publications(store)
    if not releases:
        return flowchart.presentation(version.current())
    latest = max(releases.values(), key=lambda row: version.label_order(row['label']))
    entry = next((entry for entry in version.entries() if entry['id'] == latest['version']), None)
    if entry:
        return dict(flowchart.presentation(entry), label=latest['label'])
    return {'id': latest['version'], 'label': latest['label'], 'flowchart': latest.get('flowchart')}

def preview(store, cid, after, text, add, drop):
    plan = conversations.reply_plan(store, cid, after, text, add, drop)
    refs = plan.references()
    attached = {ref['id'] for ref in refs if ref['kind'] == 'flowchart'}
    publications = plan.publications
    if publications is None and attached:
        publications = conversations.flowchart_publications(store)
    releases, candidates = publications if publications is not None else (None, {})
    latest = _latest_release(store, releases)
    scope = compare.Scope(store)
    latest_side = compare.Side(scope, latest['id'])
    unscored = []
    for ref in refs:
        if ref['kind'] == 'book':
            result, gap = latest_side.book(ref['capture'], ref['book'])
            if gap or not result:
                unscored.append(ref)
    unscored = describe_references(store, unscored)
    scores = []
    for name in sorted({row['candidate'] for key, row in candidates.items() if key in attached}):
        key = replay.candidate_key(name)
        try:
            side = compare.Side(scope, key, draw=True)
        except NotFound:
            continue
        candidate = side.metadata
        if candidate.get('version') not in attached or not candidate.get('chart'):
            continue
        score, _, _, _ = compare.marked_comparison(scope, latest_side, side)
        ref_key = f"flowchart:{candidate['version']}"
        others = []
        for other, _, _ in store.tables.rows('references', row_key=ref_key, columns=()):
            if other == cid:
                continue
            try:
                others.append(dict(conversations.conversation(store, other), id=other))
            except NotFound:
                continue
        scores.append({'candidate': name, 'version': candidate['version'], 'made': candidate['made'],
                       'started_from': candidate.get('started_from'), 'score': score,
                       'other_conversations': others})
    return dict(id=cid, title=plan.conversation['title'], sent=False, text=plan.text, after=after, references=refs,
                latest=latest['id'], candidates=scores, unscored_books=unscored)


def _command(store, args):
    if args.operation in (None, 'list'):
        rows = conversations.list_rows(store)
        if not getattr(args, 'all', False) and not args.all_rows:
            rows = [row for row in rows if row['status'] == 'open' and row['last_from'] == 'sme']
        return {'conversations': rows}
    if args.operation == 'show':
        row = conversations.detail(store, args.id, at=args.at, after=args.after)
        row['id'] = args.id
        publications = (conversations.flowchart_publications(store)
                        if any(ref['kind'] == 'flowchart' for ref in row['references']) else None)
        row['references'] = describe_references(store, row['references'], publications)
        row['latest'] = _latest_release(store, publications[0] if publications is not None else None)
        if args.photos or args.steps or args.books:
            row['files'] = _private_export(store, args.id, row['references'], args.files,
                                            photos=args.photos, steps=args.steps, run_books=args.books)
        return row
    if args.send:
        at, refs = conversations.reply(store, args.id, args.after, args.text, args.candidate, args.drop)
        delivered = live.notify(args.id)
        return dict(id=args.id, sent=True, at=at, references=refs, notified=delivered,
                    **({} if delivered else {'warning': 'Reply saved. Open pages may show it on their next refresh.'}))
    return preview(store, args.id, args.after, args.text, args.candidate, args.drop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--local')
    target.add_argument('--azure', action='store_true')
    parser.add_argument('--files', type=Path, default=DEFAULT_EXPORT, help='Private folder for requested material')
    parser.add_argument('--all', dest='all_rows', action='store_true', help='List closed and answered conversations too')
    sub = parser.add_subparsers(dest='operation')
    ls = sub.add_parser('list', help='List conversations waiting for the agent')
    ls.add_argument('--all', action='store_true')
    show = sub.add_parser('show', help='Read a conversation and its references')
    show.add_argument('id')
    times = show.add_mutually_exclusive_group()
    times.add_argument('--at')
    times.add_argument('--after')
    show.add_argument('--photos', action='store_true')
    show.add_argument('--steps', action='store_true')
    show.add_argument('--books', action='store_true')
    reply = sub.add_parser('reply', help='Preview an answer, or save it with --send', allow_abbrev=False)
    reply.add_argument('id')
    reply.add_argument('--after', required=True)
    reply.add_argument('--text', required=True)
    reply.add_argument('--candidate', action='append', default=[])
    reply.add_argument('--drop', action='append', default=[])
    reply.add_argument('--send', action='store_true')
    args = parser.parse_args()
    if args.azure and not os.environ.get('AZURE_STORAGE_CONNECTION_STRING'):
        parser.error('--azure requires AZURE_STORAGE_CONNECTION_STRING')
    os.umask(0o077)
    store = open_store(args.local)
    if args.operation == 'reply' and args.send:
        try:
            require_main_for_azure(store)
        except Conflict as exc:
            print(json.dumps({'error': str(exc), 'sent': False}))
            return 1
    try:
        remove_deleted_exports(store, args.files)
        result = _command(store, args)
    except (Conflict, NotFound, ValueError) as exc:
        result = {'error': str(exc)}
        if args.operation == 'reply':
            result['sent'] = False
            if args.candidate:
                try:
                    _, active = conversations.flowchart_publications(store)
                    published = {row['candidate'] for row in active.values()}
                except AzureError:
                    pass
                else:
                    result['published_candidates'] = [branch for branch in args.candidate if branch in published]
        print(json.dumps(result, ensure_ascii=True))
        return 1
    except conversations.UnsentReply as exc:
        print(json.dumps({'error': str(exc), 'sent': False, 'reference_effects': exc.effects}))
        return 1
    except conversations.UnconfirmedReply as exc:
        result = {'error': str(exc), 'sent': None}
        if exc.at is not None:
            result['at'] = exc.at
        print(json.dumps(result))
        return 1
    except AzureError:
        result = {'error': 'Azure storage did not complete the request'}
        if args.operation == 'reply':
            result['sent'] = False
        print(json.dumps(result))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

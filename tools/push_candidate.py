"""Check a candidate commit against its conversation, then push that exact commit."""
import argparse
import json
from pathlib import Path
import re
import subprocess
from unicodedata import normalize
from urllib.parse import urlsplit

from shelfscan import conversations, replay, version
from shelfscan.store import BlobStore, Conflict, NotFound, open_store
from tools import public_check, talk

PUBLIC_ORIGINS = {
    'https://github.com/mbuchoff/tome-raider',
    'https://github.com/mbuchoff/tome-raider.git',
    'git@github.com:mbuchoff/tome-raider',
    'git@github.com:mbuchoff/tome-raider.git',
    'ssh://git@github.com/mbuchoff/tome-raider.git',
}


class CandidatePushRejected(Conflict):
    pass


def _git_output(*args):
    return subprocess.check_output(['git', '-C', version.HERE, *args], stderr=subprocess.DEVNULL)


def git(*args):
    return _git_output(*args).decode(errors='replace').strip()


def _words(text):
    return tuple(re.findall(r'[^\W_]+', normalize('NFKC', text).casefold()))


def _windows(words, width):
    return (words[index:index + width] for index in range(len(words) - width + 1))


def conversation_phrases(store, cid):
    row = conversations.detail(store, cid)
    phrasing = {}
    for ref in talk.describe_books(store, row['references']):
        if ref.get('unavailable') or not ref.get('title'):
            raise Conflict('An attached book is unavailable. Ask before pushing the candidate.')
        for title in ref['titles']:
            words = _words(title)
            if not words:
                raise Conflict('An attached book title could not be checked. Ask before pushing the candidate.')
            phrasing.setdefault(len(words), set()).add(words)
    for message in row['messages']:
        if message['from'] == 'sme':
            phrasing.setdefault(6, set()).update(_windows(_words(message['text']), 6))
    return phrasing


def _check_text(text, phrases):
    spellings = [text]
    # The CLI uses JSON's standard Unicode escapes when serializing strings.
    for match in re.finditer(r'"(?:[^"\\]|\\.)*"', text):
        try:
            spellings.append(json.loads(match[0]))
        except ValueError:
            continue
    if any(terms.intersection(_windows(_words(spelling), width))
           for spelling in spellings for width, terms in phrases.items()):
        raise Conflict('Candidate history matches a book title or SME message. Ask before pushing the candidate.')


def _changed_paths(commit):
    # Disabling rename detection reports the old path as deleted and the new path as added.
    output = _git_output('diff-tree', '--root', '--no-commit-id', '-r', '-z', '--name-only', '--no-renames',
                         '--no-relative', '--no-color', '--no-ext-diff', '--no-textconv',
                         '--ignore-submodules=none', '--diff-merges=first-parent', commit, '--')
    if output and not output.endswith(b'\0'):
        raise Conflict('Could not read changed filenames. Ask before pushing the candidate.')
    try:
        return output.decode('utf-8').split('\0')[:-1]
    except UnicodeDecodeError as exc:
        raise Conflict('A changed filename could not be checked. Ask before pushing the candidate.') from exc


def _changed_text(commit):
    patch = git('show', '--format=', '--no-color', '--no-ext-diff', '--no-textconv',
                '--word-diff=none', '--line-prefix=', '--output-indicator-new=+',
                '--output-indicator-old=-', '--output-indicator-context= ',
                '--no-relative', '--find-renames', '-l0', '--diff-merges=first-parent',
                '--text', '--inter-hunk-context=0', '--unified=0', commit, '--')
    added, removed = [], []
    remaining_new = remaining_old = 0
    in_file = False
    for line in patch.split('\n'):
        if line.startswith('\\ '):
            continue
        if remaining_new or remaining_old:
            if line.startswith('+') and remaining_new:
                added.append(line[1:])
                remaining_new -= 1
            elif line.startswith('-') and remaining_old:
                removed.append(line[1:])
                remaining_old -= 1
            else:
                raise Conflict('Unexpected text in the candidate diff')
            continue
        if added or removed:
            yield '\n'.join(added)
            yield '\n'.join(removed)
            added, removed = [], []
        if line.startswith('diff --git '):
            in_file = True
        elif in_file and (match := re.match(r'^@@ -[0-9]+(?:,([0-9]+))? \+[0-9]+(?:,([0-9]+))? @@', line)):
            remaining_old, remaining_new = (int(value) if value is not None else 1 for value in match.groups())
        elif line and (not in_file or not line.startswith(('index ', '--- ', '+++ ', 'old mode ', 'new mode ',
                'new file mode ', 'deleted file mode ', 'similarity index ', 'dissimilarity index ',
                'rename from ', 'rename to '))):
            raise Conflict('Unexpected format for the candidate diff')
    if remaining_new or remaining_old:
        raise Conflict('Incomplete text in the candidate diff')
    if added or removed:
        yield '\n'.join(added)
        yield '\n'.join(removed)


def _remote(store):
    try:
        transport = git('config', '--get', 'remote.origin.vcs')
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 1:
            raise
    else:
        if transport:
            raise Conflict('Origin must use Git’s standard transport')
    reads = git('remote', 'get-url', '--all', 'origin').splitlines()
    writes = git('remote', 'get-url', '--push', '--all', 'origin').splitlines()
    if len(reads) != 1 or len(writes) != 1:
        raise Conflict('Origin must have one fetch URL and one push URL')
    read, write = reads[0], writes[0]
    if read in PUBLIC_ORIGINS and write in PUBLIC_ORIGINS:
        if not isinstance(store, BlobStore):
            raise Conflict('A public push must check the conversation in the production store')
        table = urlsplit(store.tables.service.url)
        if (store.identity != 'https://norrisshelfcbcaaf.blob.core.windows.net/shelfscan'
                or table.scheme != 'https' or table.hostname != 'norrisshelfcbcaaf.table.core.windows.net'):
            raise Conflict('A public push must check the conversation in the production store')
        return
    if not isinstance(store, BlobStore) or talk._emulator(store):
        def local_path(url):
            if url.startswith('file://'):
                parsed = urlsplit(url)
                return Path(parsed.path).resolve() if not parsed.netloc else None
            if ':' in url:
                return None
            return Path(version.HERE, url).resolve()
        source, target = local_path(read), local_path(write)
        if source and source == target and source.is_dir():
            return
    raise Conflict('Origin must be Tome Raider on GitHub, or one local remote for a disposable test')


def push(store, cid):
    branch = git('branch', '--show-current')
    if not branch or branch == 'main':
        raise Conflict('Check out the candidate branch before pushing')
    replay.candidate_key(branch)
    head = git('rev-parse', '--verify', f'refs/heads/{branch}^{{commit}}')
    _remote(store)
    phrases = conversation_phrases(store, cid)
    _check_text(branch, phrases)
    git('fetch', '--no-tags', '--prune', 'origin', '+refs/heads/*:refs/remotes/origin/*')
    base = git('rev-parse', '--verify', 'refs/remotes/origin/main')
    if public_check.check(base, head, cwd=version.HERE):
        raise Conflict('Candidate history contains material restricted from the public repository')
    known = git('for-each-ref', '--format=%(objectname)', 'refs/remotes/origin').splitlines()
    unpublished = git('rev-list', head, '--not', *known).splitlines()
    for commit in unpublished:
        _check_text(git('show', '--no-patch', '--format=%B', commit), phrases)
        for path in _changed_paths(commit):
            _check_text(path, phrases)
        for text in _changed_text(commit):
            _check_text(text, phrases)
    _remote(store)
    try:
        git('-c', 'remote.origin.mirror=false', 'push', '--no-follow-tags',
            '--recurse-submodules=no', '--no-verify', '--receive-pack=git-receive-pack',
            'origin', f'{head}:refs/heads/{branch}')
    except subprocess.CalledProcessError as exc:
        raise CandidatePushRejected('Git rejected the checked candidate push. Ask before pushing it manually.') from exc
    return {'branch': branch, 'commit': head}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('conversation', help='Conversation id to check')
    parser.add_argument('--local', help='Use a disposable local store and local Git remote')
    args = parser.parse_args()
    try:
        result = push(open_store(args.local), args.conversation)
    except CandidatePushRejected as exc:
        print(json.dumps({'error': str(exc)}))
        return 1
    except (Conflict, NotFound, ValueError, OSError, subprocess.CalledProcessError):
        print(json.dumps({'error': 'The candidate could not be checked and pushed. Ask before pushing it.'}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

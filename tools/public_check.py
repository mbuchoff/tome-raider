"""Reject private shop data, secret files and private generated assets in public Git history."""
import argparse
from pathlib import PurePosixPath
import re
import subprocess

RESTRICTED = {'apikey.md', 'anthropic.md', 'azure.md', 'azure-storage.md', 'shelfscan.md', 'admin-claude-key.md'}
SECRET = re.compile(
    rb'sk-ant-(?:api|admin)[0-9]{2}-[A-Za-z0-9_-]{35,}|AccountKey=[A-Za-z0-9+/]{44,}={0,2}'
)


def private_name(name):
    path = PurePosixPath(name.lower())
    return (path.name in RESTRICTED or path.name.endswith('-real.js') or
            path.suffix in ('.xlsx', '.csv', '.pem', '.key', '.pfx') or
            any(component in ('store-copy', '.factory', 'sales-photos', 'var', '.env-secrets') for component in path.parts))


def _git(*args):
    return subprocess.check_output(['git', *args])


def check(base, head):
    commits = _git('rev-list', f'{base}..{head}' if base else '-1', *([] if base else [head])).decode().splitlines()
    issues, inspected = set(), set()
    for commit in commits:
        for entry in _git('ls-tree', '-r', '-z', commit).split(b'\0'):
            if not entry:
                continue
            metadata, name = entry.split(b'\t', 1)
            _mode, kind, blob = metadata.split()
            if kind != b'blob' or (blob, name) in inspected:
                continue
            inspected.add((blob, name))
            filename = name.decode(errors='replace')
            if private_name(filename):
                issues.add(filename)
            elif SECRET.search(_git('cat-file', 'blob', blob.decode())):
                issues.add(filename)
    return sorted(issues)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base')
    parser.add_argument('--head', default='HEAD')
    opts = parser.parse_args()
    violations = check(opts.base, opts.head)
    for name in violations:
        print(f'Restricted public repository content: {name}')
    raise SystemExit(bool(violations))

"""Reject private shop data, secret files and private generated assets in public Git history."""
import argparse
import json
from pathlib import PurePosixPath
import re
import subprocess

RESTRICTED = {'apikey.md', 'anthropic.md', 'azure.md', 'azure-storage.md', 'shelfscan.md', 'admin-claude-key.md', 'web-pubsub.md'}
SECRET = re.compile(
    rb'(?<![a-zA-Z])AccessKey=[A-Za-z0-9+/=_-]{32,}|sk-ant-(?:api|admin)[0-9]{2}-[A-Za-z0-9_-]{35,}|AccountKey=[A-Za-z0-9+/]{44,}={0,2}'
)
SCRIPT_DATA_TOKEN = re.compile(r""" "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' | ,(?=\s*[}\]]) """, re.X)


PRIVATE_PAYLOADS = (
    {'capture', 'book', 'run_id', 'spine_scan', 'note', 'at'}, {'capture', 'book', 'title', 'note', 'before', 'after'},
    {'file', 'readings', 'pulls'}, {'run_id', 'book', 'verdict'}, {'run_id', 'spine_scan', 'should_pull'},
    {'photos', 'price_version', 'cost'}, {'photos', 'photos_read', 'version', 'capture_id'},
    {'capture', 'run', 'version', 'pulls', 'leads'}, {'capture_id', 'created', 'baseline', 'status'},
    {'title', 'status', 'messages', 'references'}, {'from', 'at', 'text'},
)
IMAGES = {'.png', '.jpg', '.jpeg', '.heic', '.webp', '.gif', '.avif', '.tif', '.tiff', '.bmp'}
REPORT_TEMPLATES = {'templates/image.html', 'templates/report.html'}
ARTIFACTS = {'capture.json', 'marks.json', 'stars.json', 'results.json', 'run.json', 'paths.json', 'report.html'}


def conversation_payload(row):
    if {'from', 'text'} == row.keys():
        return row['from'] in ('sme', 'agent') and isinstance(row['text'], str)
    if not isinstance(row.get('id'), str) or not re.fullmatch(r'[a-f0-9]{32}', row['id']):
        return False
    if not isinstance(row.get('title'), str):
        return False
    if {'status', 'last_from', 'last_at', 'unread'} <= row.keys():
        return (row['status'] in ('open', 'closed') and row['last_from'] in ('sme', 'agent', None)
                and isinstance(row['unread'], bool))
    return (row.get('sent') is False and {'after', 'text', 'references', 'latest', 'candidates', 'unscored_books'} <= row.keys()
            and isinstance(row['after'], str) and isinstance(row['text'], str)
            and isinstance(row['references'], list) and isinstance(row['candidates'], list))


def private_payload(value):
    if isinstance(value, dict):
        if 'marks' in value and isinstance(value.get('stars'), list) and any(
                isinstance(row, dict) and {'capture', 'book', 'at'} <= row.keys() for row in value['stars']):
            return True
        return conversation_payload(value) or any(keys <= value.keys() for keys in PRIVATE_PAYLOADS) or any(map(private_payload, value.values()))
    if isinstance(value, list):
        return any(map(private_payload, value))
    return False


def _json_token(match):
    token = match[0]
    if token == ',':
        return ''
    if token.startswith("'"):
        return json.dumps(token[1:-1])
    return token


def conversation_header(filename, row):
    path = PurePosixPath(filename)
    return (path.parts[-3:-1] == ('conversations', 'conversation')
            and re.fullmatch(r'[a-f0-9]{32}\.json', path.name)
            and isinstance(row, dict) and {'title', 'status'} <= row.keys() <= {'title', 'status', 'seen'}
            and isinstance(row['title'], str) and row['status'] in ('open', 'closed')
            and isinstance(row.get('seen', ''), str))


def private_blob(filename, data):
    if SECRET.search(data):
        return True
    suffix = PurePosixPath(filename).suffix.lower()
    if data.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a')) or data[8:12] == b'WEBP':
        return True
    if suffix == '.json':
        try:
            value = json.loads(data)
            return conversation_header(filename, value) or private_payload(value)
        except (UnicodeDecodeError, ValueError):
            return False
    if suffix in ('.log', '.jsonl', '.ndjson', '.txt'):
        decoder = json.JSONDecoder()
        text = data.decode(errors='replace')
        for match in re.finditer(r'(?m)^[^{}\[\]\r\n]*([\[{])', text):
            try:
                payload, _ = decoder.raw_decode(text, match.start(1))
            except ValueError:
                continue
            if private_payload(payload):
                return True
    if suffix == '.html' and b'<h1>Scan report</h1>' in data and b'store/captures/' in data:
        return True
    if suffix in ('.js', '.html'):
        keys = set(re.findall(rb'["\']([a-z_]+)["\']\s*:', data))
        if {b'marks', b'stars', b'capture', b'book', b'at'} <= keys:
            decoder = json.JSONDecoder()
            text = SCRIPT_DATA_TOKEN.sub(_json_token, data.decode(errors='replace'))
            for start in re.finditer(r'\{(?=\s*")', text):
                try:
                    payload, _ = decoder.raw_decode(text, start.start())
                except ValueError:
                    continue
                if private_payload(payload):
                    return True
        return any({key.encode() for key in group} <= keys for group in PRIVATE_PAYLOADS) or (
            b'class="card pull"' in data and b'class="photo"' in data
            and (filename not in REPORT_TEMPLATES or b'{% block body %}' not in data))
    return False


def private_name(name):
    path = PurePosixPath(name.lower())
    return (path.name in RESTRICTED or path.name.endswith('-real.js') or
            path.suffix in ('.xlsx', '.csv', '.pem', '.key', '.pfx', '.zip', *IMAGES) or (path.name in ARTIFACTS and str(path) not in REPORT_TEMPLATES) or
            any(component in ('store-copy', '.factory', 'sales-photos', 'var', '.env-secrets') for component in path.parts))


def _git(*args, cwd=None):
    return subprocess.check_output(['git', *args], cwd=cwd)


def check(base, head, *, cwd=None):
    commits = _git('rev-list', f'{base}..{head}' if base else head, cwd=cwd).decode().splitlines()
    issues, inspected = set(), set()
    for commit in commits:
        for entry in _git('ls-tree', '-r', '-z', commit, cwd=cwd).split(b'\0'):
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
            elif private_blob(filename, _git('cat-file', 'blob', blob.decode(), cwd=cwd)):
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

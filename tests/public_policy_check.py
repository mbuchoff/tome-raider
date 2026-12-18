"""Exercise repository policy checks on disposable commit history."""
import json
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

from tools import public_check


class PublicPolicy(unittest.TestCase):
    def test_removed_private_file_is_detected_in_outgoing_history(self):
        Path('var').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=Path('var').resolve()) as folder:
            root = Path(folder)
            def git(*args):
                return subprocess.check_output(['git', '-C', root, *args], text=True).strip()
            git('init', '-q')
            git('config', 'user.name', 'Fixture')
            git('config', 'user.email', 'fixture@example.invalid')
            (root / 'readme.txt').write_text('Plain synthetic data\n')
            git('add', '.')
            git('commit', '-qm', 'Initial public file')
            base = git('rev-parse', 'HEAD')
            (root / 'generated-real.js').write_text('const mock = "synthetic";\n')
            (root / 'sheet.xlsx').write_bytes(b'synthetic example only')
            fake = 'Z' * 50
            (root / 'render.js').write_text('sk-ant-' + 'api03-' + fake)
            (root / 'render.html').write_text('sk-ant-' + 'admin01-' + fake)
            (root / 'azure.log').write_text('Account' + 'Key=' + fake)
            (root / 'catalogue.json').write_text(json.dumps({'photos': [{'file': 'synthetic', 'readings': [], 'pulls': []}]}))
            (root / 'thumbnail.bin').write_bytes(bytes.fromhex('ffd8ff') + b'made-up-image')
            (root / 'output.log').write_text('Scan finished ' + json.dumps({
                'capture': 'fixture', 'run': 'sample', 'version': 'fixture', 'pulls': [], 'leads': []
            }))
            (root / 'local.html').write_text('<h1>Scan report</h1><a href="store/captures/sample/photos/upload1.jpg">Open</a>')
            comparison = {'marked': [{'capture': 'fixture', 'book': 'fiction', 'title': 'Sample', 'note': 'Inspect',
                                      'before': {'run_id': 'run1', 'spine_scan': '1-1'}, 'after': None}]}
            feedback = {'marks': [{'capture': 'fixture', 'book': 'fiction', 'run_id': 'run1',
                                   'spine_scan': '1-1', 'at': '2026-12-01', 'note': 'Inspect'}], 'stars': []}
            (root / 'public-view.json').write_text(json.dumps(comparison))
            (root / 'public-view.js').write_text('window.fixture = ' + json.dumps(feedback))
            (root / 'view.log').write_text('Run output ' + json.dumps(comparison))
            star_export = json.dumps({'marks': [], 'stars': [{'capture': 'demo', 'book': 'made-up', 'at': '2026-12-01'}]})
            variants = {'star-view': star_export, 'quoted-stars': star_export.replace('"', "'"),
                        'trailing-comma-stars': star_export[:-1] + ',}'}
            exports = []
            for name, payload in variants.items():
                script = 'window.demo = ' + payload + ';'
                for suffix, content in (('.js', script), ('.html', '<script>' + script + '</script>')):
                    filename = name + suffix
                    (root / filename).write_text(content)
                    exports.append(filename)
            (root / 'benign-view.js').write_text("const display = {'marks': [], 'stars': []}; "
                                                "const label = {'capture': 'Photo', 'book': 'Title', 'at': 'Date',};")
            git('add', '.')
            git('commit', '-qm', 'Add disposable examples')
            git('rm', 'generated-real.js', 'sheet.xlsx', 'render.js', 'render.html', 'azure.log', 'catalogue.json', 'thumbnail.bin',
                'output.log', 'local.html', 'public-view.json', 'public-view.js', 'view.log', *exports, 'benign-view.js')
            git('commit', '-qm', 'Remove the examples')
            original = Path.cwd()
            try:
                os.chdir(root)
                expected = sorted(['azure.log', 'catalogue.json', 'generated-real.js', 'local.html', 'output.log', 'public-view.js',
                                   'public-view.json', 'render.html', 'render.js', 'sheet.xlsx', 'thumbnail.bin', 'view.log', *exports])
                self.assertEqual(public_check.check(base, 'HEAD'), expected)
                self.assertEqual(public_check.check(None, 'HEAD'), expected)
            finally:
                os.chdir(original)


if __name__ == '__main__':
    unittest.main()

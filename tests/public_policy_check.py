"""Exercise repository policy checks on disposable commit history."""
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
            git('add', '.')
            git('commit', '-qm', 'Add disposable examples')
            git('rm', 'generated-real.js', 'sheet.xlsx', 'render.js', 'render.html', 'azure.log')
            git('commit', '-qm', 'Remove the examples')
            original = Path.cwd()
            try:
                os.chdir(root)
                self.assertEqual(public_check.check(base, 'HEAD'), ['azure.log', 'generated-real.js', 'render.html', 'render.js', 'sheet.xlsx'])
                self.assertEqual(public_check.check(None, 'HEAD'), [])
            finally:
                os.chdir(original)


if __name__ == '__main__':
    unittest.main()

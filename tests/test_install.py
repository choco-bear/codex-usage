import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class InstallTests(unittest.TestCase):
    def test_install_reinstall_and_move_clone(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            clone = base / 'clone with spaces'
            clone.mkdir()
            for name in ('codex_usage.py', 'install.py'):
                shutil.copy2(root / name, clone / name)
            version = subprocess.check_output([sys.executable, str(clone/'codex_usage.py'), '--version'],
                                              text=True).strip()
            self.assertRegex(version, r'^codex-usage v\d+\.\d+(?:\.\d+)?$')
            prefix = base / 'installation with spaces'
            for _ in range(2):
                output = subprocess.check_output([sys.executable, str(clone/'install.py'), '--prefix', str(prefix)],
                                                 text=True)
                self.assertIn(f"Version: {version.split()[1]}", output.splitlines())
            command = prefix/'bin/codex-usage'
            source = prefix/'share/codex-usage/codex-usage.py'
            self.assertEqual(command.resolve(), source)
            self.assertTrue(os.access(command, os.X_OK))
            self.assertEqual(source.read_bytes(), (clone/'codex_usage.py').read_bytes())
            clone.rename(base/'moved clone')
            source.with_name('installation.json').unlink()
            self.assertEqual(subprocess.check_output([str(command), '--version'], text=True).strip(), version)
            result = subprocess.run([str(command), '--help'], check=True, capture_output=True, text=True)
            self.assertIn('--week', result.stdout)
            self.assertIn('--verbose', result.stdout)

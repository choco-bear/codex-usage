import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


class UpdateTests(unittest.TestCase):
    def test_local_remote_update_and_dirty_refusal(self):
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / 'source'
            repo.mkdir()
            env = dict(os.environ, GIT_AUTHOR_NAME='Test', GIT_AUTHOR_EMAIL='test@example.invalid',
                       GIT_COMMITTER_NAME='Test', GIT_COMMITTER_EMAIL='test@example.invalid')

            def run(*args, cwd=repo, check=True):
                return subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, check=check)

            for name in ('codex_usage.py', 'install.py'):
                shutil.copy2(source / name, repo / name)
            run('git', 'init', '-b', 'main')
            run('git', 'add', '.')
            run('git', 'commit', '-m', 'chore(test): initialize fixture')
            local_prefix = base / 'local-prefix'
            run(sys.executable, 'install.py', '--prefix', str(local_prefix))
            local_cmd = str(local_prefix / 'bin/codex-usage')
            self.assertIn('No Git remote', run(local_cmd, '--update').stdout)
            clone = base / 'clone'
            run('git', 'clone', str(repo), str(clone))
            prefix = base / 'prefix with spaces'
            run(sys.executable, 'install.py', '--prefix', str(prefix), cwd=clone)
            cmd = str(prefix / 'bin/codex-usage')
            version1 = run(cmd, '--version').stdout.strip()
            metadata_path = prefix/'share/codex-usage/installation.json'
            metadata = json.loads(metadata_path.read_text())
            # Older installations recorded only the Git revision alongside the update paths.
            self.assertEqual(metadata.pop('version'), version1.split()[1])
            metadata_path.write_text(json.dumps(metadata))
            (repo / 'codex_usage.py').write_text((repo / 'codex_usage.py').read_text() + '\n# update test\n')
            run('git', 'add', '.')
            run('git', 'commit', '-m', 'chore(test): update fixture script')
            self.assertIn('Update complete', run(cmd, '--update').stdout)
            self.assertEqual(run(cmd, '--version').stdout.strip(), version1)
            self.assertEqual((prefix/'share/codex-usage/codex-usage.py').read_bytes(), (repo/'codex_usage.py').read_bytes())
            script = repo/'codex_usage.py'
            next_major = int(version1.split(' v')[1].split('.')[0]) + 1
            next_version = f'v{next_major}.0'
            contents, count = re.subn(r'^VERSION = .+$', f'VERSION = {next_version!r}',
                                      script.read_text(), flags=re.MULTILINE)
            self.assertEqual(count, 1)
            script.write_text(contents)
            run('git', 'add', 'codex_usage.py')
            run('git', 'commit', '-m', 'chore(release): bump fixture version')
            run(cmd, '--update')
            self.assertEqual(run(cmd, '--version').stdout.strip(), f'codex-usage {next_version}')
            metadata = json.loads(metadata_path.read_text())
            self.assertEqual(metadata['version'], next_version)
            self.assertEqual(metadata['prefix'], str(prefix))
            (clone/'local.txt').write_text('keep this edit')
            failed = run(cmd, '--update', check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn('uncommitted', failed.stderr)
            self.assertEqual((clone/'local.txt').read_text(), 'keep this edit')
            (clone/'local.txt').unlink()
            run('git', 'branch', '--unset-upstream', cwd=clone)
            self.assertIn('no upstream', run(cmd, '--update', check=False).stderr)
            moved = base/'moved'
            clone.rename(moved)
            self.assertIn('moved or removed', run(cmd, '--update', check=False).stderr)

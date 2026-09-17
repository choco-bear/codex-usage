#!/usr/bin/env python3
"""Install codex-usage for the current Linux/WSL user, without sudo or pip."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, default=Path.home() / '.local',
                        help='Installation prefix (default: ~/.local)')
    args = parser.parse_args()
    if sys.version_info < (3, 9):
        parser.error('Python 3.9 or later is required')
    ZoneInfo('Asia/Seoul')
    prefix = args.prefix.expanduser().absolute()
    source = Path(__file__).resolve().with_name('codex_usage.py')
    target = prefix / 'share/codex-usage/codex-usage.py'
    command = prefix / 'bin/codex-usage'
    subprocess.run([sys.executable, str(source), '--help'], check=True,
                   stdout=subprocess.DEVNULL)
    target.parent.mkdir(parents=True, exist_ok=True)
    command.parent.mkdir(parents=True, exist_ok=True)
    if command.exists() and command.is_dir():
        parser.error(f'Command path is a directory: {command}')
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(source.read_bytes())
    try:
        temporary.chmod(0o755)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=command.parent, prefix='.codex-usage-install-') as directory:
        link = Path(directory) / 'codex-usage'
        link.symlink_to(target)
        os.replace(link, command)
    subprocess.run([str(command), '--help'], check=True, stdout=subprocess.DEVNULL)
    print(f'Installed: {command}\nSource: {target}')
    if str(command.parent) not in os.environ.get('PATH', '').split(os.pathsep):
        print(f'Add {command.parent} to PATH; see README.md.')


if __name__ == '__main__':
    main()

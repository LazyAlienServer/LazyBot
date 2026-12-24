"""Pack all plugins into dist/. Requires botqraft and mcdreforged in the current Python environment."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
DIST = ROOT / 'dist'
PACKERS = {'lazybot_hub': 'botqraft', 'lazybot_query': 'botqraft', 'lazybot_agent': 'mcdreforged'}


def main() -> None:
    DIST.mkdir(exist_ok=True)
    for old in DIST.glob('LazyBot*'):
        old.unlink()
    for plugin, packer in PACKERS.items():
        before = set(DIST.iterdir())
        result = subprocess.run(
            [sys.executable, '-m', packer, 'pack', '-i', ROOT / 'plugins' / plugin, '-o', DIST,
             '--ignore-patterns', '__pycache__/'],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
        created = set(DIST.iterdir()) - before
        # MCDR's packer exits with 0 even when it rejects the plugin.
        if result.returncode or not created:
            sys.exit(f'{result.stdout}\nFailed to pack {plugin}')
        for path in created:
            print(path.relative_to(ROOT))


if __name__ == '__main__':
    main()

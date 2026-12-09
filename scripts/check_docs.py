import os
import re
from pathlib import Path


root = Path(__file__).resolve().parents[1]
excluded = {'.runtime', 'node_modules', '.git'}
count = 0
if excluded.isdisjoint(root.parts):
    for directory, subdirs, files in os.walk(root):
        subdirs[:] = [name for name in subdirs if name not in excluded]
        for name in files + subdirs:
            if not name.endswith('.md'):
                continue
            path = Path(directory) / name
            count += 1
            for target in re.findall(r'\]\(([^)]+)\)', path.read_text()):
                if target.startswith(('https://', 'http://', '#', 'mailto:')):
                    continue
                if not (path.parent / target.split('#')[0]).exists():
                    raise SystemExit(f'Broken link in {path}: {target}')
print(f'Checked links in {count} Markdown files')

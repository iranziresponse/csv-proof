#!/usr/bin/env python3
"""Write dist/csv-proof.zip, the skill upload."""
from pathlib import Path
import zipfile

root = Path(__file__).resolve().parent
target = root / 'dist/csv-proof.zip'
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
    for relative in ('SKILL.md', 'scripts/csv_proof.py'):
        archive.write(root / 'skill/csv-proof' / relative, 'csv-proof/' + relative)
    archive.write(root / 'LICENSE', 'csv-proof/LICENSE')
print(target)

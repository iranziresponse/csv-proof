#!/usr/bin/env python3
"""Clean client CSV files, account for every removed row and changed cell, and prove it.

Standard library only. Nothing is sent over the network.
"""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
import zipfile
import zlib

VERSION = '1.0.0'
MAX_FILE = 32 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024
MAX_FILES = 100
MAX_ROWS = 100_000
MAX_COLUMNS = 200
MAX_COLUMN_NAME = 255
MAX_LEDGER = 64 * 1024 * 1024
BOM = b'\xef\xbb\xbf'
MAX_MEMBER = 256 * 1024 * 1024
DELIMITERS = {'comma': ',', 'semicolon': ';', 'tab': '\t', 'pipe': '|'}
# A signed number such as -12 or +3.5 is data, not a formula.
NUMBER = re.compile(r'[+-]?(\d+([.,]\d+)*|[.,]\d+)([eE][+-]?\d+)?%?')


class Problem(Exception):
    """An expected failure with a message the user can act on."""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def as_json(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + '\n').encode()


def safe_name(name):
    text = re.sub(r'[^\w. -]', '_', Path(name).name).strip('. ')
    # File systems limit names by bytes, not characters.
    text = text.encode()[:120].decode(errors='ignore').strip('. ')
    return text or 'file'


def printable(text):
    """File names and reviewer names must not send control codes to a terminal."""
    return ''.join(c if c.isprintable() else '?' for c in str(text))


def read_bounded(path, limit=MAX_FILE):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise Problem(f'{path}: not a regular file.')
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise Problem(f'{path.name}: larger than {limit // (1024 * 1024)} MiB.')
    return data


def decode(name, data):
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise Problem(f'{name}: not UTF-8. Export the file as "CSV UTF-8" and try again.')
    if '\0' in text:
        raise Problem(f'{name}: contains binary data.')
    return text


def consistent(text, delimiter, width):
    """True when every row with content has as many cells as the header."""
    try:
        reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
        next(reader)
        return all(len(row) == width for row in reader if any(cell.strip() for cell in row))
    except (csv.Error, StopIteration):
        return False


def detect_delimiter(name, text):
    """Pick the one delimiter that splits the header and fits every row."""
    widths = {}
    for delimiter in DELIMITERS.values():
        try:
            header = next(csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True))
        except (csv.Error, StopIteration):
            continue
        widths[delimiter] = len(header)
    if not widths:
        raise Problem(f'{name}: the header row could not be read.')
    candidates = [d for d, width in widths.items() if width > 1]
    if not candidates:
        return ','
    if len(candidates) == 1:
        return candidates[0]
    fitting = [d for d in candidates if consistent(text, d, widths[d])]
    if len(fitting) == 1:
        return fitting[0]
    raise Problem(f'{name}: the delimiter is ambiguous. Pass --delimiter comma, semicolon, tab or pipe.')


def write_rows(rows, delimiter):
    stream = io.StringIO(newline='')
    csv.writer(stream, delimiter=delimiter).writerows(rows)
    return stream.getvalue().encode()


class Ledger:
    """A CSV listing that stops before it can exhaust memory or disk."""

    def __init__(self, name, delimiter, header):
        self.name = name
        self.stream = io.StringIO(newline='')
        self.writer = csv.writer(self.stream, delimiter=delimiter)
        self.writer.writerow(header)
        self.rows = 0

    def add(self, row):
        self.writer.writerow(row)
        self.rows += 1
        if self.stream.tell() > MAX_LEDGER:
            raise Problem(f'{self.name}: the list of changes exceeds {MAX_LEDGER // (1024 * 1024)} MiB. '
                          'Split the file and clean the parts separately.')

    def data(self):
        return self.stream.getvalue().encode()


def looks_like_formula(value):
    return bool(value) and value[0] in '=+-@' and not NUMBER.fullmatch(value)


def clean(name, data, delimiter=None):
    """Return the cleaned CSV, both ledgers and the counts for one file."""
    text = decode(name, data)
    delimiter = delimiter or detect_delimiter(name, text)
    reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
    kept = []
    removed = None
    changes = Ledger(name, delimiter, ['record', 'column', 'before', 'after'])
    seen = {}
    formulas = []
    total = blank = duplicate = 0
    try:
        original_header = next(reader, None)
        if original_header is None:
            raise Problem(f'{name}: the file is empty.')
        header = [cell.strip() for cell in original_header]
        if not header or any(not cell for cell in header) or len(set(header)) != len(header):
            raise Problem(f'{name}: column names must be non-empty and unique after trimming.')
        if len(header) > MAX_COLUMNS:
            raise Problem(f'{name}: more than {MAX_COLUMNS} columns.')
        if any(len(cell) > MAX_COLUMN_NAME for cell in header):
            raise Problem(f'{name}: a column name is longer than {MAX_COLUMN_NAME} characters.')
        removed = Ledger(name, delimiter, ['record', 'line', 'reason', 'same_as_record'] + header)
        for before, after in zip(original_header, header):
            if before != after:
                changes.add([0, after, before, after])
        formulas += [{'record': 0, 'column': c} for c in header if looks_like_formula(c)]
        end = reader.line_num
        for row in reader:
            line, end = end + 1, reader.line_num
            total += 1
            if total > MAX_ROWS:
                raise Problem(f'{name}: more than {MAX_ROWS:,} data rows.')
            trimmed = tuple(cell.strip() for cell in row)
            if not any(trimmed):
                blank += 1
                removed.add([total, line, 'blank', ''] + [''] * len(header))
                continue
            if len(trimmed) != len(header):
                raise Problem(f'{name}: line {line} has {len(trimmed)} cells; expected {len(header)}. '
                              'Fix that row in a copy of the file; nothing was written.')
            if trimmed in seen:
                duplicate += 1
                removed.add([total, line, 'duplicate', seen[trimmed]] + row)
                continue
            seen[trimmed] = total
            kept.append(trimmed)
            for column, before, after in zip(header, row, trimmed):
                if before != after:
                    changes.add([total, column, before, after])
                if looks_like_formula(after):
                    formulas.append({'record': total, 'column': column})
    except csv.Error as error:
        raise Problem(f'{name}: malformed CSV near line {reader.line_num}: {error}.')
    if total != len(kept) + blank + duplicate:
        raise Problem(f'{name}: row reconciliation failed.')
    counts = {'source_rows': total, 'output_rows': len(kept), 'blank_rows_removed': blank,
              'duplicate_rows_removed': duplicate, 'cells_trimmed': changes.rows,
              'formula_like_cells': len(formulas)}
    # Excel needs the byte order mark to read accented names, so keep it if it was there.
    mark = BOM if data.startswith(BOM) else b''
    return {
        'delimiter': next(key for key, value in DELIMITERS.items() if value == delimiter),
        'columns': header,
        'counts': counts,
        'formula_locations': formulas[:50],
        'cleaned': mark + write_rows([header] + kept, delimiter),
        'removed': mark + removed.data(),
        'changes': mark + changes.data(),
    }


def plain(text):
    """Keep client-supplied text from changing the report's Markdown structure."""
    return re.sub(r'([\\`*_\[\]<>|#])', r'\\\1', ' '.join(str(text).split()))


def report_text(proof):
    lines = ['# CSV cleaning report', '']
    if proof['brief']:
        lines += ['**Brief:** ' + plain(proof['brief']), '']
    lines += ['## Rules applied', '',
              '1. Leading and trailing whitespace is trimmed from headers and cells.',
              '2. Rows with no content are removed.',
              '3. Rows identical to an earlier row after trimming are removed. The first is kept.',
              '4. Values stay as text. Nothing is reformatted, inferred or filled in.', '',
              '## Row reconciliation', '',
              '| File | Source rows | Kept | Blank removed | Duplicates removed | Cells trimmed |',
              '| --- | ---: | ---: | ---: | ---: | ---: |']
    for item in proof['files']:
        c = item['counts']
        lines.append(f"| {plain(item['name'])} | {c['source_rows']} | {c['output_rows']} | "
                     f"{c['blank_rows_removed']} | {c['duplicate_rows_removed']} | {c['cells_trimmed']} |")
    lines += ['', 'For every file: source rows = kept + blank + duplicates.', '',
              'Removed rows are listed in `removed/` and trimmed cells in `changes/`. '
              'Record 1 is the first row after the header.', '', '## Check before use', '']
    warnings = 0
    for item in proof['files']:
        count = item['counts']['formula_like_cells']
        if count:
            warnings += 1
            where = ', '.join(f"record {x['record']} ({plain(x['column'])})" for x in item['formula_locations'][:10])
            lines.append(f"- {plain(item['name'])}: {count} cell(s) start like a spreadsheet formula and were "
                         f"left unchanged. They may run when opened. First found: {where}.")
    if not warnings:
        lines.append('- No cells starting like a spreadsheet formula were found.')
    lines += ['- Spreadsheet programs may drop leading zeros or reformat dates when opening a CSV. '
              'Import those columns as text.',
              '- These rules do not check whether the data is factually correct.', '']
    return '\n'.join(lines).encode()


def build(sources, brief='', delimiter=None):
    """Deterministically turn [(name, bytes)] into every file of a run."""
    files = {}
    entries = []
    for index, (name, data) in enumerate(sources, 1):
        result = clean(name, data, delimiter)
        stem = f'{index:03d}-' + safe_name(Path(name).stem)
        outputs = {'cleaned': f'cleaned/{stem}.csv', 'removed': f'removed/{stem}.csv',
                   'changes': f'changes/{stem}.csv'}
        for kind, path in outputs.items():
            files[path] = result[kind]
        if sum(len(content) for content in files.values()) > MAX_MEMBER - 8 * 1024 * 1024:
            raise Problem('The outputs are too large together. Clean fewer files per run.')
        entries.append({'name': name, 'source_sha256': sha(data), 'source_bytes': len(data),
                        'delimiter': result['delimiter'], 'columns': result['columns'],
                        'counts': result['counts'], 'formula_locations': result['formula_locations'],
                        'outputs': outputs})
    proof = {'tool': 'csv-proof', 'version': VERSION, 'brief': brief,
             'forced_delimiter': next((k for k, v in DELIMITERS.items() if v == delimiter), None),
             'files': entries}
    files['report.md'] = report_text(proof)
    proof['outputs'] = {path: sha(data) for path, data in sorted(files.items())}
    files['proof.json'] = as_json(proof)
    return files


def replay(proof, sources):
    """Rebuild a run from original bytes, using the settings stored in its proof."""
    ordered = []
    by_hash = {sha(data): data for data in sources}
    for entry in proof['files']:
        data = by_hash.get(entry['source_sha256'])
        if data is None:
            raise Problem(f"The original for {entry['name']} was not supplied or has changed.")
        ordered.append((entry['name'], data))
    forced = proof.get('forced_delimiter')
    return build(ordered, proof['brief'], DELIMITERS[forced] if forced else None)


def load_proof(data):
    """Parse a proof from an untrusted ZIP or folder and check its shape."""
    damaged = Problem('proof.json is missing or not a csv-proof record.')
    try:
        proof = json.loads(data)
    except (ValueError, RecursionError):
        raise damaged
    if not isinstance(proof, dict) or proof.get('tool') != 'csv-proof':
        raise damaged
    if proof.get('version') != VERSION:
        raise Problem(f"This proof was made by csv-proof {printable(proof.get('version'))}; this is {VERSION}.")
    files, outputs, forced = proof.get('files'), proof.get('outputs'), proof.get('forced_delimiter')
    if not (isinstance(proof.get('brief'), str) and isinstance(outputs, dict)
            and all(isinstance(v, str) for v in outputs.values())
            and isinstance(files, list) and 0 < len(files) <= MAX_FILES
            and (forced is None or isinstance(forced, str) and forced in DELIMITERS)
            and all(isinstance(e, dict) and isinstance(e.get('name'), str)
                    and isinstance(e.get('source_sha256'), str) for e in files)
            and len({e['source_sha256'] for e in files}) == len(files)):
        raise damaged
    return proof


def compare(found, expected):
    if set(found) != set(expected):
        raise Problem('The file set differs from a rebuild of the originals.')
    for path in sorted(expected):
        if found[path] != expected[path]:
            raise Problem(f'{path} differs from a rebuild of the originals.')


def run_files(folder):
    """Read a run folder's deliverable files, leaving originals and the ZIP aside."""
    folder = Path(folder)
    proof_data = read_bounded(folder / 'proof.json', MAX_MEMBER)
    proof = load_proof(proof_data)
    found = {'proof.json': proof_data}
    for part in ('cleaned', 'removed', 'changes'):
        directory = folder / part
        if directory.is_symlink() or not directory.is_dir():
            raise Problem(f'The run folder is missing {part}/.')
        for path in directory.iterdir():
            found[f'{part}/{path.name}'] = read_bounded(path, MAX_MEMBER)
    found['report.md'] = read_bounded(folder / 'report.md', MAX_MEMBER)
    return proof, found


def verify_folder(folder):
    proof, found = run_files(folder)
    originals = Path(folder) / 'originals'
    if originals.is_symlink() or not originals.is_dir():
        raise Problem('The run folder is missing originals/.')
    sources = [read_bounded(path) for path in sorted(originals.iterdir())]
    compare(found, replay(proof, sources))
    return proof, found


def verify_zip(path, source_paths=()):
    """Check a delivery ZIP. With the originals, also rebuild every file from them."""
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)) or len(names) > 3 * MAX_FILES + 3:
                raise Problem('The ZIP has repeated or too many entries.')
            if sum(info.file_size for info in infos) > MAX_MEMBER:
                raise Problem('The ZIP is too large to check.')
            found = {name: archive.read(name) for name in names}
    except (zipfile.BadZipFile, zlib.error, OSError, EOFError, RuntimeError, NotImplementedError, ValueError) as error:
        raise Problem(f'The ZIP could not be read: {error}')
    proof = load_proof(found.get('proof.json', b''))
    review = found.pop('review.json', None)
    if review is None:
        raise Problem('The ZIP has no review record.')
    try:
        reviewed = json.loads(review)
        if reviewed['proof_sha256'] != sha(found['proof.json']):
            raise Problem('The review record belongs to a different run.')
    except (ValueError, KeyError, TypeError, RecursionError):
        raise Problem('The review record is damaged.')
    if set(found) != set(proof['outputs']) | {'proof.json'}:
        raise Problem('The ZIP file set differs from its proof.')
    for name, digest in proof['outputs'].items():
        if sha(found[name]) != digest:
            raise Problem(f'{name} does not match its recorded fingerprint.')
    if source_paths:
        compare(found, replay(proof, [read_bounded(p) for p in source_paths]))
    return proof, reviewed


def command_clean(args):
    if len(args.input) > MAX_FILES:
        raise Problem(f'At most {MAX_FILES} files per run.')
    sources = [(Path(p).name, read_bounded(p)) for p in args.input]
    if sum(len(data) for _, data in sources) > MAX_TOTAL:
        raise Problem('The input files are too large together.')
    if len({sha(data) for _, data in sources}) != len(sources):
        raise Problem('Two input files have identical content. Pass each file once.')
    out = Path(args.out)
    if out.exists() or out.is_symlink():
        raise Problem(f'{out} already exists. Choose a new run folder; earlier runs are kept.')
    files = build(sources, args.brief, DELIMITERS.get(args.delimiter))
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.csv-proof-', dir=out.parent))
    try:
        for index, (name, data) in enumerate(sources, 1):
            files_path = staging / 'originals' / f'{index:03d}-{safe_name(name)}'
            files_path.parent.mkdir(exist_ok=True)
            files_path.write_bytes(data)
        for relative, data in files.items():
            target = staging / relative
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
        verify_folder(staging)
        os.rename(staging, out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    for entry in load_proof(files['proof.json'])['files']:
        c = entry['counts']
        print(f"{printable(entry['name'])}: {c['source_rows']} rows = {c['output_rows']} kept + "
              f"{c['blank_rows_removed']} blank + {c['duplicate_rows_removed']} duplicate; "
              f"{c['cells_trimmed']} cells trimmed; {c['formula_like_cells']} formula-like; "
              f"delimiter {entry['delimiter']}")
    print(f'Review {out}/report.md, cleaned/ and removed/ before packaging.')


def command_package(args):
    reviewer = args.reviewed_by.strip()
    if not reviewer:
        raise Problem('--reviewed-by needs the name of the person who reviewed the outputs.')
    folder = Path(args.run)
    target = folder / 'delivery.zip'
    if target.exists() or target.is_symlink():
        raise Problem(f'{target} already exists. Delivered files are never overwritten.')
    proof, found = verify_folder(folder)
    found['review.json'] = as_json({'reviewed_by': reviewer, 'proof_sha256': sha(found['proof.json']),
                                    'reviewed_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})
    handle, temporary = tempfile.mkstemp(suffix='.partial', dir=folder)
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(found.items()):
                archive.writestr(name, data)
        verify_zip(temporary)
        os.rename(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print(f'Delivery: {target}')
    print(f'SHA-256:  {sha(read_bounded(target, MAX_MEMBER))}')
    print('Nothing was sent. Share the ZIP yourself.')


def command_verify(args):
    path = Path(args.target)
    if path.is_dir():
        if args.source:
            raise Problem('A run folder is checked against its own originals/; omit --source.')
        verify_folder(path)
        print('PASS: every file matches a rebuild of the saved originals.')
        return
    _, review = verify_zip(path, args.source or ())
    if args.source:
        print('PASS: every file matches a rebuild of the supplied originals.')
    else:
        print('PASS (consistency only): files match the proof inside the ZIP. '
              'Add --source ORIGINAL.csv to rebuild them from the original.')
    # The reviewer name is a record, not a signature.
    print(f"Recorded reviewer: {printable(review.get('reviewed_by', ''))}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog='csv_proof.py', description=__doc__.splitlines()[0])
    parser.add_argument('--version', action='version', version=VERSION)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('clean', help='clean files into a new run folder')
    p.add_argument('input', nargs='+')
    p.add_argument('--out', required=True, help='new run folder')
    p.add_argument('--brief', default='', help='what the client asked for')
    p.add_argument('--delimiter', choices=DELIMITERS)
    p.set_defaults(action=command_clean)
    p = commands.add_parser('package', help='create delivery.zip after a person reviews the run')
    p.add_argument('run')
    p.add_argument('--reviewed-by', required=True)
    p.set_defaults(action=command_package)
    p = commands.add_parser('verify', help='check a run folder or a delivery ZIP')
    p.add_argument('target')
    p.add_argument('--source', action='append', help='original CSV; repeat for each file')
    p.set_defaults(action=command_verify)
    args = parser.parse_args(argv)
    # A console that cannot show a character must not turn success into a crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(errors='replace')
    try:
        args.action(args)
    except UnicodeError:
        print('error: a file name or --brief is not valid text.', file=sys.stderr)
        return 2
    except MemoryError:
        print('error: not enough memory. Clean fewer or smaller files.', file=sys.stderr)
        return 2
    except (Problem, OSError) as error:
        print(f'error: {printable(error)}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

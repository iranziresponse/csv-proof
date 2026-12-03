import contextlib
import csv
import io
import random
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'skill/csv-proof/scripts'))
import csv_proof  # noqa: E402


class CsvProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def source(self, name, text):
        path = self.root / name
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = csv_proof.main([str(x) for x in argv])
        return code, out.getvalue() + err.getvalue()

    def rows(self, path, delimiter=','):
        with path.open(encoding='utf-8', newline='') as stream:
            return list(csv.reader(stream, delimiter=delimiter))

    def cleaned_run(self, text=' Name ,Code\n Amina ,001\nAmina,001\n,\n\nJöel,"002"\n'):
        source = self.source('people.csv', text)
        run = self.root / 'run'
        code, output = self.call('clean', source, '--out', run)
        self.assertEqual(code, 0, output)
        return source, run

    def delivered(self):
        source, run = self.cleaned_run()
        code, output = self.call('package', run, '--reviewed-by', 'Reviewer')
        self.assertEqual(code, 0, output)
        return source, run / 'delivery.zip'

    def rezip(self, path, edit):
        with zipfile.ZipFile(path) as archive:
            files = {n: archive.read(n) for n in archive.namelist()}
        edit(files)
        target = self.root / 'edited.zip'
        with zipfile.ZipFile(target, 'w') as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        return target

    def test_every_row_and_change_is_accounted_for(self):
        source, run = self.cleaned_run()
        original = source.read_bytes()
        self.assertEqual(self.rows(run / 'cleaned/001-people.csv'),
                         [['Name', 'Code'], ['Amina', '001'], ['Jöel', '002']])
        removed = self.rows(run / 'removed/001-people.csv')
        self.assertEqual([r[:4] for r in removed[1:]],
                         [['2', '3', 'duplicate', '1'], ['3', '4', 'blank', ''], ['4', '5', 'blank', '']])
        self.assertIn(['1', 'Name', ' Amina ', 'Amina'], self.rows(run / 'changes/001-people.csv'))
        self.assertEqual(source.read_bytes(), original)

    def test_line_numbers_follow_multiline_cells(self):
        _, run = self.cleaned_run('a,b\n"one\ntwo",1\n"one\ntwo",1\n')
        self.assertEqual(self.rows(run / 'removed/001-people.csv')[1][:2], ['2', '4'])

    def test_doubled_quotes_late_in_a_large_file(self):
        body = 'id,note\n' + ''.join(f'{i},"plain, text"\n' for i in range(1500)) + 'x,"say ""hi"", ok"\n'
        _, run = self.cleaned_run(body)
        self.assertEqual(self.rows(run / 'cleaned/001-people.csv')[-1], ['x', 'say "hi", ok'])

    def test_semicolon_is_preserved(self):
        _, run = self.cleaned_run('a;b\n1,5;x\n')
        self.assertEqual(self.rows(run / 'cleaned/001-people.csv', ';'), [['a', 'b'], ['1,5', 'x']])

    def test_ambiguous_delimiter_asks(self):
        source = self.source('x.csv', 'Name;Amount, USD\n')
        code, output = self.call('clean', source, '--out', self.root / 'run')
        self.assertEqual(code, 2)
        self.assertIn('ambiguous', output)
        self.assertEqual(self.call('clean', source, '--out', self.root / 'run', '--delimiter', 'semicolon')[0], 0)
        self.assertEqual(self.call('verify', self.root / 'run')[0], 0)

    def test_bad_inputs_write_nothing(self):
        for text in ('a,b\n1,2,3\n', 'a, a\n1,2\n', 'a,b\n"open,2\n', '', b'a,b\n\xff,1\n'):
            source = self.source('bad.csv', text)
            code, _ = self.call('clean', source, '--out', self.root / 'run')
            self.assertEqual(code, 2, text)
            self.assertEqual([p.name for p in self.root.iterdir()], ['bad.csv'], text)

    def test_signed_numbers_are_not_formulas(self):
        result = csv_proof.clean('x.csv', b'a,b,c,d\n-12,+3.5,=SUM(A1),@cmd\n')
        self.assertEqual(result['counts']['formula_like_cells'], 2)

    def test_existing_run_is_kept(self):
        source, run = self.cleaned_run()
        self.assertEqual(self.call('clean', source, '--out', run)[0], 2)

    def test_edited_output_blocks_packaging(self):
        _, run = self.cleaned_run()
        (run / 'cleaned/001-people.csv').write_text('Name,Code\n')
        self.assertEqual(self.call('package', run, '--reviewed-by', 'Reviewer')[0], 2)
        self.assertFalse((run / 'delivery.zip').exists())

    def test_blank_reviewer_is_refused(self):
        _, run = self.cleaned_run()
        self.assertEqual(self.call('package', run, '--reviewed-by', '  ')[0], 2)

    def test_delivery_rebuilds_from_original_and_excludes_it(self):
        source, delivery = self.delivered()
        code, output = self.call('verify', delivery, '--source', source)
        self.assertEqual(code, 0, output)
        with zipfile.ZipFile(delivery) as archive:
            self.assertFalse([n for n in archive.namelist() if n.startswith('originals')])

    def test_wrong_original_fails(self):
        _, delivery = self.delivered()
        other = self.source('other.csv', 'Name,Code\nX,1\n')
        self.assertEqual(self.call('verify', delivery, '--source', other)[0], 2)

    def test_edit_without_new_fingerprint_fails(self):
        _, delivery = self.delivered()
        edited = self.rezip(delivery, lambda f: f.update({'cleaned/001-people.csv': b'Name,Code\n'}))
        self.assertEqual(self.call('verify', edited)[0], 2)

    def test_consistent_forgery_is_caught_by_the_original(self):
        source, delivery = self.delivered()

        def forge(files):
            files['cleaned/001-people.csv'] = b'Name,Code\n'
            proof = csv_proof.json.loads(files['proof.json'])
            proof['outputs']['cleaned/001-people.csv'] = csv_proof.sha(files['cleaned/001-people.csv'])
            files['proof.json'] = csv_proof.as_json(proof)
            review = csv_proof.json.loads(files['review.json'])
            review['proof_sha256'] = csv_proof.sha(files['proof.json'])
            files['review.json'] = csv_proof.as_json(review)

        edited = self.rezip(delivery, forge)
        code, output = self.call('verify', edited)
        self.assertEqual(code, 0, output)
        self.assertIn('consistency only', output)
        self.assertEqual(self.call('verify', edited, '--source', source)[0], 2)

    def test_damaged_records_fail_cleanly(self):
        source, delivery = self.delivered()
        for change in ({'files': [{}]}, {'files': []}, {'forced_delimiter': 'x'}, {'brief': 5}, {'outputs': []}):
            def damage(files, change=change):
                proof = csv_proof.json.loads(files['proof.json'])
                proof.update(change)
                files['proof.json'] = csv_proof.as_json(proof)
                review = csv_proof.json.loads(files['review.json'])
                review['proof_sha256'] = csv_proof.sha(files['proof.json'])
                files['review.json'] = csv_proof.as_json(review)
            self.assertEqual(self.call('verify', self.rezip(delivery, damage), '--source', source)[0], 2, change)

    def test_unreadable_zip_fails_cleanly(self):
        _, delivery = self.delivered()
        raw = bytearray(delivery.read_bytes())
        at = raw.find(b'PK\x01\x02')
        while at >= 0:  # mark every entry as password protected
            raw[at + 8] |= 1
            at = raw.find(b'PK\x01\x02', at + 4)
        broken = self.source('broken.zip', bytes(raw))
        self.assertEqual(self.call('verify', broken)[0], 2)
        self.assertEqual(self.call('verify', self.source('short.zip', bytes(raw[:60])))[0], 2)

    def test_byte_order_mark_is_kept_for_spreadsheets(self):
        marked = csv_proof.clean('x.csv', '\ufeffNom,Ville\nJoël,Gulu\n'.encode())
        self.assertEqual(marked['cleaned'], '\ufeffNom,Ville\r\nJoël,Gulu\r\n'.encode())
        self.assertTrue(csv_proof.clean('x.csv', b'a,b\n1,2\n')['cleaned'].startswith(b'a,b'))

    def test_rows_settle_an_unclear_header(self):
        self.assertEqual(csv_proof.clean('x.csv', b'Name;Price, USD, net\nAnn;5\n')['delimiter'], 'semicolon')

    def test_long_names_are_bounded(self):
        with self.assertRaisesRegex(csv_proof.Problem, 'column name'):
            csv_proof.clean('x.csv', ('h' * 300 + ',b\n1,2\n').encode())
        source = self.source('\U0001F600' * 20 + '\u00e9' * 80 + '.csv', 'a\n1\n')
        self.assertEqual(self.call('clean', source, '--out', self.root / 'run')[0], 0)

    def test_oversized_change_list_stops(self):
        limit = csv_proof.MAX_LEDGER
        csv_proof.MAX_LEDGER = 200
        self.addCleanup(setattr, csv_proof, 'MAX_LEDGER', limit)
        body = 'a,b\n' + ''.join(f' {i} ,x\n' for i in range(50))
        with self.assertRaisesRegex(csv_proof.Problem, 'Split'):
            csv_proof.clean('x.csv', body.encode())

    def test_random_files_are_fully_accounted_for(self):
        """Originals must be recoverable from the cleaned file plus both ledgers."""
        pieces = ['a', 'B', '0', ' ', '  ', ',', ';', '"', '\n', '\r\n', '\t', 'é', '=', '-', '|', '']

        def table(data, delimiter):
            return list(csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''), delimiter=delimiter))

        for seed in range(1500):
            rng = random.Random(seed)
            delimiter = rng.choice(list(csv_proof.DELIMITERS.values()))
            width = rng.randint(2, 5)
            header = [f' c{i} ' if rng.random() < .3 else f'c{i}' for i in range(width)]
            rows = []
            for _ in range(rng.randint(0, 25)):
                if rows and rng.random() < .25:
                    rows.append(list(rng.choice(rows)))
                elif rng.random() < .1:
                    rows.append([''] * width)
                else:
                    rows.append([''.join(rng.choice(pieces) for _ in range(rng.randint(0, 5)))
                                 for _ in range(width)])
            source = csv_proof.write_rows([header] + rows, delimiter)
            result = csv_proof.clean('r.csv', source, delimiter)
            cleaned = table(result['cleaned'], delimiter)
            removed = {int(r[0]): r for r in table(result['removed'], delimiter)[1:]}
            changes = {(int(r[0]), r[1]): (r[2], r[3]) for r in table(result['changes'], delimiter)[1:]}
            names, kept, rebuilt = cleaned[0], iter(cleaned[1:]), []
            for record, row in enumerate(rows, 1):
                if record in removed:
                    entry = removed[record]
                    if entry[2] == 'blank':
                        self.assertFalse(any(c.strip() for c in row), seed)
                    else:
                        self.assertEqual(entry[4:], row, seed)
                        first = rows[int(entry[3]) - 1]
                        self.assertEqual([c.strip() for c in first], [c.strip() for c in row], seed)
                    continue
                out = next(kept)
                for column, value in enumerate(out):
                    before, after = changes.get((record, names[column]), (value, value))
                    self.assertEqual(after, value, seed)
                    rebuilt.append(before)
                self.assertEqual(rebuilt[-width:], row, seed)
            self.assertIsNone(next(kept, None), seed)
            counts = result['counts']
            self.assertEqual(counts['source_rows'], len(rows), seed)
            self.assertEqual(counts['source_rows'], counts['output_rows'] + counts['blank_rows_removed']
                             + counts['duplicate_rows_removed'], seed)
            again = csv_proof.clean('r.csv', result['cleaned'], delimiter)
            self.assertEqual(again['cleaned'], result['cleaned'], seed)


if __name__ == '__main__':
    unittest.main()

# CSV Proof

<img src="agensi/media/logo.png" width="96" alt="CSV Proof logo">

Clean a client's CSV and hand over evidence of exactly what changed.

- Trims whitespace and removes blank and exact duplicate rows
- Lists every removed row with its line number and reason, and every trimmed cell
- Reconciles the counts: source rows = kept + blank + duplicates
- Keeps values as text, so leading zeros stay in the file
- Flags cells that start like spreadsheet formulas
- Packages a ZIP only after a named review
- Rebuilds that ZIP from the original file to check it, byte for byte

One Python file, standard library only, no network requests. Needs Python 3.9 or
later; tested on Linux, Windows and macOS.

![Sample run](agensi/media/screenshot.png)

## Use it with an AI agent

Copy `skill/csv-proof/` into your agent's skills folder, for example
`~/.claude/skills/` or `~/.codex/skills/`, then ask it to clean a CSV.

## Use it directly

```sh
cd skill/csv-proof
python3 scripts/csv_proof.py clean ../../examples/messy-orders.csv --out /tmp/orders-run --brief "Remove repeated orders"
# Read /tmp/orders-run/report.md, cleaned/ and removed/
python3 scripts/csv_proof.py package /tmp/orders-run --reviewed-by "Your Name"
python3 scripts/csv_proof.py verify /tmp/orders-run/delivery.zip --source ../../examples/messy-orders.csv
```

## What the check proves

`verify` with the original shows that the delivered files are exactly what the
stated rules produce from that file. It does not show that the data is correct,
or who reviewed it: the reviewer name is a record, not a signature. Without the
original, it only shows the ZIP agrees with itself.

The delivery ZIP includes removed rows and earlier cell values. Check that the
recipient may see them.

## Limits

UTF-8 CSV with comma, semicolon, tab or pipe delimiters. 32 MiB per file,
128 MiB and 100 files per run, 100,000 data rows and 200 columns per file. No
date repair, fuzzy matching, XLSX or merging.

## Develop

```sh
python3 -m unittest discover -s tests -v
python3 build.py   # writes dist/csv-proof.zip
```

## Licence

[PolyForm Shield 1.0.0](LICENSE), a source-available licence. You may use CSV
Proof, including in paid client work, and change it. You may not use it to
provide a product that competes with it, such as a copy or resold version.

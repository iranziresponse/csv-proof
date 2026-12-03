# Agensi listing (not part of the zip)

Submitted as a free listing on 2026-12-03.

## Title

CSV Proof: clean spreadsheets with every row accounted for

## Price

Free

## Summary

Clean a CSV and hand over proof of what changed: every removed row, every
trimmed cell, and a delivery ZIP that can be rebuilt from the original.

## Description

When you clean a client's spreadsheet, "I removed the duplicates" is hard to
check. CSV Proof gives you the list.

- Trims whitespace and removes blank and exact duplicate rows
- Lists every removed row with its line number and reason, and every trimmed cell
- Reconciles counts: source rows = kept + blank + duplicates
- Keeps values as text, so leading zeros stay in the file
- Flags cells that start like spreadsheet formulas
- Packages a ZIP only after you confirm you reviewed it
- Rebuilds the delivery from the original file and compares it byte for byte

One Python script using only the standard library, tested with Python 3.9 and
3.14 on Linux, Windows and macOS. No extra packages, no API keys and no network
requests.

**What it does not do:** date repair, fuzzy matching, merging, XLSX files or
checking that the data is true. Input is UTF-8 CSV, up to 100,000 rows per file.

## Tags

csv, data-cleaning, deduplication, spreadsheet, audit, freelance, privacy, local

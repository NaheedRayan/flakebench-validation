#!/usr/bin/env python3
"""Add five verified-commit columns to FlakeBench_dataset.csv.

Joins the verified commits (made by make_pr_csv.py) onto FlakeBench on
(id, project, test_name, label): ids alone are not unique in FlakeBench.
Appends five columns at the end of every row:

  slug         GitHub owner/repo
  sha          full commit SHA where the test's code matches
  module       build module of the test file ('.' = repo root)
  verified_by  listed_sha | parent_of_listed_sha | file_history | sha_in_test_name
  match        exact | body | encoding | normalized (see make_pr_csv.py)

The five are left empty for tests with no verified commit.

Every original byte is kept: each record's raw text is copied as it is
(same quoting, same \\r\\n or \\n line ending, same code) and the new fields
are inserted just before its line ending. Rows, order and ids do not change.
The script checks this afterwards and stops with an error if anything differs.

Usage:
    python3 make_pr_csv.py --out results/flakebench_verified_commits.csv
    python3 add_commit_columns.py            # rewrites ../FlakyLens/FlakeBench/FlakeBench_dataset.csv
    python3 add_commit_columns.py --out x.csv
Run it on the original file only: it refuses a file that already has the columns.
"""
import argparse, csv, io, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATASET = os.path.join(HERE, '..', 'FlakyLens', 'FlakeBench', 'FlakeBench_dataset.csv')
VERIFIED = os.path.join(HERE, 'results', 'flakebench_verified_commits.csv')
NEW_COLS = ['slug', 'sha', 'module', 'verified_by', 'match']
KEY = ('id', 'project', 'test_name', 'label')

csv.field_size_limit(sys.maxsize)


def split_records(text):
    """Split CSV text into (body, line_ending) pairs, respecting quoted newlines."""
    out, start, inq, i, n = [], 0, False, 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            inq = not inq          # "" inside a quoted field toggles twice: no net change
        elif c == '\n' and not inq:
            end = i - 1 if i > start and text[i - 1] == '\r' else i
            out.append((text[start:end], text[end:i + 1]))
            start = i + 1
        i += 1
    if start < n:
        out.append((text[start:], ''))
    return out


def field(v):
    buf = io.StringIO()
    csv.writer(buf, lineterminator='').writerow([v])
    return buf.getvalue()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dataset', default=DATASET)
    ap.add_argument('--verified', default=VERIFIED)
    ap.add_argument('--out', default=None, help='default: overwrite --dataset')
    a = ap.parse_args()
    out_path = a.out or a.dataset

    raw = open(a.dataset, 'rb').read().decode('utf-8')
    rows = list(csv.DictReader(io.StringIO(raw, newline='')))
    header = next(csv.reader(io.StringIO(raw, newline='')))
    if any(c in header for c in NEW_COLS):
        sys.exit(f'{a.dataset} already has some of {NEW_COLS}; run on the original file')

    recs = split_records(raw)
    if len(recs) != len(rows) + 1:
        sys.exit(f'record split gave {len(recs)} records, csv parser {len(rows)} + header')

    ver = {}
    for r in csv.DictReader(open(a.verified, newline='', encoding='utf-8')):
        k = tuple(r[c] for c in KEY)
        if k in ver:
            sys.exit(f'duplicate key in verified CSV: {k}')
        ver[k] = [r[c] for c in NEW_COLS]

    keys = [tuple(r[c] for c in KEY) for r in rows]
    if len(set(keys)) != len(keys):
        sys.exit('join key is not unique in FlakeBench')
    missing = set(ver) - set(keys)
    if missing:
        sys.exit(f'{len(missing)} verified rows have no FlakeBench row, e.g. {next(iter(missing))}')

    parts = [recs[0][0] + ',' + ','.join(NEW_COLS) + recs[0][1]]
    for (body, eol), k in zip(recs[1:], keys):
        vals = ver.get(k, [''] * len(NEW_COLS))
        parts.append(body + ',' + ','.join(field(v) for v in vals) + eol)
    new = ''.join(parts)

    # check: original columns parse back identical, new columns match, nothing else changed
    new_rows = list(csv.DictReader(io.StringIO(new, newline='')))
    assert len(new_rows) == len(rows)
    for o, m, k in zip(rows, new_rows, keys):
        assert all(o[c] == m[c] for c in header), f'original column changed for {k}'
        assert [m[c] for c in NEW_COLS] == ver.get(k, [''] * len(NEW_COLS)), f'new column wrong for {k}'
    stripped = ''.join(b + e for b, e in recs)
    assert stripped == raw, 'record split lost bytes'

    open(out_path, 'wb').write(new.encode('utf-8'))
    filled = sum(1 for k in keys if k in ver)
    flaky = sum(1 for r, k in zip(rows, keys) if k in ver and r['label'] != 'non-flaky')
    print(f'{len(rows)} rows, {filled} with a verified commit ({flaky} flaky), '
          f'{len(rows) - filled} left empty -> {out_path}')


if __name__ == '__main__':
    main()

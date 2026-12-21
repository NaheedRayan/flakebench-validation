#!/usr/bin/env python3
"""Build the verified-commits CSV for the FlakyLens pull request.

Reads results/task1_details.csv (the output of validate_shas.py) and keeps the
tests whose FlakeBench code matched EXACTLY at a commit. It also adds the near
matches that pass the rule-based check (results/near_rule_check.csv, made by
verify_near_rules.py): identical once FlakeBench's known formatting damage is
removed from both versions. AI verdicts alone are never used.

Output (default): ../FlakyLens/FlakeBench/flakebench_verified_commits.csv
Columns:
  id, project, test_name, label  as in FlakeBench (ids are not unique; join on all four)
  slug                           GitHub owner/repo
  sha                            full commit SHA where the test's code matches
  module                         build module of the test file ('.' = repo root)
  verified_by                    listed_sha | parent_of_listed_sha | file_history | sha_in_test_name
  match                          exact | body (only leading annotations differ) |
                                 encoding (matched after repairing FlakeBench's broken UTF-8) |
                                 normalized (identical after removing FlakeBench's formatting
                                 damage from both versions: brackets, Class. prefixes, strings
                                 cut at //, anonymous class bodies, final/annotations, literal
                                 format, array initialisers, generic arguments)

Usage:
    python3 make_pr_csv.py                 # write to the FlakyLens repo
    python3 make_pr_csv.py --out some.csv  # write elsewhere
Rerun it after any rerun of validate_shas.py; the CSV does not update by itself.
"""
import argparse, csv, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'results', 'task1_details.csv')
DEFAULT_OUT = os.path.join(HERE, '..', 'FlakyLens', 'FlakeBench', 'flakebench_verified_commits.csv')
FLAKEBENCH = os.path.join(HERE, 'FlakeBench_dataset.csv')
RULE_CHECK = os.path.join(HERE, 'results', 'near_rule_check.csv')
# where a near match's commit came from (task1_details.csv sha_source) -> verified_by
SOURCE_TO_VERIFIED_BY = {'sha_file': 'listed_sha', 'parent_of_listed': 'parent_of_listed_sha',
                         'history': 'file_history', 'test_name': 'sha_in_test_name'}

# validate_shas.py status -> how the commit was verified
VERIFIED_BY = {
    'confirmed': 'listed_sha',
    'confirmed_via_parent_of_listed': 'parent_of_listed_sha',
    'fixed': 'file_history',
    'confirmed_via_test_name': 'sha_in_test_name',
}
FIELDS = ['id', 'project', 'slug', 'sha', 'module', 'test_name', 'label', 'verified_by', 'match']


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--out', default=DEFAULT_OUT)
    args = ap.parse_args()

    # near matches that pass the rule-based check, keyed like task1_details rows
    rule_ok = set()
    if os.path.exists(RULE_CHECK):
        for r in csv.DictReader(open(RULE_CHECK, newline='')):
            if r['rule_verified'] == 'yes':
                rule_ok.add((r['id'], r['test_name'], r['label'], r['sha']))
    else:
        print('note: results/near_rule_check.csv not found; only exact matches are written')

    rows = []
    n_rule = 0
    for r in csv.DictReader(open(SRC, newline='')):
        base = {'id': r['id'], 'project': r['project'], 'slug': r['slug'], 'sha': r['sha'],
                'module': r['module'], 'test_name': r['test_name'], 'label': r['label']}
        if r['status'] in VERIFIED_BY:
            rows.append({**base, 'verified_by': VERIFIED_BY[r['status']], 'match': r['match']})
        elif (r['id'], r['test_name'], r['label'], r['sha']) in rule_ok and r['sha_source'] in SOURCE_TO_VERIFIED_BY:
            rows.append({**base, 'verified_by': SOURCE_TO_VERIFIED_BY[r['sha_source']], 'match': 'normalized'})
            n_rule += 1

    # sanity checks: every row is a real FlakeBench row, no duplicates, full SHAs, no empty fields
    csv.field_size_limit(10 ** 9)
    key = lambda r: (r['id'], r['project'], r['test_name'], r['label'])
    fb = {key(r) for r in csv.DictReader(open(FLAKEBENCH, newline=''))}
    problems = []
    if any(key(r) not in fb for r in rows):
        problems.append('row not in FlakeBench')
    if len({key(r) for r in rows}) != len(rows):
        problems.append('duplicate rows')
    if not all(re.fullmatch(r'[0-9a-f]{40}', r['sha']) for r in rows):
        problems.append('SHA not 40 hex characters')
    if any(not r['slug'] or not r['module'] for r in rows):
        problems.append('empty slug or module')
    if problems:
        sys.exit('Not written: ' + '; '.join(problems))

    with open(args.out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    flaky = sum(r['label'] != 'non-flaky' for r in rows)
    print(f'{len(rows)} tests ({flaky} flaky, {len(rows) - flaky} non-flaky; {n_rule} by the rule check) '
          f'in {len({r["project"] for r in rows})} projects -> {os.path.normpath(args.out)}')


if __name__ == '__main__':
    main()

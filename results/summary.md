# Task 1 summary

Projects checked: 98
Tests checked: 8574 (280 flaky)

## Test status (all / flaky only)

- confirmed: 8006 / 99
- near_only: 281 / 74
- repo_unavailable: 101 / 1
- fixed: 76 / 22
- not_found: 61 / 35
- confirmed_via_parent_of_listed: 48 / 48
- confirmed_via_test_name: 1 / 1

## Listed SHAs (filtered_tests_with_owner_sha.csv)

- ok: 235
- exists_but_no_test_matches: 6
- not_found_on_github: 3
- repo_unavailable: 1

Status meanings: confirmed = matches at a SHA from the SHA file; confirmed_via_idoft / _test_name / _parent_of_listed = matches at a SHA found elsewhere (parent_of_listed = the commit just before a listed SHA); fixed = found by searching the file history; match=encoding means it matched only after repairing broken text in FlakeBench; near_only = only a >=90% similar version found; not_found = no matching version found; not_searched = no class name and too many test files to scan.

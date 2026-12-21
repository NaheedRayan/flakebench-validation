# FlakeBench validation: finding the commit of every FlakeBench test

[FlakeBench](https://github.com/UT-SE-Research/FlakyLens/tree/main/FlakeBench) (from the FlakyLens paper, OOPSLA 2025) stores the source code of 8,574 Java test methods (280 flaky, 8,294 non-flaky, 98 projects), but not the commit each one came from. `filtered_tests_with_owner_sha.csv` lists one or more SHAs per project. This repository checks, test by test, whether those SHAs are right, and finds the right commit where they are not.

**Result:** 8,184 of 8,574 tests (95.5%) have a verified commit, including 223 of the 280 flaky tests (79.6%). The listed SHAs are right for 95.3% of non-flaky tests but only 35.4% of flaky tests, mainly because most listed SHAs are the commits that *fixed* the flaky tests.

The verified commits are submitted to FlakyLens in two pull requests:

- [#4](https://github.com/UT-SE-Research/FlakyLens/pull/4): a separate file, `FlakeBench/flakebench_verified_commits.csv`
- [#5](https://github.com/UT-SE-Research/FlakyLens/pull/5): the same values as five new columns of `FlakeBench_dataset.csv`

The full write-up, with every rule, edge case and number, is [TASK1_EXPLAINED.md](TASK1_EXPLAINED.md).

---

## 1. What "verified" means

A commit is right for a test if, at that commit, the project contains a method with **the same code** as FlakeBench's `full_code`. The test name alone is not enough: a test with the right name but different code is a different version, and a tool run at that commit would test something else.

Code is compared after removing comments and **all** whitespace (FlakeBench re-indented the code); FlakeBench's method must then be a substring of the file. Any real change to the code (an assertion, an added line) breaks the match.

| `match` | Rule | Counted? |
|---|---|---|
| `exact` | the normalised method is in the file | yes |
| `body` | it is, once the leading annotation line (`@Test(timeout=…)`) is ignored | yes |
| `encoding` | it is, once FlakeBench's broken UTF-8 (read as Latin-1) is repaired | yes |
| `normalized` | identical after removing FlakeBench's known formatting damage from **both** versions (rule-based, no model; section 4) | yes, flaky tests only |
| near (≥ 90% similar) or less | | no |

## 2. How the commit is found (`validate_shas.py`)

Only plain git is used (no GitHub API, so no rate limit). For each project:

```
A. blobless clone: all commits and file lists, no file contents
     git clone --filter=blob:none --no-checkout https://github.com/<owner>/<repo>.git
B. candidate commits, in priority order
     1. every SHA listed for the project               -> verified_by = listed_sha
     2. the parent of each listed SHA                   -> parent_of_listed_sha
     3. a SHA written inside the test name              -> sha_in_test_name
     4. IDoFT's "SHA Detected" for the same test        (extra candidate; 0 tests in the final result)
C. at each candidate: git ls-tree -> every <Class>.java -> fetch the file versions -> compare
D. tests that matched at no candidate: walk the history of <Class>.java
     git log --all <every candidate SHA> --format='@%H %ct' --raw --no-abbrev --no-renames \
             -- ':(glob)**/<Class>.java'
     compare every past version of the file          -> verified_by = file_history
E. module: walk up from the test file to the nearest pom.xml / build.gradle(.kts) / build.xml
```

### What `verified_by` means

| `verified_by` | Tests | Meaning |
|---|---:|---|
| `listed_sha` | 8,035 | The code matches at the SHA listed for the project. The listed SHA is right. |
| `parent_of_listed_sha` | 72 | It does not match at the listed SHA but does at its parent, the commit just before it. Most listed SHAs for flaky tests are the commits that **fixed** the flakiness, so they hold the fixed test; FlakeBench holds the flaky version, which is in the commit before the fix. All 72 are flaky tests. |
| `file_history` | 76 | Neither matched, so every past version of the test's file was searched, on all branches and tags and also starting from the listed SHAs (some are on pull-request branches that no branch contains). If several versions match, the one closest in time to the listed SHA is reported. |
| `sha_in_test_name` | 1 | The FlakeBench test name begins with a commit SHA instead of a class name; the code matches at that commit. |

Example (`finos/symphony-wdk`): the listed SHA `1edc968` is the commit "Fix flaky test (for real!)". The non-flaky test matches there (`listed_sha`). The flaky test `SendMessageIntegrationTest.sendMessageOnMessage` does not, because that commit edits it; it matches exactly at the parent `720c786` (`parent_of_listed_sha`). Rerun this in about 12 seconds:

```bash
python3 validate_shas.py --projects finos_symphony-wdk --out /tmp/demo/results --clones /tmp/demo/clones --force
```

## 3. Why the listed SHAs are wrong for most flaky tests

| Where the flaky test's code was found | Tests | Running total |
|---|---:|---:|
| at the listed SHA | 99 | 99 (35.4%) |
| at the parent of a listed SHA | 48 | 147 (52.5%) |
| at a SHA written in the test name | 1 | 148 |
| elsewhere in the file's history | 22 | 170 (60.7%) |
| identical after removing formatting damage (`normalized`) | 53 | **223 (79.6%)** |
| no verified commit | 57 | 280 |

We read the commit message of each of the 170 distinct listed SHAs that exist on GitHub: 116 (68%) say they fix flakiness. At a fix commit the flaky test's file holds the fixed code, so FlakeBench's flaky version cannot match; non-flaky tests are not touched by the fix and do match. Order-dependent tests are the exception (66 of 93 at the listed SHA), likely because they are usually fixed elsewhere (in the polluting test or the setup).

(The counts in this table are by first match, so the parent and history rows differ slightly from the `verified_by` counts in section 2, which also include the `normalized` tests.)

## 4. Near matches (`verify_near_rules.py`, `check_near_ai.py`)

Some flaky tests almost match: FlakeBench's extraction tool changed the code (strings cut at `//`, anonymous class bodies dropped, `Class.` prefixes removed, brackets changed, generic arguments removed). `verify_near_rules.py` removes exactly these kinds of difference from **both** versions and requires the remaining tokens to be identical. 53 flaky tests pass; none of the 33 tests judged a genuinely different version does.

`check_near_ai.py` asked Gemini the same question as a second opinion. Its verdicts are recorded in `results/near_ai_check.csv` but are **never** used to add a test. It needs a `GEMINI_API_KEY` in the environment or in a local `.env` (not in this repository).

## 5. Data issues found in FlakeBench

- 245 listed SHAs are only 175 distinct ones (wildfly lists one SHA 43 times).
- 4 listed values are not git SHAs: 2 Apache SVN revision numbers (jackrabbit), 1 file path (RxJava), 1 with a `commit ` prefix (pulsar).
- 204 non-flaky rows are spliced from two methods (the `@Test` header of one and the body of another).
- `id` is not unique: 66 ids are used by both a flaky and a non-flaky row. Join on `id, project, test_name, label`.
- 107 rows have broken text encoding (UTF-8 read as Latin-1); all repair cleanly.
- 61 test names have no class; 64 start with a SHA.
- Every non-flaky test's code ends with a newline, and no flaky test's does.

## 6. Files

| File | What |
|---|---|
| `get_inputs.sh` | Downloads the inputs at the versions used: FlakeBench from FlakyLens commit `ec87cc2`, IDoFT `pr-data.csv` from commit `4903dc9` |
| `validate_shas.py` | Task 1: finds and checks a commit for every test (sections 2–3) |
| `verify_near_rules.py` | Rule-based check of near matches (section 4) |
| `check_near_ai.py` | Gemini second opinion on near matches (section 4; not used for any output) |
| `make_pr_csv.py` | Builds `flakebench_verified_commits.csv` (PR #4) from `results/task1_details.csv` and `results/near_rule_check.csv` |
| `add_commit_columns.py` | Adds the five columns to `FlakeBench_dataset.csv` (PR #5), keeping every original byte |
| `results/task1_details.csv` | One row per FlakeBench test (8,574): status, commit, source, path, module, match, similarity |
| `results/sha_check.csv` | One row per listed SHA (245): ok / exists_but_no_test_matches / not_found_on_github |
| `results/validated_tests.csv` | Task 2 CSV, exact matches only (8,131): `project/slug, sha/commit, module, test_name` |
| `results/flakebench_verified_commits.csv` | The PR #4 file (8,184 = 8,131 + 53 `normalized`) |
| `results/near_rule_check.csv`, `near_ai_check.csv` | Rule-based and AI checks of near matches |
| `results/unverified_flaky.csv`, `no_commit_flaky.csv` | Flaky tests without a verified commit, with the closest version found |
| `results/summary.md` | Counts |
| `results/per_project/` | The same results per project (also the resume state) |
| `TASK1_EXPLAINED.md` | Full write-up |

## 7. Reproduce

Needs Python 3 and git; no packages, no GitHub token.

```bash
./get_inputs.sh
python3 validate_shas.py --all --delete-clones      # hours, mostly cloning; resumes if interrupted
python3 verify_near_rules.py                        # rule check of the tests in results/near_ai_check.csv
python3 make_pr_csv.py --out results/flakebench_verified_commits.csv
python3 add_commit_columns.py --dataset FlakeBench_dataset.csv --out FlakeBench_dataset_with_commits.csv
```

`validate_shas.py` skips projects already in `results/per_project/`; move `results/` away to start from scratch. `verify_near_rules.py` checks the tests listed in `results/near_ai_check.csv` and downloads the files it needs from GitHub (the download cache is not included); it needs no API key.

## Limitations

- When a test's code exists in several commits, one is reported (closest in time to the listed SHA). The test code is identical in all of them; the rest of the project is not.
- Test names without a class get no history search.
- A `normalized` match means "identical except for the listed formatting differences"; a real edit that changed only brackets or a class prefix would also pass.
- 101 tests of one project (`ONSdigital/rm-collection-exercise-service`) could not be checked: the repository is gone.

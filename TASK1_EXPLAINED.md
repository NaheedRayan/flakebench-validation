# Task 1: checking FlakeBench's commit SHAs, explained in depth

This note covers Task 1 (and Task 2) of the FlakeBench validation: how `validate_shas.py` works part by part, the decisions and edge cases behind it, the results, and what they do and do not show. Every number comes from `results/summary.md`, `results/task1_details.csv`, `results/sha_check.csv` or `results/near_ai_check.csv`, unless the text says otherwise. The results are from a full run on 2026-12-12 with the final script (prefix removal, parent candidates, wider history search), plus a rerun of apache/hadoop after the id bug fix (section 8.5). Section 9 lists every command.

---

## 1. The task

The request (Prof. Shanto Rahman, 2026-12-10) asked for three things:

1. For every test in **FlakeBench** (`FlakeBench_dataset.csv`, 8,574 tests), check whether the commit SHA listed for its project in `filtered_tests_with_owner_sha.csv` is correct. Count how many are right and find the correct commit for the rest.
2. Write a CSV with the columns `project/slug, sha/commit, module, test_name`.
3. Run iDFlakies and NonDex on those project/commit/module combinations. *(Done separately; not part of this repository, which covers Tasks 1 and 2.)*

### What "correct SHA" means here

FlakeBench stores the **source code of each test method** (`full_code` column), but not the commit it came from. The SHA file lists one or more commits per project. A SHA is "correct for a test" if, at that commit, the project contains a test method with **the same code** that FlakeBench has.

The check is about code, not names. A test with the right name but different code at that commit is a different version of the test, and a tool run at that commit would test something else.

---

## 2. The input files

| File | What it has | Notes |
|---|---|---|
| `FlakeBench_dataset.csv` | 8,574 rows: `id, project, test_name, label, full_code, …` | 280 flaky (5 categories), 8,294 non-flaky; 98 projects |
| `filtered_tests_with_owner_sha.csv` | 98 lines, **no header**: `owner/repo,sha1;sha2;…` | 245 entries but only **175 distinct** (16 projects repeat a SHA; wildfly lists the same SHA 43 times, dubbo 7 times); 28 projects list more than one distinct SHA (pulsar 16, androidx 14) |
| `idoft-pr-data.csv` (IDoFT `pr-data.csv`, commit `4903dc9`) | IDoFT: the commit where each known flaky test was detected | Used only as an extra source of candidate SHAs |

Flaky categories in FlakeBench: test order dependency 93, async wait 76, unordered collections 41, concurrency 37, time 33.

### Quirks found in the data (useful to report)

| Quirk | Count | Effect |
|---|---|---|
| Test name has no class (`methodName` only) | 61 names (119 rows have the note, including SHA-prefixed names) | We don't know which file to look in, so all test files are searched |
| Test name starts with a SHA (`b19048b….testFoo`) | 64 rows, 11 distinct SHAs | The script uses that SHA as an extra candidate |
| Test name ends in a repeat counter (`testBind.2`, `testBind.2.`) | 6 rows (wildfly 4, struts 2) | Until the latest fix the script took `2` as the method name |
| Same project + test name appears more than once | 329 extra rows | Each row is checked on its own |
| Broken text encoding (UTF-8 read as Latin-1, "英国" shown as "è±å½") | 107 rows, **all** non-ASCII rows | Exact matching fails until the text is repaired (section 5.4) |
| Code "spliced" from two methods | 204 rows (new finding, section 8.3) | These can never match exactly |
| Every non-flaky test ends with `\n`, no flaky test does | 8,574 of 8,574 | Ignored by the matching (all whitespace is removed); see the FlakyLens deep dive |
| Listed "SHAs" that are not SHAs | 4 of 245 | Section 8.2 |
| `id` is not unique | 66 ids used by two rows (a flaky and a non-flaky test), 8 of them inside apache/hadoop | Results must be keyed by (id, label, test name); section 8.5 |
| Code damaged by FlakeBench's tooling | Strings cut at `//`, anonymous class bodies dropped, `Class.` prefixes removed, brackets changed | Such tests can't match exactly; some would not compile as stored (section 8.7) |

---

## 3. The idea in one paragraph

For each project, download its git history (without file contents), then for each test ask: *at the listed commit(s), is there a file containing this exact method?* "Exact" is measured after removing comments and all whitespace, because FlakeBench re-indented the code. If no listed commit matches, look through **every past version** of the test's file for one that matches, and report that commit instead. Record the build module (the folder with `pom.xml` or `build.gradle`) that the file belongs to, because iDFlakies and NonDex run per module.

---

## 4. The pipeline, step by step

The steps match the labels A to F in `check_project()` in the script.

```
for each project (smallest first):
  A. clone the repo (history only)
  B. collect candidate SHAs: SHA file -> their parents -> SHAs in test names -> IDoFT
  C. at each candidate commit: find the test's file, compare the code
  D. tests still unmatched: search all past versions of the file
  E. decide each test's status, SHA, module, note
  F. decide each listed SHA's status
  -> write results/per_project/<project>.tests.csv and .shas.csv
merge all per-project files -> task1_details.csv, sha_check.csv,
                               validated_tests.csv, summary.md
```

### Worked example: finos/symphony-wdk (2 tests)

1. **A**: clone `finos/symphony-wdk` (about 1 MB, history only).
2. **B**: the SHA file lists `1edc968…`, which exists.
3. **C**: at `1edc968`, the non-flaky test is found exactly, so it is **confirmed**. The flaky test `SendMessageIntegrationTest.sendMessageOnMessage` is in the file, but its code differs: `1edc968` is the commit "Fix flaky test (for real!)", which edits that test. At its parent `720c786` the flaky code matches exactly, so the status is **confirmed_via_parent_of_listed** (before parents were added as candidates on 2026-12-12, the history search found the same commit and the status was `fixed`).
4. **D**: not needed here; both tests matched at a candidate commit.
5. **E/F**: listed SHA `1edc968` gets "ok", because at least one test matched there.

---

## 5. How each part of the code works

The script has six parts, in file order.

### 5.1 Git helpers (`Repo`, `clone`, `net_run`)

**Blobless clone.** `git clone --filter=blob:none --no-checkout` downloads every commit and every file *list*, but no file *contents*. Contents ("blobs") are fetched only when needed. A project like apache/beam is gigabytes as a full clone; the blobless clone plus the few files we read is a small fraction of that.

| Method | What it does | Git command |
|---|---|---|
| `resolve(sha)` | Short or full SHA to full SHA; `None` if it doesn't exist | `git rev-parse --verify sha^{commit}`. If that fails and it's a full 40-character SHA, `git fetch origin <sha>` asks GitHub directly. This finds commits that are on no branch, such as those from closed PRs. |
| `tree(sha)` | All files at a commit, as (path, blob id) | `git ls-tree -r --full-tree` (cached per commit) |
| `prefetch(oids)` | Download many file versions at once | `git rev-list --missing=print` lists the missing ones, then `git fetch origin <oid> …` fetches 300 per request |
| `blob(oid)` | The text of one file version | One `git cat-file --batch` process stays open for the whole project. This is much faster than starting git once per file. |
| `commit_time(sha)` | Commit timestamp | `git show -s --format=%ct` |

**Nuances:**

- **A failed download is an error, not "not found".** If `cat-file` reports a blob as missing, the script raises an error, the project is skipped, and nothing is written for it, so the next run retries it. Before this was added, a network glitch could silently turn into `not_found`.
- **Network timeouts.** On the machine used, git was configured to send `https://github.com/` over SSH (`url.ssh://git@github.com/.insteadof`). During the full run, one SSH connection to okhttp went dead and git waited for 8 hours. Every network call now goes through `net_run()`, which has a time limit (15 min per fetch, 30 min per clone) and SSH keep-alives, so a stalled connection fails within minutes.
- **The GitHub REST API is not used**, so its rate limit doesn't apply. Everything goes through git over SSH/HTTPS.

### 5.2 Code matching (`strip_comments`, `norm`, `compare`)

The core question: *is FlakeBench's method inside this file?*

1. **`strip_comments`** removes `//` and `/* */` comments. It walks the text character by character so that `//` inside a string, such as `"http://x"`, is not treated as a comment. Java text blocks (`"""…"""`) and char literals are kept.
2. **`norm`** strips comments, then removes **every** whitespace character. `public void foo() { x(); }` becomes `publicvoidfoo(){x();}`.
3. **`compare`** normalises the repo file the same way and checks whether the normalised test is a **substring** of it.

Why substring after removing all whitespace:

- FlakeBench re-indented the code (tabs and spaces differ from the repo), and non-flaky tests have an extra trailing newline. Neither matters once whitespace is removed.
- Any real code change (a different assertion, an added line) still breaks the match. This makes it a strict test.
- The cost: `int a` and `inta` become the same string. In practice this can't create a false match for real Java methods.

**The match ladder.** The first rule that holds wins:

| Kind | Rule | Counts as a match? |
|---|---|---|
| `exact` | Normalised test is in the file | yes |
| `body` | It is once leading annotations (`@Test`, `@Test(timeout=…)`) are removed from FlakeBench's text | yes |
| `encoding` | It is once FlakeBench's broken characters are repaired | yes |
| `near` | A method with that name exists and is ≥ 90% similar (`difflib` ratio) | **no** |
| `declared` | The method exists but is < 90% similar | no |
| `absent` | No method with that name in the file | no |

Only `exact`, `body` and `encoding` count (`MATCH` in the code). `near` is recorded so we can see how close the closest version was, but it is never reported as correct.

**Why `body` exists:** some FlakeBench entries have a different or missing annotation line, while the method itself is identical. 521 confirmed tests matched this way (23 of them flaky).

**Similarity (`near`/`declared`).** `extract_methods` finds each declaration of the method in the file. It counts `{` and `}` to find the end of the body, and skips calls such as `foo(x);`. Each declaration is compared with FlakeBench's text from the method name onward, using `difflib.SequenceMatcher`. The text is capped at 20,000 characters, and cheap upper bounds (`quick_ratio`) skip hopeless cases.

- A bug was fixed here earlier: the "not part of a longer name" check first ran on whitespace-free text, so in `voidfoo(` it saw `d` before `foo` and rejected every declaration. As a result, `near` never fired. It now runs on the text with spaces kept.

### 5.3 Module detection (`module_of`)

iDFlakies and NonDex run inside one Maven or Gradle **module**. `module_of(path)` walks up from the test file's folder until it finds `pom.xml`, `build.gradle`, `build.gradle.kts` or `build.xml` at that commit.

- `core/src/test/java/a/BTest.java` with `core/pom.xml` gives module `core`.
- `.` means the project root, which is a single-module project.
- If there's no build file at all, it guesses from the `src/` folder, else `?`. This never happened (0 rows).

Result: 6,590 tests are in a sub-module, 1,859 in the root, and 125 have no module because they have no matched commit. 71 projects have tests in sub-modules.

### 5.4 Encoding repair (`fix_encoding`)

All 107 FlakeBench rows that contain non-ASCII characters are broken the same way: the original UTF-8 bytes were decoded as Latin-1. For example, `"英国"` became `"è±å½"`, and invisible C1 control characters were kept. The repair is to encode the text back to Latin-1 (recovering the original bytes) and then decode it as UTF-8. If that fails, the text wasn't broken this way.

All 107 repair cleanly and all 107 are **confirmed** (63 needed the repair to match; the rest matched as exact or body because the broken part was in a comment, which matching ignores). Projects: hutool 53, fastjson 18, nutz 12, netty 6, Mapper 6, CoreNLP 5, others.

> Why didn't these show up as `near` before? Because of the `extract_methods` bug in 5.2. Once that was fixed, they would have shown as `near`; with the repair they match properly.

### 5.5 Test names (`split_name`)

```
"pkg.FooTest.testBar"            -> class FooTest, method testBar
"testBar"                        -> no class,      method testBar
"af00038….pkg.FooTest.testBar"   -> class FooTest, method testBar, SHA af00038…
"b19048b….testBind.2"            -> no class,      method testBind, SHA b19048b…
```

The class name is used to find the file: every `FooTest.java` in the repo, in any folder. With **no class**, the script looks at every test file (`.java` with `test`/`Test` in the path) that contains `testBar(`. This is capped at `MAX_METHOD_ONLY_FILES` files per commit (now 8,000; it was 4,000, see 8.4).

### 5.6 Candidate SHAs (step B)

Candidates are tried in priority order, each tagged with where it came from:

1. `sha_file`: every SHA listed for the project. A test that matches here is **confirmed**. A leading word "commit " is removed first (one pulsar entry is `commit def26fe2…`); `sha_check.csv` notes it in its `note` column.
2. `parent_of_listed` *(added 2026-12-12)*: the parent of each listed SHA, i.e. the project just before that commit. Most listed SHAs are commits that fix a flaky test (section 8.2), so the parent still has the flaky version. A match here is **confirmed_via_parent_of_listed**.
3. `test_name`: a SHA embedded in the test name. A match here is **confirmed_via_test_name**.
4. `idoft`: IDoFT's "SHA Detected" for the same `Class.method`. A match here is **confirmed_via_idoft**.

When several candidates match, section 5.8 explains which one is reported. All matching SHA-file SHAs are listed in the `given_shas_matching` column.

### 5.7 History search (step D)

For tests with a class name that matched at **no** candidate:

```
git log --all <every candidate SHA> --format='@%H %ct' --raw --no-abbrev --no-renames -- ':(glob)**/FooTest.java'
```

This lists every commit that changed any file named `FooTest.java`, together with the new blob id of that file. It starts from every branch and tag (`--all`) **and from every candidate SHA**. The second part was added on 2026-12-12: some listed SHAs sit on a pull-request branch that no branch or tag contains (pulsar's `def26fe2`, and 9 SHAs in 7 other projects), and `--all` alone never reached their earlier commits. Each distinct version is downloaded once and compared. Tests of the same class share the work.

- **Which commit to report when several match:** see section 5.8.
- Capped at 400 distinct versions per class (`MAX_HISTORY_BLOBS`). The cap was never reached.
- **No history search for class-less tests**, since we don't know which file to follow.
- `--no-renames` means a file that was renamed is followed under each name separately. A test whose class was later renamed is still found under the old file name, because `**/FooTest.java` matches any version that had that name.

### 5.8 Choosing one commit when several match

A test's exact code often exists in many commits: the file kept changing elsewhere while this method stayed the same. The script reports **one** commit per test. How it chooses depends on where the matches were found.

**Case 1: matches at more than one candidate SHA** (step C; status `confirmed` or `confirmed_via_*`)

1. Candidates are kept in priority order: SHA-file SHAs first (in the order the file lists them), then their parents, then the SHA in the test name, then IDoFT. So when a test matches equally well at a listed SHA and at its parent, the listed SHA is reported.
2. The script takes the candidate with the **strongest match**: `exact` > `body` > `encoding`.
3. If two candidates match equally well, the **earlier one in the priority order wins**, which in practice is the first matching listed SHA.
4. Every listed SHA where the test matched is kept in `given_shas_matching`, so the others are not lost.

One detail: strength is compared **before** source. If a listed SHA gives only a `body` match and an IDoFT SHA gives an `exact` match, the IDoFT SHA is reported. This is rare (2 tests are `confirmed_via_idoft`).

In the results, 1,788 of the 8,014 tests confirmed at a listed SHA match at more than one listed SHA (up to 14).

**Case 2: found only by the history search** (step D; status `fixed`)

1. Collect every commit whose version of the file contains the test.
2. Report the one **closest in time to the first listed SHA** of the project (before or after it). The listed SHA shows roughly when FlakeBench took its snapshot, so the closest matching commit is the most likely one it used.
3. If none of the project's listed SHAs exists, report the **newest** matching commit.
4. `n_matching_commits` records how many commits matched. Of the 87 `fixed` tests, 66 matched in more than one commit (median 2, up to 51).

```
listed SHA:      ----------------X----------------------->  time
matching commits:     a      b       c            d
reported:                            c   (closest to X)
```

**Why the choice matters for Task 3.** All matching commits have the **same test code**, but the rest of the project differs: the code being tested, the other tests, and the dependencies. Flakiness can depend on those. An order-dependent test, for example, needs its polluting test to exist, and a timing test depends on the code it waits for. So two matching commits can behave differently under iDFlakies or NonDex. The reported commit is the best guess, not a proven answer. If a tool does not reproduce a known flaky test at the reported commit, another matching commit is worth trying.

### 5.9 Verdicts (steps E and F)

**Per test** (`status` column):

| Status | Meaning |
|---|---|
| `confirmed` | Matches at a listed SHA, so the SHA file is right for this test |
| `confirmed_via_parent_of_listed` | Matches at the commit just before a listed SHA (not at the listed SHA itself) |
| `confirmed_via_test_name` / `confirmed_via_idoft` | Matches at a SHA from the test name / IDoFT, not from the SHA file |
| `fixed` | No candidate matched; found in the history at the commit in `sha` |
| `near_only` | Best anywhere is ≥ 90% similar, never exact |
| `not_found` | Nothing close (`declared`) or the method was never seen (blank) |
| `not_searched` | *(new)* No class name, and the commit has too many test files to scan |
| `repo_unavailable` | Clone failed (repo deleted or private) |

Other columns: `sha`, `sha_source` (sha_file / test_name / idoft / history), `path`, `module`, `match` (kind), `similarity`, `given_shas_matching`, `n_matching_commits`, `note`.

**Per listed SHA** (`sha_check.csv`):

| Status | Meaning |
|---|---|
| `ok` | At least one test matches at this SHA |
| `exists_but_no_test_matches` | The commit exists, but no FlakeBench test matches there |
| `not_found_on_github` | No such commit |

`sha_check.csv` also has a `note` column (for example `leading "commit " removed`).

### 5.10 Running and resuming (`main`)

- `--all` processes projects smallest first, so early results arrive quickly.
- A project counts as done once `results/per_project/<project>.tests.csv` exists. A rerun skips it, which is how an interrupted run resumes. `--force` redoes it.
- An error in a project is logged as `ERROR`, nothing is written, and the next run retries it.
- `--delete-clones` removes each clone when its project is done.
- `merge()` always rebuilds the four final files from all per-project files. `--merge-only` does just that.

### 5.11 The AI check (`check_near_ai.py`)

A separate script for the tests that are **not** an exact match but have a file to compare: `near_only` (≥90% similar) and `not_found` with `match=declared` (the method exists in the file, but <90% similar). The similarity score can't tell two different cases apart (section 8.7): FlakeBench damaged the code (the commit is right), or a developer changed the test (the commit is wrong). So the script asks a model.

For each selected test it:

1. **downloads** the test file at the commit in `task1_details.csv` from `raw.githubusercontent.com` (cached in `near_ai_cache/`, so reruns don't download again);
2. **extracts the method** from that file. It tokenises the Java (strings, chars and comments are single tokens, so `"http://x"` is never read as a comment), finds `name(…) {`, and takes everything up to the matching `}`, with any annotations above it. It takes the first declaration with that name;
3. **makes a token diff** of the GitHub method and FlakeBench's code (`difflib` on tokens, so whitespace doesn't count);
4. **asks Gemini** (`gemini-3.8-flash`, temperature 0, JSON output) with both versions and the diff. The prompt lists the known kinds of FlakeBench damage and the signs of a real edit, and asks for `same_test`, `different_version` or `unsure`, plus the kinds of difference seen and a one-sentence reason;
5. **writes a row** to `results/near_ai_check.csv` right away. A rerun skips tests already in the file, so an interrupted run resumes, and a test that failed with an API error is retried.

**Selection options:**

| Option | Tests | Count |
|---|---|---:|
| (none) | flaky `near_only` | 74 |
| `--all` | all `near_only`, flaky and non-flaky | 281 |
| `--below1` | similarity below 1.0 with a file to compare: `near_only` < 1.0 and `declared`, flaky and non-flaky | 111 |
| `--unmatched` | `--below1` plus `near_only` rounded to 1.0 (almost all are the 204 spliced rows) | 318 |
| `--ids 22 124 …` | only these ids (combine with an option above) | |
| `--limit N` | stop after N tests | |
| `--dry-run` | print the prompt for the first test, no API call | |

**The key.** The script reads `GEMINI_API_KEY` from the shell or, if not set there, from `.env` next to the script (`GEMINI_API_KEY=…`, `chmod 600`). `.env` must never be shared, committed or published. `GEMINI_MODEL` changes the model. No packages are needed (`urllib` only).

**Output columns** (`near_ai_check.csv`): `id, slug, test_name, label, status, match, similarity, sha, path, verdict, damage_types, reason, n_diff_chunks, model`. `verdict` can also be `github_file_missing` or `method_not_found`.

**Known limitation:** it takes the first method with the test's name, so in a file with inner classes that reuse a name (junit-quickcheck's `shouldHold`), it may compare against the wrong one.

---

## 6. Output files

| File | Contents |
|---|---|
| `results/task1_details.csv` | One row per FlakeBench test (8,574), all columns |
| `results/sha_check.csv` | One row per listed SHA (245) |
| `results/validated_tests.csv` | **The Task 2 CSV**: `project/slug, sha/commit, module, test_name` for every test with a verified commit (confirmed, confirmed_via_*, fixed): **8,131 rows** |
| `results/summary.md` | The counts |
| `results/per_project/` | The same, per project (the resume state) |
| `results/unverified_flaky.csv` | The flaky tests with no verified commit (`near_only`, `not_found`, `repo_unavailable`), with the closest SHA, path and similarity. 110 rows after the hadoop rerun; rebuild with the command in section 9.3 |
| `results/near_ai_check.csv` | The AI check: one row per test with Gemini's verdict (section 5.11) |
| `results/near_rule_check.csv` | The rule-based check of the AI-checked tests: `rule_verified`, the rules used, and what still differs (section 8.7) |
| `results/no_commit_flaky.csv` | The 54 flaky tests with no commit even after the AI check, with the reason and the AI's verdict (section 8.8) |
| `near_ai_cache/` | GitHub files downloaded by the AI check |
| `.env` | The Gemini key (private, `chmod 600`; never share it) |

---

## 7. Results

> These numbers are from the full rerun of 2026-12-12 with the updated script (section 8.6), plus a hadoop rerun after the id bug fix (section 8.5). The previous run's numbers are kept in section 8.6 for comparison.

### 7.1 Tests (all / flaky only)

| Status | All | Flaky |
|---|---:|---:|
| confirmed (at a listed SHA) | 8,006 | 99 |
| confirmed_via_parent_of_listed | 48 | 48 |
| confirmed_via_test_name | 1 | 1 |
| fixed (correct commit found in history) | 76 | 22 |
| near_only | 281 | 74 |
| not_found | 61 | 35 |
| repo_unavailable | 101 | 1 |
| **total** | **8,574** | **280** |

So 8,131 of 8,574 tests (94.8%) have a verified commit, including 170 of the 280 flaky tests (60.7%). No test is `not_searched`. All 48 parent matches are flaky tests: the parent is only used when a test does not match at the listed SHA itself, and non-flaky tests almost always do.

**How the flaky count builds up (280 flaky tests):**

| Step | Adds | Running total |
|---|---:|---:|
| Matches at a listed SHA (77 exact + 22 body) | 99 | 99 (35.4%) |
| Matches at the parent of a listed SHA (the commit before the fix) | +48 | 147 |
| Matches at a SHA found in the test name | +1 | 148 |
| Found by searching the git history | +22 | **170** (exact, `validated_tests.csv`) |
| Matches after the normalization rules (section 8.7, no AI) | +53 | **223** (79.6%, the FlakyLens PR) |

The 99 is low because most listed SHAs are the commits that *fix* the flaky test (section 8.1), so the flaky version is usually the parent. The remaining 57 flaky tests have no commit: 33 are a different version of the test, 14 are not found at any commit, 3 fail the rule check, 6 were not checked, and 1 repository is gone. The AI check (section 8.7) would give 226, but it is not used in any output file.

### 7.2 Listed SHAs

| Status | Count |
|---|---:|
| ok | 235 (pulsar's `commit def26fe2…` is now ok) |
| exists_but_no_test_matches | 6 (RxJava, beam, commercetools, okhttp ×2, trino) |
| not_found_on_github | 3 (2 jackrabbit SVN numbers, 1 RxJava file path) |
| repo_unavailable | 1 (ONSdigital/rm-collection-exercise-service) |

### 7.3 Flaky by category

| Category | n | confirmed | via parent | fixed | near_only | not_found | other | verified |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| test order dependency | 93 | 66 | 2 | 10 | 5 | 9 | 1 (via test name) | 79 |
| async wait | 76 | 11 | 18 | 7 | 27 | 13 | | 36 |
| unordered collections | 41 | 13 | 3 | 0 | 25 | 0 | | 16 |
| concurrency | 37 | 4 | 13 | 3 | 11 | 6 | | 20 |
| time | 33 | 5 | 12 | 2 | 6 | 7 | 1 (repo gone) | 19 |

Unordered collections stays low: 25 of 41 are still `near_only`. The AI check (section 8.7) says all 25 are the same test with only FlakeBench formatting damage (mostly brackets and `Class.` prefixes), so their commit is very likely right.

---

## 8. Findings and nuances

### 8.1 The SHAs are right for non-flaky tests and mostly wrong for flaky ones

- **Non-flaky:** 7,907 of 8,294 (95.3%) are confirmed at a listed SHA.
- **Flaky:** only 99 of 280 (35.4%) are confirmed at a listed SHA, and 39 of those 99 are wildfly's. Another 48 match exactly at the **parent** of a listed SHA (the commit just before the fix), so 147 of 280 (52.5%) are at a listed SHA or its parent. In 68 of the 97 projects with flaky tests, **none** of the project's flaky tests match at any listed SHA; counting parents, it is 41.
- **By category:** test order dependency is the exception (66 of 93 confirmed). For the other four categories, only 33 of 187 are confirmed at a listed SHA (async wait 11/76, unordered collections 13/41, concurrency 4/37, time 5/33), and 79 of 187 at a listed SHA or its parent. A likely reason: an order-dependent test is often fixed somewhere else (in the polluting test or the setup), so its own code doesn't change, while the other kinds are usually fixed by editing the test itself, so the flaky version is an older one. This is a guess, not checked.

This fits how FlakeBench was built. The paper says the non-flaky tests were collected at the same commit as each project's flaky tests, but the flaky test code seems to come from **another snapshot**, most likely the version from before the fix, at the commit where IDoFT detected it. When the history search finds a flaky test (22 cases in the latest run), it is at a different commit from the listed one. For example: appbase `TestMonitor.testMonitor` at `acbff71` instead of `451d412`; astraea `MetricsTest.testBytes` at `f5a9631`; symphony-wdk at `720c786`.

**What this means for Task 3:** running iDFlakies/NonDex at the listed SHA would test a **different version** of most flaky tests than FlakeBench's code. `validated_tests.csv` gives the right commit per test, and the flaky tests often need their own commit.

### 8.2 Four listed "SHAs" are not commits

| Project | Listed value | What it is |
|---|---|---|
| apache/jackrabbit | `1522657`, `1157104` | **Apache SVN revision numbers** (confirmed through the `git-svn-id` lines in the GitHub mirrors). r1157104 is jackrabbit git commit `0a4d47fd` (2011-08-12, "JCR-3051: AbstractLockTest.testLockExpiration fails intermittently", a flaky-test fix). r1522657 is **not a jackrabbit commit at all**: Apache's SVN numbers are shared by every Apache project, and this one is `84cbf043` in **apache/jackrabbit-oak** ("OAK-318 Excerpt support"). Since neither number resolves, the history search found all 48 jackrabbit tests (all non-flaky), so they are `fixed`. With no usable listed SHA to compare times against, it reported the **newest** matching commit for each (rule in 5.8). |
| ReactiveX/RxJava | `src/test/java/rx/internal/operators/OperatorRetryTest.java` | A **file path** pasted into the SHA column |
| apache/pulsar | `commit def26fe2…` | A real SHA with the word "commit " in front. Without the prefix it would probably resolve, but the script takes the file literally. |

**Also in the SHA file (checked 2026-12-12):**

- **Repeats.** The 245 entries are only 175 distinct SHAs. Wildfly's "43 SHAs" are one SHA (`b19048b…`) written 43 times, dubbo's 7 are one SHA, and 14 other projects repeat a SHA 2 to 4 times. It looks like one SHA was written per flaky test, not per project. `sha_check.csv` keeps one row per entry, so the repeats show up there.
- **The pulsar entry is a real commit.** Without the "commit " prefix, `def26fe2…` is pulsar commit "Fixed issues with Prometheus tests. #6256" (2020-02-18). In the first run the script took the text literally, so no test was checked at it; it now removes the prefix (section 5.6).
- **Most listed SHAs are commits that *fix* a flaky test.** We read the commit message of each of the 170 distinct SHAs that exist on GitHub. **116 (68%)** say they fix flakiness ("Fix flaky …", "intermittent", "race", "timeout", …), and many of the other 54 are test fixes in other words ("Lengthened wait period …", "add additional delay …", "update counter before triggering latch"). All 6 `exists_but_no_test_matches` SHAs are such commits:

| Project | Listed SHA | Commit message |
|---|---|---|
| RxJava | `cfa17ae` | Fix error-error race test |
| beam | `00dc941` | Fix parts of flakiness in RateLimitingTest |
| commercetools | `34e0431` | Fix flaky test. (#323) |
| okhttp | `87bfe81` | Fix flaky DuplexTest.duplexWithRedirect |
| okhttp | `afec05a` | Fix flaky recoverFromMultipleCancelReusesConnection |
| trino | `4e70e86` | Fix flaky test TestPrestoDriver::testQueryTimeout() |

**Why this matters.** At a fix commit, the flaky test's code is the **fixed** version, while FlakeBench holds the **flaky** (pre-fix) version, so the two don't match. Non-flaky tests aren't touched by the fix, so they do match. This is the most likely explanation for section 8.1. Supporting numbers (flaky tests with a class name): when a listed commit edited the test's own file, the test is usually *not* confirmed (55 of 64); when it didn't, most confirmed tests fall in this group (28 of 37 confirmed).

**But the parent of the fix is not always FlakeBench's version either.** For 6 `near_only` flaky tests we compared FlakeBench's code with the file at the **parent** of the listed fix commit, which is the version just before the fix. Only 1 became exact (pair-distribution-app `testGenerateNewDayPairs`, a class-less test, so the history search never ran for it). The other 5 stayed `near` at the parent (0.909 to 0.997). So FlakeBench's flaky code was often edited a little even compared with the version just before the fix, or taken from somewhere else (a fork or PR branch). Only 2 of the 33 `fixed` flaky tests landed exactly on the parent of a listed SHA; the "closest in time" rule (5.8) usually picked another commit with the same test code.

### 8.3 204 FlakeBench rows are "spliced" from two methods (new finding)

206 `near_only` tests have similarity **1.0** (rounded) and still don't match exactly. Looking at them shows that FlakeBench's code is the **first line of one method followed by the body of another**:

```java
// FlakeBench row: SizeConstrainedSetPropertyParameterTypesTest.shouldHold
    @Test public void sizeConstrainedSets() {                      // <- line from method A
        @Property public void shouldHold(@Size(min = 2, max = 5) Set<String> items) {   // <- method B
            assertThat(items.size(), lessThanOrEqualTo(5));
        }
```

In the repo, `shouldHold` is a method of a **nested class** inside the test class, and `sizeConstrainedSets` is the real `@Test` that runs it. Other cases are a helper method, such as okhttp's `gzip(String)`, or an anonymous-class override, such as xtext's `getDelimiter()`, each glued under the header of the preceding `@Test`.

- **204 rows**, all labelled non-flaky: junit-quickcheck 85, okhttp 78, xtext-core 40, RxJava 1.
- The "test name" for these is often **not a test at all** (a helper or inner method), so a tool cannot run it by that name.
- This looks like a bug in FlakeBench's method extraction (probably a parser that takes the nearest `@Test` line above a method declaration). It matters because it affects the non-flaky side of the dataset that the classifiers are trained on.

The other 88 `near_only` tests are real near misses. For the 87 flaky ones the median similarity is 0.976 (40 are ≥ 0.98): small differences that match no version in the history. Possible causes are a hand edit when FlakeBench was built, or a version that only existed in a fork or PR the clone doesn't contain.

### 8.4 Wildfly's 42 flaky tests were first missed by the script (fixed and rerun)

All 42 wildfly flaky tests (test order dependency) are named `b19048b72669….<method>`, with no class. That commit exists (checked on GitHub) and has **4,546 test files**, which was over the 4,000-file cap for class-less tests. So in the first run the tests were skipped. A second bug made it worse: the "skipped" note got lost, and they were reported as `not_found`. Four of the names also end in `.2`, which the script read as the method name.

**Fixed in the script (2026-12-12):**

- the cap is raised to 8,000 files;
- a skipped test now gets the status `not_searched` and a note;
- trailing all-digit parts of a name (`.2`) are dropped.

Of the other projects with class-less tests that were not found, only **quarkus** (4,744 test files) was over the old cap. The rest have 145 to 3,804 test files (counted from the GitHub file list at the first listed SHA). So wildfly, quarkus and struts (2 names with `.2`) were rerun.

**After the rerun:** 39 of the 42 wildfly flaky tests are confirmed at `b19048b`, which is also one of wildfly's 43 listed SHAs. The other 3 (`testRejectionEAP6`, `testRejectionEAP7`, `testFireMultipleLevelEvent`) are still `not_found`. All 4 struts tests with SHA-prefixed names are confirmed. Quarkus is unchanged (100 non-flaky confirmed, 1 flaky not found). The numbers in section 7 include the rerun.

### 8.5 Other things to know

- **repo_unavailable:** `ONSdigital/rm-collection-exercise-service` (101 tests, 1 flaky) no longer exists on GitHub, or is private.
- **The matching is strict.** A test is only counted as right if its code is in the file with every token equal. `near_only` is not counted, even at 0.99.
- **"fixed" picks one of several commits.** The same code often exists in 2 or more commits (median 2, up to 51). The script picks the one closest in time to the listed SHA; see section 5.8 for the rule and why it is a best guess.
- **Class-less tests get no history search.** If such a test isn't at a candidate SHA, it's `not_found`, even if some older commit has it.
- **Matching uses the file, not the class.** The script checks that the method text is somewhere in `FooTest.java`. In rare cases the same method text exists in two classes in one file; the module and path are still right.
- **Duplicated rows (329)** are checked independently and usually get the same answer.
- **FlakeBench ids are not unique (bug found and fixed 2026-12-12).** 66 ids are used by two rows, a flaky and a non-flaky test. In 8 cases both rows are in apache/hadoop, and the script stored results by id, so each of those 8 flaky tests (7 test order dependency, 1 async wait) was given its non-flaky partner's result: status `confirmed`, but the path is the partner's file (e.g. `TestFairScheduler.testContinuousScheduling` with path `TestRpcProgramNfs3.java`). The script now keys results by (id, label, test name), and hadoop was rerun. Of the 8 flaky tests: 2 confirmed, 2 fixed, 2 near_only, 2 not_found. So the flaky total went from 174 to 170; section 7 has the corrected numbers.
- **near_only does not mean "almost right".** A check of the 9 flaky near_only tests at 90–95% similarity found 4 that are the same test, damaged by FlakeBench's tooling (a string cut at `//`, an anonymous class body dropped, `Class.` prefixes removed), and 5 that are a different version of the test. Two at 99% differed only in brackets. `check_near_ai.py` asks Gemini to classify these tests the same way; results in section 8.7.

### 8.6 Script change: parents of listed SHAs and pull-request branches (2026-12-12)

Two findings led to a change. First, most listed SHAs are fix commits (8.2), so FlakeBench's flaky version should be in the commit just before them. Second, pulsar's flaky `PrometheusMetricsTest.testPerTopicStats` matches **exactly** at `1f54517`, the parent of the listed `def26fe2`. But both commits are on a pull-request branch, so the history search (`git log --all`) never saw them, and the test was reported `not_found`.

**What changed in `validate_shas.py`:**

1. a leading `commit ` is removed from listed values (`clean_sha`);
2. the parent of each listed SHA is added as a candidate (`parent_of_listed`);
3. the history search also starts from every candidate SHA, not only from branches and tags.

**Test run** (pulsar and pair-distribution-app, scratch output folder, not merged into `results/`):

| Test | Before | After |
|---|---|---|
| pulsar `PrometheusMetricsTest.testPerTopicStats` (concurrency) | not_found | **confirmed_via_parent_of_listed** at `1f54517`, exact |
| pulsar `testAsyncFunction` (concurrency) | near_only | **confirmed_via_parent_of_listed**, exact |
| pulsar `socketTest` (async wait) | near_only | **confirmed_via_parent_of_listed**, exact |
| pair-distribution-app `testGenerateNewDayPairs` (unordered collections) | near_only | **confirmed_via_parent_of_listed**, exact |
| pulsar `testMultiReaderIsAbleToSeekWithTimeOnMiddleOfTopic` (time) | not_found | near_only |

Pulsar's flaky tests went from 4 to 7 exactly matched at a candidate commit (plus 1 `fixed`). The `commit def26fe2…` row in `sha_check.csv` is now `ok`, with 23 tests matching there. Two non-flaky pulsar tests now report `def26fe2` instead of another listed SHA; they match equally well at both, and `def26fe2` comes earlier in the file.

**Full rerun (2026-12-12).** All 98 projects were rerun with the new script; no errors. Before → after:

| | Before | After |
|---|---:|---:|
| Tests with a verified commit | 8,104 | **8,135** |
| Flaky tests with a verified commit | 143 (51.1%) | **174 (62.1%)** |
| confirmed_via_parent_of_listed (all flaky) | — | 48 |
| fixed (all / flaky) | 87 / 33 | 74 / 20 |
| near_only (all / flaky) | 294 / 87 | 279 / 72 |
| not_found (all / flaky) | 75 / 49 | 59 / 33 |
| confirmed (all / flaky) | 8,014 / 107 | 8,012 / 105 |

Some tests that were `fixed` (found by the history search) are now `confirmed_via_parent_of_listed`, because a candidate commit is tried before the history search; for those, the commit may well be the same and only the label changed. The 2 tests that were `confirmed_via_idoft` and 2 flaky tests that were `confirmed` changed status too, most likely because they match more strongly (for example exact instead of body) at a parent. This could not be checked test by test: the old per-test files were not kept (the `mv results results_v1` step was skipped), so the before numbers come from this document only.

### 8.7 AI check of tests below 100% similarity (2026-12-12)

`check_near_ai.py --below1` sends each test with similarity below 1.0 that has a file to compare (near_only below 1.0, and not_found with match=declared) to Gemini (`gemini-3.8-flash`, temperature 0). The model sees the GitHub method at the commit in `task1_details.csv`, FlakeBench's code, and a token diff, and answers `same_test` (only FlakeBench tooling damage, so the commit is right) or `different_version` (a developer edited the test, so FlakeBench's version is at another commit). Output: `results/near_ai_check.csv`.

**Results** (106 of the 111 selected tests; 3 failed with API errors and 2 hadoop tests became near_only after the hadoop rerun; rerunning `--below1` fills them in):

| | same_test | different_version |
|---|---:|---:|
| near_only, all | 56 | 13 |
| near_only, flaky | 55 | 13 |
| declared (<0.90), all | 2 | 35 |
| declared, flaky | 1 | 20 |

Flaky `same_test` by category: unordered collections 25, async wait 24, concurrency 4, time 2, test order dependency 1. Damage types named: `Class.` prefixes removed (most common), brackets added or removed, strings cut at `//` (5 pulsar tests), anonymous class bodies dropped, `final` and annotations, a literal suffix (`2.0D` → `2.0`), and statements duplicated.

**How far to trust it.** Gemini agreed with my hand check on all 8 of the 9 hand-checked tests it covered (4 same_test, 4 different_version). That is not independent: the prompt's list of damage types was written from those same tests. A spot check of 4 other same_test verdicts (#92, #4, #289, #214) found only the stated damage in each. It's still a model's judgment: the `same_test` tests are listed separately and are **not** added to `validated_tests.csv`.

**If accepted**, 56 more flaky tests have a commit, so 226 of 280 (80.7%) flaky tests would have one.

**Rule-based check, no model (`verify_near_rules.py`, 2026-12-13).** To check the AI's verdicts without trusting a model, this script removes each known kind of damage from **both** versions, then requires the remaining tokens to be identical. The rules are: string cut at `//`, anonymous class body, `final`/annotations, literal format (`20_000`, `0xFD`, `2.0D`, `\'`), array initialiser, `Class.`/package prefixes, generic arguments, brackets.

| Flaky tests | Rule check passes | Rule check fails |
|---|---:|---:|
| AI: same_test (56) | **53** | 3 |
| AI: different_version (33) | 0 | 33 |

All 9 hand-checked tests come out as expected. The 3 that fail are:
- #214 cdap: FlakeBench repeats two statements from later in the method;
- #218 fastjson: `new Number[]` missing;
- #289 OpenSearch: the leftover structure of a dropped anonymous class.

These 3 need a look by hand. So **53 of the 56 are confirmed by explicit rules**, which makes 170 + 53 = **223 of 280 (79.6%)**.

The rules were refined on these same tests: a first version passed 35; residual diffs showed missing cases, such as chained prefixes and number formats. But none of the 33 `different_version` tests passes, which is the main check against rules that are too loose. A pass means "identical except for the listed formatting differences", so a real edit that changes only brackets or a class prefix would also pass. Output: `results/near_rule_check.csv` (`rule_verified`, `rules_used`, `residual_diff`). The 53 were added to `results/flakebench_verified_commits.csv` with `match=normalized` (2026-12-13), so it has 8,184 tests, 223 of them flaky; these are the commits in FlakyLens PR #5.

**Limitation.** The script takes the first method with the test's name in the file. For junit-quickcheck's `shouldHold` (one per inner class), this is often the wrong inner class, so several non-flaky `different_version` verdicts there are probably wrong. Among flaky tests, only one has its method name declared twice in the file (#313 `onReceive`, judged `different_version`), so that verdict may be wrong too.

### 8.8 The 54 flaky tests with no commit

After the exact check (170 verified) and the AI check (56 more judged the same test), 54 flaky tests have no commit. They are listed in `results/no_commit_flaky.csv`.

**Why:**

| Reason | Tests |
|---|---:|
| AI says a different version (a developer changed the test) | 33 |
| Not found at any commit | 14 |
| Not checked by the AI yet | 6 |
| Repo gone (ONSdigital/rm-collection-exercise-service) | 1 |

**By project** (24 projects; 4 hold more than half):

| Project | Tests |
|---|---:|
| apache/hadoop | 16 |
| androidx/androidx | 7 |
| cdapio/cdap | 5 |
| wildfly/wildfly | 3 |
| apache/pulsar | 3 |
| graylog2/graylog2-server | 2 |
| apache/ignite | 2 |
| 17 others | 1 each |

**Notes:**

- **hadoop (16):** mostly older versions of tests that use older APIs (e.g. `new MiniDFSCluster(conf, n, true, null)` against today's `MiniDFSCluster.Builder`). Hadoop's early history was split across separate repositories (common, hdfs, mapreduce), so these versions may not be in the current repo at all. Not checked.
- **androidx (7):** none of the 7 has a class in its name, so the history search can't run for them.
- **wildfly (3):** the name starts with a SHA and has no class (`b19048b….testRejectionEAP6`), so they are not searchable either.
- **androidx `onReceive`:** the method name is declared twice in its file, so the AI may have compared the wrong method.
- **The 6 not checked by the AI:**
  - 3 failed with API errors (atlasdb, uaa, hive) and 2 became near_only in the hadoop rerun (`TestPeerCache`); `--below1` checks these 5;
  - cdap `testLogicalTypePreviewRun` has a similarity that rounds to 1.0, so only `--unmatched` includes it.

---

## 9. How to reproduce (all commands)

Everything runs from the repository folder. It needs Python 3 and git; no packages and no GitHub token. The AI check also needs a Gemini API key. Download the inputs first:

```bash
./get_inputs.sh
```

### 9.1 Task 1 and 2: check the SHAs (`validate_shas.py`)

List the projects and their test counts:
```bash
python3 validate_shas.py --list
```

Run everything. This is the run behind section 7; it takes hours, mostly cloning. It resumes: projects already in `results/per_project/` are skipped.
```bash
python3 validate_shas.py --all --delete-clones
```

Redo some projects (after a script change), for example the hadoop rerun after the id bug fix:
```bash
python3 validate_shas.py --projects apache_hadoop --force --delete-clones
```

Rebuild the four final files from the per-project files, without checking anything:
```bash
python3 validate_shas.py --merge-only
```

Start again from scratch. Move the old results away first, or the run resumes from them:
```bash
mv results results_old
python3 validate_shas.py --all --delete-clones
```

`--delete-clones` removes each clone when its project is done (otherwise all 98 clones stay on disk, some of them large). Without it, the clones stay in `clones/` and a rerun is faster.

Outputs: `results/validated_tests.csv` (the Task 2 CSV), `results/task1_details.csv`, `results/sha_check.csv`, `results/summary.md`.

### 9.2 The AI check (`check_near_ai.py`)

Set the key once, in `.env` (private file; never share or commit it):
```bash
printf 'GEMINI_API_KEY=%s\n' 'YOUR_KEY' > .env && chmod 600 .env
```

Or only for the current shell:
```bash
export GEMINI_API_KEY=YOUR_KEY
```

See the prompt for one test without calling the API:
```bash
python3 check_near_ai.py --ids 22 --dry-run
```

Calibration: the 9 tests compared by hand in section 8.7 (expect 4 `same_test`: 22, 124, 161, 239; and 5 `different_version`: 120, 164, 9, 135, 26):
```bash
python3 check_near_ai.py --ids 22 124 161 239 120 164 9 135 26
```

The run behind section 8.7 (every test below 1.0 with a file to compare):
```bash
python3 check_near_ai.py --below1
```

Run the same command again to fill in tests that failed with an API error or became newly selected after a rerun of `validate_shas.py`; tests already done are skipped.

Every unmatched test, including the near_only rows rounded to 1.0:
```bash
python3 check_near_ai.py --unmatched
```

Check the AI verdicts with explicit rules, no model (reads `near_ai_check.csv`, reuses the cached files):
```bash
python3 verify_near_rules.py
```

Start the AI check from scratch:
```bash
mv results/near_ai_check.csv results/near_ai_check_old.csv
python3 check_near_ai.py --below1
```

Output: `results/near_ai_check.csv`. Run `--below1` after `validate_shas.py` has finished, because it reads `results/task1_details.csv`.

### 9.3 Quick summaries

AI verdicts by match type and label:
```bash
python3 -c "import csv,collections;r=list(csv.DictReader(open('results/near_ai_check.csv')));print(collections.Counter((x['match'],x['label']!='non-flaky',x['verdict']) for x in r))"
```

Rebuild `results/unverified_flaky.csv` (flaky tests with no verified commit):
```bash
python3 -c "import csv;r=[x for x in csv.DictReader(open('results/task1_details.csv')) if x['label']!='non-flaky' and x['status'] in ('near_only','not_found','repo_unavailable')];f=['project','slug','test_name','label','status','sha','path','match','similarity','note'];w=csv.DictWriter(open('results/unverified_flaky.csv','w',newline=''),fieldnames=f,extrasaction='ignore');w.writeheader();w.writerows(r);print(len(r))"
```

---

## 10. Summary

1. 8,131 of 8,574 tests (94.8%) have an exact verified commit and module (`validated_tests.csv`), including 170 of the 280 flaky tests. Rule-based normalization (no AI) confirms 53 more flaky tests whose only differences are FlakeBench's formatting damage, so **223 of 280 flaky tests (79.6%)** have a verified commit; these 8,184 tests are in `results/flakebench_verified_commits.csv`, and their commits are added as columns to `FlakeBench_dataset.csv` in https://github.com/UT-SE-Research/FlakyLens/pull/5. Breakdown: 99 at a listed SHA, +48 at its parent = 147, +1 from the test name = 148, +22 from history = 170, +53 normalized = 223. (An AI check would give 226; not used.)
2. The listed SHAs are right for 95% of non-flaky tests but for only 35% of flaky tests (and only 18% outside test order dependency). Another 48 flaky tests match at the commit just before a listed SHA, i.e. before the fix. Flaky test code mostly comes from a different commit than the listed one, which matters for Task 3.
3. Most listed SHAs (116 of 170 distinct, 68%) are commits that **fix** a flaky test, so they hold the fixed code, not FlakeBench's flaky version. The file also repeats SHAs (245 entries, 175 distinct). Four listed SHAs are not commits (2 Apache SVN revision numbers, one of them from a different project, 1 file path, 1 with a "commit " prefix); 6 more exist but no test matches there.
4. Data quality issues in FlakeBench: 107 rows with broken encoding (all repairable), 204 rows spliced from two methods (names that are helpers or inner methods, not tests), 61 names without a class, 64 names starting with a SHA, 329 duplicate rows.
5. When a test matches at several commits, the script reports one (section 5.8); the test code is identical in all of them, but the rest of the project is not.
6. FlakeBench's code was rewritten by a tool that sometimes damages it: strings cut at `//`, anonymous class bodies dropped, `Class.` prefixes removed, brackets changed. Some FlakeBench tests would not compile as stored. Also, 66 FlakeBench ids are used by two rows.
7. 57 flaky tests still have no verified commit: 33 a different version of the test, 14 not found at any commit, 3 fail the rule check, 6 not checked, 1 repo gone. Task 3 (iDFlakies and NonDex at the verified commits) was run separately and is not in this repository.

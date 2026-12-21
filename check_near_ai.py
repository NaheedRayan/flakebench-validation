#!/usr/bin/env python3
"""Ask an LLM (Gemini) whether each near_only test is the same test or a different version.

Background: a near_only test has a version on GitHub that is >=90% similar to
FlakeBench's code but not equal. Two very different things give that score:

  same_test          FlakeBench's copy was damaged by its tooling (brackets added or
                     removed, "Class." prefixes dropped, a string cut at "//", an
                     anonymous class body dropped). The commit is right.
  different_version  A developer changed the test (other calls, values, asserts,
                     variable names). FlakeBench's version is at another commit.

The similarity score cannot tell these apart, so this script shows the model:
the FlakeBench code, the GitHub code at the commit in task1_details.csv, and a
token diff of the two, and asks for a verdict in JSON.

Usage (the key is read from GEMINI_API_KEY in the shell, or from .env next to
this script; .env is private, chmod 600, never share or commit it):
    python3 check_near_ai.py             # flaky near_only tests (72)
    python3 check_near_ai.py --all       # also non-flaky near_only tests (279 in all)
    python3 check_near_ai.py --below1    # every test whose similarity is below 1.0 and that has
                                         # a file to compare: near_only < 1.0 and not_found with
                                         # match=declared, flaky and non-flaky (109)
    python3 check_near_ai.py --unmatched # --below1 plus near_only shown as 1.0 after rounding
                                         # (mostly the spliced rows; 316 in all)
    python3 check_near_ai.py --ids 22 124 --dry-run   # print the prompt, no API call

Output: results/near_ai_check.csv (one row per test; resumes, skipping ids already done).
GitHub files are cached in near_ai_cache/ so a rerun does not download them again.
No packages needed (urllib only). Model: env GEMINI_MODEL, default gemini-3.8-flash.

Caveat: the verdict is a model's judgment. Check a sample by hand before relying on it.
"""
import argparse, csv, difflib, json, os, random, re, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DETAILS = os.path.join(HERE, 'results', 'task1_details.csv')
FLAKEBENCH = os.path.join(HERE, 'FlakeBench_dataset.csv')
OUT = os.path.join(HERE, 'results', 'near_ai_check.csv')
CACHE = os.path.join(HERE, 'near_ai_cache')


def load_env(path=os.path.join(HERE, '.env')):
    """Read KEY=value lines from .env (next to this script) into the environment,
    without overriding variables already set in the shell. .env is private
    (chmod 600): never commit, share or print it."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
MODEL = os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash')
KEY = os.environ.get('GEMINI_API_KEY', '')
FIELDS = ['id', 'slug', 'test_name', 'label', 'status', 'match', 'similarity', 'sha', 'path',
          'verdict', 'damage_types', 'reason', 'n_diff_chunks', 'model']
csv.field_size_limit(10 ** 9)

# ---------------------------------------------------------------- Java tokens
# Strings, chars and comments are single tokens, so "http://x" is never read as a comment.
TOKEN = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/|\w+|\S', re.S)


def tokens(src, keep_comments=False):
    out = [(m.group(), m.start()) for m in TOKEN.finditer(src)]
    if not keep_comments:
        out = [t for t in out if not t[0].startswith(('//', '/*'))]
    return out


def extract_method(src, name):
    """Return the source of the method declaration `name(...) {...}` (with leading
    annotations), or None. A call `name(...);` is skipped because a ';' comes
    before any '{'."""
    toks = tokens(src)
    for i, (t, _) in enumerate(toks):
        if t != name or i + 1 >= len(toks) or toks[i + 1][0] != '(':
            continue
        j = i + 1
        while j < len(toks) and toks[j][0] not in ('{', ';'):
            j += 1
        if j >= len(toks) or toks[j][0] != '{':
            continue
        depth = 0
        for k in range(j, len(toks)):
            if toks[k][0] == '{':
                depth += 1
            elif toks[k][0] == '}':
                depth -= 1
                if depth == 0:
                    # walk back to the start of the line holding the first annotation/modifier
                    start = src.rfind('\n', 0, toks[i][1]) + 1
                    while True:
                        prev = src.rfind('\n', 0, start - 1) + 1
                        line = src[prev:start].strip()
                        if start > 0 and line.startswith('@'):
                            start = prev
                        else:
                            break
                    return src[start:toks[k][1] + 1]
    return None


def token_diff(a_src, b_src, limit=40):
    """Readable list of the token-level differences, GitHub (a) against FlakeBench (b)."""
    a = [t for t, _ in tokens(a_src)]
    b = [t for t, _ in tokens(b_src)]
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    lines = []
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        if op == 'equal':
            continue
        ctx = ' '.join(a[max(0, a1 - 5):a1])
        lines.append(f'- after "...{ctx}": GitHub has [{" ".join(a[a1:a2])[:250]}], '
                     f'FlakeBench has [{" ".join(b[b1:b2])[:250]}]')
    n = len(lines)
    if n > limit:
        lines = lines[:limit] + [f'- ... {n - limit} more differences']
    return '\n'.join(lines), n


# ---------------------------------------------------------------- GitHub
def fetch(slug, sha, path):
    os.makedirs(CACHE, exist_ok=True)
    cpath = os.path.join(CACHE, f'{slug.replace("/", "_")}_{sha[:12]}_{path.replace("/", "_")}')
    if os.path.exists(cpath):
        return open(cpath, encoding='utf-8', errors='replace').read()
    url = f'https://raw.githubusercontent.com/{slug}/{sha}/{path}'
    for a in range(4):
        try:
            data = urllib.request.urlopen(url, timeout=60).read().decode('utf-8', 'replace')
            open(cpath, 'w', encoding='utf-8').write(data)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 ** a)
        except Exception:
            time.sleep(2 ** a)
    return None


# ---------------------------------------------------------------- Gemini
SCHEMA = {
    'type': 'OBJECT',
    'properties': {
        'verdict': {'type': 'STRING', 'enum': ['same_test', 'different_version', 'unsure']},
        'damage_types': {'type': 'ARRAY', 'items': {'type': 'STRING'}},
        'reason': {'type': 'STRING'},
    },
    'required': ['verdict', 'damage_types', 'reason'],
}

PROMPT = """You compare two copies of one Java test method.

COPY A is the real source file on GitHub at a specific commit.
COPY B is from a dataset (FlakeBench). The dataset's code was produced by a tool that
parsed the test and printed it again, and that tool sometimes damages the code.

Decide which is true:
- "same_test": B is A with only tool artifacts. Known artifacts:
  * brackets added or removed, e.g. (a + "@") + b  vs  a + "@" + b, or ("x").equals vs "x".equals
  * a class prefix added or removed, e.g. RequestType.FOO vs FOO, MessageId.earliest vs earliest
  * a string literal cut at "//", e.g. "persistent://a/b" + x  became  "persistent"
  * the body of an anonymous class dropped, e.g. new Function<A, B>() { ... }  became  new Function<A, B>()
  * whitespace, comments, line breaks, annotations, final, explicit generic types like <Integer, Integer>
  * a few statements from another method spliced in by mistake
- "different_version": a developer edited the test, so B comes from another commit. Signs:
  different method calls or APIs, different numbers or string values (not cut at //),
  renamed variables, asserts or statements added or removed, different control flow.
- "unsure": you cannot tell.
- If A and B are clearly two different tests (not one test in two versions), answer
  "different_version" and say so in reason.

One real edit is enough for "different_version", even if most differences are artifacts.
In damage_types, list short names of the differences you saw (e.g. "brackets",
"class prefix", "string cut at //", "anonymous class body", "renamed variable",
"changed value", "added assert", "changed API call"). In reason, give one or two sentences.

Test: {test_name}  (project {slug}, FlakeBench label: {label})

Token differences (A = GitHub, B = FlakeBench):
{diff}

COPY A (GitHub, commit {sha}, file {path}):
```java
{gh}
```

COPY B (FlakeBench):
```java
{fb}
```
"""


def gemini(prompt, retries=6):
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent'
    cfg = {'temperature': 0, 'maxOutputTokens': 1024,
           'responseMimeType': 'application/json', 'responseSchema': SCHEMA}
    body = json.dumps({'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': cfg}).encode()
    for a in range(retries):
        try:
            req = urllib.request.Request(url, body, {'Content-Type': 'application/json', 'x-goog-api-key': KEY})
            d = json.load(urllib.request.urlopen(req, timeout=120))
            parts = d['candidates'][0].get('content', {}).get('parts', [])
            text = ''.join(p.get('text', '') for p in parts)
            if text:
                return json.loads(text)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 503) or a == retries - 1:
                raise RuntimeError(f'HTTP {e.code}: {e.read()[:300]!r}')
        except (json.JSONDecodeError, KeyError):
            if a == retries - 1:
                raise
        time.sleep(2 ** a + random.random())
    raise RuntimeError('no answer from model')


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--all', action='store_true', help='include non-flaky near_only tests')
    ap.add_argument('--below1', action='store_true',
                    help='every test with similarity below 1.0 and a file to compare (flaky and non-flaky)')
    ap.add_argument('--unmatched', action='store_true',
                    help='every near_only or declared test, incl. near_only rounded to 1.0')
    ap.add_argument('--ids', nargs='*', help='only these FlakeBench ids')
    ap.add_argument('--limit', type=int, help='stop after this many tests')
    ap.add_argument('--dry-run', action='store_true', help='print the prompt for the first test, no API call')
    args = ap.parse_args()
    if not KEY and not args.dry_run:
        sys.exit('Set GEMINI_API_KEY in your shell or in .env first (or use --dry-run).')

    allrows = list(csv.DictReader(open(DETAILS, newline='')))
    if args.below1 or args.unmatched:
        # Rows with no similarity (not_found with no file, repo_unavailable) have
        # nothing to compare and are left out.
        rows = [r for r in allrows if r['sha'] and r['path'] and r['similarity']
                and r['match'] in ('near', 'declared')
                and (args.unmatched or float(r['similarity']) < 1.0)]
    else:
        rows = [r for r in allrows if r['status'] == 'near_only']
        if not args.all:
            rows = [r for r in rows if r['label'] != 'non-flaky']
    if args.ids:
        rows = [r for r in rows if r['id'] in set(args.ids)]
    # FlakeBench ids are not unique (a flaky and a non-flaky row can share one),
    # so rows are matched on (id, project, test name, label).
    key = lambda r: (r['id'], r['project'], r['test_name'], r['label'])
    code = {key(r): r['full_code'] for r in csv.DictReader(open(FLAKEBENCH, newline=''))}

    done = set()
    if os.path.exists(OUT) and not args.dry_run:
        done = {(r['id'], r['test_name'], r['label']) for r in csv.DictReader(open(OUT, newline=''))}
    dkey = lambda r: (r['id'], r['test_name'], r['label'])
    todo = [r for r in rows if dkey(r) not in done][:args.limit]
    print(f'{len(rows)} tests selected, {sum(dkey(r) in done for r in rows)} already done, {len(todo)} to check')

    new_file = not os.path.exists(OUT)
    out = None if args.dry_run else open(OUT, 'a', newline='')
    w = None if args.dry_run else csv.DictWriter(out, fieldnames=FIELDS)
    if w and new_file:
        w.writeheader()

    for n, r in enumerate(todo, 1):
        res = {k: r.get(k, '') for k in ('id', 'slug', 'test_name', 'label', 'status', 'match', 'similarity', 'sha', 'path')}
        res['model'] = MODEL
        fb = code.get(key(r), '')
        name = r['test_name'].split('.')[-1]
        src = fetch(r['slug'], r['sha'], r['path']) if r['sha'] and r['path'] else None
        gh = extract_method(src, name) if src else None
        if not src:
            res.update(verdict='github_file_missing', reason='could not download the file at this commit')
        elif not gh:
            res.update(verdict='method_not_found', reason=f'no method named {name} in the GitHub file')
        else:
            diff, nchunks = token_diff(gh, fb)
            res['n_diff_chunks'] = nchunks
            prompt = (PROMPT.replace('{test_name}', r['test_name']).replace('{slug}', r['slug'])
                      .replace('{label}', r['label']).replace('{diff}', diff or '(none)')
                      .replace('{sha}', r['sha']).replace('{path}', r['path'])
                      .replace('{gh}', gh[:12000]).replace('{fb}', fb[:12000]))
            if args.dry_run:
                print(prompt)
                return
            try:
                ans = gemini(prompt)
                res.update(verdict=ans.get('verdict', ''), reason=ans.get('reason', ''),
                           damage_types='; '.join(ans.get('damage_types', [])))
            except Exception as e:
                print(f'  error on id {r["id"]}: {e}  (left out; rerun to retry)')
                continue
        w.writerow(res)
        out.flush()
        print(f'[{n}/{len(todo)}] {res["verdict"]:18} {r["similarity"]}  {r["slug"]}  {r["test_name"]}')

    if out:
        out.close()
        allr = list(csv.DictReader(open(OUT, newline='')))
        from collections import Counter
        print('\nVerdicts so far:', dict(Counter(x['verdict'] for x in allr)))
        print('Written to', OUT)


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""
Task 1: check the commit SHAs for the FlakeBench tests.

For every test in FlakeBench_dataset.csv this script asks:
  "Is there a commit of the project where this test exists with exactly
   the code FlakeBench has for it?"

It first tries the SHAs listed for the project in
filtered_tests_with_owner_sha.csv (the file being checked), then their parents, then SHAs
embedded in test names, then SHAs from IDoFT. If none match, it searches
the history of the test's file for a commit that does.

Matching ignores whitespace and comments (FlakeBench's code was
re-indented, and every non-flaky test has an extra trailing newline).

Usage (from this folder):
    python3 validate_shas.py --projects ktuukkan_marine-api abel533_Mapper swankjesse_dex
    python3 validate_shas.py --all --delete-clones      # every project
    python3 validate_shas.py --merge-only               # rebuild the final CSVs

Results go to results/ ; clones go to clones/ (history only, no file
contents until needed, so they stay small).
"""
# =============================================================================
# HOW THE SCRIPT IS ORGANISED (read top to bottom)
#
#   1. git helpers      - talk to a local copy ("clone") of a GitHub project:
#                         list the files at a commit, read a file's text,
#                         download missing pieces.
#   2. code matching    - decide whether FlakeBench's test code is the same
#                         as the code in a file from the repo.
#   3. input loading    - read the two CSV files and link each FlakeBench
#                         project name to its GitHub address ("slug").
#   4. per project      - check_project(): the main work for one project.
#   5. reporting        - write the per-project CSVs, then merge them into
#                         the final files and summary.md.
#   6. main()           - command-line options and the loop over projects.
#
# A few git words used below:
#   commit / SHA - one saved version of the whole project; the SHA is its
#                  40-character ID (a short SHA is the first 7+ characters).
#   blob         - the contents of one file at one version. Git names it by
#                  its own ID ("oid"), so the same file text has the same oid
#                  in every commit where it did not change.
#   tree         - the list of all files (path + blob oid) at one commit.
# =============================================================================
import argparse, csv, difflib, os, re, shutil, subprocess, sys, time
from collections import defaultdict

csv.field_size_limit(10**9)          # FlakeBench rows hold whole test methods
HERE = os.path.dirname(os.path.abspath(__file__))   # this folder
HEX40 = re.compile(r'^[0-9a-f]{40}$')               # a full commit SHA
# a test name that starts with a SHA, e.g. "af00038...0.SomeTest.testX"
HEXPREFIX = re.compile(r'^([0-9a-f]{7,40})\.(.+)$')
NEAR = 0.90               # similarity counted as a "near" match
MAX_HISTORY_BLOBS = 400   # cap per test class when searching history
MAX_METHOD_ONLY_FILES = 8000  # cap for tests that give no class name
                              # (was 4000; wildfly has 4,546 test files)


def log(*a):
    """Print a progress line with the time in front."""
    print(time.strftime('%H:%M:%S'), *a, flush=True)


# ---------------------------------------------------------------- git helpers
# Network git calls get a time limit and SSH keep-alives, so a stalled
# connection fails (and the project is retried on the next run) instead of
# hanging forever. Your git config sends github.com URLs over SSH.
NET_ENV = {**os.environ, 'GIT_TERMINAL_PROMPT': '0',   # never ask for a password
           'GIT_SSH_COMMAND': 'ssh -o ServerAliveInterval=30 -o ServerAliveCountMax=4 '
                              '-o ConnectTimeout=30'}
FETCH_TIMEOUT = 900      # seconds for one fetch
CLONE_TIMEOUT = 1800     # seconds for one clone


def net_run(cmd, timeout, **kw):
    """Run a git command that uses the network; give up after `timeout` s.

    On a timeout it returns a fake "failed" result (exit code 124) instead
    of crashing, so the caller sees a normal failure.
    """
    try:
        return subprocess.run(cmd, capture_output=True, text=True, env=NET_ENV,
                              timeout=timeout, **kw)
    except subprocess.TimeoutExpired:
        log(f'  network timeout after {timeout}s: git {cmd[3] if len(cmd) > 3 else ""}')
        return subprocess.CompletedProcess(cmd, 124, '', 'timeout')

def clean_sha(text):
    """A listed SHA as git can use it.

    Removes surrounding spaces and a leading word "commit" (one pulsar entry
    is "commit def26fe2..."). Anything else is left as it is.
    """
    return re.sub(r'^commit\s+', '', text.strip(), flags=re.I)


class Repo:
    """A local clone of one GitHub project, plus small helpers to read it.

    The clone is "blobless": it has every commit and every file list, but
    file contents are downloaded only when we ask for them.
    """
    def __init__(self, path):
        self.path = path
        self._cat = None      # long-running "git cat-file" process (see blob())
        self._trees = {}      # commit SHA -> file list, so each is read once

    def git(self, *args, check=True, input=None):
        """Run a local git command in this clone and return its output."""
        r = subprocess.run(['git', '-C', self.path, *args], capture_output=True,
                           text=True, input=input)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:3])}: {r.stderr.strip()[:300]}")
        return r.stdout

    def resolve(self, sha):
        """Full commit SHA for a full or short SHA, fetching it if needed."""
        sha = clean_sha(sha)
        def rp():
            # "rev-parse --verify X^{commit}" prints the full SHA if X is a
            # commit this clone knows, and fails otherwise
            r = subprocess.run(['git', '-C', self.path, 'rev-parse', '--verify', '-q',
                                sha + '^{commit}'], capture_output=True, text=True)
            return r.stdout.strip() if r.returncode == 0 else None
        full = rp()
        if full is None and HEX40.match(sha):
            # commit not on any branch (for example from a closed PR): ask GitHub
            # (this only works with a full 40-character SHA)
            net_run(['git', '-C', self.path, 'fetch', '-q', '--filter=blob:none',
                     'origin', sha], FETCH_TIMEOUT)
            full = rp()
        return full           # None means: this SHA does not exist on GitHub

    def parents(self, sha):
        """Full SHAs of a commit's parents (usually one; two for a merge)."""
        return self.git('rev-parse', sha + '^@', check=False).split()

    def commit_time(self, sha):
        """When the commit was made, in seconds since 1970."""
        return int(self.git('show', '-s', '--format=%ct', sha).strip())

    def tree(self, sha):
        """[(path, blob_oid)] for every file at a commit (cached)."""
        if sha not in self._trees:
            # each output line looks like: "100644 blob <oid>\t<path>"
            out = self.git('ls-tree', '-r', '--full-tree', sha)
            files = []
            for line in out.splitlines():
                meta, path = line.split('\t', 1)
                _, typ, oid = meta.split()
                if typ == 'blob':          # skip submodules ("commit" entries)
                    files.append((path, oid))
            self._trees[sha] = files
        return self._trees[sha]

    def prefetch(self, oids):
        """Download missing blobs in batches instead of one by one."""
        oids = list(dict.fromkeys(oids))   # remove duplicates, keep order
        if not oids:
            return
        # --missing=print lists missing objects without fetching them
        # (missing ones are printed with a "?" in front)
        r = subprocess.run(['git', '-C', self.path, 'rev-list', '--objects', '--no-walk',
                            '--missing=print', '--stdin'], input='\n'.join(oids) + '\n',
                           capture_output=True, text=True)
        missing = [l[1:] for l in r.stdout.splitlines() if l.startswith('?')]
        if r.returncode != 0:      # fall back: assume all are missing
            missing = oids
        # ask GitHub for 300 file versions per request; "noop" negotiation
        # stops git from first sending its whole list of known commits
        for i in range(0, len(missing), 300):
            net_run(['git', '-C', self.path, '-c', 'fetch.negotiationAlgorithm=noop',
                     'fetch', '-q', '--no-tags', '--no-write-fetch-head',
                     '--recurse-submodules=no', '--filter=blob:none', 'origin',
                     *missing[i:i + 300]], FETCH_TIMEOUT)

    def blob(self, oid):
        """Return the text of one file version (blob)."""
        # One "git cat-file --batch" process stays open for the whole
        # project: we write an oid, it answers "<oid> blob <size>\n<bytes>\n".
        # Much faster than starting a new git process for every file.
        if self._cat is None:
            self._cat = subprocess.Popen(['git', '-C', self.path, 'cat-file', '--batch'],
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._cat.stdin.write((oid + '\n').encode())
        self._cat.stdin.flush()
        header = self._cat.stdout.readline().decode()
        if header.endswith('missing\n'):
            # download failed (network or rate limit): stop this project rather
            # than record its tests as "not found"; a rerun retries it
            raise RuntimeError(f'could not download file version {oid[:12]}')
        size = int(header.split()[2])
        data = self._cat.stdout.read(size)
        self._cat.stdout.read(1)              # the newline after the contents
        return data.decode('utf-8', 'replace')

    def close(self):
        """Stop the cat-file process."""
        if self._cat:
            self._cat.stdin.close()
            self._cat.wait()


def clone(slug, dest):
    """Clone github.com/<slug> into dest (history only). False if it fails.

    If dest already holds a clone (for example from an interrupted run),
    it is reused.
    """
    if os.path.isdir(os.path.join(dest, '.git')):
        return True
    log(f'  cloning {slug} (history only) ...')
    # --filter=blob:none : no file contents now, only commits and file lists
    # --no-checkout      : do not write the project's files to disk
    r = net_run(['git', 'clone', '-q', '--filter=blob:none', '--no-checkout',
                 f'https://github.com/{slug}.git', dest], CLONE_TIMEOUT)
    if r.returncode != 0:
        # repo deleted, renamed to private, or network problem
        log('  clone failed:', r.stderr.strip()[:200])
        shutil.rmtree(dest, ignore_errors=True)
        return False
    return True


# ------------------------------------------------------------ code matching
# The idea: turn both texts into a "normalised" form (no comments, no
# whitespace at all) and check whether FlakeBench's test appears inside the
# repo file. Re-indentation, blank lines and edited comments then make no
# difference, but any change to the actual code does.
def strip_comments(src):
    """Remove // and /* */ comments, keeping string and char literals."""
    # Walk through the text character by character so that "//" inside a
    # string (for example a URL "http://...") is not mistaken for a comment.
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith('"""', i):          # Java text block: copy as is
            j = src.find('"""', i + 3)
            j = n if j < 0 else j + 3
            out.append(src[i:j]); i = j
        elif c == '"' or c == "'":            # string or char: copy as is
            j = i + 1
            while j < n and src[j] != c and src[j] != '\n':
                j += 2 if src[j] == '\\' else 1   # skip escaped chars like \"
            out.append(src[i:j + 1]); i = j + 1
        elif src.startswith('//', i):         # line comment: skip to line end
            j = src.find('\n', i)
            i = n if j < 0 else j
        elif src.startswith('/*', i):         # block comment: skip to */
            j = src.find('*/', i + 2)
            i = n if j < 0 else j + 2
        else:                                 # ordinary code: keep
            out.append(c); i += 1
    return ''.join(out)


def norm(src):
    """Normalised code: comments removed, then every space/newline/tab removed."""
    return re.sub(r'\s+', '', strip_comments(src))


def without_annotations(code):
    """Normalised code with leading annotations (@Test etc.) removed."""
    # Some FlakeBench entries have an extra or different "@Test(...)" line
    # above the method; this form lets the method body still match.
    return norm(re.sub(r'^\s*(@[\w.]+(\([^)]*\))?\s*)+', '', strip_comments(code)))


def extract_methods(src, method):
    """Normalised text of each declaration of `method` in a source file.

    Works on the comment-free source with spaces still in place, so the
    method name can be told apart from the word before it ("void foo(").
    """
    # Used only when there is no exact match, to measure how close the
    # nearest version of the method is.
    code = strip_comments(src)
    found = []
    # the name followed by "(", and not part of a longer name or "x.name("
    for m in re.finditer(r'(?<![\w.$])' + re.escape(method) + r'\s*\(', code):
        brace = code.find('{', m.end())
        semi = code.find(';', m.end())
        if brace < 0 or (0 <= semi < brace):
            continue          # a call, not a declaration
        # count { and } to find the closing brace of the method body
        depth, j = 0, brace
        while j < len(code):
            if code[j] == '{':
                depth += 1
            elif code[j] == '}':
                depth -= 1
                if depth == 0:
                    break
            j += 1
        found.append(norm(code[m.start():j + 1]))
    return found


def fix_encoding(text):
    """Undo UTF-8 text that was misread as Latin-1 ("英国" shown as "è±å½").

    Returns the repaired text, or None if the text is plain ASCII or is not
    broken in this way. In FlakeBench all 107 rows with non-ASCII code are
    broken like this, and all of them repair cleanly.
    """
    if text.isascii():
        return None
    # turn the wrong characters back into the original bytes, then read
    # those bytes correctly as UTF-8; if that fails, the text was not broken
    for enc in ('latin-1', 'cp1252'):
        try:
            fixed = text.encode(enc).decode('utf-8')
            return fixed if fixed != text else None
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return None


def prepare(full_code):
    """Normalised forms of a FlakeBench test, plus repaired forms if needed."""
    # Done once per test, so compare() does not redo the work for every file.
    #   n   = normalised code           n2  = same without leading annotations
    #   nf  = n after encoding repair   n2f = n2 after encoding repair
    fixed = fix_encoding(full_code)
    return {'n': norm(full_code), 'n2': without_annotations(full_code),
            'nf': norm(fixed) if fixed else None,
            'n2f': without_annotations(fixed) if fixed else None}


MATCH = ('exact', 'body', 'encoding')   # the kinds that count as a match


def compare(fbt, method, file_text):
    """Return (kind, similarity): exact | body | encoding | near | declared | absent.

    encoding = matches only after repairing FlakeBench's broken text.
    """
    # The checks go from strongest to weakest; the first one that holds wins.
    #   exact    - the whole normalised test is inside the file
    #   body     - it is, once leading annotations are ignored
    #   encoding - it is, once FlakeBench's broken characters are repaired
    #   near     - the method exists and is >= 90% similar (NOT a match)
    #   declared - the method exists but is less similar
    #   absent   - the file has no method with that name
    n_file = norm(file_text)
    fb_norm = fbt['n']
    if fb_norm in n_file:
        return 'exact', 1.0
    if fbt['n2'] and fbt['n2'] in n_file:
        return 'body', 1.0
    if fbt['nf'] and (fbt['nf'] in n_file or fbt['n2f'] in n_file):
        return 'encoding', 1.0
    if fbt['nf']:
        fb_norm = fbt['nf']     # measure similarity on the repaired text
    decls = extract_methods(file_text, method)
    if not decls:
        return 'absent', 0.0
    # compare from the method name onwards (skips annotations at the top)
    target = fb_norm[fb_norm.find(method + '('):] if method + '(' in fb_norm else fb_norm
    best = 0.0
    for d in decls:
        # difflib ratio: 1.0 = identical, 0.0 = nothing in common. The two
        # quick_ratio checks are cheap upper bounds that skip hopeless cases.
        sm = difflib.SequenceMatcher(None, target[:20000], d[:20000], autojunk=False)
        if sm.real_quick_ratio() > best and sm.quick_ratio() > best:
            best = max(best, sm.ratio())
    return ('near' if best >= NEAR else 'declared'), round(best, 3)


# used to pick the best result when a test is compared with several files
RANK = {'exact': 6, 'body': 5, 'encoding': 4, 'near': 3, 'declared': 2, 'absent': 1}


def module_of(path, tree_paths):
    """Nearest folder above the file that has a pom.xml / build.gradle."""
    # e.g. "core/src/test/java/a/BTest.java" with "core/pom.xml" -> "core".
    # "." means the project root (a single-module project).
    d = os.path.dirname(path)
    while True:
        for b in ('pom.xml', 'build.gradle', 'build.gradle.kts', 'build.xml'):
            if (f'{d}/{b}' if d else b) in tree_paths:
                return d or '.'
        if not d:
            break
        d = os.path.dirname(d)          # go one folder up
    # no build file anywhere: guess from the "src/" folder, else unknown
    k = path.find('src/')
    return path[:k].rstrip('/') or '.' if k >= 0 else '?'


def is_test_path(p):
    """True for .java files that look like test code."""
    return p.endswith('.java') and re.search(r'(^|/)(src/)?test|Test', p) is not None


# ------------------------------------------------------------- input loading
def load_inputs(args):
    """Read the inputs.

    Returns:
      rows    - every FlakeBench row (id, project, test_name, label, full_code, ...)
      shafile - {"owner/repo": [listed SHAs]} from filtered_tests_with_owner_sha.csv
      slug_of - {FlakeBench project name: "owner/repo"}
      idoft   - {(owner/repo lowercased, "Class.method"): {SHAs}} from IDoFT
    """
    rows = list(csv.DictReader(open(os.path.join(HERE, 'FlakeBench_dataset.csv'))))
    # the SHA file has no header; each line is "owner/repo,sha1;sha2;..."
    shafile = {}
    with open(os.path.join(HERE, 'filtered_tests_with_owner_sha.csv')) as f:
        for line in f:
            line = line.strip()
            if line:
                slug, shas = line.split(',', 1)
                shafile[slug] = [s.strip() for s in shas.split(';') if s.strip()]
    # dataset project name -> GitHub slug
    # FlakeBench usually writes "owner_repo" for "owner/repo"; when it does
    # not, fall back to the repo name alone if exactly one slug has it
    by_key = {s.replace('/', '_').lower(): s for s in shafile}
    by_repo = defaultdict(list)
    for s in shafile:
        by_repo[s.split('/')[1].lower()].append(s)
    slug_of = {}
    for p in {r['project'] for r in rows}:
        s = by_key.get(p.lower())
        if not s and len(by_repo.get(p.lower(), [])) == 1:
            s = by_repo[p.lower()][0]
        slug_of[p] = s
    # IDoFT records the commit where each flaky test was detected; we use
    # those commits as extra candidates for the same test
    idoft = defaultdict(set)   # (slug lower, Class.method) -> SHAs
    if args.idoft and os.path.exists(args.idoft):
        for d in csv.DictReader(open(args.idoft)):
            fq = d['Fully-Qualified Test Name (packageName.ClassName.methodName)']
            slug = d['Project URL'].rstrip('/').split('github.com/')[-1].lower()
            idoft[(slug, '.'.join(fq.split('.')[-2:]))].add(d['SHA Detected'].strip())
    return rows, shafile, slug_of, idoft


def split_name(test_name):
    """(class or None, method, sha embedded in the name or None)."""
    # "pkg.FooTest.testBar"           -> ("FooTest", "testBar", None)
    # "testBar"                       -> (None, "testBar", None)   no class given
    # "af00038.pkg.FooTest.testBar"   -> ("FooTest", "testBar", "af00038")
    m = HEXPREFIX.match(test_name)
    embedded = None
    if m:
        embedded, test_name = m.group(1), m.group(2)
    parts = test_name.split('.')
    # drop empty or all-digit tails: "testBind.2" and "testBind.2." are
    # repeated runs of testBind (a Java method name cannot be all digits)
    while len(parts) > 1 and (parts[-1] == '' or parts[-1].isdigit()):
        parts.pop()
    method = parts[-1]
    cls = parts[-2] if len(parts) >= 2 else None
    return cls, method, embedded


# ------------------------------------------------------------- per project
# columns of results/per_project/<project>.shas.csv and sha_check.csv
SHA_FIELDS = ['project', 'slug', 'listed_sha', 'resolves_to', 'status', 'tests_matched', 'note']
# columns of results/per_project/<project>.tests.csv and task1_details.csv
FIELDS = ['id', 'project', 'slug', 'test_name', 'label', 'status', 'sha', 'sha_source',
          'module', 'path', 'match', 'similarity', 'given_shas_matching',
          'n_matching_commits', 'note']


def check_project(project, prows, slug, given, idoft, args):
    """Check every FlakeBench test of one project.

    prows = the project's FlakeBench rows; given = its SHAs from the SHA file.
    Returns (one result row per test, one result row per listed SHA).

    Steps:
      A. clone the repo
      B. collect candidate SHAs (SHA file, then their parents, then test names, then IDoFT)
      C. at each candidate commit, compare each test with its class file
      D. for tests still unmatched, search every past version of the file
      E. give each test a verdict (status, SHA, module, note)
      F. give each listed SHA a verdict
    """
    out = []
    base = {'project': project, 'slug': slug or ''}
    # FlakeBench ids are NOT unique: 66 ids are used by two rows (a flaky and a
    # non-flaky test), 8 of them inside apache/hadoop. So results are keyed by
    # (id, label, test name), which is unique, and never by the id alone.
    for r in prows:
        r['_k'] = f"{r['id']}|{r['label']}|{r['test_name']}"
    # no GitHub address known for this project: nothing can be checked
    if not slug:
        for r in prows:
            out.append({**base, 'id': r['id'], 'test_name': r['test_name'], 'label': r['label'],
                        'status': 'no_slug', 'note': 'project not in SHA file'})
        return out, []

    # --- A. clone --------------------------------------------------------
    dest = os.path.join(args.clones, slug.replace('/', '__'))
    if not clone(slug, dest):
        for r in prows:
            out.append({**base, 'id': r['id'], 'test_name': r['test_name'], 'label': r['label'],
                        'status': 'repo_unavailable', 'note': 'clone failed'})
        return out, [{'project': project, 'slug': slug, 'listed_sha': s, 'resolves_to': '',
                      'status': 'repo_unavailable', 'tests_matched': 0} for s in given]
    repo = Repo(dest)

    # --- B. candidate SHAs -----------------------------------------------
    # candidate SHAs, in priority order, with where they came from
    cands = []   # (given text, full sha or None, source)
    seen = set()
    def add(s, src):
        if s in seen:
            return
        seen.add(s)
        cands.append((s, repo.resolve(s), src))   # full SHA, or None if missing
    for s in given:
        add(s, 'sha_file')
    # The parent of each listed SHA: the project just before that commit.
    # Most listed SHAs are commits that FIX a flaky test, so the parent
    # still has the flaky version that FlakeBench stores. Listed SHAs come
    # first, so on an equally good match the listed SHA is reported.
    for text, full, src in list(cands):
        if src == 'sha_file' and full:
            for p in repo.parents(full):
                add(p, 'parent_of_listed')
    tests = []   # (FlakeBench row, class, method, SHA embedded in the name)
    for r in prows:
        cls, method, emb = split_name(r['test_name'])
        tests.append((r, cls, method, emb))
        if emb:
            add(emb, 'test_name')
        if cls:
            for s in idoft.get((slug.lower(), f'{cls}.{method}'), ()):
                add(s, 'idoft')
    log(f'  {len(prows)} tests, {len(cands)} candidate SHAs '
        f'({sum(1 for c in cands if c[1])} exist in the repo)')

    # normalised forms of every test's FlakeBench code, made once
    fb = {}
    for r, cls, method, emb in tests:
        fb[r['_k']] = prepare(r['full_code'])

    # --- C. compare at each candidate commit -----------------------------
    # results[id][full_sha] = (kind, sim, path)
    results = defaultdict(dict)
    for text, full, src in cands:
        if not full:
            continue                  # SHA does not exist: nothing to compare
        files = repo.tree(full)
        # index the .java files by class name: "a/b/FooTest.java" -> "FooTest"
        by_base = defaultdict(list)
        for p, oid in files:
            if p.endswith('.java'):
                by_base[os.path.basename(p)[:-5]].append((p, oid))
        # work out which file versions we will read, and download them all
        # in one go (want: blob oid -> path)
        want = {}
        for r, cls, method, emb in tests:
            if cls:
                for p, oid in by_base.get(cls, []):
                    want[oid] = p
        # tests without a class name: we must look through all test files
        method_only = [t for t in tests if not t[1]]
        test_files = [(p, oid) for p, oid in files if is_test_path(p)]
        if method_only:
            if len(test_files) <= MAX_METHOD_ONLY_FILES:
                for p, oid in test_files:
                    want[oid] = p
        repo.prefetch(list(want))
        cache = {}                    # oid -> text, for this commit
        def text_of(oid):
            if oid not in cache:
                cache[oid] = repo.blob(oid)
            return cache[oid]
        for r, cls, method, emb in tests:
            # pool = the files this test could be in
            if cls:
                pool = by_base.get(cls, [])
            elif len(test_files) <= MAX_METHOD_ONLY_FILES:
                # only files that mention the method name at all
                pool = [(p, o) for p, o in test_files if method + '(' in text_of(o)]
            else:
                pool = []
            # keep the best result over all files in the pool
            best = ('absent', 0.0, '')
            for p, oid in pool:
                kind, sim = compare(fb[r['_k']], method, text_of(oid))
                if (RANK[kind], sim) > (RANK[best[0]], best[1]):
                    best = (kind, sim, p)
            if not pool and not cls and len(test_files) > MAX_METHOD_ONLY_FILES:
                best = ('absent', 0.0, 'SKIPPED_TOO_MANY_FILES')
            results[r['_k']][full] = best

    # --- D. history search -----------------------------------------------
    # history search for tests not matched exactly at any candidate
    src_of = {}                       # full SHA -> where the candidate came from
    for text, full, src in cands:
        if full and full not in src_of:
            src_of[full] = src
    # time of the first listed SHA: if several past commits match, we pick
    # the one closest in time to it (most likely the version FlakeBench used)
    given_full = [full for text, full, src in cands if src == 'sha_file' and full]
    ref_time = repo.commit_time(given_full[0]) if given_full else None
    starts = list(dict.fromkeys(full for text, full, src in cands if full))
    hist = {}   # test id -> ((commit, time, path, blob), number of matching commits, kind)
    # group unmatched tests by class, so each class's history is read once
    by_class = defaultdict(list)
    for r, cls, method, emb in tests:
        ok = any(v[0] in MATCH for v in results[r['_k']].values())
        if not ok and cls and not args.no_history:
            by_class[cls].append((r, method))
    for cls, items in by_class.items():
        # every commit (on any branch) that changed a file named <cls>.java,
        # anywhere in the repo. Output, per commit:
        #   @<commit sha> <time>
        #   :<old mode> <new mode> <old blob> <new blob> <change>\t<path>
        # Start from every branch and tag (--all) AND from every candidate
        # SHA: some listed SHAs sit on a pull-request branch that no branch
        # or tag contains, and their earlier commits would be missed.
        raw = repo.git('log', '--all', *starts, '--format=@%H %ct', '--raw', '--no-abbrev',
                       '--no-renames', '--', f':(glob)**/{cls}.java', check=False)
        versions = []     # (commit, time, path, blob)
        commit = ctime = None
        for line in raw.splitlines():
            if line.startswith('@'):
                commit, ctime = line[1:].split()
                ctime = int(ctime)
            elif line.startswith(':'):
                meta, path = line.split('\t', 1)
                newoid = meta.split()[3]
                if not newoid.startswith('0000000'):   # all zeros = file deleted
                    versions.append((commit, ctime, path, newoid))
        # each distinct file version once, at most MAX_HISTORY_BLOBS of them
        blobs = list(dict.fromkeys(v[3] for v in versions))[:MAX_HISTORY_BLOBS]
        repo.prefetch(blobs)
        texts = {b: repo.blob(b) for b in blobs}
        for r, method in items:
            # which versions contain this test (exact / body / encoding)?
            kinds = {b: compare(fb[r['_k']], method, t)[0] for b, t in texts.items()}
            good = [v for v in versions if kinds.get(v[3]) in MATCH]
            if good:
                if ref_time is not None:
                    good.sort(key=lambda v: abs(v[1] - ref_time))   # closest in time
                else:
                    good.sort(key=lambda v: -v[1])                   # newest
                hist[r['_k']] = (good[0], len(good), kinds[good[0][3]])
            note = f'searched {len(blobs)} versions of {cls}.java'
            if len(dict.fromkeys(v[3] for v in versions)) > MAX_HISTORY_BLOBS:
                note += ' (capped)'
            hist.setdefault(r['_k'] + '_note', note)

    # --- E. per-test verdicts --------------------------------------------
    # per-test verdicts
    for r, cls, method, emb in tests:
        res = results[r['_k']]
        row = {**base, 'id': r['id'], 'test_name': r['test_name'], 'label': r['label']}
        # which listed SHAs (short form) contain this test
        given_hits = [full[:12] for text, full, src in cands
                      if src == 'sha_file' and full and res.get(full, ('absent',))[0] in MATCH]
        row['given_shas_matching'] = ';'.join(dict.fromkeys(given_hits))
        # best candidate, preferring SHA-file SHAs on ties
        order = [full for text, full, src in cands if full]
        best_full, best = None, ('absent', 0.0, '')
        for full in order:
            v = res.get(full)
            if v and (RANK[v[0]], v[1]) > (RANK[best[0]], best[1]):
                best_full, best = full, v
        if best[0] in MATCH:
            # found at a candidate SHA
            src = src_of[best_full]
            row['status'] = 'confirmed' if src == 'sha_file' else f'confirmed_via_{src}'
            row.update(sha=best_full, sha_source=src, path=best[2], match=best[0],
                       similarity=best[1])
        elif r['_k'] in hist:
            # not at any candidate, but found in the file's history
            (c, t, p, b), cnt, kind = hist[r['_k']]
            row.update(status='fixed', sha=c, sha_source='history', path=p, match=kind,
                       similarity=1.0, n_matching_commits=cnt)
        else:
            # no match anywhere; record the closest thing we saw
            row['status'] = 'near_only' if best[0] == 'near' else 'not_found'
            # The "skipped" marker is an 'absent' result, so the loop above
            # never picks it as best. Check for it separately: a test that
            # was never searched must not be reported as "not found".
            if best[0] == 'absent' and any(v[2] == 'SKIPPED_TOO_MANY_FILES'
                                           for v in res.values()):
                row['status'] = 'not_searched'
                best = ('absent', 0.0, 'SKIPPED_TOO_MANY_FILES')
            if best_full and best[0] != 'absent':
                row.update(sha=best_full, sha_source=src_of[best_full], path=best[2],
                           match=best[0], similarity=best[1])
        # notes explaining anything unusual about this row
        notes = []
        if fb[r['_k']]['nf']:
            notes.append('FlakeBench text has broken encoding (UTF-8 read as Latin-1)')
        if not cls:
            notes.append('test_name has no class')
        if emb:
            notes.append(f'test_name starts with SHA {emb[:12]}')
        if r['_k'] + '_note' in hist:
            notes.append(hist[r['_k'] + '_note'])
        if best[2] == 'SKIPPED_TOO_MANY_FILES':
            notes.append('no class name and too many test files to scan')
            row['path'] = ''
        row['note'] = '; '.join(notes)
        # module = build folder of the test file at the chosen commit
        if row.get('sha') and row.get('path'):
            tp = {p for p, _ in repo.tree(row['sha'])}
            row['module'] = module_of(row['path'], tp)
        out.append(row)

    # --- F. per listed SHA -----------------------------------------------
    # ok                         - at least one test matches at this SHA
    # exists_but_no_test_matches - the commit exists, but no test matches there
    # not_found_on_github        - no such commit
    shas = []
    for s in given:
        full = repo.resolve(s)
        matched = sum(1 for r in out if full and r.get('sha') == full and r['status'] == 'confirmed')
        any_match = sum(1 for r in out if full and full[:12] in (r.get('given_shas_matching') or ''))
        shas.append({'project': project, 'slug': slug, 'listed_sha': s, 'resolves_to': full or '',
                     'status': ('ok' if any_match else 'exists_but_no_test_matches') if full
                     else 'not_found_on_github',
                     'tests_matched': any_match,
                     'note': 'leading "commit " removed' if clean_sha(s) != s.strip() else ''})
    repo.close()
    return out, shas


# ---------------------------------------------------------------- reporting
def write_csv(path, rows, fields):
    """Write a list of dicts as a CSV with the given columns."""
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)


def merge(outdir):
    """Join all per-project CSVs into the final files and write summary.md.

    results/task1_details.csv  - one row per FlakeBench test, all columns
    results/sha_check.csv      - one row per SHA listed in the SHA file
    results/validated_tests.csv- the CSV Prof. Rahman asked for
    results/summary.md         - the counts
    """
    per = os.path.join(outdir, 'per_project')
    tests, shas = [], []
    for fn in sorted(os.listdir(per)):
        if fn.endswith('.tests.csv'):
            tests += list(csv.DictReader(open(os.path.join(per, fn))))
        elif fn.endswith('.shas.csv'):
            shas += list(csv.DictReader(open(os.path.join(per, fn))))
    tests.sort(key=lambda r: int(r['id']))      # back in FlakeBench order
    write_csv(os.path.join(outdir, 'task1_details.csv'), tests, FIELDS)
    write_csv(os.path.join(outdir, 'sha_check.csv'), shas,
              SHA_FIELDS)
    # the file Prof. Rahman asked for (only tests with a verified commit)
    with open(os.path.join(outdir, 'validated_tests.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['project/slug', 'sha/commit', 'module', 'test_name'])
        for r in tests:
            if r['status'] in ('confirmed', 'fixed') or r['status'].startswith('confirmed_via'):
                w.writerow([r['slug'], r['sha'], r['module'], r['test_name']])

    def count(rs, key):
        """{value: how many rows have it}, most common first."""
        c = defaultdict(int)
        for r in rs:
            c[r[key]] += 1
        return dict(sorted(c.items(), key=lambda kv: -kv[1]))
    flaky = [r for r in tests if r['label'] != 'non-flaky']
    lines = ['# Task 1 summary', '',
             f'Projects checked: {len({r["project"] for r in tests})}',
             f'Tests checked: {len(tests)} ({len(flaky)} flaky)', '',
             '## Test status (all / flaky only)', '']
    a, b = count(tests, 'status'), count(flaky, 'status')
    for k in a:
        lines.append(f'- {k}: {a[k]} / {b.get(k, 0)}')
    lines += ['', '## Listed SHAs (filtered_tests_with_owner_sha.csv)', '']
    for k, v in count(shas, 'status').items():
        lines.append(f'- {k}: {v}')
    lines += ['', 'Status meanings: confirmed = matches at a SHA from the SHA file; '
              'confirmed_via_idoft / _test_name / _parent_of_listed = matches at a SHA found elsewhere (parent_of_listed = the commit just before a listed SHA); '
              'fixed = found by searching the file history; match=encoding means it matched only after repairing broken text in FlakeBench; near_only = only a >=90% similar '
              'version found; not_found = no matching version found; not_searched = no class name and too many test files to scan.']
    open(os.path.join(outdir, 'summary.md'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))


def main():
    # ---- 1. Read the command-line options -------------------------------
    # Typical runs:
    #   python3 validate_shas.py --list                      show project names
    #   python3 validate_shas.py --projects finos_symphony-wdk   one project
    #   python3 validate_shas.py --all                       every project
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--projects', nargs='*', default=[],
                    help='dataset project names, e.g. ktuukkan_marine-api')
    ap.add_argument('--all', action='store_true', help='every project, smallest first')
    ap.add_argument('--list', action='store_true', help='list projects and exit')
    ap.add_argument('--force', action='store_true', help='redo projects already done')
    ap.add_argument('--delete-clones', action='store_true',
                    help='delete each clone when its project is done (saves disk)')
    ap.add_argument('--no-history', action='store_true', help='skip the history search')
    ap.add_argument('--merge-only', action='store_true')
    # where to read IDoFT from, where to keep the git clones, where to write results
    ap.add_argument('--idoft', default=os.path.join(HERE, 'idoft-pr-data.csv'))
    ap.add_argument('--clones', default=os.path.join(HERE, 'clones'))
    ap.add_argument('--out', default=os.path.join(HERE, 'results'))
    args = ap.parse_args()

    # ---- 2. Make the output folders ----------------------------------------
    # results/per_project/ gets two small CSVs per project; results/ gets the
    # merged files (task1_details.csv, validated_tests.csv, sha_check.csv, ...)
    os.makedirs(os.path.join(args.out, 'per_project'), exist_ok=True)
    os.makedirs(args.clones, exist_ok=True)

    # --merge-only: do no git work, just rebuild the merged files from the
    # per-project CSVs that already exist
    if args.merge_only:
        merge(args.out)
        return

    # ---- 3. Load the inputs ------------------------------------------------
    # rows    = the 8,574 FlakeBench tests (FlakeBench_dataset.csv)
    # shafile = slug -> list of listed SHAs (filtered_tests_with_owner_sha.csv)
    # slug_of = FlakeBench project name -> GitHub "owner/repo"
    # idoft   = extra candidate SHAs from IDoFT
    rows, shafile, slug_of, idoft = load_inputs(args)

    # group the tests by project, because each project is one git clone
    groups = defaultdict(list)
    for r in rows:
        groups[r['project']].append(r)

    # --list: print each project and its test count, then stop
    if args.list:
        for p in sorted(groups, key=lambda p: len(groups[p])):
            print(f'{p:50s} {len(groups[p]):4d} tests  slug={slug_of[p]}')
        return

    # ---- 4. Decide which projects to run ------------------------------------
    # --all: every project, smallest first, so early results come quickly.
    # Otherwise only the names given with --projects.
    todo = sorted(groups, key=lambda p: len(groups[p])) if args.all else args.projects
    bad = [p for p in todo if p not in groups]
    if bad or not todo:
        sys.exit(f'Unknown or no projects: {bad}. Use --list to see names.')

    # ---- 5. Check each project, one at a time --------------------------------
    for i, p in enumerate(todo, 1):
        # A project counts as done once its .tests.csv exists. So if a long
        # run is stopped, running the same command again skips finished
        # projects and continues where it stopped. --force redoes them.
        tfile = os.path.join(args.out, 'per_project', f'{p}.tests.csv')
        if os.path.exists(tfile) and not args.force:
            log(f'[{i}/{len(todo)}] {p}: already done, skipping (use --force to redo)')
            continue
        log(f'[{i}/{len(todo)}] {p} ({slug_of[p]})')

        # check_project does all the real work for one project (steps A to F):
        # clone, collect candidate SHAs, compare each test's code at each
        # candidate, search history if needed, pick a verdict.
        #   out  = one result row per test (status, sha, module, ...)
        #   shas = one row per listed SHA (does it exist, how many tests match)
        try:
            out, shas = check_project(p, groups[p], slug_of[p], shafile.get(slug_of[p], []),
                                      idoft, args)
        except Exception as e:
            # e.g. a network error. Nothing is written for this project,
            # so the next run retries it automatically.
            log(f'  ERROR: {e}  (skipping; rerun later)')
            continue

        # save this project's results right away (this also marks it as done)
        write_csv(tfile, out, FIELDS)
        write_csv(os.path.join(args.out, 'per_project', f'{p}.shas.csv'), shas,
                  SHA_FIELDS)

        # print a one-line count of statuses, e.g. {'confirmed': 5, 'fixed': 1}
        c = defaultdict(int)
        for r in out:
            c[r['status']] += 1
        log(f'  done: {dict(c)}')

        # --delete-clones: remove the clone to save disk once the project is done
        if args.delete_clones and slug_of[p]:
            shutil.rmtree(os.path.join(args.clones, slug_of[p].replace('/', '__')),
                          ignore_errors=True)

    # ---- 6. Combine everything ------------------------------------------------
    # Join all per-project CSVs into the final files in results/
    # (task1_details.csv, validated_tests.csv, sha_check.csv, summary.md).
    merge(args.out)


if __name__ == '__main__':
    main()

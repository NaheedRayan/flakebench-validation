#!/usr/bin/env python3
"""Rule-based check of the near matches: no model involved.

For each test in results/near_ai_check.csv (near_only or declared tests), take the
GitHub method at the commit in task1_details.csv and FlakeBench's code, undo each
known kind of FlakeBench damage on BOTH versions, and require the remaining
tokens to be exactly equal. Rules, applied in this order:

  string cut at //      "persistent://a/b" + x  ->  "persistent"  (FlakeBench's tool cut strings at //)
  anonymous class body  new F<A,B>() { ... }   ->  new F<A,B>()
  final/annotations     drop `final` and @Annotations
  literal format        20_000 -> 20000, 0xFD -> 0xfd, 2.0D -> 2.0, \' -> ' in strings
  array initialiser     new T[] { ... } -> { ... }, trailing comma before }
  class prefix          Foo.BAR -> BAR, Foo.Inner.bar -> bar, java.lang.Number -> Number
  generic args          List<String> -> List
  brackets              drop ( and )

Because the rules erase these differences on both sides, a pass means "identical
except for these listed formatting differences". A real edit that changes ONLY
brackets or a class prefix would also pass (rare, but possible).

Usage:  python3 verify_near_rules.py
Output: results/near_rule_check.csv  (rule_verified = yes/no, rules_used, residual_diff)
Needs results/near_ai_check.csv (it reuses the downloaded files in near_ai_cache/).
"""
import csv,sys,re,collections
sys.path.insert(0, __import__('os').path.dirname(__import__('os').path.abspath(__file__)))
sys.argv=['x']
import check_near_ai as c
csv.field_size_limit(10**9)

def toks(s): return [t for t,_ in c.tokens(s)]

def drop_anon_bodies(t):
    # new X<...>(...) { ... }  ->  new X<...>(...)
    out=[];i=0
    while i<len(t):
        out.append(t[i])
        if t[i]==')' and i+1<len(t) and t[i+1]=='{':
            # find whether this ')' closes a 'new' call: walk back to matching '('
            d=0;j=i
            while j>=0:
                if t[j]==')': d+=1
                elif t[j]=='(':
                    d-=1
                    if d==0: break
                j-=1
            k=j-1
            # skip generics/name back to 'new'
            while k>=0 and (re.fullmatch(r'\w+',t[k]) or t[k] in '<>,.?[]'): 
                if t[k]=='new': break
                k-=1
            if k>=0 and t[k]=='new':
                d=0;m=i+1
                while m<len(t):
                    if t[m]=='{': d+=1
                    elif t[m]=='}':
                        d-=1
                        if d==0: break
                    m+=1
                i=m+1; continue
        i+=1
    return out

RULES={}
def rule(name):
    def f(fn): RULES[name]=fn; return fn
    return f

@rule('comments/whitespace')   # already gone in tokens
def r0(t): return t
@rule('brackets')
def r1(t): return [x for x in t if x not in ('(',')')]
@rule('class prefix')
def r2(t):
    out=[];i=0
    while i<len(t):
        if i+2<len(t) and re.fullmatch(r'[A-Z]\w*',t[i]) and t[i+1]=='.' and re.fullmatch(r'[A-Za-z_]\w*',t[i+2]) and (i==0 or t[i-1]!='.'):
            i+=2; continue
        out.append(t[i]); i+=1
    return out
@rule('string cut at //')
def r3(t): return [ (x.split('//')[0]+'"' if x.startswith('"') and '//' in x else x) for x in t]
@rule('anonymous class body')
def r4(t): return drop_anon_bodies(t)
@rule('final/annotations')
def r5(t):
    out=[];i=0
    while i<len(t):
        if t[i]=='final': i+=1; continue
        if t[i]=='@' and i+1<len(t) and re.fullmatch(r'\w+',t[i+1]):
            i+=2
            if i<len(t) and t[i]=='(':
                d=0
                while i<len(t):
                    d+= t[i]=='('; d-= t[i]==')'; i+=1
                    if d==0: break
            continue
        out.append(t[i]); i+=1
    return out
@rule('literal suffix')
def r6(t):
    out=[]
    for x in t:
        if re.fullmatch(r'\d+[LlDdFf]',x): x=x[:-1]
        out.append(x)
    # "2 . 0D" tokenised as 2 . 0D -> handled by regex above on '0D'
    return out
@rule('generic args')
def r7(t):
    out=[];i=0
    while i<len(t):
        if t[i]=='<' and i>0 and re.fullmatch(r'[A-Z]\w*',t[i-1]):
            d=0;j=i;okg=True
            while j<len(t):
                if t[j]=='<': d+=1
                elif t[j]=='>':
                    d-=1
                    if d==0: break
                elif not (re.fullmatch(r'[\w?]+',t[j]) or t[j] in ',.[]&'): okg=False;break
                j+=1
            if okg and j<len(t): i=j+1; continue
        out.append(t[i]); i+=1
    return out


@rule('class prefix')
def r2(t):
    # drop qualifier chains in front of a name: Foo.BAR, Foo.Inner.bar, java.lang.Number, org.x.y.Cls
    changed=True
    while changed:
        changed=False; out=[]; i=0
        while i<len(t):
            if i+2<len(t) and t[i+1]=='.' and re.fullmatch(r'[A-Za-z_]\w*',t[i+2]) and (i==0 or t[i-1]!='.') and (
                re.fullmatch(r'[A-Z]\w*',t[i]) or (re.fullmatch(r'[a-z]+',t[i]) and t[i] in ('java','javax','org','com','io','net','lang','util','apache','pulsar','client','api','broker','service','concurrent','sun','jdk'))):
                i+=2; changed=True; continue
            out.append(t[i]); i+=1
        t=out
    return t
@rule('string cut at //')
def r3(t):
    out=[];i=0
    while i<len(t):
        x=t[i]
        if x.startswith('"') and '//' in x:
            x=x.split('//')[0].rstrip(':')+'"'
            out.append(x); i+=1
            # the rest of that expression was lost too: drop "+ ..." up to ; , ) at depth 0
            d=0
            if i<len(t) and t[i]=='+':
                while i<len(t):
                    if t[i] in '([{': d+=1
                    elif t[i] in ')]}':
                        if d==0: break
                        d-=1
                    elif t[i] in ';,' and d==0: break
                    i+=1
            continue
        out.append(x); i+=1
    return out
@rule('literal format')
def r6(t):
    out=[]
    for x in t:
        if re.fullmatch(r'\d[\d_]*[LlDdFf]?',x) or re.fullmatch(r'0[xX][0-9a-fA-F_]+[Ll]?',x):
            x=x.replace('_','').lower().rstrip('ldf') or x
        elif x.startswith('"'):
            x=x.replace("\\'","'")
        out.append(x)
    return out
@rule('array initialiser')
def r8(t):
    out=[];i=0
    while i<len(t):
        if t[i]=='new' and i+3<len(t) and re.fullmatch(r'\w+',t[i+1]) and t[i+2]=='[' and t[i+3]==']' and i+4<len(t) and t[i+4]=='{':
            i+=4; continue
        if t[i]==',' and i+1<len(t) and t[i+1]=='}': i+=1; continue
        out.append(t[i]); i+=1
    return out

ORDER=['comments/whitespace','string cut at //','anonymous class body','final/annotations','literal format','array initialiser','class prefix','generic args','brackets']
def check(gh,fb):
    a,b=toks(gh),toks(fb)
    used=[]
    for name in ORDER:
        a2,b2=RULES[name](a),RULES[name](b)
        if (a2,b2)!=(a,b) : pass
        if a2!=a or b2!=b: used.append(name)
        a,b=a2,b2
        if a==b: return True,used
    return False,used


import difflib, os
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'results', 'near_rule_check.csv')


def residual(a, b):
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return ' | '.join(f"GitHub [{' '.join(a[a1:a2])[:100]}] FlakeBench [{' '.join(b[b1:b2])[:100]}]"
                      for op, a1, a2, b1, b2 in sm.get_opcodes() if op != 'equal')


def main():
    key = lambda r: (r['id'], r['project'], r['test_name'], r['label'])
    code = {key(r): r['full_code'] for r in csv.DictReader(open(c.FLAKEBENCH, newline=''))}
    det = {(r['id'], r['test_name'], r['label']): r for r in csv.DictReader(open(c.DETAILS, newline=''))}
    ai = list(csv.DictReader(open(os.path.join(HERE, 'results', 'near_ai_check.csv'), newline='')))
    rows = []
    for x in ai:
        r = det.get((x['id'], x['test_name'], x['label']))
        if not r or not r['sha'] or not r['path']:
            continue
        src = c.fetch(r['slug'], r['sha'], r['path'])
        gh = c.extract_method(src, r['test_name'].split('.')[-1]) if src else None
        if not gh:
            continue
        ok, used = check(gh, code[key(r)])
        a, b = toks(gh), toks(code[key(r)])
        for n in ORDER:
            a, b = RULES[n](a), RULES[n](b)
        rows.append({'id': x['id'], 'project': r['project'], 'slug': r['slug'], 'test_name': x['test_name'],
                     'label': x['label'], 'status': r['status'], 'similarity': r['similarity'], 'sha': r['sha'],
                     'module': r['module'], 'ai_verdict': x['verdict'], 'rule_verified': 'yes' if ok else 'no',
                     'rules_used': '; '.join(n for n in used if n != 'comments/whitespace'),
                     'residual_diff': '' if ok else residual(a, b)[:600]})
    with open(OUT, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    fl = [r for r in rows if r['label'] != 'non-flaky']
    tab = collections.Counter((r['ai_verdict'], r['rule_verified']) for r in fl)
    print(f'{len(rows)} tests checked ({len(fl)} flaky) -> {OUT}')
    print('flaky, AI verdict vs rule check:', dict(tab))


if __name__ == '__main__':
    main()

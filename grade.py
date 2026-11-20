#!/usr/bin/env python3
"""grade.py — compare discovered chains against corpus ground truth (offline evaluation only;
the tool itself never reads ground truth)."""
import json, re, sys, collections, pathlib

DATA = pathlib.Path(__file__).parent / "data"
SINK_FUNCS = set()
for funcs in [
    ['system','exec','shell_exec','passthru','proc_open','popen','proc_terminate','escapeshellcmd'],
    ['call_user_func','call_user_func_array','create_function'],
    ['include','include_once','require','require_once'],
    ['file_put_contents','fwrite','fputs','fopen','copy','mkdir','touch','chmod','symlink','link','rename'],
    ['unlink','rmdir'],
    ['file_get_contents','readfile','readgzfile','show_source','highlight_file','file','ftruncate'],
    ['PDO'],
]: SINK_FUNCS.update(funcs)

def gt_sink_funcs(path_text):
    out = set()
    for f in SINK_FUNCS:
        if f in ('file', 'exec'):
            if re.search(rf'\b{re.escape(f)}\s*\(', path_text):
                out.add(f)
        elif re.search(rf'\b{re.escape(f)}\b', path_text):
            out.add(f)
    return out

def gt_middle_classes(path_text, universe_shorts, entry_short, ancestors):
    toks = set(re.findall(r'[A-Z][A-Za-z0-9_]{3,}', path_text))
    keep = set()
    for t in toks:
        if t not in universe_shorts or t == entry_short or t in ancestors:
            continue
        if not re.search(rf'(?<![A-Za-z0-9_]){re.escape(t)}(?![A-Za-z0-9_])', path_text):
            continue
        keep.add(t)
    return keep

def ancestors_of(short, parent_fn, _seen=None):
    if _seen is None: _seen = set()
    p = parent_fn(short)
    if p is None or p in _seen: return _seen
    _seen.add(p)
    return ancestors_of(p, parent_fn, _seen)

def main():
    gt = json.load(open(DATA / "ground_truth.json"))
    uni_shorts = {}
    for p in {g['project'] for g in gt}:
        shorts = set()
        f = DATA / f"{p}.jsonl"
        if f.exists():
            for line in open(f):
                shorts.add(json.loads(line)['short'])
        uni_shorts[p] = shorts
    magic_free = {}
    for p in {g['project'] for g in gt}:
        mf = set()
        f = DATA / f"{p}.jsonl"
        if f.exists():
            for line in open(f):
                r = json.loads(line)
                if not any(m['magic'] for m in r['methods']):
                    mf.add(r['short'])
        magic_free[p] = mf
    chains = {}
    for p in {g['project'] for g in gt}:
        f = DATA / f"chains_{p}.json"
        chains[p] = [json.loads(l) for l in open(f)] if f.exists() else []
        if not (DATA / f"{p}.jsonl").exists():
            chains[p] = []   # project not collected (e.g. phalcon exception): count as unfound

    report = []
    for g in gt:
        proj, cid = g['project'], g['id']
        entry_short = g['entry_class'].split('\\')[-1]
        entry_ns_words = set()
        for seg in (g['entry_class'] or '').split('\\'):
            entry_ns_words.update(re.findall(r'[A-Z][a-z0-9]*', seg))
        want_sinks = gt_sink_funcs(g['path'])
        if not want_sinks:  # script-content rows: fall back to id-prefix dimension
            want_sinks = {'fd': {'unlink','rmdir','ftruncate'}, 'fw': {'file_put_contents','fwrite','fopen','copy','rename','mkdir'},
                          'fr': {'file_get_contents','readfile','file','fopen','fgets'}, 'rce': {'proc_open','system','exec','shell_exec','passthru','call_user_func','call_user_func_array'}}[cid.split('-')[0]]
        import collect_anc
        anc = collect_anc.ancestors(entry_short, proj)
        want_mid = gt_middle_classes(g['path'], uni_shorts[proj], entry_short, anc) - entry_ns_words
        want_mid = {t for t in want_mid if t not in (g['entry_class'] or '')}
        best = None
        for c in chains[proj]:
            centry = c['entry'].split('\\')[-1]
            got_cls = {h['class'].split('\\')[-1] for h in c['path']}
            if centry == '#autoload':
                if entry_short not in magic_free.get(proj, set()):
                    continue
            elif centry != entry_short and entry_short not in got_cls:
                # the GT outermost object may be a VALUE in the chain (coerced by another
                # gadget's entry) rather than the dispatch entry itself — accept if present on path
                continue
            got_funcs = {fn for fn, _ in c['sinks']}
            if not (want_sinks & got_funcs):
                continue
            got_classes = got_cls
            got_methods = {h['method'] for h in c['path']}
            # exact match OR prefix match (flat-named PHP classes where the mid token
            # is a namespace prefix of the actual class, e.g. Horde_CssMinify*CssParser)
            def _seg_match(g, t):
                # exact, prefix, or underscore-segment (flat-named PHP classes)
                if g == t or g.startswith(t):
                    return True
                parts = g.split('_')
                return t in parts
            mid_ok = (bool(want_mid & (got_classes | got_methods))
                      or any(any(_seg_match(g, t) for g in got_classes) for t in want_mid)
                      or not want_mid)
            if mid_ok:
                score = len(c['path'])
                if best is None or score < best[0]:
                    best = (score, c)
        found = best is not None
        report.append({'project': proj, 'id': cid, 'found': found,
                       'want_sinks': sorted(want_sinks), 'want_mid': sorted(want_mid),
                       'match': (best[1] if best else None)})
    ok = sum(1 for r in report if r['found'])
    for r in report:
        mark = 'OK ' if r['found'] else 'MISS'
        print(f"{mark} {r['project']:9s} {r['id']:28s} sinks={r['want_sinks']} mid={r['want_mid']}")
        if not r['found'] and r['match'] is None:
            pass
    print(f"\n=> {ok}/{len(report)} chains discovered")
    json.dump(report, open(DATA / "grade_report.json", "w"), indent=1)

if __name__ == '__main__':
    main()

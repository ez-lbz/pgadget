#!/usr/bin/env python3
"""pgadget LLM seat (glm-5.3-flash via bigmodel) — closes two semantic gaps static
modeling cannot see, every proposal is validated against the graph before use:
  A. coercion hops: sink call whose argument is a variable that may hold an object —
     propose the class whose __toString produces the argument (engine-level edge).
  B. callback dispatch: call_user_func-family on $this->X — propose plausible target
     method names (the method name lives in the VALUE, not the code).
"""
import json, sys, re, pathlib, urllib.request, collections

API = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
KEY = "b02f6cd66d094528ad7dbc525df02990.U6iAeuw01mshisOT"
MODEL = "glm-5.3-flash"
DATA = pathlib.Path(__file__).parent / "data"
CACHE_FILE = DATA / "llm_cache.json"
_cache = json.load(open(CACHE_FILE)) if CACHE_FILE.exists() else {}
USAGE = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cached": 0}
_CUR = ["unknown"]
# resume from any existing usage file for this process's project (set in main)
import os as _os, time as _time
def _save_cache():
    try:
        old = json.load(open(CACHE_FILE)) if CACHE_FILE.exists() else {}
    except Exception:
        old = {}
    old.update(_cache)
    tmp = CACHE_FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(old))
    _os.replace(tmp, CACHE_FILE)

def chat(system, user, max_tokens=600):
    k = system + "\x00" + user
    if k in _cache:
        USAGE["cached"] += 1
        return _cache[k]
    body = json.dumps({"model": MODEL, "thinking": {"type": "disabled"},
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content": user}],
                       "max_tokens": max_tokens, "temperature": 0}).encode()
    req = urllib.request.Request(API, data=body, headers={
        "Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    for _ in range(5):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.loads(r.read())
            out = d["choices"][0]["message"]["content"]
            _cache[k] = out
            _save_cache()
            return out
        except Exception as e:
            print(f"  llm retry: {e}", file=sys.stderr)
    return ""

def jload(text):
    m = re.search(r'\[.*\]|\{.*\}', text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None

def main(project):
    import pathlib as _pl
    _CUR[0] = project
    try:
        _old = json.load(open(CACHE_FILE.with_name(f"usage_{project}.json")))
        USAGE.update(_old)
    except Exception:
        pass
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
    from search import Universe, ChainGraph, SINK_DIM
    uni = Universe(DATA / f"{project}.jsonl", project)
    g = ChainGraph(uni)
    chains = [json.loads(l) for l in open(DATA / f"chains_{project}.json")]

    # ---- Pass A: coercion hops on sink nodes
    tostring_classes = sorted({r['short'] for line in open(DATA / f"{project}.jsonl")
                               for r in [json.loads(line)]
                               if any(m['name'] == '__toString' for m in r['methods'])})
    sink_nodes = [k for k, nd in g.nodes.items() if nd['sinks'] and 'Test' not in k[0]]
    sink_nodes.sort(key=lambda k: (0 if k in g.live else 1, len(k[0])))
    sink_nodes = sink_nodes[:40]
    print(f"[{project}] __toString classes: {len(tostring_classes)}; sink nodes: {len(sink_nodes)}", file=sys.stderr)
    coercion = {}   # (short, method) -> [proposed tostring class shorts]
    for (short, meth) in sink_nodes:
        r = uni.record(short)
        if r is None:
            continue
        m = uni.method_def(r, meth)
        if m is None or not m['src']:
            continue
        cands = [c for c in tostring_classes if c != short][:60]
        if not cands:
            continue
        out = chat(
            "You analyze PHP deserialization gadget graphs. Answer with JSON only.",
            "Method (class %s):\n```php\n%s\n```\nIt contains a sensitive sink call taking a variable "
            "argument that might hold an object whose __toString supplies the argument string. "
            "Candidate classes with __toString: %s\n"
            "Which candidates are PLAUSIBLE string-sources for the sink argument here "
            "(their __toString returns something usable as that argument)? Reply JSON: "
            '{"coercion": ["ClassA", ...]} (empty list if none).' % (short, m['src'][:1500], cands))
        d = jload(out) or {}
        props = [c for c in (d.get('coercion') or [])
                 if isinstance(c, str) and c in tostring_classes and c in uni.by_short]
        if props:
            coercion[(short, meth)] = props
            print(f"  coercion hop: {short}::{meth} <- {props}", file=sys.stderr)

    # emit chain variants with the virtual hop inserted before the sink method
    extra = []
    for c in chains:
        tail = c['path'][-1]
        key = (tail['class'], tail['method'])
        for cls in coercion.get(key, []):
            if cls in {h['class'] for h in c['path']}:
                continue
            nc = dict(c)
            nc['path'] = c['path'][:-1] + [{'class': cls, 'method': '__toString'}, tail]
            nc['origin'] = 'llm-coercion'
            extra.append(nc)

    # ---- Pass B v2: callback dispatch edges (constrained choice over live-graph methods)
    from search import ChainGraph
    g = ChainGraph(uni)
    # hosts: live nodes (reachable from live entries side) that dispatch via value-carried callables
    entries = [k for k, nd in g.nodes.items() if nd['entry'] and k in g.live]
    fwd = set(entries)
    dq = __import__("collections").deque(entries)
    while dq:
        x = dq.popleft()
        for (t, m, _l) in g.successors(x):
            if (t, m) not in fwd:
                fwd.add((t, m))
                dq.append((t, m))
    hosts = [k for k in g.nodes
             if 'Test' not in k[0]
             and (g.nodes[k].get('invokes') or g.nodes[k].get('invokes_local')
                  or g.nodes[k].get('cb_snippets'))]
    hosts.sort(key=lambda k: (0 if k in fwd else 1, k))
    # candidates: sink-relevant vocabulary — methods of live classes that own sink methods first
    sink_classes = {k[0] for k in g.nodes if g.nodes[k]['sinks'] and k in g.live and not k[0].startswith('#')}
    cand1 = sorted({k[1] for k in g.live if k[0] in sink_classes})
    cand2 = sorted({k[1] for k in g.live if not k[0].startswith('#')} - set(cand1))
    from search import SINK_DIM
    cand = (cand1 + sorted(SINK_DIM) + cand2)[:90]
    print(f"[{project}] cb hosts on live paths: {len(hosts)}; candidate methods: {len(cand)}", file=sys.stderr)
    cb_edges = {}
    for (short, meth) in hosts[:60]:
        r = uni.record(short)
        if r is None:
            continue
        m = uni.method_def(r, meth)
        if m is None or not m['src']:
            continue
        ev = (m.get('events') or [])
        out = chat(
            "You analyze PHP deserialization gadget graphs. Answer with JSON only.",
            "Method (class %s):\n```php\n%s\n```\nIt dispatches through a callable stored in a property/variable "
            "(call_user_func style or $var(), e.g. event listeners [class,method] or mapper callbacks). "
            "The actual target METHOD NAME is chosen by the attacker value. "
            "Events this class attaches/triggers: %s\n"
            "From this framework's live method vocabulary, which methods would an attacker plausibly select here "
            "(semantically callable with the available arguments AND leading to sensitive effects like file deletion, "
            "command execution, include)? Prefer effect-leading methods over generic lifecycle ones. "
            "Vocabulary: %s\nReply JSON: {\"targets\": [\"name\", ...]} max 8, each name MUST come from the vocabulary."
            % (short, m['src'][:1200], ev, cand))
        d = jload(out) or {}
        tgts = [t for t in (d.get('targets') or [])
                if isinstance(t, str) and t in cand and t in g.provides]
        if tgts:
            cb_edges[(short, meth)] = tgts
            print(f"  cb edge: {short}::{meth} -> {tgts}", file=sys.stderr)

    with open(DATA / f"cb_edges_{project}.json", "w") as ef:
        for k, tgts in cb_edges.items():
            ef.write(json.dumps({'from': list(k), 'targets': tgts}) + "\n")
    (_pl.Path(__file__).parent / "data" / f"usage_{project}.json").write_text(json.dumps(USAGE))

    seen = set()
    merged = []
    for c in chains + extra:
        sig = json.dumps([c['path'], sorted(map(list, c['sinks']))], sort_keys=True)
        if sig in seen:
            continue
        seen.add(sig)
        merged.append(c)
    with open(DATA / f"chains_{project}.json", "w") as f:
        for c in merged:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    print(f"[{project}] merged chains: {len(merged)} (llm extra: {len(extra)})", file=sys.stderr)

if __name__ == '__main__':
    main(sys.argv[1])

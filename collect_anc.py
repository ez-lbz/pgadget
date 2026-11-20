import json, pathlib
DATA = pathlib.Path(__file__).parent / "data"
_cache = {}
def _records(proj):
    if proj not in _cache:
        by = {}
        f = DATA / f"{proj}.jsonl"
        if f.exists():
            for line in open(f):
                r = json.loads(line)
                by.setdefault(r['short'], []).append(r)
        _cache[proj] = by
    return _cache[proj]
def parent(short, proj):
    rs = _records(proj).get(short) or []
    if not rs: return None
    ex = rs[0].get('extends')
    if not ex: return None
    p = ex.split('\\')[-1]
    return p if p in _records(proj) else None
def ancestors(short, proj, seen=None):
    if seen is None: seen = set()
    p = parent(short, proj)
    if p is None or p in seen: return seen
    seen.add(p)
    return ancestors(p, proj, seen)

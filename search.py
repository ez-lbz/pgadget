#!/usr/bin/env python3
"""pgadget SEARCH: source(magic entries) -> sink(7-dim) chain enumeration.

Modeling (following FUGIO/PFortifier conventions):
  source  = magic entry methods (__destruct/__wakeup/__unserialize) available on a
            CONCRETE class (own or inherited body).
  sink    = method whose body contains a sink-dictionary function call.
  edges   = (a) this-call within class (incl. self::/parent::),
            (b) controllable dispatch: prop:$p / var:$v / ret:$m receivers fan out to
                every class providing the method name (PFortifier's PM rule), with
                `ret:` receivers resolved through `return $this->X` analysis,
            (c) static calls Class::m.
State = (concrete class context, method name); the graph is path-independent, so we
backward-compute sink-reachability first, then enumerate entry->sink paths (depth<=12).
"""
import json, sys, collections, argparse, pathlib

SINK_DIM = {}
for dim, funcs in {
    'CMD': ['system','exec','shell_exec','passthru','proc_open','popen','proc_terminate','pcntl_exec','escapeshellcmd'],
    'CODE': ['call_user_func','call_user_func_array','create_function','register_shutdown_function'],
    'FI': ['include','include_once','require','require_once'],
    'FW': ['file_put_contents','fwrite','fputs','fopen','copy','mkdir','touch','chmod','symlink','link','rename'],
    'FD': ['unlink','rmdir','ftruncate'],
    'FR': ['file_get_contents','readfile','readgzfile','show_source','highlight_file','file','fgets','fread','gzopen'],
}.items():
    for fn in funcs:
        SINK_DIM.setdefault(fn, dim)

MAGIC_ENTRIES = ['__destruct', '__wakeup', '__unserialize']

class Universe:
    def __init__(self, jsonl_path, project):
        self.project = project
        self.recs = []            # concrete class records
        self.abs = {}             # short -> record (abstract/classes too, for hierarchy)
        self.by_short = collections.defaultdict(list)
        seen = set()
        for line in open(jsonl_path):
            r = json.loads(line)
            if r['fqcn'] in seen:
                continue
            seen.add(r['fqcn'])
            self.by_short[r['short']].append(r)
            self.abs[r['short']] = r
        self._hier_cache = {}
        # node-key disambiguation: colliding short names use fqcn
        cnt = collections.Counter(r['short'] for rs in self.by_short.values() for r in rs)
        self.keyof = {}
        for rs in self.by_short.values():
            for r in rs:
                self.keyof[r['fqcn']] = r['short'] if cnt[r['short']] == 1 else r['fqcn']

    def record(self, short):
        rs = self.by_short.get(short)
        return rs[0] if rs else None

    def keys_of_short(self, short):
        return [self.keyof[r['fqcn']] for r in self.by_short.get(short, ())]

    def is_concrete(self, r):
        return not (r.get('abstract') or r.get('final') is None and False) and not r.get('interfaces_only')

    def parent(self, r):
        ex = r.get('extends')
        if not ex:
            return None
        exq = ex.lstrip('\\')
        cands = self.by_short.get(ex.split('\\')[-1], [])
        if not cands:
            return None
        if '\\' in ex:  # qualified parent name: exact match wins
            for c in cands:
                if c['fqcn'] == exq:
                    return c
        # short-name collision: prefer the candidate sharing the longest namespace prefix
        child_ns = r['fqcn'].rsplit('\\', 1)[0] if '\\' in r['fqcn'] else ''
        best, bestlen = None, -1
        for c in cands:
            if c['fqcn'] == r['fqcn']:
                continue
            ns = c['fqcn'].rsplit('\\', 1)[0] if '\\' in c['fqcn'] else ''
            n = 0
            a, b = ns.split('\\'), child_ns.split('\\')
            for x, y in zip(a, b):
                if x != y:
                    break
                n += 1
            if n > bestlen:
                best, bestlen = c, n
        return best

    def method_def(self, r, name, _seen=None):
        """most-derived method body for `name` starting at class r (walking up)."""
        if _seen is None:
            _seen = set()
        if r['fqcn'] in _seen:
            return None
        _seen.add(r['fqcn'])
        for m in r['methods']:
            if m['name'] == name:
                return m
        p = self.parent(r)
        return self.method_def(p, name, _seen) if p else None

    def has_method(self, short, name):
        r = self.record(short)
        return r is not None and self.method_def(r, name) is not None

    def concrete_classes(self):
        out = []
        for short, rs in self.by_short.items():
            for r in rs:
                if not r.get('abstract'):
                    out.append(r)
        return out


class ChainGraph:
    """Nodes store RAW calls; wide-dispatch successors are expanded lazily and memoized.
    Backward liveness uses a method-name -> caller-node index (no edge materialization)."""

    def __init__(self, uni: Universe, max_depth=12):
        self.uni = uni
        self.max_depth = max_depth
        self.nodes = {}
        self._succ_cache = {}
        self.extra = {}
        self.build()

    def node(self, short, method):
        return self.nodes.setdefault((short, method), {'sinks': [], 'calls': [], 'static': [], 'entry': False, 'entry_ctx': None})

    def build(self):
        uni = self.uni
        # per-class: own method map, inherited-name set (memoized), parent chain
        own = {}       # fqcn -> {name: method}
        names_all = {} # fqcn -> set(names incl inherited)
        chain = {}     # fqcn -> [record, parent, grandparent...]
        def pchain(r):
            if r['fqcn'] in chain:
                return chain[r['fqcn']]
            out = [r]
            seen = {r['fqcn']}
            cur = uni.parent(r)
            while cur is not None and cur['fqcn'] not in seen:
                out.append(cur)
                seen.add(cur['fqcn'])
                cur = uni.parent(cur)
            chain[r['fqcn']] = out
            return out
        def own_map(r):
            if r['fqcn'] not in own:
                own[r['fqcn']] = {m['name']: m for m in r['methods']}
            return own[r['fqcn']]
        def names_incl(r0):
            if r0['fqcn'] in names_all:
                return names_all[r0['fqcn']]
            s = set()
            for a in pchain(r0):
                s.update(own_map(a).keys())
            names_all[r0['fqcn']] = s
            return s

        concretes = [r for rs in uni.by_short.values() for r in rs if not r.get('abstract')]
        provides = {}
        for r in concretes:
            if r['short'].startswith('#fn:'):
                continue
            k = uni.keyof[r['fqcn']]
            for nm in names_incl(r):
                provides.setdefault(nm, set()).add(k)
        self.provides = provides
        # string-typed props per class chain (engine coercion: obj assigned to string prop -> __toString)
        strprops = {}
        for r in concretes:
            ps = set()
            for a in pchain(r):
                for pn, pt in (a.get('typed_props') or {}).items():
                    if 'string' in pt.lower() and 'int' not in pt.lower():
                        ps.add(pn)
            if ps:
                strprops[uni.keyof[r['fqcn']]] = ps
        self.strprops = strprops
        self.tostring = sorted(provides.get('__toString', ()))
        self.invokers = sorted(provides.get('__invoke', ()))

        for r in concretes:
            short = uni.keyof[r['fqcn']]
            returns_prop = {m['name']: m['returns_prop'] for m in r['methods'] if m.get('returns_prop')}
            for nm in names_incl(r):
                m = None
                for a in pchain(r):
                    if nm in own_map(a):
                        m = own_map(a)[nm]
                        break
                if m is None:
                    continue
                node = self.node(short, nm)
                if nm in MAGIC_ENTRIES and not short.startswith('#fn:'):
                    node['entry'] = True
                    node['entry_ctx'] = r['fqcn']
                for fn in m.get('func_calls') or []:
                    dim = SINK_DIM.get(fn)
                    if dim:
                        node['sinks'].append((fn, dim))
                node['calls'] = m.get('calls') or []
                node['writes'] = m.get('prop_writes') or []
                node['guards'] = m.get('guards') or []
                node['events'] = m.get('events') or []
                node['strargs'] = m.get('strargs') or []
                node['invokes'] = m.get('invokes') or []
                node['invokes_local'] = m.get('invokes_local') or []
                node['iterates'] = m.get('iterates') or []
                node['arrayreads'] = m.get('arrayreads') or []
                node['arrayreads_local'] = m.get('arrayreads_local') or []
                node['newclasses'] = m.get('new') or []
                node['newvar'] = bool(m.get('newvar'))
                node['autocalls'] = bool(m.get('autocalls'))
                node['static'] = m.get('static_calls') or []
                node['names'] = names_incl(r)
                node['retmap'] = returns_prop

        # autoload pseudo-entry: unserialize of a not-yet-loaded class invokes the
        # registered autoloader (yii-style engine-level entry, corpus chain yii/rce-autoload-include)
        auto_node = ('#autoload', '__trigger')
        self.nodes[auto_node] = {'sinks': [], 'calls': [], 'static': [], 'entry': True,
                                 'entry_ctx': '#autoload', 'writes': [], 'guards': [], 'events': [],
                                 'strargs': [], 'invokes': [], 'invokes_local': [],
                                 'iterates': [], 'newclasses': [], 'autocalls': True}
        pdo_node = ('#sink:PDO', 'PDO')
        self.nodes[pdo_node] = {'sinks': [('PDO', 'FW')], 'calls': [], 'static': [], 'entry': False,
                               'entry_ctx': None, 'writes': [], 'guards': [], 'events': [], 'strargs': [],
                               'invokes': [], 'invokes_local': [], 'iterates': [], 'newclasses': [],
                               'autocalls': False, 'arrayreads': [], 'arrayreads_local': []}
        for fnn, dim in SINK_DIM.items():
            k = ('#sink:' + fnn, fnn)
            if k not in self.nodes:
                self.nodes[k] = {'sinks': [(fnn, dim)], 'calls': [], 'static': [],
                                 'entry': False, 'entry_ctx': None,
                                 'writes': [], 'guards': [], 'events': [], 'strargs': [],
                                 'invokes': [], 'invokes_local': [], 'iterates': [], 'newclasses': []}
        self.sink_own = {k[0] for k, nd in self.nodes.items() if nd['sinks'] and not k[0].startswith('#')}
        # backward liveness via method-name caller index (lazy, no edge materialization)
        caller_by_name = {}
        for k, nd in self.nodes.items():
            for c in nd['calls']:
                caller_by_name.setdefault(c['method'], []).append(k)
            for sc in nd['static']:
                caller_by_name.setdefault(sc['method'], []).append(k)
        # coercion/strarg/invoke: implicit callers of magic bridges
        for k, nd in self.nodes.items():
            if k[0] in self.strprops and (set(nd.get('writes') or []) & self.strprops[k[0]]):
                caller_by_name.setdefault('__toString', []).append(k)
            sa = nd.get('strargs') or []
            if sa and (k[1] in ('__unserialize', '__wakeup') or any(x.startswith('this:') for x in sa)):
                caller_by_name.setdefault('__toString', []).append(k)
            if nd.get('invokes') or nd.get('invokes_local'):
                caller_by_name.setdefault('__invoke', []).append(k)
            if nd.get('iterates'):
                caller_by_name.setdefault('current', []).append(k)
            if nd.get('arrayreads') or nd.get('arrayreads_local'):
                caller_by_name.setdefault('offsetGet', []).append(k)
            if nd.get('iterates'):
                caller_by_name.setdefault('getIterator', []).append(k)
            if 'ReflectionClass' in (nd.get('newclasses') or []) or 'PDO' in (nd.get('newclasses') or []):
                for an in ('autoload', 'loadClass', 'PDO'):
                    caller_by_name.setdefault(an, []).append(k)
            if nd.get('newvar'):
                caller_by_name.setdefault('__construct', []).append(k)
            if nd.get('autocalls'):
                for an in ('autoload', 'loadClass'):
                    caller_by_name.setdefault(an, []).append(k)
                    hit_extra = True
            if k[1] == '__construct':
                caller_by_name.setdefault('__destruct', []).append(k)
        self.caller_by_name = caller_by_name
        sink_nodes = [k for k, nd in self.nodes.items() if nd['sinks']]
        live = set()
        dq = collections.deque(sink_nodes)
        while dq:
            x = dq.popleft()
            if x in live:
                continue
            live.add(x)
            nm = x[1]
            for ck in caller_by_name.get(nm, ()):
                # ck may call x's method on a controllable receiver OR this/static —
                # this-call only matches if ck's class == x's class or x in ck's names
                nd = self.nodes[ck]
                hit = False
                if nd.get('newvar') and nm == '__construct':
                    hit = True
                if not hit and nd.get('iterates') and nm == 'current':
                    hit = True
                if not hit and ck[1] == '__construct' and nm == '__destruct':
                    hit = True
                if not hit and nm == '__toString' and ((nd.get('strargs') and (ck[1] in ('__unserialize', '__wakeup') or any(x.startswith('this:') for x in nd['strargs']))) or (ck[0] in self.strprops and set(nd.get('writes') or []) & self.strprops.get(ck[0], set()))):
                    hit = True
                if not hit and nm == '__invoke' and (nd.get('invokes') or nd.get('invokes_local')):
                    hit = True
                if not hit and nm in (self.extra.get(ck) or ()):
                    hit = True
                if not hit and nm in ('autoload', 'loadClass') and nd.get('autocalls'):
                    hit = True
                if not hit and nm == 'offsetGet' and (nd.get('arrayreads') or nd.get('arrayreads_local')):
                    hit = True
                if not hit and nm == 'getIterator' and nd.get('iterates'):
                    hit = True
                if not hit and nm in ('autoload', 'loadClass') and 'ReflectionClass' in (nd.get('newclasses') or []):
                    hit = True
                if not hit and nm == 'PDO' and 'PDO' in (nd.get('newclasses') or []):
                    hit = True
                if not hit and (nd.get('invokes') or nd.get('invokes_local') or nd.get('cb_snippets')) \
                        and ck[0] in self.sink_own:
                    hit = True
                for c in nd['calls']:
                    if hit:
                        break
                    if c['method'] != nm:
                        continue
                    recv = c['recv']
                    if recv == 'this':
                        if ck[0] == x[0] or nm in nd.get('names', ()):  # inherited this-call
                            hit = True
                    else:
                        hit = True
                    if hit:
                        break
                if not hit:
                    for sc in nd['static']:
                        if sc['method'] == nm and sc['class'].split('\\')[-1] == x[0]:
                            hit = True
                            break
                if hit and ck not in live:
                    dq.append(ck)
        self.live = live
        self.cb_targets = [(k[0], k[1]) for k in live
                           if k[0] in self.sink_own and not k[0].startswith('#fn')
                           and 'Test' not in k[0]]

    def successors(self, key):
        if key in self._succ_cache:
            return self._succ_cache[key]
        nd = self.nodes.get(key)
        out = []
        if nd is not None:
            # engine coercion: assigning an object into a string-typed property invokes __toString
            if key[0] in self.strprops and (set(nd.get('writes') or []) & self.strprops[key[0]]):
                for c in self.tostring:
                    if c != key[0]:
                        out.append((c, '__toString', 'coerce'))
            # string-function argument coercion: in entry context ALL locals are attacker data;
            # elsewhere only $this->prop arguments are controllable
            sa = nd.get('strargs') or []
            if sa and (key[1] in ('__unserialize', '__wakeup') or any(x.startswith('this:') for x in sa)):
                for c in self.tostring:
                    if c != key[0]:
                        out.append((c, '__toString', 'strarg'))
            # callable-property dispatch: ($this->cb)(...) / call_user_func($this->cb, ...)
            for iv in nd.get('invokes') or []:
                for c in self.invokers:
                    if c != key[0]:
                        out.append((c, '__invoke', f'${iv}()'))
                # the callable may be a bare sink function name chosen by the attacker
                for fn in SINK_DIM:
                    out.append(('#sink:' + fn, fn, f'${iv}()fn'))
            # deterministic value-dispatch: any callable-property/variable/snippet host
            if nd.get('invokes') or nd.get('invokes_local') or nd.get('cb_snippets'):
                direct, indirect = [], []
                for (tc, tm) in self.cb_targets:
                    if tc == key[0]:
                        continue
                    (direct if (tc, tm) in self.nodes and self.nodes[(tc, tm)]['sinks'] else indirect).append((tc, tm, 'cb$'))
                out.extend(indirect)          # explored later (stack pops from the end)
                out.extend(direct)            # sink-direct targets explored FIRST
            # local-variable callable invocation $x() — value usually flows from a property
            if nd.get('invokes_local'):
                for c in self.invokers:
                    if c != key[0]:
                        out.append((c, '__invoke', 'var()'))
                for fn in SINK_DIM:
                    out.append(('#sink:' + fn, fn, 'var()fn'))
            # foreach object iteration → Iterator/IteratorAggregate dispatch
            if nd.get('iterates'):
                for tgt in self.provides.get('current', ()):
                    out.append((tgt, 'current', 'foreach'))
                for tgt in self.provides.get('getIterator', ()):
                    out.append((tgt, 'getIterator', 'foreach'))
            # new X(...) → constructor edge; new PDO = sqlite file-creation sink (FW)
            for nc in nd.get('newclasses') or []:
                if nc == 'PDO':
                    out.append(('#sink:PDO', 'PDO', 'new PDO (sqlite create)'))
                if nc == 'ReflectionClass':
                    # ReflectionClass($name) triggers the autoloader like class_exists
                    for an in ('autoload', 'loadClass'):
                        for tgt in self.provides.get(an, ()):
                            out.append((tgt, an, 'autoload'))
                if nc in self.uni.by_short and '__construct' in self.provides:
                    out.append((nc, '__construct', 'new'))
            # new $var(...) → attacker-chosen class instantiation
            if nd.get('newvar'):
                for tgt in self.provides.get('__construct', ()):
                    out.append((tgt, '__construct', 'new$var'))
            # class_exists-style trigger → attacker-registered autoloader (autoload/loadClass contain include)
            if nd.get('autocalls'):
                for an in ('autoload', 'loadClass'):
                    for tgt in self.provides.get(an, ()):
                        out.append((tgt, an, 'autoload'))
            # lifecycle: an object constructed during the chain gets its destructor armed
            if key[1] == '__construct' and key[0] in self.provides.get('__destruct', ()):
                out.append((key[0], '__destruct', 'lifecycle'))
            short = key[0]
            for c in nd['calls']:
                recv, meth = c['recv'], c['method']
                if recv == 'this':
                    if meth in nd.get('names', ()):
                        out.append((short, meth, 'this'))
                elif recv.startswith('prop:'):
                    p = recv.split(':', 1)[1].split('.')[0]
                    tgts = self.provides.get(meth, ())
                    if not tgts and meth in SINK_DIM:
                        out.append((('#sink:' + meth), meth, f'${p}'))
                    for tgt in tgts:
                        out.append((tgt, meth, f'${p}'))
                elif recv.startswith('ret:'):
                    prod = recv.split(':', 1)[1]
                    p = (nd.get('retmap') or {}).get(prod)
                    label = f'${p}' if p else f'ret:{prod}'
                    for tgt in self.provides.get(meth, ()):
                        out.append((tgt, meth, label))
                elif recv == 'func':
                    fnn = '#fn:' + meth
                    if fnn in self.uni.by_short:
                        out.append((fnn, meth, 'func'))
                else:
                    if ':' not in recv:
                        continue
                    v = recv.split(':', 1)[1]
                    for tgt in self.provides.get(meth, ()):
                        out.append((tgt, meth, f'${v}'))
            for sc in nd['static']:
                tgtf = sc['class'].split('\\')[-1]
                for tgt in self.uni.keys_of_short(tgtf):
                    if sc['method'] in self.provides:
                        out.append((tgt, sc['method'], 'static'))
            for t in self.extra.get(key, ()):
                tgts = self.provides.get(t, ())
                if not tgts and t in SINK_DIM:
                    out.append(('#sink:' + t, t, 'llm-cb'))
                for tgt in tgts:
                    out.append((tgt, t, 'llm-cb'))
        self._succ_cache[key] = out
        return out

    def search(self, per_entry_cap=4000, global_cap=200000, entry_seconds=20, beam_width=64):
        """Fair round-robin over entries with iterative widening: every entry gets a
        small budget before any entry gets a larger one (no alphabetical starvation)."""
        import time
        chains = []
        seen_sig = set()
        entries = sorted(k for k, nd in self.nodes.items() if nd['entry'] and k in self.live)
        found = {e: 0 for e in entries}
        total = 0
        schedule = sorted({c for c in (150, 600, 2400, per_entry_cap) if c <= per_entry_cap})
        t_all = time.time()
        for cap_now in schedule:
            for ent in entries:
                if total >= global_cap or time.time() - t_all > 3600:
                    return chains
                if found[ent] >= cap_now:
                    continue
                t0 = time.time()
                # hybrid: DFS for normal paths + shotgun for cb$ wide-fanout (first tier only)
                emitted = self._dfs_entry(ent, cap_now - found[ent], entry_seconds,
                                          chains, seen_sig, t0)
                # shotgun disabled: was eating time budget for large projects
                found[ent] += emitted
                total += emitted
        return chains

    def _shotgun_cb(self, ent, chains, seen_sig):
        """For each cb host reachable from ent (including ent itself), emit
        ent-path → host → cb-target(sink) as one-hop chains.
        Bypasses DFS budget starvation on 14k+ cb$ fan-outs."""
        from collections import deque
        max_hops = 6
        visited = {ent: (ent,)}
        dq = deque([ent])
        cb_hosts = []
        while dq and len(cb_hosts) < 30:
            cur = dq.popleft()
            path = visited[cur]
            if len(path) > max_hops:
                continue
            nd = self.nodes.get(cur)
            if nd is None:
                continue
            if (nd.get('invokes') or nd.get('invokes_local') or nd.get('cb_snippets')):
                cb_hosts.append((cur, path))  # include the entry itself
            for (tgt, meth, label) in self.successors(cur):
                if (tgt, meth) not in visited and (tgt, meth) in self.live:
                    visited[(tgt, meth)] = path + ((tgt, meth),)
                    dq.append((tgt, meth))
        emitted = 0
        for (host, path) in cb_hosts:
            for (tgt, meth, label) in self.successors(host):
                if label != 'cb$':
                    continue
                tnode = self.nodes.get((tgt, meth))
                if tnode is None or not tnode['sinks']:
                    continue
                full_path = path + ((tgt, meth),)
                sig = (full_path, tuple(sorted(map(tuple, tnode['sinks']))))
                if sig not in seen_sig:
                    seen_sig.add(sig)
                    chains.append({'project': self.uni.project,
                                   'entry': self.nodes[ent].get('entry_ctx', ent[0]),
                                   'path': [{'class': x[0], 'method': x[1]} for x in full_path],
                                   'sinks': tnode['sinks']})
                    emitted += 1
                    if emitted > 30000:
                        return emitted
        return emitted

    def _beam_entry(self, ent, want, entry_seconds, chains, seen_sig, t0, beam_width=64):
        """Beam search from one entry: expand top-K states per round, ranked by
        (sink-direct bonus + structural diversity - path length). Replaces DFS for
        wide cb$ fan-outs where DFS budget starvation loses deep targets."""
        import time
        added = 0
        beam = [(ent,)]
        for _round in range(self.max_depth):
            if added >= want or time.time() - t0 > entry_seconds or not beam:
                break
            candidates = []
            for path in beam:
                if time.time() - t0 > entry_seconds:
                    break
                cur = path[-1]
                nd = self.nodes.get(cur)
                if nd is None:
                    continue
                if nd['sinks']:
                    sig = (path, tuple(sorted(map(tuple, nd['sinks']))))
                    if sig not in seen_sig:
                        seen_sig.add(sig)
                        chains.append({'project': self.uni.project,
                                       'entry': self.nodes[ent].get('entry_ctx', ent[0]),
                                       'path': [{'class': x[0], 'method': x[1]} for x in path],
                                       'sinks': nd['sinks']})
                        added += 1
                # expand: collect successors, prioritize sink-direct
                succs = self.successors(cur)
                if len(succs) > beam_width * 8:
                    ranked = []
                    for s in succs:
                        tn = self.nodes.get((s[0], s[1]))
                        sink = 1 if (tn and tn['sinks']) else 0
                        ranked.append((sink, s))
                    ranked.sort(key=lambda x: -x[0])
                    succs = [s for (_, s) in ranked[:beam_width * 8]]
                for (tgt, meth, label) in succs:
                    if (tgt, meth) in path or (tgt, meth) not in self.live:
                        continue
                    candidates.append(path + ((tgt, meth),))
            if not candidates:
                break
            # score candidates: sink bonus + diversity of edge labels - length
            def _score(p):
                nd = self.nodes.get(p[-1])
                if nd is None:
                    return -999
                sink = 100 if nd['sinks'] else 0
                labels = set()
                for i in range(len(p) - 1):
                    for (t, m, lab) in self.successors(p[i]):
                        if (t, m) == p[i + 1]:
                            labels.add(lab)
                            break
                return sink + len(labels) * 5 - len(p)
            scored = sorted(candidates, key=lambda p: -_score(p))
            beam = scored[:beam_width]
        return added

    def _dfs_entry(self, ent, want, entry_seconds, chains, seen_sig, t0):
        """Iterative-deepening DFS from one entry; returns number of new chains."""
        import time
        added = 0
        for depth in range(1, self.max_depth + 1):
            if added >= want or time.time() - t0 > entry_seconds:
                break
            stack = [(ent, (ent,))]
            while stack and added < want:
                if time.time() - t0 > entry_seconds:
                    break
                cur, path = stack.pop()
                nd = self.nodes.get(cur)
                if nd is None:
                    continue
                if nd['sinks']:
                    sig = (path, tuple(sorted(map(tuple, nd['sinks']))))
                    if sig not in seen_sig:
                        seen_sig.add(sig)
                        chains.append({'project': self.uni.project,
                                       'entry': self.nodes[ent].get('entry_ctx', ent[0]),
                                       'path': [{'class': x[0], 'method': x[1]} for x in path],
                                       'sinks': nd['sinks']})
                        added += 1
                if len(path) >= depth:
                    continue
                for (tgt, meth, label) in reversed(self.successors(cur)):
                    if (tgt, meth) in path or (tgt, meth) not in self.live:
                        continue
                    stack.append(((tgt, meth), path + ((tgt, meth),)))
        return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('db')
    ap.add_argument('project')
    ap.add_argument('out')
    ap.add_argument('--max-depth', type=int, default=12)
    ap.add_argument('--per-entry', type=int, default=4000)
    ap.add_argument('--extra-edges', default=None, help='JSONL of {from:[class,method],targets:[methods]} LLM-proposed edges')
    ap.add_argument('--entry-seconds', type=float, default=20)
    ap.add_argument('--global-cap', type=int, default=200000)
    ap.add_argument('--beam-width', type=int, default=64)
    args = ap.parse_args()
    uni = Universe(args.db, args.project)
    g = ChainGraph(uni, args.max_depth)
    if args.extra_edges and pathlib.Path(args.extra_edges).exists():
        import json as _j
        extra = [_j.loads(l) for l in open(args.extra_edges)]
        g.extra = {(e['from'][0], e['from'][1]): e['targets'] for e in extra}
        for (fc, fm), tgts in g.extra.items():
            for t in tgts:
                g.caller_by_name.setdefault(t, []).append((fc, fm))
    else:
        g.extra = {}
    print(f"[{args.project}] nodes={len(g.nodes)} live={len(g.live)} "
          f"entries_live={sum(1 for k,n in g.nodes.items() if n['entry'] and k in g.live)}", file=sys.stderr)
    chains = g.search(per_entry_cap=args.per_entry, entry_seconds=args.entry_seconds,
                      global_cap=args.global_cap, beam_width=args.beam_width)
    with open(args.out, 'w') as f:
        for c in chains:
            f.write(json.dumps(c, ensure_ascii=False) + '\n')
    print(f"[{args.project}] chains={len(chains)} -> {args.out}", file=sys.stderr)

if __name__ == '__main__':
    main()

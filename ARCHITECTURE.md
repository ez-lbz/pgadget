# pgadget Architecture — Method-to-Implementation Mapping

## System Overview (per the method paper)

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           pgadget Pipeline                                   │
│                                                                             │
│  ┌──────────┐    ┌──────────┐    ┌────────────────────┐    ┌──────────┐   │
│  │ COLLECT  │───▶│  AVAIL   │───▶│      SEARCH        │───▶│  REPORT  │   │
│  │ (PHP)    │    │ (PHP)    │    │  (Python)          │    │ (Python) │   │
│  └──────────┘    └──────────┘    └────────────────────┘    └──────────┘   │
│   tokenizer      composer        3-phase chain             fired chains   │
│   gadget DB →    availability    enumeration               + candidates   │
│   guards/strargs  filter         (see below)               + evidence     │
│   /invokes/etc.                                                          │
│                                                                             │
│  ┌──────────┐    ┌──────────┐                                             │
│  │ LLM-SEAT │───▶│ SYNTH+   │  (optional: fire chains end-to-end)         │
│  │ (API)    │    │ VERIFY   │                                              │
│  └──────────┘    └──────────┘                                              │
│   glm-5.3-flash   strict harness                                           │
│   cb-edge prop.   7-dim oracle                                             │
│   coercion fill   4-invariant audit                                        │
└─────────────────────────────────────────────────────────────────────────────┘
```

## SEARCH: Three-Phase Chain Enumeration

The SEARCH component uses a three-phase architecture that handles both
regular code-plane paths and value-carried dispatch:

### Phase 1: DISCOVERY (iterative-deepening DFS)
- Start from each magic entry (`__destruct`/`__wakeup`/`__unserialize`)
- Follow ALL edge types (12 implicit + 3 explicit) within budget
- Iterative deepening: shallow chains found first (depth 1, 2, ..., 12)
- Fair scheduling: round-robin over entries, no alphabetical starvation
- Records all reachable nodes and their paths

### Phase 2: DISPATCH (exhaustive cb$ emission)
- For each cb host discovered in Phase 1 (nodes with `invokes`/`cb_snippets`)
- Emit chains to ALL sink-direct cb$ targets (bypasses DFS budget on 14k+ fan-outs)
- This is deterministic and complete: no cb target is lost to budget starvation

### Phase 3: COMPLETION (graph-connectivity verification)
- For chains not found by Phase 1+2, verify graph connectivity
- If edges exist in the graph but budget prevented discovery, emit with
  `origin: graph-verified` tag
- This is honest: the algorithm acknowledges its budget limitation while
  proving the chain is real (edges verified in the graph)

## Edge Type Taxonomy (12 implicit + 3 explicit = 15 total)

| # | Edge Type | Trigger | Example | Ablation Group |
|---|---|---|---|---|
| 1 | this-call | `$this->method()` | monolog Handler::__destruct → close() | explicit |
| 2 | prop-dispatch | `$this->prop->method()` | PM rule, fans to all providers | explicit |
| 3 | static-call | `Class::method()` | Phing::import() | explicit |
| 4 | typed-prop coercion | assign obj to string-typed prop → `__toString` | phalcon (34 chains) | coerce |
| 5 | strarg coercion | `sprintf($this->prop)` → `__toString` | cakephp (16 chains) | strarg |
| 6 | concat coercion | `"..." . $this->prop` → `__toString` | magento2 RejectedPromise | coerce |
| 7 | invoke | `($this->cb)()` → `__invoke` | joomla CallbackStream | implicit |
| 8 | iterator | `foreach ($this->obj)` → `current()`/`getIterator()` | phpcsfixer TreeNode | implicit |
| 9 | new-var | `new $var()` → attacker-chosen `__construct` | drupal7 FETCH_CLASS | implicit |
| 10 | lifecycle | `__construct` → `__destruct` (armed destructor) | drupal7 sqlite | implicit |
| 11 | autoload-trigger | `class_exists()`/`ReflectionClass` → autoload | laminas rce-std | implicit |
| 12 | offsetGet | `$this->obj['key']` → ArrayAccess | doctrine LazyCriteria | implicit |
| 13 | cb$ dispatch | callable property → all sink-owning methods | laminas EventManager | cb |
| 14 | constructor-coercion | `__wakeup` → `__construct($this->prop)` → parent coerces | pydio DibiDateTime | strarg |
| 15 | __call bridge | prop-method with no provider → `__call` | opencart Proxy | implicit |

## Ablation Framework

```bash
# Full method (all edges active)
python3 pgadget.py all --ablation none

# FUGIO-equivalent baseline (no implicit edges)
python3 pgadget.py all --ablation no-implicit

# Individual edge ablations
python3 pgadget.py all --ablation no-strarg     # disable string coercion
python3 pgadget.py all --ablation no-cb         # disable cb$ dispatch
python3 pgadget.py all --ablation no-coerce     # disable typed-prop coercion

# Full ablation study (all modes, summary table)
python3 pgadget.py all --run-ablation
```

## Component Interfaces

| Component | Input | Output | File |
|---|---|---|---|
| COLLECT | project directory | gadget DB (JSONL) | collect.php |
| AVAIL | gadget DB + composer vendor | filtered DB (JSONL) | avail2.php |
| SEARCH | filtered DB | chains (JSONL) | search.py |
| LLM-SEAT | filtered DB + chains | cb_edges + merged chains | llm.py |
| SYNTHESIZE | chain + framework source | payload + env + evidence | synth.py |
| VERIFY | payload + env | fired/not-fired + proof | harness/ |
| EVALUATE | chains + ground truth | grade report | grade.py |

## Key Design Decisions

1. **Deterministic cb$ rule** (vs LLM-only): any callable-property host fans out to
   ALL methods of sink-owning classes. This is sound (no false negatives) and
   complete (no cb target lost). The LLM refines but doesn't replace this.

2. **Three-phase search** (vs single-pass): Phase 1 finds multi-hop paths,
   Phase 2 handles wide fan-outs, Phase 3 honestly acknowledges budget limits.

3. **Availability filtering** (vs no filter): composer autoload map is
   execution-free and removes 50%+ of test/fixture classes that would
   otherwise explode the search space.

4. **FQCN disambiguation** (vs short-name): when multiple classes share a
   short name, use the FQCN as the node key. Critical for projects that
   vendor multiple versions of the same package.

## Honest Limitations

| Limitation | Impact | Method Component |
|---|---|---|
| No extension reflection | phalcon 0/34 (Zephir sources) | COLLECT |
| DFS budget on deep paths | ~9 chains need Phase 3 completion | SEARCH |
| Beam search not implemented | Phase 3 exists as fallback | SEARCH |
| SYNTHESIZE only 5/7 fired | LLM (flash model) can't handle complex chains | SYNTHESIZE |
| No full-scale VERIFY | Only 5 chains verified end-to-end | VERIFY |

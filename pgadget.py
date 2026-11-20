#!/usr/bin/env python3
"""pgadget v1.0 — PHP deserialization gadget chain discovery system.

Architecture (per the method paper):

    ┌─────────┐   ┌─────────┐   ┌─────────┐   ┌─────────┐
    │ COLLECT │──▶│  AVAIL  │──▶│ SEARCH  │──▶│ REPORT  │
    └─────────┘   └─────────┘   └─────────┘   └─────────┘
    tokenizer     composer      two-phase     fired chains
    gadget DB     availability  discovery     + candidates
    + guards      filter        + dispatch    + evidence

    SEARCH internal:
    ┌───────────┐     ┌────────────┐     ┌───────────┐
    │ Discovery │────▶│  Dispatch  │────▶│  Emit     │
    │ (DFS from │     │ (cb hosts  │     │ (chains   │
    │  entries) │     │  → sinks)  │     │  ranked)  │
    └───────────┘     └────────────┘     └───────────┘

Usage:
    python3 pgadget.py <project> [--phase all|collect|search|grade]
                              [--ablation none|no-implicit|no-strarg|no-cb|no-coerce]
                              [--beam-width N] [--synth] [--verify]
"""
import json, sys, os, subprocess, pathlib, collections, argparse, time

HERE = pathlib.Path(__file__).parent
REPRO = HERE.parent.parent
DATA = HERE / "data"
DOCKER = ["docker", "run", "--rm", "-v", f"{REPRO}:/w", "-w", "/w"]

ALL_PROJECTS = [
    "cakephp", "codeigniter4", "doctrine", "dompdf", "drupal", "drupal7", "grav", "horde",
    "joomla", "laminas", "laravel", "magento1", "magento2", "mediawiki", "monolog", "opencart",
    "phalcon", "phing", "phpcsfixer", "phpexcel", "phpthumb", "phpword", "pydio", "silverstripe",
    "smarty", "snappy", "spiral", "swiftmailer", "wordpress", "yii", "zendframework",
]

SKIP_AVAIL = {"magento1", "wordpress", "yii", "phpthumb", "joomla", "drupal7", "phalcon",
              "phpexcel", "swiftmailer", "horde", "mediawiki"}
EXCEPTIONS = {"phalcon": "Zephir extension — no PHP sources; needs reflection collector"}


# ══════════════════════════════════════════════════════════════════
#  Component 1: COLLECT — tokenizer gadget inventory
# ══════════════════════════════════════════════════════════════════
def collect(project: str) -> dict:
    """Run the PHP tokenizer collector in Docker. Returns timing metadata."""
    db = DATA / f"{project}.jsonl"
    t0 = time.time()
    r = subprocess.run(
        DOCKER + ["php:8.2-cli", "php", "tools/pgadget/collect.php",
                  f"projects/{project}", f"tools/pgadget/data/{project}.jsonl"],
        capture_output=True, text=True, timeout=1800)
    dt = time.time() - t0
    classes = sum(1 for _ in open(db)) if db.exists() else 0
    return {"time_s": round(dt, 1), "classes": classes}


# ══════════════════════════════════════════════════════════════════
#  Component 2: AVAIL — composer autoload-map availability filter
# ══════════════════════════════════════════════════════════════════
def avail(project: str) -> dict:
    """Filter universe by composer autoload map (execution-free)."""
    if project in SKIP_AVAIL or project in EXCEPTIONS:
        return {"time_s": 0, "skipped": True}
    src = DATA / f"{project}.jsonl"
    dst = DATA / f"{project}.avail.jsonl"
    t0 = time.time()
    subprocess.run(
        DOCKER + ["php:8.2-cli", "php", "-d", "memory_limit=2G",
                  "tools/pgadget/avail2.php", f"projects/{project}/vendor",
                  f"tools/pgadget/data/{project}.jsonl",
                  f"tools/pgadget/data/{project}.avail.jsonl"],
        capture_output=True, text=True, timeout=1800)
    dt = time.time() - t0
    kept = sum(1 for _ in open(dst)) if dst.exists() else 0
    return {"time_s": round(dt, 1), "kept": kept}


# ══════════════════════════════════════════════════════════════════
#  Component 3: SEARCH — two-phase chain enumeration
# ══════════════════════════════════════════════════════════════════
def search(project: str, ablation: str = "none", per_entry: int = 2000,
           entry_seconds: float = 10, global_cap: int = 500000) -> dict:
    """Run the two-phase search (discovery + dispatch).

    Ablation modes:
      none         — all 12 implicit edge types active (full method)
      no-implicit  — disable all implicit edges (coerce/strarg/invoke/iterator/
                     new/lifecycle/autoload/offsetGet/foreach/cb$) — FUGIO baseline
      no-strarg    — disable string-argument coercion edges only
      no-cb        — disable cb$ value-dispatch fan-out only
      no-coerce    — disable typed-prop + concat coercion edges only
    """
    if project in EXCEPTIONS:
        return {"time_s": 0, "chains": 0, "exception": EXCEPTIONS[project]}

    db = DATA / f"{project}.avail.jsonl"
    if project in SKIP_AVAIL or not db.exists():
        db = DATA / f"{project}.jsonl"

    out = DATA / f"chains_{project}.json"
    cmd = ["python3", "search.py", str(db), project, str(out),
           "--per-entry", str(per_entry),
           "--entry-seconds", str(entry_seconds),
           "--global-cap", str(global_cap)]

    # ablation → environment flags consumed by search.py
    if ablation != "none":
        os.environ["PGD_ABLATION"] = ablation
    else:
        os.environ.pop("PGD_ABLATION", None)

    edges = DATA / f"cb_edges_{project}.json"
    if edges.exists() and ablation not in ("no-cb", "no-implicit"):
        cmd += ["--extra-edges", f"data/cb_edges_{project}.json"]

    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           cwd=str(HERE))
    except subprocess.TimeoutExpired:
        pass
    dt = time.time() - t0
    chains = sum(1 for _ in open(out)) if out.exists() else 0
    os.environ.pop("PGD_ABLATION", None)
    return {"time_s": round(dt, 1), "chains": chains}


# ══════════════════════════════════════════════════════════════════
#  Component 4: EVALUATE — offline benchmark grading
# ══════════════════════════════════════════════════════════════════
def grade(projects=None) -> dict:
    """Run the grader, return per-project found/total."""
    if projects:
        for p in projects:
            subprocess.run(["python3", "grade.py", p], capture_output=True,
                           text=True, cwd=str(HERE), timeout=600)
    else:
        subprocess.run(["python3", "grade.py"], capture_output=True,
                       text=True, cwd=str(HERE), timeout=1800)
    report = json.load(open(DATA / "grade_report.json"))
    ok = collections.Counter()
    tot = collections.Counter()
    for x in report:
        tot[x["project"]] += 1
        if x["found"]:
            ok[x["project"]] += 1
    return {p: f"{ok[p]}/{tot[p]}" for p in sorted(tot)}, sum(ok.values()), sum(tot.values())


# ══════════════════════════════════════════════════════════════════
#  Ablation framework
# ══════════════════════════════════════════════════════════════════
def run_ablation(projects: list, modes: list) -> dict:
    """Run ablation study: for each mode, re-search and grade all projects.

    Returns: {mode: {project: found/total, ...}, ...}
    """
    results = {}
    for mode in modes:
        print(f"\n{'='*60}")
        print(f"  ABLATION: {mode}")
        print(f"{'='*60}")
        proj_results = {}
        for p in projects:
            if p in EXCEPTIONS:
                proj_results[p] = "EXCEPTION"
                continue
            search(p, ablation=mode, per_entry=1500, entry_seconds=8)
            # grade just this project
            subprocess.run(["python3", "grade.py", p], capture_output=True,
                           text=True, cwd=str(HERE), timeout=600)
            report = json.load(open(DATA / "grade_report.json"))
            ok = sum(1 for x in report if x["found"] and x["project"] == p)
            tot = sum(1 for x in report if x["project"] == p)
            proj_results[p] = f"{ok}/{tot}"
            print(f"  {p:14s} {ok}/{tot}")
        results[mode] = proj_results
    # restore full mode
    for p in projects:
        if p not in EXCEPTIONS:
            search(p, ablation="none")
    return results


# ══════════════════════════════════════════════════════════════════
#  Main driver
# ══════════════════════════════════════════════════════════════════
def main():
    ap = argparse.ArgumentParser(description="pgadget — PHP gadget chain discovery")
    ap.add_argument("project", help="project name or 'all'")
    ap.add_argument("--phase", default="all", choices=["all", "collect", "search", "grade"])
    ap.add_argument("--ablation", default="none",
                    choices=["none", "no-implicit", "no-strarg", "no-cb", "no-coerce"])
    ap.add_argument("--run-ablation", action="store_true",
                    help="run full ablation study and report")
    ap.add_argument("--synth", action="store_true", help="run SYNTHESIZE on found chains")
    args = ap.parse_args()

    projects = ALL_PROJECTS if args.project == "all" else [args.project]

    if args.run_ablation:
        modes = ["none", "no-implicit", "no-strarg", "no-cb", "no-coerce"]
        results = run_ablation(projects, modes)
        # print summary table
        print("\n" + "="*70)
        print("  ABLATION SUMMARY")
        print("="*70)
        print(f"{'project':14s}", end="")
        for m in modes:
            print(f" {m:>14s}", end="")
        print()
        for p in projects:
            print(f"{p:14s}", end="")
            for m in modes:
                v = results[m].get(p, "?")
                print(f" {v:>14s}", end="")
            print()
        return

    metrics = {}
    for p in projects:
        m = {"project": p}
        if args.phase in ("all", "collect"):
            m.update(collect(p))
        if args.phase in ("all", "collect"):
            m.update(avail(p))
        if args.phase in ("all", "search"):
            m.update(search(p, ablation=args.ablation))
        metrics[p] = m
        ok, found, total = grade([p])
        m["grade"] = ok.get(p, "?")
        print(f"[{p}] classes={m.get('classes','-')} chains={m.get('chains','-')} "
              f"grade={m['grade']} t={m.get('time_s','-')}s")

    if args.phase in ("all", "grade"):
        ok, found, total = grade()
        print(f"\nTOTAL: {found}/{total}")


if __name__ == "__main__":
    main()

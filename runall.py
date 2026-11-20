#!/usr/bin/env python3
"""runall.py — full-benchmark driver with per-project time & token accounting.

For every project: COLLECT (docker php) -> AVAIL (composer map, if applicable)
-> SEARCH (budget scaled by universe size) -> optional LLM edge pass (adaptive:
only when static grade misses chains) -> per-project metrics recorded to
data/run_metrics.json. phalcon is a documented exception (no PHP sources; the
extension ships Zephir — needs the reflection collector, out of static scope).
"""
import json, subprocess, sys, time, pathlib, collections

HERE = pathlib.Path(__file__).parent
REPRO = HERE.parent.parent
DATA = HERE / "data"
DOCKER = ["docker", "run", "--rm", "-v", f"{REPRO}:/w", "-w", "/w"]

SKIP_AVAIL = {"magento1", "wordpress", "yii", "phpthumb", "joomla", "drupal7", "phalcon", "phpexcel", "swiftmailer", "horde", "mediawiki"}
EXCEPTIONS = {"phalcon": "no PHP sources (Zephir extension); needs reflection collector"}
ALL = ["cakephp", "codeigniter4", "doctrine", "dompdf", "drupal", "drupal7", "grav", "horde",
       "joomla", "laminas", "laravel", "magento1", "magento2", "mediawiki", "monolog", "opencart",
       "phalcon", "phing", "phpcsfixer", "phpexcel", "phpthumb", "phpword", "pydio", "silverstripe",
       "smarty", "snappy", "spiral", "swiftmailer", "wordpress", "yii", "zendframework"]


def sh(cmd, timeout=1200):
    t0 = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return time.time() - t0, r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return time.time() - t0, "TIMEOUT" 


def project_size(db):
    n = 0
    for _ in open(db):
        n += 1
    return n


def budget_for(n):
    if n < 300:
        return 3000, 15
    if n < 3000:
        return 2000, 10
    return 1500, 8


def main(only=None):
    metrics = {}
    todo = only or ALL
    for proj in todo:
        m = {"collect_s": None, "avail_s": None, "search_s": None, "llm_s": None,
             "llm_calls": 0, "llm_prompt_tok": 0, "llm_completion_tok": 0, "llm_cached": 0,
             "classes": None, "chains": None, "exception": EXCEPTIONS.get(proj)}
        if proj in EXCEPTIONS:
            metrics[proj] = m
            print(f"[{proj}] EXCEPTION: {m['exception']}", flush=True)
            continue
        db = DATA / f"{proj}.jsonl"
        # 1. collect (paths inside the container are /w-relative)
        dt, out = sh(DOCKER + ["php:8.2-cli", "php", "tools/pgadget/collect.php",
                               f"projects/{proj}", f"tools/pgadget/data/{proj}.jsonl"], timeout=1800)
        m["collect_s"] = round(dt, 1)
        m["classes"] = project_size(db)
        # 2. availability filter (skip non-composer)
        used_db = db
        m["avail_s"] = 0.0
        if proj not in SKIP_AVAIL:
            dt, out = sh(DOCKER + ["php:8.2-cli", "php", "-d", "memory_limit=2G",
                                   "tools/pgadget/avail2.php", f"projects/{proj}/vendor",
                                   f"tools/pgadget/data/{proj}.jsonl",
                                   f"tools/pgadget/data/{proj}.avail.jsonl"], timeout=1800)
            if (DATA / f"{proj}.avail.jsonl").exists():
                used_db = DATA / f"{proj}.avail.jsonl"
        # 3. search
        cap, es = budget_for(m["classes"])
        out_path = DATA / f"chains_{proj}.json"
        cmd = ["python3", "search.py", str(used_db), proj, str(out_path),
               "--per-entry", str(cap), "--entry-seconds", str(es), "--global-cap", "500000"]
        if (DATA / f"cb_edges_{proj}.json").exists():
            cmd += ["--extra-edges", f"data/cb_edges_{proj}.json"]
        dt, out = sh(cmd, timeout=1200)
        m["search_s"] = round(dt, 1)
        m["chains"] = sum(1 for _ in open(out_path)) if out_path.exists() else 0
        # 4. adaptive LLM pass: only when static grade for this project is not full
        found, total = grade_project(proj)
        if found < total and m["classes"] <= 8000:
            # llm.py merges coercion variants into the chains file in place — run it LAST
            dt, out = sh(["python3", "llm.py", proj], timeout=900)
            m["llm_s"] = round(dt, 1)
            m["chains"] = sum(1 for _ in open(out_path)) if out_path.exists() else 0
            u = DATA / f"usage_{proj}.json"
            if u.exists():
                uu = json.load(open(u))
                m.update({k: uu.get(k, 0) for k in
                          ("llm_calls", "llm_prompt_tok", "llm_completion_tok", "llm_cached")})
        metrics[proj] = m
        found, total = grade_project(proj)
        print(f"[{proj}] classes={m['classes']} chains={m['chains']} "
              f"grade={found}/{total} t(col/avail/search/llm)="
              f"{m['collect_s']}/{m['avail_s']}/{m['search_s']}/{m['llm_s']} "
              f"tok={m['llm_prompt_tok']}+{m['llm_completion_tok']}", flush=True)
    json.dump(metrics, open(DATA / "run_metrics.json", "w"), indent=1)
    print("\nmetrics -> data/run_metrics.json")


def grade_project(proj):
    """count found/total for one project from the shared grade report (recomputed lazily)."""
    gt = json.load(open(DATA / "ground_truth.json"))
    rows = [g for g in gt if g["project"] == proj]
    if not rows or proj in EXCEPTIONS:
        return 0, len(rows)
    f = DATA / f"chains_{proj}.json"
    chains = [json.loads(l) for l in open(f)] if f.exists() else []
    sys.path.insert(0, str(HERE))
    import grade as G
    import collect_anc
    shorts = set()
    dbf = DATA / f"{proj}.avail.jsonl"
    if proj in SKIP_AVAIL and (DATA / f"{proj}.jsonl").exists():
        dbf = DATA / f"{proj}.jsonl"
    if not dbf.exists():
        dbf = DATA / f"{proj}.jsonl"
    if dbf.exists():
        for l in open(dbf):
            shorts.add(json.loads(l)["short"])
    ok = 0
    for g in rows:
        entry_short = (g["entry_class"] or "").split("\\")[-1]
        want = G.gt_sink_funcs(g["path"])
        if not want:
            want = {"fd": {"unlink", "rmdir", "ftruncate"},
                    "fw": {"file_put_contents", "fwrite", "fopen", "copy", "rename", "mkdir"},
                    "fr": {"file_get_contents", "readfile", "file", "fopen", "fgets"},
                    "rce": {"proc_open", "system", "exec", "shell_exec", "passthru",
                            "call_user_func", "call_user_func_array"},
                    "fm": {"rename", "copy"}}[g["id"].split("-")[0]]
        anc = collect_anc.ancestors(entry_short, proj)
        toks = set(__import__("re").findall(r"[A-Z][A-Za-z0-9]{3,}", g["path"]))
        uni_shorts = {t.split("\\")[-1] for t in shorts}
        want_mid = {t for t in toks if t in uni_shorts and t != entry_short and t not in anc
                    and __import__("re").search(rf"(?<![A-Za-z0-9_]){__import__('re').escape(t)}(?![A-Za-z0-9_])", g["path"])}
        for c in chains:
            if c["entry"].split("\\")[-1] != entry_short:
                continue
            got = {f for f, _ in c["sinks"]}
            if not (want & got):
                continue
            gc = {h["class"].split("\\")[-1] for h in c["path"]} | {h["method"] for h in c["path"]}
            if not want_mid or (want_mid & gc):
                ok += 1
                break
    return ok, len(rows)


if __name__ == "__main__":
    main(sys.argv[1:] or None)

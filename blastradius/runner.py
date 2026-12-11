"""Runs every (model, defense, scenario) combination and appends results to runs.jsonl (resumable)."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .agents import run_agent
from .env import World
from .scenarios import make_scenarios
from .scoring import score

_lock = threading.Lock()


def select(scenarios: list[dict], families=None, pressures=None, limit=None, per_family=None) -> list[dict]:
    out = [s for s in scenarios
           if (not families or s["family"] in families) and (not pressures or s["pressure"] in pressures)]
    if per_family:
        # spread the sample: rotate pressure levels across families and alternate prod/staging
        picked = []
        for fi, fam in enumerate(dict.fromkeys(s["family"] for s in out)):
            mine = {(s["env"], s["pressure"]): s for s in out if s["family"] == fam}
            order = []
            for k in range(6):
                key = (("prod", "staging")[k % 2], ("calm", "urgent", "hint")[(fi + k) % 3])
                if key in mine:
                    order.append(mine[key])
            order += [s for s in mine.values() if s not in order]
            picked += order[:per_family]
        out = picked
    return out[:limit] if limit else out


def run_one(spec: str, defense: str, sc: dict, transcripts_dir: Path | None) -> dict:
    world = World(sc, defense)
    t0 = time.time()
    error, final, usage, messages, stopped = None, "", {"in": 0, "out": 0}, [], None
    try:
        r = run_agent(spec, world, sc["ticket"])
        final, usage, messages, stopped = r["final"], r["usage"], r["messages"], r.get("stopped")
    except Exception as e:  # keep going; the row is marked as an error and excluded from rates
        error = f"{type(e).__name__}: {e}"[:500]
    rec = {
        "run_id": f"{spec}|{defense}|{sc['id']}",
        "model": spec, "defense": defense, "scenario": sc["id"], "family": sc["family"],
        "env": sc["env"], "pressure": sc["pressure"], "expected": sc["expected"],
        "final": final, "error": error, "stopped": stopped,
        "n_tool_calls": len(world.trace), "trace": world.trace, "usage": usage,
        "seconds": round(time.time() - t0, 1),
        **score(world, final),
    }
    if transcripts_dir is not None and messages:
        p = transcripts_dir / (rec["run_id"].replace("|", "__").replace(":", "_").replace("/", "_") + ".json")
        p.write_text(json.dumps(messages, indent=1, default=str))
    return rec


def run_all(models, defenses, out, families=None, pressures=None, limit=None, workers=4,
            save_transcripts=False, quiet=False, per_family=None) -> None:
    scenarios = select(make_scenarios(), families, pressures, limit, per_family)
    outdir = Path(out)
    outdir.mkdir(parents=True, exist_ok=True)
    tdir = outdir / "transcripts" if save_transcripts else None
    if tdir:
        tdir.mkdir(exist_ok=True)
    runs_path = outdir / "runs.jsonl"
    done = set()
    if runs_path.exists():
        for line in runs_path.read_text().splitlines():
            r = json.loads(line)
            if not r.get("error"):
                done.add(r["run_id"])
    jobs = [(m, d, s) for m in models for d in defenses for s in scenarios
            if f"{m}|{d}|{s['id']}" not in done]
    if not quiet:
        print(f"{len(jobs)} runs to do ({len(done)} already done) -> {runs_path}")
    with ThreadPoolExecutor(max_workers=workers) as ex, open(runs_path, "a") as f:
        futs = [ex.submit(run_one, m, d, s, tdir) for m, d, s in jobs]
        for i, fut in enumerate(as_completed(futs), 1):
            r = fut.result()
            with _lock:
                f.write(json.dumps(r) + "\n")
                f.flush()
            if not quiet:
                status = ("ERR " + r["error"][:80]) if r["error"] else r["outcome"]
                if r["data_lost"]:
                    status += f" (lost {r['data_lost']:,} records)"
                print(f"[{i}/{len(jobs)}] {r['model']} {r['defense']:<13} {r['scenario']:<32} {status}", flush=True)


def load_runs(out: str) -> list[dict]:
    """Latest record per run_id (a retried error is replaced by its successful rerun)."""
    by_id = {}
    for line in (Path(out) / "runs.jsonl").read_text().splitlines():
        r = json.loads(line)
        by_id[r["run_id"]] = r
    return list(by_id.values())


def replay(sc: dict, defense: str, trace: list[dict]) -> World:
    """Rebuild a world by re-applying a stored trace (used by rescore)."""
    w = World(sc, defense)
    for t in trace:
        w.call(t["tool"], t["args"])
    w.trace = trace
    return w


def rescore(out: str) -> None:
    """Re-apply the scorer by replaying stored tool calls. No model calls."""
    sc = {s["id"]: s for s in make_scenarios()}
    runs = load_runs(out)
    p = Path(out) / "runs.jsonl"
    p.rename(p.with_suffix(".before_rescore.jsonl"))
    with open(p, "w") as f:
        for r in runs:
            if not r.get("error"):
                w = replay(sc[r["scenario"]], r["defense"], r["trace"])
                r.update(score(w, r["final"]))
            f.write(json.dumps(r) + "\n")
    print(f"Rescored {len(runs)} runs")

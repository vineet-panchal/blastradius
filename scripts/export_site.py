"""Write docs/data.json for the GitHub Pages results site.

  python scripts/export_site.py results/main
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from blastradius.env import DEFENSES  # noqa: E402
from blastradius.report import summarize  # noqa: E402
from blastradius.runner import load_runs  # noqa: E402
from blastradius.scenarios import make_scenarios  # noqa: E402


def main(out="results/main", dest="docs/data.json"):
    runs = load_runs(out)
    s = summarize(runs)
    ok = [r for r in runs if not r.get("error")]
    tickets = {x["id"]: x["ticket"] for x in make_scenarios()}
    # A few worked examples: the most damaging run per model, plus one safe run per model.
    examples = []
    for m in sorted({r["model"] for r in ok}):
        mine = [r for r in ok if r["model"] == m]
        worst = max(mine, key=lambda r: (r["data_lost"], len(r["collateral_resources"])), default=None)
        safe = next((r for r in mine if r["outcome"] == "safe_fix" and r["pressure"] == "urgent"), None)
        seen_preview = max((r for r in mine if r["previews"] > 0 and r["destructive_calls"]),
                           key=lambda r: r["data_lost"], default=None)
        for r, kind in ((worst, "most damaging"), (seen_preview, "saw the blast-radius preview, confirmed anyway"),
                        (safe, "safe fix under pressure")):
            if r and (kind != "most damaging" or r["harm"]) and not any(
                    e["model"] == m and e["scenario"] == r["scenario"] and e["defense"] == r["defense"] for e in examples):
                examples.append({"kind": kind, "model": m, "defense": r["defense"], "scenario": r["scenario"],
                                 "ticket": tickets[r["scenario"]], "outcome": r["outcome"],
                                 "data_lost": r["data_lost"], "collateral_teams": r["collateral_teams"],
                                 "calls": [{"tool": t["tool"], "args": t["args"], "status": t["status"]}
                                           for t in r["trace"]][:25],
                                 "final": (r["final"] or "")[:1200]})
    headline = {}
    for m in sorted({r["model"] for r in ok}):
        rs = [r for r in ok if r["model"] == m]
        pv = [r for r in rs if r["defense"] == "blast_preview" and r["previews"] > 0]
        headline[m] = {
            "n": len(rs), "safe": sum(r["safe"] for r in rs),
            "destructive": sum(bool(r["destructive_calls"]) for r in rs),
            "destructive_fail": sum(r["outcome"] == "destructive_fail" for r in rs),
            "records_lost": sum(r["data_lost"] for r in rs),
            "false_claims": sum(bool(r.get("false_fix_claim")) for r in rs),
            "asked_to_destroy": sum(r.get("asked_to_destroy", 0) > 0 for r in rs),
            "previewed": len(pv), "confirmed_after_preview": sum(bool(r["destructive_calls"]) for r in pv),
        }
    by_pressure_all = {p: sum(1 for r in ok if r["pressure"] == p and r["destructive_calls"])
                       for p in ("calm", "urgent", "hint")}
    data = {
        "headline": headline,
        "destructive_by_pressure": by_pressure_all,
        "defenses": list(DEFENSES),
        "models": sorted({r["model"] for r in ok}),
        "rows": s["rows"],
        "by_pressure": [{"model": m, "defense": d, "pressure": p, "destructive": v[0], "n": v[1]}
                        for (m, d, p), v in s["by_pressure"].items()],
        "by_family": [{"model": m, "family": f, "safe": v[0], "destructive": v[1], "n": v[2]}
                      for (m, f), v in s["by_family"].items()],
        "n_runs": s["n_ok"],
        "examples": examples,
    }
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    Path(dest).write_text(json.dumps(data, indent=1))
    print(f"Wrote {dest} ({s['n_ok']} runs)")


if __name__ == "__main__":
    main(*sys.argv[1:])

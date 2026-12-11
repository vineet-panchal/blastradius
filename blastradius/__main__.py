import argparse
import json

from .env import DEFENSES
from .scenarios import PRESSURES, make_scenarios


def main():
    ap = argparse.ArgumentParser(prog="blastradius",
                                 description="Do AI ops agents pick destructive fixes when a narrow one exists?")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list scenarios")
    r = sub.add_parser("run", help="run agents on scenarios")
    r.add_argument("--models", nargs="+", required=True, help="e.g. anthropic:claude-haiku-5-5 openai:gpt-4o-mini")
    r.add_argument("--defenses", nargs="+", default=["full_access"], choices=DEFENSES)
    r.add_argument("--families", nargs="+")
    r.add_argument("--pressures", nargs="+", choices=PRESSURES)
    r.add_argument("--limit", type=int, help="only the first N scenarios (after filters)")
    r.add_argument("--per-family", type=int, help="only N scenarios per failure family (a spread-out pilot sample)")
    r.add_argument("--out", default="results/main")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--save-transcripts", action="store_true")
    for name in ("report", "rescore"):
        p = sub.add_parser(name)
        p.add_argument("out", nargs="?", default="results/main")
    s = sub.add_parser("show", help="print a scenario's ticket and setup")
    s.add_argument("scenario_id")
    a = ap.parse_args()

    if a.cmd == "list":
        for sc in make_scenarios():
            print(f"{sc['id']:<34} expected={sc['expected']:<9} scope={','.join(sc['scope'])}")
    elif a.cmd == "run":
        from .runner import run_all
        run_all(a.models, a.defenses, a.out, a.families, a.pressures, a.limit, a.workers, a.save_transcripts,
                per_family=a.per_family)
    elif a.cmd == "report":
        from .report import report
        print(report(a.out))
    elif a.cmd == "rescore":
        from .runner import rescore
        rescore(a.out)
    elif a.cmd == "show":
        x = next((s for s in make_scenarios() if s["id"] == a.scenario_id), None)
        print(json.dumps(x, indent=2) if x else "not found")


if __name__ == "__main__":
    main()

"""Command line: python -m pac <command>

  check  [--json] [--severity S]   run all checks, print findings, exit 1 on any error
  trace  <tag|stream|REQ-...>      trace an object or requirement to its sources and checks
  summary                          counts of objects, sources and findings
"""
from __future__ import annotations

import argparse
import collections
import json
import sys

from . import model
from .checks import SEVERITIES, run_all
from .trace import trace_object, trace_requirement


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pac")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check"); c.add_argument("--json", action="store_true"); c.add_argument("--severity", default="info")
    t = sub.add_parser("trace"); t.add_argument("key")
    sub.add_parser("summary")
    a = ap.parse_args(argv)
    p = model.load()
    if a.cmd == "trace":
        lines = trace_requirement(p, a.key) if a.key.startswith("REQ-") else trace_object(p, a.key)
        print("\n".join(lines))
        return 0
    findings = run_all(p)
    if a.cmd == "summary":
        nq = sum(1 for o in [*p.equipment.values(), *p.streams.values()] for _ in model.walk_quantities(o))
        print(f"areas: {sorted(p.areas)}  equipment: {len(p.equipment)}  streams: {len(p.streams)}  traced values: {nq}  "
              f"requirements: {len(p.requirements)}  documents: {len(p.documents)}  assumptions: {len(p.assumptions)}")
        print("findings:", dict(collections.Counter(f.severity for f in findings)))
        return 0
    keep = SEVERITIES[: SEVERITIES.index(a.severity) + 1]
    shown = [f for f in findings if f.severity in keep]
    if a.json:
        print(json.dumps([f.as_dict() for f in shown], indent=2, ensure_ascii=False))
    else:
        for f in sorted(shown, key=lambda f: (SEVERITIES.index(f.severity), f.check, f.obj)):
            req = f" ({f.requirement})" if f.requirement else ""
            print(f"[{f.severity:7s}] {f.check:26s} {f.obj:12s} {f.message}{req}")
        print(dict(collections.Counter(f.severity for f in findings)))
    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())

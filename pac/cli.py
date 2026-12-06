"""Command line: python -m pac <command>

  check  [--json] [--severity S]   run all checks, print findings, exit 1 on any error
  trace  <tag|stream|REQ-...>      trace an object or requirement to its sources and checks
  summary                          counts of objects, sources and findings
  dexpi export [--scope S]         write dexpi/<sheet>.xml (+ .svg) for every area (needs pydexpi, Python 3.12)
  dexpi trace <item> [--scope S]   P&ID tag / line / loop number -> YAML object -> sources
  dexpi drift [--scope S]          differences between dexpi/<sheet>.xml and the YAML model
  dexpi pull-layout --scope S      keep equipment moved in the P&ID: write curation/layout/<sheet>.yaml
  pfd [--out DIR]                  one-page summary PFD -> docs/pfd/summary-pfd.dot/.svg/.pdf (needs Graphviz)
  calcs                            design calculations -> docs/design-calcs.md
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
    d = sub.add_parser("dexpi"); d.add_argument("action", choices=["export", "trace", "drift", "pull-layout"]); d.add_argument("item", nargs="?")
    d.add_argument("--scope"); d.add_argument("--xml")
    f = sub.add_parser("pfd"); f.add_argument("--out", default="docs/pfd")
    sub.add_parser("calcs")
    a = ap.parse_args(argv)
    p = model.load()
    if a.cmd == "pfd":
        from . import pfd
        for x in pfd.write(p, p.root / a.out):
            print("wrote", x.relative_to(p.root))
        return 0
    if a.cmd == "calcs":
        from . import calcs
        print("wrote", calcs.write(p).relative_to(p.root))
        return 0
    if a.cmd == "dexpi":
        return _dexpi(p, a)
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


def _dexpi(p, a) -> int:
    from .dexpi import export as ex, trace as tr
    scopes = list(ex.area_scopes(p))
    names = [a.scope] if a.scope else scopes
    if a.action == "export":
        from pydexpi.loaders.public import load_xml_file
        from pydexpi.validation.default_validator import validate
        bad = 0
        for name in names:
            _, path = ex.export(p, name, p.root / "dexpi", name)
            issues = validate(load_xml_file(path))
            svg = ex.render_svg(path)
            print(f"wrote {path.relative_to(p.root)} and {svg.relative_to(p.root)}  validation issues: {len(issues)}")
            bad += len(issues)
        return 1 if bad else 0
    if a.action == "trace":
        for name in names:
            xml = a.xml or p.root / "dexpi" / f"{name}.xml"
            lines = tr.trace_item(p, xml, a.item)
            if a.scope or "not found" not in lines[0]:
                print("\n".join(lines))
                return 0
        print(f"{a.item}: not found in any P&ID")
        return 1
    if a.action == "pull-layout":
        if not a.scope:
            print("pull-layout needs --scope")
            return 2
        f = tr.pull_layout(p, a.scope, a.xml or p.root / "dexpi" / f"{a.scope}.xml")
        print(f"wrote {f.relative_to(p.root)}")
        return 0
    n = 0
    for name in names:
        diffs = tr.drift(p, name, a.xml or p.root / "dexpi" / f"{name}.xml")
        for d in diffs:
            print(f"{name}: [{d.get('domain')}] " + d["text"] + (f"   [code object {d['key']}]" if d.get("key") else ""))
        n += len(diffs)
    print(f"{n} difference(s)")
    return 1 if n else 0


if __name__ == "__main__":
    sys.exit(main())

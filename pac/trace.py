"""Trace between ideas (requirements), code (YAML objects) and source documents.

  idea -> code : which objects and checks implement a requirement
  code -> idea : where every value of an object came from, and which requirements it serves
"""
from __future__ import annotations

from .checks import CHECKS, run_all
from .model import Plant, walk_quantities


def _fmt_q(q):
    if "text" in q:
        return q["text"]
    v = "TBD" if q["value"] is None else q["value"]
    return f"{v} {q['unit']}"


def trace_object(p: Plant, key: str) -> list[str]:
    obj = p.equipment.get(key) or p.streams.get(key.removeprefix("stream:"))
    if obj is None:
        raise KeyError(key)
    is_stream = key not in p.equipment
    k = ("stream:" + str(obj["id"])) if is_stream else key
    lines = [f"{k}  ({obj.get('service')})", f"  file:    {p.files[k].relative_to(p.root)}", f"  defined: {_doc(p, obj['source'])}"]
    reqs = set(obj.get("satisfies", []))
    findings = [f for f in run_all(p) if f.obj == k]
    reqs |= {f.requirement for f in findings if f.requirement}
    # requirements whose rule checks look at this object type
    lines.append("  values -> sources:")
    for path, q in walk_quantities(obj):
        lines.append(f"    {path:45s} {_fmt_q(q):>18s}   <- {_doc(p, q['source'])}")
    if reqs:
        lines.append("  serves / checked against:")
        for rid in sorted(reqs):
            r = p.requirements[rid]
            lines.append(f"    {rid}: {r['statement']}  <- {_doc(p, r['source'])}")
    if findings:
        lines.append("  findings:")
        for f in findings:
            lines.append(f"    [{f.severity}] {f.check}: {f.message}")
    return lines


def trace_requirement(p: Plant, rid: str) -> list[str]:
    r = p.requirements[rid]
    lines = [f"{rid}: {r['statement']}", f"  source: {_doc(p, r['source'])}", f"  status: {r.get('status')}"]
    if r.get("parameters"):
        lines.append(f"  parameters: {r['parameters']}")
    sat = [t for t, e in p.equipment.items() if rid in e.get("satisfies", [])] + [f"area {a}" for a, ar in p.areas.items() if rid in ar.get("satisfies", [])]
    if sat:
        lines.append(f"  implemented by: {', '.join(sat)}")
    lines.append(f"  verified by: {', '.join(r.get('verified_by') or ['(no check yet)'])}")
    fs = [f for f in run_all(p) if f.requirement == rid]
    lines.append(f"  findings: {len(fs)}")
    for f in fs:
        lines.append(f"    [{f.severity}] {f.obj}: {f.message}")
    return lines


def _doc(p: Plant, ref: str) -> str:
    doc, _, loc = ref.partition("#")
    d = p.documents.get(doc, {})
    rev = f" {d['revision']}" if d.get("revision") else ""
    return f"{doc}{rev} [{loc}]" if loc else f"{doc}{rev}"

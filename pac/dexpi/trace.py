"""Read a DEXPI P&ID back into the plant-as-code world.

  index()       every DEXPI object that carries 'pac:*' PersistentIdentifiers
  trace_item()  P&ID item (tag, line number, loop number) -> YAML object -> requirements -> source documents
  drift()       regenerate the P&ID from the YAML and diff it against the file on disk; any
                difference means the P&ID and the code disagree (someone edited one of them)
"""
from __future__ import annotations

import pathlib

import yaml
from pydexpi import pydexpi_classes as C
from pydexpi.diff import id_diff
from pydexpi.loaders.public import load_xml_file
from pydexpi.toolkits.model_toolkit import get_all_instances_in_model

from ..model import Plant
from ..trace import _doc, trace_object
from .export import Builder, _stable_ids


def _pid(obj, ctx):
    for p in getattr(obj, "persistentIdentifiers", None) or []:
        if p.context == ctx:
            return p.value
    return None


def index(model) -> dict[str, object]:
    out = {}
    for obj in get_all_instances_in_model(model, C.PyDexpiBaseModel):
        key = _pid(obj, "pac:object")
        if key:
            out[key] = obj
    return out


def _find(model, query):
    for obj in get_all_instances_in_model(model, C.PyDexpiBaseModel):
        names = [getattr(obj, a, None) for a in ("tagName", "lineNumber", "processInstrumentationFunctionNumber", "pipingComponentNumber")]
        if query in names or _pid(obj, "pac:object") == query:
            return obj
    return None


def trace_item(p: Plant, xml: str | pathlib.Path, query: str) -> list[str]:
    model = load_xml_file(xml)
    obj = _find(model, query)
    if obj is None:
        return [f"{query}: not found in {xml}"]
    key = _pid(obj, "pac:object")
    lines = [f"P&ID item {query}: DEXPI {type(obj).__name__} id={obj.id} in {pathlib.Path(xml).name}",
             f"  -> code object: {key}  (file {_pid(obj, 'pac:file') or '-'})"]
    if _pid(obj, "pac:source"):
        lines.append(f"  -> source: {_doc(p, _pid(obj, 'pac:source'))}")
    if key in p.equipment or key.startswith("stream:"):
        lines += ["  " + l for l in trace_object(p, key)]
    elif key.startswith("loop:"):
        lid = key.split(":", 1)[1].split(".")[0]
        from .export import area_scopes
        sc = area_scopes(p).get(pathlib.Path(xml).stem)
        ins = yaml.safe_load((p.root / sc["instrumentation"]).read_text()) if sc else {}
        l = (ins.get("loops") or {}).get(lid) or (ins.get("monitoring") or {}).get(lid)
        if l:
            lines.append(f"  loop {lid}: {l['letters']} {l['function']}  <- {_doc(p, l['source'])}")
        for iid, il in (ins.get("interlocks") or {}).items():
            if il.get("uses") == lid:
                lines.append(f"  used by interlock {iid}: {il['cause']} -> {il['action']}  <- {_doc(p, il['source'])}")
    return lines


def drift(p: Plant, scope: str, xml: str | pathlib.Path) -> list[dict]:
    """Differences between the P&ID on disk and the P&ID the YAML model generates now.

    Each entry: {id, key (pac:object of the nearest traced owner), kind, domain, attribute, pid, yaml, text}.
    domain is pyDEXPI's: 'conceptual' (engineering data), 'graphics' (the drawing) or 'metadata'.
    """
    expected = Builder(p, scope).build()
    actual = load_xml_file(xml)
    _stable_ids(actual)   # drawing primitives carry no id in the XML; name them as the export does
    keys = {**_owners(actual), **_owners(expected)}
    r = id_diff(expected, actual)
    out = []
    for m in r.modified_objects:
        oid = m.object_id_2
        for ch in m.changes:
            what = ch.attribute_name if ch.category == "data" else f"{ch.attribute_name} ({ch.category})"
            out.append({"id": oid, "key": keys.get(oid), "kind": "changed", "attribute": ch.attribute_name, "domain": m.domain,
                        "pid": _short(ch.new_value), "yaml": _short(ch.old_value),
                        "text": f"{oid}: {what} is {_short(ch.new_value)} in the P&ID, {_short(ch.old_value)} from the YAML"})
    out += [{"id": a.object_id, "key": keys.get(a.object_id), "kind": "pid_only", "domain": a.domain, "text": f"{a.object_id}: in the P&ID only"} for a in r.added_objects]
    out += [{"id": x.object_id, "key": keys.get(x.object_id), "kind": "yaml_only", "domain": x.domain, "text": f"{x.object_id}: in the YAML model only"} for x in r.removed_objects]
    return out


def _owners(model) -> dict[str, str]:
    """DEXPI id -> pac:object key, inherited down the composition tree for untraced children."""
    out = {}

    def walk(obj, owner):
        if not isinstance(obj, C.PyDexpiBaseModel):
            return
        owner = _pid(obj, "pac:object") or owner
        if getattr(obj, "id", None) and owner:
            out[obj.id] = owner
        for name, field in type(obj).model_fields.items():
            if (field.json_schema_extra or {}).get("attribute_category") != "composition":
                continue
            v = getattr(obj, name, None)
            for child in (v if isinstance(v, list) else [v]):
                walk(child, owner)

    walk(model, None)
    return out


def _short(v):
    if isinstance(v, C.PyDexpiBaseModel):
        return v.id
    if isinstance(v, list) and v and all(isinstance(x, C.PyDexpiBaseModel) for x in v):
        return "[" + ", ".join(x.id for x in v) + "]"
    if isinstance(v, C.MultiLanguageString):
        return repr(" / ".join(x.value for x in v.singleLanguageStrings))
    if isinstance(v, C.PhysicalQuantity):
        return f"{v.value:g} {v.unit}"
    if hasattr(v, "value") and hasattr(v, "unit"):
        return f"{v.value:g} {v.unit}"
    return repr(v)[:60]


def symbol_positions(model) -> dict[str, tuple[float, float]]:
    """Tag -> position of its symbol on the sheet, read from the P&ID's drawing."""
    out = {}
    for g in (model.diagram.groups if model.diagram else []):
        obj = getattr(g, "represents", None)
        tag = getattr(obj, "tagName", None)
        if not tag:
            continue
        for tg in g.groups:
            if isinstance(tg, C.Static):
                for el in tg.elements:
                    if isinstance(el, C.ShapeUsage):
                        out[tag] = (el.position.x, el.position.y)
                        break
    return out


def pull_layout(p: Plant, scope: str, xml, out: pathlib.Path | None = None) -> pathlib.Path:
    """Keep equipment someone moved in the P&ID: write their positions to curation/layout/<scope>.yaml.

    The layout overlay is curated input like any other; the next export places those symbols
    where the designer put them and routes the lines around them.
    """
    moved = symbol_positions(load_xml_file(xml))
    gen = symbol_positions(Builder(p, scope).build())
    f = out or p.root / "curation" / "layout" / f"{scope}.yaml"
    cur = (yaml.safe_load(f.read_text()) or {}) if f.exists() else {}
    pos = cur.get("positions") or {}
    for tag, (x, y) in moved.items():
        g = gen.get(tag)
        if g is None or abs(g[0] - x) > 0.5 or abs(g[1] - y) > 0.5:
            pos[tag] = [round(x, 1), round(y, 1)]
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# Equipment positions pinned on the P&ID sheet (mm, Y down), pulled from the drawing.\n"
                 "# Written by `python -m pac dexpi pull-layout`; delete a line to let the layout place it again.\n"
                 + yaml.safe_dump({"positions": dict(sorted(pos.items()))}, sort_keys=False))
    return f

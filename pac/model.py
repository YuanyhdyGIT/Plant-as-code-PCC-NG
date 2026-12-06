"""Load the plant model (YAML files) into plain Python objects. Engine copied from plant-as-code-saf and trimmed."""
from __future__ import annotations

import dataclasses
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent


@dataclasses.dataclass
class Plant:
    root: pathlib.Path
    plant: dict
    documents: dict
    requirements: dict          # id -> requirement
    areas: dict                 # area number -> area.yaml
    equipment: dict             # tag -> item
    streams: dict               # stream id -> stream
    files: dict                 # object key -> file path, for error messages
    nodes: dict = dataclasses.field(default_factory=dict)
    basis: dict = dataclasses.field(default_factory=dict)
    assumptions: dict = dataclasses.field(default_factory=dict)
    legs: dict = dataclasses.field(default_factory=dict)       # unnumbered connections (none in PCC-NG; kept for the DEXPI engine)

    def q(self, obj, path):
        """Value at a dotted path, e.g. q(eq, 'process.duty_kw')."""
        for k in path.split("."):
            obj = obj.get(k) if isinstance(obj, dict) else None
        return obj.get("value") if isinstance(obj, dict) else obj

    def A(self, key):
        return self.assumptions[key]["value"]


def _load(p: pathlib.Path):
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def load(root: pathlib.Path | str = ROOT) -> Plant:
    root = pathlib.Path(root)
    plant = _load(root / "plant.yaml")
    documents = _load(root / "sources" / "documents.yaml")["documents"]
    reqs, files = {}, {}
    for f in sorted((root / "requirements").glob("*.yaml")):
        for r in _load(f)["requirements"]:
            reqs[r["id"]] = r
            files[r["id"]] = f
    areas, equipment, streams = {}, {}, {}
    for num, a in plant["areas"].items():
        d = root / a["path"]
        area = _load(d / "area.yaml")
        area["_path"] = a["path"]
        areas[int(num)] = area
        for f in sorted((d / "equipment").glob("*.yaml")):
            e = _load(f)
            equipment[e["tag"]] = e
            files[e["tag"]] = f
        for f in sorted((d / "streams").glob("*.yaml")):
            s = _load(f)
            streams[str(s["id"])] = s
            files["stream:" + str(s["id"])] = f
    nodes = _load(root / "curation" / "nodes.yaml")["nodes"]
    basis = _load(root / "basis" / "design_basis.yaml")
    assumptions = _load(root / "basis" / "assumptions.yaml")["assumptions"]
    return Plant(root, plant, documents, reqs, areas, equipment, streams, files, nodes, basis, assumptions)


def walk_quantities(obj, path=""):
    """Yield (path, quantity) for every traced quantity or traced text inside obj."""
    if isinstance(obj, dict):
        if "source" in obj and ("value" in obj or "text" in obj):
            yield path, obj
            return
        for k, v in obj.items():
            yield from walk_quantities(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk_quantities(v, f"{path}[{i}]")


def walk_sources(obj, path=""):
    """Yield (path, source_ref) for every 'source' key anywhere in obj."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else k
            if k == "source" and isinstance(v, str):
                yield path or "(root)", v
            else:
                yield from walk_sources(v, p)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from walk_sources(v, f"{path}[{i}]")

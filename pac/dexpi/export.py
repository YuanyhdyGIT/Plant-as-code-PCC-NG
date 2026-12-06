"""Generate a DEXPI 2.0.1 P&ID model (XML) for one scope of the plant from the YAML model.

Every DEXPI object that comes from the YAML carries PersistentIdentifiers:
  context 'pac:object'  -> the YAML object key (tag, stream:<id>, loop id)
  context 'pac:file'    -> the YAML file it was generated from
  context 'pac:source'  -> the source-document reference of that object
so a P&ID item can be traced back to code, requirement and source document
(see pac.dexpi.trace). The XML is generated; edit the YAML and regenerate.

One P&ID per plant area (area_scopes); pac.dexpi.drawing lays out the sheet.
"""
from __future__ import annotations

import pathlib

import yaml
from pydexpi import pydexpi_classes as C
from pydexpi.loaders.xml_serializer import DexpiXmlSerializer

from ..model import Plant

TYPE_MAP = {
    "reactor": C.ProcessEquipment, "vessel": C.PressureVessel, "separator": C.GravitationalSeparator,
    "electric_heater": C.ElectricHeater, "heat_exchanger": C.TubularHeatExchanger, "air_cooler": C.AirCoolingSystem,
    "pump": C.CentrifugalPump, "compressor": C.Compressor, "mixer": C.StaticMixer, "tank": C.Tank, "package": C.ProcessEquipment,
}

TYPE_MAP["miscellaneous"] = C.ProcessEquipment
TYPE_MAP.update({"adsorber": C.PressureVessel, "column": C.ProcessColumn, "fan": C.Fan, "vacuum_pump": C.Compressor})


def area_scopes(p: Plant) -> dict[str, dict]:
    """One P&ID per plant area: its equipment, every line that touches it, and the junctions it owns.

    A junction (header, tee, mixer) is drawn on one sheet only, its home: the area whose
    equipment it connects most (outlets count a little more, to break ties). Elsewhere a line
    to it ends at an off-page connector that names it.
    """
    area_of = {tag: int(e["area"]) for tag, e in p.equipment.items()}
    ends = {sid: (s["from"].get("equipment") or s["from"].get("node"), s["to"].get("equipment") or s["to"].get("node"))
            for sid, s in p.streams.items()}
    ends.update({sid: (l["from"], l["to"]) for sid, l in p.legs.items()})
    score = {}
    for sid, (a, b) in ends.items():
        for node, other, w in ((a, b, 1.5), (b, a, 1.0)):   # node feeds `other` (outlet) or is fed by it
            if node in p.nodes and other in area_of:
                score.setdefault(node, {}).setdefault(area_of[other], 0.0)
                score[node][area_of[other]] += w
    home = {n: max(sc.items(), key=lambda kv: (kv[1], -kv[0]))[0] for n, sc in score.items()}
    home.update({n: int(d["home_area"]) for n, d in p.nodes.items() if d.get("home_area")})
    out = {}
    for num, area in sorted(p.areas.items()):
        name = "area-" + pathlib.Path(area["_path"]).name
        eq = sorted(t for t, a in area_of.items() if a == num)
        mine = set(eq) | {n for n, h in home.items() if h == num}
        lines = sorted((sid for sid, (a, b) in ends.items() if a in mine or b in mine), key=_line_key)
        out[name] = {"title": f"Area {num}: {area.get('name', '')}", "area": num, "equipment": eq, "streams": lines,
                     "junctions": sorted(n for n, h in home.items() if h == num), "home": home, "area_of": area_of,
                     "pfds": [x["id"] for x in area.get("pfds", [])],
                     "instrumentation": f"curation/instrumentation/{name}.yaml"}
    return out


def _line_key(sid):
    import re
    m = re.match(r"(U-)?(\d+)(.*)", sid)
    return (1 if m and m.group(1) else 0, int(m.group(2)) if m else 0, m.group(3) if m else sid)


def _id(prefix, key):
    return f"{prefix}_" + "".join(ch if ch.isalnum() else "_" for ch in str(key))


def _pids(obj_key, file=None, source=None):
    out = [C.PersistentIdentifier(id=_id("PID", f"{obj_key}_obj"), context="pac:object", value=obj_key)]
    if file:
        out.append(C.PersistentIdentifier(id=_id("PID", f"{obj_key}_file"), context="pac:file", value=str(file)))
    if source:
        out.append(C.PersistentIdentifier(id=_id("PID", f"{obj_key}_src"), context="pac:source", value=source))
    return out


def _mls(text):
    return C.MultiLanguageString(singleLanguageStrings=[C.SingleLanguageString(language="en", value=text)])


def _v(q):
    return None if not q else q.get("value")


def _pq(q, unit):
    v = _v(q)
    return None if v is None else C.PhysicalQuantity(value=float(v), unit=unit)


class Builder:
    def __init__(self, p: Plant, scope: str, draw: bool = True):
        self.p, self.name, self.scope = p, scope, area_scopes(p)[scope]
        self.draw = draw
        self.items, self.nozzles, self.chambers = {}, {}, {}   # tag -> item; (tag, stream) -> nozzle; (tag, side) -> chamber
        self.systems, self.segments = [], {}
        self.pifs, self.loops, self.valves = [], [], {}       # valves: stream -> [valve, ...]
        self.lines = {}        # stream -> {system, segment, pipes, src, tgt, ends, valves, size, service}
        self.connectors = {}   # connector id -> {"kind": junction|offpage, "ref": ..., "label": ...}
        self.pif_info = {}     # loop id -> {"pif", "loop", "group"}

    # -------------------------------------------------------------- equipment
    def equipment(self):
        for tag in self.scope["equipment"]:
            e = self.p.equipment[tag]
            cls = TYPE_MAP.get(e["type"], C.ProcessEquipment)
            area, typ, num = tag.split("-")
            chambers = []
            for side, s in e["sides"].items():
                ch = C.Chamber(id=_id("CH", f"{tag}_{side}"), subTagName=side, chamberDescription=_mls(f"{side} side" + (f": {s['fluid']}" if s.get("fluid") else "")),
                               upperLimitDesignPressure=_pq(s.get("design_pressure"), C.PressureGaugeUnit.BAR),
                               upperLimitDesignTemperature=_pq(s.get("design_temperature"), C.TemperatureUnit.DEGREECELSIUS),
                               materialOfConstructionCode=(e.get("mechanical", {}).get("material") or {}).get("text"),
                               persistentIdentifiers=_pids(f"{tag}.sides.{side}", source=(s.get("design_pressure") or {}).get("source")))
                chambers.append(ch)
                self.chambers[(tag, side)] = ch
            desc = e["service"] + (f" ({e['process']['reactor_type']['text']})" if e.get("process", {}).get("reactor_type") else "")
            item = cls(id=_id("EQ", tag), tagName=tag, tagNamePrefix=f"{area}-{typ}", tagNameSequenceNumber=num, tagNameSuffix=(e.get("spares") or "").lstrip("-") or None,
                       equipmentDescription=_mls(desc), chambers=chambers, nozzles=[],
                       persistentIdentifiers=_pids(tag, self.p.files[tag].relative_to(self.p.root), e["source"]))
            self._attributes(item, e)
            self.items[tag] = item

    def _attributes(self, item, e):
        pr, mech = e.get("process", {}), e.get("mechanical", {})
        sets = {
            "designHeatFlowRate": _pq(pr.get("duty_kw") or pr.get("duty") or pr.get("heat_duty"), C.PowerUnit.KILOWATT),
            "designHeatTransferArea": _pq(pr.get("area_design"), C.AreaUnit.METRESQUARED),
            "nominalCapacityVolume": _pq(mech.get("volume"), C.VolumeUnit.METRECUBED),
        }
        for k, v in sets.items():
            if v is not None and k in type(item).model_fields:
                setattr(item, k, v)

    def nozzle(self, tag, sid, direction):
        key = (tag, sid)
        if key in self.nozzles:
            return self.nozzles[key]
        e = self.p.equipment[tag]
        side = next((n for n, s in e["sides"].items() if sid in s.get("streams_in", []) + s.get("streams_out", [])), None)
        if side is None:
            leg = self.p.legs.get(sid, {})
            side = leg.get("side") or next(iter(e["sides"]))
        n = C.Nozzle(id=_id("NZ", f"{tag}_{sid}"), subTagName=f"N-{sid}", nodes=[C.PipingNode(id=_id("ND", f"{tag}_{sid}"))],
                     chamber=self.chambers.get((tag, side)), persistentIdentifiers=_pids(f"{tag}.nozzle.{sid}"))
        self.items[tag].nozzles.append(n)
        self.nozzles[key] = n
        return n

    # -------------------------------------------------------------- piping
    def piping(self):
        for sid in self.scope["streams"]:
            if sid in self.p.streams:
                s = self.p.streams[sid]
                a = s["from"].get("equipment") or s["from"].get("node")
                b = s["to"].get("equipment") or s["to"].get("node")
                service, src, size = s["service"], s["source"], (s.get("line", {}).get("size") or {}).get("text")
                file = self.p.files["stream:" + sid].relative_to(self.p.root)
                key = "stream:" + sid
            else:
                leg = self.p.legs[sid]
                a, b, service, src, size, file, key = leg["from"], leg["to"], leg["service"], leg["source"], None, "curation/nodes.yaml", "leg:" + sid
            items, conns, tail = [], [], []
            src_item, src_node = self._end(a, sid, "out", items)
            tgt_item, tgt_node = self._end(b, sid, "in", tail)
            valves = self.valves.get(sid, [])
            items += valves
            items += tail  # items in flow order: off-page in, valves, off-page out
            chain = [(src_item, src_node)] + [(v, v.nodes[0]) for v in valves]
            outs = [(src_item, src_node)] + [(v, v.nodes[1]) for v in valves]
            pipes = []
            ins_ = [(v, v.nodes[0]) for v in valves] + [(tgt_item, tgt_node)]
            for k, ((si, sn), (ti, tn)) in enumerate(zip(outs, ins_)):
                pid = _id("PP", sid) if not valves else _id("PP", f"{sid}_{k + 1}")
                pipes.append(C.Pipe(id=pid, sourceItem=si, sourceNode=sn, targetItem=ti, targetNode=tn))
            conns += pipes
            seg = C.PipingNetworkSegment(id=_id("SG", sid), segmentNumber=sid, items=items, connections=conns,
                                         sourceItem=src_item, sourceNode=src_node, targetItem=tgt_item, targetNode=tgt_node,
                                         fluidCode=service, nominalDiameterRepresentation=size, persistentIdentifiers=_pids(key + ".segment"))
            sysm = C.PipingNetworkSystem(id=_id("PS", sid), lineNumber=sid, fluidCode=service, nominalDiameterRepresentation=size, segments=[seg],
                                         persistentIdentifiers=_pids(key, file, src))
            self.systems.append(sysm)
            self.segments[sid] = seg
            self.lines[sid] = {"system": sysm, "segment": seg, "pipes": pipes, "valves": valves, "ends": (a, b),
                               "src": (src_item, src_node), "tgt": (tgt_item, tgt_node), "size": size, "service": service}

    def _end(self, ref, sid, direction, items):
        if ref in self.items:
            n = self.nozzle(ref, sid, direction)
            return n, n.nodes[0]
        # a junction drawn on this sheet, or the drawing boundary: a connector that names the other end
        junction = ref in self.scope["junctions"]
        if junction:
            label = str(ref)
        elif ref in self.scope["area_of"]:
            label = f"{ref} (Area {self.scope['area_of'][ref]})"
        elif ref in self.scope["home"]:
            label = f"{ref} (Area {self.scope['home'][ref]})"
        else:
            label = str(ref)
        cls = C.FlowOutPipeOffPageConnector if direction == "in" else C.FlowInPipeOffPageConnector
        opc = cls(id=_id("OPC", f"{sid}_{direction}"), nodes=[C.PipingNode(id=_id("ND", f"OPC_{sid}_{direction}"))],
                  pipeConnectorDescription=_mls(label), pipeConnectorNumber=str(ref), persistentIdentifiers=_pids(f"offpage:{ref}:{sid}"))
        items.append(opc)
        self.connectors[opc.id] = {"kind": "junction" if junction else "offpage", "ref": ref, "label": label, "direction": direction}
        return opc, opc.nodes[0]

    # -------------------------------------------------------------- instrumentation
    def instrumentation(self):
        f = self.p.root / self.scope["instrumentation"]
        ins = yaml.safe_load(f.read_text())
        rel = f.relative_to(self.p.root)
        # control valves first, so piping() can put them in their lines
        for lid, l in (ins.get("loops") or {}).items():
            fe = l.get("final_element") or {}
            if fe.get("type") in ("control_valve", "regulator") and fe.get("at") in self.scope["streams"]:
                name = "pressure regulator" if fe["type"] == "regulator" else "control valve"
                self.valves.setdefault(fe["at"], []).append(
                    C.GlobeValve(id=_id("CV", lid), pipingComponentName=f"{lid} {name}", pipingComponentNumber=lid,
                                 nodes=[C.PipingNode(id=_id("ND", f"CV_{lid}_in")), C.PipingNode(id=_id("ND", f"CV_{lid}_out"))],
                                 persistentIdentifiers=_pids(f"loop:{lid}.valve", rel, l["source"])))
        self._ins, self._rel = ins, rel

    def instrument_functions(self):
        ins, rel = self._ins, self._rel
        by_id = {}
        for group in ("loops", "monitoring"):
            for lid, l in (ins.get(group) or {}).items():
                letters = l["letters"]
                loc = self._sensing_location(l.get("measured_on"))
                sg = C.ProcessSignalGeneratingFunction(id=_id("SGF", lid), processSignalGeneratingFunctionNumber=lid, sensingLocation=loc,
                                                       persistentIdentifiers=_pids(f"loop:{lid}.sensor"))
                acts = []
                fe = l.get("final_element") or {}
                valve = next((v for v in self.valves.get(fe.get("at"), []) if v.pipingComponentNumber == lid), None)
                if valve is not None:
                    acts.append(C.ActuatingFunction(id=_id("AF", lid), actuatingFunctionNumber=lid, actuatingLocation=self.segments[l["final_element"]["at"]],
                                                    persistentIdentifiers=_pids(f"loop:{lid}.actuator")))
                pif = C.ProcessInstrumentationFunction(
                    id=_id("PIF", lid), processInstrumentationFunctionNumber=lid,
                    processInstrumentationFunctionCategory=letters[0], processInstrumentationFunctions=letters[1:],
                    deviceInformation=l["function"], processSignalGeneratingFunctions=[sg], actuatingFunctions=acts,
                    persistentIdentifiers=_pids(f"loop:{lid}", rel, l["source"]))
                self.pifs.append(pif)
                by_id[lid] = pif
                self.pif_info[lid] = {"pif": pif, "loop": l, "group": group, "valve": valve}
        for lid, l in (ins.get("loops") or {}).items():
            if l.get("cascade_to"):
                self.loops.append(C.InstrumentationLoopFunction(id=_id("ILF", lid), instrumentationLoopFunctionNumber=f"{lid}/{l['cascade_to']}",
                                                                processInstrumentationFunctions=[by_id[lid], by_id[l["cascade_to"]]],
                                                                persistentIdentifiers=_pids(f"cascade:{lid}", rel, l["source"])))

    def _sensing_location(self, ref):
        if ref is None:
            return None
        if ref in self.segments:
            return self.segments[ref]
        if ref in self.items:
            n = C.Nozzle(id=_id("NZ", f"{ref}_instr_{len(self.items[ref].nozzles)}"), subTagName="instrument",
                         nodes=[C.PipingNode(id=_id("ND", f"{ref}_instr_{len(self.items[ref].nozzles)}"))], persistentIdentifiers=_pids(f"{ref}.nozzle.instrument{len(self.items[ref].nozzles)}"))
            self.items[ref].nozzles.append(n)
            return n
        return None

    def build(self):
        self.equipment()
        self.instrumentation()
        self.piping()
        self.instrument_functions()
        plant_model = C.PlantModel(id="PlantModel_1", taggedPlantItems=list(self.items.values()), pipingNetworkSystems=self.systems,
                                   processInstrumentationFunctions=self.pifs, instrumentationLoopFunctions=self.loops,
                                   persistentIdentifiers=_pids("plant", "plant.yaml"))
        em = C.EngineeringModel(id="EngineeringModel_1", conceptualModel=plant_model, originatingSystemName="plant-as-code (pac)",
                                originatingSystemVendorName="pcc-ng", originatingSystemVersion="step-2")
        if self.draw:
            from .drawing import Sheet
            em.diagram, catalogue = Sheet(self, plant_model).build()
            em.shapeCatalogues = [catalogue]
        _stable_ids(em)
        return em


def export(p: Plant, scope: str, out_dir: str | pathlib.Path, filename: str):
    from pydexpi.loaders.xml_serializer import DexpiXmlModelMetadata
    model = Builder(p, scope).build()
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = DexpiXmlModelMetadata(name=f"pcc-ng {scope}", uri=f"urn:pcc-ng:{scope}")
    DexpiXmlSerializer(export_metadata=meta).save(model, out_dir, filename)
    return model, out_dir / (filename if filename.endswith(".xml") else filename + ".xml")


def _stable_ids(root):
    """Give every object that got a random id one derived from its owner and place, so that
    exports are byte-stable and a diff matches objects across exports."""
    seen = set()

    def walk(obj, path):
        if not isinstance(obj, C.PyDexpiBaseModel) or id(obj) in seen:
            return
        seen.add(id(obj))
        oid = getattr(obj, "id", None)
        if isinstance(oid, str) and oid.startswith("id_"):
            obj.id = path
        base = obj.id if isinstance(getattr(obj, "id", None), str) else path
        for name, field in type(obj).model_fields.items():
            if name == "id" or (field.json_schema_extra or {}).get("attribute_category") not in ("composition", "data"):
                continue
            v = getattr(obj, name, None)
            items = v if isinstance(v, list) else [v]
            for i, child in enumerate(items):
                if isinstance(child, C.PyDexpiBaseModel):
                    walk(child, f"{base}_{name}{i if isinstance(v, list) else ''}")

    walk(root, "EngineeringModel_1")


def render_svg(xml_path) -> pathlib.Path:
    """Render the drawing of a DEXPI file to SVG next to it (for viewing; the XML is the P&ID)."""
    from pydexpi.exports.svg_export import DrawDiagram
    from pydexpi.loaders.public import load_xml_file
    xml_path = pathlib.Path(xml_path)
    m = load_xml_file(xml_path)
    out = xml_path.with_suffix(".svg")
    DrawDiagram(m.diagram).save_svg(object_name=xml_path.stem, filepath=str(out))
    return out

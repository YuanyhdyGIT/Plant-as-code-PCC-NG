"""Automated checks ("Design-Ops") for PCC-NG. Each check returns Findings.

Integrity checks keep the model well formed and traceable (same rules as plant-as-code-saf).
Rule checks turn a requirement (requirements/*.yaml) into code and name it, so each finding
traces back to the design intent and to the source of every value involved.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import math

import jsonschema
import yaml
from referencing import Registry, Resource

from .model import Plant, walk_quantities, walk_sources

SEVERITIES = ("error", "warning", "waived", "info")
CHECKS = []


@dataclasses.dataclass
class Finding:
    check: str
    severity: str
    obj: str
    message: str
    requirement: str | None = None
    sources: tuple = ()

    def as_dict(self):
        return dataclasses.asdict(self)


def check(fn):
    CHECKS.append(fn)
    return fn


def _v(q):
    return None if q is None else q.get("value")


def _req(p, rid):
    return p.requirements[rid]


def _objs(p):
    return [*p.equipment.items(), *(("stream:" + k, v) for k, v in p.streams.items())]


# ---------------------------------------------------------------- integrity
@check
def check_schema(p: Plant):
    sdir = p.root / "schemas"
    schemas = {f.name: json.loads(f.read_text()) for f in sdir.glob("*.json")}
    reg = Registry().with_resources((k, Resource.from_contents(v)) for k, v in schemas.items())
    val = jsonschema.Draft202012Validator(schemas["quantity.schema.json"], registry=reg)
    for key, obj in _objs(p):
        for path, q in walk_quantities(obj):
            if "value" in q:
                for err in val.iter_errors(q):
                    yield Finding("check_schema", "error", key, f"{path}: {err.message[:160]}")


@check
def check_source_refs(p: Plant):
    """Every source reference names a registered document."""
    for key, obj in [*_objs(p), *p.requirements.items(), ("basis", p.basis)]:
        for path, ref in walk_sources(obj):
            doc = ref.split("#", 1)[0]
            if doc not in p.documents:
                yield Finding("check_source_refs", "error", key, f"{path}: unknown document '{doc}'", "REQ-TRACE-001")
            elif doc == "PAC-ASSUMPTION":
                aid = ref.split("#", 1)[1] if "#" in ref else ""
                if aid not in p.assumptions:
                    yield Finding("check_source_refs", "error", key, f"{path}: assumption '{aid}' is not in basis/assumptions.yaml", "REQ-TRACE-001")


@check
def check_quantities_traced(p: Plant):
    """Every number lives in a traced quantity; count the values that rest on assumptions."""
    n = derived = 0
    for key, obj in _objs(p):
        for path, q in walk_quantities(obj):
            n += 1
            if q.get("status") == "derived":
                derived += 1
            if "value" in q and q["value"] is None:
                yield Finding("check_quantities_traced", "warning", key, f"{path} has no value", "REQ-TRACE-001", (q["source"],))
    basis_refs = [r for _, r in walk_sources(p.basis)]
    assumed = sum(1 for r in basis_refs if r.startswith("PAC-ASSUMPTION"))
    yield Finding("check_quantities_traced", "info", "plant",
                  f"{n} traced values in equipment and streams ({derived} closing values); design basis: {len(basis_refs) - assumed} values from owner/published sources, "
                  f"{assumed} from assumptions; {len(p.assumptions)} assumptions in basis/assumptions.yaml", "REQ-TRACE-001")


@check
def check_stream_endpoints(p: Plant):
    for sid, s in p.streams.items():
        for end in ("from", "to"):
            tag, node = s[end].get("equipment"), s[end].get("node")
            if tag and tag not in p.equipment:
                yield Finding("check_stream_endpoints", "error", f"stream:{sid}", f"{end} '{tag}' is not an equipment item", "REQ-TRACE-001")
            if node and node not in p.nodes:
                yield Finding("check_stream_endpoints", "error", f"stream:{sid}", f"{end} '{node}' is not a curated node", "REQ-TRACE-001")
    for tag, e in p.equipment.items():
        side = e["sides"]["process"]
        for d, end in (("streams_in", "to"), ("streams_out", "from")):
            for sid in side.get(d, []):
                if sid not in p.streams:
                    yield Finding("check_stream_endpoints", "error", tag, f"{d}: stream {sid} not in model", "REQ-TRACE-001")
                elif p.streams[sid][end].get("equipment") != tag:
                    yield Finding("check_stream_endpoints", "error", tag, f"{d} lists {sid}, but the stream's {end} is {p.streams[sid][end]}", "REQ-TRACE-001")


def _late_check_requirement_links(p: Plant):
    names = {fn.__name__ for fn in CHECKS}
    for rid, r in p.requirements.items():
        for c in r.get("verified_by", []):
            if c not in names:
                yield Finding("check_requirement_links", "error", rid, f"verified_by names unknown check '{c}'", "REQ-TRACE-001")
        if not r.get("verified_by"):
            yield Finding("check_requirement_links", "warning", rid, "no automated check verifies this requirement", "REQ-TRACE-001")
    for tag, e in p.equipment.items():
        for rid in e.get("satisfies", []):
            if rid not in p.requirements:
                yield Finding("check_requirement_links", "error", tag, f"satisfies unknown requirement '{rid}'", "REQ-TRACE-001")


_late_check_requirement_links.__name__ = "check_requirement_links"
CHECKS.append(_late_check_requirement_links)


@check
def check_model_in_sync(p: Plant):
    """Model inputs and generated outputs hash to what the last build registered (no stale or hand-edited plant)."""
    d = p.documents["PCC-SIM-001"]
    h = hashlib.sha256()
    for f in d["files"]:
        h.update((p.root / f).read_bytes())
    if h.hexdigest() != d.get("sha256"):
        yield Finding("check_model_in_sync", "error", "PCC-SIM-001", "basis, assumptions, isotherm fit or model code changed since the last build: run python tools/build_plant.py",
                      "REQ-TRACE-002")
        return
    o = hashlib.sha256()
    for f in [p.root / "plant.yaml", *sorted((p.root / "areas").rglob("*.yaml"))]:
        o.update(f.read_bytes())
    if o.hexdigest() != d.get("outputs_sha256"):
        yield Finding("check_model_in_sync", "error", "PCC-SIM-001", "generated plant files (plant.yaml, areas/) differ from what the last build wrote: "
                      "they were edited by hand or are stale; run python tools/build_plant.py", "REQ-TRACE-002")
        return
    yield Finding("check_model_in_sync", "info", "PCC-SIM-001", f"model inputs and generated plant match the last build (inputs {d['sha256'][:12]}, outputs {d['outputs_sha256'][:12]})", "REQ-TRACE-002")


# ---------------------------------------------------------------- balances
def _flow(p, sid, what="mass_flow"):
    return _v(p.streams[sid]["conditions"][what])


def _comp_kmol(p, sid):
    s = p.streams[sid]
    n = _flow(p, sid, "molar_flow")
    return {c: n * x / 100 for c, x in s["composition"]["components"].items()}


def _units(p):
    """(name, ins, outs, boundary) for every equipment item and node."""
    for tag, e in p.equipment.items():
        side = e["sides"]["process"]
        yield tag, side.get("streams_in", []), side.get("streams_out", []), False
    for nid, n in p.nodes.items():
        if n.get("boundary"):
            continue
        yield nid, n.get("in", []), n.get("out", []), False


@check
def check_mass_balance(p: Plant):
    r = _req(p, "REQ-BAL-001"); tol, err = r["parameters"]["tolerance"], r["parameters"]["error_above"]
    for name, ins, outs, _ in _units(p):
        if not ins or not outs:
            continue
        fin = sum(_flow(p, s) for s in ins); fout = sum(_flow(p, s) for s in outs)
        rel = abs(fout - fin) / max(fin, fout, 1e-9)
        if rel > tol:
            yield Finding("check_mass_balance", "error" if rel > err else "warning", name, f"in {fin:.3f} kg/h, out {fout:.3f} kg/h ({rel:.3%})", r["id"])
    fin = sum(_flow(p, sid) for sid, s in p.streams.items() if p.nodes.get(s["from"].get("node"), {}).get("boundary"))
    fout = sum(_flow(p, sid) for sid, s in p.streams.items() if p.nodes.get(s["to"].get("node"), {}).get("boundary"))
    rel = abs(fout - fin) / fin
    yield Finding("check_mass_balance", "info" if rel <= tol else "error", "plant", f"battery limits: in {fin:.1f} kg/h, out {fout:.1f} kg/h ({rel:.4%})", r["id"])


@check
def check_component_balance(p: Plant):
    r = _req(p, "REQ-BAL-002"); tol = r["parameters"]["tolerance"]
    for name, ins, outs, _ in _units(p):
        if not ins or not outs:
            continue
        cin, cout = {}, {}
        for side, acc in ((ins, cin), (outs, cout)):
            for s in side:
                for c, f in _comp_kmol(p, s).items():
                    acc[c] = acc.get(c, 0) + f
        total = max(sum(cin.values()), 1e-12)
        for c in set(cin) | set(cout):
            d = cout.get(c, 0) - cin.get(c, 0)
            if abs(d) > tol * total and abs(d) > 1e-5:
                yield Finding("check_component_balance", "error", name, f"{c}: in {cin.get(c, 0):.5f}, out {cout.get(c, 0):.5f} kmol/h", r["id"])


@check
def check_energy_balance(p: Plant):
    r = _req(p, "REQ-BAL-003"); P = r["parameters"]
    H = {sid: _v(s["properties"]["enthalpy_flow"]) for sid, s in p.streams.items()}
    for tag, e in p.equipment.items():
        side = e["sides"]["process"]
        ins, outs = side.get("streams_in", []), side.get("streams_out", [])
        if not ins or not outs:
            continue
        en = e.get("energy", {})
        terms = {k: sum(p.q(e, path) or 0 for path in en.get(k, [])) for k in ("heat_in", "power_in", "heat_out")}
        dh = sum(H[s] for s in outs) - sum(H[s] for s in ins)
        stated = terms["heat_in"] + terms["power_in"] - terms["heat_out"]
        gross = max(abs(terms["heat_in"]) + abs(terms["power_in"]), abs(terms["heat_out"]), abs(dh), 1e-9)
        diff = dh - stated
        ok = abs(diff) <= max(P["tolerance"] * gross, P["abs_kw"])
        msg = f"stream enthalpy out - in {dh:+.1f} kW vs stated heat/power {stated:+.1f} kW (difference {diff:+.1f} kW)"
        yield Finding("check_energy_balance", "info" if ok else "warning", tag, msg, r["id"])
    for nid, n in p.nodes.items():
        if n.get("boundary"):
            continue
        dh = sum(H[s] for s in n["out"]) - sum(H[s] for s in n["in"])
        if abs(dh) > P["abs_kw"]:
            yield Finding("check_energy_balance", "warning", nid, f"adiabatic node: enthalpy out - in {dh:+.1f} kW", r["id"])


# ---------------------------------------------------------------- design rules
def _y(p, sid):
    return p.streams[sid]["composition"]["components"]


@check
def check_product_rate(p: Plant):
    r = _req(p, "REQ-CAP-001"); P = r["parameters"]
    s = P["product_stream"]
    t_d = _comp_kmol(p, s)["CO2"] * 44.0095 * 24 / 1000
    ok = t_d >= P["t_per_day"] * (1 - P["tolerance"])
    yield Finding("check_product_rate", "info" if ok else "error", f"stream:{s}", f"CO2 delivered {t_d:.2f} t/d (target {P['t_per_day']} t/d)", r["id"],
                  (p.streams[s]["conditions"]["molar_flow"]["source"], r["source"]))


@check
def check_capture_rate(p: Plant):
    r = _req(p, "REQ-CAP-002"); P = r["parameters"]
    fin = _comp_kmol(p, P["feed_stream"])["CO2"]; prod = _comp_kmol(p, P["product_stream"])["CO2"]
    rate = 100 * prod / fin
    lost = {sid: _comp_kmol(p, sid).get("CO2", 0) for sid, s in p.streams.items() if s["to"].get("node") in ("N-STACK", "N-DRAIN")}
    detail = ", ".join(f"{sid} {100 * v / fin:.2f} %" for sid, v in sorted(lost.items()) if v > 1e-6)
    yield Finding("check_capture_rate", "info" if rate >= P["min_percent"] else "error", "plant",
                  f"capture rate {rate:.1f} % (minimum {P['min_percent']} %); CO2 lost via {detail}", r["id"],
                  (p.streams[P["feed_stream"]]["source"], p.streams[P["product_stream"]]["source"], r["source"]))
    slip = p.A("A-SLIP")
    yield Finding("check_capture_rate", "info", "3-V-10", f"result rests on A-SLIP = {slip:.0%} raffinate slip and A-UTIL = {p.A('A-UTIL'):.0%} bed utilisation", r["id"])


@check
def check_product_conditions(p: Plant):
    r = _req(p, "REQ-PROD-001"); P = r["parameters"]
    s = p.streams[P["product_stream"]]
    pa = _v(s["conditions"]["pressure"]) + 1.01325
    T = _v(s["conditions"]["temperature"])
    import CoolProp.CoolProp as CP
    phase = CP.PhaseSI("T", T + 273.15, "P", pa * 1e5, "CO2")
    rho = CP.PropsSI("D", "T", T + 273.15, "P", pa * 1e5, "CO2")
    ok_p = abs(pa - P["pressure_bara"]) <= 0.5
    ok_t = T <= P["max_temperature_C"]
    ok_ph = phase in ("liquid", "supercritical_liquid")
    sev = "info" if ok_p and ok_t and ok_ph else "error"
    yield Finding("check_product_conditions", sev, f"stream:{P['product_stream']}",
                  f"{pa:.1f} bar(a), {T:.1f} degC, CO2 phase '{phase}', density {rho:.0f} kg/m3", r["id"], (s["source"], r["source"]))


@check
def check_product_spec(p: Plant):
    r = _req(p, "REQ-PROD-002")
    spec = p.basis["product"]["specification"]
    sid = r["parameters"]["product_stream"]
    y = _y(p, sid)
    limits = [("CO2", "min", _v(spec["CO2_min"]), 1.0), ("H2O", "max", _v(spec["H2O_max"]), 1e-4), ("N2", "max", _v(spec["N2_max"]), 1.0),
              ("O2", "max", _v(spec["O2_max"]), 1e-4), ("Ar", "max", _v(spec["Ar_max"]), 1.0)]
    for c, kind, lim, scale in limits:      # scale: limit unit -> mol% (ppmv * 1e-4)
        val = y.get(c, 0.0) / scale
        ok = val >= lim if kind == "min" else val <= lim
        unit = "vol%" if scale == 1.0 else "ppmv"
        yield Finding("check_product_spec", "info" if ok else "error", f"stream:{sid}", f"{c} {val:.4g} {unit} ({kind} {lim:g})", r["id"],
                      (p.streams[sid]["composition"]["source"], spec[f"{c}_{kind}"]["source"]))
    vt = _v(p.plant["totals"]["vtsa_product_purity"])
    yield Finding("check_product_spec", "info", "3-V-10", f"VTSA product is {vt:.1f} mol% CO2 before the CPU; O2 is removed in the stripper 4-C-31", r["id"])


@check
def check_waste_heat(p: Plant):
    r = _req(p, "REQ-HEAT-001")
    t = p.plant["totals"]
    need, avail = _v(t["waste_heat_required"]), _v(t["waste_heat_available"])
    hp, lp = _v(t["hp_steam_demand"]), _v(t["lp_steam_demand"])
    lim_hp, lim_ev = _v(t["hp_evaporator_limit"]), _v(t["evaporators_limit"])
    src = (t["waste_heat_required"]["source"], t["waste_heat_available"]["source"], r["source"])
    if need > avail:
        yield Finding("check_waste_heat", "error", "1-HX-10",
                      f"regeneration needs {need / 1000:.2f} MW of steam raising (HP {hp / 1000:.2f} MW for 3A, LP {lp / 1000:.2f} MW for 13X, plus economizer) "
                      f"but the flue gas can give only {avail / 1000:.2f} MW down to {p.A('A-HRSG-STACK'):.0f} degC: short by {(need - avail) / 1000:.2f} MW ({need / avail - 1:.0%})",
                      r["id"], src)
    else:
        yield Finding("check_waste_heat", "info", "1-HX-10", f"waste heat {avail / 1000:.2f} MW covers regeneration {need / 1000:.2f} MW", r["id"], src)
    if hp > lim_hp:
        yield Finding("check_waste_heat", "error", "1-HX-10", f"HP evaporator: {hp / 1000:.2f} MW needed, flue gas holds {lim_hp / 1000:.2f} MW above HP saturation + pinch", r["id"], src)
    if hp + lp > lim_ev:
        yield Finding("check_waste_heat", "error", "1-HX-10", f"HP + LP evaporators: {(hp + lp) / 1000:.2f} MW needed, flue gas holds {lim_ev / 1000:.2f} MW above LP saturation + pinch", r["id"], src)
    yield Finding("check_waste_heat", "info", "plant", f"specific regeneration heat {_v(t['specific_regeneration_heat']):.2f} GJ/t CO2 "
                  f"(3A dryer {hp / 1000:.2f} MW, 13X {lp / 1000:.2f} MW)", r["id"])


@check
def check_cycle_schedule(p: Plant):
    r = _req(p, "REQ-CYC-001")
    steps = p.A("A-STEPS"); cyc = sum(steps)
    beds = _v(p.equipment["3-V-10"]["process"]["beds"])
    owner = _v(p.basis["technology"]["cycle_time"])
    ok = cyc == owner == r["parameters"]["cycle_min"] and abs(beds * steps[0] - cyc) < 1e-9
    yield Finding("check_cycle_schedule", "info" if ok else "error", "3-V-10",
                  f"steps {steps} min = {cyc} min (owner {owner:g} min); {beds:g} beds x {steps[0]} min adsorption = {beds * steps[0]:g} min, so one bed per train is always on feed",
                  r["id"], (p.basis["technology"]["cycle_time"]["source"], "PAC-ASSUMPTION#A-STEPS"))


@check
def check_water_removal(p: Plant):
    r = _req(p, "REQ-DRY-001"); P = r["parameters"]
    for sid, lim in ((P["dryer_out_stream"], P["max_ppmv_13x"]), (P["coldbox_stream"], P["max_ppmv_coldbox"])):
        ppm = _y(p, sid).get("H2O", 0) * 1e4
        yield Finding("check_water_removal", "info" if ppm <= lim * 1.0001 else "error", f"stream:{sid}", f"H2O {ppm:.2f} ppmv (limit {lim:g})", r["id"],
                      (p.streams[sid]["composition"]["source"],))
    d = p.equipment["2-V-10"]["process"]
    yield Finding("check_water_removal", "info", "2-V-10",
                  f"3A removes {_v(d['water_removed_kg_h']):.0f} kg/h water with {_v(d['sorbent_per_bed_kg']) / 1000:.0f} t 3A per bed; regeneration {_v(d['regen_need_kw']) / 1000:.2f} MW", r["id"])


COOLED = {"1-C-20": "104", "2-HX-12": "202", "2-HX-13": "207", "3-HX-22": "308", "4-K-10": "401"}


@check
def check_cooling_approach(p: Plant):
    r = _req(p, "REQ-SITE-001"); P = r["parameters"]
    gw = _v(p.basis["site"]["cooling_water_supply_temperature"])
    for tag, sid in COOLED.items():
        T = _v(p.streams[sid]["conditions"]["temperature"])
        ok = T - gw >= P["min_approach_K"] - 1e-6
        yield Finding("check_cooling_approach", "info" if ok else "error", tag, f"outlet {T:.1f} degC, ground water {gw:g} degC, approach {T - gw:.1f} K", r["id"],
                      (p.streams[sid]["conditions"]["temperature"]["source"],))
    t = p.plant["totals"]
    yield Finding("check_cooling_approach", "info", "plant", f"ground water {_v(t['ground_water_duty']) / 1000:.1f} MW, {_v(t['ground_water_flow']):.0f} m3/h at {p.A('A-GW-RISE'):g} K rise", r["id"])


@check
def check_bed_hydraulics(p: Plant):
    r = _req(p, "REQ-ADS-001")
    d = p.equipment["3-V-10"]["process"]
    for key, lim, name in (("velocity_m_s", "A-BED-VMAX", "superficial velocity"), ("dp_kpa", "A-BED-DPMAX", "Ergun pressure drop"),
                           ("diameter_m", "A-BED-DMAX", "bed diameter")):
        v = _v(d[key]); L = p.A(lim)
        yield Finding("check_bed_hydraulics", "info" if v <= L + 1e-9 else "error", "3-V-10", f"{name} {v:.3g} {d[key]['unit']} (limit {L:g}, {lim})", r["id"], (d[key]["source"],))
    yield Finding("check_bed_hydraulics", "info", "3-V-10", f"{_v(d['trains']):g} trains x {_v(d['beds']):g} beds, D {_v(d['diameter_m']):g} m, bed depth {_v(d['bed_depth_m']):.2f} m, "
                  f"{_v(d['sorbent_per_bed_kg']) / 1000:.1f} t 13X per bed", r["id"])


@check
def check_isotherm_range(p: Plant):
    r = _req(p, "REQ-ISO-001")
    fit = yaml.safe_load((p.root / r["parameters"]["fit_file"]).read_text())
    lo, hi = fit["valid_range"]["T_K"]
    for comp, c in fit["components"].items():
        f = c["fit"]
        yield Finding("check_isotherm_range", "info", comp, f"{c['model']} fit to {f['points']} points: rms {f['rms_relative_error']:.1%}, worst {f['max_relative_error']:.1%}", r["id"], (c["source"],))
    for key in ("A-ADS-T", "A-DES-T"):
        T = p.A(key) + 273.15
        if not lo <= T <= hi:
            yield Finding("check_isotherm_range", "warning", "3-V-10", f"{key} = {T - 273.15:g} degC is outside the fitted data range {lo - 273.15:.0f}-{hi - 273.15:.0f} degC: equilibrium extrapolated",
                          r["id"], (f"PAC-ASSUMPTION#{key}", "JASCHIK-2020#table=1-3"))


# ---------------------------------------------------------------- P&ID (DEXPI) in sync with the code
@check
def check_dexpi_in_sync(p: Plant):
    """Every committed DEXPI P&ID equals what the YAML model generates now (no hand edits, no stale export)."""
    files = sorted((p.root / "dexpi").glob("*.xml"))
    if not files:
        return
    try:
        from .dexpi import trace as dtrace
        from .dexpi.export import area_scopes
    except ImportError:
        yield Finding("check_dexpi_in_sync", "info", "dexpi", "pydexpi not installed: P&ID sync not checked", "REQ-PID-001")
        return
    scopes = area_scopes(p)
    for f in files:
        if f.stem not in scopes:
            yield Finding("check_dexpi_in_sync", "warning", f.name, "no export scope defines this P&ID", "REQ-PID-001")
            continue
        graphics = []
        for d in dtrace.drift(p, f.stem, f):
            if d.get("domain") == "graphics":
                graphics.append(d)
            elif d.get("domain") != "metadata":
                yield Finding("check_dexpi_in_sync", "error", d.get("key") or d["id"], f"{f.name}: {d['text']}", "REQ-PID-001")
        if graphics:
            yield Finding("check_dexpi_in_sync", "warning", f.name, f"{len(graphics)} drawing change(s) not in the generated layout "
                          f"(first: {graphics[0]['text']}); keep them with `python -m pac dexpi pull-layout` or regenerate", "REQ-PID-001")
    for name in sorted(set(scopes) - {f.stem for f in files}):
        yield Finding("check_dexpi_in_sync", "warning", name, f"no P&ID for {name}: run `python -m pac dexpi export`", "REQ-PID-001")


@check
def check_heater_tags(p: Plant):
    """Electric heaters are tagged HT and sized by electric power (kW); other heat exchangers stay HX and are sized by thermal duty (kWth)."""
    from .units import HEATER_LETTERS, HEATER_TYPE
    for tag, e in sorted(p.equipment.items()):
        letters = tag.split("-")[1] if tag.count("-") >= 2 else ""
        pr = e.get("process") or {}
        if e["type"] == HEATER_TYPE:
            if letters != HEATER_LETTERS:
                yield Finding("check_heater_tags", "error", tag, f"electric heater must carry the tag letters {HEATER_LETTERS}", "REQ-EQP-001")
            if "power_kw" not in pr:
                yield Finding("check_heater_tags", "error", tag, "electric heater must be sized by electric power (process.power_kw, kW)", "REQ-EQP-001")
        elif e["type"] == "heat_exchanger":
            if letters == HEATER_LETTERS:
                yield Finding("check_heater_tags", "error", tag, f"tag letters {HEATER_LETTERS} are kept for electric heaters", "REQ-EQP-001")
            if "duty_kw" not in pr:
                yield Finding("check_heater_tags", "error", tag, "heat exchanger must be sized by thermal duty (process.duty_kw, shown as kWth)", "REQ-EQP-001")
    if not any(e["type"] == HEATER_TYPE for e in p.equipment.values()):
        yield Finding("check_heater_tags", "info", "plant", "no electric heaters: all heating is by steam, so no HT tags", "REQ-EQP-001")


@check
def check_design_calcs(p: Plant):
    """Every heat exchanger, adsorber and column has a design calculation with sourced inputs, and its results stay in limits."""
    if not (p.root / "calcs" / "basis.yaml").exists():
        return
    try:
        from . import calcs
        recs = calcs.run_all(p)
    except ImportError as ex:
        yield Finding("check_design_calcs", "info", "calcs", f"design calculations not checked ({ex})", "REQ-CALC-001")
        return
    done = {c.tag for c in recs}
    for tag, e in sorted(p.equipment.items()):
        if e["type"] in ("heat_exchanger", "adsorber", "column", "reactor") and tag not in done:
            yield Finding("check_design_calcs", "error", tag, f"no design calculation for this {e['type']}", "REQ-CALC-001")
    for c in recs:
        for name, v, unit, src in c.inputs:
            doc = (src or "").split("#")[0]
            if doc not in p.documents:
                yield Finding("check_design_calcs", "error", c.tag, f"input '{name}' has no registered source ({src})", "REQ-CALC-001")
        for sev, msg in c.findings:
            yield Finding("check_design_calcs", sev, c.tag, msg, "REQ-CALC-002")
        if not any(f[0] in ("error", "warning") for f in c.findings):
            yield Finding("check_design_calcs", "info", c.tag, "design calculation within limits: " +
                          "; ".join(f"{k} {v:,.3g} {u}" for k, (v, u) in c.results.items()), "REQ-CALC-002")


# ---------------------------------------------------------------- run
def run_all(p: Plant) -> list[Finding]:
    out = []
    for fn in CHECKS:
        out.extend(fn(p))
    wf = p.root / "curation" / "waivers.yaml"
    waivers = (yaml.safe_load(wf.read_text()) or {}).get("waivers") or [] if wf.exists() else []
    for f in out:
        for w in waivers:
            if w["check"] == f.check and w["obj"] == f.obj and f.severity in ("error", "warning"):
                f.message += f"  [WAIVED by {w['approved_by']} {w['date']}: {w['reason']}]"
                f.severity = "waived"
    kf = p.root / "curation" / "known_issues.yaml"
    known = (yaml.safe_load(kf.read_text()) or {}).get("known_issues") or [] if kf.exists() else []
    for f in out:
        for k in known:
            if k["check"] == f.check and k["obj"] == f.obj and f.severity == "error" and k.get("status") == "open":
                f.message += f"  [known issue {k['id']}, kept open by {k['decided_by'].split()[0]} {k['date']}]"
    return out

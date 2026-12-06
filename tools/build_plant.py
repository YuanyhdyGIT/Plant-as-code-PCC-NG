"""Run the PCC-NG process model (pcc/sim.py, document PCC-SIM-001) and write the plant as YAML.

  areas/<n>-<name>/area.yaml, equipment/<tag>.yaml, streams/<id>.yaml   (GENERATED, do not edit)
  plant.yaml (totals), sources/documents.yaml (model hash refreshed)

Every number written carries {value, unit, source}. Run: python tools/build_plant.py
"""
from __future__ import annotations

import hashlib
import pathlib
import shutil
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from pcc import sim, thermo as th  # noqa: E402

K0 = 273.15
SIM = "PCC-SIM-001"
AREAS = {
    1: ("1-flue-gas", "Flue gas heat recovery and cooling",
        "Flue gas from the NGCC HRSG gives up heat in a waste heat steam generator (HP and LP steam for regeneration), is boosted by a fan and cooled and saturated in a direct contact cooler on ground water."),
    2: ("2-drying", "Flue gas drying on zeolite 3A",
        "Two 3A beds in temperature swing remove water ahead of the 13X; regeneration uses a closed N2-rich gas loop heated with HP steam."),
    3: ("3-vtsa", "CO2 capture, VTSA on zeolite 13X",
        "Three internally heated and cooled 13X beds per train run a 60-minute vacuum-temperature swing cycle: adsorption, blowdown to vent, heating with LP steam under vacuum (CO2 product), cooling, repressurisation."),
    4: ("4-cpu", "CO2 compression, purification and pumping",
        "CO2 product is compressed to 30 bar, polished dry, partly condensed at -30 degC; a stripper removes O2, N2 and Ar to pipeline spec; the liquid is pumped to 150 bar. Vent gas is recycled to the 13X feed."),
}
UNIT = [("_kg_h", "kg/h"), ("_kmol_h", "kmol/h"), ("_m3_h", "m3/h"), ("_kw", "kW"), ("_m_s", "m/s"), ("_kpa", "kPa"),
        ("_barg", "barg"), ("_bar", "bar(a)"), ("_C", "degC"), ("_mol_kg", "mol/kg"), ("_kj_kg", "kJ/kg"), ("_kg", "kg"),
        ("_ppmv", "ppmv"), ("_m", "m"), ("_h", "h")]
COUNT = {"beds", "trains", "stages", "area"}
RATIO = {"product_purity": "mol/mol", "ratio_per_stage": "-"}


def _unit(k):
    if k in RATIO:
        return RATIO[k]
    for suf, u in UNIT:
        if k.endswith(suf):
            return u
    return None


def q(v, unit, src, **kw):
    d = {"value": None if v is None else round(float(v), 6), "unit": unit, "source": src}
    d.update(kw)
    return d


def stream_yaml(s: sim.S, area: int):
    src = f"{SIM}#stream={s.id}"
    tot = s.total
    mf = s.mass * 3600
    vapor = {"vapor": 1.0, "liquid": 0.0}.get(s.phase)
    d = {
        "id": s.id, "service": s.service, "area": area,
        "from": s.frm, "to": s.to, "source": src, "case": "normal",
        "conditions": {
            "temperature": q(s.T - K0, "degC", src + ";row=Temperature"),
            "pressure": q(s.P / 1e5 - 1.01325, "barg", src + ";row=Pressure"),
            "mass_flow": q(mf, "kg/h", src + ";row=Mass Flow"),
            "molar_flow": q(tot * 3.6, "kmol/h", src + ";row=Molar Flow"),
        },
        "composition": {"basis": "mole_percent", "source": src + ";section=Mole %",
                        "components": {c: round(float(100 * s.n.get(c, 0) / tot), 6) if tot else 0.0 for c in th.COMPS if c in s.n}},
        "properties": {"enthalpy_flow": q(s.H / 1e3, "kW", src + ";row=Enthalpy Flow",
                                          note="CoolProp reference states; ideal gas below 2 bar, HEOS real mixture in the CPU")},
    }
    if vapor is not None:
        d["conditions"]["vapor_mole_fraction"] = q(vapor, "-", src + ";row=Vapour Fraction")
    if s.phase == "vapor" and tot:
        d["conditions"]["volumetric_flow"] = q(tot * th.R * s.T / s.P * 3600, "m3/h", src + ";row=Actual Volume Flow",
                                              note="ideal gas")
    if s.P / 1e5 < 1.01325:
        d["conditions"]["pressure"]["note"] = f"vacuum, {s.P / 1e3:.1f} kPa(a)"
    return d


ENERGY = {  # how each item exchanges energy with its process streams: (heat in, power in, heat out) keys of the sim result
    "1-HX-10": (None, None, "duty_kw"), "1-B-10": (None, "power_kw", None), "1-C-20": (None, None, "duty_kw"),
    "2-V-10": (None, None, "heat_loss_kw"), "2-HX-11": ("duty_kw", None, None), "2-HX-12": (None, None, "duty_kw"),
    "2-HX-13": (None, None, "duty_kw"), "2-B-14": (None, "power_kw", None),
    "3-V-10": ("steam_kw", None, ("cooling_kw", "heat_loss_kw")), "3-K-20": (None, "power_kw", "seal_heat_kw"),
    "3-K-21": (None, "power_kw", "seal_heat_kw"), "3-HX-22": (None, None, "duty_kw"),
    "4-K-10": (None, "power_kw", "intercooler_kw"), "4-V-15": (None, None, "adsorption_heat_kw"),
    "4-HX-20": (None, None, "refrigeration_kw"), "4-D-30": (None, None, None), "4-C-31": ("reboiler_kw", None, None),
    "4-P-40": (None, "power_kw", None),
}
CLOSING = {"seal_heat_kw", "intercooler_kw", "adsorption_heat_kw", "reboiler_kw", "heat_loss_kw"}
SATISFIES = {
    "1-HX-10": ["REQ-HEAT-001"], "1-C-20": ["REQ-SITE-001"], "2-V-10": ["REQ-DRY-001"], "4-V-15": ["REQ-DRY-001"],
    "3-V-10": ["REQ-CAP-002", "REQ-CYC-001", "REQ-ADS-001"], "4-C-31": ["REQ-PROD-002"], "4-P-40": ["REQ-PROD-001"],
    "3-K-20": ["REQ-CAP-001"],
}
TYPE_OPEN = {
    "3-V-10": ["Equilibrium step model with utilisation factor A-UTIL; confirm with a dynamic column model or pilot data.",
               "Desorption at 130 degC extrapolates the 293-333 K isotherm fit (REQ-ISO-001)."],
    "2-V-10": ["Closed-loop regeneration gas leaves the condenser saturated at 30 degC; a final dry purge is needed to reach 10 ppmv."],
    "4-C-31": ["Stripper modelled by product spec and overhead CO2 fraction (A-STRIP-YCO2), not by stages."],
}


FROM_ASSUMPTION = {"T_ads_C": "A-ADS-T", "T_des_C": "A-DES-T", "P_ads_bar": "A-ADS-P", "P_bd_bar": "A-BD-P", "P_des_bar": "A-DES-P",
                   "steps_min": "A-STEPS", "cycle_h": "A-DRY-CYCLE", "regen_T_C": "A-DRY-TREG", "outlet_h2o_ppmv": "A-DRY-OUT",
                   "hp_steam_barg": "A-HRSG-HP", "lp_steam_barg": "A-HRSG-LP", "stages": "A-COMP-STAGES", "discharge_bar": None}


def _src(tag, k, src):
    a = FROM_ASSUMPTION.get(k)
    if tag == "1-B-10" and k == "dp_kpa":
        a = "A-FAN-DP"
    return f"PAC-ASSUMPTION#{a}" if a else f"{src};item={k}"


def equipment_yaml(tag, e, streams):
    src = f"{SIM}#equipment={tag}"
    proc, design = {}, {}
    for k, v in e.items():
        if k in ("service", "type", "area", "ins", "outs", "utility", "sorbent"):
            continue
        if isinstance(v, (list, tuple)):
            design[k] = {"text": ", ".join(str(x) for x in v), "source": _src(tag, k, src)}
            continue
        u = _unit(k) or ("count" if k in COUNT else "-")
        if isinstance(v, str):
            design[k] = {"text": v, "source": f"{src};item={k}"}
            continue
        extra = {"status": "derived", "note": "closing value of the unit energy balance"} if k in CLOSING else {}
        proc[k] = q(v, u, _src(tag, k, src), **extra)
    d = {"tag": tag, "service": e["service"], "type": e["type"], "area": e["area"], "source": src,
         "sides": {"process": {"streams_in": list(e.get("ins", [])), "streams_out": list(e.get("outs", []))}}}
    if e.get("utility"):
        d["sides"]["utility"] = {"medium": {"text": e["utility"], "source": f"{src};item=utility"}}
    if e.get("sorbent"):
        d["sorbent"] = {"text": e["sorbent"], "source": "OWNER-DB-20261206#item=technology"}
    d["process"] = proc
    if design:
        d["design"] = design
    hi, pw, ho = ENERGY.get(tag, (None, None, None))
    en = {}
    for name, key in (("heat_in", hi), ("power_in", pw), ("heat_out", ho)):
        keys = key if isinstance(key, tuple) else (key,)
        if key:
            en[name] = [f"process.{k}" for k in keys]
    if en:
        d["energy"] = en
    if tag in SATISFIES:
        d["satisfies"] = SATISFIES[tag]
    if tag in TYPE_OPEN:
        d["open_items"] = TYPE_OPEN[tag]
    return d


def file_hash(paths):
    h = hashlib.sha256()
    for p in paths:
        h.update(p.read_bytes())
    return h.hexdigest()


MODEL_FILES = ["pcc/sim.py", "pcc/thermo.py", "pcc/isotherms.py", "basis/design_basis.yaml", "basis/assumptions.yaml", "thermo/isotherms_13x.yaml"]


def output_files(root):
    """The generated plant: plant.yaml and every area file, in a stable order."""
    return [root / "plant.yaml", *sorted((root / "areas").rglob("*.yaml"))]


def main():
    m = sim.run()
    for d in (ROOT / "areas").glob("*"):
        shutil.rmtree(d)
    area_of = {}
    for tag, e in m.eq.items():
        if tag.startswith("N-"):
            continue
        a = e["area"]
        d = ROOT / "areas" / AREAS[a][0] / "equipment"
        d.mkdir(parents=True, exist_ok=True)
        y = equipment_yaml(tag, e, m.streams)
        (d / f"{tag}.yaml").write_text("# GENERATED by tools/build_plant.py from PCC-SIM-001. Do not edit: change basis/ or pcc/ and rebuild.\n"
                                       + yaml.safe_dump(y, sort_keys=False, allow_unicode=True))
    for sid, s in m.streams.items():
        a = int(sid[0])
        d = ROOT / "areas" / AREAS[a][0] / "streams"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.yaml").write_text("# GENERATED by tools/build_plant.py from PCC-SIM-001. Do not edit.\n"
                                       + yaml.safe_dump(stream_yaml(s, a), sort_keys=False, allow_unicode=True))
    for a, (path, name, desc) in AREAS.items():
        (ROOT / "areas" / path / "area.yaml").write_text(yaml.safe_dump({"area": a, "name": name, "description": desc}, sort_keys=False))
    t = m.totals
    src = f"{SIM}#totals"
    plant = {
        "name": "PCC-NG: post-combustion CO2 capture from NGCC flue gas, VTSA on zeolite 13X",
        "description": "Research demo of Plant-as-Code. Owner design basis (basis/design_basis.yaml), published data (sources/documents.yaml) "
                       "and stated assumptions (basis/assumptions.yaml) drive the process model pcc/sim.py; the YAML plant is generated from it.\n",
        "simulation": {"tool": "pcc/sim.py (Python, CoolProp, fitted 13X isotherms)", "document": SIM},
        "areas": {a: {"name": n, "path": f"areas/{p}"} for a, (p, n, _) in AREAS.items()},
        "totals": {
            "co2_product": q(t["co2_product_t_d"], "t/d", src + ";item=co2_product"),
            "co2_in_flue_gas": q(t["co2_flue_t_d"], "t/d", src + ";item=co2_flue"),
            "capture_rate": q(100 * t["capture_rate"], "%", src + ";item=capture_rate"),
            "vtsa_product_purity": q(100 * t["vtsa_purity"], "mol%", src + ";item=vtsa_purity"),
            "lp_steam_demand": q(t["lp_steam_kw"], "kW", src + ";item=lp_steam"),
            "hp_steam_demand": q(t["hp_steam_kw"], "kW", src + ";item=hp_steam"),
            "waste_heat_required": q(t["hrsg_required_kw"], "kW", src + ";item=hrsg_required", note="steam raising incl. economizer"),
            "waste_heat_available": q(t["hrsg_max_kw"], "kW", src + ";item=hrsg_max", note="flue gas 350 degC cooled to A-HRSG-STACK"),
            "hp_evaporator_limit": q(t["lim_hp_kw"], "kW", src + ";item=lim_hp", note="flue gas heat above HP saturation + pinch"),
            "evaporators_limit": q(t["lim_lp_kw"], "kW", src + ";item=lim_lp", note="flue gas heat above LP saturation + pinch"),
            "specific_regeneration_heat": q(t["specific_heat_gj_t"], "GJ/t CO2", src + ";item=specific_heat"),
            "power_total": q(t["power_total_kw"], "kW", src + ";item=power_total"),
            "specific_power": q(t["specific_power_kwh_t"], "kWh/t CO2", src + ";item=specific_power"),
            "ground_water_duty": q(t["ground_water_kw"], "kW", src + ";item=ground_water"),
            "ground_water_flow": q(t["ground_water_m3_h"], "m3/h", src + ";item=ground_water_flow"),
            "water_condensed_dcc": q(t["water_condensed_kg_h"], "kg/h", src + ";item=dcc_condensate"),
            "water_removed_3a": q(t["water_dryer_kg_h"], "kg/h", src + ";item=dryer_water"),
        },
        "power_users": {k: q(v, "kW", f"{SIM}#equipment={k.split()[0]};item=power") for k, v in t["power_kw"].items()},
        "ground_water_users": {k: q(v, "kW", f"{SIM}#equipment={k.split('/')[0]};item=ground_water") for k, v in t["ground_water_users"].items()},
    }
    (ROOT / "plant.yaml").write_text("# GENERATED by tools/build_plant.py. Do not edit.\n" + yaml.safe_dump(plant, sort_keys=False, allow_unicode=True))
    # register the model as a document, hashed so a stale build is detectable
    docs_f = ROOT / "sources" / "documents.yaml"
    docs = yaml.safe_load(docs_f.read_text())
    docs["documents"][SIM]["sha256"] = file_hash([ROOT / p for p in MODEL_FILES])
    docs["documents"][SIM]["outputs_sha256"] = file_hash(output_files(ROOT))
    docs_f.write_text(docs_f.read_text().split("documents:")[0] + yaml.safe_dump({"documents": docs["documents"]}, sort_keys=False, allow_unicode=True))
    print(f"wrote {len(m.eq) - sum(1 for k in m.eq if k.startswith('N-'))} equipment, {len(m.streams)} streams; "
          f"product {t['co2_product_t_d']:.2f} t/d, capture {t['capture_rate']:.1%}, iterations {t['iterations']}")


if __name__ == "__main__":
    main()

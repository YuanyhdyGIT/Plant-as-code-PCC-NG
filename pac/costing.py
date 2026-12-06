"""Class 5 CAPEX / OPEX / cost of capture for PCC-NG from the generated plant and costing/assumptions.yaml.

Sizes (duty, power, sorbent mass, gas flow) come from the plant (PCC-SIM-001); prices, exponents and
factors are assumptions (PAC-ASSUMPTION#costing). Nothing here is a quote.
"""
from __future__ import annotations

import math

import yaml

from .model import Plant


def _v(q):
    return None if q is None else q.get("value")


def _size(p: Plant, tag: str, key: str, a: dict) -> float:
    e = p.equipment[tag]; pr = e["process"]
    if key == "gas_m3_h":
        return _v(p.streams[e["sides"]["process"]["streams_in"][0]]["conditions"]["volumetric_flow"])
    if key == "vessel_m3":
        rho = a["sorbent_bulk_density"]["13X" if "13X" in e["sorbent"]["text"] else "3A"]
        return _v(pr["sorbent_per_bed_kg"]) / rho * a["vessel_volume_factor"]
    return abs(_v(pr[key]))


def equipment_costs(p: Plant, a: dict) -> list[dict]:
    rows = []
    for tag in sorted(p.equipment):
        e = p.equipment[tag]
        rule = a["by_tag"].get(tag) or a["scaling"].get(e["type"])
        if rule is None:
            raise KeyError(f"no cost rule for {tag} ({e['type']})")
        if "flat_usd" in rule:
            unit, size, n = float(rule["flat_usd"]), None, 1
        else:
            size = _size(p, tag, rule["size"], a)
            unit = rule["base_usd"] * (size / rule["base_size"]) ** rule["exponent"]
            n = rule.get("count", 1)
            if "count_key" in rule:
                n = math.prod(int(_v(e["process"][k])) for k in rule["count_key"])
        rows.append({"tag": tag, "service": e["service"], "type": e["type"], "size_key": rule.get("size"), "size": size,
                     "count": n, "unit_usd": unit, "cost": unit * n, "basis": "tag" if tag in a["by_tag"] else "type",
                     "note": rule.get("note", ""), "source": f"PAC-ASSUMPTION#costing;{'by_tag' if tag in a['by_tag'] else 'scaling'}={tag if tag in a['by_tag'] else e['type']}"})
    return rows


def instruments(p: Plant, a: dict) -> tuple[dict, float]:
    n = {"control_loop": 0, "monitoring": 0, "analyser": 0}
    for f in sorted((p.root / "curation" / "instrumentation").glob("*.yaml")):
        ins = yaml.safe_load(f.read_text())
        n["control_loop"] += len(ins.get("loops") or {})
        for m in (ins.get("monitoring") or {}).values():
            n["analyser" if m["letters"].startswith("A") else "monitoring"] += 1
    return n, sum(n[k] * a["instruments_usd_each"][k] for k in n)


def estimate(p: Plant) -> dict:
    a = yaml.safe_load((p.root / "costing" / "assumptions.yaml").read_text())
    rows = equipment_costs(p, a)
    E = sum(r["cost"] for r in rows)
    ninst, I = instruments(p, a)
    direct = {k: f * E for k, f in a["direct_factors_on_equipment"].items()}
    D = E + I + sum(direct.values())
    indirect = {k: f * D for k, f in a["indirect_factors_on_direct"].items()}
    base = D + sum(indirect.values())
    cont = a["contingency"] * base
    tic = base + cont
    # sorbent first fill
    s13 = _v(p.equipment["3-V-10"]["process"]["sorbent_per_bed_kg"]) * _v(p.equipment["3-V-10"]["process"]["beds"]) * _v(p.equipment["3-V-10"]["process"]["trains"])
    s3a = _v(p.equipment["2-V-10"]["process"]["sorbent_per_bed_kg"]) * _v(p.equipment["2-V-10"]["process"]["beds"])
    price, life = a["sorbent_price_usd_per_kg"], a["sorbent_life_years"]
    fills = s13 * price["13X"] + s3a * price["3A"]
    owners = a["owners_costs"] * tic
    tpc = tic + owners + fills
    # OPEX
    h, pr, fx = a["operating_hours_per_year"], a["prices"], a["fixed_opex"]
    t = p.plant["totals"]
    co2_t_yr = _v(t["co2_product"]) / 24 * h
    drain = sum(_v(s["conditions"]["mass_flow"]) for s in p.streams.values() if s["to"].get("node") == "N-DRAIN") / 1000
    short_mw = max(_v(t["waste_heat_required"]) - _v(t["waste_heat_available"]), 0) / 1000
    var = [
        ("Electricity", _v(t["power_total"]), "kW", pr["electricity_usd_per_kwh"], "USD/kWh", _v(t["power_total"]) * pr["electricity_usd_per_kwh"] * h),
        ("Ground water", _v(t["ground_water_flow"]), "m3/h", pr["ground_water_usd_per_m3"], "USD/m3", _v(t["ground_water_flow"]) * pr["ground_water_usd_per_m3"] * h),
        ("Process water to treatment", drain, "m3/h", pr["wastewater_usd_per_m3"], "USD/m3", drain * pr["wastewater_usd_per_m3"] * h),
        ("13X replacement", s13 / life["13X"], "kg/yr", price["13X"], "USD/kg", s13 / life["13X"] * price["13X"]),
        ("3A replacement", s3a / life["3A"], "kg/yr", price["3A"], "USD/kg", s3a / life["3A"] * price["3A"]),
    ]
    V = sum(r[-1] for r in var)
    fixed = {"operators": fx["operators_fte"] * fx["operator_cost_usd_per_fte"], "maintenance": fx["maintenance_fraction_of_tic"] * tic,
             "insurance_tax": fx["insurance_tax_fraction_of_tic"] * tic}
    F = sum(fixed.values())
    r, n = a["capital_recovery"]["rate"], a["capital_recovery"]["years"]
    crf = r * (1 + r) ** n / ((1 + r) ** n - 1)
    cap_yr = crf * tpc
    gap_cost = short_mw * h * pr["steam_shortfall_usd_per_mwh"]
    return {"basis": a["basis"], "equipment": rows, "E": E, "instruments_count": ninst, "I": I, "direct_factors": direct, "D": D,
            "indirect": indirect, "base": base, "contingency": cont, "tic": tic, "owners": owners, "sorbent_fill": fills,
            "sorbent_kg": {"13X": s13, "3A": s3a}, "tpc": tpc, "low": tpc * 0.7, "high": tpc * 1.5,
            "variable": var, "V": V, "fixed": fixed, "F": F, "crf": crf, "capital_per_year": cap_yr, "co2_t_per_year": co2_t_yr,
            "cost_of_capture": (cap_yr + V + F) / co2_t_yr, "breakdown_per_t": {"capital": cap_yr / co2_t_yr, "variable": V / co2_t_yr, "fixed": F / co2_t_yr},
            "heat_gap_mw": short_mw, "heat_gap_usd_per_year": gap_cost, "heat_gap_per_t": gap_cost / co2_t_yr}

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
            n = rule.get("count", 1)
            if "count_key" in rule:
                n = math.prod(int(_v(e["process"][k])) for k in rule["count_key"])
            if rule.get("per_unit"):
                size /= n
            unit = rule["base_usd"] * (size / rule["base_size"]) ** rule["exponent"]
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


def _sorbent_kg(p: Plant) -> dict:
    x, d = p.equipment["3-V-10"]["process"], p.equipment["2-V-10"]["process"]
    return {"13X": _v(x["sorbent_per_bed_kg"]) * _v(x["beds"]) * _v(x["trains"]), "3A": _v(d["sorbent_per_bed_kg"]) * _v(d["beds"])}


def finish(p: Plant, a: dict, E: float, I: float, contingency: float, sorbent_usd_per_kg: dict, band: tuple[float, float]) -> dict:
    """Factor roll-up, sorbent first fill, OPEX and cost of capture; shared by Class 5, 3 and 2."""
    direct = {k: f * E for k, f in a["direct_factors_on_equipment"].items()}
    D = E + I + sum(direct.values())
    indirect = {k: f * D for k, f in a["indirect_factors_on_direct"].items()}
    base = D + sum(indirect.values())
    cont = contingency * base
    tic = base + cont
    skg = _sorbent_kg(p)
    life = a["sorbent_life_years"]
    fills = sum(skg[k] * sorbent_usd_per_kg[k] for k in skg)
    owners = a["owners_costs"] * tic
    tpc = tic + owners + fills
    h, pr, fx = a["operating_hours_per_year"], a["prices"], a["fixed_opex"]
    t = p.plant["totals"]
    co2_t_yr = _v(t["co2_product"]) / 24 * h
    drain = sum(_v(s["conditions"]["mass_flow"]) for s in p.streams.values() if s["to"].get("node") == "N-DRAIN") / 1000
    short_mw = max(_v(t["waste_heat_required"]) - _v(t["waste_heat_available"]), 0) / 1000
    var = [
        ("Electricity", _v(t["power_total"]), "kW", pr["electricity_usd_per_kwh"], "USD/kWh", _v(t["power_total"]) * pr["electricity_usd_per_kwh"] * h),
        ("Ground water", _v(t["ground_water_flow"]), "m3/h", pr["ground_water_usd_per_m3"], "USD/m3", _v(t["ground_water_flow"]) * pr["ground_water_usd_per_m3"] * h),
        ("Process water to treatment", drain, "m3/h", pr["wastewater_usd_per_m3"], "USD/m3", drain * pr["wastewater_usd_per_m3"] * h),
    ] + [(f"{k} replacement", skg[k] / life[k], "kg/yr", round(sorbent_usd_per_kg[k], 2), "USD/kg", skg[k] / life[k] * sorbent_usd_per_kg[k]) for k in ("13X", "3A")]
    V = sum(r[-1] for r in var)
    fixed = {"operators": fx["operators_fte"] * fx["operator_cost_usd_per_fte"], "maintenance": fx["maintenance_fraction_of_tic"] * tic,
             "insurance_tax": fx["insurance_tax_fraction_of_tic"] * tic}
    F = sum(fixed.values())
    r, n = a["capital_recovery"]["rate"], a["capital_recovery"]["years"]
    crf = r * (1 + r) ** n / ((1 + r) ** n - 1)
    cap_yr = crf * tpc
    gap_cost = short_mw * h * pr["steam_shortfall_usd_per_mwh"]
    return {"E": E, "I": I, "direct_factors": direct, "D": D, "indirect": indirect, "base": base, "contingency_factor": contingency,
            "contingency": cont, "tic": tic, "owners": owners, "sorbent_fill": fills, "sorbent_kg": skg, "sorbent_usd_per_kg": sorbent_usd_per_kg,
            "tpc": tpc, "low": tpc * band[0], "high": tpc * band[1],
            "variable": var, "V": V, "fixed": fixed, "F": F, "crf": crf, "capital_per_year": cap_yr, "co2_t_per_year": co2_t_yr,
            "cost_of_capture": (cap_yr + V + F) / co2_t_yr, "breakdown_per_t": {"capital": cap_yr / co2_t_yr, "variable": V / co2_t_yr, "fixed": F / co2_t_yr},
            "heat_gap_mw": short_mw, "heat_gap_usd_per_year": gap_cost, "heat_gap_per_t": gap_cost / co2_t_yr}


def _load(p: Plant, name: str) -> dict:
    return yaml.safe_load((p.root / "costing" / name).read_text())


def estimate(p: Plant) -> dict:
    """Class 5: power law per type/tag with assumed base costs."""
    a = _load(p, "assumptions.yaml")
    rows = equipment_costs(p, a)
    E = sum(r["cost"] for r in rows)
    ninst, I = instruments(p, a)
    out = finish(p, a, E, I, a["contingency"], a["sorbent_price_usd_per_kg"], (0.7, 1.5))
    out.update({"basis": a["basis"], "equipment": rows, "instruments_count": ninst})
    return out


# ---------------------------------------------------------------------------------------------
# Sizes for Class 3 and Class 2 (costing/sizing.yaml + the plant model)
# ---------------------------------------------------------------------------------------------

def _resolve(p: Plant, tag: str, spec):
    """A number, 'stream:<id>', 'process:<key>', '<tag>:<key>' or 'assumption:<A-ID>' -> float."""
    if isinstance(spec, (int, float)):
        return float(spec)
    kind, key = spec.split(":", 1)
    if kind == "stream":
        return _v(p.streams[key]["conditions"]["temperature"])
    if kind == "assumption":
        return float(p.A(key))
    src = tag if kind == "process" else kind
    pr = p.equipment[src]["process"]
    if "*" in key:
        return math.prod(_v(pr[k]) for k in key.split("*"))
    return _v(pr[key])


def _lmtd(p: Plant, tag: str, spec: dict, gw: dict) -> float:
    if "lmtd" in spec:
        return float(spec["lmtd"])
    cold = [gw["in"], gw["out"]] if spec["cold"] == "ground_water" else spec["cold"]
    h_in, h_out = (_resolve(p, tag, x) for x in spec["hot"])
    c_in, c_out = (_resolve(p, tag, x) for x in cold)
    d1, d2 = h_in - c_out, h_out - c_in
    if d1 <= 0 or d2 <= 0:
        raise ValueError(f"{tag}: temperature cross ({d1:.1f}, {d2:.1f} K)")
    return d1 if abs(d1 - d2) < 1e-6 else (d1 - d2) / math.log(d1 / d2)


def _min_wall(table, D):
    for dmax, t in table:
        if D <= dmax:
            return t
    return table[-1][1]


def vessel_shell(D: float, L: float, P: float, g: dict, vacuum: bool = False) -> dict:
    """Shell + two 2:1 heads, ASME VIII-1 hoop thickness or the minimum practical wall; D, L in m, P in barg."""
    Pm = max(P, 0.0) * 0.1
    t_p = Pm * (D * 1000 / 2) / (g["allowable_stress_mpa"] * g["joint_efficiency"] - 0.6 * Pm)
    t = max(t_p, _min_wall(g["min_wall_mm"], D)) + g["corrosion_allowance_mm"]
    rho, f = g["density_kg_m3"], g["head_area_factor"]
    shell = rho * math.pi * (D + t / 1000) * t / 1000 * L
    heads = rho * 2 * f * (D + 2 * t / 1000) ** 2 * t / 1000
    m = (shell + heads) * (1 + g["nozzle_support_allowance"]) * (1 + (g["vacuum_stiffening_allowance"] if vacuum else 0))
    return {"D_m": D, "TT_m": L, "P_barg": P, "t_mm": t, "mass_kg": m}


def sizes(p: Plant) -> dict:
    """Per-tag sizes used by Class 3 and Class 2: count, per-unit size values and how each was obtained."""
    z = _load(p, "sizing.yaml")
    gw, out = z["ground_water"], {}
    for tag in sorted(p.equipment):
        e, pr = p.equipment[tag], p.equipment[tag]["process"]
        c = z["counts"].get(tag, 1)
        n = int(round(_resolve(p, tag, c))) if isinstance(c, str) else int(c)
        s = {"count": n, "notes": []}
        if tag in z["heat_exchangers"]:
            h = z["heat_exchangers"][tag]
            L = _lmtd(p, tag, h, gw)
            s.update(area_m2=abs(_v(pr["duty_kw"])) * 1000 / (h["U"] * L), U=h["U"], lmtd=L)
            s["notes"].append(f"A = Q/(U LMTD), U {h['U']} W/m2K, LMTD {L:.1f} K")
        if tag in z["bed_tubes"]:
            h = z["bed_tubes"][tag]
            L = _lmtd(p, tag, h, gw)
            q = _resolve(p, tag, h["duty"]) / _v(pr[h["per"]])
            s.update(tube_area_m2=q * 1000 / (h["U"] * L))
            s["notes"].append(f"bed tubes {q:,.0f} kW per bed heated, U {h['U']}, LMTD {L:.1f} K")
        if tag in z["reboilers"]:
            h = z["reboilers"][tag]
            s.update(reboiler_m2=_resolve(p, tag, h["duty"]) * 1000 / (h["U"] * h["lmtd"]))
        if tag in z["vessels"]:
            v, g = z["vessels"][tag], z["vessel"]
            if v.get("volume") == "sorbent":
                kind = "13X" if "13X" in e["sorbent"]["text"] else "3A"
                vol = _v(pr["sorbent_per_bed_kg"]) / z["sorbent_bulk_density"][kind] * z["vessel_volume_factor"]
                if "diameter" in v:
                    D = _resolve(p, tag, v["diameter"])
                    L = max(vol / (math.pi * D ** 2 / 4), _v(pr["bed_depth_m"]) + v["tt_min_extra_m"])
                elif "hydraulic" in v:
                    from .hydraulics import flow_area_for_dp, gas_viscosity
                    h = v["hydraulic"]
                    c = p.streams[h["stream"]]["conditions"]
                    q = _v(c["volumetric_flow"]) / 3600
                    rho = _v(c["mass_flow"]) / 3600 / q
                    mu = gas_viscosity(_v(c["temperature"]), _v(c["pressure"]) + 1.01325)
                    v_bed = vol / z["vessel_volume_factor"]
                    A = flow_area_for_dp(q, v_bed, rho, mu, h["particle_mm"] / 1000, h["eps"], h["dp_max_kpa"] * 1000, h["u_max"])
                    npar = math.ceil(A / (math.pi * h["d_max_m"] ** 2 / 4))
                    D = math.sqrt(4 * A / npar / math.pi)
                    L = v_bed / A + v["tt_min_extra_m"]
                    s["count"] = n = n * npar
                    s["parallel"] = npar
                    s["notes"].append(f"{npar} vessels in parallel per bed: flow area {A:.1f} m2, bed depth {v_bed / A:.2f} m for dP <= {h['dp_max_kpa']} kPa")
                else:
                    D = (4 * vol / (math.pi * v["l_over_d"])) ** (1 / 3)
                    L = v["l_over_d"] * D
            elif "diameter_from_gas" in v:
                q = _v(p.streams[v["diameter_from_gas"]["stream"]]["conditions"]["volumetric_flow"]) / 3600
                D = math.sqrt(4 * q / (math.pi * v["diameter_from_gas"]["velocity_m_s"]))
                L = v["tt_m"]
            else:
                D, L = v["diameter_m"], v["tt_m"]
            geo = vessel_shell(D, L, v["design_barg"], g, v.get("vacuum", False))
            s.update(shell_mass=geo["mass_kg"], geometry=geo)
            s["notes"].append(f"vessel D {D:.2f} m, T-T {L:.2f} m, {v['design_barg']} barg, wall {geo['t_mm']:.1f} mm" + (", vacuum rings" if v.get("vacuum") else ""))
            if "packing_m" in v:
                s.update(packing_ft3=math.pi * D ** 2 / 4 * v["packing_m"] * 35.3147, packing=v["packing"])
        if "power_kw" in pr:
            s["power_kw"] = abs(_v(pr["power_kw"])) / (n if tag == "3-K-20" else 1)
            s["shaft_hp"] = s["power_kw"] / 0.7457
        if "refrigeration_kw" in pr:
            s["refrigeration_kw"] = _v(pr["refrigeration_kw"])
        if "flow_m3_h" in pr:
            s["flow_l_s"] = _v(pr["flow_m3_h"]) / 3.6
        if e["type"] == "vacuum_pump":
            s["suction_cfm"] = _v(p.streams[e["sides"]["process"]["streams_in"][0]]["conditions"]["volumetric_flow"]) * 0.588578
        out[tag] = s
    return out


# ---------------------------------------------------------------------------------------------
# Class 3: published correlations
# ---------------------------------------------------------------------------------------------

def _corr(ref: dict, S: float) -> float:
    if ref["form"] == "lnquad":
        k1, k2, k3 = ref["K"]
        return math.exp(k1 + k2 * math.log(S) + k3 * math.log(S) ** 2)
    return ref["a"] + ref["b"] * S ** ref["n"]


def scaled_cost(ref: dict, S: float, c3: dict) -> dict:
    """Purchased cost in the reference year: in range as published, below it six-tenths rule, above it parallel units."""
    if S > ref["s_max"]:
        n = math.ceil(S / ref["s_max"])
        return {"units": n, "s_unit": S / n, "c": n * _corr(ref, S / n), "how": f"{n} parallel units"}
    if S < ref["s_ref"]:
        ratio = max(S / ref["s_ref"], c3["min_ratio"])
        return {"units": 1, "s_unit": S, "c": _corr(ref, ref["s_ref"]) * ratio ** c3["exponent"],
                "how": "below range: six-tenths rule" + (" (floored)" if S / ref["s_ref"] < c3["min_ratio"] else "")}
    return {"units": 1, "s_unit": S, "c": _corr(ref, S), "how": "in range"}


def class3(p: Plant) -> dict:
    a, c3 = _load(p, "assumptions.yaml"), _load(p, "class3_references.yaml")
    c5 = {r["tag"]: r for r in estimate(p)["equipment"]}
    sz = sizes(p)
    tgt = c3["cepci"][c3["target_year"]]
    rows, E = [], 0.0
    for tag in sorted(p.equipment):
        e, s = p.equipment[tag], sz[tag]
        for comp in c3["items"][tag]:
            ref = c3["references"][comp["ref"]]
            if comp["ref"] == "vendor_allowance":
                unit, size, how, n = c5[tag]["unit_usd"], None, "Class 5 value carried", c5[tag]["count"]
                cost = c5[tag]["cost"]
            else:
                key = comp["size"]
                if key == "packing_ft3":
                    ref = c3["references"][s["packing"]]
                size = s[key]
                r = scaled_cost(ref, size, c3)
                esc = tgt / c3["cepci"][ref["year"]] * c3["material_factors"][ref["material"]]
                n = s["count"]
                unit = r["c"] * esc
                cost = unit * n
                how = r["how"]
            rows.append({"tag": tag, "service": e["service"], "component": ref["description"].split(" (")[0], "ref": comp.get("ref") if comp["ref"] != "vendor_allowance" else "vendor_allowance",
                         "size": size, "size_unit": ref["unit"], "count": n, "unit_usd": unit, "cost": cost, "how": how,
                         "source": ref["source"], "note": comp.get("note", "")})
            E += cost
    ninst, I = instruments(p, a)
    sref = c3["references"][c3["sorbent_fill"]["ref"]]
    rho = _load(p, "sizing.yaml")["sorbent_bulk_density"]
    per_kg = {k: sref["b"] * 35.3147 / rho[k] * tgt / c3["cepci"][sref["year"]] for k in ("13X", "3A")}
    out = finish(p, a, E, I, c3["contingency"], per_kg, (0.8, 1.3))
    out.update({"basis": c3["basis"], "equipment": rows, "instruments_count": ninst, "sizes": sz, "cepci_target": tgt,
                "sorbent_source": sref["source"], "references": c3["references"]})
    return out


# ---------------------------------------------------------------------------------------------
# Class 2: owner quotes, start value = material mass x price x 30
# ---------------------------------------------------------------------------------------------

def class2(p: Plant, quotes: dict | None = None) -> dict:
    a, c2, c3 = _load(p, "assumptions.yaml"), _load(p, "class2_quotes.yaml"), class3(p)
    quotes = (c2.get("quotes") or {}) if quotes is None else quotes
    prices, mult, hx = c2["material_prices_usd_per_kg"], c2["fabrication_multiplier"], c2["heat_exchanger"]
    packing3 = {r["tag"]: r["cost"] for r in c3["equipment"] if r["ref"] in ("pall_cs_1in", "pall_cs_2in")}
    rows, E = [], 0.0
    for tag in sorted(p.equipment):
        e, s = p.equipment[tag], c3["sizes"][tag]
        parts = []
        if "shell_mass" in s:
            parts.append(("shell + heads", s["shell_mass"]))
        for k, label in (("area_m2", "tubes"), ("tube_area_m2", "bed tube bundle"), ("reboiler_m2", "reboiler")):
            if k in s and tag not in c2["assumed_mass_kg"]:
                parts.append((f"{label} {s[k]:,.0f} m2", max(hx["min_mass_kg"], s[k] * hx["tube_wall_mm"] / 1000 * hx["density_kg_m3"] * hx["shell_channel_factor"])))
        if tag in c2["assumed_mass_kg"]:
            parts = [("assumed dry weight", float(c2["assumed_mass_kg"][tag]))]
        mass = sum(m for _, m in parts)
        mat = c2["material_by_tag"].get(tag, c2["default_material"])
        n = s["count"]
        initial = mass * prices[mat] * mult * n + packing3.get(tag, 0.0)
        q = (quotes.get(tag) or {}).get("usd")
        cost = float(q) if q is not None else initial
        rows.append({"tag": tag, "service": e["service"], "count": n, "mass": mass, "mass_basis": "; ".join(f"{l} {m:,.0f} kg" for l, m in parts),
                     "material": mat, "price": prices[mat], "initial": initial, "packing": packing3.get(tag, 0.0), "quote": q, "cost": cost,
                     "basis": "quote" if q is not None else "start value (mass x price x 30)"})
        E += cost
    ninst, I = instruments(p, a)
    sp = dict(a["sorbent_price_usd_per_kg"])
    for k in sp:
        q = (quotes.get(f"sorbent_{k}") or {}).get("usd")
        if q is not None:
            sp[k] = float(q)
    out = finish(p, a, E, I, c2["contingency"], sp, (0.85, 1.2))
    out.update({"basis": c2["basis"], "equipment": rows, "instruments_count": ninst, "multiplier": mult, "prices": prices,
                "quoted": sum(1 for r in rows if r["basis"] == "quote"), "priced": len(rows)})
    return out

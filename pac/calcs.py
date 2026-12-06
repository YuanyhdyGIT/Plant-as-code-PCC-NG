"""Design calculations for every heat exchanger, adsorber and column of PCC-NG (there are no reactors).

Each calculation is a record: the inputs it used (each with value, unit and source), the steps
(equation, result, reference), the results, and findings where a result breaks a design limit or
disagrees with the model or the cost sizing. Constants, ranges, correlations and assumptions come
from calcs/basis.yaml, where each names its reference; sizing choices come from costing/sizing.yaml,
so the calculation sheet, the cost estimate and the PFD use the same numbers.

    python -m pac calcs          -> docs/design-calcs.md
"""
from __future__ import annotations

import dataclasses
import math
import pathlib

import yaml

from . import costing
from .hydraulics import ergun_dp_per_m, gas_viscosity
from .model import Plant

ATM = 1.01325


@dataclasses.dataclass
class Calc:
    tag: str
    title: str
    method: str
    inputs: list = dataclasses.field(default_factory=list)     # (name, value, unit, source)
    steps: list = dataclasses.field(default_factory=list)      # (name, equation, value, unit, ref)
    results: dict = dataclasses.field(default_factory=dict)
    findings: list = dataclasses.field(default_factory=list)   # (severity, message)

    def inp(self, name, q, unit=None, source=None):
        v = q.get("value") if isinstance(q, dict) else q
        if isinstance(q, dict):
            unit, source = q.get("unit", unit), q.get("source", q.get("ref", source))
        if not any(i[0] == name for i in self.inputs):
            self.inputs.append((name, v, unit, source))
        return v

    def step(self, name, eq, value, unit="", ref=None):
        self.steps.append((name, eq, value, unit, ref))
        return value

    def res(self, key, value, unit=""):
        self.results[key] = (value, unit)
        return value

    def flag(self, severity, msg):
        self.findings.append((severity, msg))


def _b(p: Plant) -> dict:
    return yaml.safe_load((p.root / "calcs" / "basis.yaml").read_text())


def _cond(p, sid):
    return p.streams[sid]["conditions"]


def _steam(P_barg: float):
    """Saturation T (degC) and latent heat (kJ/kg) of water at P (CoolProp IAPWS-95)."""
    import CoolProp.CoolProp as CP
    P = (P_barg + ATM) * 1e5
    T = CP.PropsSI("T", "P", P, "Q", 0, "Water") - 273.15
    hfg = (CP.PropsSI("H", "P", P, "Q", 1, "Water") - CP.PropsSI("H", "P", P, "Q", 0, "Water")) / 1000
    return T, hfg


def _th(q: dict) -> dict:
    """Thermal duty: shown in kWth (pac/units.py); electric power stays kW."""
    return {**q, "unit": "kWth"}


def _u_check(c: Calc, b: dict, tag: str, U: float):
    cls = b["hx_service"][tag]
    r = b["u_ranges"][cls]
    c.inp(f"U range ({cls})", f"{r['low']}-{r['high']}", "W/m2-K", r["ref"])
    if not r["low"] <= U <= r["high"]:
        c.flag("error", f"U {U} W/m2-K is outside the typical range {r['low']}-{r['high']} for {cls}")


# ------------------------------------------------------------------ heat exchangers
def hx(p: Plant, tag: str, b: dict, z: dict) -> Calc:
    e = p.equipment[tag]
    pr = e["process"]
    h = z["heat_exchangers"][tag]
    c = Calc(tag, e["service"], "Duty from the model; area = Q / (U LMTD), counter-current (A-HX-01); utility flow from the duty")
    Q = abs(c.inp("Q duty", _th(pr["duty_kw"])))
    U = c.inp("U overall", h["U"], "W/m2-K", f"PAC-ASSUMPTION#costing/sizing.yaml;{tag}")
    _u_check(c, b, tag, U)
    if "lmtd" in h:
        L = c.inp("LMTD (assumed)", h["lmtd"], "K", f"PAC-ASSUMPTION#costing/sizing.yaml;{tag}")
    else:
        gw = z["ground_water"]
        cold = [gw["in"], gw["out"]] if h["cold"] == "ground_water" else h["cold"]
        names = ["hot in", "hot out", "cold in", "cold out"]
        T = [costing._resolve(p, tag, x) for x in h["hot"] + cold]
        for n, x, spec in zip(names, T, h["hot"] + cold):
            src = (p.streams[spec.split(":")[1]]["conditions"]["temperature"]["source"] if isinstance(spec, str) and spec.startswith("stream:")
                   else ("OWNER-DB-20261206#item=site;PAC-ASSUMPTION#A-GW-RISE" if h.get("cold") == "ground_water" and n.startswith("cold")
                         else f"PAC-ASSUMPTION#costing/sizing.yaml;{tag};{spec}" if not isinstance(spec, str) else f"PCC-SIM-001#{spec}"))
            c.inp(f"T {n}", round(x, 2), "degC", src)
        d1, d2 = T[0] - T[3], T[1] - T[2]
        c.step("hot-end approach", "Th,in - Tc,out", d1, "K")
        c.step("cold-end approach", "Th,out - Tc,in", d2, "K")
        if min(d1, d2) <= 0:
            c.flag("error", f"temperature cross: approaches {d1:.1f} / {d2:.1f} K")
        L = c.step("LMTD", "(dT1 - dT2) / ln(dT1/dT2)", d1 if abs(d1 - d2) < 1e-6 else (d1 - d2) / math.log(d1 / d2), "K", "A-HX-01")
    A = c.step("area", "Q x 1000 / (U LMTD)", Q * 1000 / (U * L), "m2")
    c.res("area", A, "m2")
    if h.get("cold") == "ground_water":
        dT = z["ground_water"]["out"] - z["ground_water"]["in"]
        cp = c.inp("cp water", b["constants"]["cp_water"])
        m = c.step("ground water", "Q / (cp dT) x 3.6 / rho", Q / (cp * dT) * 3.6 / b["constants"]["rho_water"]["value"] * 1000, "m3/h", "A-GW-RISE")
        c.res("ground water", m, "m3/h")
    if tag == "2-HX-11":
        P = c.inp("HP steam pressure", p.equipment["1-HX-10"]["process"]["hp_steam_barg"])
        Ts, hfg = _steam(P)
        c.step("HP steam T sat / latent heat", "CoolProp IAPWS-95", round(Ts, 2), "degC", "COOLPROP")
        ms = c.step("HP steam condensed", "Q / hfg x 3600", Q / hfg * 3600, "kg/h", "A-HX-02")
        c.res("HP steam", ms, "kg/h")
        hp = p.equipment["1-HX-10"]["process"]["hp_steam_kg_h"]["value"]
        if ms > hp * 1.01:
            c.flag("info", f"heater needs {ms:,.0f} kg/h HP steam, the steam generator raises {hp:,.0f} kg/h (reported by check_waste_heat, KI-001)")
        need, cyc, heat = p.equipment["2-V-10"]["process"]["regen_need_kw"]["value"], p.A("A-DRY-CYCLE"), b["dryer_heating_h"]["value"]
        peak = c.step("peak regeneration heat in the 4 h heating window", "regen_need x cycle / heating time", need * cyc / heat, "kWth", "PAC-ASSUMPTION#A-DRY-CYCLE")
        if peak > Q * 1.01:
            c.flag("info", f"sized on the 8 h cycle average ({need:,.0f} kWth at the bed); heating one bed in 4 h needs about "
                           f"{peak:,.0f} kWth (warning on 2-V-10)")
    if tag == "1-HX-21":
        sup = b["dcc_water"]["supply_C"]
        flow = c.inp("DCC water circulation", p.equipment["1-C-20"]["process"]["circulation_m3_h"])
        ret = c.step("DCC water return", "T supply + Q / (m cp)", sup + Q / (flow * b["constants"]["rho_water"]["value"] / 3600 * b["constants"]["cp_water"]["value"]), "degC")
        if abs(ret - h["hot"][0]) > 1.0:
            c.flag("warning", f"sizing uses {h['hot'][0]} degC DCC water return, the duty and flow give {ret:.1f} degC")
    if tag == "1-HX-10":
        for lvl in ("hp", "lp"):
            P = c.inp(f"{lvl.upper()} steam pressure", pr[f"{lvl}_steam_barg"])
            Ts, hfg = _steam(P)
            c.step(f"{lvl.upper()} T sat", "CoolProp IAPWS-95", Ts, "degC", "COOLPROP")
            c.inp(f"{lvl.upper()} steam raised", pr[f"{lvl}_steam_kg_h"])
        c.inp("duty required by regeneration", _th(pr["duty_required_kw"]))
        c.step("evaporator pinch", "A-HRSG-PINCH", p.A("A-HRSG-PINCH"), "K", "PAC-ASSUMPTION#A-HRSG-PINCH")
        short = pr["duty_required_kw"]["value"] - Q
        if short > 0:
            c.flag("info", f"flue gas can give {Q:,.0f} kWth down to the stack limit, regeneration needs {pr['duty_required_kw']['value']:,.0f} kWth: "
                           f"short {short:,.0f} kWth (reported by check_waste_heat, KI-001)")
    if tag == "4-HX-20":
        c.inp("refrigeration", _th(pr["refrigeration_kw"]))
        c.inp("recovered by process streams", pr["recovered_kw"])
        T412, T402 = _cond(p, "412")["temperature"]["value"], _cond(p, "402")["temperature"]["value"]
        c.step("warm-end approach", "T412 in - T405 out", T412 - _cond(p, "405")["temperature"]["value"], "K")
        c.step("cold-end approach to refrigerant", "T402 out - T refrigerant (-35 degC)", T402 - (-35.0), "K")
    return c


# ------------------------------------------------------------------ adsorbers
def _bed_hydraulics(c: Calc, p: Plant, b: dict, tag: str, sid: str, A: float, depth: float, fluid: str):
    bd = b["beds"][tag]
    cond = _cond(p, sid)
    Q = c.inp(f"gas flow {sid}", cond["volumetric_flow"]) / 3600
    m = c.inp(f"mass flow {sid}", cond["mass_flow"]) / 3600
    T, P = cond["temperature"]["value"], cond["pressure"]["value"] + ATM
    rho = c.step("gas density", "m / Q", m / Q, "kg/m3")
    mu = c.step("gas viscosity", f"CoolProp {fluid} at {T:.0f} degC, {P:.2f} bar(a)", gas_viscosity(T, P, fluid), "Pa.s", "COOLPROP")
    d, eps = c.inp("particle diameter", bd["particle_mm"], "mm", bd["ref"]), c.inp("voidage", bd["eps"], "-", bd["ref"])
    u = c.step("superficial velocity", "Q / A", Q / A, "m/s")
    dpl = c.step("Ergun dP per m", "150 mu (1-e)^2 u/(e^3 d^2) + 1.75 rho (1-e) u^2/(e^3 d)", ergun_dp_per_m(u, rho, mu, d / 1000, eps), "Pa/m", "ERGUN-1952")
    dp = c.step("bed pressure drop", "dP/L x depth / 1000", dpl * depth / 1000, "kPa")
    c.res("velocity", u, "m/s"); c.res("pressure drop", dp, "kPa")
    if dp > bd["dp_max_kpa"] * 1.01:
        c.flag("error", f"bed dP {dp:.1f} kPa exceeds {bd['dp_max_kpa']} kPa")
    if u > bd["u_max"]:
        c.flag("error", f"superficial velocity {u:.2f} m/s exceeds {bd['u_max']} m/s")
    return u, dp


def ads_13x(p: Plant, b: dict, z: dict, sz: dict) -> Calc:
    tag = "3-V-10"
    e = p.equipment[tag]; pr = e["process"]
    c = Calc(tag, e["service"], "Bed geometry, Ergun hydraulics, CO2 working capacity per cycle, heat per cycle and bed-tube area")
    m = c.inp("13X per bed", pr["sorbent_per_bed_kg"])
    rho_b = c.inp("bulk density", p.assumptions["A-BED-RHO"]["value"], "kg/m3", "PAC-ASSUMPTION#A-BED-RHO")
    D = c.inp("bed diameter", pr["diameter_m"])
    tr, nb = c.inp("trains", pr["trains"]), c.inp("beds per train", pr["beds"])
    V = c.step("bed volume", "m / rho_b", m / rho_b, "m3")
    A = c.step("flow area", "pi D^2 / 4", math.pi * D ** 2 / 4, "m2")
    depth = c.step("bed depth", "V / A", V / A, "m")
    if abs(depth - pr["bed_depth_m"]["value"]) > 0.01:
        c.flag("warning", f"bed depth {depth:.2f} m differs from the model {pr['bed_depth_m']['value']:.2f} m")
    u, dp = _bed_hydraulics(c, p, b, tag, "301", A * tr, depth, "N2")
    if abs(dp - pr["dp_kpa"]["value"]) > 0.05 * pr["dp_kpa"]["value"]:
        c.flag("warning", f"Ergun dP {dp:.2f} kPa differs from the model {pr['dp_kpa']['value']:.2f} kPa by more than 5 %")
    co2 = sum(p.streams[x]["composition"]["components"]["CO2"] / 100 * c.inp(f"gas {x}", _cond(p, x)["molar_flow"]) for x in ("304", "305"))
    nper = c.step("CO2 desorbed per bed per cycle (blowdown + product)", "sum F x y_CO2 x 1 h / (beds x trains) x 1000", co2 / (tr * nb) * 1000, "mol", "A-AD-01")
    wc = c.step("working capacity used", "n / m", nper / m, "mol/kg")
    wm = c.inp("working capacity in the model (after A-UTIL)", pr["working_capacity_mol_kg"])
    c.step("equilibrium working capacity", "used / A-UTIL", wc / p.A("A-UTIL"), "mol/kg", "PAC-ASSUMPTION#A-UTIL")
    if abs(wc - wm) > 0.02 * wm:
        c.flag("warning", f"CO2 per cycle from the streams gives {wc:.3f} mol/kg, the model states {wm:.3f} mol/kg")
    c.res("CO2 working capacity used", wc, "mol/kg")
    q_bed = c.step("steam to the heating bed of a train", "steam_kw / trains", pr["steam_kw"]["value"] / tr, "kWth", "A-AD-01")
    E = c.step("heat per bed per cycle", "q x 20 min / m", q_bed * 20 * 60 / m, "kJ/kg 13X", "PAC-ASSUMPTION#A-STEPS")
    c.inp("sensible heat (model)", pr["sens_kj_kg"]); c.inp("desorption heat (model)", pr["q_des_kj_kg"])
    Ts, hfg = _steam(p.equipment["1-HX-10"]["process"]["lp_steam_barg"]["value"])
    ms = c.step("LP steam condensed", "steam_kw / hfg x 3600", pr["steam_kw"]["value"] / hfg * 3600, "kg/h", "COOLPROP")
    c.res("LP steam", ms, "kg/h")
    s = sz[tag]
    U = c.inp("U bed to tube", z["bed_tubes"][tag]["U"], "W/m2-K", "PAC-ASSUMPTION#costing/sizing.yaml;bed_tubes")
    _u_check(c, b, tag, U)
    At = c.step("tube area per bed", "q / (U LMTD), LMTD steam vs bed T_ads -> T_des", s["tube_area_m2"], "m2")
    Lt = c.step("tube length (1 in OD)", "A / (pi 0.0254)", At / (math.pi * 0.0254), "m")
    vt = c.step("tube volume fraction of bed", "pi/4 0.0254^2 L / V", math.pi / 4 * 0.0254 ** 2 * Lt / V, "-")
    c.res("tube area per bed", At, "m2")
    if vt > 0.3:
        c.flag("warning", f"heating tubes take {vt:.0%} of the bed volume; the vessel needs more room than the 1.5 x bed allowance")
    c.flag("info", "equilibrium step model with utilisation A-UTIL: confirm cycle and bed size with a dynamic column model or pilot data")
    return c


def ads_3a(p: Plant, b: dict, z: dict, sz: dict) -> Calc:
    tag = "2-V-10"
    e = p.equipment[tag]; pr = e["process"]
    c = Calc(tag, e["service"], "Water load per cycle, sorbent mass, Ergun hydraulics with parallel vessels, regeneration heat")
    w = c.inp("water removed", pr["water_removed_kg_h"])
    cyc = c.inp("adsorption time", p.assumptions["A-DRY-CYCLE"]["value"], "h", "PAC-ASSUMPTION#A-DRY-CYCLE")
    cap = c.inp("3A working capacity", p.assumptions["A-DRY-CAP"]["value"], "kg/kg", "PAC-ASSUMPTION#A-DRY-CAP")
    load = c.step("water per cycle", "w x t", w * cyc, "kg")
    msorb = c.step("3A per bed", "load / capacity", load / cap, "kg")
    if abs(msorb - pr["sorbent_per_bed_kg"]["value"]) > 1:
        c.flag("warning", "3A per bed differs from the model")
    V = c.step("bed volume", "m / 700 kg/m3", msorb / z["sorbent_bulk_density"]["3A"], "m3", "PAC-ASSUMPTION#costing/sizing.yaml;sorbent_bulk_density")
    s = sz[tag]
    g = s["geometry"]
    npar = c.inp("vessels in parallel per bed", s["parallel"], "-", "PAC-ASSUMPTION#costing/sizing.yaml;2-V-10 hydraulic")
    A = c.step("flow area per bed", "n pi D^2 / 4", npar * math.pi * g["D_m"] ** 2 / 4, "m2")
    depth = c.step("bed depth", "V / A", V / A, "m")
    _bed_hydraulics(c, p, b, tag, "104", A, depth, "N2")
    c.step("for comparison: one vessel at L/D = 3", "D = (4V / 3pi)^(1/3)", (4 * V / (3 * math.pi)) ** (1 / 3), "m")
    dh = c.inp("heat of adsorption", p.assumptions["A-DRY-DH"]["value"], "kJ/kg", "PAC-ASSUMPTION#A-DRY-DH")
    need = c.inp("regeneration heat, cycle average (model)", _th(pr["regen_need_kw"]))
    heat_h = c.inp("heating time", b["dryer_heating_h"]["value"], "h", b["dryer_heating_h"]["ref"])
    c.step("desorption heat per cycle", "load x dH / 1e6", load * dh / 1e6, "GJ")
    peak = c.step("heat rate if the bed is heated in 4 h", "need x t_cycle / t_heat", need * cyc / heat_h, "kWth")
    c.res("regeneration heat, heating window", peak, "kWth")
    c.flag("warning", f"regeneration is modelled as a continuous cycle average ({need:,.0f} kWth); heating the bed in {heat_h:.0f} h of the "
                      f"{cyc:.0f} h cycle needs ~{peak:,.0f} kWth, so the heater 2-HX-11 and its HP steam are short unless heating stretches over the cycle")
    return c


def ads_guard(p: Plant, b: dict, z: dict, sz: dict) -> Calc:
    tag = "4-V-15"
    e = p.equipment[tag]
    gd = b["guard_dryer"]
    c = Calc(tag, e["service"], "Water load, sieve mass per bed, Ergun hydraulics at 30 bar")
    n401 = c.inp("feed 401", _cond(p, "401")["molar_flow"])
    yw = p.streams["401"]["composition"]["components"]["H2O"] / 100
    w = c.step("water in", "F x y_H2O x 18.015", n401 * yw * 18.015, "kg/h")
    t = c.inp("adsorption time", gd["cycle_h"], "h", gd["ref"])
    cap = c.inp("sieve working capacity", gd["capacity_kg_kg"], "kg/kg", gd["ref"])
    msv = c.step("sieve per bed", "w t / capacity", w * t / cap, "kg")
    V = c.step("bed volume", "m / rho_b", msv / gd["bulk_density"], "m3")
    g = sz[tag]["geometry"]
    A = c.step("flow area", "pi D^2 / 4", math.pi * g["D_m"] ** 2 / 4, "m2")
    depth = c.step("bed depth", "V / A", V / A, "m")
    if depth > g["TT_m"] * 0.7:
        c.flag("error", f"bed depth {depth:.2f} m does not fit the {g['TT_m']} m vessel")
    _bed_hydraulics(c, p, b, tag, "401", A, depth, "CO2")
    c.res("sieve per bed", msv, "kg")
    return c


# ------------------------------------------------------------------ columns
def _capacity(c: Calc, b: dict, pack: str, rhoG: float, rhoL: float, Qg: float, D: float):
    pk = b["packing"][pack]
    cf = c.inp(f"flood capacity factor ({pack})", pk["c_flood"], "m/s", pk["ref"])
    uf = c.step("flood velocity", "C sqrt((rhoL - rhoG)/rhoG)", cf * math.sqrt((rhoL - rhoG) / rhoG), "m/s", "PAC-ASSUMPTION#PACKING")
    fmax = b["packing"]["max_flood_fraction"]
    Dmin = c.step(f"minimum diameter at {fmax:.0%} flood", "sqrt(4Q / (pi f u_flood))", math.sqrt(4 * Qg / (math.pi * fmax * uf)), "m")
    frac = c.step("flood fraction at the installed diameter", "Q / (pi D^2/4) / u_flood", Qg / (math.pi * D ** 2 / 4) / uf, "-")
    c.res("flood fraction", frac, "-"); c.res("minimum diameter", Dmin, "m")
    if frac > fmax:
        c.flag("error", f"column runs at {frac:.0%} of flood (limit {fmax:.0%}): needs D >= {Dmin:.2f} m")
    elif frac < 0.3:
        c.flag("warning", f"column runs at only {frac:.0%} of flood: oversized for its vapour load (D {Dmin:.2f} m would do); check packing wetting at turndown")


def col_dcc(p: Plant, b: dict, z: dict, sz: dict) -> Calc:
    tag = "1-C-20"
    e = p.equipment[tag]; pr = e["process"]
    c = Calc(tag, e["service"], "Packing capacity (flood), water balance, packed height from gas-side transfer units")
    g = sz[tag]["geometry"]
    D = c.inp("diameter", round(g["D_m"], 3), "m", "PAC-ASSUMPTION#costing/sizing.yaml;1-C-20")
    cnd = _cond(p, "103")
    Qg = c.inp("gas in 103", cnd["volumetric_flow"]) / 3600
    rhoG = c.step("gas density (inlet)", "m / Q", cnd["mass_flow"]["value"] / 3600 / Qg, "kg/m3")
    _capacity(c, b, "pall_cs_2in", rhoG, b["constants"]["rho_water"]["value"], Qg, D)
    Q = c.inp("duty to water", _th(pr["duty_kw"]))
    L = c.inp("circulation", pr["circulation_m3_h"])
    sup = c.inp("water supply", b["dcc_water"]["supply_C"], "degC", b["dcc_water"]["ref"])
    ret = c.step("water return", "supply + Q / (m cp)", sup + Q / (L * b["constants"]["rho_water"]["value"] / 3600 * b["constants"]["cp_water"]["value"]), "degC")
    Tin, Tout = cnd["temperature"]["value"], _cond(p, "104")["temperature"]["value"]
    c.inp("gas out 104", _cond(p, "104")["temperature"])
    if Tout - sup < 1.0:
        c.flag("error", f"gas outlet {Tout} degC is not above the water supply {sup} degC")
    ntu = c.step("gas-side transfer units", "ln((Tg,in - Tw,in) / (Tg,out - Tw,in))", math.log((Tin - sup) / (Tout - sup)), "-")
    htu = c.inp("HTU", b["packing"]["htu_m"]["value"], "m", b["packing"]["htu_m"]["ref"])
    H = c.step("packed height needed", "NTU x HTU", ntu * htu, "m")
    inst = z["vessels"][tag]["packing_m"]
    c.inp("packed height installed", inst, "m", "PAC-ASSUMPTION#costing/sizing.yaml;1-C-20")
    c.res("packed height needed", H, "m"); c.res("water return", ret, "degC")
    if H > inst:
        c.flag("error", f"needs {H:.1f} m packing, {inst} m installed")
    c.inp("water condensed", p.plant["totals"]["water_condensed_dcc"])
    return c


def col_stripper(p: Plant, b: dict, z: dict, sz: dict) -> Calc:
    import CoolProp.CoolProp as CP
    tag = "4-C-31"
    e = p.equipment[tag]; pr = e["process"]
    c = Calc(tag, e["service"], "Vapour load from the reboiler duty, packing capacity, packed height from stages x HETP, reboiler area")
    g = sz[tag]["geometry"]
    D = c.inp("diameter", g["D_m"], "m", "PAC-ASSUMPTION#costing/sizing.yaml;4-C-31")
    T = c.inp("bottoms temperature", _cond(p, "408")["temperature"])
    Qr = c.inp("reboiler duty", _th(pr["reboiler_kw"]))
    Tk = T + 273.15
    hfg = c.step("CO2 latent heat at bottoms T", "CoolProp CO2 saturation", (CP.PropsSI("H", "T", Tk, "Q", 1, "CO2") - CP.PropsSI("H", "T", Tk, "Q", 0, "CO2")) / 1000, "kJ/kg", "COOLPROP")
    rv = c.step("vapour density", "CoolProp", CP.PropsSI("D", "T", Tk, "Q", 1, "CO2"), "kg/m3", "COOLPROP")
    rl = c.step("liquid density", "CoolProp", CP.PropsSI("D", "T", Tk, "Q", 0, "CO2"), "kg/m3", "COOLPROP")
    V = c.step("boil-up", "Qr / hfg", Qr / hfg, "kg/s", "A-COL-01")
    _capacity(c, b, "pall_cs_1in", rv, rl, V / rv, D)
    n = c.inp("theoretical stages", b["packing"]["stripper_stages"]["value"], "-", b["packing"]["stripper_stages"]["ref"])
    hetp = c.inp("HETP", b["packing"]["hetp_m"]["value"], "m", b["packing"]["hetp_m"]["ref"])
    H = c.step("packed height", "N x HETP", n * hetp, "m")
    inst = z["vessels"][tag]["packing_m"]
    if H > inst:
        c.flag("error", f"needs {H:.1f} m packing, {inst} m installed")
    U = c.inp("reboiler U", z["reboilers"][tag]["U"], "W/m2-K", "PAC-ASSUMPTION#costing/sizing.yaml;reboilers")
    _u_check(c, b, tag, U)
    c.step("reboiler area", "Qr / (U LMTD)", sz[tag]["reboiler_m2"], "m2")
    c.res("boil-up", V * 3600, "kg/h")
    c.flag("info", "stripper split set by the product spec and A-STRIP-YCO2; stage count is assumed, not computed")
    return c


def run_all(p: Plant) -> list[Calc]:
    b, z, sz = _b(p), costing._load(p, "sizing.yaml"), costing.sizes(p)
    out = [hx(p, t, b, z) for t in sorted(z["heat_exchangers"])]
    out += [ads_3a(p, b, z, sz), ads_13x(p, b, z, sz), ads_guard(p, b, z, sz), col_dcc(p, b, z, sz), col_stripper(p, b, z, sz)]
    return out


def _fmt(v):
    if isinstance(v, float):
        return f"{v:,.4g}" if abs(v) < 1000 else f"{v:,.0f}"
    return str(v)


def write(p: Plant) -> pathlib.Path:
    b = _b(p)
    calcs = run_all(p)
    L = ["# PCC-NG design calculations (generated)", "",
         "One sheet per heat exchanger, adsorber and column (PCC-NG has no reactors). Generated by `python -m pac calcs`; do not edit.",
         "Every input names its source (model stream or item, owner basis, assumption, or published reference); constants and ranges are in "
         "`calcs/basis.yaml`, sizes in `costing/sizing.yaml`. `check_design_calcs` (REQ-CALC-001/002) reports the findings below.", "",
         "## Summary", "", "| Tag | Item | Key results | Findings |", "|---|---|---|---|"]
    for c in calcs:
        res = "; ".join(f"{k} {_fmt(v)} {u}" for k, (v, u) in c.results.items())
        fnd = ", ".join(f"{n} {s}" for s, n in sorted({s: sum(1 for x in c.findings if x[0] == s) for s, _ in c.findings}.items())) or "none"
        L.append(f"| [{c.tag}](#{c.tag.lower()}) | {c.title} | {res} | {fnd} |")
    L += ["", "## Assumptions used", ""] + [f"- **{k}**: {v}" for k, v in b["assumptions"].items()] + [""]
    for c in calcs:
        L += [f"## {c.tag}", "", f"**{c.title}.** {c.method}.", "", "| Input | Value | Unit | Source |", "|---|---:|---|---|"]
        L += [f"| {n} | {_fmt(v)} | {u or ''} | `{s or ''}` |" for n, v, u, s in c.inputs]
        L += ["", "| Step | Equation | Result | Unit | Ref |", "|---|---|---:|---|---|"]
        L += [f"| {n} | `{eq}` | {_fmt(v)} | {u} | {r or ''} |" for n, eq, v, u, r in c.steps]
        if c.findings:
            L += [""] + [f"- **{s}**: {m}" for s, m in c.findings]
        L.append("")
    f = p.root / "docs" / "design-calcs.md"
    f.write_text("\n".join(L) + "\n")
    return f

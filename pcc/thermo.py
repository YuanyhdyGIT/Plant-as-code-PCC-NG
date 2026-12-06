"""Thermodynamic properties from CoolProp (Bell et al. 2014), document COOLPROP in sources/documents.yaml.

All enthalpies share CoolProp's pure-fluid reference states, so ideal-gas mixtures, liquid water and
HEOS mixture flashes can be added in one balance. Units: T in K, P in Pa, molar enthalpy in J/mol.
"""
from __future__ import annotations

import functools

import CoolProp.CoolProp as CP

COMPS = ("CO2", "N2", "O2", "Ar", "H2O")
FLUID = {"CO2": "CO2", "N2": "Nitrogen", "O2": "Oxygen", "Ar": "Argon", "H2O": "Water"}
MW = {"CO2": 44.0095, "N2": 28.0134, "O2": 31.9988, "Ar": 39.948, "H2O": 18.01528}  # g/mol
R = 8.314462618


@functools.lru_cache(maxsize=None)
def h_ig(comp: str, T: float) -> float:
    if comp == "H2O" and T < 273.2:   # CoolProp refuses water below its melting line; extrapolate the ideal-gas cp
        return CP.PropsSI("Hmolar_idealgas", "T", 273.2, "P", 1e5, "Water") + 33.5 * (T - 273.2)
    return CP.PropsSI("Hmolar_idealgas", "T", T, "P", 1e5, FLUID[comp])


@functools.lru_cache(maxsize=None)
def cp_ig(comp: str, T: float) -> float:
    return CP.PropsSI("Cp0molar", "T", T, "P", 1e5, FLUID[comp])


def h_gas(n: dict, T: float) -> float:
    """Enthalpy flow (W) of an ideal-gas mixture; n in mol/s."""
    return sum(v * h_ig(c, T) for c, v in n.items() if v)


def cp_gas(n: dict, T: float) -> float:
    tot = sum(n.values())
    return sum(v * cp_ig(c, T) for c, v in n.items() if v) / tot


def h_water_liq(T: float, P: float = 1.5e5) -> float:
    return CP.PropsSI("Hmolar", "T", T, "P", P, "Water")


def psat_water(T: float) -> float:
    return CP.PropsSI("P", "T", T, "Q", 0, "Water")


def tsat_water(P: float) -> float:
    return CP.PropsSI("T", "P", P, "Q", 0, "Water")


def steam_latent(P: float) -> float:
    """J/kg from saturated liquid to saturated vapour."""
    return CP.PropsSI("H", "P", P, "Q", 1, "Water") - CP.PropsSI("H", "P", P, "Q", 0, "Water")


def h_water_mass(T: float, P: float) -> float:
    return CP.PropsSI("H", "T", T, "P", P, "Water")


def mu_gas(T: float, P: float) -> float:
    return CP.PropsSI("V", "T", T, "P", P, "Nitrogen")


# ---------------------------------------------------------------- CO2-rich mixtures (CPU)
_MIX = ("CO2", "N2", "O2", "Ar")


def _state(n: dict):
    comps = [c for c in _MIX if n.get(c, 0) > 0]
    AS = CP.AbstractState("HEOS", "&".join(FLUID[c] for c in comps))
    tot = sum(n[c] for c in comps)
    AS.set_mole_fractions([n[c] / tot for c in comps])
    return AS, comps, tot


def flash_tp(n: dict, T: float, P: float):
    """Two-phase flash of a dry CO2/N2/O2/Ar mixture. Returns (vapour n, liquid n, H flow W)."""
    AS, comps, tot = _state(n)
    AS.update(CP.PT_INPUTS, P, T)
    q = AS.Q()
    h = AS.hmolar() * tot
    if not 0 < q < 1:
        if AS.phase() in (CP.iphase_liquid, CP.iphase_supercritical_liquid) or (q <= 0):
            return {c: 0.0 for c in comps}, {c: n[c] for c in comps}, h
        return {c: n[c] for c in comps}, {c: 0.0 for c in comps}, h
    yv, xl = AS.mole_fractions_vapor(), AS.mole_fractions_liquid()
    return ({c: q * tot * y for c, y in zip(comps, yv)}, {c: (1 - q) * tot * x for c, x in zip(comps, xl)}, h)


def h_mix(n: dict, T: float, P: float) -> float:
    """Enthalpy flow (W) of a dry CO2-rich mixture at T, P (real-gas HEOS)."""
    if sum(n.get(c, 0) for c in _MIX) == 0:
        return 0.0
    AS, comps, tot = _state(n)
    AS.update(CP.PT_INPUTS, P, T)
    return AS.hmolar() * tot


def co2(prop: str, *args) -> float:
    return CP.PropsSI(prop, *args, "CO2")

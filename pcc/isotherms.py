"""Adsorption isotherms for 13X (CO2, N2, O2, Ar).

Pure components (fitted by tools/fit_isotherms.py to Jaschik et al. 2020):
  CO2: dual-site Langmuir   q = sum_k qs_k * b_k p / (1 + b_k p),  b_k = b0_k * exp(Q_k / (R T))
  N2, O2: single-site Langmuir, same temperature form.
Mixtures: extended Langmuir. CO2 site k competes with every inert; each inert competes with the other
inerts and with CO2 on the weak (lower-energy) CO2 site 2 only. Competing on the strong site as well would
give a CO2/N2 selectivity of ~3000 at flue gas conditions, well above IAST values reported for 13X
(order 100-500), so the weak-site form (selectivity ~200) is the conservative choice. This is a screening assumption (thermodynamically not
fully consistent, as usual for extended Langmuir with unequal saturation capacities), recorded in
basis/assumptions.yaml as A-ISO-MIX. Ar uses the O2 isotherm (A-ISO-AR).
Pressures in bar (partial), temperatures in K, loadings in mol/kg.
"""
from __future__ import annotations

import math

R = 8.314462618e-3  # kJ/mol/K


def _b(b0, Q, T):
    return b0 * math.exp(Q / (R * T))


class Isotherms:
    def __init__(self, params: dict):
        """params: thermo/isotherms_13x.yaml 'components' mapping (plain numbers)."""
        self.p = params

    def sites(self, comp, T):
        """List of (qs, b) per site for a pure component."""
        c = self.p[comp if comp in self.p else "O2"]
        return [(s["qs"], _b(s["b0"], s["Q"], T)) for s in c["sites"]]

    def pure(self, comp, T, p_bar):
        return sum(qs * b * p_bar / (1 + b * p_bar) for qs, b in self.sites(comp, T))

    def mixture(self, T, partial: dict) -> dict:
        """Extended-Langmuir loadings (mol/kg) for partial pressures (bar) of CO2, N2, O2, Ar."""
        co2 = self.sites("CO2", T)
        inert = {c: self.sites(c, T)[0] for c in partial if c != "CO2" and c in ("N2", "O2", "Ar")}
        pc = partial.get("CO2", 0.0)
        s_inert = sum(b * partial[c] for c, (qs, b) in inert.items())
        q = {}
        q["CO2"] = sum(qs * b * pc / (1 + b * pc + s_inert) for qs, b in co2)
        b2 = co2[-1][1]
        for c, (qs, b) in inert.items():
            q[c] = qs * b * partial[c] / (1 + b2 * pc + s_inert)
        for c in partial:
            q.setdefault(c, 0.0)
        return q

    def isosteric_heat(self, comp):
        """Loading-weighted mean of site energies (kJ/mol), used as heat of adsorption."""
        s = self.p[comp if comp in self.p else "O2"]["sites"]
        return sum(x["Q"] * x["qs"] for x in s) / sum(x["qs"] for x in s)

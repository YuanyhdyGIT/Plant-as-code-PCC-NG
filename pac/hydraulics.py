"""Packed-bed hydraulics shared by the design calculations and the cost sizing (Ergun 1952)."""
from __future__ import annotations

import math


def ergun_dp_per_m(u: float, rho: float, mu: float, d_m: float, eps: float, a: float = 150.0, b: float = 1.75) -> float:
    """Pressure drop per metre of bed, Pa/m (Ergun 1952, eq. 1)."""
    return a * mu * (1 - eps) ** 2 * u / (eps ** 3 * d_m ** 2) + b * rho * (1 - eps) * u ** 2 / (eps ** 3 * d_m)


def flow_area_for_dp(q_m3_s: float, v_bed_m3: float, rho: float, mu: float, d_m: float, eps: float, dp_max_pa: float, u_max: float) -> float:
    """Smallest flow area (m2) of a bed of fixed volume that keeps dP <= dp_max and u <= u_max (bisection)."""
    def dp(A):
        return ergun_dp_per_m(q_m3_s / A, rho, mu, d_m, eps) * v_bed_m3 / A
    lo, hi = 1e-3, 1e5
    for _ in range(200):
        mid = math.sqrt(lo * hi)
        lo, hi = (mid, hi) if dp(mid) > dp_max_pa else (lo, mid)
    return max(hi, q_m3_s / u_max)


def gas_viscosity(T_C: float, P_bara: float, fluid: str = "N2") -> float:
    """Dynamic viscosity, Pa.s, from CoolProp (COOLPROP)."""
    import CoolProp.CoolProp as CP
    return CP.PropsSI("V", "T", T_C + 273.15, "P", P_bara * 1e5, fluid)

"""PCC-NG steady-state process model (document PCC-SIM-001): the plant's heat and material balance.

Inputs : basis/design_basis.yaml (owner), basis/assumptions.yaml (PAC-ASSUMPTION), thermo/isotherms_13x.yaml (fit).
Outputs: a dict of streams, equipment results and plant totals that tools/build_plant.py writes as YAML.

Flows are time-averaged over the cycle, like a simulator HMB of a cyclic unit; peak rates are noted
on the equipment. The 13X VTSA uses an equilibrium "well-mixed bed" step model (blowdown and
heating/evacuation integrated in small pressure steps) with a utilisation factor for mass-transfer
and heat effects. It is a screening model, not a column (PDE) simulation.
"""
from __future__ import annotations

import dataclasses
import math
import pathlib

import numpy as np
import yaml
from scipy.optimize import brentq, fsolve

from . import thermo as th
from .isotherms import Isotherms

ROOT = pathlib.Path(__file__).resolve().parent.parent
K0 = 273.15
DRY = ("CO2", "N2", "O2", "Ar")


def _load(p):
    return yaml.safe_load((ROOT / p).read_text())


def _val(q):
    return q["value"]


@dataclasses.dataclass
class S:
    """A stream: component molar flows (mol/s), T (K), P (Pa)."""
    id: str
    service: str
    frm: dict
    to: dict
    n: dict
    T: float
    P: float
    phase: str = "vapor"          # vapor | liquid | mixed
    H: float | None = None        # enthalpy flow, W (set by the model)
    notes: list = dataclasses.field(default_factory=list)

    @property
    def total(self):
        return sum(self.n.values())

    @property
    def mass(self):  # kg/s
        return sum(v * th.MW[c] for c, v in self.n.items()) / 1000

    def y(self, c):
        return self.n.get(c, 0.0) / self.total if self.total else 0.0


def gas(n, T, P):
    return th.h_gas(n, T)


def _eq(x):
    return {"equipment": x}


def _node(x):
    return {"node": x}


class Model:
    def __init__(self):
        self.db = _load("basis/design_basis.yaml")
        self.A = {k: v["value"] for k, v in _load("basis/assumptions.yaml")["assumptions"].items()}
        self.iso = Isotherms(_load("thermo/isotherms_13x.yaml")["components"])
        self.streams: dict[str, S] = {}
        self.eq: dict[str, dict] = {}
        self.totals: dict = {}

    # ------------------------------------------------------------------ helpers
    def add(self, s: S, H=None):
        s.H = H if H is not None else (gas(s.n, s.T, s.P) if s.phase == "vapor" else s.H)
        self.streams[s.id] = s
        return s

    def e(self, tag, **kw):
        self.eq.setdefault(tag, {}).update(kw)
        return self.eq[tag]

    # ------------------------------------------------------------------ flue gas
    def flue_gas(self, co2_td):
        fg = self.db["flue_gas"]
        comp = {c: _val(v) / 100 for c, v in fg["composition_mol_percent"].items()}
        n_co2 = co2_td * 1e6 / 86400 / th.MW["CO2"]          # mol/s
        tot = n_co2 / comp["CO2"]
        n = {c: tot * x for c, x in comp.items()}
        return S("101", "Flue gas from NGCC HRSG (slipstream)", _node("N-BL-FG"), _eq("1-HX-10"), n,
                 _val(fg["temperature"]) + K0, _val(fg["pressure"]) * 1e3)

    # ------------------------------------------------------------------ 13X VTSA step model
    def _inventory(self, T, P, y):
        """mol per kg sorbent (adsorbed + void gas) for each dry component."""
        q = self.iso.mixture(T, {c: P * y[c] / 1e5 for c in DRY})
        void = self.A["A-BED-EPS"] / self.A["A-BED-RHO"] * P / (th.R * T)
        return np.array([q[c] + void * y[c] for c in DRY])

    def _desorb(self, T0, T1, P0, P1, y0, steps=60):
        """Integrate a well-mixed bed from (T0,P0,y0) to (T1,P1). Returns outflow per kg (mol by comp), end y."""
        y = np.array([y0[c] for c in DRY])
        N = self._inventory(T0, P0, dict(zip(DRY, y)))
        out = np.zeros(4)
        path = []
        for k in range(1, steps + 1):
            f = k / steps
            P = P0 * (P1 / P0) ** f
            T = T0 + (T1 - T0) * f

            def res(x):
                yn = np.abs(x[:4]); dn = x[4]
                Nn = self._inventory(T, P, dict(zip(DRY, yn)))
                return np.concatenate([Nn - (N - 0.5 * (y + yn) * dn), [yn.sum() - 1]])
            x0 = np.concatenate([y, [max(N.sum() - self._inventory(T, P, dict(zip(DRY, y))).sum(), 1e-9)]])
            sol = fsolve(res, x0, full_output=True, xtol=1e-12)
            x = sol[0]
            yn = np.abs(x[:4]); dn = x[4]
            out += 0.5 * (y + yn) * dn
            path.append((P, T, dn))
            y, N = yn, self._inventory(T, P, dict(zip(DRY, yn)))
        return out, dict(zip(DRY, y)), path

    def vtsa(self, feed: S):
        A = self.A
        Ta, Pa = A["A-ADS-T"] + K0, A["A-ADS-P"] * 1e5
        Td, Pl, Pbd = A["A-DES-T"] + K0, A["A-DES-P"] * 1e5, A["A-BD-P"] * 1e5
        yf = {c: feed.n.get(c, 0) / sum(feed.n.get(d, 0) for d in DRY) for c in DRY}
        bd, y_bd, path_bd = self._desorb(Ta, Ta, Pa, Pbd, yf)
        pr, y_end, path_pr = self._desorb(Ta, Td, Pbd, Pl, y_bd)
        u = A["A-UTIL"]
        bd, pr = bd * u, pr * u                                         # mol per kg sorbent per cycle
        removed_co2_per_kg = bd[0] + pr[0]
        n_feed_co2 = feed.n["CO2"]
        captured_co2 = n_feed_co2 * (1 - A["A-SLIP"])                     # mol/s leaving the bed as BD+product
        kg_cycled_per_s = captured_co2 / removed_co2_per_kg               # kg sorbent swung per second
        steps = A["A-STEPS"]; cycle_min = sum(steps)
        n_beds = round(cycle_min / steps[0])
        m_bed = kg_cycled_per_s * cycle_min * 60 / n_beds                 # each bed cycles once per cycle
        bd_flow = dict(zip(DRY, bd * kg_cycled_per_s))
        pr_flow = dict(zip(DRY, pr * kg_cycled_per_s))
        raff = {c: feed.n.get(c, 0) - bd_flow[c] - pr_flow[c] for c in DRY}
        # heat per kg of sorbent per cycle
        cps = A["A-SORB-CP"] + A["A-BED-METAL"] * A["A-STEEL-CP"]          # kJ/kg/K
        sens = cps * (Td - Ta)
        q_des = sum(pr[i] * self.iso.isosteric_heat(c) for i, c in enumerate(DRY))  # kJ/kg (heating step)
        q_bd = sum(bd[i] * self.iso.isosteric_heat(c) for i, c in enumerate(DRY))
        heat = (sens + q_des) * (1 + A["A-BED-LOSS"])
        loss = (sens + q_des) * A["A-BED-LOSS"]
        steam_kw = heat * kg_cycled_per_s
        cool_kw = (sens + q_des + q_bd) * kg_cycled_per_s                # sensible + heat of adsorption, to ground water
        # vacuum pump work: each increment compressed isothermally from its pressure to discharge
        Pd = A["A-VAC-DISCH"] * 1e5

        def work(path, scale):
            return sum(dn * u * th.R * T * math.log(Pd / P) for P, T, dn in path if P < Pd) * scale / A["A-VAC-EFF"] / 1000
        w_pr = work(path_pr, kg_cycled_per_s)
        w_bd = work(path_bd, kg_cycled_per_s)
        # bed geometry: feed volumetric flow through the bed(s) on ADS
        Q = feed.total * th.R * Ta / Pa                                   # m3/s
        Q_on = Q                                                          # one bed position (per train) is always on feed
        rho_g = Pa * sum(yf[c] * th.MW[c] for c in DRY) / 1000 / (th.R * Ta)
        mu = th.mu_gas(Ta, Pa); dp = A["A-BED-DP"] / 1000; eps = 0.37
        a_train_max = math.pi / 4 * A["A-BED-DMAX"] ** 2
        vol_bed = m_bed / A["A-BED-RHO"]                                  # all trains, one bed position
        area = Q_on / A["A-BED-VMAX"]
        while True:                                                       # widen until velocity and Ergun dP are within limits
            trains = max(1, math.ceil(area / a_train_max))
            D = math.ceil(math.sqrt(4 * area / trains / math.pi) * 10) / 10
            ar = trains * math.pi / 4 * D ** 2
            v = Q_on / ar
            L = vol_bed / ar
            dP = L * (150 * mu * (1 - eps) ** 2 * v / (eps ** 3 * dp ** 2) + 1.75 * rho_g * (1 - eps) * v ** 2 / (eps ** 3 * dp))
            if dP <= A["A-BED-DPMAX"] * 1e3 or area > 1e4:
                break
            area *= 1.05
        purity = pr_flow["CO2"] / sum(pr_flow.values())
        return dict(bd=bd_flow, pr=pr_flow, raff=raff, y_end=y_end, y_bd_end=y_bd, n_beds=n_beds, trains=trains,
                    m_bed=m_bed, kg_s=kg_cycled_per_s, steam_kw=steam_kw, cool_kw=cool_kw, loss_kw=loss * kg_cycled_per_s, w_pr=w_pr, w_bd=w_bd,
                    D=D, L=L, v=v, dP=dP, purity=purity, sens=sens, q_des=q_des, q_bd=q_bd,
                    wc=removed_co2_per_kg, Ta=Ta, Td=Td, Pa=Pa, Pl=Pl, Pbd=Pbd, steps=steps)

    # ------------------------------------------------------------------ whole plant
    def run(self, max_iter=40):
        A = self.A
        gw = _val(self.db["site"]["cooling_water_supply_temperature"]) + K0
        t_cw = gw + A["A-CW-APP"]
        target = _val(self.db["capacity"]["co2_captured"])                 # t/d product
        co2_td = target / (_val(self.db["capacity"]["capture_rate"]) / 100)  # first guess: flue CO2 at the minimum capture rate
        recycle = {c: 0.0 for c in DRY}
        it = 0
        for outer in range(20):
            f101 = self.flue_gas(co2_td)
            for _ in range(max_iter):
                it += 1
                self.streams.clear(); self.eq.clear()
                res = self._pass(f101, recycle, gw, t_cw)
                new = res["recycle"]
                err = max(abs(new[c] - recycle[c]) for c in DRY) / max(sum(new.values()), 1e-9)
                recycle = new
                if err < 1e-8:
                    break
            prod = self.totals["co2_product_t_d"]
            if abs(prod - target) / target < 1e-6:
                break
            co2_td *= target / prod                                          # slipstream sized so the product is the owner's 100 t/d
        self.totals["iterations"] = it
        return self

    def _pass(self, f101, recycle, gw, t_cw):
        A = self.A
        self.add(f101)
        # ---------------- area 1: booster fan position after the HRSG; DCC; condensate
        # HRSG duty is fixed by steam demand, which needs areas 2-3 first: compute those on a provisional basis
        # (gas side of areas 2-3 does not depend on HRSG outlet temperature, because the DCC fixes 30 degC).
        P_fan_in = f101.P - 1.5e3                                          # HRSG gas-side dP 1.5 kPa (in A-FAN-DP budget)
        P_fan_out = P_fan_in + A["A-FAN-DP"] * 1e3
        P_dcc_out = P_fan_out - A["A-DP-DCC"] * 1e3
        T_dcc = gw + A["A-DCC-APP"]
        x_sat = th.psat_water(T_dcc) / P_dcc_out
        dry_n = {c: f101.n[c] for c in DRY}
        n_h2o_sat = sum(dry_n.values()) * x_sat / (1 - x_sat)
        s104_n = {**dry_n, "H2O": n_h2o_sat}
        cond = f101.n["H2O"] - n_h2o_sat
        # ---------------- area 2: 3A dryer
        P_dry_out = P_dcc_out - A["A-DP-DRY"] * 1e3
        h2o_out = sum(dry_n.values()) * A["A-DRY-OUT"] * 1e-6
        water_removed = n_h2o_sat - h2o_out                                # mol/s
        w_kg_h = water_removed * th.MW["H2O"] / 1000 * 3600
        # adsorption heat leaves with the dry gas (time average)
        q_ads_dry = w_kg_h / 3600 * A["A-DRY-DH"]                         # kW
        s201_n = {**dry_n, "H2O": h2o_out}
        h104 = gas(s104_n, T_dcc, P_dcc_out)
        T201 = brentq(lambda T: gas(s201_n, T, P_dry_out) - (h104 + q_ads_dry * 1e3), T_dcc, T_dcc + 300)
        # regeneration: sorbent and steel heated 30 -> regen T once per adsorption cycle
        m3a = w_kg_h * A["A-DRY-CYCLE"] / A["A-DRY-CAP"]                  # kg per bed
        Treg = A["A-DRY-TREG"] + K0
        sens_dry = m3a * (A["A-SORB-CP"] + A["A-DRY-METAL"] * A["A-STEEL-CP"]) * (Treg - T_dcc) / (A["A-DRY-CYCLE"] * 3600)  # kW avg
        regen_need = (q_ads_dry + sens_dry) * (1 + A["A-DRY-LOSS"])          # kW average
        # ---------------- area 3: 13X VTSA (feed = cooled dry gas + CPU recycle)
        Ta, Pa = A["A-ADS-T"] + K0, A["A-ADS-P"] * 1e5
        s202_n = dict(s201_n)
        feed_n = {c: s202_n.get(c, 0) + recycle.get(c, 0) for c in DRY}
        feed_n["H2O"] = s202_n["H2O"]
        feed = S("301", "13X feed (dry flue gas + CPU recycle)", _node("N-13X-FEED"), _eq("3-V-10"), feed_n, Ta, Pa)
        v = self.vtsa(feed)
        # 3A regeneration: closed gas loop (heater -> bed -> cooler/condenser -> blower), loop gas N2-rich
        Treg_out = A["A-DRY-TOUT"] + K0                                     # time-average bed exit temperature
        loop_y = {c: v["raff"][c] / sum(v["raff"].values()) for c in DRY}
        Ploop = 1.10e5
        x_loop = th.psat_water(T_dcc) / Ploop                               # loop gas leaves the condenser saturated
        def loop_n(nt):
            d = {c: nt * (1 - x_loop) * loop_y[c] for c in DRY}; d["H2O"] = nt * x_loop; return d
        unit = loop_n(1.0)
        q_per_mol = (gas(unit, Treg, Ploop) - gas(unit, Treg_out, Ploop)) / 1e3
        regen_n = loop_n(regen_need / q_per_mol)
        heater_kw = (gas(regen_n, Treg, Ploop) - gas(regen_n, T_dcc, Ploop)) / 1e3
        stack_raff = dict(v["raff"])
        hp_steam_kw = heater_kw
        lp_steam_kw = v["steam_kw"]
        self.totals["regen_loop"] = regen_n
        # ---------------- area 1 again: HRSG sized for HP + LP steam demand
        Php = (A["A-HRSG-HP"] + 1.01325) * 1e5; Plp = (A["A-HRSG-LP"] + 1.01325) * 1e5
        Tsh, Tsl = th.tsat_water(Php), th.tsat_water(Plp)
        Tbfw = A["A-HRSG-BFW"] + K0
        h_bfw = th.h_water_mass(Tbfw, Php)
        lat_hp = th.steam_latent(Php); lat_lp = th.steam_latent(Plp)
        m_hp = hp_steam_kw * 1e3 / lat_hp                                  # kg/s, condensing duty = steam demand
        m_lp = lp_steam_kw * 1e3 / lat_lp
        q_hp_evap = hp_steam_kw; q_lp_evap = lp_steam_kw
        q_eco = (m_hp * (th.h_water_mass(Tsh - 1e-3, Php) - h_bfw) + m_lp * (th.h_water_mass(Tsl - 1e-3, Plp) - th.h_water_mass(Tbfw, Plp))) / 1e3
        H101 = f101.H

        def T_after(q_kw):
            return brentq(lambda T: H101 - gas(f101.n, T, f101.P) - q_kw * 1e3, 250, f101.T + 1e-6)
        q_hrsg = q_hp_evap + q_lp_evap + q_eco
        q_max = (H101 - gas(f101.n, A["A-HRSG-STACK"] + K0, f101.P)) / 1e3
        # feasibility by section: HP evaporator, then LP evaporator, then economizer
        lim_hp = (H101 - gas(f101.n, Tsh + A["A-HRSG-PINCH"], f101.P)) / 1e3
        lim_lp = (H101 - gas(f101.n, Tsl + A["A-HRSG-PINCH"], f101.P)) / 1e3
        q_supplied = min(q_hrsg, q_max)
        T102 = T_after(q_supplied)
        s102 = self.add(S("102", "Flue gas from waste heat steam generator", _eq("1-HX-10"), _eq("1-B-10"), dict(f101.n), T102, P_fan_in))
        self.e("1-HX-10", service="Waste heat steam generator (HP + LP steam from flue gas)", type="heat_exchanger", area=1,
               duty_kw=q_supplied, duty_required_kw=q_hrsg, duty_max_kw=q_max, hp_steam_kg_h=m_hp * 3600, lp_steam_kg_h=m_lp * 3600,
               hp_steam_barg=A["A-HRSG-HP"], lp_steam_barg=A["A-HRSG-LP"], q_hp_evap_kw=q_hp_evap, q_lp_evap_kw=q_lp_evap, q_eco_kw=q_eco,
               lim_hp_kw=lim_hp, lim_lp_kw=lim_lp, t_sat_hp=Tsh - K0, t_sat_lp=Tsl - K0, ins=["101"], outs=["102"])
        # fan
        k = 1 / (1 - th.R / th.cp_gas(f101.n, T102))
        T103 = T102 * (1 + ((P_fan_out / P_fan_in) ** ((k - 1) / k) - 1) / A["A-FAN-EFF"])
        s103 = self.add(S("103", "Flue gas to direct contact cooler", _eq("1-B-10"), _eq("1-C-20"), dict(f101.n), T103, P_fan_out))
        fan_kw = (s103.H - s102.H) / 1e3
        self.e("1-B-10", service="Flue gas booster fan", type="fan", area=1, power_kw=fan_kw, dp_kpa=A["A-FAN-DP"], ins=["102"], outs=["103"])
        s104 = self.add(S("104", "Saturated flue gas to 3A dryer", _eq("1-C-20"), _eq("2-V-10"), s104_n, T_dcc, P_dcc_out))
        s105 = self.add(S("105", "DCC net condensate to drain", _eq("1-C-20"), _node("N-DRAIN"), {"H2O": cond}, T_dcc, P_dcc_out, "liquid",
                          H=cond * th.h_water_liq(T_dcc)))
        q_dcc = (s103.H - s104.H - s105.H) / 1e3
        loop_m = q_dcc / (4.18 * 15)                                       # kg/s circulating water, 15 K loop rise
        self.e("1-C-20", service="Direct contact cooler (DCC)", type="column", area=1, duty_kw=q_dcc, ins=["103"], outs=["104", "105"],
               circulation_m3_h=loop_m * 3.6)
        self.e("1-P-21", service="DCC water circulation pump", type="pump", area=1, power_kw=loop_m * 3e5 / 1000 / 0.7 / 1000,
               flow_m3_h=loop_m * 3.6, head_bar=3.0)
        self.e("1-HX-21", service="DCC water cooler (ground water)", type="heat_exchanger", area=1, duty_kw=q_dcc, utility="ground water")
        # ---------------- area 2 streams
        s201 = self.add(S("201", "Dry gas from 3A dryer (warm from heat of adsorption)", _eq("2-V-10"), _eq("2-HX-12"), s201_n, T201, P_dry_out))
        P202 = P_dry_out - 2e3
        s202 = self.add(S("202", "Cooled dry gas to 13X", _eq("2-HX-12"), _node("N-13X-FEED"), s202_n, Ta, P202))
        self.e("2-HX-12", service="Dry gas cooler (ground water)", type="heat_exchanger", area=2, duty_kw=(s201.H - s202.H) / 1e3,
               utility="ground water", ins=["201"], outs=["202"])
        s203 = self.add(S("203", "3A regeneration loop gas to heater", _eq("2-B-14"), _eq("2-HX-11"), dict(regen_n), T_dcc + 3, Ploop + 5e3))
        s204 = self.add(S("204", "Hot regeneration gas to 3A bed", _eq("2-HX-11"), _eq("2-V-10"), dict(regen_n), Treg, Ploop + 3e3))
        self.e("2-HX-11", service="3A regeneration gas heater (HP steam)", type="heat_exchanger", area=2, duty_kw=(s204.H - s203.H) / 1e3,
               utility="HP steam", ins=["203"], outs=["204"])
        hp_steam_kw = (s204.H - s203.H) / 1e3
        wet = dict(regen_n); wet["H2O"] = regen_n["H2O"] + water_removed
        loss_kw = (q_ads_dry + sens_dry) * A["A-DRY-LOSS"]
        H205 = s204.H + s104.H - s201.H - loss_kw * 1e3
        T205 = brentq(lambda T: gas(wet, T, Ploop) - H205, 250, 700)
        s205 = self.add(S("205", "Wet regeneration gas to loop cooler", _eq("2-V-10"), _eq("2-HX-13"), wet, T205, Ploop))
        s206 = self.add(S("206", "Regeneration loop condensate to drain", _eq("2-HX-13"), _node("N-DRAIN"), {"H2O": water_removed}, T_dcc, Ploop, "liquid",
                          H=water_removed * th.h_water_liq(T_dcc)))
        s207 = self.add(S("207", "Cooled loop gas to regeneration blower", _eq("2-HX-13"), _eq("2-B-14"), dict(regen_n), T_dcc, Ploop - 2e3))
        self.e("2-HX-13", service="Regeneration loop cooler / condenser (ground water)", type="heat_exchanger", area=2,
               duty_kw=(s205.H - s206.H - s207.H) / 1e3, utility="ground water", ins=["205"], outs=["206", "207"])
        self.e("2-B-14", service="Regeneration loop blower", type="fan", area=2, power_kw=(s203.H - s207.H) / 1e3, ins=["207"], outs=["203"])
        self.e("2-V-10", service="3A flue gas dryers (2 beds, TSA)", type="adsorber", area=2, beds=2, sorbent="zeolite 3A",
               sorbent_per_bed_kg=m3a, water_removed_kg_h=w_kg_h, adsorption_heat_kw=q_ads_dry, sensible_kw=sens_dry,
               regen_need_kw=regen_need, heat_loss_kw=loss_kw, regen_T_C=Treg - K0, cycle_h=A["A-DRY-CYCLE"],
               outlet_h2o_ppmv=A["A-DRY-OUT"], regen_loop_kmol_h=sum(regen_n.values()) * 3.6, ins=["104", "204"], outs=["201", "205"])
        # ---------------- area 3 streams
        s301 = self.add(feed)
        self.e("N-13X-FEED", ins=["202", "406"], outs=["301"])
        raff_out = dict(v["raff"])
        s302 = self.add(S("302", "13X raffinate (CO2-lean) to stack", _eq("3-V-10"), _node("N-STACK"), dict(raff_out), Ta, Pa - v["dP"]))
        T_bd = Ta
        s304 = self.add(S("304", "Blowdown gas (CO2-lean) to blowdown vacuum pump", _eq("3-V-10"), _eq("3-K-21"), dict(v["bd"]), T_bd, v["Pbd"]))
        Tvac = Ta + 15
        s306 = self.add(S("306", "Blowdown gas to stack", _eq("3-K-21"), _node("N-STACK"), dict(v["bd"]), Tvac, A["A-VAC-DISCH"] * 1e5))
        prod_n = dict(v["pr"]); prod_n["H2O"] = feed_n["H2O"]                 # trace water passes 13X to product (A)
        T305 = (Ta + v["Td"]) / 2
        s305 = self.add(S("305", "CO2 product gas to vacuum pump", _eq("3-V-10"), _eq("3-K-20"), prod_n, T305, v["Pl"]))
        s307 = self.add(S("307", "CO2 product from vacuum pump", _eq("3-K-20"), _eq("3-HX-22"), dict(prod_n), T305 + 15, A["A-VAC-DISCH"] * 1e5))
        s308 = self.add(S("308", "Cooled CO2 product to compressor", _eq("3-HX-22"), _eq("4-K-10"), dict(prod_n), t_cw, A["A-VAC-DISCH"] * 1e5 - 5e3))
        bed_heat = (s301.H - s302.H - s304.H - s305.H) / 1e3                 # net heat into beds from steam minus cooling
        self.e("3-V-10", service="13X VTSA adsorbers", type="adsorber", area=3, sorbent="zeolite 13X", beds=v["n_beds"], trains=v["trains"],
               sorbent_per_bed_kg=v["m_bed"] / v["trains"], diameter_m=v["D"], bed_depth_m=v["L"], velocity_m_s=v["v"], dp_kpa=v["dP"] / 1e3,
               steam_kw=v["steam_kw"], cooling_kw=v["cool_kw"], heat_loss_kw=v["loss_kw"], net_heat_kw=bed_heat, working_capacity_mol_kg=v["wc"],
               product_purity=v["purity"], steps_min=v["steps"], T_ads_C=v["Ta"] - K0, T_des_C=v["Td"] - K0,
               P_ads_bar=v["Pa"] / 1e5, P_bd_bar=v["Pbd"] / 1e5, P_des_bar=v["Pl"] / 1e5, sens_kj_kg=v["sens"], q_des_kj_kg=v["q_des"],
               ins=["301"], outs=["302", "304", "305"])
        self.e("3-K-20", service="Product vacuum pump", type="vacuum_pump", area=3, power_kw=v["w_pr"], ins=["305"], outs=["307"],
               seal_heat_kw=v["w_pr"] - (s307.H - s305.H) / 1e3,
               suction_bar=v["Pl"] / 1e5, discharge_bar=A["A-VAC-DISCH"])
        self.e("3-K-21", service="Blowdown vacuum pump", type="vacuum_pump", area=3, power_kw=v["w_bd"], ins=["304"], outs=["306"],
               seal_heat_kw=v["w_bd"] - (s306.H - s304.H) / 1e3,
               suction_bar=v["Pbd"] / 1e5, discharge_bar=A["A-VAC-DISCH"])
        # vacuum pump heat of compression leaves in the cooling of its sealing fluid / aftercooler; streams carry +15 K
        self.e("3-HX-22", service="Vacuum pump aftercooler (ground water)", type="heat_exchanger", area=3, duty_kw=(s307.H - s308.H) / 1e3,
               utility="ground water", ins=["307"], outs=["308"])
        # ---------------- area 4: compression, guard dryer, cold box, flash, stripper, pump
        Pc = A["A-CPU-P"] * 1e5
        nst = A["A-COMP-STAGES"]; r = (Pc / s308.P) ** (1 / nst)
        n = dict(prod_n); T = s308.T; P = s308.P; W = 0.0; ic = 0.0
        for i in range(nst):
            k = 1 / (1 - th.R / th.cp_gas(n, T))
            T2 = T * r ** ((k - 1) / (k * A["A-COMP-EFF"]))
            W += (gas(n, T2, P) - gas(n, T, P)) / 1e3
            ic += (gas(n, T2, P) - gas(n, t_cw, P)) / 1e3
            T, P = t_cw, P * r
        H401 = th.h_mix({c: n[c] for c in DRY}, t_cw, Pc) + n["H2O"] * th.h_ig("H2O", t_cw)
        s401 = self.add(S("401", "Compressed CO2 to guard dryer", _eq("4-K-10"), _eq("4-V-15"), dict(n), t_cw, Pc), H=H401)
        ic = W - (s401.H - s308.H) / 1e3                                  # intercoolers close the balance (real-gas outlet)
        self.e("4-K-10", service="CO2 compressor (4 stages, intercooled)", type="compressor", area=4, power_kw=W, intercooler_kw=ic,
               stages=nst, ratio_per_stage=r, ins=["308"], outs=["401"])
        dry4 = {c: n[c] for c in DRY}; h2o_left = sum(dry4.values()) * 1e-6
        s411 = self.add(S("411", "Guard dryer water to drain", _eq("4-V-15"), _node("N-DRAIN"), {"H2O": n["H2O"] - h2o_left}, t_cw, 1.05e5, "liquid",
                          H=(n["H2O"] - h2o_left) * th.h_water_liq(t_cw)))
        s412_n = {**dry4, "H2O": h2o_left}
        s412 = self.add(S("412", "Dry CO2 to cold box", _eq("4-V-15"), _eq("4-HX-20"), s412_n, t_cw, Pc - 0.3e5), H=0.0)
        # guard dryer: water as adsorbed liquid-equivalent; regeneration electric (small); duty balance closes via 411
        self.e("4-V-15", service="CO2 guard dryer (molecular sieve, 1 ppmv)", type="adsorber", area=4, ins=["401"], outs=["411", "412"],
               regen_kw=(n["H2O"] * th.MW["H2O"] / 1000) * 3800 * 1.5)
        # real-gas enthalpies in the CPU (H2O trace carried as ideal gas)
        Pcb = Pc - 0.3e5
        H412 = th.h_mix(dry4, t_cw, Pcb) + h2o_left * th.h_ig("H2O", t_cw)
        s412.H = H412
        self.eq["4-V-15"]["adsorption_heat_kw"] = (s401.H - s411.H - s412.H) / 1e3     # closing: heat of water adsorption
        Tcold = A["A-CPU-T"] + K0
        vap, liq, H402 = th.flash_tp(dry4, Tcold, Pcb - 0.2e5)
        H402 += h2o_left * th.h_ig("H2O", Tcold)
        s402 = self.add(S("402", "Chilled CO2 (two-phase) to flash drum", _eq("4-HX-20"), _eq("4-D-30"), {**dry4, "H2O": h2o_left}, Tcold, Pcb - 0.2e5, "mixed"), H=H402)
        Pf = Pcb - 0.2e5
        s403 = self.add(S("403", "Flash vapour (inerts + CO2)", _eq("4-D-30"), _eq("4-HX-20"), dict(vap), Tcold, Pf, "vapor"), H=th.h_mix(vap, Tcold, Pf))
        liq_n = {**liq, "H2O": h2o_left}
        H404 = th.h_mix(liq, Tcold, Pf) + h2o_left * th.h_ig("H2O", Tcold)
        s404 = self.add(S("404", "Flash liquid to stripper", _eq("4-D-30"), _eq("4-C-31"), liq_n, Tcold, Pf, "liquid"), H=H404)
        # stripper: bottoms to product spec, overhead takes the rest at A-STRIP-YCO2
        spec = {"O2": 5e-6, "N2": 10e-6, "Ar": 10e-6}                       # bottoms, half the NETL O2 limit (A)
        inert_l = sum(liq[c] for c in ("N2", "O2", "Ar"))
        k = self.A["A-STRIP-YCO2"] / (1 - self.A["A-STRIP-YCO2"])         # overhead CO2 per mol of overhead inerts
        btm_co2 = (liq["CO2"] - inert_l * k) / (1 - sum(spec.values()) * k)  # bottoms keep spec-level inerts
        btm = {"CO2": btm_co2, **{c: btm_co2 * spec[c] for c in spec}}
        ovh = {c: liq[c] - btm[c] for c in DRY}
        Pst = Pf
        Tb = th.co2("T", "P", Pst, "Q", 0)
        s407 = self.add(S("407", "Stripper overhead (recycled)", _eq("4-C-31"), _eq("4-HX-20"), dict(ovh), Tcold, Pst), H=th.h_mix(ovh, Tcold, Pst))
        H408 = th.h_mix(btm, Tb - 0.05, Pst) + h2o_left * th.h_ig("H2O", Tb)
        s408 = self.add(S("408", "Liquid CO2 from stripper", _eq("4-C-31"), _eq("4-P-40"), {**btm, "H2O": h2o_left}, Tb - 0.05, Pst, "liquid"), H=H408)
        q_reb = (s407.H + s408.H - s404.H) / 1e3
        self.e("4-C-31", service="CO2 stripper (O2/N2/Ar removal)", type="column", area=4, reboiler_kw=q_reb, ins=["404"], outs=["407", "408"])
        # pump to 150 bar(a)
        Pbl = _val(self.db["product"]["pressure"]) * 1e5                 # delivery pressure at the battery limit
        Pp = Pbl + 0.5e5                                                   # pump discharge covers the cold-box pressure drop
        mt = sum(btm.values()); mkg = sum(btm[c] * th.MW[c] for c in btm) / 1000
        rho = th.co2("D", "P", Pst, "Q", 0)
        wp = mkg * (Pp - Pst) / rho / A["A-PUMP-EFF"] / 1e3
        h409 = th.co2("Hmolar", "T", Tb - 0.05, "P", Pst) + wp * 1e3 / mt
        T409 = th.co2("T", "P", Pp, "Hmolar", h409)
        s409 = self.add(S("409", "Liquid CO2 at 150 bar to cold box", _eq("4-P-40"), _eq("4-HX-20"), {**btm, "H2O": h2o_left}, T409, Pp, "liquid"),
                        H=s408.H + wp * 1e3)
        self.e("4-P-40", service="CO2 product pump", type="pump", area=4, power_kw=wp, ins=["408"], outs=["409"],
               flow_m3_h=mkg / rho * 3600, discharge_bar=Pp / 1e5)
        Tprod = _val(self.db["product"]["temperature_max"]) + K0 - 5              # 20 degC, warmed against CPU feed
        s410 = self.add(S("410", "Liquid CO2 product to pipeline", _eq("4-HX-20"), _node("N-BL-CO2"), {**btm, "H2O": h2o_left}, Tprod, Pbl, "liquid"),
                        H=s409.H + mt * (th.co2("Hmolar", "T", Tprod, "P", Pbl) - th.co2("Hmolar", "T", T409, "P", Pp)))
        # vent: flash vapour + stripper overhead warmed in cold box, let down to 13X feed pressure
        vent = {c: vap[c] + ovh[c] for c in DRY}
        Tvw = t_cw - 5
        H405 = th.h_mix(vent, Tvw, Pf - 0.3e5)
        s405 = self.add(S("405", "Warmed CPU vent to let-down valve", _eq("4-HX-20"), _node("N-CPU-LETDOWN"), dict(vent), Tvw, Pf - 0.3e5), H=H405)
        h_mix_cold = s403.H + s407.H
        # isenthalpic let-down to 13X feed pressure (real-gas HEOS on both sides)
        T406 = brentq(lambda T: th.h_mix(vent, T, Pa + 2e3) - H405, 220, 400)
        s406 = self.add(S("406", "CPU vent recycled to 13X feed", _node("N-CPU-LETDOWN"), _node("N-13X-FEED"), dict(vent), T406, Pa + 2e3), H=H405)
        q_feed = (s412.H - s402.H) / 1e3
        q_cold = (s405.H - h_mix_cold + s410.H - s409.H) / 1e3
        q_ref = q_feed - q_cold
        self.e("4-HX-20", service="CPU cold box (multi-stream exchanger)", type="heat_exchanger", area=4, duty_kw=q_feed, recovered_kw=q_cold,
               refrigeration_kw=q_ref, ins=["412", "409", "403", "407"], outs=["402", "410", "405"])
        self.e("N-CPU-LETDOWN", ins=["405"], outs=["406"])
        self.e("4-D-30", service="CPU flash drum", type="vessel", area=4, ins=["402"], outs=["403", "404"])
        ref_w = max(q_ref, 0) / A["A-REF-COP"]
        self.e("4-PKG-50", service="Refrigeration package (-35 degC)", type="package", area=4, refrigeration_kw=q_ref, power_kw=ref_w,
               condenser_kw=max(q_ref, 0) + ref_w)
        # ---------------- utilities and totals
        gw_users = {"1-HX-21": q_dcc, "2-HX-12": self.eq["2-HX-12"]["duty_kw"], "2-HX-13": self.eq["2-HX-13"]["duty_kw"], "3-V-10": v["cool_kw"], "3-HX-22": self.eq["3-HX-22"]["duty_kw"],
                    "4-K-10": ic, "4-PKG-50": max(q_ref, 0) + ref_w, "3-K-20/21": v["w_pr"] + v["w_bd"]}
        q_gw = sum(gw_users.values())
        gw_m3h = q_gw / (4.18 * A["A-GW-RISE"]) * 3.6
        power = {t: e["power_kw"] for t, e in self.eq.items() if "power_kw" in e}
        power["4-V-15 regen"] = self.eq["4-V-15"]["regen_kw"]
        co2_prod_kg_h = s410.n["CO2"] * th.MW["CO2"] / 1000 * 3600
        co2_flue_kg_h = f101.n["CO2"] * th.MW["CO2"] / 1000 * 3600
        y_prod = {c: s410.n[c] / s410.total for c in s410.n}
        self.totals.update(dry_gas_feed_kmol_h=sum(s202_n.values()) * 3.6,
            co2_flue_t_d=co2_flue_kg_h * 24 / 1000, co2_product_t_d=co2_prod_kg_h * 24 / 1000,
            capture_rate=co2_prod_kg_h / co2_flue_kg_h, vtsa_purity=v["purity"],
            product_mol_frac=y_prod, lp_steam_kw=lp_steam_kw, hp_steam_kw=hp_steam_kw,
            hrsg_required_kw=q_hrsg, hrsg_max_kw=q_max, lim_hp_kw=lim_hp, lim_lp_kw=lim_lp,
            q_hp_evap_kw=q_hp_evap, q_lp_evap_kw=q_lp_evap, q_eco_kw=q_eco,
            ground_water_kw=q_gw, ground_water_m3_h=gw_m3h, ground_water_users=gw_users, power_kw=power,
            power_total_kw=sum(power.values()), recycle_co2_kmol_h=sum([recycle.get("CO2", 0)]) * 3.6,
            specific_heat_gj_t=(lp_steam_kw + hp_steam_kw) * 3600 / 1e6 / (co2_prod_kg_h / 1000),
            specific_power_kwh_t=sum(power.values()) / (co2_prod_kg_h / 1000),
            water_condensed_kg_h=cond * th.MW["H2O"] * 3.6, water_dryer_kg_h=w_kg_h,
        )
        return {"recycle": vent}


def run():
    return Model().run()

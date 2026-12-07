"""Plant-level tests: the model loads, stays traceable and balanced, and the rule checks run."""
import pathlib
import subprocess
import sys

import pytest

from pac import model
from pac.checks import run_all

ROOT = pathlib.Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def plant():
    return model.load()


@pytest.fixture(scope="module")
def findings(plant):
    return run_all(plant)


def errors(findings, check):
    return [f for f in findings if f.check == check and f.severity == "error"]


@pytest.mark.parametrize("check", ["check_schema", "check_source_refs", "check_stream_endpoints", "check_requirement_links",
                                   "check_model_in_sync", "check_mass_balance", "check_component_balance"])
def test_integrity(findings, check):
    assert not errors(findings, check), errors(findings, check)


def test_energy_balance_closes(findings):
    assert not [f for f in findings if f.check == "check_energy_balance" and f.severity != "info"]


@pytest.mark.parametrize("check", ["check_product_rate", "check_capture_rate", "check_product_conditions", "check_product_spec",
                                   "check_cycle_schedule", "check_water_removal", "check_cooling_approach", "check_bed_hydraulics"])
def test_owner_requirements(findings, check):
    assert not errors(findings, check), errors(findings, check)


def test_every_requirement_has_a_check(plant):
    assert all(r.get("verified_by") for r in plant.requirements.values())


def test_every_number_is_traced(plant):
    for key, obj in [*plant.equipment.items(), *plant.streams.items()]:
        for path, q in model.walk_quantities(obj):
            assert q.get("unit") is not None or "text" in q, (key, path)


def test_known_open_finding_waste_heat(findings):
    """REQ-HEAT-001 fails on the current basis; this test documents it until the owner chooses a fix."""
    assert errors(findings, "check_waste_heat")


def test_trace_cli():
    out = subprocess.run([sys.executable, "-m", "pac", "trace", "REQ-CAP-002"], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0 and "check_capture_rate" in out.stdout


def test_isotherm_fit_quality():
    import yaml
    fit = yaml.safe_load((ROOT / "thermo" / "isotherms_13x.yaml").read_text())
    assert fit["components"]["CO2"]["fit"]["rms_relative_error"] < 0.05


def test_cost_estimate_covers_every_item(plant):
    from pac import costing
    c = costing.estimate(plant)
    assert {r["tag"] for r in c["equipment"]} == set(plant.equipment)
    assert c["low"] < c["tpc"] < c["high"] and c["cost_of_capture"] > 0


def test_fresh_model_run_matches_committed_plant(plant):
    """Re-run the process model and compare with the committed totals and streams."""
    from pcc import sim
    m = sim.run()
    assert abs(m.totals["power_total_kw"] - plant.plant["totals"]["power_total"]["value"]) < 1e-3
    for sid, s in m.streams.items():
        assert abs(s.total * 3.6 - plant.streams[sid]["conditions"]["molar_flow"]["value"]) < 1e-4, sid


def test_hand_edit_of_generated_plant_is_caught(tmp_path):
    import shutil
    from pac.checks import check_model_in_sync
    root = tmp_path / "p"
    shutil.copytree(ROOT, root, ignore=shutil.ignore_patterns(".git", "dexpi"))
    f = root / "plant.yaml"
    f.write_text(f.read_text().replace("power_total:", "power_total:  ", 1))
    assert any(x.severity == "error" for x in check_model_in_sync(model.load(root)))


def test_stripper_overhead_has_assumed_co2_fraction(plant):
    y = plant.streams["407"]["composition"]["components"]["CO2"]
    assert abs(y - 100 * plant.A("A-STRIP-YCO2")) < 0.5


def test_class3_and_class2_cover_every_item(plant):
    from pac import costing
    c3, c2 = costing.class3(plant), costing.class2(plant)
    assert {r["tag"] for r in c3["equipment"]} == set(plant.equipment)
    assert {r["tag"] for r in c2["equipment"]} == set(plant.equipment)
    assert all(r["cost"] > 0 for r in c3["equipment"] + c2["equipment"])
    assert c3["low"] < c3["tpc"] < c3["high"] and c2["low"] < c2["tpc"] < c2["high"]


def test_class3_references_cite_registered_documents(plant):
    import yaml
    c3 = yaml.safe_load((ROOT / "costing" / "class3_references.yaml").read_text())
    c2 = yaml.safe_load((ROOT / "costing" / "class2_quotes.yaml").read_text())
    refs = [r["source"] for r in c3["references"].values()] + c3["cepci_source"] + list(c2["material_price_sources"].values())
    for s in refs:
        assert s.split("#")[0] in plant.documents, s


def test_class3_scaling_rules():
    from pac.costing import scaled_cost
    c3 = {"exponent": 0.6, "min_ratio": 0.1}
    ref = {"form": "offset", "a": 0, "b": 100, "n": 1, "s_ref": 10, "s_max": 100}
    assert scaled_cost(ref, 50, c3)["c"] == 5000                                   # in range: as published
    assert abs(scaled_cost(ref, 5, c3)["c"] - 1000 * 0.5 ** 0.6) < 1e-6            # below: six-tenths rule
    assert abs(scaled_cost(ref, 0.1, c3)["c"] - 1000 * 0.1 ** 0.6) < 1e-6          # floored at min_ratio
    r = scaled_cost(ref, 250, c3)
    assert r["units"] == 3 and abs(r["c"] - 25000) < 1e-6                          # above: parallel units


def test_class2_quote_replaces_start_value(plant):
    from pac import costing
    base = costing.class2(plant)
    q = costing.class2(plant, quotes={"4-K-10": {"usd": 1234567}})
    row = next(r for r in q["equipment"] if r["tag"] == "4-K-10")
    assert row["cost"] == 1234567 and row["basis"] == "quote" and q["quoted"] == 1
    assert q["E"] != base["E"]


def test_vessel_shell_mass_matches_hand_calc():
    from pac.costing import vessel_shell
    g = {"density_kg_m3": 7850, "allowable_stress_mpa": 138, "joint_efficiency": 0.85, "corrosion_allowance_mm": 3.0,
         "head_area_factor": 1.09, "nozzle_support_allowance": 0.0, "min_wall_mm": [[99, 1]], "vacuum_stiffening_allowance": 0.0}
    r = vessel_shell(1.0, 3.0, 10.0, g)
    t = 1.0 * 500 / (138 * 0.85 - 0.6) + 3.0       # 10 barg = 1 MPa, hoop thickness + CA
    shell = 7850 * 3.14159265 * (1 + t / 1000) * t / 1000 * 3.0
    heads = 7850 * 2 * 1.09 * (1 + 2 * t / 1000) ** 2 * t / 1000
    assert abs(r["mass_kg"] - (shell + heads)) / (shell + heads) < 1e-6


def test_generated_reports_are_current():
    """docs/ cost reports and design summary equal what the tools write now (run the tools to refresh)."""
    import subprocess
    import sys as _s
    before = {f: (ROOT / "docs" / f).read_text() for f in ("cost-estimate.md", "cost-estimate-class3.md", "cost-estimate-class2.md", "design-summary.md", "design-calcs.md")}
    for tool in ("cost_report.py", "cost_report_classes.py", "design_summary.py"):
        subprocess.run([_s.executable, str(ROOT / "tools" / tool)], check=True, capture_output=True)
    subprocess.run([_s.executable, "-m", "pac", "calcs"], check=True, capture_output=True, cwd=ROOT)
    for f, txt in before.items():
        assert (ROOT / "docs" / f).read_text() == txt, f"{f} is stale: run tools/{f}"


def test_design_calcs_cover_every_hx_adsorber_column(plant):
    from pac import calcs
    recs = calcs.run_all(plant)
    want = {t for t, e in plant.equipment.items() if e["type"] in ("heat_exchanger", "adsorber", "column", "reactor")}
    assert {c.tag for c in recs} == want
    for c in recs:
        for name, v, unit, src in c.inputs:
            assert src and src.split("#")[0] in plant.documents, (c.tag, name, src)
        assert not [f for f in c.findings if f[0] == "error"], (c.tag, c.findings)


def test_ergun_matches_hand_calc():
    from pac.hydraulics import ergun_dp_per_m
    # air-like gas, 2 mm beads, e 0.37, u 0.4 m/s
    mu, rho, d, e, u = 1.8e-5, 1.2, 0.002, 0.37, 0.4
    hand = 150 * mu * (1 - e) ** 2 * u / (e ** 3 * d ** 2) + 1.75 * rho * (1 - e) * u ** 2 / (e ** 3 * d)
    assert abs(ergun_dp_per_m(u, rho, mu, d, e) - hand) < 1e-9


def test_3a_dryer_hydraulics_within_limit(plant):
    from pac import calcs
    c = next(x for x in calcs.run_all(plant) if x.tag == "2-V-10")
    assert c.results["pressure drop"][0] <= 5.0 * 1.01 and c.results["velocity"][0] <= 0.5


def test_pfd_connects_every_stream_and_item(plant):
    import re
    import shutil
    if not shutil.which("dot"):
        pytest.skip("Graphviz not installed")
    from pac import pfd
    src = pfd.build_dot(plant)
    for tag in plant.equipment:
        assert f'"{tag}" [' in src, tag
    for sid in plant.streams:
        assert f'"S{sid}" [' in src, sid                       # stream number diamond on the line
    for m in re.finditer(r'" -> "[^"]+" \[.*?pos="([^"]+)"', src):   # every line is orthogonal (owner, 2026-12-06)
        pts = [tuple(map(float, t.split(","))) for t in m.group(1).split() if not t.startswith("e,")]
        for a, b in zip(pts, pts[1:]):
            assert abs(a[0] - b[0]) < 0.05 or abs(a[1] - b[1]) < 0.05, m.group(0)[:80]
    def strip(t):   # compare content, not Graphviz coordinates (they vary with the Graphviz version)
        t = re.sub(r'(pos|lp|xlp|bb)="[^"]*"', "", t)
        t = re.sub(r"(width|height)=[0-9.]+", "", t)
        return sorted(t.splitlines())
    assert strip(src) == strip((ROOT / "docs" / "pfd" / "summary-pfd.dot").read_text()), "run python -m pac pfd"


def test_heater_tags_rule(plant):
    """REQ-EQP-001: electric heaters are HT sized in kW electric; other exchangers stay HX in kWth."""
    import copy

    from pac.checks import check_heater_tags
    from pac.units import size_unit
    assert size_unit("duty_kw") == "kWth" and size_unit("power_kw") == "kW"
    assert not [f for f in check_heater_tags(plant) if f.severity == "error"]
    q = copy.copy(plant)
    q.equipment = dict(plant.equipment)
    q.equipment["2-HX-99"] = {"type": "electric_heater", "process": {"duty_kw": {"value": 10, "unit": "kW"}}}
    q.equipment["2-HT-98"] = {"type": "electric_heater", "process": {"power_kw": {"value": 10, "unit": "kW"}}}
    bad = {(f.obj, f.message.split()[-1]) for f in check_heater_tags(q) if f.severity == "error"}
    assert {o for o, _ in bad} == {"2-HX-99"}

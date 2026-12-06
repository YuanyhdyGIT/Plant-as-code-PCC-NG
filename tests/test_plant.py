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

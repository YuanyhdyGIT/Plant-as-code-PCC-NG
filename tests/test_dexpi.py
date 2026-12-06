"""DEXPI P&IDs: one valid drawn sheet per area, in sync with the YAML plant, traceable back to code."""
import pytest

pytest.importorskip("pydexpi")

from pydexpi.loaders.public import load_xml_file  # noqa: E402
from pydexpi.validation.default_validator import validate  # noqa: E402

from pac import model  # noqa: E402
from pac.dexpi import export as dx, trace as dt  # noqa: E402


@pytest.fixture(scope="module")
def plant():
    return model.load()


def test_every_area_has_a_valid_pid(plant):
    scopes = dx.area_scopes(plant)
    assert sorted(scopes) == sorted(f.stem for f in (plant.root / "dexpi").glob("*.xml"))
    for name, sc in scopes.items():
        m = load_xml_file(plant.root / "dexpi" / f"{name}.xml")
        assert validate(m) == [], name
        assert len(m.conceptualModel.taggedPlantItems) == len(sc["equipment"]), name


def test_no_drift(plant):
    for name in dx.area_scopes(plant):
        assert dt.drift(plant, name, plant.root / "dexpi" / f"{name}.xml") == [], name


def test_trace_from_pid_to_source(plant):
    lines = dt.trace_item(plant, plant.root / "dexpi" / "area-3-vtsa.xml", "3-V-10")
    text = "\n".join(lines)
    assert "PCC-SIM-001" in text and "A-DES-T" in text

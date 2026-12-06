"""Display units for equipment size keys (owner rule 2026-12-06, OWNER-REQ-20261206B, sources/documents.yaml).

Electric heaters carry the tag letters HT and are sized by electric power in kW.
Every other heat exchanger keeps the HX tag and is sized by thermal duty in kWth.
The data keeps the plain unit kW; these labels are applied wherever a size is shown.
"""
THERMAL = ("duty_kw", "duty_required_kw", "refrigeration_kw", "reboiler_kw", "steam_kw", "regen_kw")
LABEL = {"duty_kw": "kWth", "duty_required_kw": "kWth (required)", "refrigeration_kw": "kWth refrigeration",
         "reboiler_kw": "kWth reboiler", "power_kw": "kW", "flow_m3_h": "m3/h", "sorbent_per_bed_kg": "kg sorbent per bed",
         "diameter_m": "m diameter"}
HEATER_TYPE = "electric_heater"
HEATER_LETTERS = "HT"


def size_unit(key: str) -> str:
    return LABEL.get(key, key)


def size_text(key: str, value: float) -> str:
    return f"{value:,.1f} {size_unit(key)}"

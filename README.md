# PCC-NG: CO2 capture from NGCC flue gas with zeolites, as code

Research demo of Plant-as-Code (same approach as `plant-as-code-saf`): the owner's design basis, published
data and stated assumptions drive a Python process model; the plant (equipment, streams, totals) is generated
as YAML where every number is `{value, unit, source}`; requirements carry `verified_by` checks.

```
basis/design_basis.yaml      owner's basis (OWNER-DB-20261206) + NETL pipeline spec (NETL-PUB-22529)
basis/assumptions.yaml       every engineering assumption, cited as PAC-ASSUMPTION#A-...
data/isotherms/              13X equilibrium data (Jaschik et al. 2020, CC BY 4.0)
tools/fit_isotherms.py   ->  thermo/isotherms_13x.yaml   (dual-site Langmuir CO2, Langmuir N2/O2)
pcc/sim.py (PCC-SIM-001)     process model: HRSG, DCC, 3A dryers, 13X VTSA step model, CPU, pump
tools/build_plant.py     ->  areas/*/equipment|streams/*.yaml, plant.yaml   (generated, do not edit)
requirements/*.yaml          REQ-* ideas, each with verified_by checks
pac/                         engine: load, check, trace (trimmed copy of the SAF engine)
tools/hmb_table.py       ->  docs/hmb.md
curation/instrumentation/    control concept per area (PCC-CTL-001, assumed): loops, monitoring, interlocks
python -m pac dexpi export ->  dexpi/area-*.xml + .svg   (DEXPI 2.0.1 via pyDEXPI, one drawn P&ID per area)
costing/assumptions.yaml + pac/costing.py + tools/cost_report.py -> docs/cost-estimate.md (Class 5)
costing/sizing.yaml          exchanger areas (Q/U.LMTD), vessel shells, packing for Class 3/2 (all assumed)
costing/class3_references.yaml   published correlations (Towler & Sinnott 2010, Seider 2016) + CEPCI
costing/class2_quotes.yaml   owner quotes; start value = material mass x price x 30
tools/cost_report_classes.py -> docs/cost-estimate-class3.md, docs/cost-estimate-class2.md
tools/cost_workbook_classes.py -> costing/capex-estimate-class3.xlsx, -class2.xlsx (live formulas)
tools/design_summary.py  ->  docs/design-summary.md   (basis, results, equipment, checks, P&IDs, costs, open points)
python -m pac pfd        ->  docs/pfd/summary-pfd.dot/.svg/.pdf   one-page PFD, orthogonal lines, stream table (needs Graphviz)
calcs/basis.yaml + python -m pac calcs -> docs/design-calcs.md   HX, adsorber and column calcs (REQ-CALC-001/002)
curation/known_issues.yaml   open issues the owner chose to keep (still reported as errors)
```

## Process (4 areas)
1. **Flue gas**: NGCC flue gas (350 degC, 110 kPa(a), 4 % CO2, 12 % O2) raises HP and LP steam in a waste heat
   steam generator (1-HX-10), is boosted (1-B-10) and cooled/saturated to 30 degC in a DCC on 25 degC ground water.
2. **Drying**: two 3A beds (2-V-10) remove water to 10 ppmv; closed-loop regeneration gas heated with HP steam.
3. **VTSA on 13X**: 2 trains x 3 beds, 60 min cycle (adsorb 20, blowdown 5, heat+evacuate 20, cool 10, repressurise 5),
   LP steam in bed tubes to 130 degC, vacuum to 5 kPa(a).
4. **CPU**: 4-stage compression to 30 bar, guard dryer, cold box to -30 degC, flash and stripper (O2 to 5 ppmv),
   pump to 150 bar; vent recycled to the 13X feed.

## Use
```
pip install -r requirements.txt
python tools/fit_isotherms.py   # only if the isotherm data change
python tools/build_plant.py     # rebuild the plant from basis + assumptions + model
python -m pac check             # all findings; exit 1 on any error
python -m pac trace REQ-HEAT-001
python -m pac trace 3-V-10
pytest -q
```

## Status
Heater tags and size units (REQ-EQP-001, check_heater_tags): electric heaters are tagged HT and sized by electric
power in kW; all other heat exchangers stay HX and are sized by thermal duty in kWth (labels in pac/units.py). This
plant has no electric heaters (all heating is by steam), so the rule only changes how HX sizes are shown.

Step 4 (PFD and design calculations): one-page PFD generated from the model, each area laid out by Graphviz dot and
placed on one page; every line routed orthogonally (horizontal/vertical only) by pac/pfd.py in the channels between
items, stream numbers in diamonds, conditions in a stream table on the sheet (no off-page connectors). Design calcs for 7 exchangers,
3 adsorbers and 2 columns with sourced inputs (Engineering ToolBox U ranges, Ergun 1952, CoolProp, assumptions).
The calcs resized the 3A dryers (3 vessels in parallel per bed to keep 5 kPa) and the stripper (D 0.2 m); open
warning: 3A regeneration is modelled as a cycle average, heating in 4 h needs about twice the heater duty.

Step 3 (design summary, Class 3 and Class 2 CAPEX): docs/design-summary.md generated from the repo.
Class 3 TPC about 56 MUSD (-20/+30 %), 316 USD/t, from published correlations; Class 2 has no quotes yet, so its
start values (mass x price x 30) give about 88 MUSD. Class 5 is now about 59 MUSD (product vacuum pumps were costed
at the total power each; fixed to per-unit power). Refresh reports with `python tools/cost_report.py`,
`python tools/cost_report_classes.py`, `python tools/design_summary.py`; a test fails if they are stale.

### Step 2
Four drawn DEXPI P&IDs generated from the YAML and checked for drift (REQ-PID-001);
Class 5 estimate TPC about 60 MUSD (-30/+50 %), cost of capture about 330 USD/t at 100 t/d, all prices assumed.
The DEXPI tools need pyDEXPI (AGPL-3.0) on Python 3.12: `pip install pydexpi`.

### Step 1
Product 100 t/d at 150 bar meets the NETL pipeline limits; capture 94 %. **Open error REQ-HEAT-001**: regeneration
needs ~7.5 MW of steam but the flue gas can raise only ~4.3 MW above the steam saturation temperatures. See
`python -m pac check`. The owner chose to keep it open for now (curation/known_issues.yaml, KI-001).

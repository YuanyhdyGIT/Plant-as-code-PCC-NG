"""One-page, fully connected PFD of the whole PCC-NG plant, generated from the model (Graphviz).

Every equipment item is a box with its tag, service and key conditions; every model stream is a
line labelled with its number, temperature, pressure, mass flow and CO2 content. Utility lines are
drawn too, so nothing hangs loose: HP/LP steam from the waste heat steam generator to its users
and condensate back, the DCC water loop, the refrigerant loop, and ground water at each cooler.
Utility flows not in the model are estimates (costing/sizing.yaml) and are marked "est.".
No off-page connectors: one dot graph, left to right, one cluster per area.

    python -m pac pfd [--out docs/pfd]      -> summary-pfd.dot, .svg, .pdf (needs Graphviz `dot`)
"""
from __future__ import annotations

import html
import pathlib
import shutil
import subprocess

import yaml

from .model import Plant

AREA_FILL = {1: "#eef5fb", 2: "#fdf1e7", 3: "#f1f8ec", 4: "#fbeef3"}
HEAD = {"heat_exchanger": "#1f618d", "adsorber": "#7d3c98", "column": "#566573", "vessel": "#566573", "fan": "#117864",
        "vacuum_pump": "#117864", "compressor": "#117864", "pump": "#117864", "package": "#6c3483"}
STEAM, COND, GW, DCCW, REF, PROD = "#c0392b", "#e67e22", "#2e86c1", "#5dade2", "#16a085", "#1d1d1d"
CP_WATER = 4.18      # kJ/kg-K, liquid water 25-45 degC (IAPWS-95)


def _v(q):
    return q.get("value") if isinstance(q, dict) else None


def _f(x):
    if x is None:
        return "?"
    a = abs(x)
    return f"{x:,.0f}" if a >= 100 else (f"{x:.1f}" if a >= 10 else (f"{x:.2f}" if a >= 0.995 else f"{x:.3f}"))


def _t(s):
    return html.escape(str(s), quote=True)


def _T(p, sid):
    return _v(p.streams[sid]["conditions"]["temperature"])


def equipment_lines(p: Plant, tag: str) -> list[str]:
    e = p.equipment[tag]
    pr, typ = e["process"], e["type"]
    g = lambda k: _v(pr.get(k))  # noqa: E731
    sin = e["sides"].get("process", {}).get("streams_in", [])
    sout = e["sides"].get("process", {}).get("streams_out", [])
    out = []
    if typ == "heat_exchanger":
        out.append(f"Q = {_f(g('duty_kw'))} kWth")
        if sin and sout:
            out.append(f"process {_f(_T(p, sin[0]))} → {_f(_T(p, sout[0]))} °C")
        if tag == "1-HX-10":
            out += [f"HP {_f(g('hp_steam_kg_h'))} kg/h @ {_f(g('hp_steam_barg'))} barg ({_f(g('t_sat_hp'))} °C)",
                    f"LP {_f(g('lp_steam_kg_h'))} kg/h @ {_f(g('lp_steam_barg'))} barg ({_f(g('t_sat_lp'))} °C)",
                    f"needed {_f(g('duty_required_kw'))} kWth (KI-001)"]
        if tag == "4-HX-20":
            out.append(f"refrigeration {_f(g('refrigeration_kw'))} kWth")
    elif typ == "adsorber":
        if g("beds"):
            n = int(g("beds")) * int(g("trains") or 1)
            out.append(f"{n} beds" + (f" ({int(g('trains'))} trains × {int(g('beds'))})" if g("trains") else "") +
                       (f", {_f(g('sorbent_per_bed_kg') / 1000)} t/bed" if g("sorbent_per_bed_kg") else ""))
        if tag == "3-V-10":
            out += [f"ads {_f(g('T_ads_C'))} °C / {_f(g('P_ads_bar'))} bar(a)",
                    f"des {_f(g('T_des_C'))} °C / {_f(g('P_des_bar'))} bar(a), D {_f(g('diameter_m'))} m",
                    f"LP steam {_f(g('steam_kw'))} kWth, 60 min cycle"]
        elif tag == "2-V-10":
            from .costing import sizes
            sv = sizes(p)[tag]
            out.append(f"{sv['parallel']} vessels in parallel per bed, D {_f(sv['geometry']['D_m'])} m (sizing)")
            out += [f"regen {_f(g('regen_T_C'))} °C, {_f(g('cycle_h'))} h cycle",
                    f"H2O removed {_f(g('water_removed_kg_h'))} kg/h → {_f(g('outlet_h2o_ppmv'))} ppmv"]
        else:
            out.append(f"{_f(_T(p, sin[0]))} °C, regen {_f(g('regen_kw'))} kWth")
    elif typ in ("fan", "vacuum_pump", "compressor", "pump"):
        out.append(f"W = {_f(g('power_kw'))} kW" + (f" ({int(g('stages'))} stages)" if g("stages") else ""))
        if sin and sout:
            pi, po = (_v(p.streams[s]["conditions"]["pressure"]) for s in (sin[0], sout[0]))
            out.append(f"{_f(pi)} → {_f(po)} barg")
        if g("flow_m3_h"):
            out.append(f"{_f(g('flow_m3_h'))} m3/h")
    elif typ == "column":
        if g("duty_kw"):
            out.append(f"Q = {_f(g('duty_kw'))} kWth to water, {_f(g('circulation_m3_h'))} m3/h")
        if g("reboiler_kw"):
            out.append(f"reboiler {_f(g('reboiler_kw'))} kWth")
        if sin:
            c = p.streams[sin[0]]["conditions"]
            out.append(f"feed {_f(_v(c['temperature']))} °C, {_f(_v(c['pressure']))} barg")
    elif typ == "package":
        out.append(f"{_f(g('refrigeration_kw'))} kWth at -35 °C, W {_f(g('power_kw'))} kW")
    elif sin:
        c = p.streams[sin[0]]["conditions"]
        out.append(f"{_f(_v(c['temperature']))} °C, {_f(_v(c['pressure']))} barg")
    return out


def stream_label(p: Plant, sid: str) -> str:
    s = p.streams[sid]
    c = s["conditions"]
    co2 = (s.get("composition") or {}).get("components", {}).get("CO2")
    lines = [f"<b>{_t(sid)}</b>", f"{_f(_v(c['temperature']))} °C, {_f(_v(c['pressure']))} barg", f"{_f(_v(c['mass_flow']))} kg/h"]
    if co2 is not None and _v(c["mass_flow"]) > 50:
        lines.append(f"CO2 {_f(co2)} mol%")
    return "<" + "<br/>".join(lines) + ">"


def _box(p: Plant, tag: str) -> str:
    e = p.equipment[tag]
    rows = "".join(f'<tr><td align="left"><font point-size="9">{_t(x)}</font></td></tr>' for x in equipment_lines(p, tag))
    return (f'<<table border="1" cellborder="0" cellspacing="0" cellpadding="2" bgcolor="white">'
            f'<tr><td bgcolor="{HEAD.get(e["type"], "#566573")}"><font color="white"><b>{_t(tag)}</b></font></td></tr>'
            f'<tr><td><font point-size="10">{_t(e["service"])}</font></td></tr>{rows}</table>>')


def utility_edges(p: Plant) -> list[tuple]:
    """(from, to, label, colour, style) for the utility lines that are not model streams."""
    eq = p.equipment
    g = lambda t, k: _v(eq[t]["process"].get(k))  # noqa: E731
    gw_in, gw_out = 25.0, 25.0 + p.A("A-GW-RISE")
    out = [("1-HX-10", "2-HX-11", f"HP steam {_f(g('1-HX-10', 'hp_steam_kg_h'))} kg/h, {_f(g('1-HX-10', 'hp_steam_barg'))} barg, {_f(g('1-HX-10', 't_sat_hp'))} °C", STEAM, "bold"),
           ("1-HX-10", "3-V-10", f"LP steam {_f(g('1-HX-10', 'lp_steam_kg_h'))} kg/h, {_f(g('1-HX-10', 'lp_steam_barg'))} barg, {_f(g('1-HX-10', 't_sat_lp'))} °C", STEAM, "bold"),
           ("2-HX-11", "1-HX-10", "HP condensate (BFW)", COND, "dashed"),
           ("3-V-10", "1-HX-10", f"LP condensate (BFW, {_f(p.A('A-HRSG-BFW'))} °C)", COND, "dashed")]
    q = g("1-C-20", "duty_kw")
    m = g("1-C-20", "circulation_m3_h")
    dt = q / (m * 1000 / 3600 * CP_WATER)
    sup = yaml.safe_load((p.root / "calcs" / "basis.yaml").read_text())["dcc_water"]["supply_C"]
    out += [("1-C-20", "1-P-21", f"DCC water {_f(m)} m3/h, {_f(sup + dt)} °C est.", DCCW, "solid"),
            ("1-P-21", "1-HX-21", "", DCCW, "solid"),
            ("1-HX-21", "1-C-20", f"DCC water {_f(sup)} °C est.", DCCW, "solid"),
            ("4-PKG-50", "4-HX-20", f"refrigerant -35 °C, {_f(g('4-PKG-50', 'refrigeration_kw'))} kWth", REF, "dashed")]
    for tag, e in eq.items():
        u = e["sides"].get("utility", {}).get("medium", {}).get("text", "")
        if u == "ground water" or tag in ("4-PKG-50", "4-K-10"):
            q = g(tag, "duty_kw") or g(tag, "condenser_kw") or g(tag, "intercooler_kw")
            flow = abs(q) / (CP_WATER * (gw_out - gw_in)) * 3.6
            out.append((f"GW_{tag}", tag, f"GW {_f(gw_in)}→{_f(gw_out)} °C, {_f(flow)} m3/h", GW, "dotted"))
    return out


GRAPH = ('fontname="Helvetica", fontsize=16, labelloc=t, '
         'label=<<b>PCC-NG summary PFD</b>, normal case. Generated from the plant model by <i>python -m pac pfd</i>. '
         'Stream labels: number, T, P, mass flow, CO2.>')
NODE = 'node [shape=plain, fontname="Helvetica"]; edge [fontname="Helvetica", fontsize=8, arrowsize=0.6];'
GRID = [[1], [2, 3], [4]]   # rows of areas on the page: 1 on top, then 2 -> 3 left to right, 4 at the bottom


def _parts(p: Plant):
    """Nodes (id -> (area, attrs)) and edges (a, b, attrs) of the whole PFD."""
    nodes, edges = {}, []
    for tag, e in p.equipment.items():
        nodes[tag] = (int(e["area"]), f"label={_box(p, tag)}")
    end = lambda d: d.get("equipment") or d.get("node")  # noqa: E731
    area_of = lambda x: nodes[x][0]  # noqa: E731
    for sid, s in p.streams.items():
        a, b = end(s["from"]), end(s["to"])
        for side, x, other in (("from", a, b), ("to", b, a)):
            if x in p.nodes and p.nodes[x].get("boundary"):
                ar = int(p.streams[sid]["area"]) if "area" in s else area_of(other)
                nid = f"{x}@{ar}"
                nodes[nid] = (ar, f'shape=cds, style=filled, fillcolor="#fdebd0", fontsize=9, margin="0.08,0.03", label="{_t(p.nodes[x]["service"])}"')
                a, b = (nid, b) if side == "from" else (a, nid)
            elif x in p.nodes and x not in nodes:
                nd = p.nodes[x]
                nodes[x] = (int(p.streams[sid]["area"]), f'shape={"circle" if nd["kind"] == "mixer" else "diamond"}, width=0.16, height=0.16, '
                            f'fixedsize=true, style=filled, fillcolor=black, label="", xlabel="{_t(nd["service"])}", fontsize=8')
        prod = s["to"].get("node") == "N-BL-CO2"
        edges.append((a, b, f'label={stream_label(p, sid)}, color="{"#1e8449" if prod else PROD}", penwidth={2.4 if prod else 1.3}'))
    for a, b, lab, col, sty in utility_edges(p):
        if a.startswith("GW_"):
            nodes[a] = (nodes[b][0], f'shape=point, width=0.07, color="{GW}"')
        edges.append((a, b, f'label="{_t(lab)}", color="{col}", fontcolor="{col}", style={sty}'))
    return nodes, edges


def _json(src: str) -> dict:
    import json
    r = subprocess.run(["dot", "-Tjson0"], input=src, capture_output=True, text=True, check=True)
    return json.loads(r.stdout)


def _shift(pos: str, dx: float, dy: float) -> str:
    out = []
    for tok in pos.split():
        pre = ""
        if tok[:2] in ("e,", "s,"):
            pre, tok = tok[:2], tok[2:]
        x, y = (float(v) for v in tok.split(","))
        out.append(f"{pre}{x + dx:.2f},{y + dy:.2f}")
    return " ".join(out)


def build_dot(p: Plant) -> str:
    """Lay out each area with dot, place the areas on a 2 x 2 grid, then route the links between areas."""
    nodes, edges = _parts(p)
    lay = {}
    for n, a in sorted(p.areas.items()):
        n = int(n)
        L = [f"digraph A{n} {{", '  graph [rankdir=LR, nodesep=0.3, ranksep=0.45, fontname="Helvetica"];', "  " + NODE,
             f'  subgraph cluster_{n} {{ label=<<b>Area {n}: {_t(a["name"])}</b>>; style="rounded,filled"; '
             f'fillcolor="{AREA_FILL.get(n, "#f5f5f5")}"; color="#999999"; fontsize=13;']
        L += [f'    "{k}" [{v}];' for k, (ar, v) in nodes.items() if ar == n]
        L.append("  }")
        L += [f'  "{a_}" -> "{b}" [{at}];' for a_, b, at in edges if nodes[a_][0] == n and nodes[b][0] == n]
        L.append("}")
        lay[n] = _json("\n".join(L))
    gap = 40.0
    size = {n: tuple(float(v) for v in j["bb"].split(","))[2:] for n, j in lay.items()}
    rowh = [max(size[a][1] for a in r) for r in GRID]
    off = {}
    for ri, row in enumerate(GRID):
        y0 = sum(rowh[ri + 1:]) + gap * (len(GRID) - 1 - ri)
        x0 = 0.0
        for a in row:
            off[a] = (x0, y0 + rowh[ri] - size[a][1])        # top-align areas in a row
            x0 += size[a][0] + gap
    W = max(sum(size[a][0] for a in r) + gap * (len(r) - 1) for r in GRID)
    H = sum(rowh) + gap * (len(GRID) - 1)
    L = ["digraph PFD {", f'  graph [{GRAPH}, bb="0,0,{W:.0f},{H + 30:.0f}", splines=true, overlap=true, '
         'outputorder=edgesfirst, pad=0.3, esep=0.1];', "  " + NODE]
    names = {}
    for n, j in lay.items():
        dx, dy = off[n]
        for o in j.get("objects", []):
            if "nodes" in o or o["name"].startswith("cluster"):
                x0, y0, x1, y1 = (float(v) for v in o["bb"].split(","))
                lp = _shift(o["lp"], dx, dy) if "lp" in o else ""
                L.append(f'  subgraph {o["name"]} {{ graph [bb="{x0 + dx:.1f},{y0 + dy:.1f},{x1 + dx:.1f},{y1 + dy:.1f}", lp="{lp}", '
                         f'label=<<b>Area {n}: {_t(p.areas[n]["name"] if n in p.areas else p.areas[str(n)]["name"])}</b>>, style="rounded,filled", '
                         f'fillcolor="{AREA_FILL.get(n)}", color="#999999", fontsize=13]; }}')
            else:
                names[o["_gvid"]] = o["name"]
                k = o["name"]
                L.append(f'  "{k}" [{nodes[k][1]}, pos="{_shift(o["pos"], dx, dy)}", width={o["width"]}, height={o["height"]}'
                         + (f', xlp="{_shift(o["xlp"], dx, dy)}"' if "xlp" in o else "") + "];")
        gv = {o["_gvid"]: o["name"] for o in j.get("objects", []) if "nodes" not in o and not o["name"].startswith("cluster")}
        eat = {(a_, b): at for a_, b, at in edges}
        for e in j.get("edges", []):
            a_, b = gv[e["tail"]], gv[e["head"]]
            extra = f', lp="{_shift(e["lp"], dx, dy)}"' if "lp" in e else ""
            L.append(f'  "{a_}" -> "{b}" [{eat[(a_, b)]}, pos="{_shift(e["pos"], dx, dy)}"{extra}];')
    for a_, b, at in edges:
        if nodes[a_][0] != nodes[b][0]:
            L.append(f'  "{a_}" -> "{b}" [{at}];')
    L.append('  legend [shape=none, pos="%.0f,%.0f", label=<<table border="1" cellborder="0" cellpadding="3" bgcolor="white">' % (W - 100, 75) +
             '<tr><td colspan="2"><b>Lines</b></td></tr>'
             f'<tr><td><font color="{PROD}">———</font></td><td align="left">process stream (model)</td></tr>'
             '<tr><td><font color="#1e8449">———</font></td><td align="left">CO2 product</td></tr>'
             f'<tr><td><font color="{STEAM}">———</font></td><td align="left">steam</td></tr>'
             f'<tr><td><font color="{COND}">- - -</font></td><td align="left">condensate / BFW return</td></tr>'
             f'<tr><td><font color="{DCCW}">———</font></td><td align="left">DCC water loop</td></tr>'
             f'<tr><td><font color="{REF}">- - -</font></td><td align="left">refrigerant</td></tr>'
             f'<tr><td><font color="{GW}">· · ·</font></td><td align="left">ground water, 25 °C supply</td></tr>'
             '<tr><td colspan="2" align="left"><font point-size="8">est. = estimated outside the model</font></td></tr></table>>];')
    L.append("}")
    return "\n".join(L) + "\n"


def write(p: Plant, out: pathlib.Path) -> list[pathlib.Path]:
    """Write summary-pfd.dot (positions included) and render it to SVG and PDF with neato -n2."""
    if not shutil.which("dot"):
        raise RuntimeError("Graphviz (dot, neato) is needed: apt install graphviz")
    out.mkdir(parents=True, exist_ok=True)
    dot = out / "summary-pfd.dot"
    dot.write_text(build_dot(p))
    files = [dot]
    for fmt in ("svg", "pdf"):
        f = out / f"summary-pfd.{fmt}"
        subprocess.run(["neato", "-n2", f"-T{fmt}", str(dot), "-o", str(f)], check=True)
        files.append(f)
    return files

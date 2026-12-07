"""One-page, fully connected PFD of the whole PCC-NG plant, generated from the model (Graphviz).

Standard PFD style: every equipment item is a box with its tag, service and key conditions; every
model stream is a line with its number in a diamond, and a stream table on the sheet gives its
temperature, pressure, flows and composition. Lines are orthogonal only (horizontal and vertical,
Z and U shapes): each area is placed by Graphviz dot, then pac/pfd.py routes every line on a grid of
channels between the items and renders with neato -n2. Utility lines are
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
         'Stream numbers in diamonds; conditions in the stream table. Lines are orthogonal only.>')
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
        col = "#1e8449" if prod else PROD
        # standard PFD style: the stream number sits in a diamond on the line; conditions go in the stream table
        edges.append((a, b, f'color="{col}", penwidth={2.4 if prod else 1.3}, sid="{sid}"'))
    for a, b, lab, col, sty in utility_edges(p):
        if a.startswith("GW_"):
            nodes[a] = (nodes[b][0], f'shape=plaintext, fontsize=7, fontcolor="{GW}", label="{_t(lab)}", margin=0')
            edges.append((a, b, f'color="{col}", style={sty}'))
            continue
        edges.append((a, b, f'xlabel="{_t(lab)}", color="{col}", fontcolor="{col}", style={sty}'))
    return nodes, edges


def stream_table(p: Plant) -> str:
    """HTML stream table (number, from, to, T, P, mass flow, molar flow, CO2), as on a standard PFD sheet."""
    end = lambda d: d.get("equipment") or d.get("node")  # noqa: E731
    head = ["Stream", "From", "To", "T °C", "P barg", "kg/h", "kmol/h", "CO2 mol%", "H2O mol%"]
    rows = ['<tr>' + "".join(f'<td bgcolor="#dddddd"><b>{h}</b></td>' for h in head) + "</tr>"]
    for sid, s in p.streams.items():
        c, comp = s["conditions"], (s.get("composition") or {}).get("components", {})
        cells = [f"<b>{_t(sid)}</b>", _t(end(s["from"])), _t(end(s["to"])), _f(_v(c["temperature"])), _f(_v(c["pressure"])),
                 _f(_v(c["mass_flow"])), _f(_v(c["molar_flow"])), _f(comp.get("CO2")), _f(comp.get("H2O"))]
        rows.append("<tr>" + "".join(f'<td align="right">{x}</td>' for x in cells) + "</tr>")
    return ('<<table border="1" cellborder="1" cellspacing="0" cellpadding="2" bgcolor="white">'
            f'<tr><td colspan="{len(head)}"><b>Stream table</b> (normal case, from the plant model)</td></tr>' + "".join(rows) + "</table>>")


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


def _poly(pts) -> str:
    """Straight segments through pts as a Graphviz B-spline (each segment p, p, q, q), arrow at the last point."""
    *body, tip = pts
    back = body[-1]
    # stop the line 8 pt short of the tip so the arrowhead ends on the box edge
    dx, dy = tip[0] - back[0], tip[1] - back[1]
    d = max((dx * dx + dy * dy) ** 0.5, 1e-6)
    end = (tip[0] - 8 * dx / d, tip[1] - 8 * dy / d)
    seq = [body[0]]
    for a, b in zip(body + [end], (body + [end])[1:]):
        seq += [a, b, b]
    return f"e,{tip[0]:.1f},{tip[1]:.1f} " + " ".join(f"{x:.1f},{y:.1f}" for x, y in seq)


def _ports(edges, geo) -> dict:
    """Separate nozzles: the lines leaving (entering) an item are spread down its right (left) side,
    ordered by the height of the item at the other end, so they do not share a point or cross at the box."""
    port = {}
    for side, me, other in (("out", 0, 1), ("in", 1, 0)):
        by = {}
        for i, e in enumerate(edges):
            by.setdefault(e[me], []).append(i)
        for k, idx in by.items():
            x, y, w, h = geo[k]
            idx.sort(key=lambda i: -geo[edges[i][other]][1])
            n = len(idx)
            for r, i in enumerate(idx):
                port[(side, i)] = round(y + (0.0 if n == 1 or h < 12 else h * 0.7 * (1 - 2 * (r + 1) / (n + 1))), 1)
    return port


def _grid_router(geo, margin=7.0, extra_y=()):
    """Orthogonal router on a grid made of the item outlines (plus a margin), so lines run in the
    channels between items. Shortest path with a penalty per bend and per line already in a channel."""
    import heapq
    import numpy as np
    rects = {k: (x - w - margin, y - h - margin, x + w + margin, y + h + margin) for k, (x, y, w, h) in geo.items()}
    xs = sorted({round(v, 1) for r in rects.values() for v in (r[0], r[2])} | {round(x, 1) for x, *_ in geo.values()})
    ys = sorted({round(v, 1) for r in rects.values() for v in (r[1], r[3])} | {round(y, 1) for _, y, *_ in geo.values()} | set(extra_y))
    lo_x, hi_x = min(r[0] for r in rects.values()) - 3 * margin, max(r[2] for r in rects.values()) + 3 * margin
    lo_y, hi_y = min(r[1] for r in rects.values()) - 3 * margin, max(r[3] for r in rects.values()) + 3 * margin
    xs, ys = sorted(set(xs) | {round(lo_x, 1), round(hi_x, 1)}), sorted(set(ys) | {round(lo_y, 1), round(hi_y, 1)})   # outer channel
    X, Y = np.array(xs), np.array(ys)
    xm, ym = (X[:-1] + X[1:]) / 2, (Y[:-1] + Y[1:]) / 2
    inside = np.zeros((len(X), len(Y)), bool)
    hblk = np.zeros((len(X) - 1, len(Y)), bool)
    vblk = np.zeros((len(X), len(Y) - 1), bool)
    for x0, y0, x1, y1 in rects.values():
        sx, sy = (X > x0 + 0.05) & (X < x1 - 0.05), (Y > y0 + 0.05) & (Y < y1 - 0.05)
        smx, smy = (xm > x0) & (xm < x1), (ym > y0) & (ym < y1)
        inside |= np.outer(sx, sy)
        hblk |= np.outer(smx, (Y >= y0 + 0.05) & (Y <= y1 - 0.05))
        vblk |= np.outer((X >= x0 + 0.05) & (X <= x1 - 0.05), smy)
    use_h = np.zeros(hblk.shape); use_v = np.zeros(vblk.shape)
    ix = {v: i for i, v in enumerate(xs)}; iy = {v: i for i, v in enumerate(ys)}

    def route(a, b, ya, yb):
        xa, _, wa, ha = geo[a]; xb, _, wb, hb = geo[b]
        s = (ix[round(xa + wa + margin, 1)], iy[round(ya, 1)])
        t = (ix[round(xb - wb - margin, 1)], iy[round(yb, 1)])
        BEND, CROWD = 60.0, 25.0
        dist = {(s, 0): 0.0}
        prev = {}
        pq = [(0.0, s, 0)]
        moves = ((1, 0, 0), (-1, 0, 1), (0, 1, 2), (0, -1, 3))
        while pq:
            d, (i, j), dr = heapq.heappop(pq)
            if (i, j) == t and dr == 0:
                break
            if d > dist.get(((i, j), dr), 1e18):
                continue
            for di, dj, nd in moves:
                ni, nj = i + di, j + dj
                if not (0 <= ni < len(X) and 0 <= nj < len(Y)) or inside[ni, nj] and (ni, nj) != t:
                    continue
                if di:
                    k = min(i, ni)
                    if hblk[k, j]:
                        continue
                    step = X[ni] - X[i] if di > 0 else X[i] - X[ni]
                    c = step * (1 + CROWD / 100 * use_h[k, j])
                else:
                    k = min(j, nj)
                    if vblk[i, k]:
                        continue
                    step = abs(Y[nj] - Y[j])
                    c = step * (1 + CROWD / 100 * use_v[i, k])
                nd2 = d + c + (BEND if nd != dr else 0.0)
                if nd2 < dist.get(((ni, nj), nd), 1e18):
                    dist[((ni, nj), nd)] = nd2
                    prev[((ni, nj), nd)] = ((i, j), dr)
                    heapq.heappush(pq, (nd2, (ni, nj), nd))
        key = (t, 0)
        if key not in prev and key != (s, 0):
            return None
        cells = [t]
        while key != (s, 0):
            key = prev[key]
            cells.append(key[0])
        cells.reverse()
        for (i, j), (k, l) in zip(cells, cells[1:]):
            if j == l:
                use_h[min(i, k), j] += 1
            else:
                use_v[i, min(j, l)] += 1
        pts = [(xa + wa, ya)] + [(X[i], Y[j]) for i, j in cells] + [(xb - wb, yb)]
        simp = [pts[0]]
        for q in pts[1:]:
            if abs(q[0] - simp[-1][0]) < 1e-6 and abs(q[1] - simp[-1][1]) < 1e-6:
                continue
            if len(simp) >= 2 and ((abs(simp[-2][0] - simp[-1][0]) < 1e-6 and abs(simp[-1][0] - q[0]) < 1e-6) or
                                   (abs(simp[-2][1] - simp[-1][1]) < 1e-6 and abs(simp[-1][1] - q[1]) < 1e-6)):
                simp[-1] = q
            else:
                simp.append(q)
        return [(float(x), float(y)) for x, y in simp]
    return route


MARK_W, MARK_H = 15.1, 10.1     # half width / height of a stream-number diamond (0.42 x 0.28 in), points


def _place_marker(segs, geo, placed):
    """Point on the line for the stream-number diamond, clear of every item and of the diamonds placed so far.
    Tries positions along the longest segments first; falls back to the middle of the longest segment."""
    def free(x, y, items=True):
        if items:
            for gx, gy, w, h in geo.values():
                if abs(x - gx) < w + MARK_W + 2 and abs(y - gy) < h + MARK_H + 2:
                    return False
        return all(abs(x - px) >= 2 * MARK_W + 2 or abs(y - py) >= 2 * MARK_H + 2 for px, py in placed)
    order = sorted(segs, key=lambda s_: -(abs(s_[1][0] - s_[0][0]) + abs(s_[1][1] - s_[0][1])))
    ts = sorted((k / 40 for k in range(1, 40)), key=lambda t_: abs(t_ - 0.5))
    for items in (True, False):          # clear of items and markers; else at least clear of other markers
        for (x0, y0), (x1, y1) in order:
            for t in ts:
                x, y = x0 + t * (x1 - x0), y0 + t * (y1 - y0)
                if free(x, y, items):
                    return x, y
    (x0, y0), (x1, y1) = order[0]
    return (x0 + x1) / 2, (y0 + y1) / 2


def route_edges(edges, geo) -> list[str]:
    """Orthogonal routes only (horizontal and vertical segments): each line leaves the right side of
    its source and enters the left side of its target, and runs in the channels between items."""
    out, placed = [], []
    port = _ports(edges, geo)
    router = _grid_router(geo, extra_y=set(port.values()))
    # long links first, so they get the straightest channels
    order = sorted(range(len(edges)), key=lambda i: -abs(geo[edges[i][0]][0] - geo[edges[i][1]][0]) - abs(geo[edges[i][0]][1] - geo[edges[i][1]][1]))
    for i in order:
        a, b, at = edges[i]
        ya, yb = port[("out", i)], port[("in", i)]
        pts = router(a, b, ya, yb)
        if pts is None:
            raise RuntimeError(f"PFD: no orthogonal route from {a} to {b}")
        segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        lng = max(segs, key=lambda s_: abs(s_[1][0] - s_[0][0]))
        if 'sid="' in at:
            sid = at.split('sid="')[1].split('"')[0]
            at = at.replace(f', sid="{sid}"', "")
            cx, cy = _place_marker(segs, geo, placed)
            placed.append((cx, cy))
            col = at.split('color="')[1].split('"')[0]
            out.append(f'  "S{sid}" [shape=diamond, style=filled, fillcolor=white, color="{col}", fontsize=8, width=0.42, height=0.28, '
                       f'fixedsize=true, margin=0, label="{sid}", pos="{cx:.1f},{cy:.1f}"];')
        lab = f', lp="{(lng[0][0] + lng[1][0]) / 2:.1f},{lng[0][1] + 7:.1f}"' if "xlabel=" in at else ""
        at2 = at.replace("xlabel=", "label=")
        if "arrowhead=none" in at:
            pos = " ".join(f"{x:.1f},{y:.1f}" for x, y in [pts[0]] + [q for a_, b_ in segs for q in (a_, b_, b_)])
        else:
            pos = _poly(pts)
        out.append(f'  "{a}" -> "{b}" [{at2}, fontsize=7, pos="{pos}"{lab}];')
    return out


def build_dot(p: Plant) -> str:
    """Lay out each area with dot, place the areas on a 2 x 2 grid, then route the links between areas."""
    nodes, edges = _parts(p)
    lay = {}
    for n, a in sorted(p.areas.items()):
        n = int(n)
        L = [f"digraph A{n} {{", '  graph [rankdir=LR, nodesep=0.35, ranksep=0.6, splines=false, fontname="Helvetica"];', "  " + NODE,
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
    tj = _json(f'digraph T {{ node [shape=plain, fontname="Helvetica", fontsize=8]; t [label={stream_table(p)}]; }}')
    tw, th = (float(v) * 72 for v in (tj["objects"][0]["width"], tj["objects"][0]["height"]))
    tx = max(sum(size[a][0] for a in r) + gap * (len(r) - 1) for r in GRID) + gap   # stream table right of the areas
    W = tx + max(tw, 200)
    H = max(sum(rowh) + gap * (len(GRID) - 1), th + 200)
    ty = H - th / 2
    L = ["digraph PFD {", f'  graph [{GRAPH}, bb="-40,-40,{W + 40:.0f},{H + 40:.0f}", splines=true, overlap=true, '
         'outputorder=edgesfirst, pad=0.3];', "  " + NODE]
    geo = {}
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
                k = o["name"]
                x, y = (float(v) for v in o["pos"].split(","))
                geo[k] = (x + dx, y + dy, float(o["width"]) * 36, float(o["height"]) * 36)
                L.append(f'  "{k}" [{nodes[k][1]}, pos="{x + dx:.2f},{y + dy:.2f}", width={o["width"]}, height={o["height"]}'
                         + (f', xlp="{_shift(o["xlp"], dx, dy)}"' if "xlp" in o else "") + "];")
    L += route_edges(edges, geo)
    L.append(f'  stream_table [shape=plain, fontsize=8, pos="{tx + tw / 2:.0f},{ty:.0f}", width={tw / 72:.3f}, height={th / 72:.3f}, label={stream_table(p)}];')
    L.append('  legend [shape=none, pos="%.0f,%.0f", label=<<table border="1" cellborder="0" cellpadding="3" bgcolor="white">' % (tx + 100, 75) +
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

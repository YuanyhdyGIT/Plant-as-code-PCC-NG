"""Draw a P&ID sheet for a Builder's conceptual model: DEXPI 2.0.1 Diagram + ShapeCatalogue.

The layout is generated, like everything else in the P&ID:
  * equipment and on-sheet junctions are placed in columns by flow order (longest path over
    the stream graph, recycles ignored), and ordered within a column by their neighbours;
  * lines are routed orthogonally: out of the right side of the source, along a lane in the
    gap after its column, then into the left side of the target. Lines that run backwards
    (recycles) or would cross equipment go round through corridors below or above the plant;
  * control valves sit on the longest horizontal leg of their line; instrument bubbles sit
    above what they measure, with dashed signal lines to their final element;
  * a border, title block and note box (interlocks, open points) frame the sheet.

`curation/layout/<sheet>.yaml` may pin equipment positions ({tag: [x, y]}, sheet mm,
Y down); `python -m pac dexpi pull-layout` writes it from a P&ID whose symbols someone moved.

Symbols are this repo's simple line symbols in the spirit of ISO 10628 / ISA 5.1, not a
vendor's symbol library. Coordinates are millimetres, Y down (DEXPI 2.0 convention).
"""
from __future__ import annotations

import math

import yaml
from pydexpi import pydexpi_classes as C

from .export import _id

BLACK = C.Color(r=0, g=0, b=0)
BLUE = C.Color(r=0, g=70, b=160)
GREY = C.Color(r=110, g=110, b=110)
PAPER = {"A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}

COL = 96          # column pitch
GAP_ROW = 34       # min vertical gap between symbols in a column
PORT = 11          # min distance between ports on one side
MARGIN = 20        # border inset
MAXC = 8           # columns per band
BAND_GAP = 95      # bottom of one band to the top of the next (corridor lanes + instrument bubbles)
TOP = 70           # top of the plant area (room for instrument bubbles and the top corridor)
LEFT = 70


def _stroke(w=0.35, color=BLACK, dash=C.DashStyle.SOLID):
    return C.Stroke(color=color, dashStyle=dash, width=w)


def _pt(x, y):
    return C.Point(x=round(float(x), 2), y=round(float(y), 2))


def _poly(pts, w=0.35, closed=False, color=BLACK, dash=C.DashStyle.SOLID, fill=None):
    if closed:
        return C.Polygon(points=[_pt(*p) for p in pts], stroke=_stroke(w, color, dash), fillStyle=fill or C.FillStyle.TRANSPARENT)
    return C.PolyLine(points=[_pt(*p) for p in pts], stroke=_stroke(w, color, dash))


def _ellipse(cx, cy, rx, ry=None, w=0.35, fill=C.FillStyle.TRANSPARENT, color=BLACK):
    return C.Ellipse(center=_pt(cx, cy), horizontalSemiAxis=rx, verticalSemiAxis=ry or rx, rotation=0.0, stroke=_stroke(w, color), fillStyle=fill)


def _text(s, x, y, size=2.5, align=C.TextAlignment.CENTERCENTER, color=BLACK, rot=0.0):
    return C.Text(text=str(s), position=_pt(x, y), size=size, font="Arial", alignment=align, color=color, rotation=rot)


def _capsule(w, h, n=8):
    """Closed outline of a vessel with semi-elliptic heads, centred on the origin."""
    pts = []
    if h >= w:   # vertical
        r, a = w / 2, h / 2 - w / 4
        for i in range(n + 1):
            t = math.pi + math.pi * i / n
            pts.append((r * math.cos(t), -a + (w / 4) * math.sin(t)))
        for i in range(n + 1):
            t = math.pi * i / n
            pts.append((r * math.cos(t), a + (w / 4) * math.sin(t)))
    else:        # horizontal
        r, a = h / 2, w / 2 - h / 4
        for i in range(n + 1):
            t = -math.pi / 2 + math.pi * i / n
            pts.append((a + (h / 4) * math.cos(t), r * math.sin(t)))
        for i in range(n + 1):
            t = math.pi / 2 + math.pi * i / n
            pts.append((-a + (h / 4) * math.cos(t), r * math.sin(t)))
    return pts


def _rect(w, h):
    return [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]


def _zigzag(w, n=4, amp=2.5):
    pts = [(-w / 2, 0)]
    for i in range(n):
        x0 = -w / 2 + w * (i + 0.25) / n
        x1 = -w / 2 + w * (i + 0.75) / n
        pts += [(x0, -amp), (x1, amp)]
    return pts + [(w / 2, 0)]


# --------------------------------------------------------------------------- symbol catalogue
# name -> (width, height, primitives builder). Size is the unscaled symbol box.
def _symbols():
    s = {}
    s["vessel_v"] = (18, 36, lambda: [_poly(_capsule(18, 36), closed=True, w=0.5)])
    s["drum_h"] = (40, 18, lambda: [_poly(_capsule(40, 18), closed=True, w=0.5)])
    s["separator"] = (20, 40, lambda: [_poly(_capsule(20, 40), closed=True, w=0.5), _poly([(-10, 6), (10, 6)], w=0.25, dash=C.DashStyle.DASH)])
    s["reactor"] = (22, 60, lambda: [_poly(_rect(22, 48), closed=True, w=0.5)] + [_poly([(x, -20), (x, 20)], w=0.2) for x in (-6, -2, 2, 6)]
                    + [_poly([(-11, -24), (0, -30), (11, -24)], w=0.5), _poly([(-11, 24), (0, 30), (11, 24)], w=0.5)])
    s["exchanger"] = (18, 18, lambda: [_ellipse(0, 0, 9, w=0.5), _poly([(-9, 0), (-4, 0), (-1, -5), (2, 5), (5, 0), (9, 0)], w=0.35)])
    s["heater"] = (24, 14, lambda: [_poly(_rect(24, 14), closed=True, w=0.5), _poly(_zigzag(18), w=0.35)])
    s["air_cooler"] = (26, 10, lambda: [_poly(_rect(26, 10), closed=True, w=0.5), _poly([(-13, 0), (13, 0)], w=0.2),
                                        _ellipse(0, -10, 4), _poly([(-4, -10), (4, -10)], w=0.25), _poly([(0, -5), (0, -6)], w=0.25)])
    s["pump"] = (14, 14, lambda: [_ellipse(0, 0, 7, w=0.5), _poly([(0, -7), (7, -7)], w=0.5), _poly([(-5, 5), (-8, 9), (8, 9), (5, 5)], w=0.35)])
    s["compressor"] = (30, 24, lambda: [_poly([(-15, -12), (15, -6), (15, 6), (-15, 12)], closed=True, w=0.5)])
    s["package"] = (48, 32, lambda: [_poly(_rect(48, 32), closed=True, w=0.5, dash=C.DashStyle.DASH)])
    s["mixer"] = (22, 10, lambda: [_poly(_rect(22, 10), closed=True, w=0.5), _poly([(-11, -5), (-5.5, 5), (0, -5), (5.5, 5), (11, -5)], w=0.25)])
    s["tank"] = (34, 30, lambda: [_poly([(-17, -10), (-17, 15), (17, 15), (17, -10)], w=0.5), _poly([(-17, -10), (0, -15), (17, -10)], w=0.5)])
    s["valve"] = (8, 10, lambda: [_poly([(-4, -2.5), (4, 2.5), (4, -2.5), (-4, 2.5)], closed=True, w=0.35), _poly([(0, 0), (0, -6)], w=0.3),
                                  C.EllipseArc(center=_pt(0, -6), horizontalSemiAxis=3.0, verticalSemiAxis=2.5, rotation=0.0, startAngle=180.0, endAngle=360.0,
                                               stroke=_stroke(0.3)), _poly([(-3, -6), (3, -6)], w=0.3)])
    s["regulator"] = (8, 10, lambda: [_poly([(-4, -2.5), (4, 2.5), (4, -2.5), (-4, 2.5)], closed=True, w=0.35), _poly([(0, 0), (0, -5)], w=0.3),
                                      _poly([(-3, -5), (3, -5), (3, -7), (-3, -7)], closed=True, w=0.3), _poly([(3, -6), (6, -6), (6, 0), (4, 0)], w=0.2)])
    s["offpage_in"] = (20, 7, lambda: [_poly([(-10, -3.5), (6.5, -3.5), (10, 0), (6.5, 3.5), (-10, 3.5)], closed=True, w=0.35)])
    s["offpage_out"] = (20, 7, lambda: [_poly([(-10, -3.5), (6.5, -3.5), (10, 0), (6.5, 3.5), (-10, 3.5)], closed=True, w=0.35)])
    s["junction"] = (2.4, 2.4, lambda: [_ellipse(0, 0, 1.2, fill=C.FillStyle.SOLID)])
    s["bubble"] = (11, 11, lambda: [_ellipse(0, 0, 5.5, w=0.3, color=BLUE), _poly([(-5.5, 0), (5.5, 0)], w=0.3, color=BLUE)])
    s["bubble_local"] = (11, 11, lambda: [_ellipse(0, 0, 5.5, w=0.3, color=BLUE)])
    s["arrow"] = (3, 2, lambda: [_poly([(-1.5, -1.2), (1.5, 0), (-1.5, 1.2)], closed=True, w=0.2, fill=C.FillStyle.SOLID)])
    return s


SYMBOL_OF_TYPE = {"reactor": "reactor", "vessel": "vessel_v", "separator": "separator", "electric_heater": "heater",
                  "heat_exchanger": "exchanger", "air_cooler": "air_cooler", "pump": "pump", "compressor": "compressor",
                  "mixer": "mixer", "tank": "tank", "package": "package", "miscellaneous": "package",
                  "adsorber": "vessel_v", "column": "vessel_v", "fan": "compressor", "vacuum_pump": "compressor"}


class Sheet:
    def __init__(self, builder, plant_model):
        self.b, self.model, self.p = builder, plant_model, builder.p
        self.sym = _symbols()
        self.shapes = {}
        self.used = set()
        self.pos = {}        # vertex -> (x, y) centre
        self.box = {}        # vertex -> (w, h)
        self.scale = {}      # vertex -> scaleY
        self.ports = {}      # (vertex, sid, "in"/"out") -> (x, y)
        self.routes = {}     # sid -> list of points
        self.notes = []
        self._np = {}        # node id -> PipingNodePosition (one per node)
        self._bubble = {}
        self._labelled = set()
        self._valve_xy = {}
        self._conn_xy = []

    # ------------------------------------------------------------------ helpers
    def shape(self, name):
        if name not in self.shapes:
            w, h, build = self.sym[name]
            self.shapes[name] = C.Shape(id=_id("SHP", name), name=name, symbolRegistrationNumber=f"PAC-{name}", primitives=build())
        return self.shapes[name]

    def usage(self, name, x, y, sy=1.0, rot=0.0):
        return C.ShapeUsage(shape=self.shape(name), position=_pt(x, y), rotation=rot, scaleX=1.0, scaleY=sy, isMirrored=False)

    def symbol_of(self, v):
        if v in self.b.items:
            return SYMBOL_OF_TYPE.get(self.p.equipment[v]["type"], "package")
        return "junction"

    # ------------------------------------------------------------------ layout
    def _graph(self):
        verts = list(self.b.scope["equipment"]) + list(self.b.scope["junctions"])
        edges = []
        for sid, ln in self.b.lines.items():
            a, b = ln["ends"]
            if a in verts and b in verts:
                edges.append((a, b, sid))
        return verts, edges

    def layout(self):
        verts, edges = self._graph()
        succ = {v: [] for v in verts}
        pred = {v: [] for v in verts}
        for a, b, _ in edges:
            succ[a].append(b)
        # back edges by DFS from sources (in-degree 0 first, then the rest), in tag order
        indeg = {v: 0 for v in verts}
        for a, b, _ in edges:
            indeg[b] += 1
        order = sorted(verts, key=lambda v: (indeg[v] > 0, v))
        state, back = {}, set()

        def dfs(v):
            state[v] = 1
            for w in sorted(succ[v]):
                if state.get(w) == 1:
                    back.add((v, w))
                elif w not in state:
                    dfs(w)
            state[v] = 2
        for v in order:
            if v not in state:
                dfs(v)
        fwd = [(a, b) for a, b, _ in edges if (a, b) not in back and a != b]
        for a, b in fwd:
            pred[b].append(a)
        rank = {}

        def r(v, seen=()):
            if v not in rank:
                rank[v] = 0 if not pred[v] else 1 + max(r(u) for u in pred[v])
            return rank[v]
        for v in verts:
            r(v)
        # pull sources right next to their first consumer (a feed drum should not sit far left)
        for v in verts:
            if not pred[v] and succ[v]:
                nxt = [rank[w] for w in succ[v] if (v, w) not in back]
                if nxt:
                    rank[v] = max(rank[v], min(nxt) - 1)
        linked = {a for a, b, _ in edges if a != b} | {b for a, b, _ in edges if a != b}
        isolated = sorted(v for v in verts if v not in linked)   # nothing else on this sheet to line up with
        cols = {}
        for v in verts:
            if v not in isolated:
                cols.setdefault(rank[v], []).append(v)
        # sizes: tall enough for the ports
        nports = {v: [0, 0] for v in verts}
        for sid, ln in self.b.lines.items():
            a, b = ln["ends"]
            if a in nports:
                nports[a][1] += 1
            if b in nports:
                nports[b][0] += 1
        for v in verts:
            w, h, _ = self.sym[self.symbol_of(v)]
            need = (max(nports[v]) + 1) * PORT
            sy = 1.0
            if self.symbol_of(v) in ("vessel_v", "separator", "reactor", "package", "tank", "drum_h", "heater", "mixer", "compressor") and need > h:
                sy = need / h
            self.box[v] = (w, h * sy)
            self.scale[v] = sy
        # order within columns: barycentre sweeps
        idx = {}
        for k in sorted(cols):
            cols[k].sort()
            for i, v in enumerate(cols[k]):
                idx[v] = i
        for _ in range(4):
            for k in sorted(cols)[1:]:
                cols[k].sort(key=lambda v: (sum(idx[u] for u in pred[v]) / len(pred[v]) if pred[v] else idx[v], v))
                for i, v in enumerate(cols[k]):
                    idx[v] = i
            for k in sorted(cols, reverse=True)[1:]:
                sv = lambda v: [w for w in succ[v] if (v, w) not in back]  # noqa: E731
                cols[k].sort(key=lambda v: (sum(idx[w] for w in sv(v)) / len(sv(v)) if sv(v) else idx[v], v))
                for i, v in enumerate(cols[k]):
                    idx[v] = i
        # compress empty columns, then wrap long trains into bands (rows of columns) stacked down the sheet
        keys = sorted(cols)
        remap = {k: i for i, k in enumerate(keys)}
        cols = {remap[k]: vs for k, vs in cols.items()}
        for v in verts:
            rank[v] = remap[rank[v]]
        ncols = len(cols) or 1
        nb = math.ceil(ncols / MAXC)
        per = math.ceil(ncols / nb)
        self.band_of_col = {k: k // per for k in range(ncols)}
        self.col_x = {k: LEFT + 40 + (k % per) * COL for k in range(ncols)}
        self.band_bottom = {}
        y0 = TOP + 40
        for band in range(nb):
            lowest = y0
            for k in [k for k in range(ncols) if self.band_of_col[k] == band]:
                ybot = y0 - GAP_ROW
                for v in cols[k]:
                    h = self.box[v][1]
                    ps = [self.pos[u][1] for u in pred[v] if u in self.pos and self.band_of_col[rank[u]] == band]
                    want = sum(ps) / len(ps) if ps else y0 + h / 2
                    y = max(want, ybot + GAP_ROW + h / 2)
                    self.pos[v] = (self.col_x[k], y)
                    ybot = y + h / 2 + self._label_depth(v)
                    lowest = max(lowest, ybot)
            self.band_bottom[band] = lowest
            y0 = lowest + BAND_GAP
        # isolated items: a grid in a last band
        if isolated:
            band = nb
            per_row = 6
            rowy = y0 if cols else TOP + 40
            for i, v in enumerate(isolated):
                if i and i % per_row == 0:
                    rowy = self.band_bottom[band] + 45
                h = self.box[v][1]
                x = LEFT + 40 + (i % per_row) * COL * 1.25
                self.pos[v] = (x, rowy + h / 2)
                rank[v] = -1
                self.band_bottom[band] = max(self.band_bottom.get(band, 0), rowy + h + self._label_depth(v))
        self.rank, self.back, self.cols = rank, back, cols
        self._apply_overrides()

    def _label_depth(self, v):
        return 12 if v in self.b.items else 4

    def _apply_overrides(self):
        f = self.p.root / "curation" / "layout" / f"{self.b.name}.yaml"
        if f.exists():
            for tag, xy in (yaml.safe_load(f.read_text()) or {}).get("positions", {}).items():
                if tag in self.pos:
                    self.pos[tag] = (float(xy[0]), float(xy[1]))

    # ------------------------------------------------------------------ ports
    def assign_ports(self):
        side = {}   # (v, "in"/"out") -> [(sid, other_y)]
        for sid, ln in self.b.lines.items():
            a, b = ln["ends"]
            if a in self.pos:
                oy = self.pos[b][1] if b in self.pos else self.pos[a][1]
                side.setdefault((a, "out"), []).append((sid, oy))
            if b in self.pos:
                oy = self.pos[a][1] if a in self.pos else self.pos[b][1]
                side.setdefault((b, "in"), []).append((sid, oy))
        for (v, d), lst in side.items():
            x, y = self.pos[v]
            w, h = self.box[v]
            if self.symbol_of(v) == "junction":
                for sid, _ in lst:
                    self.ports[(v, sid, d)] = (x, y)
                continue
            lst.sort(key=lambda t: (t[1], t[0]))
            n = len(lst)
            usable = h - 6 if h > 12 else h
            for i, (sid, _) in enumerate(lst):
                py = y if n == 1 else y - usable / 2 + usable * i / (n - 1)
                px = x - w / 2 if d == "in" else x + w / 2
                if self.symbol_of(v) == "pump" and d == "out":
                    px, py = x + 7, y - 7
                self.ports[(v, sid, d)] = (px, py)

    # ------------------------------------------------------------------ routing
    def route(self):
        lanes_after = {}     # column -> count of lanes used in the gap after it
        lanes_before = {}
        corridor = {}
        plant_top = min(self.pos[v][1] - self.box[v][1] / 2 for v in self.pos) if self.pos else TOP
        plant_bot = max(self.pos[v][1] + self.box[v][1] / 2 + self._label_depth(v) for v in self.pos) if self.pos else TOP + 100
        fan = {}
        for sid in sorted(self.b.lines, key=lambda s: self._route_order(s)):
            ln = self.b.lines[sid]
            a, b = ln["ends"]
            sp = self.ports.get((a, sid, "out"))
            tp = self.ports.get((b, sid, "in"))
            if sp is None and tp is None:
                continue
            if sp is None or tp is None:     # one end off the sheet: a connector beside the on-sheet port
                v, port, inbound = (b, tp, True) if sp is None else (a, sp, False)
                stub = 52 if ln["valves"] else 34
                if self.symbol_of(v) == "junction":   # fan the connectors out around the junction dot
                    k = fan.get((v, inbound), 0) + 1      # 0 is the junction's own height, kept for on-sheet lines
                    fan[(v, inbound)] = k
                    dy = (k + 1) // 2 * 13 * (1 if k % 2 else -1)
                    jx = port[0] - 12 if inbound else port[0] + 12
                    cp = (port[0] - stub - 12, port[1] + dy) if inbound else (port[0] + stub + 12, port[1] + dy)
                    pts = [cp, (jx, cp[1]), (jx, port[1]), port] if inbound else [port, (jx, port[1]), (jx, cp[1]), cp]
                else:
                    cp = (port[0] - stub, port[1]) if inbound else (port[0] + stub, port[1])
                    pts = [cp, port] if inbound else [port, cp]
                self.routes[sid] = _simplify(pts)
                continue
            ka, kb = self.rank.get(a, 0), self.rank.get(b, 0)
            xa = self.col_x[ka] + COL * 0.28 + 4 * lanes_after.get(ka, 0)
            lanes_after[ka] = lanes_after.get(ka, 0) + 1
            same_band = self.band_of_col[ka] == self.band_of_col[kb]
            if same_band and kb > ka and not self._blocked(sp, tp, xa, a, b):
                pts = [sp, (xa, sp[1]), (xa, tp[1]), tp]
            else:
                band = self.band_of_col[ka] if self.band_of_col[kb] > self.band_of_col[ka] else max(self.band_of_col[ka], self.band_of_col[kb])
                corridor[band] = corridor.get(band, 0) + 1
                cy = self.band_bottom[band] + 6 + 5 * corridor[band]
                xb = self.col_x[kb] - COL * 0.30 - 4 * lanes_before.get(kb, 0)
                lanes_before[kb] = lanes_before.get(kb, 0) + 1
                pts = [sp, (xa, sp[1]), (xa, cy), (xb, cy), (xb, tp[1]), tp]
            self.routes[sid] = _simplify(pts)
        last = max(self.band_bottom) if self.band_bottom else 0
        self.plant_bot = max(plant_bot, self.band_bottom.get(last, plant_bot) + 8 + 5 * corridor.get(last, 0))

    def _route_order(self, sid):
        a, b = self.b.lines[sid]["ends"]
        return (self.rank.get(a, -1), self.ports.get((a, sid, "out"), (0, 0))[1], sid)

    def _blocked(self, sp, tp, xa, a, b):
        """Whether the horizontal run at the target's height, or the lane, crosses another symbol."""
        y = tp[1]
        for v, (x, vy) in self.pos.items():
            if v in (a, b):
                continue
            w, h = self.box[v]
            if xa < x - w / 2 - 2 and tp[0] > x + w / 2 + 2 and abs(vy - y) < h / 2 + 2:
                return True
            if x - w / 2 - 2 < xa < x + w / 2 + 2 and min(sp[1], y) < vy + h / 2 and max(sp[1], y) > vy - h / 2:
                return True
        return False

    # ------------------------------------------------------------------ build
    def build(self):
        self.layout()
        self.assign_ports()
        self.route()
        groups = []
        for tag, item in self.b.items.items():
            groups.append(self.equipment_group(tag, item))
        for sid, ln in self.b.lines.items():
            if sid in self.routes:
                groups.append(self.line_group(sid, ln))
        groups += self.instrument_groups()
        w_need = max([x for pts in self.routes.values() for x, _ in pts] + [x + self.box[v][0] / 2 for v, (x, _) in self.pos.items()] + [380]) + 45
        h_need = self.plant_bot + 20 + self._note_height()
        paper = next((k for k, (W, H) in PAPER.items() if W >= w_need + MARGIN and H >= h_need + MARGIN), "A0")
        W, H = PAPER[paper]
        if W < w_need + MARGIN or H < h_need + MARGIN:
            W, H = max(W, w_need + 2 * MARGIN), max(H, h_need + 40)
            paper = "custom"
        groups.append(self.border(W, H, paper))
        diagram = C.Diagram(id=_id("DIA", self.b.name), name=f"PID-{self.b.name}", represents=self.model, groups=groups,
                            minX=0.0, minY=0.0, maxX=float(W), maxY=float(H), backgroundColor=C.Color(r=255, g=255, b=255))
        cat = C.ShapeCatalogue(id="SHPCAT_pac", name="plant-as-code symbols", shapes=[self.shapes[k] for k in sorted(self.shapes)])
        return diagram, cat

    def equipment_group(self, tag, item):
        x, y = self.pos[tag]
        w, h = self.box[tag]
        e = self.p.equipment[tag]
        sym = self.symbol_of(tag)
        sub = []
        for n in item.nozzles:
            sid = n.subTagName[2:] if n.subTagName and n.subTagName.startswith("N-") else None
            pt = self.ports.get((tag, sid, "in")) or self.ports.get((tag, sid, "out"))
            if pt is None:
                pt = (x, y - h / 2)
            sub.append(C.RepresentationGroup(id=_id("RG", n.id), represents=n, groups=[
                C.RepresentationGroup(id=_id("RG", n.nodes[0].id), represents=n.nodes[0],
                                      nodePositions=[self.np(n.nodes[0], pt)])]))
        service = e.get("service", "")
        label = [_text(tag, x, y + h / 2 + 4.5, size=3.0, align=C.TextAlignment.CENTERCENTER),
                 _text(service[:34], x, y + h / 2 + 8.5, size=2.0, color=GREY)]
        dp = (e["sides"].get("process") or next(iter(e["sides"].values()), {})) if e.get("sides") else {}
        if dp.get("design_pressure") and dp.get("design_temperature") and dp["design_pressure"].get("value") is not None:
            label.append(_text(f"{dp['design_pressure']['value']:g} barg / {dp['design_temperature']['value']:g} °C", x, y + h / 2 + 11.5, size=1.8, color=GREY))
        return C.RepresentationGroup(id=_id("RG", item.id), represents=item, groups=[
            C.Static(id=_id("ST", item.id), elements=[self.usage(sym, x, y, sy=self.scale[tag])]),
            C.EquipmentTagNameLabel(id=_id("LB", item.id), elements=label)] + sub)

    def line_group(self, sid, ln):
        pts = self.routes[sid]
        valves = ln["valves"]
        src_item, src_node = ln["src"]
        tgt_item, tgt_node = ln["tgt"]
        sub = []
        # connectors at the ends that are not equipment nozzles
        for item, node, at, d in ((src_item, src_node, pts[0], "src"), (tgt_item, tgt_node, pts[-1], "tgt")):
            info = self.b.connectors.get(item.id)
            if not info:
                continue
            if info["kind"] == "junction":
                els = [self.usage("junction", *at)]
                lab = [] if info["ref"] in self._labelled else [_text(info["ref"], at[0] + 1.5, at[1] - 1.8, size=1.6, color=GREY, align=C.TextAlignment.LEFTBOTTOM)]
                self._labelled.add(info["ref"])
            else:
                cx = at[0] - 10 if d == "src" else at[0] + 10
                at = (at[0] - 0 if d == "src" else at[0], at[1])
                els = [self.usage("offpage_in" if d == "src" else "offpage_out", cx, at[1])]
                self._conn_xy.append((cx, at[1]))
                lab = [_text(info["label"], cx, at[1] - 4.6, size=1.9, align=C.TextAlignment.CENTERBOTTOM)]
            grp = [C.Static(id=_id("ST", item.id), elements=els),
                   C.RepresentationGroup(id=_id("RG", node.id), represents=node,
                                         nodePositions=[self.np(node, at)])]
            if lab:
                grp.insert(1, C.OffPageConnectorDescriptionLabel(id=_id("LB", item.id), elements=lab))
            sub.append(C.RepresentationGroup(id=_id("RG", item.id), represents=item, groups=grp))
        # valves on the longest horizontal legs
        pieces = [pts]
        valve_pos = []
        for v in valves:
            leg = _longest_horizontal(pieces[-1])
            if leg is None:
                self.notes.append(f"{v.pipingComponentNumber}: no room for the valve symbol on line {sid}")
                continue
            i, (x0, y0), (x1, y1) = leg
            xm = (x0 + x1) / 2
            d = 1 if x1 > x0 else -1
            vin, vout = (xm - 4 * d, y0), (xm + 4 * d, y0)
            last = pieces.pop()
            pieces += [last[: i + 1] + [vin], [vout] + last[i + 1:]]
            valve_pos.append((v, (xm, y0), vin, vout, 0.0 if d > 0 else 180.0))
            self._valve_xy[v.id] = (xm, y0)
        # node positions for the valves, then pipes between consecutive node positions
        for v, (xm, ym), vin, vout, rot in valve_pos:
            sym = "regulator" if "regulator" in (v.pipingComponentName or "") else "valve"
            sub.append(C.RepresentationGroup(id=_id("RG", v.id), represents=v, groups=[
                C.Static(id=_id("ST", v.id), elements=[self.usage(sym, xm, ym, rot=rot)]),
                C.ValveLabel(id=_id("LB", v.id), elements=[_text(v.pipingComponentNumber, xm, ym + 5.5, size=1.8)]),
                C.RepresentationGroup(id=_id("RG", v.nodes[0].id), represents=v.nodes[0], nodePositions=[self.np(v.nodes[0], vin)]),
                C.RepresentationGroup(id=_id("RG", v.nodes[1].id), represents=v.nodes[1], nodePositions=[self.np(v.nodes[1], vout)])]))
        for k, (pipe, piece) in enumerate(zip(ln["pipes"], pieces)):
            s_np = self.np(pipe.sourceNode, piece[0])
            t_np = self.np(pipe.targetNode, piece[-1])
            cl = C.ConnectorLine(source=s_np, target=t_np, innerPoints=[_pt(*p) for p in piece[1:-1]], stroke=_stroke(0.5))
            arrow = []
            if k == len(ln["pipes"]) - 1 and len(piece) >= 2:
                (xa, ya), (xb, yb) = piece[-2], piece[-1]
                ang = math.degrees(math.atan2(yb - ya, xb - xa))
                ux, uy = (xb - xa), (yb - ya)
                L = math.hypot(ux, uy) or 1
                ax, ay = xb - ux / L * 3.5, yb - uy / L * 3.5
                if self.b.connectors.get(pipe.targetItem.id, {}).get("kind") == "offpage":
                    ax, ay = xb - ux / L * 22, yb - uy / L * 22
                arrow = [C.PipeFlowArrow(id=_id("FA", pipe.id), elements=[self.usage("arrow", ax, ay, rot=ang)])]
            sub.append(C.RepresentationGroup(id=_id("RG", pipe.id), represents=pipe, groups=[C.Static(id=_id("ST", pipe.id), elements=[cl])] + arrow))
        # line label on the longest horizontal leg
        leg = _longest_horizontal(pts)
        (lx0, ly), (lx1, _) = (leg[1], leg[2]) if leg else (pts[0], pts[-1])
        lx = (lx0 + lx1) / 2 if not valve_pos else min(lx0, lx1) + 6
        text = sid + (f"  {ln['size']}" if ln.get("size") else "")
        label = C.PipingNetworkSystemLabel(id=_id("LB", ln["system"].id), elements=[
            _text(text, lx, ly - 2.0, size=1.9, align=C.TextAlignment.LEFTBOTTOM if valve_pos else C.TextAlignment.CENTERBOTTOM)])
        seg_grp = C.RepresentationGroup(id=_id("RG", ln["segment"].id), represents=ln["segment"], groups=sub)
        return C.RepresentationGroup(id=_id("RG", ln["system"].id), represents=ln["system"], groups=[label, seg_grp])

    def np(self, node, at):
        """The one PipingNodePosition of `node` (created at `at` the first time)."""
        if node.id not in self._np:
            self._np[node.id] = C.PipingNodePosition(id=_id("NP", node.id), position=_pt(*at), node=node)
        return self._np[node.id]

    # ------------------------------------------------------------------ instruments
    def instrument_groups(self):
        out, placed = [], []
        for lid, info in self.b.pif_info.items():
            l, pif = info["loop"], info["pif"]
            anchor = self._anchor(l.get("measured_on"))
            v = info.get("valve")
            if v is not None and v.id in self._valve_xy and (l.get("final_element") or {}).get("at") == l.get("measured_on"):
                vx, vy = self._valve_xy[v.id]
                anchor = (vx - 13, vy)
            if anchor is None:
                fe = (l.get("final_element") or {}).get("at")
                anchor = self._anchor(fe)
            if anchor is None:
                self.notes.append(f"{lid} {l['letters']}: {l['function']} (location not on this sheet)")
                continue
            busy = lambda x, y: any(abs(x - px) < 13 and abs(y - py) < 13 for px, py in placed) or self._hits_line(x, y)  # noqa: E731
            on_line = l.get("measured_on") not in self.pos
            cands = [(anchor[0], anchor[1] - 18)] + ([(anchor[0], anchor[1] + 18)] if on_line else [])
            cands += [(anchor[0] + 13 * i * sgn, anchor[1] - 18 - 4 * j) for j in range(4) for i in range(1, 6) for sgn in (1, -1)]
            bx, by = next((c for c in cands if not busy(*c)), cands[0])
            below = by > anchor[1]
            placed.append((bx, by))
            els = [self.usage("bubble" if info["group"] == "loops" else "bubble_local", bx, by),
                   _poly(([(bx, by - 5.5), (bx, anchor[1] + 1.5)] if below else [(bx, by + 5.5), (bx, anchor[1] - 1.5)]) if abs(bx - anchor[0]) < 0.1
                         else [(bx, by + 5.5), (bx, by + 9), (anchor[0], by + 9), (anchor[0], anchor[1] - 1.5)], w=0.25, color=BLUE)]
            target = None
            fe = l.get("final_element") or {}
            if info.get("valve") is not None:
                target = self._valve_top(info["valve"])
            elif fe.get("type") in ("power", "vfd", "utility_valve") and fe.get("at") in self.pos:
                ex, ey = self.pos[fe["at"]]
                target = (ex, ey - self.box[fe["at"]][1] / 2 - 1)
            if target:
                tx, ty = target
                if below and abs(tx - bx) < 20 and ty < by:
                    ty = target[1] + 8.5 + 3   # valve under the bubble's line: come in from below the valve body
                els.append(_poly([(bx + 5.5, by), (tx, by), (tx, ty)], w=0.25, color=BLUE, dash=C.DashStyle.DASH))
                if fe.get("type") in ("power", "vfd", "utility_valve"):
                    tag = fe.get("label") or {"power": "kW", "vfd": "VFD", "utility_valve": "CW"}[fe["type"]]
                    els.append(_text(tag, target[0] + 1.5, target[1] - 2.5, size=1.6, color=BLUE, align=C.TextAlignment.LEFTCENTER))
            letters = l["letters"]
            num = lid
            lab = [_text(letters, bx, by - 2.3, size=2.0, color=BLUE), _text(num, bx, by + 2.6, size=1.7, color=BLUE)]
            self._bubble[lid] = (bx, by)
            out.append(C.RepresentationGroup(id=_id("RG", pif.id), represents=pif, groups=[
                C.Static(id=_id("ST", pif.id), elements=els), C.ProcessInstrumentationFunctionLabel(id=_id("LB", pif.id), elements=lab)]))
        # cascade links between bubbles
        for lp in self.b.loops:
            a, b = (p.processInstrumentationFunctionNumber for p in lp.processInstrumentationFunctions)
            if a in self._bubble and b in self._bubble:
                (ax, ay), (bx, by) = self._bubble[a], self._bubble[b]
                out.append(C.RepresentationGroup(id=_id("RG", lp.id), represents=lp, groups=[C.Static(id=_id("ST", lp.id), elements=[
                    _poly([(ax, ay - 5.5), (ax, ay - 8), (bx, ay - 8), (bx, by - 5.5)], w=0.25, color=BLUE, dash=C.DashStyle.DASH)])]))
        return out

    def _hits_line(self, x, y, r=7.5):
        for pts in self.routes.values():
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                if abs(y0 - y1) < 1e-6 and min(x0, x1) - r < x < max(x0, x1) + r and abs(y - y0) < r:
                    return True
                if abs(x0 - x1) < 1e-6 and min(y0, y1) - r < y < max(y0, y1) + r and abs(x - x0) < r:
                    return True
        for v, (vx, vy) in self.pos.items():
            w, h = self.box[v]
            if abs(x - vx) < w / 2 + r and abs(y - vy) < h / 2 + r:
                return True
        for cx, cy in self._conn_xy:
            if abs(x - cx) < 10 + r and abs(y - cy) < 4 + r + 3:
                return True
        for vx, vy in self._valve_xy.values():
            if abs(x - vx) < 4 + r and vy - 9 - r < y < vy + 3 + r:
                return True
        return False

    def plant_top_of(self, anchor):
        return anchor[1] - 18

    def _anchor(self, ref):
        if ref is None:
            return None
        if ref in self.pos:
            x, y = self.pos[ref]
            return (x, y - self.box[ref][1] / 2)
        if ref in self.routes:
            leg = _longest_horizontal(self.routes[ref])
            if leg:
                (x0, y0), (x1, _) = leg[1], leg[2]
                return (min(x0, x1) + abs(x1 - x0) * 0.25, y0)
            (x0, y0), (x1, y1) = self.routes[ref][0], self.routes[ref][1]
            return ((x0 + x1) / 2, (y0 + y1) / 2)
        return None

    def _valve_top(self, valve):
        if valve.id in self._valve_xy:
            vx, vy = self._valve_xy[valve.id]
            return (vx, vy - 8.5)
        for sid, ln in self.b.lines.items():
            if valve in ln["valves"] and sid in self.routes:
                leg = _longest_horizontal(self.routes[sid])
                if leg:
                    (x0, y0), (x1, _) = leg[1], leg[2]
                    return ((x0 + x1) / 2, y0 - 8.5)
        return None

    # ------------------------------------------------------------------ border, title block, notes
    def _note_lines(self):
        ins, lines = self.b._ins, []
        for iid, il in (ins.get("interlocks") or {}).items():
            lines.append(f"{iid}: {il['cause']} -> {il['action']}" + (f"  (via {il['uses']})" if il.get("uses") else ""))
        for g in ins.get("gaps") or []:
            lines.append("NOTE: " + g)
        return lines + ["NOTE: " + n for n in self.notes]

    def _note_height(self):
        return 8 + 3.4 * (len(self._note_lines()) + 1)

    def border(self, W, H, paper):
        sc = self.b.scope
        els = [_poly(_rect_xy(MARGIN, MARGIN, W - MARGIN, H - MARGIN), closed=True, w=0.7)]
        # title block, bottom right
        tw, th = 180, 34
        x0, y0 = W - MARGIN - tw, H - MARGIN - th
        els.append(_poly(_rect_xy(x0, y0, W - MARGIN, H - MARGIN), closed=True, w=0.5))
        for yy in (y0 + 10, y0 + 18, y0 + 26):
            els.append(_poly([(x0, yy), (W - MARGIN, yy)], w=0.25))
        els += [
            _text("pcc-ng  |  CO2 capture from NGCC flue gas, VTSA on zeolite 13X", x0 + 3, y0 + 5, size=3.0, align=C.TextAlignment.LEFTCENTER),
            _text(f"P&ID  {sc['title']}", x0 + 3, y0 + 14, size=2.6, align=C.TextAlignment.LEFTCENTER),
            _text(f"Drawing PCC-PID-{sc['area']:02d}   from PCC-SIM-001   sheet {paper}   DEXPI 2.0.1", x0 + 3, y0 + 22, size=2.0, align=C.TextAlignment.LEFTCENTER),
            _text("GENERATED FROM CODE (python -m pac dexpi export). Do not edit: change the YAML and regenerate.", x0 + 3, y0 + 30, size=1.8, align=C.TextAlignment.LEFTCENTER, color=GREY),
        ]
        # notes box, bottom left
        notes = self._note_lines()
        if notes:
            ny = self.plant_bot + 14
            els.append(_text("INTERLOCKS AND NOTES", MARGIN + 6, ny, size=2.4, align=C.TextAlignment.LEFTCENTER))
            for i, n in enumerate(notes):
                els.append(_text(n[:150], MARGIN + 6, ny + 4 + 3.4 * (i + 1) - 1, size=1.8, align=C.TextAlignment.LEFTCENTER))
        # legend
        lx, ly = MARGIN + 6, MARGIN + 8
        els += [_text("Legend: solid = process line (number, size); dashed blue = instrument signal; circle with bar = DCS function, plain circle = field indicator; "
                      "pentagon = off-page connector (other sheet); dot = junction; kW / VFD = heater power / drive speed; CW / HPS / LPS / BFW / REF / HTR = ground water / HP steam / LP steam / boiler feed water / refrigerant / heating-medium valve as final element.",
                      lx, ly, size=1.8, align=C.TextAlignment.LEFTCENTER, color=GREY)]
        return C.Border(id=_id("BD", self.b.name), elements=els)


def _rect_xy(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _simplify(pts):
    out = []
    for p in pts:
        p = (round(p[0], 2), round(p[1], 2))
        if out and p == out[-1]:
            continue
        if len(out) >= 2 and ((out[-2][0] == out[-1][0] == p[0]) or (out[-2][1] == out[-1][1] == p[1])):
            out[-1] = p
            continue
        out.append(p)
    return out


def _longest_horizontal(pts, min_len=14):
    best = None
    for i in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        if abs(y0 - y1) < 1e-6 and abs(x1 - x0) >= min_len and (best is None or abs(x1 - x0) > abs(best[2][0] - best[1][0])):
            best = (i, (x0, y0), (x1, y1))
    return best

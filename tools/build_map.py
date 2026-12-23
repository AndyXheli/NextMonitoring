"""Rebuilds app/static/world.json from Natural Earth data (public domain), as packaged by world-atlas.
Usage: python tools/build_map.py countries-50m.json     (needs: pip install pycountry)"""
import json
import os
import sys

import pycountry

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import geo

t = json.load(open(sys.argv[1]))
(sx, sy), (dx, dy) = t["transform"]["scale"], t["transform"]["translate"]
arcs = []
for a in t["arcs"]:
    x = y = 0
    pts = []
    for p in a:
        x, y = x + p[0], y + p[1]
        pts.append((x * sx + dx, y * sy + dy))
    arcs.append(pts)


def ring(ids):
    pts = []
    for i in ids:
        a = arcs[i] if i >= 0 else arcs[~i][::-1]
        pts += a[1:] if pts else a
    out, prev = [], None
    for lon, lat in pts:
        lon = geo.shift(lon)
        if prev is not None:  # stay on one side of the edge instead of jumping across the map
            lon += 360 * round((prev - lon) / 360)
        prev = lon
        x, y = geo.project(lat, lon, shifted=True)
        p = (round(x * 2) / 2, round(y * 2) / 2)
        if not out or out[-1] != p:
            out.append(p)
    xs, ys = [p[0] for p in out], [p[1] for p in out]
    if len(out) < 4 or max(xs) - min(xs) + max(ys) - min(ys) < 2:
        return ""
    return "M" + "L".join(f"{x:g} {y:g}" for x, y in out) + "Z"


shapes = []
for g in t["objects"]["countries"]["geometries"]:
    if g.get("id") == "010" or not g.get("arcs"):  # no Antarctica
        continue
    polys = [g["arcs"]] if g["type"] == "Polygon" else g["arcs"]
    c = pycountry.countries.get(numeric=str(g.get("id")).zfill(3)) if g.get("id") else None
    d = "".join(ring(r) for p in polys for r in p)
    if d:
        shapes.append([c.alpha_2 if c else "", d])
json.dump({"w": geo.MAP_W, "h": geo.MAP_H, "shapes": shapes}, open("app/static/world.json", "w"), separators=(",", ":"))

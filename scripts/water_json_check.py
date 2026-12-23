"""Check an exported water.json against its water.png, computed apart from the exporter."""

import json
import math
from pathlib import Path

import numpy as np

from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.world import WorldDefinition


def grid(world, region, listed):
    """Listed positions as columns and rows of the region, computed apart from the exporter."""
    points = np.array(listed, dtype=float)
    if world.geometry == "sphere":  # azimuthal equidistant about the region's anchor, y south
        lon, lat = np.deg2rad(points).T
        away, parallel = lon - math.radians(region.anchor_lon), math.radians(region.anchor_lat)
        east = np.cos(lat) * np.sin(away)
        north = math.cos(parallel) * np.sin(lat) - math.sin(parallel) * np.cos(lat) * np.cos(away)
        cosine = math.sin(parallel) * np.sin(lat) + math.cos(parallel) * np.cos(lat) * np.cos(away)
        flat = np.hypot(east, north)
        scale = world.radius_m * np.arctan2(flat, cosine) / np.maximum(flat, 1e-300)
        points = np.stack((east * scale, -north * scale), axis=1)
    elif world.boundary == "wrap_x":  # any whole turn of a shape is the same shape
        middle = region.x_m + region.width / 2
        points[:, 0] -= np.rint((points[:, 0].mean() - middle) / world.width_m) * world.width_m
    return points - (region.x_m, region.y_m)


def within(shape, lines, reach):
    """Pixels whose centre is within reach of any segment of the lines."""
    mask = np.zeros(shape, dtype=bool)
    limit = np.array(shape[::-1]) - 1
    for line in lines:
        for a, b in zip(line[:-1], line[1:], strict=True):
            low = np.maximum(np.floor(np.minimum(a, b) - reach - 1), 0).astype(int)
            high = np.minimum(np.ceil(np.maximum(a, b) + reach + 1), limit).astype(int)
            if (low > high).any():
                continue
            x, y = np.meshgrid(np.arange(low[0], high[0] + 1), np.arange(low[1], high[1] + 1))
            step = b - a
            px, py = x + 0.5 - a[0], y + 0.5 - a[1]
            u = np.clip((px * step[0] + py * step[1]) / max(float(step @ step), 1e-12), 0, 1)
            mask[y, x] |= np.hypot(px - u * step[0], py - u * step[1]) <= reach
    return mask


def filled(shape, ring):
    """Pixels whose centre is inside the closed ring."""
    a, b = ring, np.roll(ring, -1, axis=0)
    mask = np.zeros(shape, dtype=bool)
    x = np.arange(shape[1]) + 0.5
    for row in range(shape[0]):
        y = row + 0.5
        crosses = (a[:, 1] > y) != (b[:, 1] > y)
        p, q = a[crosses], b[crosses]
        at = np.sort(p[:, 0] + (y - p[:, 1]) / (q[:, 1] - p[:, 1]) * (q[:, 0] - p[:, 0]))
        mask[row] = (len(at) - np.searchsorted(at, x)) % 2
    return mask


def assert_json_matches_png(world: WorldDefinition, region: Region, directory: Path) -> None:
    """Both ways, to the tolerance water.json states."""
    category = read_png(directory / "water.png")[0]
    document = json.loads((directory / "water.json").read_bytes())
    tolerance = document["geometry_tolerance_m"]
    assert tolerance == 1.0
    narrow = document["min_river_half_width_m"]
    shape = category.shape
    listed, deep = {}, {}  # per category: pixels near or inside its geometry; surely inside it
    for code in (1, 2, 3):
        listed[code], deep[code] = np.zeros(shape, dtype=bool), np.zeros(shape, dtype=bool)
    for feature in document["features"]:
        code = {"sea": 1, "lake": 2}.get(feature["kind"], 3)
        for name in ("polygons", "banks"):
            for points in feature.get(name, []):
                ring = grid(world, region, points)
                inside = filled(shape, ring)
                edge = within(shape, [np.vstack((ring, ring[:1]))], tolerance)
                listed[code] |= inside | edge
                deep[code] |= inside & ~edge
        if code == 3 and feature["width_m"] > 0:
            line = grid(world, region, feature["line"])
            listed[3] |= within(shape, [line], narrow + tolerance)
            course = within(shape, [line], 0.25)
            assert category[course].all(), feature["id"]
    for code in (1, 2, 3):
        stray = (category == code) & ~listed[code]
        assert not stray.any(), (code, np.argwhere(stray)[:5].tolist(), int(stray.sum()))
        allowed = (category > 0) & (category <= code)  # sea over lake over river
        missing = deep[code] & ~allowed
        assert not missing.any(), (code, np.argwhere(missing)[:5].tolist(), int(missing.sum()))

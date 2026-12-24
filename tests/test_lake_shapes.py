"""Shores of new small lakes, and the ground beside every lake."""

from dataclasses import replace

import numpy as np
import pytest

from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.lake_shapes import lake_shape
from pixel_world.overview import anchor_distance_m
from pixel_world.water_refinement import (
    CellAddress,
    WaterFootprint,
    _footprint_intersects,
    refine_patch,
    root_cells,
)
from test_conditioning import assert_submerged, backbone, dry, refined, river, square, world
from test_displacement import packed_lakes

BANK = 1 / 16
GROUPS = [
    (5,),
    (5, 6),
    (5, 9),
    (5, 6, 9),
    (4, 5, 6, 7),
    (1, 5, 6, 10),
    (0, 1, 2, 5, 8, 9, 10),
    (0, 1, 2, 4, 6, 8, 9, 10),  # a ring of cells round a dry one
    tuple(range(12)),
    tuple(range(16)),
]


def area(ring):
    x, y = np.asarray(ring).T
    return abs(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2


def depth(part, points):
    """How far each point is inside a convex ring; negative outside."""
    a = np.asarray(part)
    a = a[np.any(a != np.roll(a, -1, axis=0), axis=1)]
    step = np.roll(a, -1, axis=0) - a
    x, y = (points[:, None] - a).transpose(2, 0, 1)
    side = (step[:, 0] * y - step[:, 1] * x) / np.hypot(*step.T)
    turn = a[:, 0] @ np.roll(a[:, 1], -1) - a[:, 1] @ np.roll(a[:, 0], -1)
    return (side * np.sign(turn)).min(axis=1)


def holds(ring, point):
    a = np.asarray(ring)
    b = np.roll(a, -1, axis=0)
    spans = (a[:, 1] > point[1]) != (b[:, 1] > point[1])
    a, b = a[spans], b[spans]
    at = a[:, 0] + (point[1] - a[:, 1]) / (b[:, 1] - a[:, 1]) * (b[:, 0] - a[:, 0])
    return np.count_nonzero(at > point[0]) % 2 == 1


@pytest.mark.parametrize(
    "group,seed",
    [(group, seed) for group in GROUPS for seed in range(6)]
    + [((5, 6), 91)],  # the shore comes too close here if discs do not keep clear of the bank
)
def test_a_lake_is_one_piece_in_its_cells_and_holds_its_outlet(group, seed):
    source = group[seed % len(group)]
    outline, parts = lake_shape(group, source, BANK, np.random.default_rng(seed))
    assert (outline, parts) == lake_shape(group, source, BANK, np.random.default_rng(seed))
    assert len(set(outline)) == len(outline)
    points = np.random.default_rng(1).uniform(-0.1, 4.1, (500, 2))
    covered = np.max([depth(part, points) for part in parts], axis=0) > 0
    assert covered.tolist() == [holds(outline, point) for point in points]
    # A corner halfway along another part's edge would open a slit there by rounding.
    corners = np.array(sorted({p for part in parts for p in part} - set(outline)))
    inside = np.array([depth(part, corners) for part in parts])
    own = np.array([[tuple(p) in part for p in corners.tolist()] for part in parts])
    halfway = ((abs(inside) < 1e-9) & ~own).any(axis=0)
    assert (inside.max(axis=0)[halfway] > 1e-4).all()
    assert holds(outline, (source % 4 + 0.5, source // 4 + 0.5))
    for part in parts:
        step = np.roll(part, -1, axis=0) - part
        turn = step[:, 0] * np.roll(step[:, 1], -1) - step[:, 1] * np.roll(step[:, 0], -1)
        assert (turn >= -1e-12).all() or (turn <= 1e-12).all()
    # Dense points along the shore keep the bank from every side the lake does not cross.
    ring = np.asarray(outline)
    t = np.linspace(0, 1, 9)[:, None, None]
    points = (ring + t * (np.roll(ring, -1, axis=0) - ring)).reshape(-1, 2)
    for x in range(-1, 5):
        for y in range(-1, 5):
            if 0 <= x < 4 and 0 <= y < 4 and x + 4 * y in group:
                continue
            gap = np.maximum(abs(points - (x + 0.5, y + 0.5)) - 0.5, 0)
            assert np.hypot(*gap.T).min() >= BANK


@pytest.mark.parametrize("group", GROUPS)
def test_a_lake_has_no_neck_and_is_not_a_strip(group):
    axis = np.arange(0.02, 4, 0.04)
    for seed in range(6):
        outline, parts = lake_shape(group, group[-1], BANK, np.random.default_rng(seed))
        grid = np.stack(np.meshgrid(axis, axis), axis=-1).reshape(-1, 2)
        ring = np.asarray(outline)
        grid = grid[np.max([depth(part, grid) for part in parts], axis=0) > 0]
        # Distance to the shore; its corners are closer together than this can tell apart.
        shore = np.hypot(*(grid[:, None] - ring).transpose(2, 0, 1)).min(axis=1)
        length = np.hypot(*(ring[:, None] - ring).transpose(2, 0, 1)).max()
        assert 2 * shore.max() > 0.33 * length
        core = {tuple(p) for p in np.rint((grid[shore > 0.1] - 0.02) / 0.04).astype(int).tolist()}
        queue = [core.pop()]
        for x, y in queue:
            beside = {(x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)} & core
            core -= beside
            queue.extend(beside)
        assert not core


def test_shores_do_not_follow_the_cells():
    along = total = 0.0
    fill = []
    for group in GROUPS:
        for seed in range(12):
            outline, _ = lake_shape(group, group[0], BANK, np.random.default_rng(seed))
            ring = np.asarray(outline)
            step = np.roll(ring, -1, axis=0) - ring
            length = np.hypot(*step.T)
            slant = np.degrees(np.arctan2(*np.sort(abs(step), axis=1).T))
            along += length[slant < 10].sum()
            total += length.sum()
            fill.append(area(outline) / np.ptp(ring, axis=0).prod())
    # The rounded cells of 0.12.0 had about 0.6 and 0.8 here; an ellipse fills 0.785.
    assert along / total < 0.5
    assert np.mean(fill) < 0.76


def test_no_new_lake_lies_in_a_cell_that_an_earlier_lake_touches():
    cells, water = packed_lakes()
    base = water_model(water.world)[0]
    shapes = {s.vertices: s for cell in cells for s in cell.footprints}
    shapes |= {s.vertices: s for s in water.footprints}
    lakes = [(s, int(s.parent_id.split(":")[-3])) for s in shapes.values() if s.kind == "lake"]
    new = [(s, level) for s, level in lakes if s.parts]
    checked = 0
    for lake, level in new:
        *_, x, y = lake.parent_id.split(":")
        cell = CellAddress("flat", level, int(x), int(y))
        for other, earlier in lakes:
            if earlier < level or not other.parts:
                checked += 1
                assert not _footprint_intersects(base, cell, other)
    assert checked


@pytest.mark.usefixtures("undisplaced")
def test_what_is_left_of_a_depression_beside_its_lake_gets_no_lake():
    base = backbone(world(overview_resolution=1), min_river_area_m2=1)
    parent = next(p for p in root_cells(base) if p.anchor is not None)
    ground = np.full(16, parent.surface_m + 20)
    ground[0] = parent.surface_m - 10
    x, y = (4000 * i for i in (parent.address.x, parent.address.y))
    earlier = square("lake:a", "lake", x + 3600, y + 100, 100, parent.surface_m)
    lakes = [
        refine_patch(base, replace(parent, footprints=shapes), ground).footprints
        for shapes in ((), (earlier,))
    ]
    assert lakes[0] and not lakes[1]


def test_an_outlet_leaves_its_lake_without_crossing_it():
    _, water = packed_lakes()
    features = {f.feature_id: f for f in water.features}
    lakes = [s for s in water.footprints if s.parts]
    assert lakes
    for lake in lakes:
        path = np.asarray(features[lake.feature_id].outlet_geometry)[:, :2]
        t = np.linspace(0, 1, 50)[:, None, None]
        points = (path[:-1] + t * np.diff(path, axis=0)).reshape(-1, 2)
        for part in lake.parts:
            assert depth(np.asarray(part)[:, :2], points).max() < 0.01


@pytest.mark.usefixtures("undisplaced")
def test_ground_beside_a_lake_is_never_below_its_surface():
    base = dry()
    lakes = [
        square("lake:a", "lake", 9000, 9000, 100, 120.0),
        square("lake:b", "lake", 9104, 9000, 100, 118.0),  # a narrow strip away
    ]
    conditioner = WaterConditioner(base, refined(base, footprints=lakes))
    axis = np.arange(8850.5, 9400)
    x, y = np.meshgrid(axis, axis)
    ground = np.random.default_rng(3).uniform(108, 130, x.shape)
    height = (ground - base.world.height_min_m) / base.world.height_range_m
    result = conditioner.apply(x, y, height)
    lake, surface = conditioner.sample(x, y)
    metres = base.world.height_min_m + np.rint(result * 65535) / 65535 * base.world.height_range_m
    anchor = anchor_distance_m(base.world, x, y) < 1
    wet = (lake == 2) & ~anchor
    assert (metres[wet] < surface[wet]).all()
    for level in (120.0, 118.0):
        wet = surface == level
        beside = np.zeros_like(wet)
        beside[1:] |= wet[:-1]
        beside[:-1] |= wet[1:]
        beside[:, 1:] |= wet[:, :-1]
        beside[:, :-1] |= wet[:, 1:]
        beside &= (lake == 0) & ~anchor
        assert beside.any() and (metres[beside] >= level).all()
    # The raised bank ends where the lowered one does, and tiles agree.
    gap = np.hypot(
        np.maximum(np.maximum(9000 - x, x - 9204), 0), np.maximum(np.maximum(9000 - y, y - 9100), 0)
    )
    assert np.array_equal(result[gap >= 128], height[gap >= 128])
    tile = np.s_[100:300, 90:210]
    assert np.array_equal(conditioner.apply(x[tile], y[tile], height[tile]), result[tile])


@pytest.mark.usefixtures("undisplaced")
@pytest.mark.parametrize("level", [120.0, 118.0])
@pytest.mark.parametrize("ground", [110.0, 128.0])
def test_no_edge_shows_where_the_banks_of_two_lakes_meet(level, ground):
    base = dry()
    lakes = [
        square("lake:a", "lake", 9000, 9000, 100, 120.0),
        square("lake:b", "lake", 9200, 9000, 100, level),
    ]
    x = np.arange(9104.5, 9196)
    height = np.full(x.shape, (ground - base.world.height_min_m) / base.world.height_range_m)
    conditioner = WaterConditioner(base, refined(base, footprints=lakes))
    result = conditioner.apply(x, np.full(x.shape, 9050.5), height) * base.world.height_range_m
    assert abs(np.diff(result, n=2)).max() < 0.02


@pytest.mark.usefixtures("undisplaced")
@pytest.mark.parametrize("kind", ["lake", "sea", "river"])
def test_a_new_lake_keeps_its_bed_beside_higher_backbone_water(kind):
    base = dry()
    cells, channel = root_cells(base), []
    if kind == "river":
        channel = [river("river:a", [(9080, 8900), (9080, 9200)], [125.0, 125.0], 20.0)]
    else:
        higher = square("backbone:a", kind, 9000, 9000, 100, 125.0)
        cells = (replace(cells[0], footprints=(higher,)), *cells[1:])
    lake = square("lake:b", "lake", 9130, 9000, 60, 120.0)
    conditioner = WaterConditioner(base, refined(base, channel, [lake]), cells)
    x, y = np.meshgrid(np.arange(9050.5, 9240), np.arange(8960.5, 9100))
    away = anchor_distance_m(base.world, x, y) > 1
    for ground in (110.0, 128.0):
        height = np.full(x.shape, (ground - base.world.height_min_m) / base.world.height_range_m)
        category, surface = assert_submerged(base, conditioner, x[away], y[away], height[away])
        assert set(np.unique(category)) == {0, 2} | {{"sea": 1, "lake": 2, "river": 3}[kind]}
        assert set(surface[category > 0]) == {120.0, 125.0}
        # Between the two waters the ground is no cliff, and it is not below the lake at its shore.
        result = conditioner.apply(x, y, height)
        metres = base.world.height_min_m + result * base.world.height_range_m
        between = metres[y[:, 0] == 9030.5][0, (x[0] > 9100) & (x[0] < 9130)]
        assert between[-1] >= 120 and abs(np.diff(between)).max() < 1
        part = np.s_[40:, 60:120]
        assert np.array_equal(conditioner.apply(x[part], y[part], height[part]), result[part])


@pytest.mark.usefixtures("undisplaced")
def test_a_shore_high_above_its_ground_reaches_the_level_of_the_lake():
    base = dry()
    lake = square("lake:a", "lake", 9000.4, 9000.4, 100, 120.0)
    conditioner = WaterConditioner(base, refined(base, footprints=[lake]))
    # A neighbouring pixel can lie more than one metre away in the displaced frame.
    x = np.array([8996.5, 8999.5, 9101.5, 9104.3])
    y = np.full(4, 9050.5)
    assert anchor_distance_m(base.world, x, y).min() > 1
    result = np.rint(conditioner.apply(x, y, np.zeros(4)) * 65535) / 65535
    metres = base.world.height_min_m + result * base.world.height_range_m
    assert (conditioner.sample(x, y)[0] == 0).all() and (metres >= 120).all()


@pytest.mark.usefixtures("undisplaced")
def test_raising_a_shore_leaves_overview_anchors_and_sea_shores_alone():
    base = dry(world(overview_resolution=32))
    size = base.world.width_m / 32
    x = np.array([10.5 * size, 10.5 * size + 5])
    y = np.full(2, 10.5 * size)
    assert anchor_distance_m(base.world, x, y)[0] < 1e-9
    height = np.zeros(2)
    lake = square("lake:a", "lake", float(x[0]) + 10, float(y[0]) - 50, 100, 120.0)
    raised = WaterConditioner(base, refined(base, footprints=[lake])).apply(x, y, height)
    assert raised[0] == 0 and raised[1] > 0
    sea = square("sea:a", "sea", float(x[0]) + 10, float(y[0]) - 50, 100, 120.0)
    assert not WaterConditioner(base, refined(base, footprints=[sea])).apply(x, y, height).any()


@pytest.mark.usefixtures("undisplaced")
def test_a_bank_keeps_texture_without_digging_and_slopes_down_to_a_river():
    base = dry()
    lake = square("lake:a", "lake", 9000, 9000, 200, 120.0)
    stream = river("river:a", [(9260, 8900), (9260, 9300)], [117.0, 117.0], 2.0)
    conditioner = WaterConditioner(base, refined(base, [stream], [lake]))
    x, y = np.meshgrid(np.arange(8990.5, 9400), np.arange(9050.5, 9150))
    height = np.full(x.shape, (117.0 - base.world.height_min_m) / base.world.height_range_m)
    bumps = np.sin(np.arange(x.size)) / base.world.height_range_m
    plain = conditioner.apply(x, y, height)
    rough = conditioner.apply(x, y, height, texture=lambda at: bumps[at])
    wet = conditioner.sample(x, y)[0] > 0
    change = (rough - plain) * base.world.height_range_m
    assert (change >= 0).all() and change[wet | (x > 9328)].max() == 0
    assert change.max() > 0.5 and change[(x > 8999) & (x < 9201)].max() < 0.01
    # The ground was flat, so every slope is the bank's own; at overview anchors nothing rises.
    dry_ground = ~wet & (anchor_distance_m(base.world, x, y) > 1)
    slope = abs(np.diff(plain, axis=1)) * base.world.height_range_m
    assert plain.max() > height.max()
    assert slope[dry_ground[:, 1:] & dry_ground[:, :-1]].max() < 0.25


@pytest.mark.usefixtures("undisplaced")
def test_the_bed_of_a_lake_slopes_down_from_its_shore():
    base = dry()
    whole = square("lake:a", "lake", 9000, 9000, 200, 120.0)
    x, y = np.meshgrid(np.arange(8990.25, 9210, 0.5), np.arange(9050.5, 9150))
    height = np.full(x.shape, (110.0 - base.world.height_min_m) / base.world.height_range_m)
    result = WaterConditioner(base, refined(base, footprints=[whole])).apply(x, y, height)
    metres = base.world.height_min_m + result * base.world.height_range_m
    inside = np.minimum(x - 9000, 9200 - x)
    away = anchor_distance_m(base.world, x, y) > 1
    under = (inside > 0) & away
    assert (metres[under] < 120).all() and (metres[under & (inside < 1)] > 119.9).all()
    assert (result[inside >= 24] == height[inside >= 24]).all()
    assert (result[anchor_distance_m(base.world, x, y) == 0] == height[0, 0]).all()
    slope = abs(np.diff(metres, axis=1)) / 0.5
    assert slope[away[:, 1:] & away[:, :-1]].max() < 0.7  # 10 m over 24 m
    # No ridge where two polygons of the lake meet.
    halves = [
        replace(whole, vertices=tuple((*corner, 0.0) for corner in ring))
        for ring in (
            ((9000, 9000), (9090, 9000), (9090, 9200), (9000, 9200)),
            ((9090, 9000), (9200, 9000), (9200, 9200), (9090, 9200)),
        )
    ]
    split = WaterConditioner(base, refined(base, footprints=halves)).apply(x, y, height)
    np.testing.assert_allclose(split, result, rtol=0, atol=1e-12)
    sea = WaterConditioner(base, refined(base, footprints=[replace(whole, kind="sea")]))
    assert (sea.apply(x, y, height) <= height).all()


@pytest.mark.usefixtures("undisplaced")
def test_a_bed_rises_towards_the_shore_but_not_where_parts_of_the_lake_meet():
    base = dry()
    outline, parts = lake_shape(tuple(range(16)), 5, BANK, np.random.default_rng(0))

    def placed(ring):
        return tuple((8000 + 200 * x, 8000 + 200 * y, 0.0) for x, y in ring)

    lake = WaterFootprint(
        "lake:a", "lake", placed(outline), 120.0, "flat:0:0:0", tuple(map(placed, parts))
    )
    x, y = np.meshgrid(np.arange(8000.5, 8800, 8), np.arange(8000.5, 8800, 8))
    height = np.full(x.shape, (110.0 - base.world.height_min_m) / base.world.height_range_m)
    conditioner = WaterConditioner(base, refined(base, footprints=[lake]))
    rise = conditioner.apply(x, y, height) - height
    a = np.asarray(lake.vertices)[:, :2]
    step = np.roll(a, -1, axis=0) - a
    away = np.stack((x, y), axis=-1)[..., None, :] - a
    t = np.clip((away * step).sum(axis=-1) / (step**2).sum(axis=-1), 0, 1)
    shore = np.hypot(*np.moveaxis(away - t[..., None] * step, -1, 0)).min(axis=-1)
    wet = conditioner.sample(x, y)[0] == 2
    middle = wet & (shore > 24)
    assert middle.any() and (rise[middle] == 0).all()
    near = wet & (shore < 12) & (anchor_distance_m(base.world, x, y) > 1)
    assert near.any() and (rise[near] > 0).all()

"""Shores of new small lakes, and the ground beside every lake."""

import numpy as np
import pytest

from pixel_world.conditioning import WaterConditioner
from pixel_world.lake_shapes import lake_shape
from pixel_world.overview import anchor_distance_m
from test_conditioning import dry, refined, square, world
from test_displacement import packed_lakes, separated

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


@pytest.mark.parametrize("group", GROUPS)
@pytest.mark.parametrize("seed", range(6))
def test_a_lake_is_one_piece_in_its_cells_and_holds_its_outlet(group, seed):
    source = group[seed % len(group)]
    outline, parts = lake_shape(group, source, BANK, 0.0, np.random.default_rng(seed))
    assert (outline, parts) == lake_shape(group, source, BANK, 0.0, np.random.default_rng(seed))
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
            # The shore cuts a corner between two points that each keep the bank.
            assert np.hypot(*gap.T).min() >= BANK / 2**0.5 - 1e-3


@pytest.mark.parametrize("least", [0.6, 0.7])
def test_a_lake_near_the_minimum_area_still_reaches_it(least):
    for seed in range(20):
        outline, _ = lake_shape((5, 6), 5, BANK, 1.05 * least, np.random.default_rng(seed))
        assert area(outline) >= 2 * least


def test_shores_do_not_follow_the_cells():
    along = total = 0.0
    fill = []
    for group in GROUPS:
        for seed in range(12):
            outline, _ = lake_shape(group, group[0], BANK, 0.0, np.random.default_rng(seed))
            ring = np.asarray(outline)
            step = np.roll(ring, -1, axis=0) - ring
            length = np.hypot(*step.T)
            slant = np.degrees(np.arctan2(*np.sort(abs(step), axis=1).T))
            along += length[slant < 10].sum()
            total += length.sum()
            fill.append(area(outline) / np.ptp(ring, axis=0).prod())
    # The rounded cells of 0.11.0 had 0.63 and 0.77 on real lakes; an ellipse fills 0.785.
    assert along / total < 0.5
    assert np.mean(fill) < 0.72


def test_lakes_with_different_surfaces_have_dry_ground_between_their_parts():
    cells, water = packed_lakes()
    shapes = [s for cell in cells for s in cell.footprints] + list(water.footprints)
    lakes = list({(s.parent_id, s.vertices): s for s in shapes if s.kind == "lake"}.values())
    parts = [[np.asarray(p)[:, :2] for p in s.convex] for s in lakes]
    low = np.array([np.min([p.min(axis=0) for p in part], axis=0) for part in parts])
    high = np.array([np.max([p.max(axis=0) for p in part], axis=0) for part in parts])
    close = 0
    for i, lake in enumerate(lakes):
        for j in np.flatnonzero(np.all((low <= high[i] + 1) & (high >= low[i] - 1), axis=1)):
            if j > i and lakes[j].surface_m != lake.surface_m:
                close += 1
                assert all(separated(a, b) for a in parts[i] for b in parts[j])
    assert close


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

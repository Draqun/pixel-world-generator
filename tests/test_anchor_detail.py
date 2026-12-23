"""Detail of hydrology-enabled worlds: exact at every overview anchor, no trace of the lattice."""

from dataclasses import replace

import numpy as np
import pytest

from pixel_world import regional
from pixel_world.conditioning import water_model
from pixel_world.overview import generate_overview, geography_field, overview_shape
from pixel_world.regional import Region, generate_region
from pixel_world.seeds import step_rng
from pixel_world.world import HydrologyDefinition, WorldDefinition


def make(size_m, *, boundary="bounded", resolution=512, erosion=0, cells=64):
    return WorldDefinition(
        seed=42,
        geometry="flat",
        geography="continent",
        width_m=size_m,
        height_m=size_m,
        boundary=boundary,
        overview_resolution=resolution,
        parameters=(("erosion_iterations", erosion),),
        hydrology=HydrologyDefinition(model="hierarchical-v1", backbone_resolution=cells),
    )


def ball(radius_m, resolution=512):
    return replace(
        make(1000, resolution=resolution, cells=16),
        geometry="sphere",
        width_m=None,
        height_m=None,
        radius_m=radius_m,
    )


def ground(world, first, second):
    """Raw exported ground and its coarse part, in metres."""
    first, second = np.broadcast_arrays(first, second)
    moved = water_model(world)[0].displacement
    carrier, detail = map(moved.positions, moved.carrier_and_detail(first, second))
    coarse = geography_field(world, *carrier, step_rng(world.seed, "world.geography"))
    field = regional._terrain_field(world, first, second, carrier, detail)
    return field * world.height_range_m, coarse.reshape(field.shape) * world.height_range_m


def window(world, x_m, y_m, size, anchor=(None, None)):
    region = Region(x_m, y_m, size, size, *anchor)
    x, y = (start + np.arange(size) + 0.5 for start in (x_m, y_m))
    return np.broadcast_arrays(*regional._positions(world, region, x[None, :], y[:, None]))


def anchors(world):
    rows, columns = overview_shape(world)
    x, y = (np.arange(columns)[None, :] + 0.5) / columns, (np.arange(rows)[:, None] + 0.5) / rows
    if world.geometry == "sphere":
        return -180 + 360 * x, 90 - 180 * y
    return x * world.width_m, y * world.height_m


@pytest.mark.parametrize("boundary", ["bounded", "wrap_x"])
@pytest.mark.parametrize("erosion", [0, 2])
def test_dense_anchors_of_a_whole_world_match_its_overview(boundary, erosion):
    # 31 m between anchors, so each one is the centre of a regional pixel.
    world = make(496, boundary=boundary, resolution=16, erosion=erosion, cells=4)
    pixels = generate_region(world, Region(0, 0, 496, 496))
    assert np.array_equal(pixels[15::31, 15::31], generate_overview(world))


@pytest.mark.parametrize(
    "world",
    [
        make(16_000, boundary="wrap_x"),
        make(4_000_000),
        make(100, resolution=64, cells=4),
        ball(10_000, resolution=64),
        ball(6_371_000, resolution=64),
        ball(1000, resolution=2),
    ],
    ids=["small-wrap", "large", "metre-anchors", "small-sphere", "earth", "two-rows"],
)
def test_detail_is_exactly_zero_at_every_anchor(world):
    first, second = anchors(world)
    field, coarse = ground(world, first, second)
    assert np.array_equal(field, coarse)
    if world.width_m != 100:  # no octave fits between anchors 1.6 m apart
        field, coarse = ground(world, first, second + (90 / 512 if world.radius_m else 3.0))
        assert np.any(field != coarse)


def test_small_worlds_show_no_anchor_lattice():
    world, size = make(16_000), 512
    field, _ = ground(world, *window(world, 6538, 14084, size))
    taper = np.hanning(size)
    power = sum(
        abs(np.fft.fft2((slope - slope.mean()) * taper[:, None] * taper)) ** 2
        for slope in np.gradient(field)
    )
    fx, fy = np.meshgrid(*[np.fft.fftfreq(size) * 31.25] * 2)  # cycles per anchor
    near = 1.6 / size * 31.25
    peak = np.minimum(np.hypot(abs(fx) - 1, fy), np.hypot(fx, abs(fy) - 1)) < near
    around = (abs(np.hypot(fx, fy) - 1) < 0.25) & ~peak
    assert power[peak].mean() < 4 * power[around].mean()  # a gate at the anchors gives 77


def test_large_worlds_keep_their_detail_at_anchors():
    world = make(4_000_000)
    first, second = anchors(world)

    def roughness(shift):
        offset = np.arange(16) - 7.5
        slopes = []
        for row, column in ((200, 180), (260, 200), (300, 240), (240, 170), (320, 190)):
            x = first[0, column] + shift + offset[None, :]
            field, coarse = ground(world, x, second[row, 0] + shift + offset[:, None])
            slopes.append(np.hypot(*np.gradient(field - coarse)).mean())
        return np.mean(slopes)

    assert roughness(0) > 0.6 * roughness(world.width_m / 1024)


@pytest.mark.parametrize("radius_m", [10_000, 100_000])
def test_polar_detail_has_no_rings_and_does_not_fade(radius_m):
    world = ball(radius_m)
    field, coarse = ground(world, *window(world, -200, -200, 400, (30.0, 90.0)))
    detail = field - coarse
    assert max(abs(np.diff(detail, axis=axis)).max() for axis in (0, 1)) < 0.2
    middle = detail[180:220, 180:220]
    assert middle.std() > 0.05


def test_detail_does_not_depend_on_the_batch():
    cases = (
        (make(16_000, boundary="wrap_x"), window(make(16_000, boundary="wrap_x"), -20, 8000, 40)),
        (ball(10_000), window(ball(10_000), -20, -20, 40, (0.0, 90.0))),
        (ball(10_000), window(ball(10_000), -20, -20, 40, (180.0, 75.0))),
    )
    for world, (first, second) in cases:
        whole, _ = ground(world, first, second)
        order = np.random.default_rng(1).permutation(whole.size)
        shuffled, _ = ground(world, first.ravel()[order], second.ravel()[order])
        assert np.array_equal(shuffled, whole.ravel()[order])
        alone, _ = ground(world, first[7:8, 11:12], second[7:8, 11:12])
        assert alone[0, 0] == whole[7, 11]

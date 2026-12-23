"""region-export --biomes: the slope layer, one pixel of context beyond the region."""

import json
from dataclasses import replace

import numpy as np
import pytest

from pixel_world.biomes import encode_slope, region_slope, slope_degrees
from pixel_world.cli import main
from pixel_world.png import read_png
from pixel_world.regional import Region, generate_region
from pixel_world.writer import create_project, write_region
from test_output_readmes import assert_file_table
from test_regional import hashes
from test_world_terrain_water import NORTH, SEAM, disabled, make

WORLDS = {
    "flat": (make("flat", seed=7), Region(2656, 1424, 48, 40)),
    "eroded": (make("flat", seed=7, erosion=2), Region(2656, 1424, 48, 40)),
    "wrap join": (make("wrap", seed=4), Region(4004 - 24, 2848, 48, 40)),
    "cube edge": (make("sphere", seed=4), Region(-24, -20, 48, 40, *SEAM)),
    "pole": (make("sphere", seed=4), Region(-24, -20, 48, 40, *NORTH)),
}


def export(path, world, region, **kwargs):
    if not path.exists():
        create_project(path, world)
    return write_region(path, world, region, **kwargs)


def slope(world, region):
    return region_slope(world, region, generate_region(world, region, margin=1))


def reference(world, region, west=1, east=1, north=1, south=1):
    """NumPy's differences (one-sided at array ends) over a wider export, cropped."""
    wide = replace(
        region,
        x_m=region.x_m - west,
        y_m=region.y_m - north,
        width=region.width + west + east,
        height=region.height + north + south,
    )
    height = generate_region(world, wide) * (world.height_range_m / 65535)
    down, right = np.gradient(height)
    angle = np.degrees(np.arctan(np.hypot(right, down)))
    return encode_slope(angle[north : north + region.height, west : west + region.width])


def test_flat_ground_is_level_and_a_one_in_one_ramp_is_45_degrees():
    assert not slope_degrees(np.full((5, 6), 7.0)).any()
    ramp = np.tile(np.arange(6.0), (5, 1))
    assert slope_degrees(ramp) == pytest.approx(45)
    assert slope_degrees(ramp.T) == pytest.approx(45)
    ramp[:, 0] = np.nan  # no neighbour beyond a world edge: one-sided
    assert slope_degrees(ramp) == pytest.approx(45)
    assert encode_slope(np.array([0.0, 45.0, 90.0])).tolist() == [0, 128, 255]


@pytest.mark.parametrize("name", WORLDS)
def test_region_edges_are_not_special(name):
    world, region = WORLDS[name]
    assert np.array_equal(slope(world, region), reference(world, region))


@pytest.mark.parametrize("name", WORLDS)
def test_tiles_and_overlapping_requests_equal_the_whole(name):
    world, region = WORLDS[name]
    whole = slope(world, region)
    for top in (20, 0):  # reverse request order
        for left in (24, 0):
            tile = replace(region, x_m=region.x_m + left, y_m=region.y_m + top, width=24, height=20)
            assert np.array_equal(slope(world, tile), whole[top : top + 20, left : left + 24])
    shifted = replace(region, x_m=region.x_m + 7, y_m=region.y_m + 5, width=30, height=30)
    assert np.array_equal(slope(world, shifted), whole[5:35, 7:37])


@pytest.mark.parametrize(
    "x, y, margins",
    [
        (0, 0, {"west": 0, "north": 0}),
        (4004 - 32, 4004 - 32, {"east": 0, "south": 0}),
    ],
)
def test_real_world_edges_use_one_sided_differences(x, y, margins):
    world, region = make("flat", seed=7), Region(x, y, 32, 32)
    assert np.array_equal(slope(world, region), reference(world, region, **margins))


def test_wrapped_edges_wrap():
    world = make("wrap", seed=4)
    west, east = Region(0, 2848, 16, 16), Region(4004, 2848, 16, 16)
    assert np.array_equal(slope(world, west), slope(world, east))
    assert np.array_equal(slope(world, west), reference(world, west))


def test_the_largest_region_keeps_its_context_outside_the_budget():
    world, region = make("flat", seed=7), Region(1000, 1000, 1024, 1024)
    assert slope(world, region).shape == (1024, 1024)


@pytest.mark.parametrize("name", WORLDS)
def test_context_leaves_the_region_untouched(name):
    world, region = WORLDS[name]
    ringed = generate_region(world, region, margin=1)
    assert np.array_equal(ringed[1:-1, 1:-1], generate_region(world, region))


@pytest.mark.parametrize("name", ["flat", "cube edge"])
@pytest.mark.parametrize("water", ["auto", "none"])
def test_biomes_add_slope_and_leave_every_other_layer(tmp_path, name, water):
    world, region = WORLDS[name]
    plain = export(tmp_path / "world", world, region, water=water)
    before = hashes(plain)
    added = export(tmp_path / "world", world, region, water=water, biomes=True)
    assert added != plain and hashes(plain) == before
    after = hashes(added)
    assert set(after) - set(before) == {"slope.png"}
    for file in set(before) - {"metadata.json", "README.md"}:
        assert after[file] == before[file], file
    assert np.array_equal(read_png(added / "slope.png")[0], slope(world, region))
    meta = json.loads((added / "metadata.json").read_bytes())
    assert meta.pop("slope")["layer"] == "slope.png"
    assert meta == json.loads((plain / "metadata.json").read_bytes())
    assert "degrees = value / 255 * 90" in assert_file_table(added)
    assert "slope.png" not in assert_file_table(plain)


def test_identical_inputs_give_identical_files(tmp_path):
    world, region = WORLDS["flat"]
    first, second = (
        export(tmp_path / name, world, region, biomes=True) for name in ("first", "second")
    )
    assert hashes(first) == hashes(second)


def test_world_without_hydrology_fails_before_writing(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, disabled(make("flat", seed=7)))
    before = hashes(path)
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--biomes"]
    with pytest.raises(SystemExit):
        main(args)
    assert "without hydrology" in capsys.readouterr().err
    assert hashes(path) == before and not (path / "regions").exists()


def test_command_exports_slope(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, make("flat", seed=7))
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0"]
    assert main([*args, "--width", "16", "--height", "16", "--biomes"]) == 0
    directory = json.loads(capsys.readouterr().out)["directory"]
    assert read_png(f"{directory}/slope.png")[0].shape == (16, 16)

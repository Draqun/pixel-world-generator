"""The globe shows the saved overview, at the right place, and is published like any export."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pixel_world import __version__
from pixel_world.cli import main
from pixel_world.globe import (
    BACKGROUND,
    draw_globe,
    globe_diameter,
    orthographic,
    sample_equirectangular,
    view_centres,
)
from pixel_world.overview import generate_overview
from pixel_world.png import read_png
from pixel_world.writer import (
    create_project,
    load_project,
    write_biome_overview,
    write_overview,
)
from test_output_readmes import assert_file_table, snapshots
from test_world_terrain_water import make


def direction(lon, lat):
    """A colour that is smooth over the whole sphere, so a wrong place shows as a wrong colour."""
    lon, lat = np.radians(lon), np.radians(lat)
    vector = np.stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=-1)
    return 128 + 100 * vector


def smooth_picture(rows=128):
    lon = (np.arange(2 * rows) + 0.5) * 180 / rows - 180
    lat = 90 - (np.arange(rows) + 0.5) * 180 / rows
    return np.rint(direction(lon[None, :], lat[:, None] + 0 * lon)).astype(np.uint8)


def centre(view):
    middle = view.shape[0] // 2
    return view[middle - 1 : middle + 1, middle - 1 : middle + 1].mean((0, 1))


@pytest.mark.parametrize("lon,lat", [(0, 0), (100, 30), (-75, -58), (180, 0), (20, 90), (20, -90)])
def test_views_show_the_source_at_their_centres(lon, lat):
    picture = smooth_picture()
    diameter = globe_diameter(picture.shape[1])
    sheet = draw_globe(picture, lon, lat)
    assert sheet.shape == (2 * diameter, 2 * diameter, 3) and sheet.dtype == np.uint8
    places = [(lon, lat), (lon + 180, -lat), (lon, 90), (lon, -90)]
    for index, place in enumerate(places):
        row, column = divmod(index, 2)
        view = sheet[row * diameter :, column * diameter :][:diameter, :diameter]
        assert np.abs(centre(view) - direction(*place)).max() < 2.5
        assert tuple(view[0, 0]) == BACKGROUND


def test_north_is_up_east_is_right_and_the_rim_is_darker():
    view = orthographic(smooth_picture(), 0, 0, 101)
    # blue grows to the north, green to the east
    assert view[20, 50, 2] > view[80, 50, 2] + 50
    assert view[50, 80, 1] > view[50, 20, 1] + 50
    flat = orthographic(np.full((8, 16, 3), 200, np.uint8), 0, 0, 101)
    assert flat[50, 50, 0] == 200 and 125 < flat[50, 1, 0] < 160


def test_pole_views_turn_the_chosen_meridian_down_and_up():
    picture = smooth_picture()
    north = orthographic(picture, 0, 90, 101)
    south = orthographic(picture, 0, -90, 101)
    # red is longitude 0
    assert north[80, 50, 0] > north[20, 50, 0] + 50
    assert south[20, 50, 0] > south[80, 50, 0] + 50


def test_sampling_wraps_in_longitude_and_continues_across_the_poles():
    picture = np.random.default_rng(1).integers(0, 256, (4, 8, 3), np.uint8)
    wide = picture.astype(np.float32)

    def at(lon, lat):
        return sample_equirectangular(picture, np.radians(lon), np.radians(lat))

    middle_of_row_1 = 90 - 1.5 * 45
    seam = (wide[1, 0] + wide[1, -1]) / 2
    for lon in (180.0, -180.0, 540.0):
        np.testing.assert_allclose(at(lon, middle_of_row_1), seam, atol=1e-3)
    # over the north and south pole lies the same row, half a turn away
    first_column = -180 + 22.5
    np.testing.assert_allclose(at(first_column, 90), (wide[0, 0] + wide[0, 4]) / 2, atol=1e-3)
    np.testing.assert_allclose(at(first_column, -90), (wide[3, 0] + wide[3, 4]) / 2, atol=1e-3)
    np.testing.assert_allclose(at(first_column, 90), at(first_column + 180, 90), atol=1e-3)


def test_view_centres_normalise_longitude_and_hide_negative_zero():
    assert view_centres(180, 0) == view_centres(-180, -0.0)
    assert "-0.0," not in json.dumps(view_centres(-0.0, 0.0))
    assert view_centres(10, 20) == ((10, 20), (-170, -20), (10, 90), (10, -90))


def sphere():
    return replace(make("sphere"), overview_resolution=16)


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    """One spherical project with every kind of overview."""
    path = tmp_path_factory.mktemp("globe") / "world"
    world = sphere()
    create_project(path, world)
    write_overview(path, world, generate_overview(world))
    write_overview(path, world, generate_overview(world), water="major")
    write_biome_overview(path, world, "spring")
    write_biome_overview(path, world, "winter")
    return path


def globe(capsys, path, *arguments):
    assert main(["world-globe", "--project", str(path), *arguments]) == 0
    return Path(json.loads(capsys.readouterr().out)["directory"])


def refused(capsys, path, *arguments):
    with pytest.raises(SystemExit) as stop:
        main(["world-globe", "--project", str(path), *arguments])
    assert stop.value.code == 2
    # click wraps and boxes long messages
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", capsys.readouterr().err).split())


@pytest.mark.parametrize(
    "arguments,source",
    [
        ((), "overview/heightmap.png"),
        (("--water", "major"), "overview-major/water-preview.png"),
        (("--biomes",), "overview-biomes-spring/biome-preview.png"),
        (("--biomes", "--season", "winter"), "overview-biomes-winter/biome-preview.png"),
    ],
)
def test_globe_is_drawn_from_the_saved_source_and_repeats(
    capsys, tmp_path, saved, arguments, source
):
    paths = [tmp_path / name for name in ("first", "second")]
    for path in paths:
        shutil.copytree(saved, path)
    before = snapshots(paths[0])
    centre_at = ("--lon", "100", "--lat", "30")
    first, second = (globe(capsys, path, *arguments, *centre_at) for path in paths)

    after = snapshots(paths[0])
    assert all(after[name] == data for name, data in before.items() if name != "coverage.json")
    assert first.name == second.name and first.parent == paths[0] / "globes"
    assert snapshots(first) == snapshots(second)
    assert_file_table(first)
    meta = json.loads((first / "metadata.json").read_bytes())
    assert (
        first.name == "globe-" + hashlib.sha256((first / "metadata.json").read_bytes()).hexdigest()
    )
    assert meta["source"] == {
        "area": source.split("/")[0],
        "file": source.split("/")[1],
        "sha256": hashlib.sha256(before[source]).hexdigest(),
    }
    assert meta["generator_version"] == __version__ and meta["seed"] == sphere().seed
    assert meta["views"][0] == {"lon": 100, "lat": 30}

    image = read_png(paths[0] / source)[0]
    if image.ndim == 2:
        image = np.repeat(((image.astype(np.uint32) + 128) // 257)[..., None], 3, 2).astype(
            np.uint8
        )
    np.testing.assert_array_equal(read_png(first / "globe.png")[0], draw_globe(image, 100, 30))

    record = next(r for r in load_project(paths[0]).coverage if r.area_id == first.name)
    assert {Path(name).name for name, _ in record.artifacts} == {
        "globe.png",
        "metadata.json",
        "README.md",
    }
    for name, digest in record.artifacts:
        assert hashlib.sha256((paths[0] / name).read_bytes()).hexdigest() == digest

    assert "already exists" in refused(capsys, paths[0], *arguments, *centre_at)
    assert snapshots(paths[0]) == after


@pytest.mark.parametrize(
    "arguments,source",
    [
        ((), "overview/heightmap.png"),
        (("--biomes",), "overview-biomes-spring/biome-preview.png"),
    ],
)
def test_html_viewer_is_self_contained_and_changes_nothing_else(
    capsys, tmp_path, saved, arguments, source
):
    paths = [tmp_path / name for name in ("first", "second")]
    for path in paths:
        shutil.copytree(saved, path)
    centre_at = ("--lon", "100", "--lat", "-30")
    plain = globe(capsys, paths[0], *arguments, *centre_at)
    first, second = (globe(capsys, path, *arguments, *centre_at, "--html") for path in paths)

    assert not (plain / "globe.html").exists()
    assert "viewer" not in json.loads((plain / "metadata.json").read_bytes())
    assert "globe.html" not in (plain / "README.md").read_text(encoding="utf-8")
    assert first.name != plain.name and snapshots(first) == snapshots(second)
    assert (first / "globe.png").read_bytes() == (plain / "globe.png").read_bytes()
    assert json.loads((first / "metadata.json").read_bytes())["viewer"] == "globe.html"
    assert_file_table(first)
    record = next(r for r in load_project(paths[0]).coverage if r.area_id == first.name)
    digests = {Path(name).name: digest for name, digest in record.artifacts}
    assert digests["globe.html"] == hashlib.sha256((first / "globe.html").read_bytes()).hexdigest()

    page = (first / "globe.html").read_text(encoding="utf-8")
    [data] = re.findall(r'"data:image/png;base64,([A-Za-z0-9+/=]+)"', page)
    (tmp_path / "embedded.png").write_bytes(base64.b64decode(data))
    image = read_png(paths[0] / source)[0]
    if image.ndim == 2:
        grey = ((image.astype(np.uint32) + 128) // 257).astype(np.uint8)
        image = np.repeat(grey[..., None], 3, 2)
    np.testing.assert_array_equal(read_png(tmp_path / "embedded.png")[0], image)

    code = page.replace(data, "")
    assert not re.search(r"https?:|wss?:|[\"'(]//|fetch\(|XMLHttpRequest|@import|href=|src=", code)
    assert (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:"
        in code
    )
    assert "__" not in code and "let lon = 100.0, lat = -30.0, zoom = 1;" in code
    assert 'role="application"' in code and "aria-label=" in code and 'tabindex="0"' in code


def test_missing_and_altered_sources_are_refused_before_writing(capsys, tmp_path):
    path = tmp_path / "world"
    world = sphere()
    create_project(path, world)
    before = snapshots(path)
    for arguments, command in (
        ((), "make world-overview PROJECT="),
        (("--water", "major"), 'ARGS="--water major"'),
        (("--biomes", "--season", "winter"), 'ARGS="--biomes --season winter"'),
    ):
        message = refused(capsys, path, *arguments)
        assert "export it first" in message and command in message
    assert snapshots(path) == before

    write_overview(path, world, generate_overview(world))
    source = path / "overview/heightmap.png"
    original = source.read_bytes()
    for damage in (lambda: source.write_bytes(original + b"x"), source.unlink):
        damage()
        before = snapshots(path)
        assert "differs from its hash" in refused(capsys, path)
        assert snapshots(path) == before
        assert not (path / "globes").exists()


@pytest.mark.parametrize("kind", ["flat", "wrap"])
def test_flat_and_wrapped_worlds_have_no_globe(capsys, tmp_path, kind):
    path = tmp_path / "world"
    world = make(kind)
    create_project(path, world)
    write_overview(path, world, generate_overview(world))
    before = snapshots(path)
    assert "spherical" in refused(capsys, path)
    assert snapshots(path) == before and not (path / "globes").exists()


def test_bad_options_write_nothing(capsys, saved):
    before = snapshots(saved)
    assert "--lon" in refused(capsys, saved, "--lon", "181")
    assert "--lat" in refused(capsys, saved, "--lat", "nan")
    assert "not both" in refused(capsys, saved, "--biomes", "--water", "major")
    assert "biomes" in refused(capsys, saved, "--season", "winter")
    assert snapshots(saved) == before


def test_readme_globe_examples_run(tmp_path, saved):
    readme = Path("README.md").read_text(encoding="utf-8")
    variants = re.findall(r'make world-globe PROJECT=out/water-sphere ARGS="([^"]*)"', readme)
    assert len(variants) == 3
    path = tmp_path / "world"
    shutil.copytree(saved, path)
    for arguments in variants:
        subprocess.run(
            ["make", "--no-print-directory", "-s", "world-globe", f"PROJECT={path}"]
            + [f"ARGS={arguments}"],
            check=True,
            capture_output=True,
        )
    assert len(list((path / "globes").iterdir())) == 3

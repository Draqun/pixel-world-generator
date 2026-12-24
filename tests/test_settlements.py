"""--settlements: places on the world lattice, the same in every region and on the overview."""

import json
import math
from dataclasses import replace

import numpy as np
import pytest

from pixel_world import regional, settlements
from pixel_world.biomes import DESERT, GRASSLAND, ROCK, TUNDRA, WETLAND, snow_at
from pixel_world.cli import main
from pixel_world.conditioning import WaterConditioner
from pixel_world.overview import generate_overview, world_to_overview
from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.settlements import (
    FORTRESS,
    KINDS,
    TOWN,
    UNSETTLED_BIOMES,
    VILLAGE,
    Settlement,
    Sites,
    _geography,
    major_tile,
    town_lattice,
)
from pixel_world.water_refinement import WaterWindow, query_water
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_water import FACE_ORDER
from pixel_world.writer import create_project, write_region, write_settlement_overview
from test_output_readmes import assert_file_table
from test_regional import hashes
from test_world_terrain_water import disabled, make

COARSE = HydrologyDefinition(
    model="hierarchical-v1", backbone_resolution=16, finest_cell_span_m=512
)


def sized(kind, size, seed=42):
    """A world of many tiles; only its backbone is ever computed here."""
    if kind == "sphere":
        dimensions = {"geometry": "sphere", "radius_m": size}
    else:
        boundary = "wrap_x" if kind == "wrap" else "bounded"
        dimensions = {"geometry": "flat", "width_m": size, "height_m": size / 2}
        dimensions["boundary"] = boundary
    return WorldDefinition(seed=seed, geography="world", hydrology=COARSE, **dimensions)


def at(lattice, *places):
    """Undisplaced points of (face, u, v) places."""
    return np.concatenate([lattice.points(f, np.array([u]), np.array([v])) for f, u, v in places])


# One tile each (a whole cube face on the sphere), low enough for a town to fit.
TOWNS = {
    kind: replace(make(kind, seed=seed), height_range_m=100.0, sea_level_m=20.0)
    for kind, seed in (("flat", 1), ("wrap", 4), ("sphere", 7))
}


def site_of(geo, kind, tile, lucky=True):
    """The site of a tile before any is dropped, by default whatever its chance."""
    centre = settlements._box_centre(geo, kind, tile, lucky)
    return None if centre is None else settlements._best_site(geo, kind, tile, lucky, centre)


@pytest.fixture(scope="module", autouse=True)
def water_once():
    """Refine the water of each place once: a query is pure, which its own tests prove."""
    known = {}

    def query(base, windows, cells=None, levels=None):
        key = base.world, windows, levels
        if key not in known:
            known[key] = query_water(base, windows, cells, levels)
        return known[key]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settlements, "query_water", query)
        patch.setattr(regional, "query_water", query)
        yield known


@pytest.fixture(scope="module")
def towns(water_once):
    """A world's geography, tile and town for every kind of world."""
    found = {}
    for kind, world in TOWNS.items():
        geo = _geography(world)
        for face in range(len(geo.lattice.faces)):
            town = site_of(geo, TOWN, (face, 0, 0))
            if town is not None:
                found[kind] = geo, (face, 0, 0), town
                break
    assert set(found) == set(TOWNS)
    return found


def whole_water(geo):
    """The refined water of the whole world, of which every box is a part."""
    layout = geo.base.mesh.layout
    size = float(layout.columns), float(layout.rows)
    windows = tuple(WaterWindow(face, 0.0, 0.0, *size) for face in geo.lattice.faces)
    return settlements.query_water(geo.base, windows, geo.cells)


def around(world, town, width=160, height=140, dx=0, dy=0):
    """A region whose middle lies dx, dy metres from the town's centre."""
    x, y = dx - width // 2, dy - height // 2
    if world.geometry == "sphere":
        return Region(x, y, width, height, town.first, town.second)
    y = min(max(y + math.floor(town.second), 0), int(world.height_m) - height)
    x += math.floor(town.first)
    if world.boundary == "bounded":
        x = min(max(x, 0), int(world.width_m) - width)
    return Region(x, y, width, height)


def export(path, world, region, **options):
    if not path.exists():
        create_project(path, world)
    return write_region(path, world, region, settlements=True, **options)


def records(directory, kind="town"):
    listed = json.loads((directory / "settlements.json").read_bytes())["settlements"]
    return [record for record in listed if record["kind"] == kind]


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_tile_addresses_invert_and_edges_bound_the_tile(kind):
    lattice = town_lattice(sized(kind, 100_000.0))
    rng = np.random.default_rng(1)
    for face in range(len(lattice.faces)):
        u, v = rng.uniform(0, lattice.columns, 50), rng.uniform(0, lattice.rows, 50)
        points = lattice.points(face, u, v)
        found, *place = lattice.locate(points)
        assert (found == face).all() and np.allclose(place, (u, v))
        tiles = lattice.tiles(points)
        assert np.array_equal(tiles[:, 1:], np.floor(np.stack((u, v), axis=1)))
        for k in range(50):
            own = tuple(tiles[k].tolist())
            inside = lattice.margin_m(own, points)
            assert np.array_equal(inside > 0, (tiles == own).all(axis=1))


def test_tiles_are_about_8_km_and_wrap_at_the_join():
    lattice = town_lattice(sized("wrap", 100_000.0))
    assert (lattice.columns, lattice.rows) == (12, 6)
    base = _geography(lattice.world).base
    west, east = lattice.tiles(base.displacement.points(np.array([-1.0, 99_999.0]), 10.0))
    assert west.tolist() == east.tolist() == [0, 11, 0]
    assert town_lattice(make("flat")).columns == 1  # never none


def test_cube_edges_and_corners_have_one_owner_and_even_tiles():
    lattice = town_lattice(sized("sphere", 100_000.0))
    count = lattice.columns
    assert count == round(100_000 * math.pi / 2 / 8000)
    # Two ways to write a place on the edge of +x and +y.
    edge = at(lattice, (0, count, 3.5), (FACE_ORDER.index("+y"), 0, 3.5))
    assert np.allclose(edge[0], edge[1])
    face, u, v = lattice.locate(edge[:1])
    assert (face[0], u[0], v[0]) == pytest.approx((0, count, 3.5))
    assert lattice.tiles(edge[:1])[0].tolist() == [0, count - 1, 3]
    step = 1e-3

    def area(u, v):
        a, b, c = at(lattice, (0, u, v), (0, u + step, v), (0, u, v + step))
        return np.linalg.norm(np.cross(b - a, c - a))

    middle = count / 2
    assert 1 < area(middle, middle) / area(0, 0) < 1.45


@pytest.mark.parametrize(
    ("kind", "size", "most"),
    [
        ("flat", 256_000.0, 16 * 16),
        ("wrap", 4_000_000.0, 16 * 16),
        ("flat", 136_000.0, 16 * 16),
        ("sphere", 6_371_000.0, 96),
        ("sphere", 30_000.0, 96),
        ("sphere", 1000.0, 96),
    ],
)
def test_blocks_are_bounded(kind, size, most):
    lattice = town_lattice(sized(kind, size))
    across = math.ceil(lattice.columns / lattice.block)
    assert across <= (4 if kind == "sphere" else 16)
    assert len(lattice.faces) * across * math.ceil(lattice.rows / lattice.block) <= most


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_every_tile_of_a_block_names_the_same_settled_major_tile(kind):
    geo = _geography(sized(kind, 256_000.0 if kind != "sphere" else 60_000.0))
    size = geo.lattice.block
    assert size > 1
    named = 0
    for face in range(len(geo.lattice.faces)):
        for left in range(0, geo.lattice.columns, size):
            major = major_tile(geo, (face, left, 0))
            other = (face, min(left + size, geo.lattice.columns) - 1, 0)
            assert major_tile(geo, other) == major
            if major is not None:
                named += 1
                assert (major[0], major[1] // size, major[2] // size) == (face, left // size, 0)
    assert named


def test_streams_are_isolated_and_order_does_not_matter(towns, monkeypatch):
    geo, tile, town = towns["sphere"]
    tiles = [(face, 0, 0) for face in range(6)]
    forward = {t: repr(site_of(geo, TOWN, t, False)) for t in tiles}
    monkeypatch.setattr(settlements, "MAJORS_STREAM", "other")
    settlements._geography.cache_clear()
    again = _geography(TOWNS["sphere"])
    assert {t: repr(site_of(again, TOWN, t, False)) for t in tiles[::-1]} == forward
    # The chance alone keeps some tiles empty; a major tile skips it and moves nothing.
    assert "None" in forward.values() and len(set(forward.values())) > 1
    assert repr(site_of(again, TOWN, tile)) == repr(town)


@pytest.mark.parametrize("kind", TOWNS)
def test_centres_are_dry_level_land_inside_their_tile(towns, kind):
    geo, tile, town = towns[kind]
    world, base = geo.base.world, geo.base
    assert geo.lattice.margin_m(tile, town.point[None])[0] >= TOWN.radius_m
    assert 24 < town.fresh_water_m <= 128
    height, land, carrier = settlements._ground(geo, town.point[None])
    assert land[0] and height[0] > world.sea_level_m
    water = query_water(base, settlements.carrier_windows(world, base, carrier, town.first))
    assert WaterConditioner(base, water, geo.cells).sample(town.first, town.second)[0] == 0
    sides = [
        settlements._ground(geo, settlements._shifted(world, town.point[None], *step))[0][0]
        for step in np.array(((32.0, 0.0), (-32.0, 0.0), (0.0, 32.0), (0.0, -32.0)))
    ]
    slope = math.hypot(sides[0] - sides[1], sides[2] - sides[3]) / 64
    assert math.degrees(math.atan(slope)) <= TOWN.slope_deg


@pytest.mark.parametrize("kind", TOWNS)
def test_a_wider_water_query_changes_nothing(towns, kind, monkeypatch):
    geo, tile, town = towns[kind]
    whole = whole_water(geo)
    monkeypatch.setattr(settlements, "query_water", lambda *_: whole)
    assert repr(site_of(geo, TOWN, tile)) == repr(town)


def test_the_first_grid_point_wins_a_tie(towns, monkeypatch):
    geo, tile, _ = towns["flat"]
    weights = dict.fromkeys(TOWN.weights, 0.0)
    kind = replace(TOWN, weights=weights, buildable=0.0, unsettled_biomes=())
    monkeypatch.setattr(settlements, "WATER_CLEARANCE_M", -1.0)
    monkeypatch.setattr(settlements, "_ground", dry_level(settlements._ground))
    centre = settlements._box_centre(geo, kind, tile, True)
    town = settlements._best_site(geo, kind, tile, True, centre)
    # The first point whose disc of 6 grid steps fits in the box of 32 x 32 points.
    assert town.point == pytest.approx(centre - (15.5 - 6) * 32)


def dry_level(ground):
    def level(geo, points):
        height, land, carrier = ground(geo, points)
        return np.zeros_like(height), np.ones_like(land), carrier

    return level


def test_tiles_without_a_fitting_site_stay_empty(towns, monkeypatch):
    geo, tile, _ = towns["flat"]
    assert site_of(geo, replace(TOWN, slope_deg=1e-9), tile) is None
    monkeypatch.setattr(settlements, "WATER_CLEARANCE_M", 128.0)  # nothing is further off
    assert site_of(geo, TOWN, tile) is None


@pytest.mark.parametrize("biome", UNSETTLED_BIOMES)
def test_only_fortresses_stand_on_desert_or_tundra(towns, monkeypatch, biome):
    assert set(UNSETTLED_BIOMES) == {DESERT, TUNDRA}
    geo, tile, _ = towns["sphere"]

    def bands(base, latitude, points):  # dry everywhere, and cold or warm everywhere
        cold = np.full(len(points), biome == TUNDRA)
        return np.full(len(points), -2.0), cold, ~cold, ~cold

    monkeypatch.setattr(settlements, "bands_at", bands)
    settled = replace(TOWN, unsettled_biomes=(ROCK,)), FORTRESS
    assert site_of(geo, TOWN, tile) is None and site_of(geo, VILLAGE, tile) is None
    assert all(site_of(geo, kind, tile) is not None for kind in settled)


def test_tundra_under_snow_is_still_tundra(towns):
    geo, _, _ = towns["sphere"]
    lattice = geo.lattice
    u, v = (at.ravel() for at in np.meshgrid(*(np.linspace(0.45, 0.55, 8) * lattice.columns,) * 2))
    for pole in "+z", "-z":
        points = lattice.points(lattice.faces.index(pole), u, v)
        positions = geo.base.displacement.positions(points)
        carrier = geo.base.displacement.carrier(*positions)
        assert snow_at(geo.base, *positions, carrier).all()
        land = settlements._land_biome(geo.base, (geo.fresh, None), points, carrier)
        assert (land == TUNDRA).any() and np.isin(land, (TUNDRA, WETLAND)).all()


def test_enough_of_the_disc_must_be_buildable(towns, monkeypatch):
    assert [kind.buildable for kind in (TOWN, VILLAGE, FORTRESS)] == [0.7, 0.7, 0.5]
    geo, tile, _ = towns["flat"]
    centre = settlements._box_centre(geo, TOWN, tile, True)

    def striped(geo, points):  # three of five columns of the grid are land: about 60% of a disc
        height, land, carrier = dry_level(ground)(geo, points)
        return height, land & (np.arange(len(points)) % 32 % 5 < 3), carrier

    ground = settlements._ground
    monkeypatch.setattr(settlements, "_ground", striped)
    assert settlements._best_site(geo, TOWN, tile, True, centre) is None
    half = replace(TOWN, buildable=0.5)
    assert settlements._best_site(geo, half, tile, True, centre) is not None


def test_snow_and_wetland_count_against_a_site(towns, monkeypatch):
    geo, tile, _ = towns["flat"]
    centre = settlements._box_centre(geo, TOWN, tile, True)
    monkeypatch.setattr(settlements, "_ground", dry_level(settlements._ground))

    def upper(count):  # the half of the grid that comes first and so wins a tie
        return np.arange(count) < count // 2

    def in_upper_half(term):
        weights = dict.fromkeys(TOWN.weights, 0.0) | {term: TOWN.weights[term]}
        site = settlements._best_site(geo, replace(TOWN, weights=weights), tile, True, centre)
        return site.point[1] < centre[1]

    def land(base, sources, points, carrier):
        return np.where(upper(len(points)), WETLAND, GRASSLAND)

    assert in_upper_half("snow") and in_upper_half("wetland")
    monkeypatch.setattr(settlements, "snow_at", lambda *at: upper(len(at[-1])))
    monkeypatch.setattr(settlements, "_land_biome", land)
    assert not in_upper_half("snow") and not in_upper_half("wetland")


@pytest.mark.parametrize("name", KINDS)
def test_the_mask_leaves_out_ground_too_steep_for_the_kind(towns, monkeypatch, name):
    kind, (geo, _, town) = KINDS[name], towns["flat"]
    world, region = geo.base.world, around(geo.base.world, town, width=40, height=30)
    placed = replace(town, kind=kind)
    monkeypatch.setattr(
        settlements, "_box_centre", lambda geo, own, *_: town.point if own is kind else None
    )
    monkeypatch.setattr(settlements, "_best_site", lambda *_: placed)
    # One degree within the limit on the left, one beyond it on the right, all inside the disc.
    rise = np.tan(np.radians(np.where(np.arange(42) < 21, -1, 1) + kind.slope_deg))
    natural = np.tile(np.cumsum(rise) / world.height_range_m, (32, 1))
    flat = np.zeros((30, 40))
    _, mask, _ = settlements.region_settlements(
        world,
        region,
        flat.astype(np.uint16),
        flat.astype(np.uint8),
        natural,
        settlements.Sites(geo),
    )
    assert (mask[:, :19] == settlements.LEGEND[name]).all() and not mask[:, 21:].any()


def only(*kinds):
    """All kinds, of which just these ever try to hold a settlement."""
    chosen = {kind.name: kind for kind in kinds}
    return {name: chosen.get(name, replace(kind, chance=0.0)) for name, kind in KINDS.items()}


@pytest.fixture
def crowded(monkeypatch):
    """Every tile tries to hold a settlement of each kind."""
    lucky = {name: replace(kind, chance=1.0) for name, kind in KINDS.items()}
    monkeypatch.setattr(settlements, "KINDS", lucky)
    return lucky


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_village_tiles_nest_in_town_tiles(kind):
    geo = _geography(sized(kind, 100_000.0))
    fine = geo.tilings[VILLAGE.split].lattice
    assert (fine.columns, fine.rows) == (4 * geo.lattice.columns, 4 * geo.lattice.rows)
    rng = np.random.default_rng(1)
    for face in range(len(fine.faces)):
        points = fine.points(face, rng.uniform(0, fine.columns, 99), rng.uniform(0, fine.rows, 99))
        assert np.array_equal(fine.tiles(points) // (1, 4, 4), geo.lattice.tiles(points))


@pytest.mark.parametrize("kind", TOWNS)
def test_crowded_tiles_hold_fitting_places_that_never_overlap(towns, crowded, kind):
    geo, (face, _, _), _ = towns[kind]
    world, sites = geo.base.world, Sites(geo, whole_water(geo))
    placed = []
    for own in crowded.values():
        lattice = geo.tilings[own.split].lattice
        for i in range(own.split):
            for j in range(own.split):
                site = sites.at(own, (face, i, j))
                if site is None:
                    continue
                placed.append(site)
                height, land, _ = settlements._ground(geo, site.point[None])
                assert land[0] and height[0] > world.sea_level_m
                assert 24 < site.fresh_water_m <= 128
                assert lattice.margin_m((face, i, j), site.point[None])[0] >= own.radius_m
                assert [site.coast] == settlements._coast(
                    geo, site.point[None], settlements.COAST_M
                )
                assert site.settlement_id == f"{own.name}:{lattice.faces[face]}:{i}:{j}"
    assert sum(site.kind.name == "village" for site in placed) >= 3
    for k, one in enumerate(placed):
        for other in placed[:k]:
            gap = settlements._gap_m(geo.base, one.point[None], other.point)[0]
            assert gap >= one.kind.radius_m + other.kind.radius_m
            pair = one.kind.clear_of_m.get(other.kind.name, 0), one.kind.name, other.kind.name
            assert gap >= pair[0], pair


@pytest.mark.parametrize(
    ("fortress", "village", "left"),
    [
        (599.0, 5000.0, {"town", "village"}),
        (600.0, 5000.0, {"town", "fortress", "village"}),
        (5000.0, 499.0, {"town", "fortress"}),
        (5000.0, 500.0, {"town", "fortress", "village"}),
        (5000.0, 4501.0, {"town", "fortress"}),
        (-599.0, -1000.0, {"town", "village"}),  # a dropped fortress drops no village
        (-600.0, -1000.0, {"town", "fortress"}),
    ],
)
def test_places_too_near_the_town_or_fortress_are_dropped(monkeypatch, fortress, village, left):
    geo = _geography(sized("flat", 64_000.0))
    # Sites stand off the middle of their boxes, so a box is no proof that a site is near.
    at = {"town": 0.0, "fortress": fortress, "village": village}
    points = {name: np.array([12_000.0 + x, 12_000.0]) for name, x in at.items()}
    monkeypatch.setattr(
        settlements, "_box_centre", lambda geo, kind, *_: points[kind.name] + (300.0, 0.0)
    )
    monkeypatch.setattr(
        settlements,
        "_best_site",
        lambda geo, kind, tile, major, *_: Settlement(
            kind, "", major, points[kind.name], 0.0, 0.0, False, 128.0
        ),
    )
    sites = Sites(geo)
    tiles = {"town": (0, 1, 1), "fortress": (0, 1, 1), "village": (0, 6, 6)}
    assert {name for name, tile in tiles.items() if sites.at(KINDS[name], tile)} == left


def test_fortresses_seek_high_ground(towns):
    level = replace(FORTRESS, weights={**FORTRESS.weights, "prominence": 0.0})
    gain = []
    for geo, tile, _ in towns.values():
        high, low = (site_of(geo, kind, tile).point[None] for kind in (FORTRESS, level))
        above = [
            settlements._ground(geo, p)[0][0] - settlements._surroundings(geo, p).mean()
            for p in (high, low)
        ]
        gain.append(above[0] - above[1])
    assert min(gain) >= 0 and max(gain) > 0


@pytest.mark.parametrize("kind", TOWNS)
def test_a_region_lists_what_its_pixels_touch(tmp_path, towns, crowded, kind):
    geo, (face, _, _), _ = towns[kind]
    world = geo.base.world
    sites, own_face = Sites(geo, whole_water(geo)), geo.lattice.faces[face]
    every = [
        site
        for own in crowded.values()
        for i in range(own.split)
        for j in range(own.split)
        if (site := sites.at(own, (face, i, j)))
    ]
    village = next(site for site in every if site.kind.name == "village")
    # All of a village, a part of it, and a rim.
    regions = [
        around(world, village, *size, dx=dx)
        for size, dx in (((220, 210), 0), ((60, 50), 128), ((40, 30), 145))
    ]
    listed, same = [], {}
    for region in regions:
        directory = export(tmp_path / "w", world, region)
        points = np.concatenate(
            [part for _, part in settlements._region_points(world, geo.base, region)]
        )
        touching = {
            site.settlement_id
            for site in every
            if (settlements._gap_m(geo.base, points, site.point) <= site.kind.radius_m).any()
        }
        text = (directory / "settlements.json").read_bytes()
        found = [r for r in json.loads(text)["settlements"] if f":{own_face}:" in r["id"]]
        assert [record["id"] for record in found] == sorted(touching)
        for record in found:  # the same in every region, apart from what is read off its pixels
            own = {k: v for k, v in record.items() if k not in ("x", "y", "ground_m")}
            assert same.setdefault(record["id"], own) == own
        listed.append(touching)
        mask = read_png(directory / "settlements.png")[0]
        assert set(np.unique(mask)) <= {0} | {
            settlements.LEGEND[name.split(":")[0]] for name in touching
        }
    assert village.settlement_id in listed[0] and listed[0] != listed[2]


def test_the_water_of_the_region_is_reused_and_changes_nothing(towns, monkeypatch):
    geo, tile, _ = towns["flat"]
    known = whole_water(geo)
    apart = {name: repr(site_of(geo, kind, tile)) for name, kind in KINDS.items()}
    part = replace(known, windows=(replace(known.windows[0], x_max=0.5, y_max=0.5),))
    centres = {name: settlements._box_centre(geo, kind, tile, True) for name, kind in KINDS.items()}
    once = settlements.query_water
    queries = []
    monkeypatch.setattr(
        settlements,
        "query_water",
        lambda *args: queries.append(args) or once(*args),
    )
    for water, asked in ((known, 0), (part, 3)):
        queries.clear()
        for name, kind in KINDS.items():
            site = settlements._best_site(geo, kind, tile, True, centres[name], water)
            assert repr(site) == apart[name]
        assert len(queries) == asked


@pytest.mark.parametrize("kind", TOWNS)
def test_villages_and_fortresses_change_no_town(tmp_path, towns, crowded, kind, monkeypatch):
    world, town = TOWNS[kind], towns[kind][2]
    region = around(world, town)
    names = ("settlements.png", "settlements-preview.png")

    def shown(path, kinds):
        monkeypatch.setattr(settlements, "KINDS", kinds)
        directory = export(tmp_path / path, world, region)
        return records(directory), *(read_png(directory / name)[0] for name in names)

    (listed, mask, preview), *others = (
        shown("alone", only(TOWN)),
        shown("both", only(TOWN, crowded["fortress"])),
        shown("all", crowded),
    )
    assert len(listed) == 1 and (mask == 2).any()
    for other in others:
        assert other[0] == listed and np.array_equal(other[1] == 2, mask == 2)
        assert np.array_equal(other[2][mask == 2], preview[mask == 2])


def test_the_three_kinds_look_different():
    for name in ("colour", "outline", "radius_m"):
        assert len({getattr(kind, name) for kind in KINDS.values()}) == 3


def test_no_box_is_searched_in_the_middle_of_a_lake():
    settings = HydrologyDefinition(model="hierarchical-v1")
    geo = _geography(replace(sized("flat", 256_000.0, 7), height_m=256_000.0, hydrology=settings))
    x, y = (v.ravel() for v in np.meshgrid(*(np.arange(2000.0, 256_000.0, 4000.0),) * 2))
    points = np.stack((x, y), axis=1)
    carrier = geo.base.displacement.carrier(x, y)
    lake = geo.fresh._lakes.contain(carrier)
    fits, _, _ = settlements._coarse(geo, TOWN, points, np.zeros(len(points), dtype=bool), 512.0)
    assert lake.any() and fits.any() and not (fits & lake).any()


@pytest.mark.parametrize(("kind", "size"), [("wrap", 256_000.0), ("sphere", 60_000.0)])
def test_only_villages_look_for_rivers_finer_than_the_backbone(monkeypatch, kind, size):
    geo = _geography(sized(kind, size))
    tiling, moved = geo.tilings[VILLAGE.split], geo.base.displacement
    lattice, backbone_only = tiling.lattice, replace(VILLAGE, small_rivers=False)
    known = {tuple(tile) for tile in tiling.river_tiles.tolist()}
    rng = np.random.default_rng(3)
    centres = {}
    while len(centres) < 3:
        tile = tuple(
            int(rng.integers(n)) for n in (len(lattice.faces), lattice.columns, lattice.rows)
        )
        plain = settlements._box_centre(geo, backbone_only, tile, True)
        if tile in known or plain is None:
            continue
        finer, points, joined = settlements._tile_rivers(geo, lattice, tile)
        assert (lattice.tiles(points) == tile).all()
        if not len(points):
            continue
        if not settlements._coarse(geo, VILLAGE, points, joined, 512.0, finer)[0].any():
            continue
        centre = settlements._box_centre(geo, VILLAGE, tile, True)
        water = [
            settlements._water_m((geo.fresh, finer), moved.carrier(*moved.positions(p[None])))[0]
            for p in (centre, plain)
        ]
        assert water[0] <= water[1]
        centres[tile] = centre, water
    assert any(near < 5 and far == 128 for _, (near, far) in centres.values())
    for tile, (centre, _) in reversed(centres.items()):  # whatever was asked before
        assert np.array_equal(settlements._box_centre(geo, VILLAGE, tile, True), centre)

    monkeypatch.setattr(settlements, "query_water", lambda *_: pytest.fail("fine water asked for"))
    for own in (TOWN, FORTRESS):
        settlements._box_centre(geo, own, (0, 0, 0), True)


def test_joins_are_confluences_and_not_bends():
    class River:
        kind, width_m = "river", 1.0

        def __init__(self, name, into, *geometry):
            self.feature_id, self.downstream_ids, self.geometry = name, (into,), geometry

    main = River("main", "next", (0.0, 0.0), (5.0, 0.0), (10.0, 0.0))
    after = River("next", "sea", (10.0, 0.0), (20.0, 0.0))
    side = River("side", "main", (5.0, 9.0), (5.0, 0.0))
    late = River("late", "next", (10.0, 9.0), (10.0, 0.0))

    def joins(*rivers):
        return settlements._joins(settlements._rivers(rivers))

    assert joins(main, after) == []
    assert joins(main, after, side) == [(5.0, 0.0)]
    assert joins(main, after, side, late) == [(5.0, 0.0), (10.0, 0.0)]


@pytest.mark.parametrize("kind", TOWNS)
def test_overlapping_regions_agree_in_either_order(tmp_path, towns, kind, water_once):
    world, town = TOWNS[kind], towns[kind][2]
    middle, aside = around(world, town), around(world, town, dx=40, dy=30)
    first = [export(tmp_path / "a", world, region) for region in (middle, aside)]
    settlements._geography.cache_clear()
    if kind == "flat":  # nothing at all is kept from the first order
        water_once.clear()
    second = [export(tmp_path / "b", world, region) for region in (aside, middle)][::-1]
    assert [hashes(d) for d in first] == [hashes(d) for d in second]
    (whole,), (part,) = map(records, first)
    dx, dy = aside.x_m - middle.x_m, aside.y_m - middle.y_m
    assert (whole["x"] - part["x"], whole["y"] - part["y"]) == (dx, dy)
    for name in set(whole) - {"x", "y", "ground_m"}:
        assert whole[name] == part[name], name
    masks = [read_png(d / "settlements.png")[0] for d in first]
    assert (masks[1] == 2).any() and np.array_equal(masks[0][dy:, dx:], masks[1][:-dy, :-dx])
    if kind == "sphere":  # a grid of another anchor shows the same town
        turned = Region(-40, -30, 80, 60, town.first + 3, town.second - 2)
        (other,) = records(export(tmp_path / "a", world, turned))
        assert (other["id"], other["world"]) == (whole["id"], whole["world"])


def test_a_town_beside_the_wrap_join_shows_on_both_sides(tmp_path, towns, monkeypatch):
    geo, tile, town = towns["wrap"]
    world = geo.base.world
    moved = replace(town, first=50.0, point=np.array([50.0, town.second]))
    monkeypatch.setattr(
        settlements, "_box_centre", lambda geo, kind, *_: moved.point if kind is TOWN else None
    )
    monkeypatch.setattr(settlements, "_best_site", lambda *args: moved)
    y = min(max(math.floor(town.second) - 64, 0), int(world.height_m) - 128)
    (east,) = records(export(tmp_path / "w", world, Region(4004 - 100, y, 200, 128)))
    (west,) = records(export(tmp_path / "w", world, Region(0, y, 100, 128)))
    assert (east["x"], west["x"]) == (150, 50) and east["world"] == west["world"]
    # A region ending at the join lists the town whose centre lies past it.
    (cut,) = records(export(tmp_path / "w", world, Region(4004 - 100, y, 100, 128)))
    assert cut["x"] == 150 and cut["ground_m"] is None


@pytest.mark.parametrize(
    ("kind", "options"),
    [("flat", {}), ("flat", {"water": "none", "biomes": True}), ("sphere", {"biomes": True})],
)
def test_the_switch_adds_layers_and_changes_no_other(tmp_path, towns, kind, options):
    world, town = TOWNS[kind], towns[kind][2]
    region = around(world, town, width=120, height=100)
    create_project(tmp_path / "w", world)
    plain = write_region(tmp_path / "w", world, region, **options)
    before = hashes(plain)
    added = export(tmp_path / "w", world, region, **options)
    after = hashes(added)
    assert added != plain and hashes(plain) == before
    new = {"settlements.json", "settlements.png", "settlements-preview.png"}
    assert set(after) - set(before) == new
    for name in set(before) - {"metadata.json", "README.md"}:
        assert after[name] == before[name], name
    meta, original = (json.loads((d / "metadata.json").read_bytes()) for d in (added, plain))
    assert meta.pop("settlements")["unsettled_biome_ids"] == [6, TUNDRA]
    omitted = [name for name in original.pop("omitted_layers") if name != "settlements"]
    assert meta.pop("omitted_layers") == omitted and meta == original
    assert "No" in assert_file_table(added) and "settlements.png" not in assert_file_table(plain)


def test_each_block_places_its_major_town_whatever_its_chance(monkeypatch):
    world = sized("flat", 136_000.0)
    geo = _geography(world)
    asked = []

    def site(geo, kind, tile, major, centre, known):
        asked.append((kind.name, tile, major))
        if len(asked) % 3 == 0:  # some have no fitting site
            return None
        name = settlements._tile_id(geo.lattice, tile)
        return Settlement(kind, name, major, centre, *centre, False, 128.0)

    monkeypatch.setattr(settlements, "_best_site", site)
    seen = []
    towns = settlements.major_towns(world, lambda *step: seen.append(step))
    size = geo.lattice.block
    assert size == 2 and len(asked) > 10
    assert {(kind, major) for kind, _, major in asked} == {("town", True)}
    blocks = [(face, i // size, j // size) for _, (face, i, j), _ in asked]
    assert len(set(blocks)) == len(blocks) <= 16 * 8
    assert all(major_tile(geo, tile) == tile for _, tile, _ in asked)
    assert seen == [(done, len(asked)) for done in range(len(asked) + 1)]
    names = [town.settlement_id for town in towns]
    assert names == sorted(names) and len(names) == len(asked) - len(asked) // 3


@pytest.mark.parametrize("kind", TOWNS)
def test_the_overview_lists_the_towns_that_regions_show(tmp_path, towns, kind):
    world = TOWNS[kind]
    own = {"x", "y", "ground_m"}  # these belong to the export
    names = ("lon", "lat") if kind == "sphere" else ("x_m", "y_m")
    before = tmp_path / "region-first"
    # Only the pixels around one centre: a region of any size holds the same record.
    region = around(world, towns[kind][2], width=16, height=12)
    first = export(before, world, region)
    kept = hashes(before / "regions")
    overview = write_settlement_overview(before, world)
    assert hashes(before / "regions") == kept
    listed = records(overview)
    assert listed and all(town["major"] and town["ground_m"] is None for town in listed)
    assert [town["id"] for town in listed] == sorted(town["id"] for town in listed)
    # The sphere lists a town per face at most: a small region around each holds the same one.
    for town in listed:
        place = [town["world"][name] for name in names]
        x, y = world_to_overview(world, *place)
        assert (town["x"], town["y"]) == (int(x), int(y))
        site = Settlement(TOWN, "", True, None, *place, False, 0.0)
        shown = records(export(before, world, around(world, site, width=4, height=4)))
        same = [{k: v for k, v in record.items() if k not in own} for record in (town, *shown)]
        assert len(shown) == 1 and same[0] == same[1]
    after = tmp_path / "overview-first"
    create_project(after, world)
    assert hashes(write_settlement_overview(after, world)) == hashes(overview)
    assert hashes(export(after, world, region)) == hashes(first)
    height = read_png(overview / "heightmap.png")[0]
    assert np.array_equal(height, generate_overview(world))
    assert read_png(overview / "settlements-preview.png")[0].shape == (*height.shape, 3)
    assert "Major towns" in assert_file_table(overview)
    meta = json.loads((overview / "metadata.json").read_bytes())
    assert meta["settlements"]["kinds_placed"] == ["town"] and "biomes" in meta["omitted_layers"]
    with pytest.raises(FileExistsError, match="never replaced"):
        write_settlement_overview(after, world)


def test_markers_keep_their_dots_apart_and_go_round_the_join():
    world = sized("wrap", 512_000.0)

    def draw(*places):
        towns = [
            Settlement(TOWN, "", True, None, x * 1000.0, y * 1000.0, False, 0.0) for x, y in places
        ]
        return settlements.overview_settlement_preview(world, blank, towns)

    blank = np.zeros((256, 512, 3), dtype=np.uint8)
    dot, colour = settlements.MARKER[-1][1], settlements.MARKER[-2][1]
    crowd = [(100 + 2 * i, 50 + i % 2) for i in range(5)]  # as close as a real world had them
    image = draw(*[(x + 0.5, y + 0.5) for x, y in crowd])
    assert not blank.any()
    assert all(tuple(image[y, x]) == dot for x, y in crowd)
    assert all(tuple(image[y, x + 1]) == colour for x, y in crowd)  # each dot stands alone
    edge = draw((0.5, 0.5), (511.5, 255.5))
    assert edge[0, -3:].any(axis=1).all() and edge[-1, :3].any(axis=1).all()
    assert tuple(edge[0, 0]) == tuple(edge[-1, -1]) == dot and not edge[128].any()


def test_command_publishes_the_major_towns(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, TOWNS["flat"])
    args = ["world-overview", "--project", str(path), "--settlements"]
    for more in (["--biomes"], ["--water", "major"], ["--season", "winter"]):
        with pytest.raises(SystemExit):
            main([*args, *more])
    assert not list(path.glob("overview*"))
    capsys.readouterr()
    assert main(args) == 0
    output = capsys.readouterr()
    directory = json.loads(output.out)["directory"]
    assert directory == str(path / "overview-settlements")
    assert "0 of 1 tiles" in output.err and "1 of 1 tiles" in output.err
    dry = tmp_path / "dry"
    create_project(dry, disabled(make("flat", seed=7)))
    with pytest.raises(SystemExit):
        main(["world-overview", "--project", str(dry), "--settlements"])
    assert "without hydrology" in capsys.readouterr().err and not list(dry.glob("overview*"))


@pytest.mark.parametrize("kind", TOWNS)
def test_records_and_mask_describe_the_exported_ground(tmp_path, towns, kind):
    geo, _, town = towns[kind]
    world = geo.base.world
    region = around(world, town, width=340, height=330)
    directory = export(tmp_path / "w", world, region)
    (record,) = records(directory)
    names = ("lon", "lat") if kind == "sphere" else ("x_m", "y_m")
    assert record["world"] == dict(zip(names, (town.first, town.second), strict=True))
    face = "+x -x +y -y +z -z".split() if kind == "sphere" else ["flat"]
    assert record["id"] in {f"town:{f}:0:0" for f in face}
    assert (record["kind"], record["major"], record["radius_m"]) == ("town", True, 200)
    height = read_png(directory / "heightmap.png")[0]
    x, y = record["x"], record["y"]
    assert record["ground_m"] == pytest.approx(height[y, x] / 65535 * world.height_range_m)
    mask, water = (read_png(directory / name)[0] for name in ("settlements.png", "water.png"))
    assert water[y, x] == 0 and not mask[water != 0].any()
    rows, columns = np.indices(mask.shape)
    distance = np.hypot(rows - y, columns - x)
    assert distance.max() > TOWN.radius_m - 25  # the corners reach the edge of the disc
    assert not (mask[distance > TOWN.radius_m + 2] == 2).any()
    assert (mask[distance < TOWN.radius_m - 2] == 2).mean() > 0.5
    nearest = distance[water > 1].min()  # to the middle of a wet pixel
    assert nearest > settlements.WATER_CLEARANCE_M
    assert record["fresh_water_m"] == pytest.approx(nearest, abs=2.5)
    assert read_png(directory / "settlements-preview.png")[0].shape == (*mask.shape, 3)


def test_a_centre_outside_the_region_has_no_height(tmp_path, towns):
    world, town = TOWNS["sphere"], towns["sphere"][2]
    region = around(world, town, width=64, height=64, dx=150)
    (record,) = records(export(tmp_path / "w", world, region))
    assert record["ground_m"] is None and record["x"] < 0 <= record["y"] < 64
    far = around(world, town, width=16, height=16, dx=212)
    directory = export(tmp_path / "w", world, far)
    assert records(directory) == [] and not read_png(directory / "settlements.png")[0].any()


def test_a_season_moves_no_town(tmp_path, towns):
    world, town = TOWNS["sphere"], towns["sphere"][2]
    region = around(world, town, width=64, height=48)
    layers = ("settlements.json", "settlements.png")
    spring, winter = (
        export(tmp_path / "w", world, region, biomes=True, season=season)
        for season in ("spring", "winter")
    )
    assert all((spring / name).read_bytes() == (winter / name).read_bytes() for name in layers)


def test_unavailable_without_hydrology(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, disabled(make("flat", seed=7)))
    before = hashes(path)
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--settlements"]
    with pytest.raises(SystemExit):
        main(args)
    assert "without hydrology" in capsys.readouterr().err
    assert hashes(path) == before and not (path / "regions").exists()


def test_command_exports_settlements(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, TOWNS["flat"])
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--settlements"]
    assert main([*args, "--width", "16", "--height", "16"]) == 0
    directory = json.loads(capsys.readouterr().out)["directory"]
    assert read_png(f"{directory}/settlements.png")[0].shape == (16, 16)

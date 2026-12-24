import hashlib
from dataclasses import replace
from itertools import product

import numpy as np
import pytest

from pixel_world import water_refinement as fine
from pixel_world import world_water as water
from pixel_world.overview import overview_shape, overview_to_world
from pixel_world.regional import Region, water_windows
from pixel_world.seeds import step_rng
from pixel_world.world import WorldDefinition, canonical_json


def world(geometry="flat", **kwargs):
    dimensions = (
        {"radius_m": 2000} if geometry == "sphere" else {"width_m": 16000, "height_m": 16000}
    )
    # A sparse overview lattice: the default 512 is dense enough here to exclude every fine lake.
    dimensions["overview_resolution"] = 8
    return WorldDefinition(seed=42, geometry=geometry, geography="world", **(dimensions | kwargs))


def settings(**kwargs):
    return water.HydrologyDefinition(model="hierarchical-v1", backbone_resolution=4, **kwargs)


def backbone(definition=None, **kwargs):
    return water.generate_backbone(definition or world(), settings(**kwargs))


def test_root_context_uses_the_same_port_from_both_sides_of_a_spherical_seam():
    base = backbone(world("sphere"))
    contexts = fine.root_cells(base)
    assert len(contexts) == 96
    for i, context in enumerate(contexts):
        assert context.local_area_m2 == base.mesh.areas_m2[i]
        assert context.total_area_m2 == pytest.approx(base.drainage.accumulation_m2[i])
        for incoming in context.incoming:
            upstream = [
                c
                for c in contexts
                if c.outlet.port_id == incoming.port_id and c.address != context.address
            ]
            assert len(upstream) == 1
            assert upstream[0].outlet == incoming
            assert upstream[0].address.face != context.address.face or (
                abs(upstream[0].address.x - context.address.x)
                + abs(upstream[0].address.y - context.address.y)
                == 1
            )


def test_patch_injects_imported_flux_once_and_conserves_local_source_area():
    base = backbone()
    parent = fine.root_cells(base)[5]
    a = fine.flow_port(base, parent.address, 1.0, 0.0, 20.0, 300.0)
    b = fine.flow_port(base, parent.address, 0.0, 1.0, 20.0, 700.0)
    outlet = fine.flow_port(base, parent.address, 1.0, 0.5, 10.0, 16001000.0)
    parent = replace(
        parent,
        incoming=(a, b),
        outlet=outlet,
        surface_m=15.0,
        inherited=(),
        footprints=(),
        anchor=None,
    )
    patch = fine.refine_patch(base, parent, np.full(16, 30.0))
    assert patch.local_areas_m2.sum() == pytest.approx(16000000)
    assert patch.injected_m2.sum() == 1000
    assert np.count_nonzero(patch.injected_m2) == 2
    sink = np.flatnonzero(patch.targets == -1)
    assert len(sink) == 1
    assert patch.accumulation_m2[sink[0]] == pytest.approx(16001000)
    assert patch.children[sink[0]].outlet == outlet
    for i, target in enumerate(patch.targets):
        if target >= 0:
            assert patch.rank[target] < patch.rank[i]
            assert patch.surfaces_m[target] <= patch.surfaces_m[i]
        child = patch.children[i]
        assert child.total_area_m2 == pytest.approx(patch.accumulation_m2[i])
        assert child.local_area_m2 == patch.local_areas_m2[i]
    assert [c.address.level for c in patch.children] == [1] * 16
    assert len({c.address for c in patch.children}) == 16


def test_refinement_does_not_change_parent_geometry_or_depend_on_query_order():
    base = backbone()
    parents = fine.root_cells(base)
    before = canonical_json(base.to_dict())
    first = {p.address: canonical_json(fine.refine_cell(base, p).to_dict()) for p in parents[:4]}
    second = {
        p.address: canonical_json(fine.refine_cell(base, p).to_dict())
        for p in reversed(parents[:4])
    }
    assert first == second
    assert canonical_json(base.to_dict()) == before


@pytest.mark.parametrize("options", [{}, {"boundary": "wrap_x"}, {"geometry": "sphere"}])
def test_terrain_of_patches_is_the_same_in_any_batch(options, monkeypatch):
    base = backbone(world(**options), min_river_area_m2=1)
    cells = [cell.address for cell in fine.root_cells(base)[::7]]
    cells += fine._child_addresses(cells[0])[:4]  # another level in the same batch
    together = fine._patch_ground(base, cells)
    assert [part.shape for part in together] == [(len(cells), 16), (len(cells), len(fine._PAIRS))]
    alone = zip(*(fine._patch_ground(base, [cell]) for cell in cells), strict=True)
    for part, rows in zip(together, alone, strict=True):
        assert np.array_equal(part, np.concatenate(rows))
    face = cells[0].face
    window = (fine.WaterWindow(face, 0.9, 0.9, 1.1, 1.1),)
    whole = fine.query_water(base, window)
    monkeypatch.setattr(fine, "GROUND_BATCH", 3)
    assert fine.query_water(base, window) == whole


def test_children_reach_saved_finest_scale_without_evaluating_upstream_patches():
    base = backbone()
    parent = fine.root_cells(base)[5]
    count = 0
    while parent.address.level < base.mesh.layout.depth:
        patch = fine.refine_cell(base, parent)
        parent = patch.children[0]
        count += 1
    assert count == 3
    with pytest.raises(ValueError, match="finest"):
        fine.refine_cell(base, parent)


def test_local_tributaries_join_an_unchanged_parent_and_keep_monotone_widths():
    base = backbone(min_river_area_m2=1, min_lake_area_m2=1000000000, major_lake_area_m2=1000000000)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    before = canonical_json(parent.anchor.__dict__)
    patch = fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))
    tributaries = [f for f in patch.features if f.kind == "river"]
    assert len(tributaries) > 1
    receivers = {f.feature_id: f for f in (*parent.inherited, *patch.features)}
    for feature in tributaries:
        assert feature.parent_id == parent.address.key
        recipient = receivers[feature.downstream_ids[0]]
        assert feature.width_m <= recipient.width_m
        assert feature.area_m2 <= recipient.area_m2
        end = np.asarray(feature.geometry[-1])
        distances = []
        for a, b in zip(recipient.geometry[:-1], recipient.geometry[1:], strict=True):
            a, b = np.asarray(a), np.asarray(b)
            vector = b - a
            t = (
                np.clip(np.dot(end - a, vector) / np.dot(vector, vector), 0, 1)
                if np.dot(vector, vector)
                else 0
            )
            distances.append(np.linalg.norm(end - (a + t * vector)))
        assert min(distances) < 1e-8
        assert feature.surface_m[0] >= feature.surface_m[-1]
    assert canonical_json(parent.anchor.__dict__) == before


def test_retained_small_lake_is_owned_once_by_its_parent_patch():
    base = backbone(min_river_area_m2=1)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    parent = replace(parent, footprints=())
    ground = np.full(16, parent.surface_m + 20)
    ground[0] = parent.surface_m - 10
    patch = fine.refine_patch(base, parent, ground)
    lakes = [f for f in patch.features if f.kind == "lake"]
    assert lakes
    facets = [p for p in patch.footprints if p.kind == "lake"]
    assert facets
    assert {p.feature_id for p in facets} == {f.feature_id for f in lakes}
    for lake in lakes:
        assert lake.parent_id == parent.address.key
        assert len(set(lake.surface_m)) == 1
        assert lake.downstream_ids
        assert lake.area_m2 >= base.settings.min_lake_area_m2


def _deep_ground():
    """A patch whose only new lake is 3 m deep, level with the outlet, which is dry."""
    base = backbone(min_river_area_m2=1e12)
    root = fine.root_cells(base)[0]
    outlet = replace(root.outlet, area_m2=root.local_area_m2)
    parent = replace(root, outlet=outlet, incoming=(), inherited=(), footprints=(), anchor=None)
    ground = np.full(16, outlet.surface_m + 30)
    ground[[5, 6]] = outlet.surface_m - fine.DEEP_LAKE_M
    return base, parent, ground


def _ground_around(monkeypatch, level):
    monkeypatch.setattr(fine, "_natural_ground", lambda _, points: np.full(len(points), level))


def test_a_new_lake_does_not_stand_high_above_the_ground_around_it(monkeypatch):
    base, parent, ground = _deep_ground()
    level = parent.outlet.surface_m
    _ground_around(monkeypatch, level - fine.HIGH_LAKE_M + 0.1)
    assert fine.refine_patch(base, parent, ground).footprints
    _ground_around(monkeypatch, level - fine.HIGH_LAKE_M - 0.1)
    assert not fine.refine_patch(base, parent, ground).features


def test_a_deep_lake_with_a_dry_outlet_drains_past_its_patch(monkeypatch):
    base, parent, ground = _deep_ground()
    outlet = parent.outlet
    _ground_around(monkeypatch, outlet.surface_m)
    (lake,) = fine.refine_patch(base, parent, ground).features
    assert lake.kind == "lake" and lake.downstream_ids == (parent.destination_id,)
    assert lake.outlet_geometry[-1] == fine._world_position(base, outlet.position)
    ground[[5, 6]] += 0.1
    assert not fine.refine_patch(base, parent, ground).features


def test_a_cell_names_the_water_of_the_cell_downstream():
    base = backbone(min_river_area_m2=2.5e6, **NO_LAKES)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    patch = fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))
    above = [
        (child.destination_id, patch.children[j].anchor.feature_id)
        for child, j in zip(patch.children, patch.targets, strict=True)
        if j >= 0 and child.anchor is None and patch.children[j].anchor is not None
    ]
    assert above and all(named == river for named, river in above)


NO_LAKES = {"min_lake_area_m2": 1e9, "major_lake_area_m2": 1e9}


def _low_ground(base, parent, *courses):
    """A patch without inherited water: one child 10 m above the outlet, the others 30 m."""
    outlet = replace(parent.outlet, area_m2=parent.local_area_m2)
    parent = replace(parent, outlet=outlet, incoming=(), inherited=(), footprints=(), anchor=None)
    ground = np.full(16, outlet.surface_m + 30)
    ground[5] = outlet.surface_m + 10
    return ground, fine.refine_patch(base, parent, ground, *courses)


def test_a_river_cuts_through_a_depression_without_a_lake():
    base = backbone(min_river_area_m2=1, **NO_LAKES)
    for parent in fine.root_cells(base):
        ground, patch = _low_ground(base, parent)
        assert not patch.footprints
        level = patch.parent.outlet.surface_m
        assert patch.surfaces_m[5] == (level if patch.targets[5] < 0 else ground[5])
        i = 5
        while i >= 0:
            assert patch.surfaces_m[i] <= ground[5]
            i = int(patch.targets[i])
        for i, target in enumerate(patch.targets):
            assert patch.surfaces_m[i] <= ground[i]
            assert target < 0 or patch.surfaces_m[target] <= patch.surfaces_m[i]
            assert patch.children[i].outlet.surface_m <= patch.surfaces_m[i]


def test_a_river_lies_no_higher_than_low_ground_between_two_children():
    base = backbone(min_river_area_m2=1, **NO_LAKES)
    parent = fine.root_cells(base)[5]
    dip = parent.outlet.surface_m + 3
    lowered = 0
    for k, (i, j) in enumerate(fine._PAIRS):
        courses = np.full(len(fine._PAIRS), np.inf)
        courses[k] = dip
        _, patch = _low_ground(base, parent, courses)
        for a, b in ((i, j), (j, i)):
            if patch.targets[a] == b:
                assert patch.children[a].outlet.surface_m <= dip
                lowered += 1
    assert lowered


def test_a_lake_stands_at_the_lowest_ground_of_its_children():
    base = backbone(min_river_area_m2=1)
    lakes = 0
    for parent in fine.root_cells(base):
        if parent.anchor is None:
            continue
        ground = np.full(16, parent.surface_m + 20)
        ground[0] = parent.surface_m + 5
        patch = fine.refine_patch(base, replace(parent, footprints=()), ground)
        for lake in patch.footprints:
            assert lake.surface_m == ground[0]
            lakes += 1
    assert lakes


def test_inherited_large_lake_geometry_is_shared_across_parent_cells():
    base = backbone()
    mesh = base.mesh
    ground = np.where(mesh.boundary, 100.0, 10.0)
    drainage = water.solve_backbone(mesh, ground, 2.0, base.settings)
    features = water.backbone_features(mesh, drainage, base.settings)
    base = replace(base, drainage=drainage, features=features, oceans=())
    parents = fine.root_cells(base)
    wet = [p for p in parents if any(f.kind == "lake" for f in p.footprints)]
    assert len(wet) > 1
    identities = {f.feature_id for p in wet for f in p.footprints}
    assert len(identities) == 1
    surfaces = {f.surface_m for p in wet for f in p.footprints}
    assert surfaces == {100.0}
    for parent in wet:
        before = canonical_json([p.__dict__ for p in parent.footprints])
        patch = fine.refine_cell(base, parent)
        inherited = [
            p for child in patch.children for p in child.footprints if p.feature_id in identities
        ]
        assert inherited
        assert all(p.surface_m == 100.0 for p in inherited)
        assert canonical_json([p.__dict__ for p in parent.footprints]) == before
        for i, target in enumerate(patch.targets):
            if target >= 0:
                assert patch.surfaces_m[i] >= patch.surfaces_m[target]
                assert patch.children[i].outlet.surface_m <= patch.surfaces_m[i]


@pytest.mark.parametrize("definition", [world(), world("sphere"), replace(world(), seed=43)])
def test_parent_anchor_is_its_own_channel_not_an_upstream_neighbours_segment(definition):
    base = backbone(definition, min_river_area_m2=1)
    for i, parent in enumerate(fine.root_cells(base)):
        if parent.anchor is not None:
            assert parent.anchor.nodes[0] == base.mesh.cell_ids[i]
            if base.world.geometry == "sphere":
                continue
            patch = fine.refine_cell(base, parent)
            x0, y0, x1, y1 = parent.address.bounds
            x0, x1 = x0 * 4000, x1 * 4000
            y0, y1 = y0 * 4000, y1 * 4000
            for feature in patch.features:
                assert all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in feature.geometry)


def feature_bytes(result):
    return {feature.feature_id: canonical_json(feature.__dict__) for feature in result.features}


@pytest.mark.parametrize(
    ("definition", "face", "options", "levels"),
    [
        (world(), "flat", {}, 1),
        (world("sphere"), "+x", {"min_river_area_m2": 100_000, "min_lake_area_m2": 100}, 1),
        (world("sphere"), "+x", {}, 0),  # its backbone cells are smaller than any river's land
    ],
)
def test_a_query_down_to_the_river_levels_holds_every_river(definition, face, options, levels):
    base = backbone(definition, **options)
    assert fine.river_levels(base) == levels < base.mesh.layout.depth
    window = (fine.WaterWindow(face, 1.0, 1.0, 3.0, 3.0),)
    few = fine.query_water(base, window, levels=levels)
    whole = fine.query_water(base, window)
    assert few.patches_evaluated < whole.patches_evaluated
    kept, every = feature_bytes(few), feature_bytes(whole)
    assert kept.items() <= every.items()
    added = every.keys() - kept.keys()
    assert not [name for name in added if name.startswith("river:")]


def test_crop_overlap_split_and_repeat_queries_share_identical_feature_geometry(tmp_path):
    base = backbone(min_river_area_m2=1)
    whole = fine.WaterWindow("flat", 1.0, 1.0, 1.1, 1.1)
    left = fine.WaterWindow("flat", 1.0, 1.0, 1.05, 1.1)
    right = fine.WaterWindow("flat", 1.05, 1.0, 1.1, 1.1)
    full = fine.query_water(base, (whole,))
    a = fine.query_water(base, (left,))
    b = fine.query_water(base, (right,))
    union = fine.query_water(base, (right, left, left))
    assert feature_bytes(union) == feature_bytes(full)
    shared = feature_bytes(a).keys() & feature_bytes(b).keys()
    assert shared
    assert all(feature_bytes(a)[key] == feature_bytes(b)[key] for key in shared)
    hashes = []
    for name in ("first", "second"):
        step_rng(base.world.seed, "world.water.basins").random(100)
        result = fine.query_water(base, (whole,))
        path = tmp_path / name
        path.write_bytes(canonical_json(result.to_dict()))
        hashes.append(hashlib.sha256(path.read_bytes()).hexdigest())
    assert hashes[0] == hashes[1]
    assert full.cache_bytes == 0
    assert full.max_live_patches <= base.mesh.layout.depth


def test_query_crosses_wrapped_and_cube_boundaries_without_changing_ports():
    base = backbone(world(boundary="wrap_x"), min_river_area_m2=1)
    cross = fine.query_water(base, (fine.WaterWindow("flat", 3.9, 1.0, 4.1, 1.1),))
    parts = fine.query_water(
        base,
        (
            fine.WaterWindow("flat", 3.9, 1.0, 4.0, 1.1),
            fine.WaterWindow("flat", 0.0, 1.0, 0.1, 1.1),
        ),
    )
    assert feature_bytes(cross) == feature_bytes(parts)
    sphere = backbone(world("sphere"), min_river_area_m2=1)
    for face in ("+x", "+y", "+z"):
        result = fine.query_water(sphere, (fine.WaterWindow(face, 0.0, 0.0, 0.01, 0.01),))
        assert result.patches_evaluated > 0
        assert result.max_live_patches <= sphere.mesh.layout.depth


def flat_segments(base, feature):
    """Start and end of each piece of a line in one plane: metres of the map, or the +x face."""
    points = np.asarray(feature.geometry, dtype=float)
    if base.world.geometry == "sphere":
        points = unit(points)
        points = base.world.radius_m * points[:, 1:] / points[:, :1]
    elif base.world.boundary == "wrap_x":
        points[:, 0] = np.unwrap(points[:, 0], period=base.world.width_m)
    return points[:-1], points[1:]


@pytest.mark.parametrize(
    "definition,windows",
    [
        (world(), [("flat", 0.8, 1.8, 1.2, 2.2)]),
        (world(boundary="wrap_x"), [("flat", 3.8, 1.8, 4.0, 2.2), ("flat", 0.0, 1.8, 0.2, 2.2)]),
        (world("sphere"), [("+x", 0.8, 0.8, 2.2, 2.2)]),
    ],
)
def test_new_rivers_bend_without_corners_crossings_or_rises(definition, windows):
    base = backbone(definition, min_river_area_m2=1000)
    cells = fine.root_cells(base)
    result = fine.query_water(base, tuple(fine.WaterWindow(*w) for w in windows), cells)
    inherited = {f.feature_id: f for cell in cells for f in cell.inherited}
    rivers = [f for f in result.features if f.kind == "river" and len(f.nodes) > 1]
    lines, sharp, new = [], 0, 0
    for river in rivers:
        assert all(a >= b for a, b in zip(river.surface_m[:-1], river.surface_m[1:], strict=True))
        a, b = flat_segments(base, river)
        lines.append((a, b))
        if river.feature_id in inherited:
            continue
        taken = 0  # the last points can be those of the world outlet it ends in
        target = inherited.get(river.downstream_ids[0])
        if target is not None and target.kind == "world-outlet":
            taken = len(set(river.nodes) & set(target.nodes))
        step = (b - a)[: len(a) - taken]
        step /= np.linalg.norm(step, axis=1)[:, None]
        new += 1
        sharp += bool(((step[:-1] * step[1:]).sum(axis=1) < np.cos(np.radians(60))).any())
    assert new > 20
    assert sharp <= new / 25  # a river that no curve fits stays straight and square
    for i, (a, b) in enumerate(lines):
        for c, d in lines[:i]:
            r, s, gap = (b - a)[:, None], (d - c)[None], c[None] - a[:, None]
            across = r[..., 0] * s[..., 1] - r[..., 1] * s[..., 0]
            with np.errstate(divide="ignore", invalid="ignore"):
                t = (gap[..., 0] * s[..., 1] - gap[..., 1] * s[..., 0]) / across
                u = (gap[..., 0] * r[..., 1] - gap[..., 1] * r[..., 0]) / across
            i_, k = np.nonzero((t > 0) & (t < 1) & (u > 0) & (u < 1))
            met = a[i_] + t[i_, k][:, None] * (b - a)[i_]
            ends = np.array((a[0], b[-1], c[0], d[-1]))
            assert (np.linalg.norm(met[:, None] - ends, axis=2).min(axis=1) < 0.01).all()


def test_query_work_limits_fail_before_refinement_and_do_not_expand_upstream(monkeypatch):
    base = backbone()

    def forbidden(*args, **kwargs):
        pytest.fail("patch evaluated before work preflight")

    monkeypatch.setattr(fine, "refine_patch", forbidden)
    monkeypatch.setattr(fine, "_patch_ground", forbidden)
    monkeypatch.setitem(water.LIMITS, "refinement_patches", 1)
    with pytest.raises(ValueError, match="patch.*budget"):
        fine.query_water(base, (fine.WaterWindow("flat", 0.0, 0.0, 4.0, 4.0),))
    monkeypatch.undo()
    for definition in (world(), world(width_m=16000000, height_m=16000000)):
        base = backbone(definition)
        scale = 4 / definition.width_m
        query = fine.WaterWindow("flat", 8000 * scale, 8000 * scale, 8512 * scale, 8512 * scale)
        result = fine.query_water(base, (query,))
        assert result.patches_evaluated <= 16 * base.mesh.layout.depth
        assert result.cache_bytes == 0
        assert result.max_live_patches <= base.mesh.layout.depth


@pytest.mark.parametrize(
    "window",
    [
        ("flat", 0.0, 0.0, 0.0, 1.0),
        ("bad", 0.0, 0.0, 1.0, 1.0),
        ("flat", float("nan"), 0.0, 1.0, 1.0),
    ],
)
def test_invalid_window_is_rejected(window):
    with pytest.raises(ValueError):
        fine.WaterWindow(*window)


def test_new_tributary_does_not_cross_an_unrelated_inherited_channel():
    base = backbone(min_river_area_m2=1, min_lake_area_m2=1e9, major_lake_area_m2=1e9)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    x0, y0, x1, y1 = parent.address.bounds
    barrier = water.WaterFeature(
        "barrier",
        "river",
        ("a", "b"),
        ((x0 * 4000, (y0 + 0.35) * 4000), (x1 * 4000, (y0 + 0.35) * 4000)),
        (parent.anchor.feature_id,),
        (parent.surface_m, parent.surface_m),
        1.0,
        1.0,
    )
    parent = replace(parent, inherited=(barrier, parent.anchor), footprints=())
    patch = fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))
    assert not any(
        f.kind == "river" and f.geometry[0][1] < (y0 + 0.35) * 4000 for f in patch.features
    )


def test_invalid_depth_model_and_geometry_fail_before_sampling(monkeypatch):
    base = backbone()
    parent = fine.root_cells(base)[0]

    def forbidden(*args, **kwargs):
        pytest.fail("terrain sampled before validation")

    monkeypatch.setattr(fine, "_children_geometry", forbidden)
    monkeypatch.setattr(fine, "_patch_ground", forbidden)
    for invalid in (
        replace(parent, address=fine.CellAddress("flat", base.mesh.layout.depth, 0, 0)),
        replace(parent, model_id="other-model"),
        replace(parent, address=fine.CellAddress("+x", 0, 0, 0)),
    ):
        with pytest.raises(ValueError):
            fine.refine_cell(base, invalid)


def test_refinement_geometry_limit_and_depth_rejection():
    base = backbone(min_river_area_m2=1, min_lake_area_m2=1e9, major_lake_area_m2=1e9)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    with pytest.MonkeyPatch.context() as m:
        m.setitem(water.LIMITS, "geometry_vertices", 1)
        # The parent retains its model identity under this injected limit for this check.
        parent = replace(parent, model_id=base.model_id)
        with pytest.raises(ValueError, match="geometry.*budget"):
            fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))


@pytest.mark.parametrize("definition", [world(), world(boundary="wrap_x"), world("sphere")])
def test_a_coarse_port_and_its_child_corner_have_identical_identity(definition):
    base = backbone(definition)
    for parent in fine.root_cells(base)[:8]:
        a = parent.address
        coarse = fine.flow_port(base, a, 1.0, 0.5, 20.0, 200.0)
        child = fine.CellAddress(a.face, 1, a.x * 4 + 3, a.y * 4 + 2)
        corner = fine.flow_port(base, child, 1.0, 0.0, 20.0, 200.0)
        assert coarse == corner


def test_small_lake_crossing_a_query_boundary_keeps_one_identity_and_surface():
    base = backbone(min_river_area_m2=1)
    selected = None
    for parent in fine.root_cells(base):
        patch = fine.refine_cell(base, parent)
        if patch.footprints:
            selected = patch.footprints[0]
            break
    assert selected is not None
    coordinates = np.asarray(selected.vertices)[:, :2] / 4000
    x0, y0 = coordinates.min(axis=0)
    x1, y1 = coordinates.max(axis=0)
    middle = (x0 + x1) / 2
    left = fine.query_water(
        base, (fine.WaterWindow("flat", float(x0), float(y0), float(middle), float(y1)),)
    )
    right = fine.query_water(
        base, (fine.WaterWindow("flat", float(middle), float(y0), float(x1), float(y1)),)
    )
    a = [p for p in left.footprints if p.feature_id == selected.feature_id]
    b = [p for p in right.footprints if p.feature_id == selected.feature_id]
    assert a and a == b
    assert all(p.surface_m == selected.surface_m for p in a)


def test_terminal_basin_refinement_retains_the_prescribed_sink_connection():
    base = backbone(world("sphere"), min_river_area_m2=1)
    mesh = base.mesh
    ground = np.full(len(mesh.cell_ids), 100.0)
    ground[0] = 20.0
    drainage = water.solve_backbone(mesh, ground, 2.0, base.settings)
    features = water.backbone_features(mesh, drainage, base.settings)
    base = replace(base, drainage=drainage, features=features, oceans=())
    parent = fine.root_cells(base)[0]
    patch = fine.refine_patch(base, parent, np.full(16, 100.0))
    sink = np.flatnonzero(patch.targets == -1)[0]
    assert patch.children[sink].outlet == parent.outlet
    assert parent.destination_id.startswith("terminal-basin:")
    assert patch.accumulation_m2[sink] == pytest.approx(4 * np.pi * 2000**2)


def test_new_lake_does_not_overlap_the_width_of_a_nearby_inherited_river():
    base = backbone(min_river_area_m2=1)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    x0, y0, x1, y1 = parent.address.bounds
    river = water.WaterFeature(
        "wide-bank",
        "river",
        ("a", "b"),
        ((x0 * 4000, y0 * 4000 + 990), (x1 * 4000, y0 * 4000 + 990)),
        (parent.anchor.feature_id,),
        (parent.surface_m, parent.surface_m),
        1e9,
        64.0,
    )
    parent = replace(parent, inherited=(river,), footprints=())
    ground = np.full(16, parent.surface_m + 20)
    ground[5] = parent.surface_m - 10
    patch = fine.refine_patch(base, parent, ground)
    assert not any(f.kind == "lake" for f in patch.features)


def test_materialized_local_channel_passes_through_its_prescribed_outlet():
    base = backbone(min_river_area_m2=1, min_lake_area_m2=1e9, major_lake_area_m2=1e9)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    patch = fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))
    for feature in patch.features:
        if feature.kind != "river":
            continue
        source = next(c for c in patch.children if feature.feature_id == "river:" + c.address.key)
        assert fine._world_position(base, source.outlet.position) in feature.geometry


def test_qualifying_lake_outflow_has_a_connected_spill_channel():
    base = backbone(min_river_area_m2=1)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    parent = replace(parent, footprints=())
    ground = np.full(16, parent.surface_m + 20)
    ground[0] = parent.surface_m - 10
    patch = fine.refine_patch(base, parent, ground)
    by_id = {f.feature_id: f for f in patch.features}
    lake = next(f for f in patch.features if f.kind == "lake")
    assert lake.downstream_ids[0] in by_id
    spill = by_id[lake.downstream_ids[0]]
    assert spill.kind == "river"
    assert len(lake.outlet_geometry) >= 2
    assert spill.geometry == lake.outlet_geometry
    assert spill.surface_m[0] == lake.surface_m[0]
    assert spill.area_m2 >= base.settings.min_river_area_m2


@pytest.mark.parametrize(
    "definition,address,ground",
    [
        (
            world(boundary="wrap_x"),
            ("flat", 0, 0, 2),
            [41, 182, 27, 157, 124, 115, 58, 77, 95, 129, 98, 28, 36, 162, 0, 96],
        ),
        (
            world("sphere"),
            ("+z", 0, 2, 1),
            [85, 30, 119, 52, 60, 144, 96, 69, 140, 164, 93, 82, 56, 139, 158, 111],
        ),
        (
            world("sphere"),
            ("+y", 0, 3, 3),
            [17, 15, 20, 19, 141, 96, 170, 196, 165, 177, 19, 64, 105, 65, 180, 139],
        ),
    ],
)
def test_fixed_carriers_and_latent_lake_inlets_keep_descending_profiles(
    definition, address, ground
):
    base = backbone(definition)
    parent = next(p for p in fine.root_cells(base) if p.address == fine.CellAddress(*address))
    patch = fine.refine_patch(base, parent, np.asarray(ground, dtype=float))
    for i, target in enumerate(patch.targets):
        assert patch.children[i].outlet.surface_m <= patch.surfaces_m[i] + 1e-9
        if target >= 0:
            assert patch.surfaces_m[i] + 1e-9 >= patch.surfaces_m[target]
    assert patch.accumulation_m2[patch.targets == -1].sum() == pytest.approx(parent.total_area_m2)


def test_inherited_large_lake_has_a_physical_outlet_without_changing_its_record():
    base = backbone(min_river_area_m2=1)
    mesh = base.mesh
    ground = np.where(mesh.boundary, 100.0, 10.0)
    drainage = water.solve_backbone(mesh, ground, 2.0, base.settings)
    features = water.backbone_features(mesh, drainage, base.settings)
    base = replace(base, drainage=drainage, features=features, oceans=())
    before = canonical_json(base.to_dict())
    roots = fine.root_cells(base)
    records = {f.feature_id: f for p in roots for f in p.inherited}
    lake = next(f for f in records.values() if f.kind == "lake")
    assert lake.outlet_feature_id in records
    spill = records[lake.outlet_feature_id]
    assert spill.kind == "river"
    assert spill.geometry == lake.outlet_geometry
    assert spill.surface_m[0] == lake.surface_m[0]
    assert canonical_json(base.to_dict()) == before


def test_new_lake_shores_do_not_relabel_a_different_canonical_port_profile():
    base = backbone(min_river_area_m2=1)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    parent = replace(parent, footprints=())
    ground = np.full(16, parent.surface_m + 20)
    ground[0] = parent.surface_m - 10
    patch = fine.refine_patch(base, parent, ground)
    assert patch.footprints
    for shape in patch.footprints:
        a = np.asarray(shape.vertices)[:, :2]
        for child in patch.children:
            point = np.asarray(child.outlet.position[:2])
            inside = np.all(point >= a.min(axis=0)) and np.all(point <= a.max(axis=0))
            if inside:
                assert child.outlet.surface_m == shape.surface_m


def test_a_protected_world_outlet_keeps_its_locked_edge_after_lake_selection():
    base = backbone()
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, 3, 2)
    )
    patch = fine.refine_patch(
        base,
        parent,
        np.asarray([134, 125, 88, 139, 179, 105, 122, 37, 136, 22, 142, 198, 87, 103, 58, 150.0]),
    )
    for child in patch.children:
        for port in child.incoming:
            fine._owner(base, child, port)


def test_planetary_default_backbone_query_keeps_fine_work_local():
    definition = world("sphere", radius_m=6371000)
    base = water.generate_backbone(definition, water.HydrologyDefinition(model="hierarchical-v1"))
    span = 512 * base.mesh.layout.columns / (2 * definition.radius_m)
    result = fine.query_water(
        base, (fine.WaterWindow("+x", 32.125, 32.125, 32.125 + span, 32.125 + span),)
    )
    assert result.patches_evaluated <= 256 * base.mesh.layout.depth
    assert result.max_live_patches <= base.mesh.layout.depth
    assert result.cache_bytes == 0


def test_window_limit_rejects_before_any_root_or_fine_expansion(monkeypatch):
    base = backbone()

    def forbidden(*args, **kwargs):
        pytest.fail("water expanded before window preflight")

    monkeypatch.setattr(fine, "root_cells", forbidden)
    with pytest.raises(ValueError, match="window"):
        fine.query_water(base, (fine.WaterWindow("flat", 0.0, 0.0, 0.01, 0.01),) * 65)


def test_new_spill_cannot_divert_transport_into_a_lower_incidental_sea():
    base = backbone(min_river_area_m2=1)
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, 2, 3)
    )
    patch = fine.refine_patch(
        base,
        parent,
        np.asarray([90, 121, 166, 44, 168, 194, 122, 129, 110, 69, 120, 81, 100, 28, 14, 86]),
    )
    for feature in patch.features:
        if feature.kind != "river":
            continue
        point = feature.geometry[-1]
        x0, y0, x1, y1 = parent.address.bounds
        endpoint = fine.flow_port(
            base,
            parent.address,
            (point[0] / 4000 - x0) / (x1 - x0),
            (point[1] / 4000 - y0) / (y1 - y0),
            feature.surface_m[-1],
            feature.area_m2,
        )
        child = patch.children[fine._owner(base, parent, endpoint)]
        assert feature.surface_m[-1] + 1e-9 >= child.outlet.surface_m
    for child in patch.children:
        fine.refine_cell(base, child)


def test_wrapped_edge_children_keep_equal_physical_source_areas():
    base = backbone(world(boundary="wrap_x"))
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, 3, 2)
    )
    patch = fine.refine_cell(base, parent)
    assert patch.local_areas_m2 == pytest.approx(np.full(16, parent.local_area_m2 / 16))


def test_tributary_interface_uses_the_inherited_carrier_surface():
    base = backbone(min_river_area_m2=1)
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, 1, 2)
    )
    patch = fine.refine_patch(
        base,
        parent,
        np.asarray([71, 93, 112, 192, 84, 92, 194, 42, 107, 7, 11, 18, 117, 100, 108, 194]),
    )
    north, south = patch.children[4], patch.children[8]
    assert patch.targets[4] == 8
    assert north.outlet in south.incoming
    assert north.outlet.surface_m == pytest.approx(107.0432754388)
    child = fine.refine_patch(
        base,
        south,
        np.asarray([173, 93, 127, 153, 175, 17, 80, 97, 164, 135, 176, 142, 173, 30, 113, 128]),
    )
    for i, target in enumerate(child.targets):
        if target >= 0:
            assert child.surfaces_m[i] + 1e-9 >= child.surfaces_m[target]


def test_locked_corner_profile_takes_precedence_over_a_different_edge_midpoint(monkeypatch):
    # The case was found with straight rivers around it.
    monkeypatch.setattr(fine, "_curved", lambda *args: args[4:6])
    base = backbone(min_river_area_m2=1)
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, 0, 1)
    )
    patch = fine.refine_patch(
        base,
        parent,
        np.asarray([165, 162, 6, 5, 25, 171, 193, 166, 19, 42, 22, 64, 173, 146, 171, 104]),
    )
    parent = next(c for c in patch.children if c.address == fine.CellAddress("flat", 1, 2, 6))
    child = fine.refine_patch(
        base,
        parent,
        np.asarray([3, 104, 60, 4, 140, 8, 103, 23, 107, 168, 137, 111, 159, 151, 50, 124]),
    )
    assert child.targets[10] == 9
    assert child.children[10].outlet.surface_m == pytest.approx(151.3280702970)
    assert child.children[10].outlet in child.children[9].incoming


@pytest.mark.parametrize(
    "boundary,root_address,root_ground,child_address,child_ground",
    [
        (
            "bounded",
            (1, 3),
            [36, 60, 146, 122, 50, 66, 108, 90, 130, 193, 11, 130, 185, 179, 7, 113],
            (6, 13),
            [186, 106, 50, 105, 18, 180, 101, 104, 113, 18, 176, 76, 150, 85, 107, 90],
        ),
        (
            "bounded",
            (3, 1),
            [151, 95, 141, 147, 91, 73, 194, 21, 75, 114, 185, 40, 134, 160, 163, 125],
            (14, 6),
            [171, 187, 57, 110, 96, 68, 92, 128, 8, 57, 29, 26, 64, 181, 120, 43],
        ),
        (
            "wrap_x",
            (3, 1),
            [170, 79, 131, 158, 198, 178, 40, 78, 157, 122, 97, 159, 56, 138, 10, 106],
            (14, 6),
            [144, 100, 23, 81, 154, 126, 140, 122, 124, 187, 191, 125, 44, 180, 137, 191],
        ),
    ],
)
def test_new_carriers_preserve_low_inlets_and_corner_outlet_access(
    boundary, root_address, root_ground, child_address, child_ground
):
    base = backbone(world(boundary=boundary), min_river_area_m2=1)
    parent = next(
        p for p in fine.root_cells(base) if p.address == fine.CellAddress("flat", 0, *root_address)
    )
    patch = fine.refine_patch(base, parent, np.asarray(root_ground))
    ports = {p.port_id: p for c in patch.children for p in (*c.incoming, c.outlet)}
    for feature in patch.features:
        if feature.kind == "river":
            for node, surface in zip(feature.nodes, feature.surface_m, strict=True):
                if node.startswith("port:") and node[5:] in ports:
                    assert surface == pytest.approx(ports[node[5:]].surface_m)
    parent = next(
        c for c in patch.children if c.address == fine.CellAddress("flat", 1, *child_address)
    )
    child = fine.refine_patch(base, parent, np.asarray(child_ground))
    assert child.accumulation_m2[child.targets == -1].sum() == pytest.approx(parent.total_area_m2)
    for i, j in enumerate(child.targets):
        if j >= 0:
            assert child.surfaces_m[j] <= child.surfaces_m[i] + 1e-9


def anchors(definition):
    """Every saved overview sample centre, by brute force: metres, or unit vectors on spheres."""
    rows, columns = overview_shape(definition)
    points = np.asarray(
        [
            overview_to_world(definition, x + 0.5, y + 0.5)
            for y in range(rows)
            for x in range(columns)
        ]
    )
    return unit(points) if definition.geometry == "sphere" else points


def unit(points):
    lon, lat = np.radians(np.asarray(points, dtype=float).reshape(-1, 2)).T
    return np.stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=1)


def distance_to_segment(definition, points, start, end):
    """Metres from the nearest anchor to one stored segment, independent of the solver."""
    if definition.geometry == "flat":
        a, b = np.array(start, dtype=float), np.array(end, dtype=float)
        shifts = (0.0,)
        if definition.boundary == "wrap_x":
            width = definition.width_m
            b[0] += width * np.rint((a[0] - b[0]) / width)
            shifts = (-width, 0.0, width)
        v = b - a
        best = np.inf
        for shift in shifts:
            p = points + (shift, 0)
            t = np.clip((p - a) @ v / max(v @ v, 1e-30), 0, 1)
            best = min(best, np.linalg.norm(p - a - t[:, None] * v, axis=1).min())
        return best
    a, b = unit(start)[0], unit(end)[0]

    def angle(p, q):
        return np.arctan2(np.linalg.norm(np.cross(p, q), axis=-1), np.sum(p * q, axis=-1))

    result = np.minimum(angle(points, a), angle(points, b))
    normal = np.cross(a, b)
    if np.linalg.norm(normal) > 1e-15:
        normal /= np.linalg.norm(normal)
        along = (points @ np.cross(normal, a) >= 0) & (points @ np.cross(b, normal) >= 0)
        cross = np.arcsin(np.minimum(np.abs(points @ normal), 1))
        result = np.where(along, cross, result)
    return result.min() * definition.radius_m


def river_clearance(definition, points, geometry):
    return min(
        distance_to_segment(definition, points, a, b)
        for a, b in zip(geometry[:-1], geometry[1:], strict=True)
    )


def facet_clearance(definition, points, shape):
    """Metres from the nearest anchor to a convex lake facet, zero for one inside it."""
    vertices = np.asarray(shape.vertices)
    if definition.geometry == "flat":
        corners = vertices[:, :2]
        edges = np.roll(corners, -1, axis=0) - corners
        offset = points[:, None, :] - corners[None, :, :]
        side = edges[:, 0] * offset[..., 1] - edges[:, 1] * offset[..., 0]
        facing = True
        ring = list(corners)
    else:
        side = points @ np.cross(vertices, np.roll(vertices, -1, axis=0)).T
        facing = points @ vertices.sum(axis=0) > 0
        lon = np.degrees(np.arctan2(vertices[:, 1], vertices[:, 0]))
        lat = np.degrees(np.arctan2(vertices[:, 2], np.hypot(vertices[:, 0], vertices[:, 1])))
        ring = list(zip(lon, lat, strict=True))
    if np.any(facing & (np.all(side >= 0, axis=1) | np.all(side <= 0, axis=1))):
        return 0.0
    return river_clearance(definition, points, ring + ring[:1])


def wide_world(resolution):
    return replace(world(height_m=12000, overview_resolution=resolution), seed=54)


def child_rivers(resolution):
    base = backbone(
        wide_world(resolution),
        min_river_area_m2=1,
        min_lake_area_m2=1e9,
        major_lake_area_m2=1e9,
    )
    parent = fine.root_cells(base)[7]  # inland: no coarse sea or lake reaches into it
    assert not parent.footprints
    patch = fine.refine_patch(base, parent, np.full(16, parent.surface_m + 20))
    return patch, {f.feature_id: f for f in patch.features}


@pytest.mark.usefixtures("undisplaced")
def test_fine_tributary_detours_around_an_overview_anchor():
    clear_patch, clear = child_rivers(1)
    patch, rerouted = child_rivers(27)
    direct, detoured = clear["river:flat:1:12:7"], rerouted["river:flat:1:12:7"]
    points = anchors(wide_world(27))
    clearance = direct.width_m / 2 + 1
    assert river_clearance(wide_world(27), points, direct.geometry) < clearance
    assert river_clearance(wide_world(27), points, detoured.geometry) >= clearance
    assert detoured.geometry != direct.geometry
    assert detoured.geometry[0] == direct.geometry[0]
    assert detoured.downstream_ids == direct.downstream_ids  # the curves join it at places apart
    assert detoured.area_m2 == direct.area_m2
    assert detoured.surface_m[0] == direct.surface_m[0]
    assert detoured.surface_m[-1] == direct.surface_m[-1]
    assert all(a >= b for a, b in zip(detoured.surface_m[:-1], detoured.surface_m[1:], strict=True))
    assert np.array_equal(patch.targets, clear_patch.targets)
    assert np.array_equal(patch.accumulation_m2, clear_patch.accumulation_m2)
    for child in patch.children:
        fine.refine_cell(
            backbone(
                wide_world(27),
                min_river_area_m2=1,
                min_lake_area_m2=1e9,
                major_lake_area_m2=1e9,
            ),
            child,
        )


@pytest.mark.usefixtures("undisplaced")
def test_tributary_without_a_clear_course_is_omitted_and_stays_omitted():
    # Resolution 16 puts an anchor on every child centre, so no new source has a clear course.
    lakes = {"min_lake_area_m2": 1e9, "major_lake_area_m2": 1e9}
    open_base = backbone(world(overview_resolution=1), min_river_area_m2=1, **lakes)
    base = backbone(world(overview_resolution=16), min_river_area_m2=1, **lakes)
    seen = 0
    for a, b in zip(fine.root_cells(open_base), fine.root_cells(base), strict=True):
        ground = np.full(16, a.surface_m + 20)
        allowed = fine.refine_patch(open_base, a, ground)
        first, second = fine.refine_patch(base, b, ground), fine.refine_patch(base, b, ground)
        seen += len(allowed.features)
        assert not first.features
        assert canonical_json(first.to_dict()) == canonical_json(second.to_dict())
        assert np.array_equal(first.accumulation_m2, allowed.accumulation_m2)
    assert seen


@pytest.mark.usefixtures("undisplaced")
def test_new_lake_is_excluded_by_an_anchor_in_its_interior():
    def lakes(resolution):
        base = backbone(world(overview_resolution=resolution), min_river_area_m2=1)
        parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
        parent = replace(parent, footprints=())
        ground = np.full(16, parent.surface_m + 20)
        ground[0] = parent.surface_m - 10
        return fine.refine_patch(base, parent, ground)

    open_patch = lakes(1)
    assert open_patch.footprints
    # Resolution 16 centres an anchor in every child cell, hundreds of metres from any shore.
    definition = world(overview_resolution=16)
    points = anchors(definition)
    for shape in open_patch.footprints:
        assert facet_clearance(definition, points, shape) == 0
        low, high = np.min(shape.vertices, axis=0)[:2], np.max(shape.vertices, axis=0)[:2]
        ring = [low, (high[0], low[1]), high, (low[0], high[1]), low]
        assert river_clearance(definition, points, ring) > 100
    blocked = lakes(16)
    assert not blocked.footprints
    assert not any(f.kind == "lake" for f in blocked.features)
    assert all(f.downstream_ids[0] != "" for f in blocked.features)


@pytest.mark.parametrize(
    "geometry,boundary,resolution,windows",
    [
        ("flat", "bounded", 32, [("flat", 1.0, 1.0, 1.3, 1.3)]),
        ("flat", "wrap_x", 32, [("flat", 3.7, 1.0, 4.0, 1.5), ("flat", 0.0, 1.0, 0.3, 1.5)]),
        ("sphere", None, 16, [("+y", 3.8, 2.8, 4.0, 3.0), ("-x", 0.0, 2.8, 0.2, 3.0)]),
        ("sphere", None, 32, [("+z", 0.0, 0.0, 0.2, 0.2), ("+y", 3.0, 1.0, 3.2, 1.2)]),
    ],
)
@pytest.mark.usefixtures("undisplaced")
def test_every_finer_feature_keeps_clear_of_every_anchor(geometry, boundary, resolution, windows):
    kwargs = {"overview_resolution": resolution}
    if boundary:
        kwargs["boundary"] = boundary
    definition = world(geometry, **kwargs)
    base = backbone(definition, min_river_area_m2=1)
    roots = fine.root_cells(base)
    inherited = {f.feature_id for f in base.features} | {
        f.feature_id for p in roots for f in p.inherited
    }
    result = fine.query_water(base, tuple(fine.WaterWindow(*w) for w in windows))
    points = anchors(definition)
    finer = [f for f in result.features if f.feature_id not in inherited]
    assert any(f.kind == "river" for f in finer)
    assert any(f.kind == "lake" for f in finer)
    outlet_tails = {
        q for p in roots for f in p.inherited if f.kind == "world-outlet" for q in f.geometry
    }
    for feature in finer:
        # A hidden spill lives only in its lake's outlet descriptor and must be clear too.
        path = feature.geometry if feature.kind == "river" else feature.outlet_geometry
        width = max(1.0, feature.width_m)
        for a, b in zip(path[:-1], path[1:], strict=True):
            if a in outlet_tails and b in outlet_tails:
                continue
            assert distance_to_segment(definition, points, a, b) >= width / 2 + 1 - 1e-6
    for shape in result.footprints:
        if shape.feature_id not in inherited:
            assert facet_clearance(definition, points, shape) > 1
    ids = {f.feature_id for f in result.features} | inherited
    assert all(d in ids for f in finer for d in f.downstream_ids)
    parts = [fine.query_water(base, (fine.WaterWindow(*w),)) for w in reversed(windows)]
    merged = {key: value for part in parts for key, value in feature_bytes(part).items()}
    assert merged == feature_bytes(result)


@pytest.mark.parametrize("geometry", ["flat", "sphere"])
def test_backbone_geometry_ignores_the_overview_lattice(geometry):
    def inherited(resolution):
        base = backbone(world(geometry, overview_resolution=resolution), min_river_area_m2=1)
        return [
            (p.inherited, p.footprints, p.incoming, p.outlet, p.anchor)
            for p in fine.root_cells(base)
        ]

    assert inherited(1) == inherited(16) == inherited(512)


def refine_chain(base, cell):
    """Refine from the root down to and including one canonical cell."""
    _, level, x, y = cell.split(":")
    level, x, y = int(level), int(x), int(y)
    scale = 4**level
    parent = next(
        p for p in fine.root_cells(base) if (p.address.x, p.address.y) == (x // scale, y // scale)
    )
    for step in range(1, level + 1):
        scale = 4 ** (level - step)
        parent = next(
            c
            for c in fine.refine_cell(base, parent).children
            if (c.address.x, c.address.y) == (x // scale, y // scale)
        )
    return parent, fine.refine_cell(base, parent)


@pytest.mark.parametrize(
    "seed,boundary,resolution,cell",
    [
        (5, "bounded", 1, "flat:2:17:42"),
        (3, "wrap_x", 1, "flat:2:9:38"),
        (3, "wrap_x", 27, "flat:2:9:38"),
    ],
)
def test_port_moved_off_a_child_boundary_by_roundoff_stays_on_it(seed, boundary, resolution, cell):
    definition = replace(world(boundary=boundary, overview_resolution=resolution), seed=seed)
    base = backbone(definition, min_river_area_m2=1)
    parent, patch = refine_chain(base, cell)
    assert patch.accumulation_m2[patch.targets == -1].sum() == pytest.approx(parent.total_area_m2)
    x0, y0, x1, y1 = parent.address.bounds
    for i, child in enumerate(patch.children):
        if patch.targets[i] < 0:
            continue
        neighbour = patch.children[patch.targets[i]]
        assert child.outlet in neighbour.incoming
        for side in (child, neighbour):
            u, v = fine._native(base, side.address, child.outlet)
            a, b, c, d = side.address.bounds
            assert a <= u <= c and b <= v <= d


@pytest.mark.parametrize(
    "seed,resolution,address",
    [
        (4, 8, ("+y", 0, 0, 0)),
        (15, 16, ("+x", 0, 1, 1)),
        (18, 8, ("-y", 0, 1, 1)),
        (22, 16, ("+x", 0, 0, 1)),
        (25, 8, ("+z", 0, 0, 1)),
    ],
)
def test_backbone_river_reaching_behind_a_cube_face_is_refined(seed, resolution, address):
    definition = replace(world("sphere", overview_resolution=resolution), seed=seed)
    base = water.generate_backbone(
        definition,
        water.HydrologyDefinition(
            model="hierarchical-v1",
            backbone_resolution=2,
            min_river_area_m2=1000,
            min_sea_share=1,
        ),
    )
    parent = next(p for p in fine.root_cells(base) if p.address == fine.CellAddress(*address))
    patch = fine.refine_cell(base, parent)
    assert patch.accumulation_m2[patch.targets == -1].sum() == pytest.approx(parent.total_area_m2)
    x0, y0, _, _ = parent.address.bounds
    hidden = 0
    for feature in parent.inherited:
        if feature.kind != "river":
            continue
        points = fine._feature_native(base, parent.address, feature)
        assert len(points) == len(feature.nodes)
        hidden += points.count(None)
        for a, b in zip(points[:-1], points[1:], strict=True):
            # Skipping a segment is exact only if it cannot reach this face at all.
            if (a is None) != (b is None):
                u, v = a or b
                assert not (0 <= u + x0 <= 2 and 0 <= v + y0 <= 2)
    assert hidden


def test_carriers_meeting_below_every_surrounding_datum_drain_through_their_junction():
    base = backbone()
    parent = fine.root_cells(base)[5]
    address = parent.address
    east = fine.flow_port(base, address, 1.0, 0.5, 119.0, 3e6)
    south = fine.flow_port(base, address, 0.5, 1.0, 118.0, 5e6)
    centre = fine.flow_port(base, address, 0.5, 0.5, 117.0, 0.0)
    outlet = fine.flow_port(base, address, 0.5, 0.0, 117.0, parent.local_area_m2 + 8e6)

    def carrier(name, start):
        return water.WaterFeature(
            name,
            "river",
            ("port:" + start.port_id, "port:" + centre.port_id),
            (start.position[:2], centre.position[:2]),
            ("lake",),
            (start.surface_m, centre.surface_m),
            start.area_m2,
            2.0,
        )

    parent = replace(
        parent,
        incoming=(east, south),
        outlet=outlet,
        surface_m=117.0,
        inherited=(carrier("east", east), carrier("south", south)),
        footprints=(),
        anchor=None,
    )
    patch = fine.refine_patch(base, parent, np.full(16, 130.0))
    # Child 10 owns the junction; both midpoints it could leave by carry a higher carrier datum.
    junction = patch.children[10].outlet
    assert junction.port_id == centre.port_id and junction.surface_m == 117.0
    assert junction in patch.children[patch.targets[10]].incoming
    assert patch.accumulation_m2[patch.targets == -1].sum() == pytest.approx(parent.total_area_m2)
    for i, j in enumerate(patch.targets):
        if j >= 0:
            assert patch.surfaces_m[j] <= patch.surfaces_m[i] + 1e-9
            assert patch.children[i].outlet in patch.children[j].incoming


def test_recovery_through_a_junction_never_admits_a_new_channel():
    # Accepting a carrier because the recovery could route around it broke a level deeper.
    definition = replace(world(overview_resolution=27, width_m=64000, height_m=64000), seed=8)
    base = water.generate_backbone(
        definition,
        water.HydrologyDefinition(
            model="hierarchical-v1", backbone_resolution=8, min_river_area_m2=100
        ),
    )
    parent, patch = refine_chain(base, "flat:3:95:505")
    assert patch.accumulation_m2[patch.targets == -1].sum() == pytest.approx(parent.total_area_m2)


@pytest.mark.parametrize(
    "definition",
    [world(), world("sphere"), world(boundary="wrap_x")],
    ids=["flat", "sphere", "wrap"],
)
def test_river_surfaces_cut_through_unretained_depressions(definition):
    base = water.generate_backbone(
        definition,
        water.HydrologyDefinition(
            model="hierarchical-v1", backbone_resolution=16, min_lake_depth_m=300.0
        ),
    )
    mesh = base.mesh
    # Rough ground: many pits, none deep enough to be a lake at this threshold.
    ground = np.random.default_rng(3).uniform(90, 130, len(mesh.cell_ids))
    filled = water.solve_backbone(mesh, ground, definition.sea_level_m, base.settings)
    drainage = water.breach_surfaces(filled)
    assert np.array_equal(drainage.targets, filled.targets)
    still = drainage.sea | drainage.lake
    ahead = np.full(len(still), -np.inf)  # level of the next lake or sea downstream
    for i in np.argsort(drainage.rank):
        parent = drainage.targets[i]
        if still[i]:
            ahead[i] = drainage.surface_m[i]
        elif parent >= 0:
            ahead[i] = ahead[parent]
        if parent >= 0:
            assert drainage.surface_m[i] >= drainage.surface_m[parent]
    # A river stands above its ground only where water ahead of it holds it there.
    held = drainage.surface_m == ahead
    assert np.all((drainage.surface_m <= ground) | still | held)
    assert np.all(drainage.surface_m <= filled.surface_m)
    assert np.array_equal(drainage.surface_m[still], filled.surface_m[still])
    assert np.any(drainage.surface_m < filled.surface_m)
    saved = base.drainage
    again = water.solve_backbone(mesh, saved.ground_m, definition.sea_level_m, base.settings)
    assert np.array_equal(saved.surface_m, water.breach_surfaces(again).surface_m)


def test_breaching_never_cuts_the_sill_that_holds_a_lake():
    definition = world()
    rough = water.HydrologyDefinition(
        model="hierarchical-v1", backbone_resolution=16, min_lake_depth_m=15.0
    )
    mesh = water.backbone_mesh(definition, rough)
    shared = 0  # sills that also carry a lower side depression, the case that used to drain them
    dammed = 0  # river cells below the lake ahead, which must hold them at its level
    for seed in range(10):
        ground = np.random.default_rng(seed).uniform(90, 130, len(mesh.cell_ids))
        filled = water.solve_backbone(mesh, ground, 2.0, rough)
        drainage = water.breach_surfaces(filled)
        ahead = np.full(len(ground), -np.inf)  # level of the next lake or sea downstream
        for i in np.argsort(filled.rank):
            if filled.sea[i] or filled.lake[i]:
                ahead[i] = filled.surface_m[i]
            elif filled.targets[i] >= 0:
                ahead[i] = ahead[filled.targets[i]]
        assert np.all(drainage.surface_m >= ahead)
        dammed += np.count_nonzero((ground < ahead) & ~filled.sea & ~filled.lake)
        for group in filled.lake_groups:
            first = min(group, key=lambda i: filled.rank[i])
            level = filled.surface_m[first]
            i = filled.targets[first]
            while i >= 0 and filled.surface_m[i] == level:
                assert drainage.surface_m[i] == level
                shared += any(
                    ground[j] < level and not filled.lake[j]
                    for j in np.flatnonzero(filled.targets == i)
                )
                i = filled.targets[i]
    assert shared and dammed


SIDES = {"west": (0.0, 0.5), "north": (0.5, 0.0), "east": (1.0, 0.5), "south": (0.5, 1.0)}


def confluences(base):
    """Every parent with one outlet side and, on each other side, nothing, a dry inlet at or
    above the outlet level, or a higher river to the centre; with and without an outlet carrier."""
    root = fine.root_cells(base)[5]
    x0, y0, x1, y1 = root.address.bounds
    size = base.world.width_m / base.mesh.layout.columns

    def metres(uv):
        return ((x0 + uv[0] * (x1 - x0)) * size, (y0 + uv[1] * (y1 - y0)) * size)

    def river(name, start, end, levels):
        # A carrier's nodes are port identities, which hold its exact position.
        nodes = tuple(
            "port:" + fine.flow_port(base, root.address, *uv, 0.0, 0.0).port_id
            for uv in (start, end)
        )
        return water.WaterFeature(
            "river:" + name,
            "river",
            nodes,
            (metres(start), metres(end)),
            ("sea:0",),
            levels,
            8.0,
            1e6,
        )

    for out, carried in product(SIDES, (True, False)):
        others = [side for side in SIDES if side != out]
        for choice in product((None, "low", "high", "river"), repeat=3):
            inherited = [river("out", (0.5, 0.5), SIDES[out], (10.0, 10.0))] if carried else []
            incoming = []
            for side, kind in zip(others, choice, strict=True):
                if kind is None:
                    continue
                level = 10.0 if kind == "low" else 12.0
                incoming.append(fine.flow_port(base, root.address, *SIDES[side], level, 1e6))
                if kind == "river":
                    inherited.append(river(side, SIDES[side], (0.5, 0.5), (12.0, 10.0)))
            area = root.local_area_m2 + 1e6 * len(incoming)
            outlet = fine.flow_port(base, root.address, *SIDES[out], 10.0, area)
            yield replace(
                root,
                incoming=tuple(incoming),
                outlet=outlet,
                surface_m=10.0,
                inherited=tuple(inherited),
                footprints=(),
                anchor=None,
            )


def assert_routed(parent, patch):
    assert np.count_nonzero(patch.targets == -1) == 1
    sink = int(np.flatnonzero(patch.targets == -1)[0])
    assert patch.children[sink].outlet == parent.outlet
    assert patch.accumulation_m2[sink] == pytest.approx(parent.total_area_m2)
    received = {port for child in patch.children for port in child.incoming}
    assert set(parent.incoming) <= received
    for i, target in enumerate(patch.targets):
        child = patch.children[i]
        assert all(p.surface_m >= child.outlet.surface_m - 1e-9 for p in child.incoming)
        if target >= 0:
            assert patch.rank[target] < patch.rank[i]
            assert patch.surfaces_m[target] <= patch.surfaces_m[i] + 1e-9
            assert child.outlet in patch.children[target].incoming


@pytest.mark.parametrize("carriers_block_everything", [False, True])
def test_every_small_confluence_has_a_route(monkeypatch, carriers_block_everything):
    if carriers_block_everything:

        def blocked(*args):
            raise fine._Unroutable("forced")

        monkeypatch.setattr(fine, "_carrier_route", blocked)
    base = backbone()
    count = 0
    for parent in confluences(base):
        patch = fine.refine_patch(base, parent, np.full(16, 30.0))
        assert_routed(parent, patch)
        junction = max(patch.children, key=lambda child: len(child.incoming))
        if len(junction.incoming) > 1:
            assert_routed(junction, fine.refine_patch(base, junction, np.full(16, 30.0)))
        count += 1
    assert count == 4 * 2 * 4**3


def test_lake_inlet_beside_two_higher_rivers_exports_the_reported_region():
    definition = WorldDefinition(
        seed=42,
        geometry="flat",
        geography="world",
        width_m=4000000,
        height_m=4000000,
        boundary="wrap_x",
        hydrology=water.HydrologyDefinition(model="hierarchical-v1"),
    )
    base = water.generate_backbone(definition, definition.hydrology)
    region = Region(218494, 2218494, 512, 512)
    result = fine.query_water(base, water_windows(definition, base, region))
    assert result.patches_evaluated > 0

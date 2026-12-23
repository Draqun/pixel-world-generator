"""Generalised major water on the overview lattice; presentation only, no I/O.

Only saved backbone geometry is used, and nothing here feeds back into terrain.
"""

from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.overview import overview_shape
from pixel_world.water_refinement import WaterFootprint
from pixel_world.world import WorldDefinition
from pixel_world.world_water import WaterFeature, WorldBackbone

LEGEND = {"0": "dry", "1": "sea", "2": "lake", "3": "river"}
_SEA, _LAKE, _RIVER = 1, 2, 3
_COLOURS = {_SEA: (30, 70, 150), _LAKE: (50, 130, 220), _RIVER: (40, 170, 255)}
_CHANNELS = ("river", "world-outlet")  # a wide outlet is the last reach of its river
_SUBSTEPS = 4  # line samples per overview pixel
_STEM_OFFSETS = ((0, 0), (0, 1), (1, 0), (1, 1))  # a two-pixel line in any direction


def check_overview_water(world: WorldDefinition, water: str) -> None:
    """Reject unsupported overview water requests before any generation or write."""
    if water not in ("none", "major"):
        raise ValueError(
            f"overview water {water!r} is unavailable; use none or major "
            "(detailed is region-only; exact drainage is not supported)"
        )
    if water == "major" and world.hydrology.model == "none":
        raise ValueError(
            "overview water 'major' is unavailable for a world without hydrology; "
            "use --water none, or create a project with --hydrology hierarchical"
        )


@dataclass(frozen=True)
class MajorWater:
    """Features chosen for presentation; every collection is in canonical order."""

    features: tuple[WaterFeature, ...]  # drawn water plus the terminal basins it drains to
    footprints: tuple[WaterFootprint, ...]  # sea and selected lake polygons
    # River segments through filtered lakes: (selected outlet channel, lake, segments).
    crossings: tuple[tuple[str, str, tuple], ...]
    links: tuple[tuple[str, str], ...]  # (upstream, downstream) among all physical features
    omitted: tuple[tuple[str, int], ...]  # physical water filtered out, counted by kind


def _lake_links(base: WorldBackbone, lake: WaterFeature) -> list[tuple[str, tuple]]:
    """(cell, segment) for every drainage link between two cells of one lake."""
    position = dict(zip(lake.nodes, lake.geometry, strict=True))
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    links = []
    for node in lake.nodes:
        target = base.drainage.targets[index[node]] if node in index else -1
        below = base.mesh.cell_ids[target] if target >= 0 else None
        if below in position:
            links.append((node, (position[node], position[below])))
    return links


def river_thresholds(base: WorldBackbone) -> dict[str, float]:
    """Drainage areas in m2 that the saved cell counts mean on this backbone."""
    settings = base.settings
    cell = float(base.mesh.areas_m2.mean())
    river = max(settings.min_river_area_m2, settings.major_river_cells * cell)
    return {
        "major_river_drainage_area_m2": river,
        # Not scaled with the floor: on 4 and 8 km worlds that would hide every river. A mouth
        # drains at least as much as any reach above it, so the river threshold is its minimum.
        "major_system_drainage_area_m2": max(river, settings.major_system_cells * cell),
        # Stems stay the same multiple of a river when the floor binds, or all would be stems.
        "main_stem_drainage_area_m2": river * settings.main_stem_cells / settings.major_river_cells,
    }


def _mouth_areas(base: WorldBackbone) -> dict[str, float]:
    """For every backbone cell, the drainage area where its river system ends."""
    drainage = base.drainage
    mouth = drainage.accumulation_m2.copy()
    for i in np.argsort(drainage.rank):  # receivers before their tributaries
        target = drainage.targets[i]
        if target >= 0 and not drainage.sea[target]:
            mouth[i] = mouth[target]
    return dict(zip(base.mesh.cell_ids, mouth.tolist(), strict=True))


def major_water(world: WorldDefinition) -> MajorWater:
    """Select the sea, large lakes and the rivers of large river systems by saved thresholds."""
    check_overview_water(world, "major")
    base, cells = water_model(world)
    settings = world.hydrology
    physical = {f.feature_id: f for cell in cells for f in cell.inherited}
    limits, mouths = river_thresholds(base), _mouth_areas(base)
    river_area = limits["major_river_drainage_area_m2"]
    system_area = limits["major_system_drainage_area_m2"]
    chosen, omitted = set(), {"lake": 0, "river": 0}
    for key, feature in sorted(physical.items()):
        if feature.kind == "sea":
            chosen.add(key)
        elif feature.kind == "lake":
            if feature.area_m2 >= settings.major_lake_area_m2:
                chosen.add(key)
            else:
                omitted["lake"] += 1
        elif feature.kind in _CHANNELS and feature.width_m > 0:
            # A channel starts at its backbone cell, which names its river system.
            if feature.area_m2 >= river_area and mouths[feature.nodes[0]] >= system_area:
                chosen.add(key)
            else:
                omitted["river"] += 1
    # A lake's outlet channel carries its lake's downstream, so it sits between the two.
    links = {(key, other) for key, f in physical.items() for other in f.downstream_ids}
    links |= {
        (key, f.outlet_feature_id)
        for key, f in physical.items()
        if getattr(f, "outlet_feature_id", None)
    }
    chosen |= {
        other for key, other in links if key in chosen and physical[other].kind == "terminal-basin"
    }

    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    drainage = base.drainage
    crossings = []
    for key, lake in sorted(physical.items()):
        outlet = getattr(lake, "outlet_feature_id", None)
        if lake.kind != "lake" or key in chosen or outlet not in chosen:
            continue
        segments = tuple(
            segment
            for node, segment in _lake_links(base, lake)
            if drainage.accumulation_m2[index[node]] >= river_area
        )
        crossings.append((outlet, key, segments))

    footprints = {
        (s.feature_id, s.parent_id, s.vertices): s
        for cell in cells
        for s in cell.footprints
        if s.feature_id in chosen
    }
    return MajorWater(
        tuple(physical[key] for key in sorted(chosen)),
        tuple(footprints[key] for key in sorted(footprints)),
        tuple(crossings),
        tuple(sorted(links)),
        tuple(sorted(omitted.items())),
    )


def _directions(points: NDArray) -> NDArray:
    lon, lat = np.deg2rad(points).T
    return np.stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=-1)


def _lonlat(vectors: NDArray) -> NDArray:
    x, y, z = vectors.T
    lat = np.rad2deg(np.arctan2(z, np.hypot(x, y)))
    lon = (np.rad2deg(np.arctan2(y, x)) + 180) % 360 - 180
    return np.stack((np.where(abs(lat) == 90, 0.0, lon), lat), axis=-1)


def _steps(count: NDArray) -> tuple[NDArray, NDArray]:
    """For count[i] + 1 points on segment i: the segment of each point and its fraction."""
    segment = np.repeat(np.arange(len(count)), count + 1)
    step = np.arange(len(segment)) - np.repeat(np.cumsum(count + 1) - count - 1, count + 1)
    return segment, step / np.maximum(count[segment], 1)


def _line_pixels(world: WorldDefinition, segments: NDArray) -> tuple[NDArray, NDArray]:
    """Rows and columns of an 8-connected line along each (start, end) world segment."""
    rows, columns = overview_shape(world)
    start, end = segments[:, 0], segments[:, 1]
    if world.geometry == "sphere":
        a, b = _directions(start), _directions(end)
        angle = np.arccos(np.clip((a * b).sum(axis=1), -1, 1))
        segment, t = _steps(np.ceil(angle / (np.pi / rows) * _SUBSTEPS).astype(np.int64) + 1)
        lon, lat = _lonlat(a[segment] * (1 - t[:, None]) + b[segment] * t[:, None]).T
        u, v = (lon + 180) / 360 * columns, (90 - lat) / 180 * rows
    else:
        scale = np.array((columns / world.width_m, rows / world.height_m))
        step = end - start
        if world.boundary == "wrap_x":
            step[:, 0] -= np.rint(step[:, 0] / world.width_m) * world.width_m
        length = abs(step * scale).max(axis=1)
        segment, t = _steps(np.ceil(length * _SUBSTEPS).astype(np.int64) + 1)
        u, v = ((start[segment] + t[:, None] * step[segment]) * scale).T
    column, row = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"

    # Join consecutive samples in image space, the short way round the wrapped columns.
    joined = np.flatnonzero(segment[1:] == segment[:-1])
    across, down = column[joined + 1] - column[joined], row[joined + 1] - row[joined]
    if wraps:
        across -= np.rint(across / columns).astype(np.int64) * columns
    pair, t = _steps(np.maximum(abs(across), abs(down)))
    column = np.rint(column[joined][pair] + t * across[pair]).astype(np.int64)
    row = np.rint(row[joined][pair] + t * down[pair]).astype(np.int64)
    column = column % columns if wraps else np.clip(column, 0, columns - 1)
    return np.clip(row, 0, rows - 1), column


def overview_water_raster(world: WorldDefinition, major: MajorWater) -> NDArray[np.uint8]:
    """Categories (0 dry, 1 sea, 2 lake, 3 river) on the overview lattice, sea > lake > river."""
    rows, columns = overview_shape(world)
    base, cells = water_model(world)
    shown = {f.feature_id for f in major.features}
    cells = tuple(
        replace(
            cell,
            inherited=tuple(f for f in cell.inherited if f.feature_id in shown),
            footprints=tuple(s for s in cell.footprints if s.feature_id in shown),
        )
        for cell in cells
    )
    x, y = (np.arange(columns) + 0.5) / columns, (np.arange(rows) + 0.5) / rows
    if world.geometry == "sphere":
        first, second = -180 + 360 * x[None, :], 90 - 180 * y[:, None]
    else:
        first, second = x[None, :] * world.width_m, y[:, None] * world.height_m
    # Physical footprint at pixel centres; the symbols below make subpixel water visible.
    water = WaterConditioner(base, cells=cells).sample(first, second)[0]

    # A pixel at every sea and lake node, lakes also joined along their drainage links.
    for code, kind in ((_SEA, "sea"), (_LAKE, "lake")):
        symbols = []
        for feature in major.features:
            if feature.kind == kind:
                symbols += [(point, point) for point in feature.geometry]
                if kind == "lake":
                    symbols += [segment for _, segment in _lake_links(base, feature)]
        if symbols:
            row, column = _line_pixels(world, np.asarray(symbols, dtype=float))
            below = (water[row, column] == 0) | (water[row, column] > code)  # precedence
            water[row[below], column[below]] = code

    segments = [
        pair
        for f in major.features
        if f.kind in _CHANNELS
        for pair in zip(f.geometry[:-1], f.geometry[1:], strict=True)
    ]
    segments += [pair for _, _, crossing in major.crossings for pair in crossing]
    _draw_rivers(world, water, segments)
    stem_area = river_thresholds(base)["main_stem_drainage_area_m2"]
    _draw_rivers(world, water, _main_stem_segments(base, major, stem_area), _STEM_OFFSETS)
    return water


def _main_stem_segments(base: WorldBackbone, major: MajorWater, area: float) -> list[tuple]:
    """Shown channel segments, also through filtered lakes, that drain at least `area`."""
    segments = [
        pair
        for f in major.features
        if f.kind in _CHANNELS and f.area_m2 >= area
        for pair in zip(f.geometry[:-1], f.geometry[1:], strict=True)
    ]
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    lakes = {f.feature_id: f for f in base.features if f.kind == "lake"}
    for _, key, _ in major.crossings:
        segments += [
            segment
            for node, segment in _lake_links(base, lakes[key])
            if base.drainage.accumulation_m2[index[node]] >= area
        ]
    return segments


def _draw_rivers(
    world: WorldDefinition,
    water: NDArray[np.uint8],
    segments: list[tuple],
    offsets: tuple[tuple[int, int], ...] = ((0, 0),),
) -> None:
    """Colour dry pixels along each segment, so a symbol never covers sea or lake."""
    if not segments:
        return
    rows, columns = water.shape
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    row, column = _line_pixels(world, np.asarray(segments, dtype=float))
    for down, across in offsets:
        r = np.minimum(row + down, rows - 1)
        c = (column + across) % columns if wraps else np.minimum(column + across, columns - 1)
        dry = water[r, c] == 0
        water[r[dry], c[dry]] = _RIVER


def overview_water_preview(
    pixels: NDArray[np.uint16], water: NDArray[np.uint8]
) -> NDArray[np.uint8]:
    """RGB overlay: grayscale terrain height with blue water."""
    shade = ((pixels.astype(np.uint32) + 128) // 257).astype(np.uint8)
    image = np.repeat(shade[..., None], 3, axis=2)
    for code, colour in _COLOURS.items():
        image[water == code] = colour
    return image


def _presentation(world: WorldDefinition, major: MajorWater) -> dict:
    settings = world.hydrology
    base, _ = water_model(world)
    return {
        "legend": LEGEND,
        "precedence": "sea over lake over river",
        "thresholds": {
            "major_river_cells": settings.major_river_cells,
            "major_system_cells": settings.major_system_cells,
            "main_stem_cells": settings.main_stem_cells,
            "mean_backbone_cell_area_m2": float(base.mesh.areas_m2.mean()),
            **river_thresholds(base),
            "river": (
                "drains at least major_river_drainage_area_m2 in a system whose mouth drains at "
                "least major_system_drainage_area_m2"
            ),
            "major_lake_area_m2": settings.major_lake_area_m2,
            "sea": "every modelled sea",
        },
        "generalisation": {
            "sampling": "physical footprints at overview pixel centres, plus symbols",
            "river_display_width": "at least one overview pixel, 8-connected",
            "main_stem_display_width": (
                "two overview pixels at or above main_stem_drainage_area_m2, never over sea or lake"
            ),
            "sea_display_size": "at least one overview pixel at each backbone node",
            "lake_display_size": (
                "at least one overview pixel at each backbone node, joined along drainage links"
            ),
            "physical_width_field": "width_m; display width is symbolic, not physical",
            "pixel_meaning": "categorical depiction, not fractional water coverage",
        },
        "omitted_by_presentation": dict(major.omitted),
        "exact_global_drainage": False,
    }


def overview_water_document(world: WorldDefinition, major: MajorWater) -> dict:
    """The water.json payload: canonical features in world coordinates and SI units."""
    base, _ = water_model(world)
    shown = {f.feature_id for f in major.features}
    crossings = {
        outlet: [{"lake_id": lake, "line": line} for line in lines]
        for outlet, lake, lines in major.crossings
    }
    polygons = {}
    for shape in major.footprints:
        vertices = np.asarray(shape.vertices, dtype=float)
        ring = _lonlat(vertices) if world.geometry == "sphere" else vertices[:, :2]
        polygons.setdefault(shape.feature_id, []).append(ring.tolist())
    upstream, downstream = {}, {}
    for source, target in major.links:
        downstream.setdefault(source, []).append(target)
        upstream.setdefault(target, []).append(source)
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}

    features = []
    for feature in major.features:
        key, kind = feature.feature_id, feature.kind
        record = {"id": key, "kind": kind}
        for name, others in (("upstream", upstream), ("downstream", downstream)):
            outlet = getattr(feature, "outlet_feature_id", None)
            # The outlet channel has its own field; downstream_ids stay as the model records them.
            ids = [
                other for other in others.get(key, []) if name != "downstream" or other != outlet
            ]
            record[f"{name}_ids"] = [other for other in ids if other in shown]
            record[f"omitted_{name}_ids"] = [other for other in ids if other not in shown]
        if kind in ("sea", "lake"):
            record["polygons"] = polygons.get(key, [])
            record["surface_m"] = feature.surface_m[0]
            record["area_m2"] = feature.area_m2
            if kind == "lake":
                spill = min(feature.nodes, key=lambda node: base.drainage.rank[index[node]])
                record["drainage_area_m2"] = float(base.drainage.accumulation_m2[index[spill]])
                outlet = getattr(feature, "outlet_feature_id", None)
                record["outlet_id"] = outlet if outlet in shown else None
                record["omitted_outlet_id"] = None if outlet in shown else outlet
        else:
            record["line"] = feature.geometry
            record["node_surface_m"] = feature.surface_m
            record["drainage_area_m2"] = feature.area_m2
            record["width_m"] = feature.width_m
            if crossings.get(key):
                record["lines_through_omitted_lake"] = crossings[key]
        features.append(record)

    sphere = world.geometry == "sphere"
    return {
        "format": "major-water-overview-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "model": world.hydrology.model,
        "model_id": world.hydrology.model_id(world),
        "parameters": world.hydrology.to_dict(),
        "units": {
            "position": "[longitude, latitude] degrees" if sphere else "[x, y] metres",
            "width_and_elevation": "metres",
            "area": "square metres",
        },
        "edges": "great-circle arcs" if sphere else "straight; x wraps only if the world does",
        "drainage": "model-estimated areas, not exact metre-scale catchments",
        "status": "estimated and generalised major water",
        **_presentation(world, major),
        "features": features,
    }


def overview_water_metadata(world: WorldDefinition, major: MajorWater, metadata: dict) -> dict:
    """Turn terrain-only overview metadata into that of the major-water variant."""
    water = metadata["water"] | {
        "status": "included: generalised major water",
        "coverage": "whole world: major features of the backbone network",
        "unresolved_detail": (
            "water below the presentation thresholds is omitted from this image, not absent; "
            + metadata["water"]["unresolved_detail"]
        ),
        "layers": ["water.png", "water.json", "water-preview.png"],
        **_presentation(world, major),
    }
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "water"]
    return metadata | {"water": water, "omitted_layers": omitted}

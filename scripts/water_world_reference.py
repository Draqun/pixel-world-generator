"""Export world-water reference projects and crops, check them and measure resources."""

import json
import math
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

from pixel_world.biomes import BIOMES
from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.displacement import Displacement
from pixel_world.png import read_png
from pixel_world.region_water import generate_region_water
from pixel_world.regional import Region, generate_region, water_windows
from pixel_world.water_refinement import query_water
from pixel_world.world import HydrologyDefinition, WorldDefinition, canonical_json
from pixel_world.world_water import WaterFeature
from pixel_world.writer import create_project, load_project
from water_json_check import assert_json_matches_png

SIZE = 512
SEEDS = (42, 7, 1, 2)  # the first whose world has every required feature is used
# The CLI, reporting its own peak on exit: the ru_maxrss of a child also counts what it held of
# this process before exec.
_REPORTING_CLI = """
import atexit, runpy, sys

def report():
    with open("/proc/self/status") as status:
        print(next(l for l in status if l.startswith("VmHWM:")).split()[1], file=sys.stderr)

atexit.register(report)
runpy.run_module("pixel_world", run_name="__main__", alter_sys=True)
"""
STEP_M = 64.0  # spacing of the samples that look for mouths and crossings along a river
CANDIDATES = 24  # river features tried per kind of crop, which bounds the search
WORLDS = {
    "bounded": {"geometry": "flat", "width_m": 4_000_000, "height_m": 4_000_000},
    "wrapped": {
        "geometry": "flat",
        "width_m": 4_000_000,
        "height_m": 4_000_000,
        "boundary": "wrap_x",
    },
    "sphere": {"geometry": "sphere", "radius_m": 6_371_000},
}


def _region(world: WorldDefinition, point: tuple) -> Region:
    if world.geometry == "sphere":
        return Region(-SIZE // 2, -SIZE // 2, SIZE, SIZE, float(point[0]), float(point[1]))
    x, y = (math.floor(value) - SIZE // 2 for value in point)
    if world.boundary == "bounded":
        x = min(max(x, 0), int(world.width_m) - SIZE)
    return Region(x, min(max(y, 0), int(world.height_m) - SIZE), SIZE, SIZE)


def _course(world: WorldDefinition, moved: Displacement, river: WaterFeature) -> np.ndarray:
    """World positions about every STEP_M along a river."""
    nodes = moved.points(*np.asarray(river.geometry, dtype=float).T)
    sphere = world.geometry == "sphere"
    wraps = not sphere and world.boundary == "wrap_x"
    scale = world.radius_m if sphere else 1.0
    pieces = []
    for start, end in zip(nodes[:-1], nodes[1:], strict=True):
        step = end - start
        if wraps:
            step[0] -= np.rint(step[0] / world.width_m) * world.width_m
        count = max(2, math.ceil(np.linalg.norm(step) * scale / STEP_M))
        pieces.append(start + np.linspace(0, 1, count)[:, None] * step)
    points = np.concatenate(pieces)
    if sphere:
        points /= np.linalg.norm(points, axis=1)[:, None]
    elif wraps:
        points[:, 0] %= world.width_m
    return np.stack(moved.positions(moved.real(points)), axis=1)


def _placed(moved: Displacement, position: tuple) -> np.ndarray:
    """Where a saved (carrier) position lies in the world."""
    point = moved.points(*np.asarray(position, dtype=float))
    return np.concatenate(moved.positions(moved.real(point)))


def _mouths(world: WorldDefinition, moved: Displacement, rivers: list) -> list:
    """Where each river first runs into sea water."""
    base, cells = water_model(world)
    conditioner = WaterConditioner(base, cells=cells)
    found = []
    for river in rivers:
        positions = _course(world, moved, river)
        sea = np.flatnonzero(conditioner.sample(*positions.T)[0] == 1)
        if sea.size:
            found.append(positions[sea[0]])
    return found


def _candidates(world: WorldDefinition) -> dict[str, list]:
    """Positions worth a crop, by kind, in a fixed order taken from the backbone."""
    base, cells = water_model(world)
    moved = Displacement(base)
    features = {f.feature_id: f for cell in cells for f in cell.inherited}
    rivers = sorted(
        (f for f in features.values() if f.kind == "river"),
        key=lambda f: (-f.area_m2, f.feature_id),
    )
    inflows = {}
    for river in rivers:
        inflows.setdefault(river.downstream_ids[0], []).append(river)
    joins = sorted(
        (key for key, found in inflows.items() if len(found) > 1 and key in features),
        key=lambda key: (-inflows[key][1].area_m2, key),
    )
    joins = [key for key in joins if features[key].kind == "river"][:CANDIDATES]
    ports = [f.geometry[1] for f in rivers]
    into_sea = [f for f in rivers if f.downstream_ids[0].startswith("sea:")][:CANDIDATES]
    major = [_placed(moved, port) for port in ports[:CANDIDATES]]
    confluences = [_placed(moved, features[key].geometry[0]) for key in joins]
    found = {
        "major-river": major,
        "river-mouth": _mouths(world, moved, into_sea),
        "confluence": confluences,
        "small-lake": confluences + major,
    }
    if world.geometry == "sphere":
        # Rivers whose saved port lies on a cube-face edge, followed to where they cross one.
        lon, lat = np.deg2rad(ports).T
        parts = (np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat))
        largest = np.sort(np.abs(np.stack(parts, axis=1)), axis=1)
        on_edge = largest[:, 2] - largest[:, 1] < 1e-9
        found["seam"] = []
        for river in [f for f, edge in zip(rivers, on_edge, strict=True) if edge][:CANDIDATES]:
            positions = _course(world, moved, river)
            placed = np.abs(moved.points(*positions.T))
            face = placed.argmax(axis=1)
            found["seam"] += list(positions[np.flatnonzero(np.diff(face))[:1]])
        polar = sorted(ports, key=lambda p: -abs(p[1]))[:CANDIDATES]
        found["pole"] = [_placed(moved, port) for port in polar]
    elif world.boundary == "wrap_x":
        near = sorted(rivers, key=lambda f: min(min(x, world.width_m - x) for x, _ in f.geometry))
        found["join"] = []
        for river in near[:CANDIDATES]:
            positions = _course(world, moved, river)
            jumps = np.flatnonzero(np.abs(np.diff(positions[:, 0])) > world.width_m / 2)
            found["join"] += [(0.0, y) for y in positions[jumps[:1], 1]]
    return found


def _choose(world: WorldDefinition, kind: str, point: tuple) -> tuple[Region, dict] | None:
    """The crop around a candidate if it shows what its kind promises, with its query work."""
    base, cells = water_model(world)
    region = _region(world, point)
    water = query_water(base, water_windows(world, base, region), cells)
    if kind == "small-lake":
        lakes = sorted(
            f.feature_id for f in water.features if f.kind == "lake" and f.area_m2 < SIZE**2 / 8
        )
        shapes = [s for s in water.footprints if lakes and s.feature_id == lakes[0]]
        if not shapes:
            return None
        centre = np.mean([vertex for s in shapes for vertex in s.vertices], axis=0)
        if world.geometry == "sphere":
            x, y, z = centre
            centre = np.rad2deg((np.arctan2(y, x), np.arctan2(z, np.hypot(x, y))))
        region = _region(world, _placed(Displacement(base), centre[:2]))
    _, category, water = generate_region_water(world, region)
    needed = {"small-lake": (2,), "river-mouth": (1, 3), "pole": (0, 1, 2, 3)}.get(kind, (3,))
    present = np.bincount(category.ravel(), minlength=4)
    any_of = kind != "river-mouth"
    if not (present[list(needed)].any() if any_of else present[list(needed)].all()):
        return None
    if kind != "seam" and not present[0]:  # a crop without a bank shows no shape
        return None
    vertices = sum(len(f.geometry) for f in water.features)
    vertices += sum(len(s.vertices) for s in water.footprints)
    return region, {"patches_evaluated": water.patches_evaluated, "geometry_vertices": vertices}


def _find_crops(world: WorldDefinition) -> tuple[dict, list]:
    crops, skipped = {}, []
    for kind, points in _candidates(world).items():
        for point in points[:CANDIDATES]:
            try:
                chosen = _choose(world, kind, point)
            except ValueError as error:  # a refused candidate is reported, never hidden
                skipped.append(
                    {"kind": kind, "position": list(map(float, point)), "error": str(error)}
                )
                continue
            if chosen:
                crops[kind] = chosen
                break
        else:
            return {}, skipped
    return crops, skipped


def _command(project: Path, name: str, *args: object) -> tuple[dict, dict]:
    """Run one CLI command in its own process; return its JSON and measured resources."""
    command = [sys.executable, "-c", _REPORTING_CLI, name, "--project", str(project)]
    start = time.perf_counter()
    done = subprocess.run([*command, *map(str, args)], capture_output=True, text=True)
    elapsed = time.perf_counter() - start
    if done.returncode:
        sys.stderr.write(done.stderr)
        done.check_returncode()
    return json.loads(done.stdout), {
        "elapsed_seconds": round(elapsed, 2),
        "peak_rss_mib": round(int(done.stderr.split()[-1]) / 1024),  # VmHWM is in KiB
    }


def _export(
    project: Path, world: WorldDefinition, region: Region, *options: str
) -> tuple[Path, dict]:
    args = ["--x", region.x_m, "--y", region.y_m, "--width", SIZE, "--height", SIZE]
    if region.anchor_lon is not None:
        args += ["--anchor-lon", repr(region.anchor_lon), "--anchor-lat", repr(region.anchor_lat)]
    result, measured = _command(project, "region-export", *args, *options)
    directory = Path(result["directory"])
    height = read_png(directory / "heightmap.png")[0]
    assert np.array_equal(height, generate_region(world, region)), "water changed the terrain"
    category = read_png(directory / "water.png")[0]
    halves = [
        generate_region_water(
            world,
            Region(x, region.y_m, SIZE // 2, SIZE, region.anchor_lon, region.anchor_lat),
        )[1]
        for x in (region.x_m, region.x_m + SIZE // 2)
    ]
    assert np.array_equal(category, np.hstack(halves)), "partition seam"
    assert_json_matches_png(world, region, directory)
    measured["artifact_bytes"] = sum(p.stat().st_size for p in directory.iterdir())
    return directory, measured


def _shares(world: WorldDefinition, directory: Path) -> dict[str, float]:
    """Percent of the land under each biome of biome.png, by area for a sphere's overview."""
    ids = read_png(directory / "biome.png")[0]
    weight = np.ones(ids.shape)
    if world.geometry == "sphere" and directory.name.startswith("overview"):
        latitude = 90 - (np.arange(ids.shape[0]) + 0.5) * 180 / ids.shape[0]
        weight *= np.cos(np.radians(latitude))[:, None]
    land = weight[ids != 0].sum()
    return {
        name: round(float(100 * weight[ids == code].sum() / land), 2) if land else 0.0
        for code, name in BIOMES.items()
        if code
    }


def _major_towns(project: Path, world: WorldDefinition) -> tuple[Path, dict]:
    """The settlement overview, and a region export that must hold its first town unchanged."""
    result, measured = _command(project, "world-overview", "--settlements")
    listed = json.loads((Path(result["directory"]) / "settlements.json").read_text())["settlements"]
    names = ("lon", "lat") if world.geometry == "sphere" else ("x_m", "y_m")
    region = _region(world, tuple(listed[0]["world"][name] for name in names))
    args = ["--x", region.x_m, "--y", region.y_m, "--width", SIZE, "--height", SIZE]
    if region.anchor_lon is not None:
        args += ["--anchor-lon", repr(region.anchor_lon), "--anchor-lat", repr(region.anchor_lat)]
    result, _ = _command(project, "region-export", *args, "--settlements")
    directory = Path(result["directory"])
    shown = json.loads((directory / "settlements.json").read_text())["settlements"]
    own = ("x", "y", "ground_m")  # these belong to the export, not to the town
    town = {key: value for key, value in listed[0].items() if key not in own}
    assert town in [{k: v for k, v in record.items() if k not in own} for record in shown]
    return directory, measured | {"towns": len(listed)}


def main(out: Path) -> None:
    """Write three new reference projects with overviews, detailed crops, guide and timings."""
    out.mkdir(parents=True)
    measurements, sections = [], []
    for name, dimensions in WORLDS.items():
        for seed in SEEDS:
            world = WorldDefinition(
                seed=seed,
                geography="world",
                hydrology=HydrologyDefinition(model="hierarchical-v1"),
                **dimensions,
            )
            crops, skipped = _find_crops(world)
            if crops:
                break
        else:
            raise AssertionError(f"{name}: no seed in {SEEDS} has every required feature")
        project = out / name
        create_project(project, world)
        rows = [f"## {name} (seed {seed})", "", f"[Project guide]({name}/README.md)", ""]
        rows += ["| View | Preview | Guide |", "| --- | --- | --- |"]
        for mode, directory, image in (
            ("none", "overview", "heightmap.png"),
            ("major", "overview-major", "water-preview.png"),
        ):
            _, measured = _command(project, "world-overview", "--water", mode)
            measurements.append({"project": name, "view": directory} | measured)
            rows.append(
                f"| {directory} | [{image}]({name}/{directory}/{image}) | "
                f"[README]({name}/{directory}/README.md) |"
            )
        _, measured = _command(project, "world-overview", "--biomes")
        directory = project / "overview-biomes-spring"
        measurements.append({"project": name, "view": directory.name} | measured)
        shares = [(directory.name, _shares(world, directory))]
        path = f"{name}/{directory.name}"
        rows.append(
            f"| {directory.name} | [biome-preview.png]({path}/biome-preview.png) | "
            f"[README]({path}/README.md) |"
        )
        # Flat worlds have no latitude, so only the sphere has seasons.
        seasons = ("summer", "autumn", "winter") if world.geometry == "sphere" else ()
        for season in seasons:
            _, measured = _command(project, "world-overview", "--biomes", "--season", season)
            made = project / f"overview-biomes-{season}"
            measurements.append({"project": name, "view": made.name} | measured)
            shares.append((made.name, _shares(world, made)))
            path = f"{name}/{made.name}"
            rows.append(
                f"| {made.name} | [biome-preview.png]({path}/biome-preview.png) | "
                f"[README]({path}/README.md) |"
            )
            same = ["heightmap.png", "moisture.png"]
            if season == "autumn":
                same += ["biome.png", "biome-preview.png"]
            for raster in same:
                assert (made / raster).read_bytes() == (directory / raster).read_bytes()
        towns, measured = _major_towns(project, world)
        measurements.append({"project": name, "view": "overview-settlements"} | measured)
        print(f"{name} overview-settlements: {measured}", flush=True)
        path = f"{name}/overview-settlements"
        rows.append(
            f"| overview-settlements | [settlements-preview.png]({path}/settlements-preview.png) | "
            f"[README]({path}/README.md) |"
        )
        path = towns.relative_to(out).as_posix()
        rows.append(
            f"| one of its {measured['towns']} towns | "
            f"[settlements-preview.png]({path}/settlements-preview.png) | "
            f"[README]({path}/README.md) |"
        )
        plain = read_png(project / "overview/heightmap.png")[0]
        for other in ("overview-major", "overview-biomes-spring", "overview-settlements"):
            assert np.array_equal(plain, read_png(project / other / "heightmap.png")[0])
        for kind, (region, work) in crops.items():
            directory, measured = _export(project, world, region)
            measurements.append({"project": name, "view": kind} | measured | work)
            path = directory.relative_to(out).as_posix()
            rows.append(
                f"| {kind} | [water-preview.png]({path}/water-preview.png) | "
                f"[README]({path}/README.md) |"
            )
            print(f"{name} {kind}: {measured}", flush=True)
            # The same crop with --biomes is a separate export with the same terrain and water.
            plain_crop = directory
            directory, measured = _export(project, world, region, "--biomes")
            for raster in ("heightmap.png", "water.png"):
                assert (directory / raster).read_bytes() == (plain_crop / raster).read_bytes()
            measurements.append({"project": name, "view": f"{kind}-biomes"} | measured)
            shares.append((kind, _shares(world, directory)))
            path = directory.relative_to(out).as_posix()
            rows.append(
                f"| {kind} biomes | [biome-preview.png]({path}/biome-preview.png) | "
                f"[README]({path}/README.md) |"
            )
        assert len(load_project(project).coverage) == 5 + 2 * len(crops) + len(seasons)
        rows += ["", "Biomes, percent of the land of each view:", ""]
        names = list(BIOMES.values())[1:]  # without water
        rows += [f"| View | {' | '.join(names)} |", f"|{' --- |' * len(BIOMES)}"]
        rows += [f"| {view} | {' | '.join(map(str, found.values()))} |" for view, found in shares]
        if skipped:
            rows += ["", "Candidates refused by the model while searching:", ""]
            rows += [f"- {s['kind']} at {s['position']}: {s['error']}" for s in skipped]
        sections.append("\n".join(rows))
    (out / "measurements.json").write_bytes(canonical_json(measurements))
    (out / "README.md").write_text(
        f"""# World water reference suite

Bounded and wrapped flat worlds of 4000 x 4000 km and an Earth-sized sphere. Each has a
terrain-only, a major-water, a biome (the sphere one per season) and a settlement overview, a
region around one of its major towns, and {SIZE} x {SIZE} m detailed crops of a major river, a
river mouth, a confluence and a small lake; the wrapped world adds the wrapped join, the sphere
a cube-face seam and the river port closest to a pole. Crop previews shade each crop by its own
relief. Each crop is also exported with --biomes.

{(chr(10) * 2).join(sections)}

## Checks and measurements

The script asserts that all overviews share their height samples, that a region holds the same major
town as the settlement overview, that every crop's terrain is
the same with and without water, that its water equals two independently generated halves and
that its water.json outlines match its water.png within the tolerance water.json states.
[measurements.json](measurements.json) holds wall time, peak RSS of each export process, artifact
bytes, evaluated refinement patches, geometry vertices and the number of major towns. Times and
memory depend on the machine and are not part of the deterministic outputs. The crops show what the
model holds; whether it looks convincing needs visual judgment.
""",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))

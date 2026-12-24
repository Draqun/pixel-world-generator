"""Coordinate-keyed terrain refinement and bounded, world-aligned metre grids."""

import math
from collections.abc import Callable
from dataclasses import asdict, dataclass

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.coordinates import FACES, MAX_SCALE_ERROR, projection_scale_error
from pixel_world.displacement import Displacement
from pixel_world.erosion import SWEEPS, erode
from pixel_world.noise import value_noise
from pixel_world.overview import ROW_BATCH, geography_field, overview_shape, water_metadata
from pixel_world.seeds import step_rng
from pixel_world.water_refinement import WaterWindow, query_water
from pixel_world.world import WorldDefinition, finite
from pixel_world.world_water import WorldBackbone

MAX_REGION_SAMPLES = 1_048_576
MAX_COORDINATE_M = 2**50
DETAIL_SPACING_M = (512, 128, 32, 8)
# Of the detail amplitude: the mean on flat worlds of the gate that used to scale it.
DETAIL_SHARE = 0.5
_BANK_DETAIL_M = 32  # the longest octave that raised lake banks keep
DEFAULT_CONTROLS = {
    "detail_amplitude_m": 8.0,
    "erosion_iterations": 0,
    "erosion_strength": 0.02,
    "erosion_talus": 0.01,
}


@dataclass(frozen=True)
class Region:
    """Integer metre edges on a fixed flat or anchored east/right, south/down grid."""

    x_m: int
    y_m: int
    width: int
    height: int
    anchor_lon: float | None = None
    anchor_lat: float | None = None

    def __post_init__(self) -> None:
        for name in ("x_m", "y_m", "width", "height"):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"{name} must be an integer in metres")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("region dimensions must be positive")
        if max(abs(self.x_m), abs(self.y_m), self.width, self.height) > MAX_COORDINATE_M:
            raise ValueError("region exceeds coordinate precision limit of 2**50 metres")
        if (self.anchor_lon is None) != (self.anchor_lat is None):
            raise ValueError("provide both projection anchor coordinates")
        if self.anchor_lon is not None:
            finite(self.anchor_lon, "anchor_lon")
            finite(self.anchor_lat, "anchor_lat")
            if not -90 <= self.anchor_lat <= 90:
                raise ValueError("anchor latitude must be in [-90, 90]")
            lon = 0.0 if abs(self.anchor_lat) == 90 else (self.anchor_lon + 180) % 360 - 180
            object.__setattr__(self, "anchor_lon", float(lon))
            object.__setattr__(self, "anchor_lat", float(self.anchor_lat))


def regional_controls(world: WorldDefinition) -> dict:
    """Validate the complete supported regional model before allocating or writing."""
    controls = DEFAULT_CONTROLS | dict(world.parameters)
    if set(controls) != set(DEFAULT_CONTROLS):
        raise ValueError("unsupported regional parameter; see documented regional controls")
    iterations = controls["erosion_iterations"]
    if type(iterations) is not int or not 0 <= iterations <= 64:
        raise ValueError("erosion_iterations must be an integer in [0, 64]")
    for name in ("detail_amplitude_m", "erosion_strength", "erosion_talus"):
        finite(controls[name], name)
        if controls[name] < 0:
            raise ValueError(f"{name} must be non-negative")
    if controls["detail_amplitude_m"] > world.height_range_m:
        raise ValueError("detail_amplitude_m must not exceed height_range_m")
    if controls["erosion_strength"] > 1 or controls["erosion_talus"] > 1:
        raise ValueError("erosion_strength and erosion_talus must be in [0, 1]")
    dimensions = (
        (world.radius_m,) if world.geometry == "sphere" else (world.width_m, world.height_m)
    )
    if max(dimensions) > MAX_COORDINATE_M:
        raise ValueError("world exceeds regional coordinate precision limit of 2**50 metres")
    return controls


def _anchor_offsets(world: WorldDefinition, first: NDArray, second: NDArray) -> tuple:
    """Nearest overview column and row, and the signed distance to them in overview samples."""
    rows, cols = overview_shape(world)
    if world.geometry == "flat":
        first = first % world.width_m if world.boundary == "wrap_x" else first
        u, v = first / world.width_m * cols - 0.5, second / world.height_m * rows - 0.5
    else:
        u = ((first + 180) % 360) / 360 * cols - 0.5
        v = (90 - second) / 180 * rows - 0.5
    column, row = np.rint(u), np.rint(v)
    # Every reference centre is exactly zero, including roundoff.
    du, dv = u - column, v - row
    du, dv = np.where(abs(du) < 1e-10, 0, du), np.where(abs(dv) < 1e-10, 0, dv)
    return column.astype(np.int64), row.astype(np.int64), du, dv


def _anchor_gate(world: WorldDefinition, first: NDArray, second: NDArray) -> NDArray:
    _, _, du, dv = _anchor_offsets(world, first, second)
    gate = (np.sin(np.pi * du) ** 2 + np.sin(np.pi * dv) ** 2) / 2
    if world.geometry == "sphere":
        gate *= np.where(abs(second) == 90, 0, np.cos(np.deg2rad(second)) ** 2)
    return gate


def anchor_span_m(world: WorldDefinition) -> float:
    """Metres between overview anchors, on a sphere along a meridian."""
    rows, cols = overview_shape(world)
    if world.geometry == "sphere":
        return math.pi * world.radius_m / rows
    return max(world.width_m / cols, world.height_m / rows)


def _detail_spacings(world: WorldDefinition, longest: float = math.inf) -> tuple[int, ...]:
    """The detail octaves a world has, up to a spacing of `longest`, coarsest first."""
    # Anchors this close fix a longer octave everywhere, so nothing would be left of it.
    span = anchor_span_m(world)
    return tuple(s for s in DETAIL_SPACING_M if s < 2 * span and s <= longest)


def _detail(
    world: WorldDefinition, first: NDArray, second: NDArray, longest: float = math.inf
) -> list[NDArray[np.float64]]:
    """The world's octaves of detail, before scaling."""
    salts = step_rng(world.seed, "world.detail").integers(0, 2**64, size=4, dtype=np.uint64)
    if world.geometry == "flat":
        first = first % world.width_m if world.boundary == "wrap_x" else first
    else:
        lon, lat = np.deg2rad((first + 180) % 360 - 180), np.deg2rad(second)
        cosine = np.where(abs(second) == 90, 0, np.cos(lat))
        direction = (cosine * np.cos(lon), cosine * np.sin(lon), np.sin(lat))
    octaves, kept = [], _detail_spacings(world, longest)
    for level, (spacing, salt) in enumerate(zip(DETAIL_SPACING_M, salts, strict=True)):
        if spacing not in kept:
            continue
        period = None
        if world.geometry == "flat":
            period = max(1, math.ceil(world.width_m / spacing))
            coordinates = (first / world.width_m * period, second / spacing)
        else:
            coordinates = tuple(d * (world.radius_m / spacing) for d in direction)
        octaves.append(0.5**level * value_noise(coordinates, salt, period))
    return octaves


def _cubic(t: NDArray) -> NDArray:
    """Catmull-Rom weight at distance t: 1 at 0 and 0 at every other whole number."""
    t = np.minimum(abs(t), 2)
    return np.where(t < 1, (1.5 * t - 2.5) * t * t + 1, ((2.5 - 0.5 * t) * t - 4) * t + 2)


def _anchor_factors(world: WorldDefinition, spacing: float) -> tuple[NDArray, NDArray]:
    """Per overview row, how many times less far than the next anchor an octave is corrected.

    Along columns and along rows. An anchor acts about as far as the octave is long, so detail
    keeps its strength where anchors are far apart. Whole factors keep it at zero at every other
    anchor.
    """
    rows, cols = overview_shape(world)
    if world.geometry == "flat":
        across, down = np.full(rows, world.width_m / cols), np.full(rows, world.height_m / rows)
        return np.maximum(np.rint(across / spacing), 1), np.maximum(np.rint(down / spacing), 1)
    pole = np.minimum(np.arange(rows), np.arange(rows)[::-1]) + 0.5  # rows to the nearest pole
    down = math.pi * world.radius_m / rows
    across = 2 * math.pi * world.radius_m / cols * np.sin(np.pi * pole / rows)
    # The influence ends before the pole, where every longitude meets.
    down = np.maximum(np.rint(down / spacing), np.ceil(2 / pole))
    return np.maximum(np.rint(across / spacing), 1), down


def _free_detail(
    world: WorldDefinition,
    first: NDArray,
    second: NDArray,
    detail_at: tuple,
    longest: float = math.inf,
) -> NDArray[np.float64]:
    """Detail, before scaling, minus a cubic interpolation of its values at the overview anchors.

    It is zero at the anchors and depends on the real position `first`, `second` only. A gate
    that multiplies the detail would print the anchor lattice wherever the detail is far from zero.
    """
    rows, cols = overview_shape(world)
    detail = sum(_detail(world, *detail_at, longest), np.zeros(first.shape)).ravel()
    column, row, du, dv = (np.ravel(v) for v in _anchor_offsets(world, first, second))
    factors = [_anchor_factors(world, spacing) for spacing in _detail_spacings(world, longest)]
    nearest = np.clip(row, 0, rows - 1)
    held = [
        np.flatnonzero((abs(du) * across[nearest] <= 2) & (abs(dv) * down[nearest] <= 2))
        for across, down in factors
    ]
    if not held or not held[0].size:  # the coarsest octave is corrected furthest from anchors
        return detail.reshape(first.shape)
    exact = (du == 0) & (dv == 0)
    # The 4 x 4 anchors around a position are shared by its whole cell between anchors.
    column, row = column - (du < 0), row - (dv < 0)
    du, dv = du + (du < 0), dv + (dv < 0)
    cell = np.zeros(du.size, dtype=np.int64)
    keys = (row * (cols + 1) + column)[held[0]]
    cells, cell[held[0]] = np.unique(keys + cols + 2, return_inverse=True)
    near = np.arange(-1, 3)
    down = (cells // (cols + 1) - 1)[:, None, None] + near[:, None]
    across = (cells % (cols + 1) - 1)[:, None, None] + near
    if world.geometry == "sphere" or world.boundary == "wrap_x":
        across = across % cols
    down, across = np.broadcast_arrays(down, across)
    inside = (down >= 0) & (down < rows) & (across >= 0) & (across < cols)
    anchors, index = np.unique(down[inside] * cols + across[inside], return_inverse=True)
    x, y = (anchors % cols + 0.5) / cols, (anchors // cols + 0.5) / rows
    if world.geometry == "sphere":
        x, y = -180 + 360 * x, 90 - 180 * y
    else:
        x, y = x * world.width_m, y * world.height_m
    if world.hydrology.model != "none":
        moved = water_model(world)[0].displacement
        x, y = moved.positions(moved.carrier_and_detail(x, y)[1])
    octaves = _detail(world, x, y, longest)
    for octave, (across, down), at in zip(octaves, factors, held, strict=True):
        values = np.zeros(inside.shape)
        values[inside] = octave[index]
        own, x, y, factor = cell[at], du[at], dv[at], None
        total = np.zeros(at.size)
        for j, below in enumerate(near):
            anchor_row = np.clip(row[at] + below, 0, rows - 1)
            weight = _cubic((y - below) * down[anchor_row])
            if not weight.any():
                continue
            if factor is None or not np.array_equal(factor, across[anchor_row]):
                factor = across[anchor_row]
                sides = [_cubic((x - right) * factor) for right in near]
            for i, side in enumerate(sides):
                if side.any():
                    total += weight * side * values[:, j, i].take(own)
        detail[at] -= total
    detail[exact] = 0
    return detail.reshape(first.shape)


def _terrain_field(
    world: WorldDefinition,
    first: NDArray,
    second: NDArray,
    at: tuple | None = None,
    detail_at: tuple | None = None,
) -> NDArray:
    """Relief at `at` and detail at `detail_at` (displaced positions), anchored at first, second."""
    controls = regional_controls(world)
    first, second = np.broadcast_arrays(
        np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    )
    relief_at = first, second
    if at is not None:
        relief_at = tuple(np.asarray(value).reshape(first.shape) for value in at)
    coarse = geography_field(world, *relief_at, step_rng(world.seed, "world.geography"))
    if detail_at is not None:
        relief_at = tuple(np.asarray(value).reshape(first.shape) for value in detail_at)
    scale = controls["detail_amplitude_m"] / world.height_range_m / 1.875
    detail = _free_detail(world, first, second, relief_at) * (DETAIL_SHARE * scale)
    return np.clip(coarse + detail, 0, 1)


def terrain_samples(
    world: WorldDefinition,
    first: NDArray,
    second: NDArray,
    at: tuple | None = None,
    detail_at: tuple | None = None,
) -> NDArray[np.uint16]:
    """Raw uint16 terrain at metres (flat) or longitude/latitude degrees (sphere).

    Never eroded or water-conditioned, even for hydrology-enabled worlds: refinement routes
    water over this field, so conditioning it would define the water in terms of itself. For
    those worlds `at` and `detail_at` give the carrier and detail positions of the real ones.
    """
    field = _terrain_field(world, first, second, at, detail_at)
    return np.rint(field * 65535).astype(np.uint16)


def region_context(world: WorldDefinition, region: Region) -> tuple[int, float]:
    """Preflight output/context budgets and return halo cells and maximum projection scale error."""
    controls = regional_controls(world)
    # Twelve-hop accumulation + target selection + two-hop thermal transfer, then fixed ring.
    iterations = controls["erosion_iterations"]
    halo = (SWEEPS + 3) * iterations + 1 if iterations else 0
    if (region.width + 2 * halo) * (region.height + 2 * halo) > MAX_REGION_SAMPLES:
        raise ValueError(
            "region/context exceeds 1048576-sample budget; reduce size or erosion iterations"
        )
    if world.geometry == "flat":
        if region.anchor_lon is not None:
            raise ValueError("flat regions must not specify a spherical anchor")
        if (
            region.y_m < 0
            or region.y_m + region.height > world.height_m
            or (
                world.boundary == "bounded"
                and (region.x_m < 0 or region.x_m + region.width > world.width_m)
            )
        ):
            raise ValueError("region lies outside the bounded world")
        if region.width > world.width_m:
            raise ValueError("region width must not exceed the world circumference")
        return halo, 0.0
    if region.anchor_lon is None:
        raise ValueError("spherical region requires a fixed projection anchor")
    distance = math.hypot(
        max(abs(region.x_m - halo), abs(region.x_m + region.width + halo)),
        max(abs(region.y_m - halo), abs(region.y_m + region.height + halo)),
    )
    error = projection_scale_error(distance, world.radius_m)
    if error > MAX_SCALE_ERROR:
        raise ValueError(
            "local projection distortion including erosion context exceeds 1%; reduce area"
        )
    return halo, error


def _positions(world: WorldDefinition, region: Region, x: NDArray, y: NDArray) -> tuple:
    x, y = np.broadcast_arrays(x, y)
    if world.geometry == "flat":
        x = (
            x % world.width_m
            if world.boundary == "wrap_x"
            else np.clip(x, 0, np.nextafter(world.width_m, 0))
        )
        return x, np.clip(y, 0, np.nextafter(world.height_m, 0))
    lon, lat = math.radians(region.anchor_lon), math.radians(region.anchor_lat)
    # Match the canonical pole basis used by local_to_lonlat.
    cosine = 0.0 if abs(region.anchor_lat) == 90 else math.cos(lat)
    origin = (cosine * math.cos(lon), cosine * math.sin(lon), math.sin(lat))
    east = (-math.sin(lon), math.cos(lon), 0)
    north = (-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat))
    distance = np.hypot(x, y)
    angle = distance / world.radius_m
    factor = np.sinc(angle / np.pi) / world.radius_m
    a, b, c = (np.cos(angle) * origin[i] + factor * (x * east[i] - y * north[i]) for i in range(3))
    longitude = (np.rad2deg(np.arctan2(b, a)) + 180) % 360 - 180
    longitude = np.where(np.hypot(a, b) < 1e-15, 0, longitude)
    return longitude, np.rad2deg(np.arctan2(c, np.hypot(a, b)))


def _carrier(
    moved: Displacement, world: WorldDefinition, region: Region, halo: int = 0
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Carrier and detail points of every pixel centre, each rows by columns by coordinate."""
    columns, rows = region.width + 2 * halo, region.height + 2 * halo
    x = region.x_m + np.arange(-halo, region.width + halo, dtype=float) + 0.5
    result = np.empty((2, rows, columns, 3 if world.geometry == "sphere" else 2))
    for start in range(0, rows, ROW_BATCH):
        count = min(ROW_BATCH, rows - start)
        y = region.y_m + np.arange(start - halo, start - halo + count, dtype=float) + 0.5
        first, second = _positions(world, region, x[None, :], y[:, None])
        points = np.stack(moved.carrier_and_detail(first, second))
        result[:, start : start + count] = points.reshape(2, count, columns, -1)
    return result[0], result[1]


def water_windows(
    world: WorldDefinition,
    base: WorldBackbone,
    region: Region,
    carrier: NDArray | None = None,
) -> tuple[WaterWindow, ...]:
    """Backbone-cell boxes holding where every requested pixel centre is displaced to.

    query_water adds the context. `carrier` reuses the region's already displaced points.
    """
    if carrier is None:
        carrier = _carrier(base.displacement, world, region)[0]
    west = region.x_m % world.width_m if world.boundary == "wrap_x" else region.x_m
    beside = west + np.arange(region.width, dtype=float) + 0.5
    return carrier_windows(world, base, carrier, beside)


def carrier_windows(
    world: WorldDefinition, base: WorldBackbone, carrier: NDArray, beside: NDArray | float
) -> tuple[WaterWindow, ...]:
    """Backbone-cell boxes holding all of the carrier points (..., 2 or 3).

    `beside` is a real x near each of them, which tells their side of a wrap join.
    """
    columns, rows = base.mesh.layout.columns, base.mesh.layout.rows
    margin = 1e-6  # positive extent for a single row or column of pixels
    if world.geometry == "flat":
        x, y = carrier[..., 0], carrier[..., 1]
        if world.boundary == "wrap_x":
            # Unwrap each carrier beside its real x, so a window never splits at the join.
            x = x + np.rint((beside - x) / world.width_m) * world.width_m
        x0 = float(x.min()) / world.width_m * columns - margin
        x1 = float(x.max()) / world.width_m * columns + margin
        y0 = max(float(y.min()) / world.height_m * rows - margin, 0.0)
        y1 = min(float(y.max()) / world.height_m * rows + margin, float(rows))
        if world.boundary == "wrap_x":
            width = min(x1 - x0, columns)
            x0 %= columns
            return (WaterWindow("flat", x0, y0, x0 + width, y1),)
        return (WaterWindow("flat", max(x0, 0.0), y0, min(x1, float(columns)), y1),)
    # The projection bends a rectangle, so bound the actual pixel positions on each cube face.
    faces = sorted(FACES)
    frames = np.asarray([FACES[face] for face in faces], dtype=float)  # normal, right, down
    low, high = np.full((6, 2), np.inf), np.full((6, 2), -np.inf)
    for start in range(0, len(carrier), ROW_BATCH):
        direction = carrier[start : start + ROW_BATCH].reshape(-1, 3)
        owner = (direction @ frames[:, 0].T).argmax(axis=1)
        for i in np.unique(owner):
            normal, right, down = frames[i]
            mine = direction[owner == i]
            local = np.stack((mine @ right, mine @ down), axis=1) / (mine @ normal)[:, None]
            cell = (1 + local) * (columns, rows) / 2
            low[i] = np.minimum(low[i], cell.min(axis=0))
            high[i] = np.maximum(high[i], cell.max(axis=0))
    low = np.maximum(low - margin, 0)
    high = np.minimum(high + margin, (columns, rows))
    return tuple(
        WaterWindow(face, float(a), float(b), float(c), float(d))
        for face, (a, b), (c, d) in zip(faces, low, high, strict=True)
        if a < c
    )


def _condition_water(
    world: WorldDefinition,
    region: Region,
    height: NDArray,
    carrier: NDArray,
    detail: NDArray,
    observe: Callable | None = None,
    margin: int = 0,
) -> None:
    """Fit cropped height fractions in place to the water of the finest saved scale.

    `height`, `carrier` and `detail` may carry `margin` samples around the region; those are
    conditioned too, but the water query and the observed categories are those of the region alone.
    """
    base, cells = water_model(world)
    inner = np.s_[margin : margin + region.height, margin : margin + region.width]
    water = query_water(base, water_windows(world, base, region, carrier[inner]), cells)
    conditioner = WaterConditioner(base, water, cells)
    scale = regional_controls(world)["detail_amplitude_m"] / world.height_range_m * DETAIL_SHARE
    rows = height.shape[0]
    x = region.x_m + np.arange(-margin, region.width + margin, dtype=float) + 0.5
    for start in range(0, rows, ROW_BATCH):
        y = (
            region.y_m
            + np.arange(start - margin, min(start + ROW_BATCH, rows) - margin, dtype=float)
            + 0.5
        )
        first, second = _positions(world, region, x[None, :], y[:, None])
        target = height[start : start + len(y)]
        points = carrier[start : start + len(y)].reshape(-1, carrier.shape[-1])
        category = None if observe is None else np.empty(target.shape, dtype=np.uint8)
        first, second = (np.broadcast_to(v, target.shape).ravel() for v in (first, second))
        detail_at = detail[start : start + len(y)].reshape(points.shape)

        def texture(at: NDArray, first=first, second=second, detail_at=detail_at) -> NDArray:
            moved = base.displacement.positions(detail_at[at])
            fine = _free_detail(world, first[at], second[at], moved, _BANK_DETAIL_M)
            # Lifted by a third of its reach, so that lake banks keep most of their hollows.
            return (fine / 1.875 + 1 / 15) * scale

        target[:] = conditioner.apply(
            first, second, np.clip(target, 0, 1).ravel(), points, category, texture
        ).reshape(target.shape)
        if observe is not None:
            top, bottom = max(margin - start, 0), min(len(y), margin + region.height - start)
            if top < bottom:
                own = category[top:bottom, margin : margin + region.width]
                observe(water, start + top - margin, own)


def generate_region(
    world: WorldDefinition,
    region: Region,
    *,
    observe: Callable | None = None,
    margin: int = 0,
    kept: dict | None = None,
) -> NDArray[np.uint16]:
    """Generate only the requested grid and proven context; never depend on project coverage.

    For enabled worlds, `observe` receives the water, first row and categories of each row batch.
    `margin` adds that many samples on every side of the result, for differences across its edges.
    They count against no limit; beyond a world edge they repeat the edge position.
    `kept` receives, for enabled worlds, what biome layers read: the "natural" field before
    erosion and water, with the margin, and the "carrier" points of the region.
    """
    halo, _ = region_context(world, region)
    controls = regional_controls(world)
    pad = halo + margin
    rows, columns = region.height + 2 * pad, region.width + 2 * pad
    height = np.empty((rows, columns), dtype=np.float64)
    x = region.x_m + np.arange(-pad, region.width + pad, dtype=np.float64) + 0.5
    moved = carrier = detail = None
    if world.hydrology.model != "none":
        # Displace once: relief, the water windows and the conditioning all read these points.
        moved = water_model(world)[0].displacement
        carrier, detail = _carrier(moved, world, region, pad)

    def field(row: int, column: int, first: NDArray, second: NDArray) -> NDArray:
        at = detail_at = None
        if moved is not None:
            window = np.s_[row : row + first.shape[0], column : column + first.shape[1]]
            at, detail_at = (
                moved.positions(points[window].reshape(-1, points.shape[-1]))
                for points in (carrier, detail)
            )
        return _terrain_field(world, first, second, at, detail_at)

    for start in range(0, rows, ROW_BATCH):
        y = (
            region.y_m
            + np.arange(start - pad, min(start + ROW_BATCH, rows) - pad, dtype=np.float64)
            + 0.5
        )
        first, second = _positions(world, region, x[None, :], y[:, None])
        first, second = np.broadcast_arrays(first, second)
        height[start : start + len(y)] = field(start, 0, first, second)
    if kept is not None and carrier is not None:
        kept["natural"] = height[halo : rows - halo, halo : columns - halo].copy()
        kept["carrier"] = carrier[pad : rows - pad, pad : columns - pad].copy()
    if halo:
        height = erode(
            height,
            controls["erosion_iterations"],
            controls["erosion_strength"],
            controls["erosion_talus"],
        )
    inside = np.s_[halo : rows - halo, halo : columns - halo]
    height = height[inside].copy()
    if halo:
        # Restore every coarse anchor without fitting constraints to this output's bounds.
        for start in range(0, height.shape[0], ROW_BATCH):
            stop = min(start + ROW_BATCH, height.shape[0])
            y = region.y_m + np.arange(start - margin, stop - margin, dtype=float) + 0.5
            first, second = _positions(world, region, x[None, halo : columns - halo], y[:, None])
            first, second = np.broadcast_arrays(first, second)
            original = field(halo + start, halo, first, second)
            target = height[start : start + len(y)]
            target[:] = original + _anchor_gate(world, first, second) * (target - original)
    if carrier is not None:
        _condition_water(world, region, height, carrier[inside], detail[inside], observe, margin)
    return np.rint(np.clip(height, 0, 1) * 65535).astype(np.uint16)


def region_metadata(world: WorldDefinition, region: Region) -> dict:
    """Describe a fixed projection, world provenance, vertical encoding and omitted layers."""
    halo, error = region_context(world, region)
    rows, cols = overview_shape(world)
    corners = [
        _positions(world, region, np.array(float(x)), np.array(float(y)))
        for x in (region.x_m, region.x_m + region.width)
        for y in (region.y_m, region.y_m + region.height)
    ]
    return {
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "geometry": world.geometry,
        "coordinate_version": world.coordinate_version,
        "geography": world.geography,
        "grid": asdict(region),
        "sample_spacing_m": 1,
        "sampling": "pixel centres at (x_m+column+0.5, y_m+row+0.5); x right, y down",
        "height_min_m": world.height_min_m,
        "height_range_m": world.height_range_m,
        "sea_level_m": world.sea_level_m,
        "encoding": (
            "uint16; height_m = height_min_m + value/65535*height_range_m; R16 little-endian"
        ),
        "world_dimensions": {
            "width_m": world.width_m,
            "height_m": world.height_m,
            "radius_m": world.radius_m,
            "boundary": world.boundary,
        },
        "parameters": regional_controls(world),
        "projection": {
            "name": "flat" if world.geometry == "flat" else "azimuthal-equidistant",
            "anchor_lon": region.anchor_lon,
            "anchor_lat": region.anchor_lat,
            "max_scale_error": error,
            "includes_context": True,
            "world_corners": [[float(a), float(b)] for a, b in corners],
        },
        "overview": {
            "rows": rows,
            "columns": cols,
            "sampling": (
                "flat: ((column+0.5)*width_m/columns, (row+0.5)*height_m/rows); "
                "sphere: (-180+360*(column+0.5)/columns, 90-180*(row+0.5)/rows)"
            ),
            "unresolved_detail": "overview coastlines between anchors are unresolved",
        },
        "terrain": {
            "field": "anchor-interpolated-hierarchical-value-noise-v1",
            "spacing_m": _detail_spacings(world),
            "step": "world.detail",
        },
        "erosion": {
            "model": "12-hop-stream-power-and-thermal-v1",
            "halo_cells": halo,
            "exact_global_drainage": False,
            "anchor_displacement_gated": True,
        },
        "omitted_layers": ["water", "biomes", "settlements", "roads", "borders"],
        "water": water_metadata(world, refined=True),
    }

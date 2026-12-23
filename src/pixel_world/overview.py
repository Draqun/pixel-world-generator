"""World-space coarse geography and a bounded overview sampling lattice."""

import math

import numpy as np
from numpy.typing import NDArray

from pixel_world.noise import value_noise
from pixel_world.seeds import step_rng
from pixel_world.world import RELIEF, WorldDefinition, finite
from pixel_world.world_water import backbone_layout

MAX_OVERVIEW_SAMPLES = 1_048_576
ROW_BATCH = 64
_OPEN_GEOGRAPHIES = ("region", "world")  # no prescribed coast: relief alone shapes the land


def overview_shape(world: WorldDefinition) -> tuple[int, int]:
    """Return rows/columns without allocating a raster; enforce the overview budget."""
    n = world.overview_resolution
    if world.geometry == "sphere":
        rows, columns = n, 2 * n
    elif world.width_m >= world.height_m:
        rows, columns = max(1, round(n * (world.height_m / world.width_m))), n
    else:
        rows, columns = n, max(1, round(n * (world.width_m / world.height_m)))
    if rows * columns > MAX_OVERVIEW_SAMPLES:
        raise ValueError("overview exceeds 1048576 samples; lower overview_resolution")
    return rows, columns


def overview_to_world(world: WorldDefinition, x_px: float, y_px: float) -> tuple[float, float]:
    """Continuous image-edge coordinates to metres (flat) or lon/lat degrees (sphere)."""
    rows, columns = overview_shape(world)
    finite(x_px, "x_px")
    finite(y_px, "y_px")
    valid_y = 0 <= y_px <= rows if world.geometry == "sphere" else 0 <= y_px < rows
    if not 0 <= x_px < columns or not valid_y:
        raise ValueError("selection lies outside the overview")
    if world.geometry == "sphere":
        latitude = 90 - 180 * (y_px / rows)
        longitude = 0.0 if abs(latitude) == 90 else -180 + 360 * (x_px / columns)
        return longitude, latitude
    return world.flat_position(x_px / columns * world.width_m, y_px / rows * world.height_m)


def world_to_overview(world: WorldDefinition, first: float, second: float) -> tuple[float, float]:
    """World position to image-edge coordinates; the south pole lies on the bottom edge."""
    rows, columns = overview_shape(world)
    finite(first, "first coordinate")
    finite(second, "second coordinate")
    if world.geometry == "flat":
        x, y = world.flat_position(first, second)
        return x / world.width_m * columns, y / world.height_m * rows
    if not -90 <= second <= 90:
        raise ValueError("latitude must be in [-90, 90]")
    first = (first + 180) % 360 - 180
    if abs(second) == 90:
        first = 0.0
    return (first + 180) / 360 * columns, (90 - second) / 180 * rows


def overview_scale(world: WorldDefinition, first: float, second: float) -> tuple[float, float]:
    """Metre spans of a pixel at a selected world position, along the projection axes."""
    world_to_overview(world, first, second)
    rows, columns = overview_shape(world)
    if world.geometry == "flat":
        return world.width_m / columns, world.height_m / rows
    cosine = 0.0 if abs(second) == 90 else math.cos(math.radians(second))
    return 2 * math.pi * world.radius_m / columns * cosine, math.pi * world.radius_m / rows


def anchor_distance_m(world: WorldDefinition, first: NDArray, second: NDArray) -> NDArray:
    """Physical distance to the nearest saved overview sample centre, whatever was exported."""
    rows, columns = overview_shape(world)
    first, second = np.broadcast_arrays(
        np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    )
    if world.geometry == "flat":
        u, v = first / world.width_m * columns - 0.5, second / world.height_m * rows - 0.5
        column, row = np.rint(u), np.clip(np.rint(v), 0, rows - 1)
        if world.boundary == "bounded":
            column = np.clip(column, 0, columns - 1)
        return np.hypot((u - column) * world.width_m / columns, (v - row) * world.height_m / rows)
    u, v = (first + 180) % 360 / 360 * columns - 0.5, (90 - second) / 180 * rows - 0.5
    delta = np.deg2rad((u - np.rint(u)) * 360 / columns)
    latitude, result = np.deg2rad(second), np.full(u.shape, np.inf)
    for candidate in (np.floor(v), np.ceil(v)):
        other = np.deg2rad(90 - (np.clip(candidate, 0, rows - 1) + 0.5) * 180 / rows)
        chord = np.sin((latitude - other) / 2) ** 2
        chord += np.cos(latitude) * np.cos(other) * np.sin(delta / 2) ** 2
        result = np.minimum(result, 2 * world.radius_m * np.arcsin(np.sqrt(np.minimum(chord, 1))))
    return result


def geography_field(
    world: WorldDefinition,
    first: NDArray[np.float64],
    second: NDArray[np.float64],
    rng: np.random.Generator,
) -> NDArray[np.float64]:
    """Coarse height fractions at world positions; fresh step RNG yields the same field anywhere.

    `rng` draws the six waves. Hydrology-enabled worlds add value-noise relief from their own
    `world.water.backbone` stream, which replaces the waves for open geographies.
    """
    first, second = np.broadcast_arrays(
        np.asarray(first, dtype=float), np.asarray(second, dtype=float)
    )
    if not np.isfinite(first).all() or not np.isfinite(second).all():
        raise ValueError("sample coordinates must be finite")
    if world.geometry == "flat":
        if world.boundary == "wrap_x":
            first = first % world.width_m
        if (
            (first < 0).any()
            or (first >= world.width_m).any()
            or (second < 0).any()
            or (second >= world.height_m).any()
        ):
            raise ValueError("sample lies outside the world")
        x, y = first / world.width_m, second / world.height_m
        coordinates = (x, y, np.zeros_like(x))
    else:
        if (abs(second) > 90).any():
            raise ValueError("latitude must be in [-90, 90]")
        longitude = np.deg2rad((first + 180) % 360 - 180)
        latitude = np.deg2rad(second)
        cosine = np.where(abs(second) == 90, 0, np.cos(latitude))
        coordinates = (cosine * np.cos(longitude), cosine * np.sin(longitude), np.sin(latitude))
    frequencies = rng.integers(-2, 3, size=(6, 3))
    phases = rng.uniform(-np.pi, np.pi, size=6)
    noise = np.zeros_like(first)
    for i, (frequency, phase) in enumerate(zip(frequencies, phases, strict=True)):
        angle = sum(f * coordinate for f, coordinate in zip(frequency, coordinates, strict=True))
        noise += 0.5**i * np.cos(2 * np.pi * angle + phase)
    noise /= sum(0.5**i for i in range(6))
    signal = 0.1 + noise
    enabled = world.hydrology.model != "none"
    across, along, cap, tongue_half = 2.5, 0.9, 0.6, 0.16  # the peninsula without hydrology
    if enabled:
        (across, along) = RELIEF["peninsula"]["flat_falloff"]
        (cap, tongue_half) = RELIEF["peninsula"]["sphere_extent_rad"]
    if world.geometry == "flat":
        # Periodic displacement keeps an island centred across a wrapped world's join.
        dx = (x - 0.5 + 0.5) % 1 - 0.5 if world.boundary == "wrap_x" else x - 0.5
        shape_x = (1 - np.cos(2 * np.pi * x)) / 2 if world.boundary == "wrap_x" else x
        if world.geography == "island":
            signal = 0.65 - 1.2 * np.hypot(2 * dx, 2 * y - 1) + 0.1 * noise
        elif world.geography == "continent":
            signal = 0.6 - 0.85 * abs(2 * shape_x - 0.3) - 0.25 * abs(2 * y - 1) + 0.1 * noise
        elif world.geography == "peninsula":
            signal = 0.6 - across * abs(2 * y - 1) - along * shape_x + 0.04 * noise
    else:
        x, y, z = coordinates
        if world.geography in ("island", "continent"):
            radius = 0.65 if world.geography == "island" else 1.3
            signal = radius - np.arccos(np.clip(x, -1, 1)) + 0.1 * noise
        elif world.geography == "peninsula":
            mainland = cap - np.arccos(np.clip(-y, -1, 1))
            tongue = np.minimum(np.minimum(tongue_half - abs(z), x), -y - 0.05)
            signal = np.maximum(mainland, tongue) + 0.04 * noise
    datum = (world.sea_level_m - world.height_min_m) / world.height_range_m
    height = datum + 0.35 * signal
    if enabled:
        if world.geography in _OPEN_GEOGRAPHIES:
            octaves = RELIEF["open"]
            height = datum + octaves["base_above_datum"] + _relief(world, coordinates, octaves)
        else:
            octaves = RELIEF["peninsula" if world.geography == "peninsula" else "shaped"]
            relief = _relief(world, coordinates, octaves)
            if world.geography in RELIEF["sea_signal"]:
                fade = np.clip(1 - signal / RELIEF["sea_signal"][world.geography], 0, 1)
                relief = relief * fade**2 * (3 - 2 * fade)
            height = height + relief
    return np.clip(height, 0, 1)


def _relief(world: WorldDefinition, coordinates: tuple, octaves: dict) -> NDArray[np.float64]:
    """Octaves of value noise in height fractions.

    `coordinates` are the unit vector on a sphere, else the fractions of width and height.
    """
    salts = step_rng(world.seed, "world.water.backbone").integers(
        0, 2**64, size=len(octaves["lattice_cells"]), dtype=np.uint64
    )
    total, norm = np.zeros_like(coordinates[0]), 0.0
    for level, (cells, salt) in enumerate(zip(octaves["lattice_cells"], salts, strict=True)):
        period = None
        if world.geometry == "sphere":
            # A cube-face edge spans a quarter circle.
            lattice = tuple(c * (cells / (math.pi / 2)) for c in coordinates)
        else:
            x, y, _ = coordinates
            long = max(world.width_m, world.height_m)
            across = cells * world.width_m / long
            if world.boundary == "wrap_x":
                across = period = max(2, round(across))  # period 1 would be constant along x
            lattice = (x * across, y * (cells * world.height_m / long))
        weight = RELIEF["octave_gain"] ** level
        total += weight * value_noise(lattice, salt, period)
        norm += weight
    return octaves["amplitude"] * RELIEF["value_scale"] / norm * total


def sample_positions(world: WorldDefinition, start: int, stop: int) -> tuple[NDArray, NDArray]:
    """World positions of the pixel centres of overview rows `start` to `stop`."""
    rows, columns = overview_shape(world)
    x = (np.arange(columns) + 0.5) / columns
    y = (np.arange(start, min(stop, rows)) + 0.5) / rows
    if world.geometry == "flat":
        return np.broadcast_arrays(x[None, :] * world.width_m, y[:, None] * world.height_m)
    return np.broadcast_arrays(-180 + 360 * x[None, :], 90 - 180 * y[:, None])


def generate_overview(world: WorldDefinition, *, kept: dict | None = None) -> NDArray[np.uint16]:
    """Sample only the saved coarse lattice; no erosion or regional detail is implied.

    Hydrology-enabled worlds read it at displaced positions and lower it for backbone water
    only; finer water is absent here. `kept` receives, for those worlds, the "carrier" points
    and water "category" of every sample, which the biome overview reads.
    """
    rows, columns = overview_shape(world)
    conditioner = None
    if world.hydrology.model != "none":
        from pixel_world.conditioning import WaterConditioner, water_model  # imports this module

        base, cells = water_model(world)
        conditioner = WaterConditioner(base, cells=cells)
    pixels = np.empty((rows, columns), dtype=np.uint16)
    if kept is not None and conditioner is not None:
        dimensions = 3 if world.geometry == "sphere" else 2
        kept["carrier"] = np.empty((rows, columns, dimensions))
        kept["category"] = np.empty((rows, columns), dtype=np.uint8)
    for start in range(0, rows, ROW_BATCH):
        first, second = sample_positions(world, start, start + ROW_BATCH)
        batch = slice(start, start + len(first))
        at, carrier, category = (first, second), None, None
        if conditioner is not None:
            carrier = conditioner.displacement.carrier(first, second)
            at = (
                value.reshape(first.shape) for value in conditioner.displacement.positions(carrier)
            )
        values = geography_field(world, *at, step_rng(world.seed, "world.geography"))
        if conditioner is not None:
            if kept is not None:
                kept["carrier"][batch] = carrier.reshape(len(first), columns, -1)
                category = kept["category"][batch]
            values = conditioner.apply(first, second, values, carrier, category)
        pixels[batch] = np.rint(values * 65535).astype(np.uint16)
    return pixels


def water_metadata(world: WorldDefinition, *, refined: bool) -> dict:
    """The water block of a terrain-only export; `refined` selects regional conditioning."""
    omitted = {"coverage": None, "resolution_m": None, "exact_global_drainage": False}
    if world.hydrology.model == "none":
        return {"status": "omitted"} | omitted
    layout = backbone_layout(world, world.hydrology)
    if world.geometry == "sphere":
        span = 2 * world.radius_m / layout.columns
    else:
        span = max(world.width_m / layout.columns, world.height_m / layout.rows)
    if refined:
        span /= 4**layout.depth
        conditioning = "backbone and canonical refinement to the finest saved scale"
        unresolved = f"water features and routing below the {span} m cell span"
    else:
        conditioning = "backbone only, evaluated at overview sample centres"
        unresolved = f"refined water and everything below the {span} m backbone cell span"
    return omitted | {
        "status": "omitted from this export",
        "resolution_m": span,
        "model": world.hydrology.model,
        "model_id": world.hydrology.model_id(world),
        "parameters": world.hydrology.to_dict(),
        "drainage": "model-estimated areas in m2, not exact metre-scale catchments",
        "terrain_conditioning": conditioning,
        "shapes": "relief and water are read at displaced positions; widths and bank spans are "
        "measured before displacement and vary with it, rivers stay at least 1.5 m wide",
        "unresolved_detail": unresolved,
    }


def overview_metadata(world: WorldDefinition, pixels: NDArray[np.uint16]) -> dict:
    """Describe the complete lattice and five illustrative reference samples."""
    rows, columns = overview_shape(world)
    if pixels.shape != (rows, columns) or pixels.dtype != np.uint16:
        raise ValueError("overview must be uint16 with the configured shape")
    projection = {"name": "flat" if world.geometry == "flat" else "equirectangular"}
    if world.geometry == "flat":
        projection.update(
            pixel_width_m=world.width_m / columns,
            pixel_height_m=world.height_m / rows,
            units="metres",
            origin=[0, 0],
        )
    else:
        projection.update(
            longitude_step_degrees=360 / columns,
            latitude_step_degrees=180 / rows,
            equatorial_pixel_width_m=2 * math.pi * world.radius_m / columns,
            pixel_height_m=math.pi * world.radius_m / rows,
            units="degrees",
            distortion=("east-west span = equatorial span * cos(latitude); poles collapse"),
        )
    field, step = "six-wave-world-geography-v1", "world.geography"
    if world.hydrology.model != "none":
        if world.geography in _OPEN_GEOGRAPHIES:
            field, step = "value-noise-relief-world-geography-v1", "world.water.backbone"
        else:
            field = "shaped-six-wave-value-noise-relief-world-geography-v1"
            step = "world.geography, world.water.backbone"
    references = []
    for column, row in (
        (0, 0),
        (columns - 1, 0),
        (columns // 2, rows // 2),
        (0, rows - 1),
        (columns - 1, rows - 1),
    ):
        references.append(
            {
                "column": column,
                "row": row,
                "position": overview_to_world(world, column + 0.5, row + 0.5),
                "pixel_span_m": overview_scale(
                    world, *overview_to_world(world, column + 0.5, row + 0.5)
                ),
                "height_uint16": int(pixels[row, column]),
            }
        )
    return {
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "extent": world.extent,
        "geography": world.geography,
        "rows": rows,
        "columns": columns,
        "height_min_m": world.height_min_m,
        "height_range_m": world.height_range_m,
        "sea_level_m": world.sea_level_m,
        "projection": projection,
        "sampling": {
            "rule": "pixel centres at (column+0.5, row+0.5); linear world/projection axes",
            "field": field,
            "step": step,
            "unresolved_detail": (
                "coastlines between samples and fine terrain are unresolved; "
                "samples are not uniform pixel footprints"
            ),
            "future_detail": "regional refinement must preserve every encoded centre sample",
            "erosion": False,
        },
        "omitted_layers": ["water", "biomes", "settlements", "roads", "borders"],
        "water": water_metadata(world, refined=False),
        "reference_samples": references,
    }

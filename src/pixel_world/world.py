"""Immutable world definitions and coordinate conventions, independent of raster coverage."""

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field, fields

from pixel_world import __version__


def finite(value: float, name: str) -> None:
    """Reject nonnumeric, nonfinite and boolean values at the public boundary."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        valid = math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be a finite number")


def canonical_json(value: object) -> bytes:
    """Stable UTF-8 bytes for project files and content identities."""
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


LIMITS = {
    "backbone_cells": 1_048_576,
    "backbone_vertices": 1_048_576,
    "geometry_vertices": 1_048_576,
    "refinement_patches": 65_536,
    "refinement_windows": 64,
    "cache_bytes": 64 * 1024 * 1024,
}


# Versioned constants of the hierarchical-v1 model; changing one is a new generator version.
# Lattice cells are counted across the long flat axis or one cube-face edge.
RELIEF = {
    "octave_gain": 0.6,
    "value_scale": 1.6,
    "open": {"amplitude": 0.25, "lattice_cells": (2, 4, 8, 16, 32), "base_above_datum": 0.02},
    "shaped": {"amplitude": 0.18, "lattice_cells": (4, 8, 16, 32)},
    # The six-wave peninsula is mostly sea and too narrow for a river, so enabled worlds widen
    # it: flat falloff across and along the tongue, spherical mainland cap and tongue half-width.
    "peninsula": {
        "amplitude": 0.12,
        "lattice_cells": (4, 8, 16, 32),
        "flat_falloff": (1.2, 0.75),
        "sphere_extent_rad": (1.0, 0.4),
    },
    # Relief fades to nothing where the landform signal falls to this value, the highest it
    # reaches on a flat edge that stays sea (island: any edge; peninsula: all but the west).
    "sea_signal": {"island": -0.45, "peninsula": -0.11},
}
# Real positions are displaced before the carrier geometry and relief are evaluated, one noise
# octave after another. Coarse wavelengths count backbone cells, fine ones are metres and apply
# below half the smallest coarse one. An amplitude is a fraction of its wavelength, small enough
# that each octave alone is invertible (6 x flat and 9 x sphere fraction stay below 1).
DISPLACEMENT = {
    "coarse_wavelength_cells": (4.0, 2.0, 2.0, 1.0, 1.0, 0.5),
    "fine_wavelengths_m": (1024, 192, 32),
    # Of the coarse wavelengths and of the fine ones.
    "flat_amplitude_fraction": 0.1,
    "sphere_amplitude_fraction": 0.07,
    "flat_fine_fraction": 0.12,
    "sphere_fine_fraction": 0.08,
    "edge_fade_amplitudes": 16,
    # Share of the way a river bend's cell centre moves towards the middle of its two ports. Where
    # a larger side river joins a straight reach it moves as far, but downstream.
    "bend_cut": 0.75,
    # Smoothing of river courses over several cells, on the half-cell lattice. Channels draining
    # at least min_cells mean cells move towards the mean of their two path neighbours in each
    # pass, then by a random bend; reach and jitter count lattice steps. A slope is the largest
    # offset difference per metre between neighbours. With grid lines at an angle t, the warp's
    # Lipschitz constant is at most slope * sqrt(2 / (1 - |cos t|)): 0.88 on the square flat grid
    # and 0.90 on a sphere, where t reaches 60 degrees at cube corners. Below 1 it cannot fold.
    "smoothing": {
        "min_cells": 4.0,
        "passes": 24,
        "reach": 1.6,
        "jitter": 1.0,
        "flat_slope": 0.62,
        "sphere_slope": 0.45,
    },
}
# Depression depths scale with the relief, so small height ranges get a lower lake threshold.
BACKBONE_LAKE_DEPTH_RANGE_FRACTION = 0.02


@dataclass(frozen=True)
class HydrologyDefinition:
    model: str = "none"
    backbone_resolution: int = 64
    finest_cell_span_m: float = 64.0
    max_refinement_depth: int = 16
    min_river_area_m2: float = 1_000_000.0
    min_lake_area_m2: float = 4096.0
    min_lake_depth_m: float = 0.5
    min_backbone_lake_depth_m: float = 8.0
    min_sea_share: float = 0.005
    major_river_cells: float = 8.0
    major_system_cells: float = 24.0
    main_stem_cells: float = 48.0
    major_lake_area_m2: float = 1_000_000.0
    max_channel_width_m: float = 64.0

    def __post_init__(self) -> None:
        if self.model not in ("none", "hierarchical-v1"):
            raise ValueError("unsupported hydrology model; use a compatible generator")
        for name, low, high in (
            ("backbone_resolution", 2, 8192),
            ("max_refinement_depth", 0, 16),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be an integer in [{low}, {high}]")
        for item in fields(self):
            if item.name in ("model", "backbone_resolution", "max_refinement_depth"):
                continue
            value = getattr(self, item.name)
            finite(value, item.name)
            if value <= 0:
                raise ValueError(f"{item.name} must be positive")
            object.__setattr__(self, item.name, float(value))
        if not 1 <= self.max_channel_width_m <= 64:
            raise ValueError("max_channel_width_m must be in [1, 64] metres")
        if self.min_sea_share > 1:
            raise ValueError("min_sea_share must be a fraction of the world in (0, 1]")
        for name in ("major_system_cells", "main_stem_cells"):
            if getattr(self, name) < self.major_river_cells:
                raise ValueError(f"{name} must not be below major_river_cells")
        if self.major_lake_area_m2 < self.min_lake_area_m2:
            raise ValueError("major_lake_area_m2 must not be below min_lake_area_m2")

    def to_dict(self) -> dict:
        """Expand versioned constants as well as validated settings for canonical serialization."""
        return asdict(self) | {
            "refinement_factor": 4,
            "bank_width_factor": 2,
            "max_bank_span_m": 128,
            "anchor_clearance_m": 1,
            "lake_bank_fraction": 0.0625,
            "width_area_scale_m2": 1_000_000,
            "backbone_lake_depth_range_fraction": BACKBONE_LAKE_DEPTH_RANGE_FRACTION,
            "relief": {
                name: (
                    {k: list(v) if isinstance(v, tuple) else v for k, v in value.items()}
                    if isinstance(value, dict)
                    else value
                )
                for name, value in RELIEF.items()
            },
            "displacement": {
                k: list(v) if isinstance(v, tuple) else v for k, v in DISPLACEMENT.items()
            },
            "limits": dict(LIMITS),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "HydrologyDefinition":
        """Reject incomplete, future or tampered model definitions without filling defaults."""
        if not isinstance(data, dict) or set(data) != set(cls().to_dict()):
            raise ValueError("incomplete or unknown hydrology definition fields")
        names = {field.name for field in fields(cls)}
        definition = cls(**{name: data[name] for name in sorted(names)})
        if canonical_json(definition.to_dict()) != canonical_json(data):
            raise ValueError("unsupported hydrology constants; use a compatible generator")
        return definition

    def require_match(self, world: "WorldDefinition") -> None:
        """An enabled world owns its model; separate settings only apply to disabled worlds."""
        if world.hydrology.model != "none" and self != world.hydrology:
            raise ValueError("hydrology settings differ from the ones recorded in the world")

    def model_id(self, world: "WorldDefinition") -> str:
        """Identity excludes coverage, paths and presentation, just like world identity."""
        self.require_match(world)
        return hashlib.sha256(
            canonical_json({"world": world.to_dict(), "hydrology": self.to_dict()})
        ).hexdigest()


@dataclass(frozen=True)
class WorldDefinition:
    seed: int
    geometry: str
    geography: str
    extent: str = "world"
    width_m: float | None = None
    height_m: float | None = None
    radius_m: float | None = None
    boundary: str = "bounded"
    height_min_m: float = 0.0
    height_range_m: float = 400.0
    sea_level_m: float = 80.0
    overview_resolution: int = 512
    parameters: tuple[tuple[str, int | float], ...] = ()
    schema_version: int = 3
    coordinate_version: int = 1
    generator_version: str = __version__
    hydrology: HydrologyDefinition = field(default_factory=HydrologyDefinition)

    def __post_init__(self) -> None:
        for name, version in (("schema_version", 3), ("coordinate_version", 1)):
            if type(getattr(self, name)) is not int or getattr(self, name) != version:
                raise ValueError(f"unsupported {name}; use a compatible generator")
        if self.generator_version != __version__:
            raise ValueError("unsupported generator_version; use the project's recorded generator")
        if not isinstance(self.hydrology, HydrologyDefinition):
            raise ValueError("hydrology must be a HydrologyDefinition")
        if type(self.seed) is not int or self.seed < 0:
            raise ValueError("seed must be a non-negative integer")
        if self.extent not in ("world", "region"):
            raise ValueError("extent must be world or region")
        if self.geometry not in ("flat", "sphere"):
            raise ValueError("geometry must be flat or sphere")
        if self.geography not in ("region", "island", "peninsula", "continent", "world"):
            raise ValueError("unsupported geography")
        if self.boundary not in ("bounded", "wrap_x"):
            raise ValueError("boundary must be bounded or wrap_x")
        if self.geometry == "flat":
            if self.radius_m is not None:
                raise ValueError("flat worlds cannot have a radius")
            dimensions = ("width_m", "height_m")
        else:
            if self.width_m is not None or self.height_m is not None or self.boundary != "bounded":
                raise ValueError("spheres use radius_m, not planar dimensions or boundary flags")
            dimensions = ("radius_m",)
        for name in dimensions:
            value = getattr(self, name)
            finite(value, name)
            if value <= 0:
                raise ValueError(f"{name} must be positive")
            object.__setattr__(self, name, float(value))
        for name in ("height_min_m", "height_range_m", "sea_level_m"):
            value = getattr(self, name)
            finite(value, name)
            object.__setattr__(self, name, float(value))
        finite(self.height_min_m + self.height_range_m, "height maximum")
        if self.height_range_m <= 0:
            raise ValueError("height_range_m must be positive")
        if not self.height_min_m <= self.sea_level_m < self.height_min_m + self.height_range_m:
            raise ValueError("sea_level_m must lie in the encoded height interval")
        if type(self.overview_resolution) is not int or not 1 <= self.overview_resolution <= 8192:
            raise ValueError("overview_resolution must be an integer in [1, 8192]")
        if not isinstance(self.parameters, (tuple, list)):
            raise ValueError("parameters must be name/value pairs")
        params = []
        for item in self.parameters:
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise ValueError("parameters must be name/value pairs")
            name, value = item
            if not isinstance(name, str) or not name:
                raise ValueError("parameter names must be nonempty strings")
            finite(value, name)
            params.append((name, value))
        if len({name for name, _ in params}) != len(params):
            raise ValueError("duplicate parameter name")
        object.__setattr__(self, "parameters", tuple(sorted(params)))

    def to_dict(self) -> dict:
        """Generation-defining state only; paths and coverage are deliberately excluded."""
        return asdict(self) | {"hydrology": self.hydrology.to_dict()}

    @property
    def world_id(self) -> str:
        """Content identity shared by copies of the same reproducible world."""
        return hashlib.sha256(canonical_json(self.to_dict())).hexdigest()

    def flat_position(self, x_m: float, y_m: float) -> tuple[float, float]:
        """Validate a planar sample, canonicalizing only the periodic x axis."""
        if self.geometry != "flat":
            raise ValueError("flat_position requires a flat world")
        finite(x_m, "x_m")
        finite(y_m, "y_m")
        if self.boundary == "wrap_x":
            x_m %= self.width_m
        if not 0 <= x_m < self.width_m or not 0 <= y_m < self.height_m:
            raise ValueError("position lies outside the world")
        return x_m, y_m


@dataclass(frozen=True)
class CoverageRecord:
    """Completed area described by its metadata artifact and content hashes."""

    area_id: str
    artifacts: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        from pathlib import PurePosixPath

        if not isinstance(self.area_id, str) or not self.area_id:
            raise ValueError("area_id must be a nonempty string")
        if not isinstance(self.artifacts, (tuple, list)) or not self.artifacts:
            raise ValueError("coverage must identify its artifacts")
        files = []
        for pair in self.artifacts:
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError("artifact must contain path and SHA-256")
            path, digest = pair
            if (
                not isinstance(path, str)
                or not path
                or "\\" in path
                or PurePosixPath(path).is_absolute()
                or ".." in PurePosixPath(path).parts
                or str(PurePosixPath(path)) != path
                or path == "."
                or path in ("world.json", "coverage.json")
            ):
                raise ValueError("artifact path must be relative and inside the project")
            if (
                not isinstance(digest, str)
                or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)
            ):
                raise ValueError("artifact requires a lowercase SHA-256 digest")
            files.append((path, digest))
        if len({path for path, _ in files}) != len(files):
            raise ValueError("duplicate artifact path")
        object.__setattr__(self, "artifacts", tuple(sorted(files)))


@dataclass(frozen=True)
class WorldProject:
    definition: WorldDefinition
    coverage: tuple[CoverageRecord, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.definition, WorldDefinition):
            raise ValueError("invalid world definition")
        if not isinstance(self.coverage, (tuple, list)) or any(
            not isinstance(record, CoverageRecord) for record in self.coverage
        ):
            raise ValueError("invalid coverage records")
        if len({record.area_id for record in self.coverage}) != len(self.coverage):
            raise ValueError("duplicate area id")
        paths = [path for record in self.coverage for path, _ in record.artifacts]
        if len(set(paths)) != len(paths):
            raise ValueError("artifact is owned by multiple areas")
        object.__setattr__(self, "coverage", tuple(sorted(self.coverage, key=lambda r: r.area_id)))

"""Biome layers of a saved world's region, so far its slope; no I/O.

Moisture and biome categories come with later slices.
"""

import numpy as np
from numpy.typing import NDArray

from pixel_world.regional import Region
from pixel_world.world import WorldDefinition

SLOPE_LAYER = "slope.png"


def check_region_biomes(world: WorldDefinition, biomes: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if biomes and world.hydrology.model == "none":
        raise ValueError(
            "biome layers are unavailable for a world without hydrology; "
            "drop --biomes, or create a project with --hydrology hierarchical"
        )


def slope_degrees(height_m: NDArray[np.float64]) -> NDArray[np.float64]:
    """Slope inside a one-metre grid that carries one ring of neighbours.

    Central differences; NaN marks a neighbour beyond a world edge and makes that one-sided.
    """
    centre = height_m[1:-1, 1:-1]

    def difference(before: NDArray, after: NDArray) -> NDArray:
        low, high = np.isnan(before), np.isnan(after)
        rise = np.where(high, centre, after) - np.where(low, centre, before)
        return rise / np.maximum(2 - low.astype(int) - high, 1)

    east = difference(height_m[1:-1, :-2], height_m[1:-1, 2:])
    south = difference(height_m[:-2, 1:-1], height_m[2:, 1:-1])
    return np.degrees(np.arctan(np.hypot(east, south)))


def encode_slope(degrees: NDArray[np.float64]) -> NDArray[np.uint8]:
    """0 to 90 degrees as 0 to 255."""
    return np.rint(degrees / 90 * 255).astype(np.uint8)


def region_slope(
    world: WorldDefinition, region: Region, ringed: NDArray[np.uint16]
) -> NDArray[np.uint8]:
    """slope.png of a region from its heightmap with one sample around it (`margin=1`)."""
    height = ringed * (world.height_range_m / 65535)
    if world.geometry == "flat":
        # Beyond a world edge there is no sample; a wrap join is not an edge.
        if region.y_m < 1:
            height[0] = np.nan
        if region.y_m + region.height + 1 > world.height_m:
            height[-1] = np.nan
        if world.boundary == "bounded":
            if region.x_m < 1:
                height[:, 0] = np.nan
            if region.x_m + region.width + 1 > world.width_m:
                height[:, -1] = np.nan
    return encode_slope(slope_degrees(height))


def region_biome_metadata(metadata: dict) -> dict:
    """Add the biome layers to the metadata of a region export."""
    return metadata | {
        "slope": {
            "layer": SLOPE_LAYER,
            "encoding": "uint8; degrees = value / 255 * 90",
            "method": (
                "central differences of the heightmap samples one metre apart, with one sample "
                "beyond the region; one-sided only at real world edges"
            ),
        }
    }

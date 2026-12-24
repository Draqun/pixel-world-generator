"""Orthographic views of an equirectangular picture of a whole sphere."""

import numpy as np
from numpy.typing import NDArray

BACKGROUND = (12, 14, 20)
RIM_DARKENING = 0.35  # of the colour at the rim; a flat disc without it
SUBSAMPLES = 2  # per output pixel and axis


def globe_diameter(columns: int) -> int:
    """Pixels across one view: two for each source pixel at its centre."""
    return round(2 * columns / np.pi)


def view_centres(lon: float, lat: float) -> tuple[tuple[float, float], ...]:
    """(lon, lat) of the requested point, the opposite point, the north and the south pole."""
    lon = (lon + 180) % 360 - 180
    # 0.0 - lat and lat + 0.0 keep -0.0 out of the metadata
    return ((lon, lat + 0.0), (lon % 360 - 180, 0.0 - lat), (lon, 90.0), (lon, -90.0))


def sample_equirectangular(
    image: NDArray[np.uint8], lon: NDArray[np.float64], lat: NDArray[np.float64]
) -> NDArray[np.float32]:
    """Bilinear colours at lon, lat in radians of a (n, 2n, 3) picture, 90 N and 180 W top left."""
    rows, columns = image.shape[:2]
    # Past a pole the picture continues half a turn away.
    padded = np.concatenate(
        (np.roll(image[:1], columns // 2, 1), image, np.roll(image[-1:], columns // 2, 1))
    ).astype(np.float32)
    column = (lon / (2 * np.pi) + 0.5) * columns - 0.5
    row = (0.5 - lat / np.pi) * rows + 0.5  # in `padded`, one row below `image`
    left = np.floor(column).astype(np.intp)
    top = np.clip(np.floor(row).astype(np.intp), 0, rows)
    across = (column - left).astype(np.float32)[..., None]
    down = (row - top).astype(np.float32)[..., None]
    left, right = left % columns, (left + 1) % columns
    upper = padded[top, left] * (1 - across) + padded[top, right] * across
    lower = padded[top + 1, left] * (1 - across) + padded[top + 1, right] * across
    return upper * (1 - down) + lower * down


def orthographic(
    image: NDArray[np.uint8], lon: float, lat: float, diameter: int
) -> NDArray[np.uint8]:
    """The half of the sphere seen from far above (lon, lat) in degrees, on a dark square."""
    size = diameter * SUBSAMPLES
    offsets = (np.arange(size) + 0.5) * 2 / size - 1
    x, y = np.meshgrid(offsets, -offsets)
    inside = x * x + y * y <= 1
    z = np.sqrt(np.clip(1 - x * x - y * y, 0, None))  # cosine of the angle from the centre
    cos, sin = np.cos(np.radians(lat)), np.sin(np.radians(lat))
    colour = sample_equirectangular(
        image,
        np.radians(lon) + np.arctan2(x, z * cos - y * sin),
        np.arcsin(np.clip(y * cos + z * sin, -1, 1)),
    )
    colour *= (1 - RIM_DARKENING * (1 - z)).astype(np.float32)[..., None]
    colour[~inside] = BACKGROUND
    blocks = colour.reshape(diameter, SUBSAMPLES, diameter, SUBSAMPLES, 3)
    return np.rint(blocks.mean((1, 3))).astype(np.uint8)


def draw_globe(image: NDArray[np.uint8], lon: float, lat: float) -> NDArray[np.uint8]:
    """Four views, two by two, in the order of `view_centres`."""
    diameter = globe_diameter(image.shape[1])
    views = [orthographic(image, *centre, diameter) for centre in view_centres(lon, lat)]
    return np.concatenate((np.concatenate(views[:2], axis=1), np.concatenate(views[2:], axis=1)))

"""Fractal gradient (Perlin-style) and coordinate-keyed value noise, vectorised."""

import numpy as np
from numpy.typing import NDArray

from pixel_world.seeds import step_rng

BASE_CELLS = 4  # lattice cells across the map in the first octave, independent of size


def _fade(t: NDArray[np.float64]) -> NDArray[np.float64]:
    return t * t * t * (t * (t * 6 - 15) + 10)


def _gradient_noise(rng: np.random.Generator, size: int, cells: int) -> NDArray[np.float64]:
    angles = rng.random((cells + 1, cells + 1)) * (2 * np.pi)
    gx, gy = np.cos(angles), np.sin(angles)
    u = (np.arange(size) + 0.5) / size * cells
    i = np.minimum(np.floor(u).astype(np.intp), cells - 1)
    f = u - i
    ix, iy = i[None, :], i[:, None]
    fx, fy = f[None, :], f[:, None]

    def corner(dy: int, dx: int) -> NDArray[np.float64]:
        return gx[iy + dy, ix + dx] * (fx - dx) + gy[iy + dy, ix + dx] * (fy - dy)

    sx, sy = _fade(fx), _fade(fy)
    top = corner(0, 0) * (1 - sx) + corner(0, 1) * sx
    bottom = corner(1, 0) * (1 - sx) + corner(1, 1) * sx
    return top * (1 - sy) + bottom * sy


def fbm(seed: int, size: int, octaves: int, step: str = "noise") -> NDArray[np.float64]:
    """Fractal noise in about [-1, 1], shape (size, size).

    Each octave has its own random stream, so more octaves only add detail.
    """
    total = np.zeros((size, size))
    amplitude, norm = 1.0, 0.0
    for octave in range(octaves):
        rng = step_rng(seed, f"{step}.octave{octave}")
        total += amplitude * _gradient_noise(rng, size, BASE_CELLS * 2**octave)
        norm += amplitude
        amplitude *= 0.5
    return total / norm


def _hash_noise(indices: tuple, salt: np.uint64) -> NDArray[np.float64]:
    key = np.full(np.broadcast_shapes(*(i.shape for i in indices)), salt, dtype=np.uint64)
    with np.errstate(over="ignore"):
        for index, prime in zip(
            indices, (0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9), strict=False
        ):
            key ^= index.astype(np.uint64) * np.uint64(prime)
        key ^= key >> np.uint64(30)
        key *= np.uint64(0xBF58476D1CE4E5B9)
        key ^= key >> np.uint64(27)
        key *= np.uint64(0x94D049BB133111EB)
        key ^= key >> np.uint64(31)
    return (key >> np.uint64(11)).astype(np.float64) / 2**52 - 1


def value_noise(coordinates: tuple, salt: np.uint64, period: int | None) -> NDArray:
    """Smooth noise in [-1, 1] at lattice coordinates; `period` wraps the first axis."""
    lower = tuple(np.floor(c).astype(np.int64) for c in coordinates)
    blends = tuple(
        (c - i) ** 2 * (3 - 2 * (c - i)) for c, i in zip(coordinates, lower, strict=True)
    )
    noise = np.zeros_like(coordinates[0])
    for corner in range(2 ** len(coordinates)):
        indices, weight = [], np.ones_like(noise)
        for axis, (index, blend) in enumerate(zip(lower, blends, strict=True)):
            upper = (corner >> axis) & 1
            value = index + upper
            indices.append(value % period if axis == 0 and period is not None else value)
            weight *= blend if upper else 1 - blend
        noise += weight * _hash_noise(tuple(indices), salt)
    return noise

"""Fractal and coordinate-keyed gradient noise and coordinate-keyed value noise, vectorised."""

import numpy as np
from numpy.typing import NDArray

from pixel_world.seeds import step_rng

BASE_CELLS = 4  # lattice cells across the map in the first octave, independent of size
_PRIMES = (0x9E3779B185EBCA87, 0xC2B2AE3D27D4EB4F, 0x165667B19E3779F9)  # one per axis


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


def _mix(key: NDArray[np.uint64]) -> NDArray[np.uint64]:
    with np.errstate(over="ignore"):
        key = key ^ (key >> np.uint64(30))
        key *= np.uint64(0xBF58476D1CE4E5B9)
        key ^= key >> np.uint64(27)
        key *= np.uint64(0x94D049BB133111EB)
        key ^= key >> np.uint64(31)
    return key


def value_noise(coordinates: tuple, salt: np.uint64, period: int | None) -> NDArray:
    """Smooth noise in [-1, 1] at lattice coordinates; `period` wraps the first axis."""
    keys, weights = [salt], [1.0]
    with np.errstate(over="ignore"):
        # Each side of an axis is prepared once and shared by all corners that use it.
        for axis, (c, prime) in enumerate(zip(coordinates, _PRIMES, strict=False)):
            low = np.floor(c).astype(np.int64)
            t = c - low
            blend = t**2 * (3 - 2 * t)
            high = low + 1
            if axis == 0 and period is not None:
                low, high = low % period, high % period
            sides = (
                (low.astype(np.uint64) * np.uint64(prime), 1 - blend),
                (high.astype(np.uint64) * np.uint64(prime), blend),
            )
            keys, weights = (
                [key ^ part for part, _ in sides for key in keys],
                [weight * share for _, share in sides for weight in weights],
            )
    noise = np.zeros_like(coordinates[0])
    for key, weight in zip(keys, weights, strict=True):
        noise += weight * ((_mix(key) >> np.uint64(11)).astype(np.float64) / 2**52 - 1)
    return noise


def value_noise_channels(
    coordinates: tuple, salt: np.uint64, period: int | None, channels: int
) -> list[NDArray[np.float64]]:
    """Up to three independent smooth fields in [-1, 1] sharing one hash per lattice corner.

    As `value_noise`, with 21 bits of each corner's key per field.
    """
    keys, weights = [salt], [1.0]
    with np.errstate(over="ignore"):
        for axis, (c, prime) in enumerate(zip(coordinates, _PRIMES, strict=False)):
            floor = np.floor(c)
            fraction = c - floor
            blend = fraction * fraction * (3 - 2 * fraction)
            low = floor.astype(np.int64)
            high = low + 1
            if axis == 0 and period is not None:
                low, high = low % period, high % period
            sides = (
                (low.astype(np.uint64) * np.uint64(prime), 1 - blend),
                (
                    high.astype(np.uint64) * np.uint64(prime),
                    blend,
                ),
            )
            keys, weights = (
                [key ^ part for part, _ in sides for key in keys],
                [weight * share for _, share in sides for weight in weights],
            )
    noise = [np.zeros_like(coordinates[0]) for _ in range(channels)]
    for key, weight in zip(keys, weights, strict=True):
        key = _mix(key)
        for channel, total in enumerate(noise):
            bits = (key >> np.uint64(21 * channel)) & np.uint64(2**21 - 1)
            total += weight * (bits.astype(np.int64) * 2.0**-20 - 1)
    return noise


# Both give `gradient_noise` the look of value noise on the same coordinates: the first its spread,
# so limits keep their shares, the second its patch size.
_SLOPE_SCALE = 1.94
_STRETCH = 1.5


def gradient_noise(coordinates: tuple, salt: np.uint64) -> NDArray[np.float64]:
    """Smooth noise in [-1, 1] at 3D coordinates, from a slope keyed to each lattice corner.

    Its level lines have no preferred direction. Those of value noise follow the lattice, so a
    biome drawn from it got straight edges and square corners.
    """
    keys, corners = [salt], [(1.0, ())]  # weight and offsets of each corner of a cell
    with np.errstate(over="ignore"):
        for c, prime in zip(coordinates, _PRIMES, strict=True):
            c = c / _STRETCH
            floor = np.floor(c)
            t = c - floor
            blend = _fade(t)
            low = floor.astype(np.int64)
            sides = [side.astype(np.uint64) * np.uint64(prime) for side in (low, low + 1)]
            keys = [key ^ side for side in sides for key in keys]
            corners = [
                (weight * share, (*offsets, offset))
                for share, offset in ((1 - blend, t), (blend, t - 1))
                for weight, offsets in corners
            ]
    total = np.zeros_like(coordinates[0])
    for key, (weight, offsets) in zip(keys, corners, strict=True):
        key = _mix(key)
        rise = 0.0
        for axis, offset in enumerate(offsets):  # 21 bits of the key for each part of the slope
            bits = (key >> np.uint64(21 * axis)) & np.uint64(2**21 - 1)
            rise = rise + (bits.astype(np.int64) * 2.0**-20 - 1) * offset
        total += weight * rise
    return np.clip(total * _SLOPE_SCALE, -1, 1)

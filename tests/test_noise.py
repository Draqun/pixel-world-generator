import numpy as np
import pytest

from pixel_world.noise import fbm, gradient_noise, value_noise


def block_mean(a: np.ndarray, block: int) -> np.ndarray:
    n = a.shape[0] // block
    return a.reshape(n, block, n, block).mean(axis=(1, 3))


def test_deterministic() -> None:
    assert np.array_equal(fbm(7, 64, 4), fbm(7, 64, 4))


def test_seeds_differ() -> None:
    assert not np.array_equal(fbm(1, 64, 4), fbm(2, 64, 4))


def test_finite_and_bounded() -> None:
    a = fbm(3, 128, 6)
    assert np.isfinite(a).all()
    assert a.min() >= -1.5 and a.max() <= 1.5
    assert a.std() > 0.05  # not flat


def test_more_octaves_keep_large_scale_shape() -> None:
    low = block_mean(fbm(5, 256, 4), 32)
    high = block_mean(fbm(5, 256, 6), 32)
    assert np.corrcoef(low.ravel(), high.ravel())[0, 1] > 0.99


def test_large_scale_shape_independent_of_size() -> None:
    small = block_mean(fbm(5, 128, 4), 16)
    big = block_mean(fbm(5, 256, 4), 32)
    assert np.corrcoef(small.ravel(), big.ravel())[0, 1] > 0.99


def lattice_share(noise) -> float:
    """How often level lines of `noise` run along its lattice, against 45 degrees off it.

    Over slices of the lattice turned every way, 1.0 means no preferred direction.
    """
    rng = np.random.default_rng(5)
    y, x = np.mgrid[0:384, 0:384] / 48
    along = off = 0
    for _ in range(12):
        frame = np.linalg.qr(rng.normal(size=(3, 3)))[0]
        start = rng.uniform(0, 1000, 3)
        at = tuple(start[i] + x * frame[i, 0] + y * frame[i, 1] for i in range(3))
        value = noise(at)
        down, right = np.gradient(value)
        normal = np.arctan2(down, right)[np.abs(value) < 0.02]
        for row in frame:  # lattice planes across the slice, as the lines they draw in it
            if np.hypot(row[0], row[1]) > 0.5:
                gap = normal - np.arctan2(row[1], row[0])
                gap = np.abs((gap + np.pi / 2) % np.pi - np.pi / 2)
                along += (gap < np.radians(5)).sum()
                off += (np.abs(gap - np.pi / 4) < np.radians(5)).sum()
    return 2 * along / off  # the 45 degree window catches both sides, so it is twice as wide


def test_gradient_noise_edges_follow_no_lattice() -> None:
    salt = np.uint64(12345)
    assert lattice_share(lambda at: value_noise(at, salt, None)) > 1.6  # the measure sees it
    assert 0.75 < lattice_share(lambda at: gradient_noise(at, salt)) < 1.25


def test_gradient_noise_spreads_like_value_noise_within_bounds() -> None:
    at = tuple(np.random.default_rng(3).uniform(-5000, 5000, (3, 200_000)))
    values = gradient_noise(at, np.uint64(99))
    assert np.abs(values).max() <= 1
    assert values.std() == pytest.approx(value_noise(at, np.uint64(99), None).std(), rel=0.03)
    assert abs(values.mean()) < 0.01
    assert np.array_equal(values[::-1], gradient_noise(tuple(c[::-1] for c in at), np.uint64(99)))
    assert not np.array_equal(values, gradient_noise(at, np.uint64(100)))

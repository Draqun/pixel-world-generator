import pytest

from pixel_world.displacement import Displacement


@pytest.fixture
def undisplaced(monkeypatch):
    """Real positions are the carrier: for tests that hand-place geometry and sample beside it."""
    monkeypatch.setattr(Displacement, "carrier", lambda self, x, y: self.points(x, y))
    monkeypatch.setattr(Displacement, "real", lambda self, points, tolerance_m=0: points)
    monkeypatch.setattr(
        Displacement, "carrier_and_detail", lambda self, x, y: (self.points(x, y),) * 2
    )
    monkeypatch.setattr(Displacement, "detail", lambda self, points, tolerance_m=0: points)
    monkeypatch.setattr(Displacement, "real_of_detail", lambda self, points, tolerance_m: points)

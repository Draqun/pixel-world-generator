"""Where roads meet fine water: ways round it, bridges and fords; no I/O.

A road is looked at along its drawn line. Around every stretch that touches water the way is
searched again on cells of about 8 m, where water is closed. The only ways over a river are straight
decks square to its course, at places fixed by the river, so that roads near each other share them.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import WaterConditioner, _unit
from pixel_world.regional import carrier_windows
from pixel_world.settlements import (
    Sites,
    _covers,
    _gap_m,
    _ground,
    _joins,
    _model_points,
    _rivers,
    _shifted,
)
from pixel_world.water_refinement import RefinedWater, WaterWindow, query_water

POINT_M = 8.0  # between the points of a road
FINE_CELL_M = 8.0
BENT_M = 110.0  # noise length that bends the cells
AROUND_M = 300.0  # how far beyond a wet stretch a way round it is searched
APPROACH, LEAD = 8, 4  # points of a road before and after a wet stretch: led anew, smoothed in
TURN_M = 48.0  # this near to where a road is led anew, the ground behind is closed
TWICE = 2 * (APPROACH + LEAD)  # wet stretches with fewer points between them are led as one
BESIDE_M = 4.0  # water this near to the line of a road touches it
LOOK_M = 0.5
STATION_M = 6.0  # along a river, between the places a road can cross it
USUAL, UNUSUAL_COST = 4, 30.0  # every so many are preferred: roads near each other share one
JOIN_CLEAR_M = 20.0
DECK_M = 100.0  # the longest
BANK_M = 3.0  # of a deck on dry ground at both ends
STRAIGHT_M = 6.0  # of a road before and after a deck
FORD_M = 2.0  # the widest river that is crossed on foot
BRIDGE_COST, FORD_COST, DECK_COST = 60.0, 15.0, 6.0  # metres of level road; the last per metre
SLOPE_DEG, MAX_SLOPE_DEG, SHORE_COST = 6.0, 30.0, 2.0  # as between the towns
SOURCE_M, SOURCE_COST = 120.0, 10.0  # upstream of a source: how far, and more per metre across
FINE_STEP_M = 4.0
FINE_ROUND_M = 16.0  # standard deviation of the rounding of a way round water
_SEA, _LAKE, _RIVER = 1, 2, 3
WATER_RULES = {
    "cell_m": FINE_CELL_M,
    "bend_length_m": BENT_M,
    "searched_around_m": AROUND_M,
    "led_anew_before_and_after_m": APPROACH * POINT_M,
    "led_together_within_m": TWICE * POINT_M,
    "clear_of_water_m": BESIDE_M,
    "river_places_m": STATION_M,
    "usual_river_places": {"every": USUAL, "others_cost_m": UNUSUAL_COST},
    "clear_of_river_joins_m": JOIN_CLEAR_M,
    "longest_deck_m": DECK_M,
    "deck_on_banks_m": BANK_M,
    "straight_beside_deck_m": STRAIGHT_M,
    "widest_ford_m": FORD_M,
    "cost_m": {"bridge": BRIDGE_COST, "ford": FORD_COST, "per_metre_of_water": DECK_COST},
    "upstream_of_sources": {"length_m": SOURCE_M, "cost_per_metre": SOURCE_COST},
    "rounding_m": FINE_ROUND_M,
}


@dataclass(frozen=True, eq=False)
class Deck:
    """A bridge or ford: its two ends on dry ground and the river below."""

    ends: NDArray[np.float64]
    centre: NDArray[np.float64]
    length_m: float
    river_id: str
    river_width_m: float

    @property
    def ford(self) -> bool:
        return self.river_width_m <= FORD_M


class _Water:
    """The fine water of a query, seen from the ground."""

    def __init__(self, geo, water: RefinedWater) -> None:
        self.query, self._moved = water, geo.base.displacement
        self._conditioner = WaterConditioner(geo.base, water, ())  # the query holds all there is
        world = geo.base.world
        rivers = _rivers(water.features)
        self.joins = self._moved.real(_model_points(world, _joins(rivers)), 0.01)
        channels = [
            f
            for f in water.features
            if f.kind in ("river", "world-outlet") and f.width_m > 0 and len(f.geometry) > 1
        ]
        self.rivers = [(f, _model_points(world, f.geometry)) for f in channels]
        ends = {tuple(np.round(f.geometry[-1], 6)) for f in channels}
        # Where a river begins that is not another's end, and a point of its course below.
        begins = [
            (f, line[[0, min(8, len(line) - 1)]])
            for f, line in self.rivers
            if tuple(np.round(f.geometry[0], 6)) not in ends
        ]
        real = self._moved.real(np.concatenate([p for _, p in begins]), 0.01) if begins else []
        self.sources = {f.feature_id: real[2 * k : 2 * k + 2] for k, (f, _) in enumerate(begins)}

    def at(self, points: NDArray) -> NDArray[np.uint8]:
        """What a region paints at these places: 0 dry, 1 sea, 2 lake, 3 river."""
        return self._conditioner.sample(*self._moved.positions(points))[0]


class RoadWater:
    """Leads the roads of a world round its fine water and over its rivers."""

    def __init__(
        self,
        sites: Sites,
        around: NDArray | None,
        search: Callable,
        ground_cost: Callable,
        salt: np.uint64,
    ) -> None:
        self._geo, self._base = sites.geography, sites.geography.base
        self._world, self._moved = self._base.world, self._base.displacement
        self._search, self._ground_cost, self._salt = search, ground_cost, salt
        self._waters = [] if sites.known is None else [_Water(self._geo, sites.known)]
        self._around = (
            [] if around is None else [around]
        )  # most of what will be asked lies here: one query for all

    def water(self, points: NDArray) -> _Water:
        """The fine water of the box around these places. Any query gives the same."""
        asked = self._windows(points)
        while True:
            for water in self._waters:
                if _covers(water.query, asked):
                    return water
            wide = self._windows(self._around.pop()) if self._around else asked
            found = query_water(self._base, wide, self._geo.cells)
            self._waters.append(_Water(self._geo, found))

    def _windows(self, points: NDArray) -> tuple[WaterWindow, ...]:
        local = self._local(points, points[0])
        ends = zip(local.min(axis=0) - 8, local.max(axis=0) + 8, strict=True)
        x, y = (np.linspace(low, high, 24) for low, high in ends)
        box = self._placed(np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2), points[0])
        carrier = self._moved.carrier(*self._moved.positions(box))
        # Not wrapped at a join, or the window would reach round the world.
        beside = points[0, 0] + self._moved._wrapped(box - points[0])[:, 0]
        return carrier_windows(self._world, self._base, carrier, beside)

    # Metres right and down of a centre

    def _local(self, points: NDArray, centre: NDArray) -> NDArray[np.float64]:
        if self._world.geometry == "flat":
            return self._moved._wrapped(points - centre)
        helper = (0.0, 0.0, 1.0) if abs(centre[2]) < 0.9 else (1.0, 0.0, 0.0)
        east = _unit(np.cross(helper, centre)[None])[0]
        plane = points @ np.stack((east, np.cross(east, centre)), axis=1)
        sine = np.maximum(np.hypot(*plane.T), 1e-15)
        return plane * (self._world.radius_m * np.arctan2(sine, points @ centre) / sine)[:, None]

    def _placed(self, local: NDArray, centre: NDArray) -> NDArray[np.float64]:
        if self._world.geometry == "flat":
            return self._moved._step(centre[None], local)
        return _shifted(self._world, np.repeat(centre[None], len(local), axis=0), *local.T)

    # Along a road

    def stretches(self, line: NDArray) -> list[tuple[int, int]]:
        """Where a line touches water, as its first and last point there; near ones together."""
        centre = line[len(line) // 2]
        local = self._local(line, centre)
        step = np.diff(local, axis=0)
        side = step[:, ::-1] / np.maximum(np.hypot(*step.T), 1e-9)[:, None] * (-BESIDE_M, BESIDE_M)
        t = np.arange(0, 1, LOOK_M / POINT_M)[:, None, None]
        track = local[:-1] + t * step
        tracks = np.concatenate((track, track + side, track - side))
        found = self.water(line).at(self._placed(tracks.reshape(-1, 2), centre))
        wet = np.flatnonzero((found.reshape(len(tracks), -1) > 0).any(axis=0))
        if not wet.size:
            return []
        runs = np.split(wet, np.flatnonzero(np.diff(wet) > TWICE) + 1)
        return [(int(run[0]), int(run[-1]) + 1) for run in runs]

    def led(self, line: NDArray, wet: tuple[int, int]) -> tuple[slice, NDArray, list[Deck]] | None:
        """The road from `APPROACH` points before a wet stretch to as many after it, drawn anew.

        Returns which points of `line` it replaces, the new points and the decks, or None: there is
        no way.
        """
        last = len(line) - 1
        anchors = max(wet[0] - APPROACH, 0), min(wet[1] + APPROACH, last)
        old = slice(max(anchors[0] - LEAD, 0), min(anchors[1] + LEAD, last) + 1)
        centre = line[sum(anchors) // 2]
        track = self._local(line[old], centre)
        low, high = track.min(axis=0) - AROUND_M, track.max(axis=0) + AROUND_M
        x, y = (np.arange(a, b, FINE_CELL_M) for a, b in zip(low, high, strict=True))
        # Bent, so that no way round shows the cells.
        cells = self._placed(np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2), centre)
        cells = self._moved._octave(cells, BENT_M, self._salt)
        local, shape = self._local(cells, centre), (len(y), len(x))
        water = self.water(cells)
        cost, carrier = self._costs(water, cells, shape)
        places = self._places(water, carrier, centre, local)
        for middle, _, half, *_ in places:
            cost[np.hypot(*(local - middle).T) <= half + 1.5 * STATION_M] = np.inf
        met = [(at, river.feature_id) for at, *_, river in places]
        met = [(at, name) for at, name in met if np.hypot(*(track - at).T).min() < POINT_M]
        above = self._above_sources(water, met, local, centre)
        for at, next_ in zip(anchors, (-1, 1), strict=True):  # no turning back on the road itself
            behind = min(max(at + next_ * LEAD, 0), last)
            back = track[behind - old.start] - track[at - old.start]
            away = local - track[at - old.start]
            side = away @ back > np.hypot(*back) * FINE_CELL_M
            cost[side & (np.hypot(*away.T) < TURN_M) & (at != behind)] = np.inf
        open_ = np.isfinite(cost)

        ends = []
        dry = water.at(line[list(anchors)]) == 0
        for at, end, own in zip(anchors, (0, last), dry, strict=True):
            far = np.hypot(*(local - track[at - old.start]).T)
            cell = int(np.where(open_, far, np.inf).argmin())
            if not open_[cell] or far[cell] > (
                APPROACH * POINT_M if at == end else 3 * FINE_CELL_M
            ):
                return None
            ends.append((cell, own and far[cell] <= 3 * FINE_CELL_M))
        decks = self._decks(places, local, open_)
        jumps = {}
        for (one, two), (_, price) in decks.items():
            jumps.setdefault(one, []).append((two, price / FINE_CELL_M))
        aim = ends[0][0], {ends[1][0]}, jumps
        way = self._search(cost.reshape(shape), *aim)[::-1]
        if not way:
            return None
        if above.any():  # a ford is better than a way round the source, unless that is shorter
            ford = self._search((cost + above).reshape(shape), *aim)[::-1]
            way = min(ford, way, key=lambda w: np.hypot(*np.diff(local[w], axis=0).T).sum())
        used = {
            pair: places[decks[pair][0]]
            for pair in zip(way[:-1], way[1:], strict=True)
            if pair in decks
        }
        # An end of the road that lies in water is left out.
        lead = track[: anchors[0] - old.start + 1] if ends[0][1] else track[:0]
        rest = track[anchors[1] - old.start :] if ends[1][1] else track[:0]
        drawn = self._drawn(lead, way, rest, local, used)
        return old, self._placed(drawn, centre), [self._deck(p, centre) for p in used.values()]

    def _above_sources(
        self, water: _Water, met: list, local: NDArray, centre: NDArray
    ) -> NDArray[np.float64]:
        """What a metre costs besides just upstream of the sources of the rivers that a road meets
        not far below, to find the fords that are shorter than the way round a source."""
        more = np.zeros(len(local))
        for name in sorted({name for _, name in met} & set(water.sources)):
            start, below = self._local(water.sources[name], centre)
            if min(np.hypot(*(at - start)) for at, river in met if river == name) > SOURCE_M:
                continue
            up = (start - below) / max(np.hypot(*(start - below)), 1e-9)
            begins = self._placed(np.stack((start, start + FINE_CELL_M * up)), centre)
            if np.isin(water.at(begins), (_SEA, _LAKE)).any():
                continue  # in a lake
            along = np.clip((local - start) @ up, 0, SOURCE_M)[:, None]
            more[np.hypot(*(local - start - along * up).T) < FINE_CELL_M] = SOURCE_COST
        return more

    def _costs(self, water: _Water, cells: NDArray, shape: tuple) -> tuple[NDArray, NDArray]:
        """What a metre costs in each cell, infinite in and beside lakes and the sea, and the
        carrier points of the cells."""
        category = water.at(cells).reshape(shape)
        height, land, carrier = _ground(self._geo, cells)
        rise = np.gradient(height.reshape(shape), FINE_CELL_M)
        slope = np.degrees(np.arctan(np.hypot(*rise)))
        cost = self._ground_cost(cells).reshape(shape) + (slope / SLOPE_DEG) ** 2
        ring = _grown((category == _SEA) | (category == _LAKE) | ~land.reshape(shape))
        cost += SHORE_COST * _grown(ring)
        cost[ring | (category > 0) | (slope > MAX_SLOPE_DEG)] = np.inf
        cost = cost.ravel()
        if self._world.geometry == "flat":
            sides = [(1, self._world.height_m)]
            if self._world.boundary != "wrap_x":
                sides.append((0, self._world.width_m))
            for axis, size in sides:
                cost[(cells[:, axis] < 0) | (cells[:, axis] >= size)] = np.inf
        return cost, carrier

    def _places(self, water: _Water, carrier: NDArray, centre: NDArray, local: NDArray) -> list:
        """Every STATION_M of the rivers around: where, which way over, half the wet width, what a
        deck costs there besides (infinite: none fits), and the river."""
        reach = 2 * AROUND_M / (self._world.radius_m if self._world.geometry == "sphere" else 1.0)
        middle = carrier[len(carrier) // 2]
        near = self._moved._wrapped(carrier - middle)
        low, high = near.min(axis=0) - reach / 8, near.max(axis=0) + reach / 8
        nodes, chains = [], []
        for river, line in water.rivers:
            a = self._moved._wrapped(line[:-1] - middle)
            step = self._moved._wrapped(line[1:] - line[:-1])
            shows = ((np.maximum(a, a + step) >= low) & (np.minimum(a, a + step) <= high)).all(
                axis=1
            )
            rows = np.flatnonzero(shows)
            if not rows.size:
                continue
            # Counted from the start of the river, so that every region has the same places.
            far = np.concatenate(([0.0], np.cumsum(_gap_m(self._base, line[:-1], line[1:]))))
            count = max(math.ceil(far[-1] / STATION_M), 1)
            every = far[-1] / count
            for run in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1):
                from_, to_ = far[run[0]] / every, far[run[-1] + 1] / every
                k = np.arange(math.floor(from_ + 1e-6), min(math.ceil(to_ - 1e-6), count) + 1)
                i = np.clip(np.searchsorted(far, k * every, "right") - 1, 0, len(step) - 1)
                share = (k * every - far[i]) / np.maximum(far[i + 1] - far[i], 1e-9)
                part = self._moved._step(line[i], np.clip(share, 0, 1)[:, None] * step[i])
                # The bent land stretches a river, in places several times over.
                real = self._moved.real(part, 0.01)
                part, at = self._divided(part, _gap_m(self._base, real[:-1], real[1:]))
                extra = np.full(len(part), UNUSUAL_COST)
                extra[at[k % USUAL == 0]] = 0.0
                chains.append((river, extra))
                nodes.append(part)
        if not nodes:
            return []
        real = self._local(self._moved.real(np.concatenate(nodes), 0.01), centre)
        found, at = [], 0
        for river, extra in chains:
            count = len(extra)
            line, at = real[at : at + count], at + count
            k = np.arange(count - 1)
            middles = (line[:-1] + line[1:]) / 2
            course = line[np.minimum(k + 2, count - 1)] - line[np.maximum(k - 1, 0)]
            course /= np.maximum(np.hypot(*course.T), 1e-9)[:, None]
            inside = ((middles >= local.min(axis=0)) & (middles <= local.max(axis=0))).all(axis=1)
            found += [
                (m, np.array((-c[1], c[0])), river, more)
                for m, c, more in zip(
                    middles[inside], course[inside], extra[:-1][inside], strict=True
                )
            ]
        if not found:
            return []
        middles, over = (np.stack([f[k] for f in found]) for k in (0, 1))
        reach = DECK_M / 2 + STRAIGHT_M + BANK_M
        t = np.arange(-reach, reach + LOOK_M / 2, LOOK_M)
        across = (middles[:, None] + t[:, None] * over[:, None]).reshape(-1, 2)
        # A river is looked at to twice its width, with the rims; all beyond counts as wet.
        widths = np.array([f[2].width_m for f in found])
        looked = abs(t) <= (widths + BANK_M + STRAIGHT_M + BESIDE_M)[:, None]
        wet = np.full(looked.shape, _LAKE)
        wet[looked] = water.at(self._placed(across[looked.ravel()], centre))
        joins = self._local(water.joins, centre) if len(water.joins) else np.empty((0, 2))
        places, zero = [], len(t) // 2
        for (point, normal, river, extra), row in zip(found, wet, strict=True):
            dry = np.flatnonzero(row == 0)
            left, right = dry[dry < zero], dry[dry > zero]
            half, fits = river.width_m / 2, False
            if row[zero] == 0:  # a course that is not drawn here: under a lake or the sea
                places.append((point, normal, 0.0, math.inf, river))
                continue
            if left.size and right.size:
                a, b = left[-1], right[0]
                rim = round((BANK_M + STRAIGHT_M) / LOOK_M)
                half = (t[b] - t[a]) / 2
                fits = a >= rim and b + rim < len(t) and 2 * (half + BANK_M) <= DECK_M
                fits = bool(
                    fits
                    and (row[a - rim : a + 1] == 0).all()
                    and (row[b : b + rim + 1] == 0).all()
                    and (row[a + 1 : b] == _RIVER).all()
                )
                point = point + normal * (t[a] + t[b]) / 2
            if fits and len(joins):
                fits = np.hypot(*(joins - point).T).min() > JOIN_CLEAR_M + half
            places.append((point, normal, half, extra if fits else math.inf, river))
        return places

    def _divided(self, line: NDArray, gaps: NDArray) -> tuple[NDArray, NDArray]:
        """A line with points between its own, so that none of its gaps is over STATION_M, and
        where its own are in it."""
        counts = np.maximum(np.ceil(gaps / STATION_M), 1).astype(int)
        first = np.repeat(np.arange(len(gaps)), counts)
        at = np.concatenate(([0], np.cumsum(counts)))
        share = (np.arange(len(first)) - at[first]) / counts[first]
        step = share[:, None] * self._moved._wrapped(line[first + 1] - line[first])
        # Not past a wrap join: there the bending has no inverse.
        return np.concatenate((self._moved._step(line[first], step), line[-1:])), at

    def _decks(self, places: list, local: NDArray, open_: NDArray) -> dict:
        """The place and price of the way over a river between two cells, in both directions."""
        decks = {}
        for k, (point, normal, half, extra, river) in enumerate(places):
            if extra == math.inf:
                continue
            feet = point + np.array((-1, 1))[:, None] * normal * (half + BANK_M + 2 * STRAIGHT_M)
            far = np.hypot(*(local - feet[:, None]).transpose(2, 0, 1))
            pair = tuple(np.where(open_, far, np.inf).argmin(axis=1).tolist())
            if pair[0] == pair[1] or max(far[0, pair[0]], far[1, pair[1]]) > 1.5 * FINE_CELL_M:
                continue
            price = FORD_COST if river.width_m <= FORD_M else BRIDGE_COST
            price += extra + (DECK_COST + 1) * 2 * half + 2 * (BANK_M + STRAIGHT_M)
            if pair not in decks or price < decks[pair][1]:
                decks[pair] = decks[pair[::-1]] = k, price
        return decks

    def _drawn(
        self, lead: NDArray, way: list, rest: NDArray, local: NDArray, used: dict
    ) -> NDArray[np.float64]:
        """The way between two pieces of road as one curve, straight over its decks."""
        points, corners = list(lead), []
        for a, b in zip(way, [*way[1:], None], strict=True):
            points.append(local[a])
            if (a, b) in used:
                point, normal, half, *_ = used[a, b]
                normal = normal if (local[b] - local[a]) @ normal > 0 else -normal
                far = half + BANK_M
                corners.append(len(points))
                steps = (-far - STRAIGHT_M, -far, far, far + STRAIGHT_M)
                points += [point + normal * d for d in steps]
        points = np.stack([*points, *rest])
        gaps = np.hypot(*np.diff(points, axis=0).T)
        counts = np.maximum(np.rint(gaps / FINE_STEP_M), 1).astype(int)
        curve = np.concatenate(
            [
                p + (np.arange(n) / n)[:, None] * (q - p)
                for p, q, n in zip(points, points[1:], counts, strict=False)
            ]
            + [points[-1:]]
        )
        at = np.concatenate(([0], np.cumsum(counts)))
        # First the straight pieces before and after a deck stay as they are, then the deck only.
        for spare, times in ((0, round(2 * (FINE_ROUND_M / FINE_STEP_M) ** 2)), (1, 8)):
            free = np.ones(len(curve), dtype=bool)
            free[[0, -1]] = False
            for corner in corners:
                free[at[corner + spare] : at[corner + 3 - spare] + 1] = False
            free = np.flatnonzero(free)
            for _ in range(times):
                curve[free] += ((curve[free - 1] + curve[free + 1]) / 2 - curve[free]) / 2
        return curve

    def _deck(self, place: tuple, centre: NDArray) -> Deck:
        point, normal, half, _, river = place
        ends = np.stack([point + sign * normal * (half + BANK_M) for sign in (-1, 1)])
        return Deck(
            self._placed(ends, centre),
            self._placed(point[None], centre)[0],
            2 * (half + BANK_M),
            river.feature_id,
            float(river.width_m),
        )


def _grown(mask: NDArray[np.bool_]) -> NDArray[np.bool_]:
    """A mask and the cells next to it."""
    wide = mask.copy()
    wide[1:] |= mask[:-1]
    wide[:-1] |= mask[1:]
    across = wide.copy()
    across[:, 1:] |= wide[:, :-1]
    across[:, :-1] |= wide[:, 1:]
    return across

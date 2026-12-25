# Design

## Context

A saved world is described by `world.json`. The water backbone is coarse (250 m cells on a 16 km
world, 4 km on 256 km, 62 km on 4000 km, about 200 km Earth-sized) and bounded: at most 24,576 cells
on a sphere. Its backbone rivers are never moved by refinement, and every position is mapped onto the
backbone by the water displacement. Settlements name major towns from backbone data only.

Figures come from a throwaway prototype (seeds 42 and 7) on a heavily loaded machine, so times are
upper values.

## Goals / Non-Goals

**Goals:** natural borders; the same line at 1 m as on the overview; country of any position at a cost
that does not grow with world size.
**Non-Goals:** names, lore, history, diplomacy, sea borders, using region roads.

## Decisions

### Where countries live: labels on the backbone, one function for any position

| | A: partition of overview pixels | B: partition of backbone triangles |
|---|---|---|
| region agreement | a second refinement step must be invented | same function as the overview |
| rivers | lost between pixels | backbone rivers are triangle edges |
| depends on overview size | yes | no |

B is chosen. The backbone mesh has 8 triangles per cell. Each triangle gets a country once per world.
A position is mapped onto the backbone exactly as water is, and reads its country there.

### How many countries

`count = min(major towns, max(2, min(round(sqrt(land_km2 / 500)), round(0.6 x major towns))))`, where `major
towns` counts major tiles before any site search. There are fewer countries only when tiles with a site
run out. Land area decides it; a country grows roughly with the square root of the world.

| World | Countries (seeds 42 / 7) | Median country |
|---|---|---|
| 16 km | 2 / 2 | 40 and 80 km² |
| 256 km | 6 / 9 | 3,300 and 4,800 km² |
| 4000 km | 37 / 51 | 66,000 and 72,000 km² |
| Earth-sized | 48 / 45 | 4.7 and 3.4 million km² (prototype) |

The Earth-sized and 4000 km counts are set by the number of major towns.

### Capitals

- Candidates are the major tiles, named from backbone data. Only a chosen capital gets its fine-water
  site search; where no site fits, the next farthest takes its place.
- Countries are shared among landmasses (connected dry triangles) by area,
  largest remainder first. A share that a landmass cannot fill goes to candidates on other landmasses.
- Inside a landmass the first capital comes from stream `borders.capitals`; each next one is the
  candidate farthest (straight distance) from those chosen.
- A capital's mesh triangle belongs wholly to its country and is not wiggled. Two capitals share no mesh
  corner.

### Growth

All capitals grow at once over the triangles (shortest path). Crossing from one triangle to the next
costs the sum of:

- distance, scaled by seeded noise at about 6, 2 and 0.7 cells (`borders.terrain`);
- height difference / 15 m, in cells;
- 4 cells x min(1, width / 16 m) for crossing a backbone river at least 4 m wide;
- 2 cells for crossing a drainage divide between large sub-basins;

and six times as much over sea. Each country has a speed factor between 0.64 and 1.57
(`borders.sizes`), so sizes differ. Then, three times, a triangle whose two neighbours belong to one
other country joins it, unless a river of 4 m or more parts them.

Every triangle gets a country, so an island or a far shore without a capital goes to the country that
reaches it most cheaply over sea.

### The line

The triangle labels alone give stairs and corners. The country of a position is instead:

1. Corner weights: the area share of each country around a mesh corner, then averaged with the
   neighbouring corners six times.
2. Where the border runs along a backbone river (any width), the corners of that stretch are split
   evenly and the third corner of each touching triangle belongs wholly to its triangle's country. The
   line is then exactly the river course.
3. The position is mapped to the backbone as water maps it, then moved by an extra wiggle: noise
   octaves from four cells halving down to 200 m, amplitude 0.22 of the wavelength, applied one
   after another (`borders.line`), rising over four mesh edges from river stretches and capitals. The
   path of a river through a lake is not a river stretch, so the line wiggles there.
4. The country with the largest interpolated weight wins; a tie goes to the triangle's own country.

The function reads only the position and the world's backbone, so overlapping regions, neighbouring
regions and the overview agree by construction.

| Check | Result |
|---|---|
| points 2 m beside a river stretch that get two different countries | 100% on 256 km (50 and 108 stretches) and 4000 km seed 42 (275); 99.6% on seed 7 (461) |
| detached pieces of a country, Earth-sized seed 42 | 0 on triangles; 4 specks of 1 to 10 px of 524,288 on a 1024 px world map |
| longitude wrap, 4000 km | same country on both sides of the join, every 500 m |

A river that only exists in fine water was never seen by the growth, so the line does not follow it.

### Files

`--borders` needs hydrology; it does not need `--settlements`.

`borders.png`: uint8, same size as the heightmap. 0 is sea, 1 to N is a country's `value`. Lakes and
rivers carry a country, so the line runs down their middle; a consumer masks them with `water.png`.
A border is where two neighbouring non-zero values differ. The preview draws it.

`borders.json` holds every country of the world, sorted by `id`:

| countries | Meaning |
|---|---|
| `id` | `country:<face>:<column>:<row>` of the capital's town tile |
| `value` | number in `borders.png`, 1 to N in `id` order; same in every export |
| `capital` | settlement ID of the capital, `town:<face>:<column>:<row>` |
| `neighbours` | IDs of countries that meet it on land along the drawn line, sampled 4 times per triangle edge, sorted |

With `--settlements` it also holds `settlements`, sorted by `id`:

| settlements | Meaning |
|---|---|
| `id` | ID of a record in `settlements.json` of this export |
| `country` | ID of the country at the settlement's centre |

The centre alone decides. A footprint may reach across the line (town radius 200 m).
`settlements.json` itself does not change. A region lists the same countries as the overview.

`world-overview --borders` publishes its own variant, like `--settlements`.

### Code and streams

- Pure `borders.py`: backbone arrays, candidates and seeded generators in; labels, corner weights and
  the country of positions out. It reuses the settlement
  lattice, the displacement and the backbone mesh; files are written by the writer.
- Streams `borders.capitals`, `borders.terrain`, `borders.sizes`, `borders.line`.
- All numbers above are versioned constants recorded in metadata, not part of `world.json`. No count
  flag: overview and region must not be given different values.

## Measured

| | 16 km | 256 km | 4000 km | Earth-sized |
|---|---|---|---|---|
| choosing major towns | 1 s | 20 to 40 s | 12 to 20 s | 43 s |
| capital site searches (slice 1, generator 0.26.0) | not measured | 8 to 16 s | not measured | about 9 min |
| first export with `--borders` (slice 2) | not measured | 68 s, 135 MB | not measured | 10 min, 586 MB |
| 1 km region after that | not measured | 24 to 29 s (21 s without borders) | not measured | 81 s |
| graph, growth and line weights | under 3 s | under 3 s | under 4 s | about 10 s |

Country lookup costs 1 to 7 µs per pixel (about 2 to 7 s for a 1 km region), depending on load. It
does not depend on world size. The countries (triangle labels and capital triangles) are built once per
project on first need, stored, and read by every export. They depend on the world alone, so the order of
exports cannot change them.

## Risks / Trade-offs

- [First build] 1 to 1.5 minutes on 256 km and 11 minutes on an Earth-sized world on a loaded machine,
  there mostly site searches for capitals. Storing the result keeps this out of every region export.
- [Water may change] The line follows rivers because it uses the same mapping and the same backbone
  courses. A change that moves a river another way must move the border with it; a test covers this.
- [Close up, open land has only small bends] The wiggle stops at 200 m, and across a large lake the line
  still runs diagonally.
- [Long stretches look gently bent] On Earth-sized worlds a 400 km view shows smooth arcs.
- [Small worlds] 16 km has almost no river of 4 m, so rivers do not attract borders there.
- [Lookup is slow on large regions] 4096 px costs up to 2 minutes. Skipping the wiggle far from any
  border is the first thing to try; not prototyped.
- [Not prototyped] Countries of settlements.
- [Not measured] Exports with borders on 4000 km and wrapped worlds.

## Migration Plan

Additive and opt-in; exports without `--borders` stay byte-identical. Rollback removes the switch and
`borders.py`. Slice 2 changes overview borders made by slice 1 and follows the version rule.

## Rejected Alternatives

- Territory crossing water only on bridges: needs every road of the world.
- A partition of overview pixels: regions would need their own refinement and could disagree.
- A partition at 1 m: cost grows with the world.
- A requested number of countries: overview and region could be given different numbers.
- Unclaimed land beyond a distance: leaves holes a consumer must handle.

# Design

## Context

A saved world is described by `world.json`. The water backbone is coarse (about 250 m on a 16 km
world, 4 km on 256 km, 62 km on 4000 km, about 200 km Earth-sized). Regions refine it on demand into
fine rivers, and that fine water is the same whatever area asks for it. Land is low and smooth: the
terrain has no true mountains.

Figures below come from a throwaway prototype (seeds 42 and 7) on a 20-core machine that was heavily
loaded, so times are upper values.

## Goals / Non-Goals

**Goals:** stable settlements at 1 m that the overview agrees with; stable references for roads and
borders; cost that does not grow with world size for a region.
**Non-Goals:** buildings, streets, interiors, population, names, lore, terrain levelling, roads.

## Decisions

### Where settlements live: a world lattice, not a world-wide list

| | A: one set chosen on the backbone | B: lattice tiles, computed on demand |
|---|---|---|
| 16 km world | works (cells of 250 m) | works |
| chance a 1 km region holds one of the set | 0.06 at 256 km, 0.0003 at 4000 km, 0.00005 Earth | normal density everywhere |
| sees fine rivers | no | yes |
| overview | complete | major towns only |

A is rejected: on large worlds almost every region would be empty. B keeps A's strength through the
major towns below.

### Lattice

- Town tiles are about 8 km. Flat worlds: `round(width / 8 km)` by `round(height / 8 km)` equal tiles
  (at least 1), wrapping where the world wraps. Spheres: `round(face edge / 8 km)` tiles along each
  cube-face edge with **equal-angle** spacing (`tan` of an even angle step). Plain cube coordinates
  would make tiles at face corners 5 times smaller in area; equal-angle spacing limits this to about
  1.4.
- A town tile holds at most one town, at most one fortress, and 4 x 4 village tiles of about 2 km.
- A footprint lies wholly inside its own tile, so settlements of different tiles never overlap.
- A tile has a settlement with a fixed chance: town 0.5, village 0.4, fortress 0.25. A tile with no
  fitting site stays empty.
- A fortress within 600 m of its tile's town is dropped. A village within 500 m of its town tile's
  town or fortress is dropped. Nothing outside the town tile is ever consulted.

### Choosing the site, in two steps

1. **Coarse, no refinement.** Candidate box centres in the middle 60% of the tile: 12 random ones
   and up to 8 points on backbone rivers, joins first. Rank by level ground (fortress: 2 x prominence,
   as in the score), backbone water, coast and river join. Candidates in the sea or in a
   backbone lake are out: water nearness alone would rank the middle of a lake first, and its whole
   box is water. So are, for towns and villages, those on desert or tundra. A village looks at finer
   rivers too, see below.
2. **Fine.** One box around the best centre: 1024 m for towns, 512 m otherwise. Query the refined
   water for that box and score a 32 m grid of points. Only points whose whole footprint disc lies in
   the box can win: the ground beyond it is unknown. For towns that is the inner 20 x 20 of 32 x 32.

A point is eligible when it is above the sea, more than 24 m from lake or river water, its slope on
the grid is at most 8 (town), 12 (village) or 25 degrees (fortress), and at least 70% (fortress 50%)
of its footprint disc is dry and within the slope limit. Its disc must lie in its tile.

**No town and no village stands on desert (ID 6) or tundra (ID 7); a fortress may** (owner's
decision). One named set of biome IDs, `UNSETTLED_BIOMES`, holds both. Such ground counts as not
buildable, so neither the centre nor more than 30% of the disc lies on it: a centre on the narrow
wetland strip of a tundra river is not enough. The biome is that of the land itself, read without
water, rock and snow. Snow hides tundra in biome.png for a season only, and a town on it would stand
on tundra in a summer export.

The 24 m and the exported `fresh_water_m` are metres on the ground, checked in 64 directions around the
best points in turn. The score and joins use carrier metres, as moisture does. The two differ: beside
rivers the carrier is stretched by 1.3 to 1.5 in the median and up to 6 times, and with carrier metres
alone a town stood 13 m from a stream. "Coast" means the sea of water.png, not any ground below sea
level.

A **river join** is where a river ends on the course of another one, or where two end at the start of
the next. It counts within 128 m. Fine tributaries mostly end part-way along a larger river, so looking
only for shared end points, as the prototype did, misses most joins that a person sees.

**Prominence** is the natural height above the mean of the ground 200 m to the four sides, over 5 m and
within -1 and 1, the same in both steps. The prototype looked only 64 m around in the second step.

A fortress that is dropped for its town drops no village itself. The kinds differ only in the constants
of one record per kind; choosing a site is the same code for all three.

| Kind | Score (higher wins; ties by grid order) |
|---|---|
| town, village | 1.5 water nearness + flatness + 0.7 coast + 0.7 river join + buildable share, minus 0.5 wetland, minus 1 snow |
| fortress | 2 prominence + 0.5 each of water nearness, coast, river join, buildable share, minus 1 snow |

Water nearness uses only distances up to 128 m, the context a water query always holds. A wider query
therefore gives the same value: checked on 10 sites. A river mouth is coast plus fresh water. Snow is
always the spring line, so a season never moves a settlement.

Step 1 matters. Random boxes alone left major towns of 4000 km worlds within 128 m of fresh water in
34% to 47% of cases and never at a join. With backbone river points it is 90% to 95%, with 42% to 51%
at a join.

**Villages look at small rivers.** Few 2 km tiles of a large world hold a backbone river. So a village
tile that tries takes one more water query, over the middle 80% of the tile, before its box is chosen.
It gives every river of the tile, and up to 8 points on them, joins first and otherwise in random order,
join the 12 random places. The query stops at the level where cells are smaller than the 1 km² that a
river needs: finer levels only add small lakes. What it returns is an unchanged part of the full query,
and it depends on the tile alone, so every region and order gives the same village. Towns and
fortresses do not use it: their boxes, and with them the overview, stay as they were.

Villages within 128 m of fresh water on the same land tiles (seeds 42 and 7, chance skipped, generator
0.25.0 and 0.26.0), and the
CPU time per tile that the choice of the box adds:

| World | Backbone rivers only | With small rivers | Added per tile |
|---|---|---|---|
| 16 km | 60 of 128 (47%) | 85 of 128 (66%) | 0.1 s |
| 256 km | 52 of 78 (67%) | 71 of 78 (91%) | 0.4 s |
| 4000 km | 26 of 74 (35%) | 37 of 75 (49%) | 0.8 s |
| Earth-sized | 6 of 22 (27%) | 10 of 23 (43%) | 1.4 s |

With the water of 0.24.0, 36 of 75 tiles of 4000 km worlds had dry ground near such a river or lake at
all, so most villages that still stand away from water have none in reach. Also tried then, on 40 or fewer tiles per world and seed:

- The whole tile at full depth: 1.8 s per tile at 256 km, 2.5 s at 4000 km, 6.6 s Earth-sized, for at
  most one more village by water per sample.
- A second box, moved to a river of the first query when the first site is dry: no tile query, but it
  sees only the 512 m box and its margin. As good at 256 km (35 of 40), worse on 16 km (23 of 30 against
  28), 4000 km (25 of 75 against 28) and Earth-sized worlds (8 of 22 against 10).

### Major towns and the overview

Town tiles are grouped into square blocks of `ceil(tiles / 16)` tiles along the long axis of a flat
world, `ceil(tiles / 4)` along a cube-face edge, so at most 16 and 4 blocks. Each block names one town
tile as major, using backbone data only (water, coast within 4 km, river joins, and a seeded
tie-break) and skipping desert and tundra. A major tile skips the 0.5 chance; if no site fits, the
block has none. Its town is computed exactly like any other, so overview and region give the same
position. A region can tell whether a tile is major without looking at any other output.

| World | Major towns | Time to compute them |
|---|---|---|
| 16 km | every town tile (4) | all settlements in 11 to 21 s |
| 256 km | 105 and 168 | 2.5 to 4.5 min |
| 4000 km | 66 and 99 | about 2 min |
| Earth-sized | 84 and 76 | 11 to 13 min |

These are from the prototype. The finished `world-overview --settlements`, seed 42, one process, on a
shared machine with a load of 22 to 25:

| World | Major tiles | Towns | CPU time of the export | Peak memory |
|---|---|---|---|---|
| 256 km | 109 | 109 | 3.3 min | 147 MiB |
| 4000 x 2000 km, wrapped | 62 | 62 | 3.1 min | 123 MiB |
| Earth-sized | 80 | 64 | 9.1 min | 475 MiB |

It was not timed on an idle machine; at this load CPU time itself varies by up to a factor of two. The
refinement of the water takes most of it. The patches a query needs follow from their addresses, so
their terrain is sampled in batches before the first is refined; one call per patch took the
Earth-sized export 26 min of CPU time. What is left is spread over the shapes of small lakes and the
routing of each patch, with no single place to save it.

The cost is one water query per major town. Asking for all boxes in one query did not help.

### How many

| World (land, seed 42) | Towns | Villages | Fortresses |
|---|---|---|---|
| 16 km (80 km²) | 3 | 11 | 1 |
| 256 km (20,000 km²) | 160 | 2,000 | 80 |
| 4000 km (3 million km²) | 24,000 | 300,000 | 12,000 |
| Earth-sized (245 million km²) | 1.9 million | 25 million | 1 million |

The first row was generated; the others follow from the densities. Only major towns are ever listed
for a whole world. The finished code gives 4 towns, 11 to 23 villages and 0 to 2 fortresses on the
16 km worlds of seeds 1, 3, 7 and 42.

### Footprint and files

- Footprint radius: town 200 m (400 pixels across), village 100 m, fortress 50 m.
- The footprint is the disc without water and without ground whose natural 1 m slope exceeds the
  kind's limit.
- **No levelling.** Ten exported sites were 99% to 100% buildable, with a slope under 7 degrees at the
  95th percentile and 2 to 15 m of height difference (one unexported 16 km town had 23 m). Terrain stays
  as it is; a consumer levels under its own buildings.
- `settlements.png`: uint8 mask of the region, 0 none, 1 village, 2 town, 3 fortress.
- `settlements-preview.png`: footprints, disc outlines and centres over relief and water: towns red,
  villages yellow, fortresses violet, and each kind has its own size.
- `settlements.json`: every settlement whose footprint disc touches the region, sorted by ID:

| Field | Meaning |
|---|---|
| `id` | `<kind>:<face>:<column>:<row>` of its own tile, for example `town:flat:3:5`; never a list position |
| `kind` | `town`, `village`, `fortress` |
| `major` | true for major towns |
| `world` | `x_m`, `y_m` on flat worlds, `lon`, `lat` on spheres |
| `x`, `y` | integer pixel of the centre in this export; may lie outside a region |
| `radius_m` | footprint radius |
| `ground_m` | exported height at the centre pixel; null when the centre is outside the export, so it is the one field besides `x`, `y` that differs between regions |
| `coast`, `fresh_water_m` | coast within 256 m; distance to lake or river water, capped at 128 |

- `world-overview --settlements` publishes its own variant, `overview-settlements/`, with the major
  towns in JSON and a preview with markers on the spring biome map. No overview mask: a footprint is far
  smaller than a pixel. It cannot be combined with `--biomes` or `--water major`: the preview shows both,
  and a combined variant would need a directory per season for the same towns.
- Overview records have the fields of region records. `x` and `y` are overview pixels and `ground_m` is
  null: the overview sample can lie kilometres from the town.
- One process, one town after another. Progress goes to standard error, so standard output stays JSON.

### What roads and borders get

- Stable IDs and world positions that do not depend on the export.
- The tile in the ID: a road builder can list the neighbours of any town or village from the lattice
  alone, and connect villages to towns inside one town tile without a world-wide pass.
- Major towns: a complete, bounded list for long-distance roads and for capitals.
- The footprint mask, so roads can end at a settlement and avoid cutting through it.

### Code and streams

- Pure `settlements.py`: arrays and seeded generators in, records and masks out. It reuses
  `FreshWater`, natural terrain, `moisture_at` and `snow_at`.
- Streams `settlements.majors`, `settlements.towns`, `settlements.villages` and
  `settlements.fortresses`, each extended with the tile address. Villages never change towns.
- Densities, radii, limits and weights are versioned constants recorded in metadata, not part of
  `world.json`. No count or spacing flags.

## Risks / Trade-offs

- [Region cost] All three kinds, a 1024 m region, best of three runs on a machine with a load of about
  20: 1.2 to 1.5 times the CPU time of the region without the switch on 16 km and 256 km (six regions,
  1.3 to 3.3 s more), 1.5 and 1.7 times Earth-sized (14 and 30 s more). Peak memory grows by 30 to
  45 MiB. A 512 m box costs about 0.5 s of refining water, a 1024 m box 1.2 s, everything else about
  0.1 s. So a box is searched only when its footprint could reach the region, or when it is the box of a
  town or fortress that could drop a settlement found that way. A box inside the region reuses the
  region's query, which gives the same site. Boxes across or beyond the edge take their own query.
  The tile query of the villages came later. Old and new code side by side, 29 regions of 1024 m at
  random land places on a loaded machine: 0.95, 1.04, 0.98 and 0.99 times the CPU time on 16 km, 256 km,
  4000 km and Earth-sized worlds, which is within the noise. A region touches at most four village tiles,
  so it adds at most about 6 s to an Earth-sized region of about 40 s.
- [Empty tiles] 13 of 167 sampled land tiles had no fitting site for a town (generator 0.24.0, seeds 42
  and 7, chance skipped): none of 3 at 16 km, 2 of 80 at 256 km, 3 of 60 at 4000 km, 8 of 24 Earth-sized.
  In 11 of them every candidate box was ruled out from backbone data. On the same worlds 12 of 220
  village tiles and 11 of 167 fortress tiles were empty.
- [Villages often lie away from water] On 4000 km and Earth-sized worlds about half of the villages still
  stand more than 128 m from fresh water, mostly because their tile has none in reach. Small lakes that
  only the finest levels add are not looked for.
- [Oases] Because 70% of the disc must be off the desert, only a green strip wide enough for that gets a
  town. On an Earth-sized world (seed 42) 4 of 12 tiles with desert in the middle had a fitting site,
  against 13 of 16 with grassland or forest there.
- [Earth overview takes about 9 minutes under load] Opt-in, computed once per published variant.
- [Fortresses have little high ground] On smooth terrain they stand -0.2 to 2.7 m above their
  surroundings, 1.2 to 1.6 m in the median, on worlds of 256 km and more. Accepted;
  terrain is not changed here.
- [Densities and weights are first guesses] Review them on the reference maps with the owner.
- [Major towns are spread evenly] One per block gives a slightly regular pattern on open land.
- [Prototype differs] It used plain cube coordinates on spheres and rounded the block size (153
  blocks on 4000 km instead of at most 128). Counts and times will shift somewhat.
- [Not measured] Tile sizes other than 8 km and 2 km.

## Migration Plan

Additive and opt-in. Town positions, including the major rule, are final from the first slice.
Changes to placement after release follow the generator version rule. Rollback removes the switch and
`settlements.py`.

## Rejected Alternatives

- A world-wide list on the backbone: see above.
- Tiles taken from the water refinement tree: their size differs by world, so density would too.
- Requested counts with greedy spacing: needs every candidate of the world at once.
- A coarse position on the overview and an exact one in regions: one settlement, two places.
- Flattening the terrain: changes existing height bytes for little gain.

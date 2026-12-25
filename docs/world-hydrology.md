# World hydrology implementation status

Worlds created with `--hydrology hierarchical` have a persistent water network, and their overview
and regional terrain are conditioned to it. The overview can optionally show major water and
regions export detailed water. Water has [natural shapes](#natural-shapes). None of this changes
worlds without hydrology or standalone maps. The rules are in the
[world hydrology specification](../openspec/specs/world-hydrology/spec.md).

## Coarse relief

Hydrology-enabled worlds (generator 0.9.0) do not route water over the six-wave field of other
worlds. They use octaves of smooth coordinate-keyed value noise from the independent
`world.water.backbone` stream, so drainage converges into networks:

- `region` and `world`: the sea datum plus 2% of the height range, plus relief of amplitude 0.25
  with 2, 4, 8, 16 and 32 lattice cells across the long flat axis or a cube-face edge;
- `island`, `continent`, `peninsula`: the landform envelope plus relief of amplitude 0.18
  (peninsula 0.12) with 4, 8, 16 and 32 cells;
- each octave has 0.6 times the weight of the one before.

The enabled peninsula also widens its landform, or it would be almost all sea. On `island` and
`peninsula` the relief fades out where the landform signal is far below sea level (`sea_signal`),
so it cannot carry land to an edge that the shape keeps as sea: every edge of a flat island, and
every edge but the western one of a flat peninsula. A continent makes no such promise. The constants
are part of the saved definition. Worlds without hydrology keep the six-wave field.

## Major-water overview

`world-overview --water none|major`, or `write_overview(..., water=...)`. `none` is the default and
keeps `overview/` (coverage ID `overview`). `major` publishes `overview-major/` under its own ID
with the same `heightmap.png` bytes, `water.png`, `water.json`, `water-preview.png`,
`metadata.json` and `README.md`. It never rewrites the other variant, regions or `world.json`.
`major` on a world without hydrology, `detailed`, `exact` and unknown values are rejected before
generation. `world-select` needs no image and behaves the same with either variant.

Selection uses the saved thresholds on backbone features only: every modelled sea and lakes by
`major_lake_area_m2` (1 km²) with the area of their saved outline, which is also the `area_m2` they
are recorded with; the drawn, displaced outline encloses a somewhat different area (0.83 to 1.08
times it for 37 listed lakes). Rivers and wide world outlets are selected relative to the world, in
mean backbone cell areas:

- a river drains at least `major_river_cells` (8) cells and at least `min_river_area_m2`,
- and its system drains at least `major_system_cells` (24) cells where it ends;
- reaches draining at least `main_stem_cells / major_river_cells` (6) times the river threshold,
  which is 48 cells on large worlds, are two pixels wide, never over sea or lake.

On small worlds `min_river_area_m2` is more than 8 cells. It then sets the river threshold and the
main stem threshold stays 6 times it. The system threshold stays 24 cells, or the river threshold
if that is more.

`water.json` and the metadata record these counts and the areas in m² they resolve to. They only
change the picture, never the terrain. `water.png` samples physical sea and lake footprints at pixel centres (sea over
lake over river), then draws each river as an 8-connected line at least one pixel wide, across the
wrapped join, the longitude seam and the poles. A sea or selected lake marks at least one pixel per
backbone node, and a lake's nodes are joined along its drainage links, so a narrow lake does not
break a river path. A river passing through a lake that is filtered out is carried through it.

An export is staged and then renamed into place before it is indexed. A process killed between
those two steps leaves a directory that `coverage.json` does not list; delete it by hand and retry.

`water.json` is compact canonical JSON in world coordinates (metres, or longitude/latitude degrees):
feature IDs, kinds, upstream and downstream IDs, lake outlet IDs, sea and lake polygons, river lines
with a surface elevation at every line point, modelled width and estimated drainage area. A
reference to a filtered feature is listed under `omitted_upstream_ids`, `omitted_downstream_ids` or
`omitted_outlet_id`. Filtered water is counted in `omitted_by_presentation`; it remains part of the
model.

The geometry is the displaced geometry of [Natural shapes](#natural-shapes), so it lies where the
regional rasters put the water. A sea or lake is a list of outline rings read with the even-odd
rule: a ring inside another one bounds a hole. Lines and rings are densified until they are within
`geometry_tolerance_m` (a quarter of an overview pixel, about 10 km on an Earth-sized world and
8 m on a 16 km one) of the water they outline. `wrap_rule` says how coordinates wrap. On a wrapped
flat world x is continuous along a ring or line and can leave the world; reduce it modulo the width.
On a sphere longitude stays in [-180, 180) and jumps at the antimeridian; take the short arc. An
export whose geometry would exceed 1,048,576 vertices fails. The format name is
`major-water-overview-v2`.

Known limits. The numbers were measured with default settings and seeds 42, 7, 1 and 2:

- Rivers still follow the four-way backbone underneath, though much less visibly since generator
  0.12.0: about 33% of river length on an Earth-sized overview and 28 to 30% on flat worlds runs
  within 10 degrees of a grid axis, against 22% for courses without a preferred direction (52% and
  39% in 0.10.0). About a quarter of the joins, measured one cell up each river, still meet at 75 to
  105 degrees, two side rivers entering
  one cell from opposite sides still form a T, and even slopes can carry parallel rivers a few cells
  apart. Two rivers still cross like roads where three enter one cell: because they have no other
  way down, mostly on valley floors, or because every way down already has two rivers. That is 0.5% of the river cells on Earth-sized worlds and 0.4% on flat ones of 256 and
  4,000 km (3.5% and 3.2% in 0.24.0; seeds 1 to 4, 7 and 42).
- Seen at 1 m, a river can still run almost straight for some hundred metres. The longest piece within
  3 m of a line is 310 to 470 m long in half of the 2 km windows sampled in 256 km, 4,000 km and
  Earth-sized worlds, and 670 m at most (360 to 515 m and 920 m in 0.25.0). Rivers under 4 m wide turn
  by more than 70 degrees once in 30 to 100 km, where no curve fitted (once in 4 to 9 km in 0.25.0).
- There are about as many new lakes as before rivers became curves in 0.37.0: 153, 345 and 295 in 72
  random windows of 2 km on flat worlds of 64, 256 and 4,000 km (seeds 1 to 6), against 157, 368 and 269
  in 0.36.0. The 3 m rule for lakes without a stream holds the number there (see
  [refinement](#canonical-refinement-and-shared-geometry)). Without it seeds 1 to 3 had 110, 314 and
  412 lakes instead of 90, 192 and 163 in 0.39.0. Earth-sized worlds still have fewer: 132 in 36 windows (seeds
  42, 7 and 1), against 190 in 0.36.0 and 127 in 0.37.0.
- New small lakes are fairly round, and some have a long, almost straight side.
- A lake shore never rises at an overview anchor, so an anchor on a raised bank or near the shore of
  a backbone lake is a pit about 1 m in radius.
- Small worlds have no new lakes, only those of the backbone. Whole flat worlds of 4, 8 and 16 km with
  default settings had none, in 0.14.0 either: at 4 km the backbone is already the finest level, and at
  8 and 16 km overview anchors are 16 and 31 m apart, too close for a lake of 4,096 m² between them. Worlds of 4 and 8 km made
  from Python with a `backbone_resolution` of 16 or 32 had them up to 0.14.0 and lost them all: a lake
  covers about a quarter of its cells, and the few depressions wide enough for that had an outflow
  that could not join any river of their patch (all 30 cases checked).
- Large worlds have fewer new lakes than in 0.14.0, and less lake area. In the same random windows
  256 km worlds went from 63 lakes on 2.82 km² to 58 on 1.06 in 0.15.0, and 4,000 km worlds from 83 on
  34.2 km² to 65 on 13.5. Levels that follow the ground leave 35 on 0.72 km² and 37 on 11.5,
  because a cell outlet that stood too high no longer turns the land behind it into a depression.
- Finer rivers follow the ground, but never below the backbone water they drain to, which does not
  change. In 59 fixed regions 10% of the samples 3 to 6 m from a river lie more than 1 m below it (27%
  in 0.15.0). In 57 regions around rivers that 0.15.0 added it is 38% (58%), and the worst is
  still 6.1 m: there, inherited water sets the level for 81% of these samples, and for 99% of those
  above 3 m. The rest is relief between the sampled points.
- New lakes in large worlds still stand on low mounds. The median ground 128 m from the shore is 0.5 to
  0.8 m below the lake in half of them. Where backbone water stands well above the ground nearby, the
  lakes beside it look like cones. They are left out where that ground is more than 3.5 m below them:
  13 of 166 lakes in the windows above on worlds of 64 km, 10 of 355 at 256 km, 4 of 299 at 4,000 km and
  none of 480 on Earth-sized worlds (72 windows, seeds 42, 7 and 1). Such lakes stand together, so a
  place can lose most of its lakes: 29 of 33 near the worst place seen (seed 7, 4,000 km, x 1979483,
  y 3180539), where the highest stood 8 m above the ground.
- Regional erosion from a strength of about 0.1 on small worlds (16 km) still prints the overview
  anchors as a dot pattern, faint at first and clear at 0.2. Without erosion, or at its default
  strength of 0.02, none shows. The same holds for worlds without hydrology.
- A 16 km world has little fine relief since the anchor pattern was removed, because most of it was
  that pattern: the detail has a standard deviation of 0.16 m (1.07 m before) and the median dry slope
  is 2.6 degrees (5.2 before).
- At high latitudes of an Earth-sized equirectangular overview, river courses look zigzagged and
  stretched east to west: the projection widens them.
- Lake shores come from the coarse cells, so large lakes are smooth blobs without small bays or
  islands. Widths and bank spans are measured before displacement and vary with it.
- A depression too shallow to be a lake is cut through, not crossed on its fill: river surfaces
  follow the ground downstream, except from a lake to the sill that holds it. At backbone cell
  centres the cut is shallower than the lake depth, unless the depression is smaller than the
  minimum lake area; that happens only on worlds of about 1 km. A river can still stand above the
  ground where the lake or sea ahead holds it, where a side depression drains through the sill of a
  lake, or where the relief dips between two backbone cells: along shown rivers 7–19% of samples lie
  more than 1 m above the coarse ground (99th percentile 3–6 m, at most 14 m), and the cut there
  reaches 8.8 m. These are seeds 42, 7, 1 and 2 on Earth-sized, 4,000 km, 256 km and 16 km worlds.
- In 1 m regions of the same worlds (seeds 42 and 7, ten random windows along shown rivers each)
  0.5–46% of the water pixels bordering dry ground stand more than 1 m above it, at most 9.4 m. In
  the windows around the worst backbone points the step reaches 10.2 m. This was measured before
  finer water followed the ground.
- Where overview pixels are 3.5 m or less apart (worlds up to about 1.8 km at the default
  resolution) there is no finer water at all, see [Overview anchors](#overview-anchors).
- Small islands and peninsulas carry only a few short river systems (4–10 on a 16 or 256 km
  island).
- For seeds 42 and 7 the Earth-sized `water.json` is 1 to 2 MB and the 4,000 km flat examples
  under 1 MB.

## Regional biome layers

`make region-export PROJECT=path ARGS="--x 0 --y 0 --biomes"`, or `write_region(..., biomes=True)`,
adds `slope.png` to a region of an enabled world (worlds without hydrology are rejected before any
write). It is `round(degrees / 90 * 255)` of the exported heightmap, from central differences one
metre apart. The ring of samples around the region is evaluated in the same pass as the region, from
the same water query, and counts against no sample budget; it changes no other raster and not
`water.json`.

`moisture.png` is `round(moisture * 255)`, with
`moisture = clip(climate + 0.4 * w - 0.5 * (dryness - mean) + band, 0, 1)`, where
`w = min(1, max(0, 1 + n)) * max(0, 1 - d / 128 m) ** (2 ** (1 - n))` off the water and 1 on it,
`mean` is the world's area-weighted mean dryness over land. It is an artistic proxy, not a
climate simulation, and depends on the world and the position only.

- `climate` is 0.5 plus seven octaves of 3D gradient noise from the stream `world.biomes.moisture`,
  sampled at carrier points: lattice spacings of 1/4 and 1/16 of the world's long axis (or cube-face
  edge) with weights 0.50 and 0.40, then 4096, 512, 128, 32 and 8 m with weights 0.04, 0.07, 0.04,
  0.015 and 0.005. Flat worlds lie on a plane, wrapped worlds on a cylinder and spheres on their
  surface; each octave is turned out of the map's axes. The short octaves roughen the edges of
  patches at one metre. Samples kilometres apart see them as a little grain, so together they weigh
  0.17.
- All biome noise (climate, wetland width, snow and band offsets) is gradient noise: every lattice
  corner holds a random slope, not a value. Level lines of value noise run along their lattice twice
  as often as across it, so biomes got straight edges and square corners. The slopes are scaled to
  the spread of value noise, and the rare values beyond -1 to 1 are clipped. Its lattice is 1.5
  times the spacings listed here, which gives patches as large as value noise drew at those spacings.
- `d` is the carrier distance to the nearest lake polygon or river course, less half the modelled
  width. The sea is not fresh water: a course ends at the shore, although its geometry runs on
  beneath the sea to the node it drains to. Water finer than the backbone counts with
  `min(anchor_distance_m, 1)`, so overview anchors depend on backbone water alone. The 128 m reach
  is the context the regional water query already has.
- `n` is the noise of the wetland width at the same position, see below. Below 0 it weakens what
  water adds, down to nothing at -1; above 0 it lets it reach further. At `n = 0`, `w` is
  `max(0, 1 - d / 128 m) ** 2`. So a riverside wood in dry land widens, narrows and breaks off, and
  goes where the wetland goes. Beyond 128 m `w` is 0 and moisture is what it is without water.

- `dryness` is one field per world on the water backbone, built from its sea cells and cell heights
  (heights below the sea count as sea level). A shortest way runs from the sea cells over land through
  the eight neighbours of each cell. A step costs the distance between cell centres plus 16,000 km
  times the height climbed as a share of the height range; only climbing costs. Then
  `dryness = min(1, cost / 3500 km) * min(1, longest / 4000 km)`, `longest` being the longer side of
  a flat world or a sphere's circumference. Cell values are averaged at shared corners and read
  bilinearly at the carrier position, so wrap joins and cube edges are continuous. A world without
  sea has none. Lakes are not sea. It is not wind or rain: a mountain has no wet and no dry side.
- Taking `dryness - mean` moves forest from the interiors to the coasts instead of removing it. The
  share of forest changes by 0.5 to 6 percent of the land on 4000 km and Earth-sized worlds. The wetland
  width still follows `climate` alone.
- `band` is 0 on flat and wrapped worlds. On spheres it depends on the band value
  `t = abs(latitude) + offset` in degrees, is linear between these points and constant beyond:

  | t | 0 | 10 | 25 | 40 | 50 | 65 |
  | --- | --- | --- | --- | --- | --- | --- |
  | band | 0.22 | 0.15 | -0.20 | 0 | 0.08 | 0 |

  `offset` is noise of the same make as the snow offset (below), from its own stream
  `world.biomes.bands`, within 8 degrees; height plays no part. `band` reads its four coarsest
  octaves only, the finer ones would move moisture by under 0.001.

`biome.png` holds one ID per pixel, first match wins:

| ID | Biome | Rule |
| --- | --- | --- |
| 0 | water | the physical water category of `water.png` is not dry, exported or not |
| 4 | rock | natural slope of 7 degrees or more, measured over 16 m |
| 5 | snow | spheres only: absolute latitude of at least the season's snow line plus the offset |
| 3 | wetland | moisture 0.6 or more, within the wetland width of lake or river water, natural slope 10 or less (rock, from 7, wins first) |
| 7 | tundra | spheres only: absolute latitude plus the band offset of at least 56 degrees |
| 2 | forest | moisture 0.6 or more |
| 6 | desert | spheres only: moisture below 0.3 and band value below 45 degrees |
| 8 | savanna | spheres only: band value below 30 degrees |
| 9 | steppe | moisture below 0.42 |
| 1 | grassland | everything else |

- Natural slope is that of relief and detail before erosion and water carving, so carved banks are
  not rock. Unlike `slope.png` it compares heights 8 m to each side (16 m apart): over one metre the
  fine detail alone would decide, and rock would be scattered dashes. A region generates 8 m of
  margin for it.
- The snow offset is gradient noise on carrier directions from the stream `world.biomes.snow`. Octaves
  are a quarter apart in height and lattice spacing, the spacing being 1.8 times the height as
  an arc, down to 7 m; together they stay within 10 degrees. Noise is evaluated only that close to the
  line.
- Tundra starts where the band value `t` (above, here with all octaves) reaches 56 degrees, so its
  edge lies between 48 and 64 degrees. It has no season: snow moves over it, and the land a season
  uncovers beyond the line is tundra unless it is rock or wetland.
- Desert ends where `t` reaches 45 degrees, so a belt of steppe or grassland lies between desert and
  tundra.
  Dry interiors below that line are desert at any latitude, not only near 25 degrees, and on some
  worlds they are most of it. Desert does not move with the season.
- Savanna, steppe and grassland are the land that no other rule takes. Savanna lies between desert and
  forest and ends where `t` reaches 30 degrees. Flat and wrapped worlds have no latitude, so their dry
  open land is steppe. None of the three moves with the season.
- The snow lines are 66.5 degrees north and south in spring and autumn, 76.5 north and 56.5 south in
  summer, 56.5 north and 76.5 south in winter (`--season`, northern names, spring by default). The
  offset is read where the edge lies in spring, so a season moves the same edge. A season changes
  snow only. It is recorded as `season` in metadata.
- `biome-preview.png` colours the IDs under a light hillshade fixed in metres, so neighbouring
  regions match. Water is not shaded.

- The wetland width is `clamp(32 m + 200 m * (climate - 0.6), 0, 64 m) * (1 + noise)`, at most
  128 m: wetland is ground closer to lake or river water than that. The noise is gradient noise of 96, 40, 16 and 6 m (weights 0.9,
  0.6, 0.4 and 0.2) from the stream `world.biomes.wetland`; it widens the strip in places and breaks
  it off in others. The same value shapes what water adds to moisture.

Known limit: today's terrain is gentle. On overviews of 16 km worlds rock covers 0.05 to 0.34
percent of the dry land (seeds 42, 7 and 1), up to 8 percent of a single 1 km region. It was not
found on 256 km, 4000 km and Earth-sized worlds.

## Biome overview

`make world-overview PROJECT=path ARGS="--biomes"` publishes `overview-biomes-spring/`, or with
`--season` `overview-biomes-<season>/`: the rules of
[regional biome layers](#regional-biome-layers) at the pixel centres of the overview. It rewrites no
other export and cannot be combined with `--water major`. It reads the carrier points and water
categories of the overview's own heights, so no water is sampled twice for the data.

- A region pixel whose centre is exactly an anchor has the same height, water, moisture and biome. On
  default flat sizes anchors are whole metres and region pixel centres are half metres, so the
  nearest region pixel is 0.7 m away.
- Water is backbone water only. Natural slope takes its neighbours 8 m away on the world lattice; on
  a sphere they lie east and north, as in a region anchored at the sample. A region anchored elsewhere
  measures along its own grid, which can decide a sample close to 7 degrees differently.
- `biome.png` holds every sample. `biome-preview.png` is presentation only: it draws the symbols of
  major water, shades relief per pixel and, where samples are more than 128 m apart, replaces open
  land, forest, wetland and tundra by the 3 x 3 majority among forest with wetland and each other
  kind, and lone water samples by the land around them.

Known limits: wetland is narrower than a pixel on worlds above 128 m per pixel, so it barely shows
there. On overviews of seeds 42 and 7 forest covers 25 to 33 percent of the land of bounded flat
and Earth-sized worlds, and 35 to 53 percent of wrapped ones; on flat worlds the rest is mostly
grassland and steppe. Rock shows on overviews of 16 km worlds only. Dryness is visible from about a thousand
kilometres: on 256 km and 16 km worlds it moves moisture by at most 5 of 255. Its shape is only as
fine as the backbone (about 200 km on an Earth-sized world, 62 km on 4000 km), and ground 90 m above
the sea of a 400 m height range is already fully dry, also near a coast. The snow edge stays within
10 degrees of its season's line. Seasons are a fixed shift of 10 degrees: nothing melts gradually,
water never freezes, the sea is never white and vegetation does not change.

On Earth-sized worlds of seeds 42 and 7 desert covers 22.6 and 22.8 percent of the land and tundra 7.3
and 6.2. Dryness weighs as much as latitude: about three quarters of that desert would be there without
the moisture that latitude adds or takes. The band constants were picked on these two worlds only.

## Regional settlements

`make region-export PROJECT=path ARGS="--x 0 --y 0 --settlements"`, or
`write_region(..., settlements=True)`, adds `settlements.json`, `settlements.png` and
`settlements-preview.png` to a region of an enabled world: its towns, villages and fortresses. The
switch changes no other raster and not `water.json`; without it no file changes.

| | Town | Village | Fortress |
|---|---|---|---|
| tile | about 8 km | 4 x 4 in a town tile, about 2 km | the town tile |
| chance that a tile tries | 0.5, major tiles always | 0.4 | 0.25 |
| radius of the footprint disc | 200 m | 100 m | 50 m |
| steepest ground | 8 degrees | 12 degrees | 25 degrees |
| least share of the disc that fits | 70% | 70% | 50% |
| box searched | 1024 m | 512 m | 512 m |
| desert and tundra | no | no | yes |
| dropped when nearer than | - | 500 m to the town or fortress | 600 m to the town |

**Tiles.** A flat world has `round(width / 8 km)` by `round(height / 8 km)` equal town tiles, at least
one each way, and they wrap where the world wraps. A sphere has `round(face edge / 8 km)` town tiles
along each cube-face edge at equal angles, which keeps the largest tile within 1.42 times the area of
the smallest. A tile holds at most one settlement of its kind, whose disc lies inside the tile. Only the
town and fortress of its own town tile can drop a settlement, so nothing beyond that tile matters and no
two discs overlap. A dropped fortress drops no village. The ID names the kind and its tile:
`town:<face>:<column>:<row>`, for example `town:flat:3:5`; villages count village tiles.

**Major towns.** Town tiles are grouped into square blocks, at most 16 along the long axis of a flat
world and 4 along a cube-face edge. Each block names one major tile, which always tries. It is chosen
from backbone data alone: nearness to water, coast within 4 km, river joins and a seeded tie-break,
among 48 random tiles and up to 24 tiles with a point on a backbone river.

**The site.** Two steps:

1. Up to 20 places in the middle 60% of the tile (12 random, up to 8 on backbone rivers, joins first)
   are ranked by backbone water, coast, river join and level ground, for a fortress high ground. Places
   in the sea or in a backbone lake are left out, and for towns and villages those on desert or tundra.
   A village looks at finer rivers too: one query of its tile gives all of them, and its up to 8 river
   places are drawn from points every 200 m on the rivers in the middle 80% of the tile, joins first.
   Places in the lakes of that query are left out as well.
2. The refined water of the box around the best one is needed, and a 32 m grid of points is scored.
   Towns and villages: 1.5 * water nearness + flatness + 0.7 * coast + 0.7 * river join + buildable
   share of the disc - 0.5 on wetland - 1 on snow. Fortresses: 2 * prominence + 0.5 each for water
   nearness, coast, river join and buildable share - 1 on snow. The first point in grid order wins a tie.

A point fits when its natural height is above the sea, it is more than 24 m from lake or river water,
its slope on the grid is within the limit, and enough of its disc is dry, within that slope and, for
towns and villages, neither desert nor tundra. The biome is that of the land without snow, so a season
moves nothing. Only points whose disc lies inside the box count. If none fits, the tile stays empty; no
other box is tried.

- Prominence is the natural height above the mean of the ground 200 m to the four sides, over 5 m and
  within -1 and 1. The land is smooth: 79 fortresses of two 256 km worlds stand 0.2 to 2.4 m
  above that mean.
- The 24 m and `fresh_water_m` are metres on the ground, looked up in 64 directions. The score uses
  carrier metres, as moisture does. Water and joins count up to 128 m only: that much context every
  water query holds, so a wider query chooses the same site.
- A join is where a river ends on the course of another, or where two end at the start of the next.
- Random numbers come from the streams `settlements.majors`, `settlements.towns`,
  `settlements.villages` and `settlements.fortresses`, each extended with the block or tile address.
  Villages and fortresses therefore change no town, and villages change no fortress.
- `settlements.png` holds the pixels of a disc that are dry in `water.png` and whose natural slope over
  one metre is within the limit of the kind. All constants are in `metadata.json`.
- On a sphere the disc is measured on the ground, so it can be up to 1% off a circle in pixels.

That query stops early. A river needs 1 km² of land, so cells smaller than that begin none, and finer
levels add small lakes only. The query needs no more than the tile, so every region gets the same places.

Cost: nearly all of it is refining water for the boxes and the village tiles. Every village tile that
tries and touches the region needs its tile query, 0.4 s of CPU time at 256 km to 1.4 s Earth-sized.
A box is searched when its footprint could show in the region. The box of a town or fortress is also
searched when it could drop a settlement found that way, even if it cannot show itself. A box that lies
in the region reuses the region's own water. What remains are boxes across or just beyond the edge of
the region, at most a few whatever its size.

## Settlement overview

`make world-overview PROJECT=path ARGS="--settlements"`, or `write_settlement_overview(...)`,
publishes `overview-settlements/` (coverage ID `overview-settlements`) with the town of every major
tile that has a fitting site. It rewrites no other export.

- A town is found by the code that regions use, from its own tile. A region around a listed position
  therefore gives the same ID, position, `coast` and `fresh_water_m`, in either export order.
- `x` and `y` are the overview pixel that holds the centre. `ground_m` is null: a sample may lie
  kilometres from the town, even in the sea.
- There is no mask, because a footprint is far smaller than a pixel. `settlements-preview.png` has the
  size of `heightmap.png` and draws a marker of about 9 pixels on every town over the spring biome
  preview. The white dot in its middle is the listed pixel. Dots are drawn last, so towns whose
  markers overlap can still be counted. Markers go round the join of wrapped worlds and spheres.
- At most one town per block bounds the list: 256 on a flat world, 96 on a sphere.

Cost: one water query of a 1024 m box per town, one after another in one process. The command says how
many tiles it will search before the first and reports about every tenth of them on standard error.

## Regional roads

`make region-export PROJECT=path ARGS="--x 0 --y 0 --settlements --roads"`, or
`write_region(..., settlements=True, roads=True)`, adds `roads.json`, `roads.png` and
`roads-preview.png` to a region: the roads between the towns of neighbouring town tiles, the lanes to
villages, and their bridges and fords. The switch
changes `metadata.json` and the guide, no other file.

**Nodes and pairs.** Every town tile with dry ground has a node: the middle of the box in which its town
is searched, whether the tile tries or not, moved up to 6 cells off backbone water. Where all candidate
places lie in desert or tundra the best of those is taken: roads cross them. Two of the 8 neighbours are
joined unless a third tile next to both has a node nearer to each of them than they are to each other,
with straight lines to both that touch no sea and no backbone lake. Tiles go on over a wrap join and over
the edges of a cube face; at a cube corner three tiles meet and one neighbour is missing.

**The way.** The cheapest way between the two nodes is searched on cells of about 64 m, in the box around
them with 2000 m more on every side, but not outside the two tiles (four for diagonal neighbours). A move goes in one of 16 directions. A metre costs
`max(1 + 0.9 * noise(600 m) + 0.45 * noise(230 m), 0.2) + (slope / 6 degrees)^2`, 6 more beside backbone
water and 2 more next to closed cells. Closed are sea, backbone lakes and slopes over 30 degrees. No way
means no road.

- The cells are not square: noise of 1000, 300 and 110 m bends them, so a way straight across cells is a
  curve on the ground, and what is closed is judged at the bent place.
- The way is rounded along its length by a Gaussian of 64 m, in steps of 8 m that start at every cell, so
  roads that follow the same cells are the same line.
- The noise comes from the stream `roads.wander`. All constants are in `metadata.json`.

**Ends.** Within 768 m of a node a road leaves its way:

- With a town it takes the cheapest way to the centre on cells of 16 m and ends at the edge of the
  footprint. If no way leads there it ends at the node.
- Without a town the two roads that lie most straight ahead of each other are led past the node as one,
  and the others join it. A single road, or roads that all come from one side, end at the node.
- In both cases the roads are led in one after the other, in a fixed order, and ground that already has
  one costs half: they run together instead of side by side.

Nothing of this shows further than 1024 m from the node, so only regions nearer than that look for the
town. A region needs the nodes around its tiles and the ways whose box comes near it, whatever the size of
the world.

**Fine water.** The search between the towns knows only backbone water. The drawn line is then looked at
every 0.5 m against the water the region paints, 4 m to both sides. Each stretch that touches water is led
anew, from 64 m before it to 64 m after it; stretches less than 192 m apart are one.

- The cheapest way is searched on bent cells of about 8 m, up to 300 m around, where all water is closed.
- The only ways over are straight decks square to a river's own course, at places at most 6 m apart
  on the ground. They are counted along the river from its start, not from the road. Every fourth is preferred and the others
  cost as much as 30 m more, so roads near each other share one or cross well apart. A deck rests 3 m on
  both banks, is at most 100 m long, and keeps 20 m off a place where rivers join.
- A deck costs as much as 60 m of level road (a ford 15 m) and 7 m for each metre of water, so a road goes
  some way round for a narrow place. A river up to 2 m wide has a ford, any other a bridge.
- Where the line of a road meets a river less than 120 m from its source, the way is searched once more
  with 10 more for each metre across the 120 m of ground upstream of the source, so that a ford costs
  less than the way round the source. The road takes this second way only if it is not the longer one.
- The new line is looked at every 0.5 m. If it is in water beside its decks, as where a second brook runs
  close to a ford, those decks are left out, or the cells there closed, and the way is searched again.
  Where no way is free of water, the one with the least of it is kept. Water in the first or last 8 m of
  a road is left out with that end.
- Where the new line crosses itself or the road before or after it, the loop is cut off there and the
  bend rounded.
- Lakes and the sea are never crossed. Where no way is found the road has a gap: its line is split there
  and `gaps` holds the place, in world coordinates.

A region leads every stretch whose search can reach it: the box around that part of the road and 400 m more.
A long stretch reaches far, so a way round can show in a region where the road itself is over a kilometre off.
To find them without a look at all water, each part of a road is first taken as wet: where even that could not
reach the region, the water is not asked for. Each stretch is followed to its end, so every region finds the same.

**Lanes.** A town tile holds 16 village tiles. In each the cheapest way is searched on the 64 m cells of
the town tile, from the middle of the box in which the village is searched to the nearest cell with a road;
in a tile without roads, to its node. The village tiles come in the order of their distance from the node,
and one that meets an earlier lane goes on as that does, over the same bridges. Within 1280 m of the node
they are led to the town, where they end at the edge of the footprint, or to the roads as they run there.
Whether a tile has a village is asked only near the region: the way of one without a village still counts
for the others, but no lane is drawn.

- Within 1280 m of the node a lane is only led over ground with a dry way to a road or to the node.
- A village is joined to its way, or to a road that is reached before it, by a short search. Its lane
  starts at the edge of the footprint.
- A lane bends into the road in the direction of the smaller turn. If water then keeps it from the road, or
  gives it a second crossing within 300 m of the road's own, it takes the other side where that is better.
  Where it comes within 15 m of the road or of an earlier lane for more than 8 points (64 m) it ends there
  and becomes one with it.
- Lanes are led over fine water like roads.

**Files.** `roads.png` marks the dry pixels whose centre lies within 2.5 m of a road or 1.5 m of a lane, and
all pixels of the decks. A deck that several roads use is one record with all their ids; its own id is its
centre in the world to 1 m. Positions are metres from the top
left corner of the export, so a pixel is their whole part.

**Major roads.** A region follows the lines of [major roads](#major-roads):

- The line is followed from town tile to town tile. A tile that it only clips (less than a fifth of a
  tile's side) is passed by, and a tile that it leaves and enters again counts once. Tiles in a row are
  always joined, by a road of class `major`, 7 m wide. The way of such a pair may go 6 km beyond its nodes,
  not 2 km.
- A tile whose town box lies within 1024 m of the line keeps its node, so the major road leads into the
  town. In any other tile that the line crosses the node is a dry cell on the line, near the middle of
  its stretch there. Major tiles keep their node.
- A town that is then far from its node gets a road of its own, `road:<tile>`, led like a lane before all
  lanes. It has class `road` and ends at the nearest road of the tile.
- Without a town the two major roads that lie most straight ahead run through the node as one.
- Roads that touch no such tile, nor a neighbour of one, are the same as without major roads.

The way between two nodes is still searched on 64 m cells, so a major road does not lie exactly on the
drawn line. On 256 km (seed 7) a node lies 28 m from the line in the median and 1047 m at most; a sample
of 41 roads runs about 480 m from it, 2.9 km at the farthest point. Where fine water leaves no dry way
between two tiles the road is missing there, as for town roads: 3 of the 447 pairs of that world.

## Major roads

`make world-overview PROJECT=path ARGS="--roads"`, or `write_road_overview(...)`, publishes
`overview-roads/`: `roads.png` (3 on every pixel a major road passes through, else 0), `roads.json` and
`roads-preview.png`.

- **One search.** It starts at the nodes of all major tiles at once and spreads over the pixels of the
  overview, by their real width and height in metres. A pixel costs more on a river, beside the sea or a
  lake, and on steep land; noise (`roads.major`) makes the ways wander. Sea and lakes, with the symbols
  of major water, are closed. It goes on over a wrap join.
- **Links.** Where the areas of two nodes touch, the cheapest way through there links them. A link is
  left out if a third node is linked to both by cheaper ways.
- **Curves.** Links that use the same pixels share them. Each piece between two forks is rounded once, and
  a point moves only if it stays off sea and lakes, so roads that share a way are one line.
- A node on a water pixel starts at the nearest dry pixel within 3. If there is none, it has no road.
- `roads.json` gives lines as `[x, y]` pixels from the top left corner of the image. Over a wrap join
  they go on past the edge.

**Stored once.** The first export that needs the lines, this overview or a region with `--roads`, writes
`major-roads/major-roads.json`: the lines in world positions and the constants used. Later exports read
it, under the rules of `countries/` below. The lines depend on `overview_resolution`. Finding them takes
about a minute on a busy machine, on a 256 km world as on an Earth-sized one.

Known limits: a line knows only the water of the overview; bridges, fords and small lakes are the
region's work. Major towns on different landmasses are not joined. On an Earth-sized world a pixel is
39 km high, so the lines are coarse. With `overview_resolution` below 64 some major towns share a pixel
or lie more than 3 pixels from a dry one, and get no line. `major_tiles_without_a_line` under `roads` in
`metadata.json` counts all major tiles that no line reaches, islands too.

## Countries

`make world-overview PROJECT=path ARGS="--borders"` publishes `overview-borders/`;
`make region-export PROJECT=path ARGS="--x 0 --y 0 --borders"`, or `write_region(..., borders=True)`,
adds `borders.png`, `borders.json` and `borders-preview.png` to a region. Countries depend on the
world alone. They are built from the water backbone, whose mesh has eight triangles per cell.

- **Capitals** are major towns: the major tile of each block, as under
  [regional settlements](#regional-settlements). Their number is
  `min(major, max(2, min(round(sqrt(land_km2 / 500)), round(0.6 * major))))`, where `major` counts the
  major tiles. They are shared among landmasses by area, largest remainder first. On a landmass the
  first is drawn from `borders.capitals` and each next one is the farthest from those chosen. Only a
  chosen tile gets its fine-water site search; where no site fits, the next farthest takes its place,
  on another landmass if its own has none left.
- **Growth.** All capitals grow at once over the triangles. Crossing an edge costs the distance,
  scaled by noise (`borders.terrain`), plus the height difference, plus a penalty for crossing a
  backbone river of 4 m or more or a divide between large sub-basins; over sea six times as much.
  Each country has its own speed (`borders.sizes`). A triangle with two neighbours of one other
  country then joins it, unless such a river parts them. Every country is one piece, and an island
  without a capital belongs to the country that reaches it most cheaply.
- **The line.** Triangle labels alone give stairs. Each mesh corner holds the share of every country
  around it, averaged with its neighbours six times; a position takes the country with the largest
  weight, interpolated between the corners of its triangle, at the displaced position water is read
  at. Where a border runs along a backbone river outside a lake, the line is the river course.
- **The wiggle.** Before the weights are read, the position is moved by noise (`borders.line`): octaves
  from 4 backbone cells halving down to 200 m, each at most 0.22 of its wavelength per axis. It is
  zero on river stretches of borders and on capitals' triangles and rises to full over 4 mesh edges,
  so it never carries the line over its river.
- `borders.png` is 0 on the sea and elsewhere the `value` in `borders.json`; lakes and rivers belong
  to a country. `neighbours` are countries whose line meets outside the sea, on land or across a lake or
  river. It is found by sampling every mesh triangle at a quarter of its edge. A contact shorter than
  that can be missing from `neighbours` although the map draws it: about 500 m on a 256 km world,
  8 km on a 4,000 km one and 20 km on an Earth-sized one.

**Stored once.** The first export with borders writes `countries/countries.json` (capitals,
neighbours, the constants used) and `countries/labels.png` (one country value per mesh triangle) and
indexes both in `coverage.json`. Later exports read them and rebuild the line from them, so the bytes
are the same whichever export came first. A file that does not match its hash, or records another
world, generator version or constants, stops the export. To repair a damaged file, restore it, or delete
`countries/` and its entry in `coverage.json`: the next export that needs it stores the same again. Older
projects have no `countries/` and get it on their first export with borders.

**Settlements.** A region export with `--settlements --borders` adds `settlements` to its
`borders.json`, sorted by `id`: the `id` of every record of `settlements.json` and the `country` at
its centre (`null` on a world with no countries). The centre alone decides, though a footprint may
reach across the line, and it may lie outside the region. `settlements.json` does not change, and
nothing about a settlement is stored with the countries. The preview fills the dry land of each
footprint with the darkened colour of its country, rings it in the colour of its kind and marks the
centre white; with `--roads` the roads are drawn too. The overview cannot do this yet:
`world-overview` takes `--borders` or `--settlements`, not both.

All constants are in `metadata.json`. Known limits: below about 200 m the line is smooth in a
one-metre region; capitals chosen farthest apart often sit near coasts and world edges; the first
export takes a fine-water search per capital (about 10 s each on an Earth-sized world on a busy
machine).

## Globe picture

`make world-globe PROJECT=path ARGS="--biomes"` draws a saved overview of a spherical world as four
orthographic views; `--html` adds a viewer that turns it. See [the README](../README.md#globe). It
reads one saved file, so it is not part of the world's data and changes none of it. It is the way to
judge coasts, rivers and lakes near the poles, which the equirectangular overview stretches.

## Regional water

`region-export --water auto|none|detailed`, or `write_region(..., water=...)`; `auto` is the
default and resolves to `detailed` for enabled worlds before the request is hashed into the area
ID. A `none` and a `detailed` export of one rectangle are therefore separate areas. `detailed`
publishes `water.png`, `water.json` and `water-preview.png` with the terrain, staged and
indexed like every export.

`water.png` holds the categories of the conditioner that lowered the same export's terrain,
sampled at pixel centres: physical footprints with no display symbols. A river is wet at least
0.75 m either side of its course, as in the [natural shapes](#natural-shapes).

`water-preview.png` is presentation only: blue water over a north-west hillshade and a height ramp,
both stretched to the region, because a few hundred metres hold little of the world's height range.
Its greys do not compare between regions.

`water.json` (`regional-water-v1`) is compact canonical JSON. Positions are displaced world
positions, within `geometry_tolerance_m` (1 m) of the water in `water.png`: saved carrier geometry
is subdivided and displaced back with the same densifier as the
[major-water overview](#major-water-overview). As there, `x` is continuous along a ring or line, so
it may leave the world at a wrap join. On a sphere longitude stays in [-180, 180) and jumps at the
antimeridian; take the short arc. To rebuild the water of a region:

- a sea or lake is the inside of any of its `polygons`;
- a river is the inside of any of its `banks` rings (each the displaced outline of one saved reach),
  or within `min_river_half_width_m` of its `line`;
- sea takes precedence over lake, lake over river.

It lists the features whose footprint, channel or dry connection meets the region:

- `id`, `kind` (`sea`, `lake`, `river`, `world-outlet`, `terminal-basin`) and `parent_id` (the
  canonical cell that owns refined water, else null);
- rivers: the whole `line` with `node_surface_m` interpolated along it, the `banks` that meet the
  region, `width_m` (the modelled width, before displacement) and `drainage_area_m2`;
- seas and lakes: the `polygons` that meet the region, `surface_m` and `area_m2` (as in the
  overview: for a lake the area of its saved outline, not of the drawn, displaced one).
  Lakes add `outlet_id` and `drainage_area_m2`, which is null for a fine lake whose outlet is
  below the river threshold;
- `dry_connection`: a lake outlet below `min_river_area_m2`. It is not water. It ends at the water it
  meets, or at the edge of the lake's patch if it meets none there. `downstream_ids` then names water
  further down, which the `line` does not touch;
- `clipped`: the line or a listed ring leaves the region, or some of its polygons lie outside;
- `upstream_ids`, `downstream_ids` and `outside_region_ids`, the referenced IDs not listed here.
  Backbone tributaries are always named. Finer ones are named where they are listed, because
  naming all of them would mean refining the whole catchment. A sea names listed inflows only.

A feature has the same ID, line, width, surfaces and area in every region that lists it, and each
ring is the same wherever it appears. Which polygons, banks, upstream IDs and outside IDs appear
depends on the rectangle. Lines are whole, so a 62 km reach of a large world adds a few hundred
kilobytes to a small region's file.

## Definition and publication boundary

`pixel_world.world.HydrologyDefinition` is immutable. Its default model is `none`;
`hierarchical-v1` enables the backbone, its refinement and terrain conditioning. Its canonical dictionary includes all
settings and versioned constants. Loading a dictionary rejects missing/unknown fields, invalid
units/ranges, unsupported model versions and altered constants. Model identity hashes this full
definition together with the immutable world definition; coverage, file paths and display mode
are excluded.

Schema 3 saves the expanded definition in `world.json`, so `world_id` covers it and the choice
cannot change later. Creating an enabled project validates the model before any write. Projects
from older generators are rejected without migration; continue them with their recorded generator.

No generated hydrology snapshot is advertised as a stable public output format. The internal
snapshot exists for repeatability checks and records its format, model/world identities,
parameters, geometry units, routing, estimated areas, feature IDs and authoritative ocean facets.
Generation functions do no I/O.

## Global topology and physical area

The default backbone has 64 cells along a flat world's longest axis or each of six sphere faces.
Flat grids preserve physical aspect ratio and wrap only x when configured. Wrapped grids have
at least two x cells. Only real outer edges are drainage outlets; neither cube-face boundaries
nor export edges create outlets.

Every quadrilateral cell owns one routing site at its centre, its physical local source area
and at most one downstream cell/outlet. Each has four canonical edge-midpoint ports. A cell drains
to one of its lower neighbours that the flood reached earlier, drawn in proportion to the drop times
the square root of the area that neighbour has gathered so far, from cells that flooded later. The drop makes a course follow a slope at
an angle to the grid; the area makes it join a river beside it. A river does not pick a
cell that two others already drain to, or have to, as long as another way down has room: three
inflows and the outflow would leave through the four edges and look like two crossing roads. If all
its ways down are taken twice, it draws among them all. The draw changes neither water levels nor lakes. Routing and local budgets are not assigned to shared geometry vertices. This
representation is directly used as the parent of a 4 by 4 refinement patch; incoming flux crosses its
shared ports.

Integer cube coordinates identify shared sphere edges and corners exactly, using the same
x-before-y-before-z ownership order as the existing atlas. The sphere has `6*n*n` parent cells
for face resolution `n`. Each cell's area is the sum of two spherical-triangle areas, not an
image-pixel area. Those areas sum to the sphere surface area, and accumulated source areas are
conserved up to floating-point roundoff. Their interpretation as fine-terrain catchments remains
approximate. Across wrapped edges, geometric triangles retain local unwrapped coordinates.

Shoreline geometry is separate: each quad has eight conforming triangles joining its centre,
edge midpoints and corners. Sea and lake shores are cut from them. Shared edge and corner heights average the adjacent source-cell
elevations, except that a corner whose low cells meet only diagonally takes the maximum. That
prevents diagonal low cells from inventing an ocean connection across an intervening dry cell. It is a recorded coarse
interpolation convention, not a promise to recover fine coastlines. Shared points are owned once
across face seams, and poles are covered by the same geometry.

## Oceans, lakes and rivers

Below-datum connectivity uses the complete graph. In bounded flat worlds, only low components
connected to real world boundaries seed ocean. On wrapped worlds and spheres every low component
covering at least `min_sea_share` (0.5%) of the world is an ocean, as are the components touching
a wrapped world's north or south boundary; if none qualifies, the largest by physical area is,
with ties on the smallest canonical cell ID. Other enclosed low components are basins. If no
sample is below datum, ocean is absent.

Priority-flood begins at ocean sites and actual world outlets. A closed ocean-free sphere uses
its lowest cell as an identified terminal basin root, with canonical-ID tie-breaking. Routes
are acyclic and water surfaces do not rise downstream. Retained depressions share a surface and
one deterministic spill connection; changing routes within a lake recalculates ranks and
accumulation. A terminal basin root is not automatically an invented positive-depth lake.

Lake selection uses recorded minimum area and maximum retained depth, retaining the connected
wet footprint when it qualifies. A backbone lake must be at least `min_backbone_lake_depth_m`
(8 m) deep, or 2% of the height range where that is less, and never less than
`min_lake_depth_m`; rivers cross shallower depressions. Fine lakes keep `min_lake_depth_m` (0.5 m). River selection uses model-estimated accumulated square metres.
Width is `min(max_channel_width_m, max(1, sqrt(area_m2 / 1_000_000)))` metres.
River geometry passes through the canonical shared outlet port; world outlets extend to the
actual world boundary rather than stopping at the edge cell centre. Stable IDs identify
rivers, lakes, ocean components, terminal basins and true world outlets. Downstream references
skip dry, subthreshold channel sites and still resolve to another feature or a true root.

Ocean geometry is fixed by clipping the backbone triangles at the sea datum and retaining only
the selected ocean components. Shared intersections use one arithmetic direction per edge.
Future regional materialization consumes these facets; it cannot infer a new ocean connection
from local elevations. Coarse islands remain dry, but sub-backbone straits and coastal islands
are unresolved. Conditioning keeps the sea bed below the
datum inside these facets.

## Canonical refinement and shared geometry

`pixel_world.water_refinement` refines a complete parent into sixteen children, regardless of
export rectangles. Cell IDs contain the face, depth and global grid indices. Exact rational
flat coordinates and primitive integer cube vectors identify ports across levels, wrapped
edges and spherical seams. Each shared port carries one position, surface elevation and
model-estimated drainage area.

A patch subdivides only its parent's local physical source area, with a residual correction.
Imported area enters exactly once at its canonical owning child. Child accumulation replaces
the coarse allocation; it never adds that allocation again. All children drain through an
acyclic graph to the prescribed parent outlet. No upstream fine patch is evaluated.

Parent-keyed routing uses the existing coordinate terrain as a suitability field. Published
river geometry, widths and profiles remain immutable. A new channel follows child centres and
transport ports, then becomes a curve through the same ports: an arc at every turn, a random swing
where it would run straight through a child, drawn from the
`world.water.courses:<channel-id>` stream. It stops at the first physical receiver. If no curve
passes the checks below, the straight line is used. Finer patches inherit the curve, so their rivers
join it and their lakes avoid it. A candidate is excluded
if that contact would create a lower sink than the containing child's prescribed outlet; it
cannot divert the parent drainage budget into incidental water. Prescribed low inlets
receive constrained routes around higher inherited carriers. Boundary-only channels constrain
transport only when an incoming port carries their profile; an incidental boundary crossing is
not an additional inlet. Sea and lake planes determine the wet surface where they cover a
river curve. Ordinary child interfaces crossing an active inherited
carrier use that curve's surface; upstream potentials accommodate the shared datum without
changing the carrier's exact locked ports. The coarse snapshot remains unchanged.

Carriers order the routing but cannot make a patch fail. Child cells meet only across edges, so
some inherited layouts admit no tree that keeps every carrier: an inlet at lake level beside two
higher rivers that meet on a child corner is one. Such a patch, and only such a patch, is routed by
priority growth over the child grid: carriers still choose the exit of their own cells unless that
would cut a child off, and each surface lies between the one downstream and the lowest inlet or
carrier level upstream. That tree exists for every parent whose ports lie on it and whose areas add
up, so water never rises and an inlet at or above the parent outlet never ends below its child's
outlet. It is rare, and more frequent the more rivers there are: 9, 21 and 35 of
1,610 patches in 36 windows of 1 km on flat worlds of 256 km (seeds 1 to 3) with a `min_river_area_m2` of
1, 0.1 and 0.01 km². The price is that the child budgets may cross a drawn river at a level below it; the river's
geometry, width and profile do not change.

New channel geometry records the prescribed datum at every transport point it crosses,
including bends coinciding with an inlet. A low inlet may reach the exact parent outlet at a
shared corner instead of crossing a higher edge midpoint. Before accepting a new carrier,
check that it preserves access from the known inlets of every affected child. This uses at
most sixteen fixed-size routing graphs; it generates no finer terrain or geometry. Conflicting
candidates are excluded deterministically.

Levels are set after routing and before channels and lakes are drawn. Each patch samples the ground at
its sixteen child centres and at four points on the way between neighbours. A child takes the lowest
ground on the course above it, but no less than the child it drains to, the patch outlet, inherited
water it lies under and any level prescribed for its own way out. So a river cuts through a
depression instead of crossing it on its fill, its surface never rises downstream, and a new lake
stands at the lowest ground sampled in its children instead of at the brim. Both sides of an edge read
the same port, so patches still agree without knowing each other.

New tributaries use the same physical-area thresholds and width rule as the backbone. New
lakes belong to a common canonical parent, share one surface and retain a physical spill path,
even when its river symbol is below threshold. That path must end at drawn water in the lake's patch,
with one exception. A lake whose outlet is below `min_river_area_m2` and which is at least 3 m deep
may drain past its patch: the path then ends at the patch outlet. Such a lake lives on groundwater, and
a shallower basin without a stream is taken as dry. The depth is that of the lowest sampled ground
below the lake level. The receiver is the water the patch's outlet leads to: every cell records the
drawn water at its own outlet, or else what the next cell downstream records. A finer river in between
can be unknown to it, so the receiver may lie further down the same way than the first river met.
A lake level is that of the water it
drains to, or of the lowest ground above that, so a lake that stands high cannot be lowered. A new lake
is left out if the median natural ground 128 m outside its shore, where its raised bank ends, is more
than 3.5 m below its level. Coarse lakes gain explicit outlet descriptors
without changing their original records. New lake outlines reserve a dry bank of 1/16 of a
child span along their outer boundary, avoiding unrelated transport ports; their thresholds use the
area of the final outline. A patch that already touches a lake gets no new one, because only slivers
beside that lake would be left, and a river may cross a depression without a lake. New lakes exclude inherited water footprints and channel widths.
The same feature ID, complete geometry and profile are returned across crops and query order.
Features below the saved finest scale remain unresolved; this is procedural drainage, not an
exact solution of the eventual metre-resolution heightmap.

The internal query takes face-grid windows in coarse-cell units. It expands them by a fixed
128 m context, splits wrapped windows and maps spherical edge/corner context onto adjacent
faces. It returns complete ancestor-owned features touching the canonical working patches;
regional export keeps those that intersect the rectangle.

## Natural shapes

Routing, identities and saved geometry stay on the backbone and child grids, called the carrier
below. A position in the world is mapped onto the carrier before anything is evaluated there:
noise displacements keyed by the coordinate, then a smoothing of the courses of larger rivers over
several backbone cells with a small random bend, then a deformation of each backbone cell where a
river turns or a larger side river joins, which makes the right angle a slant. All steps are reversible and never fold, so
connections survive, and every export evaluates the same function. Fine terrain detail is read
before the last two steps, so close-ups near rivers do not show stretched texture. The whole enabled world is
displaced, relief included. World edges map onto themselves; the wrap join, cube seams and poles
stay continuous.

Sea and lake shores cross grid cells at a slant, from corner heights averaged over the cells.
A new fine lake is one irregular outline without necks. It joins discs of changing radius, from the
centre of the outlet's cell to the widest place within reach and on into up to two bays, and noise
ripples its shore. The discs use 0.69 of the room between the banks, so the shore never runs along a
cell. The lake covers about a quarter of its cells and is stored with convex parts, which overlap a
little; the outline alone is its shore.

A river is wet within 0.75 m of its course in the world, however narrow it is and however the
displacement squeezes it, so it stays one connected line of pixels on the 1 m raster.

## Overview anchors

Every overview pixel centre is an anchor: its height is fixed by the coarse geography and backbone
water only, so a region and the overview agree there whichever is exported first. The lattice comes
from the saved `overview_resolution`, not from exported images.

Finer water therefore keeps clear of anchors: the water of a new river (half its width, or 0.75 m
if that is more) stays 1 m away, and a new lake contains no anchor and none within 1 m of its
shore. Anchors are world positions, so the distances are measured in the world. A
conflicting river is retried once on a bounded detour inside its child cells, then omitted; a
conflicting lake is omitted. The outcome belongs to the model and never depends on the request.
Backbone water is exempt because it defines the anchor heights.

Where overview pixels are 3.5 m or less apart (worlds up to about 1.8 km at the default resolution)
there is no room between the anchors, and no finer water is added at all.

This costs detail in small worlds with a dense overview: at 16 km and the default resolution of 512,
anchors are about 31 m apart, so no new lake of the minimum 4,096 m² fits. Lower
`--overview-resolution` to keep small lakes. Planetary worlds are practically unaffected.

## Terrain conditioning

`pixel_world.conditioning.WaterConditioner` runs after regional relief and erosion. It lowers
terrain to water and raises it only at lakes. Each wet bed is at least one 16-bit height step below its water surface. River banks blend
back to untouched terrain at twice the channel width from the centreline, at most 128 m; sea and
lake banks end 128 m from the shore. Beyond that, terrain is identical to an unconditioned world.
Overlapping beds, and overlapping banks of rivers and seas, take the lowest height. Banks of lakes are blended (see below). A surface too low to encode a submerged bed is an
error, not a dry pixel.

The result depends only on position, original height and canonical geometry, so tiles, crops and
request order give identical samples. Finer influence fades to zero within 1 m of an anchor.
Dry ground beside a river may still lie below its surface: conditioning never builds levees there.

Within 128 m of a lake, dry ground is drawn to the lake's surface, so that the shore is never below the
water: fully within 4 m of the shore and less and less away from it. Where several lakes are near, the
height is a weighted mean of the ground, with weight 1, and the surface of every lake in reach. The
weight of a lake is `(1 - s) / s`, where `s` rises smoothly from 0 at 4 m to 1 at 128 m from its
nearest shore. The mean changes smoothly, so no crease shows halfway between two lakes; up to 0.39.0
the nearest water alone decided there. A lake with several sharp inner corners can still show a faint
crease of its own, where two parts of its shore are equally near. Raised ground keeps the finest detail of the terrain and slopes
down to a river over the last 24 m beside it. The bed of a lake starts just below its own surface
at the shore, also beside a higher lake, and slopes down to its depth over 24 m. Nothing is raised at overview anchors or beside a sea.

## Determinism and resource limits

The coarse heights use the `world.geography` stream for landform envelopes and the
`world.water.backbone` stream for the relief of enabled worlds. Receiver choice draws from
`world.water.routing`, two numbers per cell in cell order, and course smoothing from
`world.water.smoothing`, one vector per lattice vertex; topology consumes no random numbers.
Drawing from the independent `world.water.refinement` or `world.water.basins`
namespaces cannot change the backbone. Refinement uses
`world.water.refinement:<canonical-parent-id>` rather than query order, and the curve of a new channel
`world.water.courses:<channel-id>`. No global
random state or unordered traversal decides results.

Preflight arithmetic caps backbone cells and supporting geometry vertices at 1,048,576 each before mesh allocation.
It rejects worlds that cannot reach the configured finest span (default 64 m) with at most 16
fourfold refinements, unrepresentable physical area and vertical encoding that cannot leave a
submerged height quantum below sea. Ocean and feature geometry share an aggregate 1,048,576-vertex limit checked
while building pure results, before any publication. Work scales with the bounded coarse graph,
never a metre-resolution world raster. Queries accept at most 64 windows. Arithmetic preflight
counts the union of intersecting canonical patches and ancestors, rejecting more than 65,536
patches before terrain sampling. Geometry, including spill descriptors, has an aggregate
1,048,576-vertex cap. Depth-first evaluation holds only the ancestor stack (at most the saved
depth), returns bounded geometry and retains no fine cache. Work does not expand into fine
upstream catchments; excessive requests fail instead of silently reducing detail.

Run the focused regression checks through the existing target:

```sh
make test ARGS="tests/test_world_water.py tests/test_water_refinement.py tests/test_conditioning.py tests/test_world_terrain_water.py"
```

Tests cover definition round trips, no-write rejection, shared geometry, physical area, ocean-free
and enclosed-basin cases, lake spill ownership, root flux conservation, stable feature connections,
allocation preflight, local/imported area conservation, deep profile constraints, cropped and
seam-crossing queries, bounded work and repeated serialized output hashes. These checks do not establish visual
quality, exact fine-terrain drainage or production performance.

# Design

## Context

A hydrology-enabled world already answers, for any position and independently of the requested
rectangle: its height (`regional.generate_region`, `overview.generate_overview`) and its physical
water category (`conditioning.WaterConditioner`, with `region_water.generate_region_water` for
rasters). Canonical water geometry, including refined water with a 128 m context, comes from
`water_refinement.query_water`.

Slope, moisture and distance to water do not exist for worlds. Latitude exists only as the second
coordinate of spherical worlds; flat worlds have none. There is no temperature.

Measured on seeds 42 and 7 with default settings (400 m height range, sea at 80 m):

- The highest land on 16 world samples is 0.58 of the height range (152 m above sea), and 0.46 with
  hydrology. A snow rule at 0.8 never fires. A "below 0.35" wetland rule covers 57% to 100% of land.
- With generator 0.13.0 and seeds 42, 7 and 1, natural 1 m slopes reach at most 11.7 to 15.5 degrees
  on 16 km worlds, 10.2 to 11.9 on 4000 km and 7.7 to 8.6 on Earth-sized ones; the 99.9th percentile
  is 10.5, 8.4 and 6.1. Earlier maxima (26, 15 and 10) came from the anchor pattern of the old
  terrain. Only carved river banks exceed 40 degrees (up to 71).
- Moisture from water distance alone, `0.7 * exp(-d / 128 m) + 0.3 * noise`, makes 0.24% of dry
  land anchors of a 4000 km world forest.

## Goals / Non-Goals

**Goals:** biomes that are a pure function of the saved world, a position and a season; visible
variety on both the overview and 1 m regions; slope and moisture layers usable for later scoring.

**Non-Goals:** weather, wind, temperature, latitude climate bands (a separate later change),
seasonal water or vegetation, texture painting, user controls.

## Decisions

### Pointwise inputs

`biomes.py` is pure: positions, carrier points and arrays in, arrays out. No input may depend on the
requested rectangle, on a raster size or on another export. In particular there is no raster
distance transform and no noise sampled over the output array.

### Two slopes

- `slope.png` is the slope of the exported heightmap: central differences one metre apart,
  `arctan` of the gradient magnitude. It needs one extra terrain sample on each side. The region is
  generated one pixel wider where the world allows and cropped. That pixel does not count against
  the 1,048,576 sample budget, or a 1024 x 1024 region could no longer be exported. Only real world
  edges use one-sided differences; wrapped edges wrap. Region edges are never special.
- The rock rule uses the **natural slope**: central differences on relief and detail before erosion
  and water carving, from samples 8 m to each side, 16 m apart. Carved banks would otherwise draw
  thin "rock" lines along rivers, and over one metre the fine detail alone decides. The natural
  slope needs no water and no erosion context, so the overview can evaluate it at one sample with
  four extra terrain samples 8 m away. A region generates 8 samples of margin for it; `slope.png`
  still uses one. On a sphere the overview steps 8 m east and north along great circles, as a region
  anchored at the sample does, also past a pole; a region anchored elsewhere measures along its own
  grid, which can decide a sample close to the limit differently.

### Moisture

`moisture = clip(climate + 0.4 * w - 0.5 * (dryness - mean), 0, 1)`

`w = min(1, max(0, 1 + n)) * max(0, 1 - d / 128 m) ** (2 ** (1 - n))` off the water and 1 on it, where
`n` is the noise of the wetland width (see Classification). With `n = 0` it is `proximity`. Without the
noise, dry land had an even strip of forest along every river.

`dryness` arrives with its own slice and is zero before that. `mean` is its area-weighted mean over
the world's land. Without it, dryness only removed forest (32% to 12% of the land on Earth, seed 42,
already at weight 0.35). With it, the share of forest changes by 0.5 to 6 percent of the land, coasts get
wetter and interiors drier. At 0.35 the biome maps hardly changed; at 0.7 a regular ring appeared along coasts.
The wetland width follows the climate alone.

- `climate` is coordinate-keyed gradient noise from the stream `world.biomes.moisture`, 3D at
  carrier points: on a plane, on a cylinder for wrapped worlds and on the surface of spheres. Two octaves span 4 and 16 cells of the
  world's long axis (or cube-face edge), with weights 0.50 and 0.40. Five more are 4096, 512, 128, 32
  and 8 m, with weights 0.04, 0.07, 0.04, 0.015 and 0.005. This gives climate regions on the overview
  and patches with natural edges in regions. Each octave is turned out of the map's axes, so no
  lattice shows. Overview samples are kilometres apart and see the short octaves as grain. With 0.34
  for them, 13 to 17% of neighbouring overview pixels differed; hence only 0.17.
- `proximity = max(0, 1 - d / 128 m) ** 2`, where `d` is the distance to the nearest lake or river
  water. Sea is not fresh water, and a river course ends at the shore although its
  geometry runs on beneath the sea. Dry lake outlet connections are not water.
- `d` is computed analytically from canonical geometry: river segments minus half the width, and
  lake polygons. Distances are carrier metres (great-circle on spheres), like bank widths, so they
  vary with the displacement. The reach of 128 m equals the context `query_water` already adds, so
  no larger query and no upstream expansion is needed.

A prototype on flat and wrapped worlds gave identical values for whole, split and shifted windows,
and took 0.2 s for 1,048,576 samples (the water export of that region took 4.3 s).

### Dry interiors

`dryness` is one deterministic field per world on the routing backbone (64 cells along a flat
world's long axis or a cube-face edge), built from its sea cells and cell heights:

- Every sea cell costs 0. A shortest-path pass (Dijkstra) goes over land through the 8 neighbours of
  each cell (cells that share a corner), with ties broken by cell order. A step costs the distance
  between cell centres, plus 16,000 km times the height climbed as a fraction of the height range.
  Only climbing costs, so land behind a ridge keeps the ridge's penalty.
- `dryness = min(1, cost / 3500 km) * min(1, longest / 4000 km)`, where `longest` is the longer side
  of a flat world or the circumference of a sphere. Without the second factor, 60 m hills on a 16 km
  world made deserts (18% of its land cells above 0.75 on seed 7).
- Ground below the sea level counts as sea level when climbing.
- A world without sea gets 0 everywhere. Lakes do not count as sea.
- Cell values are averaged at shared corners and interpolated bilinearly inside the cell, at the
  carrier position, as relief is. Shared corners make the field continuous across the wrap join and
  cube seams. It needs no regional context, so overview and regions agree.

Cost: the pass runs once per world and took 0.1 to 2.6 s on a loaded machine (24,576 cells for an
Earth-sized world, 2,048 for a 4000 km one). The field keeps a few numbers per backbone cell.

Measured with a prototype, seeds 42 / 7:

| World | Land with dryness < 0.25 | Land > 0.75 | Lowland raised by > 0.25 by climbing, share of land |
| --- | --- | --- | --- |
| Earth-sized | 22% / 39% | 34% / 13% | 11% / 0.5% |
| flat 4000 km | 37% / 25% | 0% / 23% | 0.9% / 18% |

It does not claim wind, rain or climate. Air has no direction, so a mountain has no wet side and no
dry side: what matters is the cheapest route from any coast. The terrain has no mountain ranges
(land stays within about 100 m of the sea datum on these worlds), so most of the effect is dry high
interiors, and dry lowlands behind them are common on some seeds and rare on others. Coastlines and
steps are only as fine as the backbone (about 200 km Earth-sized, 62 km on 4000 km).

### Snow and seasons

Snow exists only on spheres. A sample is snow when its absolute latitude is at least its
hemisphere's snow line plus an offset:

- line: 66.5 degrees, moved by 10 degrees with the season. Northern summer: north 76.5, south 56.5.
  Northern winter: north 56.5, south 76.5. Spring and autumn: 66.5 both;
- offset: coordinate-keyed gradient noise on the unit direction from the stream `world.biomes.snow`,
  within 10 degrees in total. Coarse octaves shape the edge on the overview; octaves of a few
  kilometres down to tens of metres make it ragged in 1 m regions. The edge is therefore never a
  line of latitude. The offset is read where the edge lies in spring (the latitude minus the
  shift of the line), so in every season the edge has the same shape at another latitude.

`--season spring|summer|autumn|winter` uses northern-hemisphere names; spring is the default. It
works only with `--biomes`. Flat worlds have no latitude and reject any other season. A season is a
view: it changes snow only, never terrain, water, slope, moisture, `world.json` or world identity.
The requested name is recorded, so spring and autumn exports coexist with identical rasters.

### Gradient noise for every biome field

Climate, wetland width and the snow and band offsets first used value noise (a random value at every
lattice corner). Its level lines follow the lattice: they ran along it 2.2 times as often as across
it, up to 4 times on a slice parallel to it, and the owner saw straight edges and square corners.
Turning each octave moved the lines off the map axes but kept them. A random slope at every corner
(gradient noise) has no preferred direction (0.9) and costs one hash per corner, as before. The
result is scaled to the spread of value noise, so the limits keep their shares, and clipped to -1 to 1
(0.4% of values), so the offsets keep their bounds. Its lattice is 1.5 times the listed spacings:
gradient noise is zero at every corner and drew patches a third smaller on the same lattice. Terrain,
water and coasts keep value noise.

Rejected: a domain warp (still 1.2 and another noise read) and the sum of two turned value noises
(1.0, but twice the hashes).

### Agreement at overview anchors

The overview knows backbone water only. A region also has finer water. Finer water stays at least
1 m from anchors, but it can be within 128 m of one: on a 4000 km world, 9.5% of 200 land anchors
had a different water distance with refinement. So proximity from finer water is multiplied by
`min(anchor_distance_m, 1)`, the same taper terrain conditioning uses:

`proximity = max(backbone, finer * min(anchor_distance_m, 1))`

At an anchor, height, water category, natural slope, dryness and moisture then equal the overview's
on flat worlds. The overview does not refine water; refining around every anchor is far beyond the patch
budget. On spheres a region takes slope differences along its projected grid and the overview along
east and north, which differ by at most the projection scale error (1%).

### Classification

IDs: 0 water, 1 grassland, 2 forest, 3 wetland, 4 rock, 5 snow. First match wins:

1. water: the physical water category of the position is not dry;
2. rock: natural slope >= 7 degrees, measured over 16 m;
3. snow: the seasonal snow rule above (spheres only);
4. wetland: closer to fresh water than the local wetland width, moisture >= 0.6 and natural slope
   <= 10 degrees (at 5 degrees the shore strip was speckled; rock now wins from 7, so this limit is
   no longer reached);
5. forest: moisture >= 0.6;
6. grassland.

The wetland width is `clamp(32 m + 200 m * (climate - 0.6), 0, 64 m) * (1 + n)`, at most 128 m, where `n`
is gradient noise of 96, 40, 16 and 6 m (weights 0.9, 0.6, 0.4 and 0.2) from the stream
`world.biomes.wetland`. A constant width looked like a tube around every river. Without the
clamp to 64 m, up to 37% of the wettest places hit the limit of 128 m and showed its smooth outline;
with it, about 1%.

The owner chose 7 degrees over 16 m: at the same area, a slope over 16 m gives connected patches
where the 1 m slope gives scattered dashes. On overviews of 16 km worlds (seeds 42, 7 and 1) rock
covers 0.05%, 0.34% and 0.09% of the dry land samples, and up to 8% of a single 1 km region. 256 km,
4000 km and Earth-sized worlds have none: their natural slopes over 16 m reach 4.8 to 5.7 degrees.

The thresholds are versioned constants recorded in every biome metadata file. They are not part of
the world definition, so `world.json`, world identity and model identity do not change.

### Encoding and publication

- `slope.png = round(angle / 90 * 255)`, `moisture.png = round(moisture * 255)`, `biome.png` holds the
  IDs, `biome-preview.png` is RGB with one colour per ID and light hillshade.
- A region with `--biomes` gets its own area ID, because the metadata (with the season) differs. It works with
  `--water auto` or `none`; biomes always come from the world's water, whether or not it is exported.
- `world-overview --biomes` publishes `overview-biomes-<season>/` (heightmap, moisture, biome,
  preview, metadata, guide) and rewrites no other variant. Combining it with `--water major` is rejected.
  `biome.png` holds the category of each sample centre. Most rivers are far narrower than a pixel, so
  only the preview draws the major-water symbols on top. Above 128 m per pixel the preview also
  shows the 3 x 3 majority of grassland against forest and wetland, and hides single water samples:
  one sample stands for kilometres there and forest edges looked like speckle. `biome.png` keeps
  every sample. The hillshade of the overview is per pixel, not per metre.
- An overview sample equals the region pixel whose centre lies exactly on the anchor. The nearest
  pixel of a default flat world is up to 0.7 m away; there heights differ by at most 0.134 m, moisture
  by at most 64 of 255 (finer water counts as zero only at the anchor) and the biome in 2 of 60
  sampled places on an Earth-sized world, none on smaller ones.
- The overview has no `slope.png`: a one-metre slope at samples kilometres apart says nothing about
  the pixel.

## Risks / Trade-offs

- [Rock is rare, and absent on large worlds] Terrain is gentle. Documented; terrain is not changed
  here.
- [Finer water has no moisture within 1 m of an anchor] A dot of at most 1 m radius can differ in
  category from its surroundings. Accepted, like the terrain taper.
- [Moisture is an artistic proxy] Name it as such; claim no climate realism.
- [Thresholds are first guesses] Tune them on the reference maps in the moisture and biome slices.
- [Dryness constants were picked from four worlds] Review the before and after world maps in that
  slice.
- [Seasonal shift of 10 degrees and 10 degree edge are guesses] Review them on the season maps.
- [Cost] Natural slope needs terrain samples again. Measure and report time and memory per slice.
- [Not measured] Distance to water on spheres, the noise-based climate field, the snow edge and the
  combined moisture and biome maps have no prototype.

## Migration Plan

Additive and opt-in. Later slices change the moisture, biome or snow bytes of biome exports made by
earlier ones, so they follow the generator version rule. Rollback removes the switches and
`biomes.py`; terrain and water are unaffected.

## Rejected Alternatives

- Biomes for the standalone `generate` command or for worlds without hydrology: they have no world
  water to measure from.
- Biomes on by default: changes existing default exports and region IDs.
- Rock at 15 degrees over 1 m: no rock on the overviews of the six worlds above, a few dots in 1 m
  regions. A lower limit over 1 m: scattered dashes.
- Rock at 40 degrees: only carved banks reach it. Rock from the exported slope: thin rock lines
  along rivers.
- Snow from height: 0.8 of the range never occurs, and a low snow line in metres would invent
  mountain snow. A straight line of latitude: looks artificial.
- Moisture from water distance only: forest on 0.24% of dry land anchors of a 4000 km world.
- A raster distance transform, or dryness computed per region: results would depend on the request.
- Straight-line distance to the sea: ignores high ground and the way around it.
- A penalty for height itself rather than for climbing: counts the width of a plateau, while a
  narrow ridge hardly counts.
- Simulating wind or climate: out of scope.
- A season stored in the world definition: it would give one world several identities.
- Biome controls in `world.json`: changes world identity and breaks existing projects.

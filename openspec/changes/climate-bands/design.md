# Design

## Context

Biomes are pointwise functions of the world and the position. Spheres have a latitude; snow already
reads it, with noise on the unit direction. Moisture is `climate + water - dryness`. Flat and wrapped
worlds have no latitude. Land stays within about 152 m of the sea datum on the reference worlds.

A throwaway prototype classified the whole-world overview samples of Earth-sized worlds, seeds 42
and 7, and three 1024 m regions of seed 42. Its numbers are below.

## Goals / Non-Goals

**Goals:** bands that a person sees on the world map and in 1 m regions; edges that are not lines of
latitude; overview and regions agree; as few new classes and constants as possible.

**Non-Goals:** a climate model, temperature in degrees, height in the rules, a band option for flat
worlds.

## Decisions

### Spheres only

Flat and wrapped worlds have no latitude. A north-south gradient over a 16 km map would be an
invented one. Their rasters stay identical; only the recorded generator version and legend change.

### One temperature-like value

`t = abs(latitude) + offset`, in degrees. `offset` is gradient noise on the carrier direction from the new
stream `world.biomes.bands`, built like the snow offset (octaves a quarter apart, spacing 1.8 times the
height as an arc, down to 7 m), within 8 degrees in total.

Height does not enter. A real lapse rate changes about 1 degree Celsius over 152 m, and an exaggerated
one would invent mountain tundra, which was rejected for snow already.

### Latitude shifts the moisture

`moisture = clip(climate + 0.4 * w - 0.5 * (dryness - mean) + band(t), 0, 1)`

`band` is linear between these points, constant beyond the last:

| t, degrees | 0 | 10 | 25 | 40 | 50 | 65 |
| --- | --- | --- | --- | --- | --- | --- |
| added moisture | 0.22 | 0.15 | -0.20 | 0 | 0.08 | 0 |

So forest follows the equator and the temperate zone, and dry ground gathers in the subtropics. The
wetland width still follows `climate` alone. `band` reads `t` from the four octaves of 10 km and more
only: the finer ones add at most 0.03 degrees, under 0.001 of moisture, and cost more than half of
the noise.

`moisture.png` of a spherical world changes. Water still adds up to 0.4, so a river through a desert
keeps a green fringe and patches of gallery forest, with no rule of its own.

### Two new classes

IDs 6 desert and 7 tundra. First match wins:

1. water, rock, snow: as before;
2. wetland: as before (also in the cold, as bog);
3. tundra: `t >= 56`;
4. forest: moisture at least 0.6;
5. desert: moisture below 0.30 and `t < 45`;
6. grassland.

The 45 degree limit keeps a belt of grassland between desert and tundra. Without it, a 1 m region at
60 degrees south showed sand against tundra. Deserts are not only subtropical: dry interiors at any
latitude below 45 become desert. On seeds 42 and 7 about three quarters of the desert would be there
without `band` in the moisture.

Preview colours: desert (222, 198, 140), tundra (166, 164, 148). The overview preview above 128 m per
pixel now takes the 3 x 3 majority among grassland, wooded (forest and wetland), desert and tundra;
`biome.png` keeps every sample.

### Seasons

Desert and tundra do not move. Snow moves over them, as before. In the northern summer the land that
loses its snow (up to 76.5 degrees) is tundra, not grassland or forest; in winter the snow covers the
northern tundra. A season still changes snow only. On seeds 42 and 7 every land sample beside spring
snow is tundra.

### A new generator version, not an option

`--biomes` on a sphere gets bands. A project is already bound to the generator version that made it,
so no saved project changes under its owner. An option would double the outputs to test and give
`biome.png` two legends, and nobody asked to keep the bandless map.

### Agreement and cost

`t`, `band` and both rules are pure functions of latitude and carrier direction, the same for a region,
a tile and an overview anchor. The two hard lines (45 and 56) need the fine octaves only where the
coarse value is within their sum of the line, as for snow.

CPU time of the offset alone in the prototype, one process on a loaded machine: all nine octaves
1.75 s per 1,048,576 region samples, four octaves 1.06 s; 0.79 s and 0.34 s for the 524,288 overview
samples. A 1024 m region with biomes takes several seconds, so expect 10 to 25% more; measure it in
slice 1 and share the noise between `band` and the lines.

### Settlements

For settlement-generation: no town and no village on desert or tundra; fortresses may stand on both.
Ground within reach of water in a desert is mostly grassland or forest, so oasis settlements come
without a rule of their own. Roads need no rule here.

## Measured with the prototype

Percent of dry land by area, today and with these rules:

| World | grassland | forest | desert | tundra | snow |
| --- | --- | --- | --- | --- | --- |
| Earth 42 today | 57.9 | 34.4 | - | - | 7.7 |
| Earth 42 bands | 35.5 | 37.3 | 13.8 | 5.7 | 7.7 |
| Earth 7 today | 59.7 | 32.9 | - | - | 7.4 |
| Earth 7 bands | 32.1 | 30.5 | 24.6 | 5.4 | 7.4 |

The prototype read all octaves for `band`, took the forest share from moisture as here, and smoothed
the preview in its own code (0.02% of pixels differ from the real preview with today's rules).

Generator 0.24.0, after the change to gradient noise (0.22.0), from the samples of the overview:

| World | grassland | forest | desert | tundra | snow |
| --- | --- | --- | --- | --- | --- |
| Earth 42 | 32.8 | 30.2 | 22.6 | 7.3 | 7.0 |
| Earth 7 | 31.0 | 33.1 | 22.8 | 6.2 | 6.8 |

## Risks / Trade-offs

- [The belt is weak] Dry interiors (dryness) weigh as much as latitude. Without `band` in the moisture
  20% and 23% of the land (seeds 42 and 7) would have another biome, but three quarters of the desert
  would stay.
- [Band constants are first guesses] Picked on two Earth-sized worlds. Tune on the owner's pictures.
- [Tundra edge is smooth at 1 m] It is as ragged as the snow edge, which is less than the edges of
  forest and desert.
- [Forest can meet snow] Snow and tundra lines have separate noise, so they could cross. Not seen on
  the two worlds.
- [Small spheres] Not tried. Bands go by degrees, so a 100 km sphere has all of them.
- [Cost] See above.

## Migration Plan

Slices 1 and 2 change biome, preview and moisture bytes of spherical biome exports, so they follow the
generator version rule. Terrain, water, slope and flat worlds keep theirs.

## Rejected Alternatives

- Thresholds by latitude with unchanged moisture: deserts stay in equatorial interiors and the maps
  show no belt.
- Savanna and taiga: savanna only splits grassland into two similar colours, taiga is 4 to 6% of the
  land and hard to tell from forest. They can be added after ID 7 later.
- Desert up to the tundra line: sand borders tundra.
- The snow noise reused for tundra: the tundra edge would be a copy of the snow edge.
- Temperature from height, a command option, bands on flat worlds: see Decisions.

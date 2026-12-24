# Design

## Context

`classify` gives grassland to land that is not water, rock, snow, wetland, tundra, forest or desert.
climate-bands rejected savanna as a split of grassland into two similar colours. The owner has now
seen those maps and misses steppe and savanna.

A throwaway prototype split the overview samples of three worlds of generator 0.30.0. Its numbers are
below.

## Goals / Non-Goals

**Goals:** a visible step between desert and forest; no other biome changes; overview and regions agree.

**Non-Goals:** a new climate input, new noise, a command option.

## Decisions

### Two rules inside grassland

`t` is the band value of climate-bands (absolute latitude plus noise). Land that would be grassland is:

1. savanna (ID 8) where `t < 30`;
2. steppe (ID 9) where moisture is below 0.42;
3. grassland (ID 1) otherwise.

All earlier rules stay first, so water, rock, snow, wetland, tundra, forest and desert keep every
sample. The savanna line reads the fine octaves of the noise near the line, as the lines of tundra
and desert do.

On a sphere, dry warm land below 0.30 is desert already. So savanna lies between desert and forest,
and steppe between desert or tundra and grassland.

### Flat and wrapped worlds get steppe only

They have no latitude, so nothing says that land is warm. Moisture exists there, so steppe does too.
This changes `biome.png` of flat worlds. Desert and savanna stay absent.

### Colours

Savanna (186, 168, 66), steppe (206, 206, 150). The first try, (214, 186, 92), was hard to tell from
desert. The overview preview above 128 m per pixel adds both to its 3 x 3 majority.

### Settlements

Towns and villages avoid desert and tundra only. Savanna and steppe come from grassland, so no
settlement moves.

### Seasons

Neither moves with the season.

## Measured with the prototype

Percent of dry land by area:

| World | grassland before | grassland | savanna | steppe | forest | desert |
| --- | --- | --- | --- | --- | --- | --- |
| Earth 42 | 32.8 | 7.5 | 21.0 | 4.3 | 30.2 | 22.6 |
| Earth 7 | 31.0 | 4.9 | 21.9 | 4.2 | 33.1 | 22.8 |
| Flat 256 km, seed 42 | 73.9 | 36.9 | - | 37.0 | 25.5 | - |

Other limits on Earth 42: a savanna line of 25 or 35 degrees gives 18.1% or 23.5% of savanna; a
moisture limit of 0.38 or 0.46 gives 3.0% or 5.7% of steppe. On the flat world the same two limits
give 28.2% and 46.4%.

## Risks / Trade-offs

- [Little steppe on spheres] Most dry land outside the tropics is desert up to 45 degrees. More steppe
  would need a lower desert line, which changes an accepted rule.
- [Speckle] Fine moisture noise mixes neighbouring biomes at an edge, as at the edge of a forest today.
- [Limits are first guesses] Picked on three worlds. Tune on the owner's pictures.
- [Not tried] Regions at 1 m, small spheres, export time.

## Migration Plan

Biome and preview bytes change, so the generator version goes up. Saved projects stay bound to the
version that made them.

## Rejected Alternatives

- A new colour for grassland only: the map would still have one kind of open land.
- Savanna by moisture alone: cold plains would be savanna.
- Steppe on spheres only: flat worlds would keep three quarters of their land in one colour.

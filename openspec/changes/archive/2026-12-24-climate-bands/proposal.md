# Proposal

## Why

A spherical world has snow at its poles and the same grassland and forest everywhere else. Latitude
should show: dry subtropics with deserts, a wet equator and treeless cold land before the snow.

## What Changes

- On spherical worlds, make moisture depend on latitude: wetter near the equator, drier near 25
  degrees, a little wetter near 50.
- Add the biomes desert (ID 6) and tundra (ID 7). IDs 0 to 5 keep their meaning.
- Give the band edges their own irregular noise, so that no edge is a line of latitude.
- Show both on `biome-preview.png` of regions and of the whole-world overview.
- Add no switch. `--biomes` of the new generator version does this; flat and wrapped worlds keep
  their rasters.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `biome-classification`: latitude bands in moisture, two more biome categories.

## Impact

Needs biome-generation merged and archived first. Changes `biomes.py` (noise, rules, colours,
preview smoothing, metadata), the output guides, README, docs and tests. No new dependency, no new
command option, no change to terrain, water, snow, `world.json` or world identity. Consumers of
`biome.png` must accept the IDs 6 and 7.

Out of scope: savanna, taiga and other classes, temperature from height, mountain snow, wind and
rain shadows, bands on flat or wrapped worlds, seasonal desert or tundra, vegetation assets.

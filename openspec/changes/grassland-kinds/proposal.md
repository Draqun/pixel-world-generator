# Proposal

## Why

Grassland is what remains when no other biome rule matches. It covers about a third of the land of an
Earth-sized world and three quarters of a flat one, from the equator to the tundra. So maps read as
"forest or desert". The owner asked for steppe and savanna.

## What Changes

- Split grassland in three: savanna (ID 8) where it is warm, steppe (ID 9) where it is dry but not
  warm, and grassland (ID 1) for the rest.
- Savanna needs latitude, so it exists on spherical worlds only. Steppe exists on all worlds.
- Show both on `biome-preview.png` of regions and of the whole-world overview, in colours that
  differ from desert and grassland.
- Add no switch. `--biomes` of the new generator version does this.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `biome-classification`: two more biome categories, both taken from grassland.

## Impact

Needs climate-bands merged. Changes `biomes.py` (rules, colours, preview smoothing, metadata), the
output guides, README, docs and tests. Moisture, terrain, water, snow, settlements and world identity
do not change. Consumers of `biome.png` must accept the IDs 8 and 9.

Out of scope: taiga, rainforest and other kinds of forest, single trees on the savanna, seasonal
colours, latitude on flat worlds.

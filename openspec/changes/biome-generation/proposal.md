# Proposal

## Why

The agreed map needs environmental categories, not height alone. Settlements and roads later need
slope and moisture to avoid unsuitable ground. The earlier plan was written for one standalone map.
Worlds are now saved projects whose regions and overview must agree, so biomes must be a function of
world position.

## What Changes

- Add an opt-in `--biomes` switch to `region-export` and `world-overview` of hydrology-enabled
  worlds. Default exports keep their files.
- Regions add `slope.png`, `moisture.png`, `biome.png` and `biome-preview.png`, aligned with the
  heightmap.
- Add a whole-world biome overview in `overview-biomes-<season>/` that agrees with regions at overview
  anchors.
- Classify water, grassland, forest, wetland, rock and snow with fixed, recorded rules.
- Make large continents drier far from the sea and behind high ground.
- Draw polar snow on spheres with an irregular edge, and add `--season` to move it.
- Change no terrain or water value.

## Capabilities

### New Capabilities

- `biome-classification`: slope, moisture, biome categories and seasonal snow of a saved world,
  derived from its terrain and water.

### Modified Capabilities

None. Existing exports and their files remain as they are.

## Impact

The world water contract is on main, so nothing blocks this change; archiving
globally-consistent-water is not a prerequisite. Adds one pure module
(`biomes.py`), extends `writer.py`, `world_cli.py`, the output guides and tests. No new dependency,
no new world setting and no change to `world.json`.

Out of scope: the standalone `generate` command, worlds without hydrology, user-tunable biome
controls, climate simulation, wind, vegetation objects and assets. Latitude climate bands (desert,
tundra) are a separate later change.

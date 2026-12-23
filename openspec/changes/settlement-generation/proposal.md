# Proposal

## Why

The owner asked for towns, villages and fortresses placed using the generated geography. The earlier
draft placed them on the single map of the `generate` command, with fixed counts. Exports now come
from saved worlds with hydrology, up to Earth size, cut into regions of one pixel per metre. A
settlement must be the same in every region that shows it, in any export order, and on the world
overview.

## What Changes

- Place towns, villages and fortresses on a fixed world lattice. Each settlement depends only on the
  world and on its own lattice tile, so a region computes only the tiles around it.
- Choose a site from dry, gently sloped land near fresh water, preferring coasts and river joins and
  avoiding wetland and polar snow.
- Mark a bounded set of **major towns** across the whole world. The overview shows these; they are
  the same towns that regions show.
- Add opt-in `--settlements` to `region-export` (`settlements.json`, footprint mask
  `settlements.png`, preview) and to `world-overview` (major towns).
- Replace fixed counts with fixed densities per area: a count for a whole world cannot be met
  without generating the whole world.

## Capabilities

### New Capabilities

- `settlement-placement`: deterministic, geography-aware settlements of a saved world.

### Modified Capabilities

None.

## Impact

Needs biome-generation slices 1 to 3 (fresh-water distance, moisture, snow). Adds a pure
`settlements.py`, the switch, writer and guide support. Terrain, water and biome rasters do not
change, and exports without the switch stay byte-identical. No buildings, streets, population, names
or lore. Roads-and-bridges and border-generation still describe the single map and need their own
revision.

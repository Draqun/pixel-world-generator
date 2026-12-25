# Proposal

## Why

The agreed world includes roads between settlements and bridges where they cross water. The earlier
draft routed them on the single map of the `generate` command, with all settlements known at once.
Exports now come from saved worlds with hydrology, up to Earth size, cut into regions of one pixel per
metre. A region must get its own roads on demand, and overlapping regions must show the same roads.

## What Changes

- Join neighbouring town tiles of the settlement lattice with town roads, villages with lanes to the
  roads of their town tile, and major towns with major roads.
- Route on the ground: gentle slopes, around lakes and sea, meandering like worn tracks, never on a
  visible grid.
- Cross rivers on short straight bridges square to the water, and brooks by fords. Where there is no
  way, make no road.
- Add opt-in `--roads` to `region-export` and `world-overview`: `roads.png` and `roads.json`.

## Capabilities

### New Capabilities

- `transport-network`: roads, bridges and fords of a saved world.

### Modified Capabilities

None.

## Impact

Needs settlement-placement: towns for the first two slices, villages for the third, major towns for
the last. Adds a pure `roads.py`, the switch, writer and guide support. Terrain, water, biome and
settlement outputs do not change. No tunnels, ferries, terrain carving, streets or game scenes.

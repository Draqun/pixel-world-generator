# Proposal

## Why

The owner asked for geographic borders as part of the generated world. The earlier draft assumed one
small map and territory that crosses water only on exported bridges. A saved world can be Earth-sized
and is exported piece by piece, so countries must belong to the world and regions must draw the same
line as the overview.

## What Changes

- Add an opt-in `--borders` switch to region and overview exports.
- Divide the land of a saved world into countries, once, from bounded backbone data. Capitals are
  major towns. The number of countries follows the land area.
- Draw the line along rivers and drainage divides, with an irregular course elsewhere. Any position
  gets its country from one function, so a 1 m region and the overview agree.
- Export `borders.png` (country number per pixel), `borders.json` (countries, capitals, neighbours,
  settlement countries) and a preview.
- Keep every existing file byte-identical.

## Capabilities

### New Capabilities

- `territory-borders`: countries, capitals and borders of a saved world.

### Modified Capabilities

None.

## Impact

Needs settlement-generation slice 1 (major towns). Does not need roads. Adds pure functions in
`borders.py`, a switch, three files and tests. Country names, lore, diplomacy, borders that change
over time and ownership gameplay are out of scope.

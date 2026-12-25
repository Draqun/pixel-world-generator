# transport-network Specification

## Purpose
Joins the settlements of a saved world with roads, bridges and fords, and exports them as data without
changing terrain.

## Requirements

### Requirement: Roads are opt-in
The `--roads` switch SHALL work on region and overview exports of worlds with hydrology, together with
`--settlements`. Without it, every exported file SHALL be byte-identical to before. With it, terrain,
water, biome and settlement outputs SHALL not change.

#### Scenario: Switch omitted
- **WHEN** a region is exported without `--roads`
- **THEN** its files match the previous output byte for byte

#### Scenario: Roads without settlements
- **WHEN** `--roads` is given without `--settlements`
- **THEN** the request is rejected before anything is written

### Requirement: Roads belong to the world, not the request
A road SHALL depend only on the world, the versioned constants and the lattice tiles near it. Pixels
shared by two exports of the same kind SHALL be equal, and their records SHALL differ only in pixel
coordinates and clipping.

#### Scenario: Overlapping regions
- **WHEN** two overlapping regions are exported in either order
- **THEN** `roads.png` is equal where they overlap

### Requirement: Neighbours, villages and major towns are joined
Neighbouring town tiles SHALL be joined by the relative neighbourhood rule over their nodes. Each
village SHALL get a lane to the roads of its town tile. Neighbouring major towns SHALL be joined by
major roads. A road SHALL end at the footprint edge of a settlement it serves.

#### Scenario: Village in a tile without a town
- **WHEN** a village's town tile has no town
- **THEN** its lane leads to the roads or the node of that tile

### Requirement: Roads follow the ground
A road SHALL prefer gentle slopes and SHALL not cross sea, lake or ground steeper than 30 degrees.
Its line SHALL be a curve without grid steps. Roads that share ground SHALL run as one line.

#### Scenario: Lake in the way
- **WHEN** the coarse route of a road runs into a fine lake
- **THEN** the road bends round it on dry ground

#### Scenario: Two roads towards one town
- **WHEN** two roads use the same ground
- **THEN** they join into one line

### Requirement: No way means no road
Where the box of two tiles holds no dry way apart from river crossings, no road SHALL be made between
them. There SHALL be no ferry, sea bridge or lake bridge. A stretch without a dry way SHALL leave a
gap that is listed in `roads.json`.

#### Scenario: Island
- **WHEN** sea lies between two neighbouring nodes and no land joins them
- **THEN** no road is written for that pair

### Requirement: Rivers are crossed by bridges and fords
A road SHALL cross a river at a right angle to its course. Water up to 2 m wide SHALL be a ford. Wider
water SHALL have a straight bridge with both ends on dry ground, at most 100 m long. No bridge SHALL
stand within 20 m of a river join. Roads that cross at one place SHALL share one bridge or ford. A road
that meets a river near its source SHALL prefer a crossing to a longer way round the source.

#### Scenario: River crossing
- **WHEN** a road meets a river 8 m wide
- **THEN** a bridge record matches the bridge pixels and both ends are dry

#### Scenario: Brook
- **WHEN** a road meets a brook 1 m wide
- **THEN** the crossing is a ford

### Requirement: Roads stay out of water beside their crossings
No part of a road beside its bridges and fords SHALL lie in water where the search finds a way without.
No road SHALL cross itself.

#### Scenario: Two brooks side by side
- **WHEN** a second brook runs close to a ford
- **THEN** the road crosses both on fords, or goes round one of them

#### Scenario: Ford behind the road
- **WHEN** the only ford lies behind the place where a road meets a brook
- **THEN** the road turns off to it earlier and makes no loop

### Requirement: The overview shows major roads
`world-overview --roads` SHALL publish the major road lines. In every town tile that a line crosses, and
does not only clip, regions SHALL draw a major road: through the town if its area lies near the line, else
through a point of the line.

#### Scenario: Region on a major road
- **WHEN** a region is exported in a tile crossed by an overview line
- **THEN** the roads of that tile include a major road, unless fine water leaves no dry way

### Requirement: Road files are consistent
`roads.png` SHALL be aligned with the heightmap: 0 none, 1 lane, 2 road, 3 major, 4 bridge, 5 ford.
No pixel on water SHALL be 1, 2 or 3. `roads.json` SHALL list roads, bridges and fords sorted by
stable IDs that do not depend on the export, and every reference SHALL resolve.

#### Scenario: Overlay
- **WHEN** a bridge record lies inside a region
- **THEN** the pixels between its ends are 4

### Requirement: Road generation is reproducible
Roads SHALL use only named random streams and recorded constants. Repeated exports SHALL be
byte-identical. A change to lane or major road rules SHALL not move any settlement.

#### Scenario: Repeat export
- **WHEN** the same export runs twice
- **THEN** every file hash matches

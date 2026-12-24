# settlement-placement Specification

## Purpose
Places towns, villages and fortresses on a saved world using its geography, and exposes stable
entities for later roads, territories and external map consumers.

## Requirements

### Requirement: Settlements are opt-in
The `--settlements` switch SHALL be available on region and overview exports of worlds with
hydrology. Without it, every exported file SHALL be byte-identical to before. With it, terrain,
water and biome rasters SHALL not change.

#### Scenario: Switch omitted
- **WHEN** a region is exported without `--settlements`
- **THEN** its files match the previous output byte for byte

#### Scenario: World without hydrology
- **WHEN** `--settlements` is used on a world without hydrology
- **THEN** the request is rejected before anything is written

### Requirement: Settlements belong to the world, not the request
Each settlement SHALL be derived only from the world, the versioned constants and its own lattice
tile and that tile's town tile. Its ID, kind and position SHALL be the same in every export that
contains it, in any export order.

#### Scenario: Overlapping regions
- **WHEN** two regions that overlap are exported in either order
- **THEN** every settlement touching the overlap has the same record apart from pixel coordinates
  and the centre height read from the export

#### Scenario: Season change
- **WHEN** a sphere is exported in two seasons
- **THEN** its settlements are identical

### Requirement: Settlements occupy suitable land
A centre SHALL be above the sea and more than 24 m from lake or river water. Its slope on the site
grid SHALL be within the limit of its kind, and the required share of its footprint disc SHALL be
dry and within that limit. Towns and villages SHALL NOT stand on desert or tundra: such ground counts
as unfit for their centre and for the required share. Fortresses MAY stand there. The biome SHALL be
that of the land without snow. A tile with no such site SHALL stay empty.

#### Scenario: Unfit tile
- **WHEN** every candidate of a tile is wet or too steep
- **THEN** the tile has no settlement and no constraint is relaxed

#### Scenario: Desert or tundra
- **WHEN** every candidate of a town tile lies on desert or tundra, under snow or not
- **THEN** the tile has no town

#### Scenario: Fortress in the desert
- **WHEN** a fortress tile lies on desert or tundra and is otherwise fit
- **THEN** its fortress stands there

### Requirement: Site choice follows geography
Town and village scoring SHALL favour fresh water nearby, level ground, coast and river joins, and
SHALL penalise wetland and polar snow. Fortress scoring SHALL favour height above the surroundings.
Water distance used in scoring SHALL not exceed 128 m.

A village SHALL also look for a site on rivers finer than the backbone, anywhere in the middle of its
own tile. The box of a town or fortress SHALL be chosen from backbone data only.

#### Scenario: Village on a small river
- **WHEN** the only rivers in the middle of a village tile are ones that the backbone does not show
- **THEN** places on them are among those its box is chosen from, the same in every region and order

#### Scenario: Water preference
- **WHEN** two town candidates differ only in distance to fresh water
- **THEN** the nearer one scores no lower

#### Scenario: Wider query
- **WHEN** a site is scored with water queried for a larger area
- **THEN** the chosen position is unchanged

### Requirement: Density and separation are fixed
Town, village and fortress tiles SHALL hold at most one settlement of their kind, present with the
recorded chance. A footprint SHALL lie inside its own tile. A fortress within 600 m of its town,
and a village within 500 m of its town tile's town or fortress, SHALL be dropped. A dropped fortress
SHALL NOT drop a village.

#### Scenario: No overlap
- **WHEN** neighbouring tiles both hold settlements
- **THEN** their footprint discs do not overlap

### Requirement: Major towns appear on the overview
Every block of town tiles SHALL name at most one major tile from backbone data. The overview export
SHALL list exactly the towns of those tiles that have a fitting site, at the same positions that
regions give them. It SHALL be published as its own overview variant that changes no other export, and
its preview SHALL mark every listed town. The command SHALL report on standard error how many tiles it
will search before the first one.

#### Scenario: Overview and region agree
- **WHEN** a region is exported around a town listed on the overview
- **THEN** the region lists the same ID and world position with `major` set

#### Scenario: Bounded list
- **WHEN** an Earth-sized world is exported
- **THEN** the overview lists no more than 96 towns

#### Scenario: Export order
- **WHEN** a region and the settlement overview are exported in either order
- **THEN** the files of both are the same and earlier exports keep their bytes

#### Scenario: Towns that crowd
- **WHEN** the markers of two towns in different pixels overlap on the preview
- **THEN** the dot at the listed pixel of each stays visible

### Requirement: Footprints are exported as a mask
A region export SHALL write `settlements.png`, aligned with the heightmap, with 0 none, 1 village,
2 town and 3 fortress. A footprint pixel SHALL be within the kind's radius, dry, and within the
kind's natural slope limit. Heights SHALL not be levelled.

#### Scenario: River through a town
- **WHEN** a river crosses a town's disc
- **THEN** its water pixels are 0 in the mask

### Requirement: Settlement records are stable references
`settlements.json` of a region SHALL list, sorted by ID, every settlement whose footprint disc touches
it. A record SHALL hold ID, kind, major flag, world position, pixel position, radius, centre
height, coast flag and fresh-water distance. The centre height of an overview record SHALL be null,
because an overview sample is not the ground of a town. The ID SHALL be made of kind and tile address.

#### Scenario: Overlay
- **WHEN** a record has pixel x=12 and y=34 inside the export
- **THEN** its centre is heightmap row 34, column 12

#### Scenario: Centre outside the region
- **WHEN** only the edge of a footprint lies in the region
- **THEN** the settlement is listed and its centre height is null

### Requirement: Placement is reproducible and isolated
Placement SHALL use only named random streams extended with the tile address. Metadata SHALL record
the constants used. Repeated exports SHALL be byte-identical, and a change to village or fortress
rules SHALL not move any town.

#### Scenario: Repeat export
- **WHEN** the same export runs twice
- **THEN** every file hash matches

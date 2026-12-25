# territory-borders Specification

## Purpose
Divide the land of a saved world into countries with natural borders that are the same in every export.

## Requirements

### Requirement: Borders are opt-in
The `--borders` switch SHALL be available on region and overview exports of worlds with hydrology.
Without it, every exported file SHALL be byte-identical to before. With it, the other files SHALL not
change.

#### Scenario: Switch omitted
- **WHEN** a region is exported without `--borders`
- **THEN** its files match the previous output byte for byte

#### Scenario: World without hydrology
- **WHEN** `--borders` is used on a world without hydrology
- **THEN** the request is rejected before anything is written

### Requirement: Countries belong to the world, not the request
Countries, capitals and the country of any position SHALL be derived only from the world and the
versioned constants. They SHALL be the same in every export, in any export order and at any pixel
size.

#### Scenario: Overlapping and adjoining regions
- **WHEN** two regions that overlap or touch are exported in either order
- **THEN** every shared position has the same country and the line continues across the edge

#### Scenario: Overview and region
- **WHEN** a region holds the centre of an overview pixel
- **THEN** that position has the same country in both

### Requirement: Capitals are major towns
Each country SHALL have one capital, a major town of the world, and the capital SHALL lie in that
country. The number of countries SHALL follow the land area, be at least 2 where two or more
major tiles have a town site, and above 2 never exceed 0.6 of the major tiles, rounded.

#### Scenario: No major town
- **WHEN** a world has no major town
- **THEN** there are no countries and every pixel of `borders.png` is 0

### Requirement: All land belongs to one country
Every position that is not sea SHALL belong to exactly one country, including lakes, rivers and
islands. Sea SHALL belong to none.

#### Scenario: Island without a capital
- **WHEN** an island has no capital
- **THEN** it belongs to a country that reaches it over sea

### Requirement: Borders look natural
A border SHALL not follow the raster or backbone grid as straight runs, right angles or stairs, and
SHALL not leave detached specks larger than a few pixels. It SHALL prefer backbone rivers and drainage
divides.

#### Scenario: Wrap join and cube edge
- **WHEN** a border crosses the longitude join or a cube-face edge
- **THEN** it continues without a break

### Requirement: The line follows its river at every scale
Where the border runs along a backbone river, it SHALL follow the course of that river as exported, so
that the two banks belong to different countries at 1 m as on the overview.

#### Scenario: River border in a region
- **WHEN** a 1 m region holds a river stretch of a border
- **THEN** the line lies in the river

### Requirement: Border files are consistent
`borders.png` SHALL be uint8 of the heightmap's size, 0 for sea and otherwise a country value.
`borders.json` SHALL list every country of the world with its ID, value, capital and neighbours, and
a value SHALL mean the same country in every export. `neighbours`
SHALL follow the drawn line on land, not the mesh triangle labels.

#### Scenario: Value lookup
- **WHEN** a pixel of `borders.png` is not 0
- **THEN** `borders.json` has exactly one country with that value

### Requirement: Settlements have a country
With `--settlements`, `borders.json` SHALL give every listed settlement the country at its centre,
also when its footprint reaches across the line.

#### Scenario: Town next to the line
- **WHEN** a town's centre lies close to a border
- **THEN** its country is the country of its centre and `settlements.json` is unchanged

### Requirement: Border generation is reproducible
The same world and generator version SHALL produce identical border files. Border randomness SHALL use
its own named streams, so other layers do not change.

#### Scenario: Repeat
- **WHEN** the same export is run twice
- **THEN** the file hashes match

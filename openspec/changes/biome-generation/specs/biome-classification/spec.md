# Spec Delta

## Purpose

Classifies the land of a saved world from measurable inputs, so that regions and the world overview
show the same persistent slope, moisture, biomes and seasonal snow.

## ADDED Requirements

### Requirement: Biome layers are opt-in and leave existing output unchanged
`region-export` and `world-overview` SHALL add biome layers only when asked with `--biomes`, and only
for hydrology-enabled worlds. Without the switch, and for every world without hydrology, exported
files SHALL be byte-identical to those without this capability, apart from a recorded generator
version change. Biome layers SHALL NOT change terrain, water, `world.json` or world identity.

#### Scenario: Same region with and without biomes
- **WHEN** the same rectangle is exported with and without biome layers
- **THEN** its heightmap PNG, R16 and water layers have identical bytes

#### Scenario: World without hydrology
- **WHEN** biome layers are requested for a world without hydrology
- **THEN** the command fails with an explanation before writing anything

### Requirement: Biomes depend only on the world and the position
Slope, moisture and biome values SHALL NOT depend on region bounds, request order, caches or other
exports. Identical inputs, including the season, SHALL produce byte-identical files. Climate noise
and snow-edge noise SHALL come from their own named random streams. Biome noise SHALL have no
preferred direction, so that no lattice shows as straight edges or square corners.

#### Scenario: Edges follow no lattice
- **WHEN** level lines of the biome noise are compared with the lattice it is drawn on
- **THEN** they run along the lattice about as often as across it

#### Scenario: Adjacent and overlapping regions
- **WHEN** an area is exported whole, as adjacent tiles and as overlapping requests
- **THEN** matching samples have equal slope, moisture and biome values

#### Scenario: Wrapped and spherical seams
- **WHEN** neighbouring exports cross a wrap join, a cube-face edge or a pole
- **THEN** matching samples on the same grid agree

### Requirement: Slope respects the metre scale
`slope.png` SHALL hold the angle of the exported heightmap from central differences one metre
apart, encoded from 0 to 90 degrees into 0 to 255. One-sided differences SHALL be used only at real
world edges.

#### Scenario: Known ramp
- **WHEN** a synthetic surface rises one metre per horizontal metre
- **THEN** its slope is 45 degrees before quantization

#### Scenario: Region edge
- **WHEN** two adjacent regions are exported
- **THEN** the slope along their shared edge equals that of one region covering both

#### Scenario: Largest region
- **WHEN** a 1024 by 1024 region is exported with biome layers
- **THEN** the extra context does not make it exceed the sample budget

### Requirement: Moisture is a recorded deterministic proxy
Moisture SHALL lie in zero to one and SHALL combine a coordinate-keyed climate field, proximity to
lake and river water within 128 metres, varied by the wetland noise, and the dryness of the interior. Sea SHALL NOT count as fresh water. `moisture.png` SHALL
encode it into 0 to 255.

#### Scenario: Freshwater proximity
- **WHEN** two positions have equal climate, dryness and wetland-noise values
- **THEN** the one closer to fresh water has moisture no lower than the other

#### Scenario: Far from water
- **WHEN** a position is more than 128 metres from all lake and river water
- **THEN** fresh water adds nothing to its moisture

### Requirement: Land cut off from the sea is drier
Dryness SHALL be a deterministic field computed once per world on the water backbone from the
distance over land to the sea, made longer by climbing high ground. It SHALL NOT need regional
context and SHALL be continuous across wrap joins and cube seams. It SHALL shift moisture by its
difference from the average land, weaken on worlds smaller than the recorded size, and be zero on a
world without sea. It SHALL NOT be described as wind or climate simulation.

#### Scenario: Behind a ridge
- **WHEN** two synthetic lowlands are equally far from the sea and a ridge separates one of them
- **THEN** the one behind the ridge is drier

#### Scenario: Farther inland
- **WHEN** two positions on flat land differ only in their distance from the sea
- **THEN** the farther one is at least as dry as the nearer one

#### Scenario: Small world
- **WHEN** a 16 km world has hills
- **THEN** dryness changes its moisture by no more than the recorded size factor allows

#### Scenario: Overview and region
- **WHEN** an overview and a region sample the same anchor
- **THEN** they use the same dryness

### Requirement: Polar snow has an irregular edge
On spherical worlds snow SHALL cover both polar areas, and its edge SHALL follow coordinate-keyed
noise around the seasonal snow line, so that it is never a line of latitude. Flat worlds SHALL have
no snow.

#### Scenario: Edge of the cap
- **WHEN** the snow edge is traced around a pole
- **THEN** its latitude varies with longitude within the recorded bound

#### Scenario: Flat world
- **WHEN** biomes of a flat world are exported
- **THEN** no sample is snow

### Requirement: Season is a view of the same world
`region-export` and `world-overview` with `--biomes` SHALL accept
`--season spring|summer|autumn|winter`, with northern-hemisphere names and spring as the default.
The season SHALL change only snow and what snow covers, SHALL be recorded in metadata, and SHALL NOT
change `world.json`, world identity, terrain, water, slope or moisture. Exports of different seasons
SHALL coexist.

#### Scenario: Northern summer and winter
- **WHEN** the season is summer
- **THEN** the northern snow area is smaller and the southern one larger than in spring
- **AND** winter does the opposite

#### Scenario: Spring and autumn
- **WHEN** the same area is exported for spring and for autumn
- **THEN** the rasters are identical and each export records its own season

#### Scenario: Flat world season
- **WHEN** a season other than spring is requested for a flat world
- **THEN** the command fails with an explanation before writing anything

#### Scenario: Season without biomes
- **WHEN** a season other than spring is requested without `--biomes`
- **THEN** the command fails before writing anything

### Requirement: Every sample has one documented biome
`biome.png` SHALL assign one of water (0), grassland (1), forest (2), wetland (3), rock (4) or snow
(5) to every pixel, with water first. Rock SHALL be ground where the slope of the land before water
carving, from central differences of samples 8 m to each side, is at least 7 degrees. Snow SHALL follow the polar snow rule. Thresholds and precedence SHALL be recorded in metadata.

#### Scenario: Water overrides
- **WHEN** a water sample also satisfies a rock or snow rule
- **THEN** its biome is water

#### Scenario: River bank
- **WHEN** water carving makes a steep bank on gentle ground
- **THEN** `slope.png` shows the bank and the bank is not classified as rock

#### Scenario: Fine detail alone
- **WHEN** the land is steeper than 7 degrees over one metre but not over 16 m
- **THEN** it is not classified as rock

#### Scenario: Thresholds
- **WHEN** synthetic samples sit exactly on each threshold
- **THEN** they are classified as the recorded rules state

### Requirement: The overview agrees with regions at anchors
A biome overview SHALL evaluate the same rules, for the same season, at overview sample centres, and
SHALL be published as a separate variant that rewrites nothing. Moisture and biome at an anchor SHALL
equal those of every region of the same season that samples it, and water finer than the backbone
SHALL NOT change them. Spherical worlds MAY differ only where slope is within the projection scale
error of a threshold.

#### Scenario: Region before overview
- **WHEN** a region sampling an anchor is exported before or after the biome overview
- **THEN** its moisture and biome at that sample equal the overview's

#### Scenario: Finer water beside an anchor
- **WHEN** a refined river passes within 128 metres of an anchor
- **THEN** the overview and the region still agree at the anchor

#### Scenario: Add biomes later
- **WHEN** a biome overview of any season is added to a project that already has overviews and
  regions
- **THEN** their files and hashes stay unchanged

# Spec Delta

## ADDED Requirements

### Requirement: Spherical worlds have latitude bands
On spherical worlds a band value SHALL be the absolute latitude plus an offset from coordinate-keyed
noise of its own named random stream, within a recorded bound, so that no band edge is a line of
latitude. Moisture SHALL add a recorded function of the band value: wetter near the equator than
without it and drier in the subtropics. Height SHALL NOT change the band value. Flat and wrapped
worlds SHALL have no band value.

#### Scenario: Irregular band edge
- **WHEN** a band edge is traced around the world
- **THEN** its latitude varies with longitude within the recorded bound

#### Scenario: Equator and subtropics
- **WHEN** two positions have equal climate, dryness, water distance and water noise, one with a band
  value near 0 and one near 25 degrees
- **THEN** the one near the equator has moisture no lower

#### Scenario: Flat or wrapped world
- **WHEN** biomes of a flat or wrapped world are exported
- **THEN** slope, moisture, biome and preview rasters are those without latitude bands

#### Scenario: Seasons
- **WHEN** the same area is exported for two seasons
- **THEN** moisture is identical and biomes differ only where snow does

## MODIFIED Requirements

### Requirement: Every sample has one documented biome
`biome.png` SHALL assign one of water (0), grassland (1), forest (2), wetland (3), rock (4), snow (5),
desert (6) or tundra (7) to every pixel, with water first. Rock SHALL be ground where the slope of the land
before water carving, from central differences of samples 8 m to each side, is at least 7 degrees. Snow SHALL follow the polar snow rule. Tundra SHALL cover land that is cold by the band
value and is not rock, snow or wetland. Desert SHALL cover dry land below a recorded band value that
matches no earlier rule. Flat and wrapped worlds SHALL have neither desert nor tundra. Thresholds,
precedence and the legend SHALL be recorded in metadata.

#### Scenario: Water overrides
- **WHEN** a water sample also satisfies a rock, snow, tundra or desert rule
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

#### Scenario: Snow melts off tundra
- **WHEN** a season moves the snow line poleward over cold land
- **THEN** the uncovered land that is not rock or wetland is tundra

#### Scenario: Cold dry land
- **WHEN** land is dry and at or beyond the desert limit but not cold
- **THEN** it is grassland

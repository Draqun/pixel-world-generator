# Spec Delta

## MODIFIED Requirements

### Requirement: Every sample has one documented biome
`biome.png` SHALL assign one of water (0), grassland (1), forest (2), wetland (3), rock (4), snow (5),
desert (6), tundra (7), savanna (8) or steppe (9) to every pixel, with water first. Rock SHALL be
ground where the slope of the land before water carving, from central differences of samples 8 m to each
side, is at least 7 degrees. Snow SHALL follow the polar snow rule. Tundra SHALL cover land
that is cold by the band value and is not rock, snow or wetland. Desert SHALL cover dry land below a
recorded band value that matches no earlier rule. Land that matches none of these rules is open land:
savanna SHALL cover it below a recorded band value, steppe SHALL cover the rest of it below a recorded
moisture, and grassland SHALL cover what remains. Flat and wrapped worlds SHALL have no desert, tundra
or savanna. Thresholds, precedence and the legend SHALL be recorded in metadata.

#### Scenario: Water overrides
- **WHEN** a water sample also satisfies a rock, snow, tundra, desert, savanna or steppe rule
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
- **THEN** it is steppe

#### Scenario: Warm open land
- **WHEN** land on a spherical world is too moist for desert, too dry for forest and below the savanna limit
- **THEN** it is savanna

#### Scenario: Flat or wrapped world
- **WHEN** open land of a flat or wrapped world is below the steppe moisture
- **THEN** it is steppe, and no sample of that world is savanna

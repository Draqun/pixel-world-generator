# globe-preview Specification

## Purpose
Shows a saved spherical world as a globe, so that shapes near the poles can be judged.

## Requirements

### Requirement: A globe is drawn from a saved overview
`world-globe` SHALL draw a globe from the preview or height file of an overview already saved in the
project, chosen as terrain, major water or biomes of a season. It SHALL NOT generate world data and
SHALL NOT change any existing file. It SHALL fail before writing when the overview is missing, when
its file differs from the recorded hash, or when the world is not spherical.

#### Scenario: Missing overview
- **WHEN** a globe is requested for an overview that was not exported
- **THEN** the command fails and names the command that exports it

#### Scenario: Flat or wrapped world
- **WHEN** a globe is requested for a flat or wrapped world
- **THEN** the command fails with an explanation before writing anything

### Requirement: The picture shows the whole sphere
`globe.png` SHALL hold four orthographic views: centred on the requested longitude and latitude, on the
opposite point, on the north pole and on the south pole. Its size SHALL follow from the size of the
source overview.

#### Scenario: Chosen centre
- **WHEN** a longitude and latitude are requested
- **THEN** the centre of the first view shows the source at that position

#### Scenario: Seam and poles
- **WHEN** a view crosses longitude 180 degrees or a pole
- **THEN** the picture continues with the neighbouring source samples

### Requirement: Globe exports are recorded and reproducible
A globe export SHALL be published once in its own directory, indexed in `coverage.json`, with
metadata that records the source file and its hash and every drawing parameter, and with a
`README.md` that describes its files. Identical source and parameters SHALL give byte-identical files.

#### Scenario: Repeat
- **WHEN** the same globe is drawn in two copies of a project
- **THEN** all its files have equal bytes

#### Scenario: Existing globe
- **WHEN** a globe with the same metadata already exists
- **THEN** the command refuses to replace it

### Requirement: The viewer is one self-contained file
With `--html`, the export SHALL also hold `globe.html`, which turns the globe by mouse and keyboard in
a browser. It SHALL contain its image and code and SHALL NOT load anything from a server or another
file. Without `--html` no HTML SHALL be written.

#### Scenario: Offline
- **WHEN** the file is opened from disk without network
- **THEN** the globe is shown and can be turned

#### Scenario: Browser without support
- **WHEN** the browser cannot draw it
- **THEN** the page says what it needs

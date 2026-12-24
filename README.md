# pixel-world-generator

Seeded world map generator. 1 px = 1 m. Python.

Same seed + same generator version = same world.

## Direction and current status

Terrain, water and the interactive terminal interface are implemented. The CLI and Python API support
persistent world projects, coarse overviews and aligned regional terrain exports: start with a
whole-world overview or only a needed region, save the project, then generate more areas of the
same world without changing existing terrain.
An island is a geography choice; the existing standalone command keeps its island default.
World commands support overview selection by pixel coordinates and direct regional exports.
The interactive terminal form continues to generate standalone maps.

See [the roadmap](docs/roadmap.md), [planning decisions](openspec/roadmap.md) and
[world project proposal](openspec/changes/archive/2026-11-16-planetary-world-regions/proposal.md).
World-linked water is opt-in: [hydrology](docs/world-hydrology.md) conditions the terrain of
enabled worlds, adds an optional major-water overview and exports detailed regional water. The
remaining stages follow: biomes,
settlements, roads and bridges, then borders. Existing downstream proposals target single maps.

## Usage

```sh
make generate SEED=42 SIZE=256          # writes terrain, water and metadata layers
make generate SEED=42 OUT=out/island42  # SIZE defaults to 1024
make interactive                       # configure and preview with a terminal form
make generate SEED=42 ARGS="--sea-level 0.3 --river-threshold 128"
```

`--seed` is required. `--height-range` (default 400) is how many metres the full 16-bit range
spans; it affects water depths but not terrain pixels. Same seed, generator version and parameters give byte-identical files on the
same platform; `metadata.json` records the seed, generator version and every parameter.
`heightmap.png` is 16-bit grayscale, 1 px = 1 m; `heightmap.r16` holds the same values as a
headerless little-endian uint16 raw file (row-major, top row first), the format Godot terrain addons
import as R16/RAW; `preview.png` is the same image in 8 bits.
Each new output includes an English `README.md` with a file table, grayscale and water-label
interpretation, dimensions, metre scale, vertical decoding and omitted layers.

`make interactive` opens a keyboard- and mouse-accessible form. Tab moves between fields;
choose a size preset or enter a custom size, enter a seed, and review the explained settings.
Select Generate to review the seed, size and output path before writing; existing generated files
require explicit confirmation before replacement. The layer selector offers existing terrain and
water images for terminal preview or opening in the system viewer. Generation runs in the background.

## Terrain

Fractal noise, an island mask, then grid erosion (stream-power incision along D8 flow plus thermal
relaxation). Preview of seed 42 at 512 px, 50 erosion iterations: `docs/terrain-seed42.png`.

Erosion defaults (`erosion_strength=0.04`, `erosion_talus=0.004`, 50 iterations) were tuned by eye
on seed 42. Stronger values (about 0.1) flatten basins into plateaus.

Measured on one machine, seed 42, 50 iterations: 512 px about 2 s, 1024 px 9.6 s, 2048 px 48 s.
Erosion dominates and grows with pixel count, so 4096 px is expected to take minutes.

## Changelog and releases

Every PR adds an English Markdown fragment in `changelog.d/`: `<issue>.added.md`,
`<issue>.changed.md`, `<issue>.fixed.md` or `<issue>.removed.md`. Without an issue use a unique
name such as `+release-automation.added.md`. Do not edit generated changelog entries by hand.

```sh
make changelog-draft                       # preview only
make changelog-check TARGET_BRANCH=main    # compare against origin/main
make release-check                        # validate local release prerequisites
make build                                # wheel and sdist in dist/
```

Fetch the target branch before checking fragments. The `Checks and changelog` Actions job runs
`make check` and checks fragments against the actual PR base, including stacked PRs. Configure
it as a required check in branch protection if merges must be blocked on failure.

To release, first merge the intended version in both `pyproject.toml` and
`src/pixel_world/__init__.py` (format `X.Y.Z`). Algorithm changes require a generator version
bump. In GitHub Actions, manually run **Release** on **main**. The workflow runs checks, consumes
fragments into `CHANGELOG.md`, commits that change, atomically pushes main and tag `vX.Y.Z`, and
creates a GitHub Release with wheel and sdist attachments. Existing tags are never overwritten.
Nothing is published to PyPI. Local changelog assembly is `make changelog-build`.

The workflow uses the built-in `GITHUB_TOKEN` with `contents: write`; repository rules must
permit its release commit on main. No additional secret is needed. A concurrent update to main
causes publication to fail without overwriting the newer commit.

If the commit and tag were pushed but GitHub Release creation failed, keep the tag. Check out
that tag in a clean checkout, rebuild with `make build`, copy its changelog section to a notes
file, and finish the release (replace the example version):

```sh
gh release create v0.1.0 dist/* --verify-tag --title v0.1.0 --notes-file release-notes.md
```

If the release already exists but an upload failed, attach the missing files with
`gh release upload v0.1.0 dist/*` instead. Do not rerun the full workflow or move the tag.

## Water

The water datum defaults to `sea_level=0.2`, a fraction of `height_range_m` in the
range [0, 1). Metadata records `sea_level_m` in metres above the encoded height
minimum; sea-relative elevation is height in metres minus this datum. The default
`min_lake_depth_m=1.0` is a minimum retained depth in metres (non-negative).
`water.png` is an aligned 8-bit grayscale category layer: 0 dry, 1 sea, 2 lake,
3 river. Metadata records this legend and all controls. Set the datum and lake
depth with `--sea-level` and `--min-lake-depth`; set the positive integer river
threshold in square metres and maximum width in pixels with `--river-threshold`
and `--max-river-width`. Pass these options through `ARGS` as shown above.

River centrelines start at a contributing area of 256 m² by default. Each cell
counts itself and all upstream cells exactly. The display widens channels in
steps based on the base-2 logarithm of area divided by the threshold, capped by
`max_river_width` (default 9 pixels). This is a map symbol, not an excavated bed
or a hydraulic simulation. Sea and lakes take precedence over the symbol.

Run `make water-benchmark` to measure seed 42 at 1024 and 2048 and write
`out/water-preview-1024.png` and `out/water-preview-2048.png`. These diagnostic
images show sea in dark grey, lakes in light grey and rivers in white over the
terrain. Reference run on Linux x86-64, Intel i7-13800H, Python 3.13.8 and
NumPy 2.3.3, default parameters (peak RSS covers the complete process):

| Size | Terrain | Water | Peak RSS |
| --- | ---: | ---: | ---: |
| 1024 | 11.65 s | 6.13 s | 131.0 MiB |
| 2048 | 52.81 s | 24.38 s | 398.7 MiB |

## License

MIT, see `LICENSE`.

## World project foundation

The world-project API and CLI provide persisted definitions, coordinate conversions, coarse
overviews and aligned regional terrain exports. The existing `make generate` and
`make interactive` workflows still generate standalone islands.

A project contains:

- `world.json`: the immutable definition and its SHA-256 `world_id`. It records the seed,
  generator/schema/coordinate versions, geometry, metre dimensions or radius, starting extent and geography,
  vertical minimum/range, absolute sea datum, overview resolution, numeric generation parameters
  and the fully expanded hydrology definition (`model` is `none` unless enabled).
  Numeric parameters remain reserved configuration; the current coarse field has fixed, versioned rules.
- `coverage.json`: separately versioned, canonically ordered completed areas and relative artifact
  paths with SHA-256 hashes. Adding coverage checks completed artifact hashes, preserves existing
  records and atomically replaces only this index. Each region's metadata records its bounds
  and projection.

Developer API (no raster is required to create or reopen a project):

```python
from pathlib import Path
from pixel_world.world import WorldDefinition
from pixel_world.writer import create_project, load_project

world = WorldDefinition(
    seed=42,
    geometry="flat",
    geography="region",
    width_m=16_000_000,
    height_m=16_000_000,
    boundary="wrap_x",
)
project = create_project(Path("out/story-world"), world)
project = load_project(Path("out/story-world"), expected=world)
position = project.definition.flat_position(-1, 200)  # (15_999_999, 200) metres
```

For a sphere use `geometry="sphere"`, `radius_m=6_000_000`, and leave planar dimensions absent.
The `bounded` boundary field is unused for spheres; spheres have no physical boundary. Flat
worlds accept `bounded` or east-west periodic `wrap_x`; y never wraps. Flat positions are in
half-open `[0, width_m)` and `[0, height_m)` intervals, with origin at top left, x right and y down.
Geography must be explicit (`world`, `region`, `island`, `peninsula` or `continent`); it is recorded
intent interpreted by the coarse geography field. Project directories must be new. Loading
with incompatible expected settings, unknown versions, incomplete definitions or invalid coverage
fails without writing. Project writes currently require one process per project.

Physical world dimensions, coordinate origin, seed, versions, vertical encoding and geography
are fixed at project creation. Generating further coverage materializes more of that world
without stretching existing terrain or moving the origin. Starting with an overview or only a region
uses this same saved definition. A later overview must use the original field and sampling
rules. Caches and in-memory state are disposable. Copies with identical definitions share their
content identity but can be continued independently. Reproduction is guaranteed on the same
platform and supported generator version; unsupported versions require their recorded generator.

### Coordinate convention, version 1

Sphere coordinates use degrees of longitude east and latitude north, with longitude normalized
to `[-180, 180)` and pole longitude canonicalized to zero. Cartesian x points to longitude 0,
y to longitude 90 east, and z north. `pixel_world.coordinates` converts these positions to a
normalized cube-sphere atlas. A face has `u,v` in `[-1,1]`, mapped to the normalized vector
`normal + u * right + v * down`:

| Face | Normal | Right | Down |
| --- | --- | --- | --- |
| +x | (1,0,0) | (0,1,0) | (0,0,-1) |
| -x | (-1,0,0) | (0,-1,0) | (0,0,-1) |
| +y | (0,1,0) | (-1,0,0) | (0,0,-1) |
| -y | (0,-1,0) | (1,0,0) | (0,0,-1) |
| +z | (0,0,1) | (0,1,0) | (1,0,0) |
| -z | (0,0,-1) | (0,1,0) | (-1,0,0) |

The largest absolute Cartesian component selects the face; ties belong to x before y before z
(with absolute tolerance `1e-15` on unit vectors for roundoff). `canonical_cube` gives edges and
corners one owner. Cube face coordinates are dimensionless, not a globally uniform metre grid.
`surface_distance` measures great-circle distances using the recorded sphere radius.

`local_to_lonlat` and `lonlat_to_local` define an azimuthal equidistant local projection with a
fixed world anchor, x east/right, y south/down. Adjacent tiles must share the same anchor and
orientation. At poles the canonical zero-longitude meridian fixes orientation. Radial distances
are exact; at radius `d`, maximum tangential scale excess is `(d/R)/sin(d/R) - 1`. Conversions
reject points exceeding 1% scale excess. An export must check the most distant grid corner and
record the anchor and maximum error; this slice provides conversions, not an export raster.
Global overviews will have a separately recorded projection and resolution.

Run the foundation checks with:

```sh
make test ARGS="tests/test_world.py tests/test_coordinates.py"
make check
```


### Coarse overview and geography

`WorldDefinition.extent` records whether the starting workflow is `world` (default) or `region`.
It is independent of physical world dimensions and `geography`: local unforced `region`, unforced
`world`, `island`, `peninsula` or `continent`. Changing only starting extent does not change terrain.
New projects can still be created without an overview. Geography envelopes are anchored in world
coordinates and never fitted to the bounds of a requested export.

```python
from pixel_world.overview import generate_overview, overview_to_world, overview_scale
from pixel_world.writer import write_overview

pixels = generate_overview(project.definition)
write_overview(Path("out/story-world"), project.definition, pixels)
position = overview_to_world(project.definition, 10.5, 20.5)
scale_m = overview_scale(project.definition, *position)
```

`overview/heightmap.png` is a 16-bit sample raster using the saved vertical encoding;
`overview/metadata.json` records its projection, pixel spans, sample positions, five illustrative
reference values, world identity and unresolved-detail limitations. Completed files are indexed
in `coverage.json`; `world.json` and earlier regional artifacts remain unchanged. Existing overview
directories are refused, so reference generation must use a fresh destination.
New project roots include a static `README.md` explaining the immutable definition, live coverage
index and optional exports. Each overview includes its own guide to projection-dependent scale
and shared vertical datum. Area guides participate in coverage hashes; editing them invalidates
the indexed artifact. Older projects remain readable without guides and are not retrofitted.

For flat worlds the longest image side has `overview_resolution` samples; the other side follows
its aspect ratio, rounded to the nearest integer with a minimum of one. Centre `(column,row)`
samples `((column+0.5)*width_m/columns, (row+0.5)*height_m/rows)`. For spheres the raster has
`2*resolution` columns and `resolution` rows, using equirectangular longitude/latitude projection:
longitude `-180+360*(column+0.5)/columns`, latitude `90-180*(row+0.5)/rows`. Selections use continuous
image coordinates from the top-left edge, so centres are at half-integers. The bottom pole maps
to the bottom image edge; it is not a pixel centre. Longitude and pole ownership follow version 1.

Spherical horizontal scale varies as cosine(latitude), collapsing at the poles; vertical scale
is `pi*radius/rows` metres per pixel. `overview_scale` returns the physical spans at a selected
position. The overview is not a one-metre grid. It does not resolve fine coastlines, erosion,
drainage or regional terrain; a pixel is a reference sample, not a uniform land/sea footprint.
Future detailed refinement must preserve every encoded centre sample using the saved definition,
regardless of whether an overview image has been written. No per-image elevation normalization
is applied. Heights are clipped against the shared vertical encoding, not stretched to its range.

The coarse field uses six seeded waves (`world.geography`) evaluated at normalized world positions
or unit-sphere Cartesian directions. Landform envelopes add a central island/cap, broad continent,
or connected peninsula; region/world leave boundaries unforced. Wrapped flat envelopes remain
periodic. [Hydrology-enabled worlds](docs/world-hydrology.md#coarse-relief) add their own relief,
which replaces the waves for region and world. The reference bounded peninsula connects to mainland through the west edge and has
water beside its tongue and beyond its tip; this does not mark the edge of a regional export as
a new world boundary. The spherical peninsula joins a southern-equatorial mainland near 90°W
and extends east towards 0°. Arbitrary parameter choices are not a guarantee of any chosen coast.

Reference fixtures use seed 42, default vertical/sea datum and 64 samples across a square bounded
16-million-metre flat world; spherical fixtures use radius 6 million metres. The preview below
samples the same field at 128 rows. Rows: unforced region, island, peninsula, continent. Columns:
flat world, sphere. Dark is at/below the sea datum; light is above it, without computing hydrology.

![Coarse geography references](docs/overview-reference.png)

```sh
make overview-reference OUT=out/example-overviews  # fresh destination; 8 saved project fixtures
make test ARGS="tests/test_overview.py"
```

Each overview is limited to 1,048,576 samples and sampled in batches of 64 rows. Larger configured
rasters fail before generation or writes with a request to lower resolution. Physical extent
never allocates a metre-scale world raster. A reference run produced all eight 128-row fixtures
in about 0.1 seconds; timings depend on the machine. Schema 2 adds starting extent and generator
0.5.0 introduces coarse geography. Earlier foundation manifests require their recorded generator;
there is no automatic migration. Existing standalone terrain and water sample hashes are preserved;
only their recorded generator version changes.

### Shared terrain and regional export

Generator 0.7.0 exposed the regional API through world commands and explicitly records omitted
water coverage and resolution. Generator 0.8.0 adds schema 3 with the saved hydrology definition.
Generator 0.9.0 gives hydrology-enabled worlds their own [coarse relief](docs/world-hydrology.md#coarse-relief),
several oceans and river selection relative to the world.
Use a new project: saved 0.7.0 and older projects require their recorded generator and are not
migrated. Overview heights of worlds without hydrology and legacy standalone terrain/water pixel
bytes remain unchanged; recorded versions, world identity and `world.json` change deliberately. Later
generators changed the regional detail described below for every new world.

```python
from pathlib import Path
from pixel_world.regional import Region
from pixel_world.world import WorldDefinition
from pixel_world.writer import create_project, load_project, write_region

path = Path("out/regions-example")  # new directory
world = WorldDefinition(
    seed=42,
    geometry="flat",
    geography="region",
    extent="region",
    width_m=16_000_000,
    height_m=16_000_000,
    overview_resolution=64,
    parameters=(("erosion_iterations", 4),),
)
create_project(path, world)
first = write_region(path, world, Region(1_000_000, 1_000_000, 512, 512))
# Reopen later; no overview or transient cache is needed.
world = load_project(path).definition
second = write_region(path, world, Region(1_000_512, 1_000_000, 512, 512))
```

Each export creates `regions/region-<request-hash>/heightmap.png`, `heightmap.r16` and
`metadata.json` plus a generated `README.md`, then publishes their SHA-256 hashes in
`coverage.json`. PNG and headerless little-endian R16 contain identical uint16 samples. Metadata records the world identity,
dimensions, grid, all effective controls, projection corners, distortion including context,
overview anchor formula, vertical datum and omitted layers. Decode elevation as
`height_min_m + sample / 65535 * height_range_m`; subtract `sea_level_m` for sea-relative height.
There is no per-region normalization. These exports omit biomes, settlements, roads and
borders unless you ask for them ([biome layers](#biome-layers), [settlements](#settlements),
[roads](#roads), [countries](#countries));
worlds without hydrology, such as this one, omit water too ([regional water](#regional-water)).
Regional edges are not ocean outlets.

`Region` uses integer metre edges and positive integer width/height. Pixel `(column,row)` samples
the cell centre `(x_m+column+0.5, y_m+row+0.5)`, with x right and y down. Thus 1024 square pixels
cover a 1024 by 1024 metre footprint, with one height sample per 1 m² cell. Samples are one metre
apart. Engines do not infer this physical scale from a PNG or raw file: their importer must use
the recorded spacing, datum and axis mapping. A mesh of 1024 sample-centre vertices has 1023
one-metre intervals, so an importer must handle the half-cell boundary and neighbouring samples
when reconstructing a continuous surface. This generator exports data, not an engine importer.

For flat worlds, requests must fit y and, for bounded worlds, x. East-west wrapping accepts
negative or beyond-width x origins, canonicalizes sample positions, and permits at most one
circumference per request. At physical world boundaries erosion context is clamped to the nearest
valid world position; no boundary is imposed at a requested region's edge.

For spheres, supply `Region(..., anchor_lon=45, anchor_lat=0)` with longitude/latitude in degrees.
All partitions of one area must retain the same anchor and integer metre grid offsets. The
azimuthal equidistant projection maps x east/right and y south/down; its recorded anchor is fixed
in world space rather than recentered on each tile. Matching positions sample a Cartesian field
across cube faces, poles and the longitude seam. One global undistorted square grid is not
promised. The maximum tangential scale error is `(d/R)/sin(d/R)-1` at the farthest corner,
including erosion context; requests exceeding 1% fail before files are created. Projected pixel
spacing is one metre; actual surface distances can differ within the disclosed tolerance.

Terrain adds four smooth, spatially hashed value-noise levels with nominal spacing
512/128/32/8 metres and weights 1/0.5/0.25/0.125, using the independent `world.detail` stream.
Flat x periods are integer world-lattice periods, so their exact spacing is `width_m/ceil(width_m/spacing)`.
Spheres sample three-dimensional Cartesian lattices in metres. Every saved overview anchor keeps the
overview's height, whether or not its image exists: a smooth interpolation of the detail at the
anchors is subtracted from it. Each level has half its weight, and levels of at least twice the
anchor distance are left out. Earlier generators multiplied the detail by a smooth gate that vanished
at every anchor, which showed as a dot pattern on 16 km worlds. Such small worlds have little detail
height now, because most of it was the pattern.
The same coarse field and shared uint16 quantization preserve all reference values; the overview
still does not resolve coastlines or terrain between anchors. Seed, coordinates and settings,
rather than tile names or request order, determine the result.

Supported `WorldDefinition.parameters` for regional generation (unknown keys are rejected):

| Parameter | Default | Meaning and limits |
| --- | --- | --- |
| `detail_amplitude_m` | 8 | Maximum residual amplitude, 0 through `height_range_m`; hydrology worlds use half of it |
| `erosion_iterations` | 0 | Integer 0–64; 0 disables erosion |
| `erosion_strength` | 0.02 | Fractional stream-power incision coefficient, 0–1 |
| `erosion_talus` | 0.01 | Height fraction per metre for thermal slope threshold, 0–1 |

Regional erosion reuses the existing 12-hop stream-power accumulation and thermal relaxation.
It is bounded approximate erosion, not exact global catchment hydrology. Target selection adds
one dependency cell to the 12 accumulation hops; thermal transfer adds two more. Therefore each
iteration depends on input heights at most 15 cells away, in the Chebyshev metric. Positive
iteration counts use a halo of `15*iterations+1` cells; the extra cell excludes the fixed outer
ring. After erosion, gate its displacement from the original terrain to preserve overview
anchors. Matching samples on the same canonical grid remain byte-identical across partitions.

The output **plus context** must contain at most 1,048,576 samples:
`(width+2*halo)*(height+2*halo) <= 1_048_576`. Without erosion, 1024² fits; with four iterations
(halo 61), the largest square output is 902². Sampling uses 64-row batches; erosion allocates
only bounded working arrays. World dimensions/radius and grid coordinates are limited to 2**50
metres for spatial-key/floating-point precision. Oversized requests fail before allocation or
output creation, with an actionable size, iteration or projection error.

Publication uses flushed staged files, a directory rename and an atomic coverage-index replace.
Failures clean up the new export and preserve prior artifacts. Writes require one process per
project. A hard process or machine crash can leave an unregistered new directory: existing
artifacts remain intact; inspect and remove only that unregistered directory before retrying.
Existing registered exports are never replaced. Generating an overview later leaves regional
hashes unchanged. Continuation does not resize worlds or migrate generator versions.

```sh
make regional-reference OUT=out/regional-demo  # fresh destination; six checked projects
make test ARGS="tests/test_regional.py tests/test_erosion.py"
```

Both reference targets write a suite `README.md` linking the generated project guides and images.
The overview guide explains the eight fixtures and `reference.png` row/column layout and shading;
the regional guide explains the six fixture names, measurements and automated checks separately
from visual judgment. These guides use relative links and contain no machine-specific timings.

The reference target uses fresh CLI processes for project creation, selection, export, overview
and resume, and checks assembled tiles against full exports and PNG/R16 agreement. It writes
`measurements.json` with elapsed export times including process startup, artifact sizes and
cumulative child-process peak RSS (Linux). A reference run used about 82 MiB peak RSS: 1024²
without erosion took 0.83–1.39 s, and 512² with four erosion iterations took 0.69–1.04 s across
16-km and 16-million-metre flat worlds and a sphere at a cube
face seam. These are measurements, not hardware-independent limits. Tests instrument sampling
batch sizes to verify allocation is independent of total physical world area.

### World hydrology

`world-create` accepts `--hydrology none` (default) or `--hydrology hierarchical`, which saves model
`hierarchical-v1` with its default settings. The choice is part of the world identity and cannot be
changed later. `world-info` reports the model, its identity and whether terrain is conditioned.

```sh
make world-create PROJECT=out/water-sphere \
  ARGS="--seed 42 --geometry sphere --geography world --radius-m 6371000 --hydrology hierarchical"
make world-info PROJECT=out/water-sphere
make world-create PROJECT=out/water-flat \
  ARGS="--seed 42 --geometry flat --geography region --width-m 16000 --height-m 16000 --hydrology hierarchical"
make world-info PROJECT=out/water-flat
```

#### Regional water

`region-export --water auto|none|detailed` defaults to `auto`: `detailed` for worlds with
hydrology, `none` otherwise. `detailed` adds to the region:

- `water.png`: 0 dry, 1 sea, 2 lake, 3 river (sea over lake over river), one pixel per metre,
  aligned with `heightmap.png`;
- `water.json`: the features that intersect the region, with canonical IDs, kind, parent,
  upstream and downstream IDs, river lines and bank outlines, sea and lake polygons in world
  coordinates (within 1 m of `water.png`), widths, surface elevations and model-estimated drainage
  area ([format](docs/world-hydrology.md#regional-water));
- `water-preview.png`: blue water over a hillshade stretched to the region's own relief, for
  viewing only.

`heightmap.png` and `heightmap.r16` are identical with and without water.

```sh
make region-export PROJECT=out/water-flat ARGS="--x 4000 --y 4000 --width 512 --height 512"
make region-export PROJECT=out/water-flat ARGS="--x 4000 --y 4000 --water none"
make region-export PROJECT=out/water-sphere \
  ARGS="--x -256 --y -256 --anchor-lon 0 --anchor-lat 0 --water detailed"
```

`major` belongs to overviews; it, `exact`, unknown values and `detailed` on a world without
hydrology fail before generation or any write. In Python, `write_region(..., water=...)` takes the
same values. `make water-world-reference` exports reference overviews and crops into
`out/water-world-reference/` (choose a fresh `OUT`), with a `README.md` and measurements. Its three
[settlement overviews](#settlement-overview) take most of its time.

#### Biome layers

`region-export --biomes`, for worlds with hydrology, adds `slope.png` to the region: the steepness
of `heightmap.png` from central differences of samples one metre apart, with
degrees = value / 255 * 90 (black is level ground). One sample beyond the region is evaluated, so
adjacent regions agree along their shared edge and the largest region still fits its sample budget;
differences are one-sided only at real world edges. Carved river banks show as steep lines. On a
sphere the slope is measured along the projected grid, within the scale error. All other rasters and
`water.json` are identical with and without the switch; the metadata and guide differ, so the export
gets its own directory.

The same switch adds `moisture.png` (value / 255), an artistic moisture proxy and not a climate
simulation: a climate field fixed to the world, plus up to 0.4 within 128 m of lake and river water.
How far that wet ground reaches varies from place to place, so a wood along a river in dry land
widens, narrows and breaks off. The sea adds nothing. Land that is far from the sea, or cut off from it by high ground, is drier;
the climate is raised by as much as this takes from the average land, so forests move to the coasts
and do not vanish. The effect is weak on worlds much smaller than 4000 km and needs a sea. On
spheres latitude counts too: wetter near the equator, drier near 25 degrees and a little wetter near
50, with irregular edges ([table](docs/world-hydrology.md#regional-biome-layers)).

It also adds `biome.png` (0 water, 1 grassland, 2 forest, 3 wetland, 4 rock, 5 snow, 6 desert,
7 tundra, 8 savanna, 9 steppe) and
`biome-preview.png`, coloured for looking at. The first matching rule wins: water; rock where the
land before water carving is 7 degrees or steeper over 16 m (heights 8 m to each side, unlike
`slope.png`); snow, on spheres only, poleward of an irregular line near 66.5 degrees; wetland on wet
ground beside lake or river water, about 32 m wide, wider in damp zones, broken or absent in dry
ones and never past 128 m; tundra, on spheres only, poleward of an irregular line near 56 degrees;
forest where moisture is 0.6 or more; open land otherwise. The terrain is gentle today, so rock is
rare and large worlds have none.
`--season` changes where the snow lies, see [seasons](#seasons). Tundra does not move.

Open land has four kinds. On spheres it is desert (sand) where moisture is below 0.3, nearer the
equator than an irregular line near 45 degrees, and otherwise savanna up to an irregular line near 30
degrees. On all worlds the rest is steppe where moisture is below 0.42, else grassland. A river
through a desert keeps a narrow strip of forest and open land. None of them moves with the season.

```sh
make region-export PROJECT=out/water-flat ARGS="--x 4000 --y 4000 --width 512 --height 512 --biomes"
```

In Python, `write_region(..., biomes=True)`.

#### Settlements

`region-export --settlements`, for worlds with hydrology, adds towns, villages and
fortresses to the region.

- `settlements.json`: every settlement whose footprint disc shows in the region (radius 200 m for a
  town, 100 m for a village, 50 m for a fortress), with a stable `id`, `kind`, `major` flag,
  `world` position, pixel `x` and `y` of the centre, `radius_m`, `ground_m`, `coast` flag and `fresh_water_m`, the distance to lake or river water (at most 128);
- `settlements.png`: footprints aligned with `heightmap.png`: 0 none, 1 village, 2 town, 3 fortress.
  Water inside a disc stays 0, and so does ground steeper than 8 degrees for a town, 12 for a village
  and 25 for a fortress;
- `settlements-preview.png`: towns red, villages yellow and fortresses violet over relief and water,
  for viewing only.

The world is divided into tiles of about 8 km. Half of them try to place one town, on level, dry
ground, near fresh water where they can, and rather at a coast or a river join. Villages follow the
same taste in tiles of about 2 km, two in five of which try, and look for small rivers too. A quarter
of the large tiles try to place one fortress, on ground higher than its surroundings. Villages and
fortresses keep their distance from the town. A tile without a fitting site stays empty; no town or
village stands on desert or tundra, a fortress may. A few large tiles spread over the whole world always try: their towns are the `major`
ones, which the [settlement overview](#settlement-overview) lists. A settlement depends on the world and its own large tile only, so every region that shows it
gives the same place, in any order and season
([rules](docs/world-hydrology.md#regional-settlements)). When only the edge of a disc shows, `x` and
`y` lie outside the image and `ground_m` is null. All other layers are identical with and without
the switch. Heights are not levelled.

```sh
make region-export PROJECT=out/water-flat ARGS="--x 1600 --y 2400 --width 1024 --height 1024 --settlements"
```

In Python, `write_region(..., settlements=True)`.

#### Roads

`region-export --settlements --roads` adds the roads between towns, the lanes to villages, and their
bridges and fords. `--roads` needs `--settlements`.

- `roads.json`:
  - `roads`: every way that shows in the region, with a stable `id`, its `class` (`road` or `lane`),
    the tiles it joins as `from` and `to` (`town:<tile>` in `settlements.json` is the town there; a lane
    leads from `village:<tile>` to the roads of a large tile) and its `lines`: `[x, y]` points about 8 m
    apart, in metres from the top left corner of the image. The first and last point of a line may lie
    outside. Roads that share ground each list it. `gaps` are places without a dry way, in
    world coordinates;
  - `bridges` and `fords`: a stable `id`, the `road_ids` that use it (a lane that runs only on
    another one here has no record of its own in `roads`), both `ends` on dry ground (also as
    `world_ends`), `length_m`, `width_m`, `river_id`, `river_width_m`, and the height of the ground at
    the ends, `ground_m` (`null` outside the image);
- `roads.png`: aligned with `heightmap.png`: 0 none, 1 lane (3 m wide), 2 road (5 m wide),
  3 major road (7 m wide), 4 bridge, 5 ford. Only bridges and fords cover water;
- `roads-preview.png`: roads over the settlement preview, for viewing only.

Roads join neighbouring large tiles. They end at the edge of the town's footprint; in a tile without a
town they meet at a crossroads on open land. They wander over gentle ground, keep off steep slopes, the
sea and the lakes that the whole world knows, and run together where they share the way. Where there
is no dry way there is no road. Small lakes are walked round. A river is crossed square to its course,
at a narrow place near by: up to 2 m wide by a ford, else by a bridge of at most 100 m. A lane leads
from each village to the nearest road of its large tile, and lanes that go the same way become one.
Every region shows the same roads, in any order ([rules](docs/world-hydrology.md#regional-roads)). All
other layers are identical with and without the switch.

Major roads (class `major`) follow the lines of the [road overview](#road-overview). They lead through
towns near the line; a town farther away has a road to it. The first region with roads finds these lines
for the whole world, which takes about a minute, and stores them in `major-roads/`.

```sh
make region-export PROJECT=out/water-sphere \
  ARGS="--x -512 --y -512 --width 1024 --height 1024 --anchor-lon 15.4841 --anchor-lat 35.3913 --settlements --roads"
```

In Python, `write_region(..., settlements=True, roads=True)`.

#### Major-water overview

`world-overview --water none` (the default) writes `overview/` with terrain only.
`--water major` writes `overview-major/` with the same `heightmap.png` bytes plus `water.png`
(0 dry, 1 sea, 2 lake, 3 river), `water.json` and the `water-preview.png` overlay. Both variants
can exist in one project, in either order; neither is ever overwritten.

```sh
make world-overview PROJECT=out/water-flat ARGS="--water none"
make world-overview PROJECT=out/water-flat ARGS="--water major"
```

The same commands work for `out/water-sphere`. The image is a generalisation: every modelled sea,
lakes of at least 1 km² and the rivers of the world's large river systems, selected relative to the
world's size ([rules](docs/world-hydrology.md#major-water-overview)), with main stems two pixels
wide. `water.json` records modelled widths and the resolved thresholds. In Python, pass
`water="major"` to `write_overview`.

Limits of this stage:

- Terrain of enabled worlds is water-conditioned whether or not an export shows the water.
- Drainage areas are model estimates on a bounded graph, not exact metre-scale catchments. Features
  below the 64 m finest routing span are unresolved.
- Creation fails before writing if the world is too large to reach that span in 16 refinements,
  the backbone exceeds 1,048,576 cells or vertices, or the sea datum is less than one height step
  above the encoded minimum.

#### Biome overview

`world-overview --biomes`, for worlds with hydrology, writes `overview-biomes-<season>/`
(`overview-biomes-spring/` by default) with
`heightmap.png`, `moisture.png`, `biome.png` and `biome-preview.png`; other overviews keep their
bytes. It cannot be combined with `--water major`. Every pixel is the sample at its centre under the
rules above, so `biome.png` and `moisture.png` agree with a region that samples the same point.
Only backbone water exists here, and most rivers are far narrower than a pixel: the preview alone
draws major water on top. Where samples are more than 128 m apart, the preview also smooths the
edges of forest, desert and tundra and hides lone samples.

```sh
make world-overview PROJECT=out/water-flat ARGS="--biomes"
```

#### Settlement overview

`world-overview --settlements`, for worlds with hydrology, writes `overview-settlements/` with
`heightmap.png`, `settlements.json` and `settlements-preview.png`: the `major` towns of the whole
world, at most 256 on a flat world and 96 on a sphere, marked in red on the spring biome map. Records
are those of `region-export --settlements`, with `x` and `y` in overview pixels and `ground_m` null,
because a sample here is not a town's ground. A region around a listed position holds the same town,
whichever is exported first. Other towns, villages and fortresses exist in regions only. The switch
cannot be combined with `--biomes` or `--water major`, whose maps its preview already shows, and
other exports keep their bytes.

Each town takes its own look at the fine water, so this export runs for minutes. On a busy
machine (load 22 to 25) a 256 km world took 3 and an Earth-sized one 9. Progress goes to standard
error.

```sh
make world-overview PROJECT=out/water-flat ARGS="--settlements"
```

In Python, `write_settlement_overview(Path("out/water-flat"), world)`.

#### Road overview

`world-overview --roads`, for worlds with hydrology, writes `overview-roads/` with `heightmap.png`,
`roads.png` (3 where a major road passes through a pixel, else 0), `roads.json` (every major road with the
two large tiles it joins and its line in pixels) and `roads-preview.png`; other overviews keep their
bytes. It cannot be combined with `--biomes`, `--settlements`, `--borders` or `--water major`.

Major roads join neighbouring major towns, or the crossroads of a major tile without a town. They keep
off the sea and lakes and run together where they share the way. Town roads and lanes show only in
regions. The lines are stored in the project's `major-roads/` and indexed in `coverage.json`; later
exports read them. A stored file that was changed or belongs to another world is refused, never replaced;
the error says how to repair a changed one ([rules](docs/world-hydrology.md#major-roads)).

```sh
make world-overview PROJECT=out/water-flat ARGS="--roads"
```

#### Seasons

`--season spring|summer|autumn|winter`, with `--biomes` on `region-export` or `world-overview`,
moves the snow lines of a spherical world. Names are northern-hemisphere ones; spring is the
default.

| Season | North snow line | South snow line |
| --- | --- | --- |
| spring, autumn | 66.5 | 66.5 |
| summer | 76.5 | 56.5 |
| winter | 56.5 | 76.5 |

Only snow and what it covers change: terrain, water, slope and moisture stay. The edge keeps its
shape and moves with the line. Land that loses its snow and lies beyond the tundra line is tundra,
unless it is rock or wetland. Autumn rasters equal spring rasters. Flat worlds have no latitude and
reject any season but spring, as does a command without `--biomes`. Seasons of one world live side
by side in one project: each overview has its own directory and each region its own area. Metadata
and guides name the season.

```sh
make world-overview PROJECT=out/water-sphere ARGS="--biomes --season winter"
make region-export PROJECT=out/water-sphere ARGS="--x -512 --y -512 --width 1024 --height 1024 --anchor-lon -110 --anchor-lat 52.6382 --biomes --season winter"
```

#### Countries

`world-overview --borders`, for worlds with hydrology, writes `overview-borders/` with
`heightmap.png`, `borders.png` (0 on the sea, else a country value), `borders.json` (value,
capital and neighbours of every country) and `borders-preview.png`; other overviews keep their bytes.
It cannot be combined with `--biomes`, `--settlements` or `--water major`. Capitals are major towns.

`region-export --borders` adds `borders.png`, `borders.json` and `borders-preview.png` to a region;
its other rasters do not change. A position has the same country in every export. With
`--settlements` too, `borders.json` also lists every settlement of the region with the country at
its centre, `settlements.json` does not change, and `borders-preview.png` draws the settlements in
their countries' colours (with `--roads`, the roads as well).

The first export with borders, of either kind, stores the countries in the project's `countries/`
and indexes them in `coverage.json`; later exports read them. It searches fine water once per
capital, so on large worlds it takes minutes (about 10 on an Earth-sized one). A stored file that
was changed or belongs to another world is refused, never replaced; the error says how to repair a
changed one.
How countries are chosen: [countries](docs/world-hydrology.md#countries).

```sh
make world-overview PROJECT=out/water-flat ARGS="--borders"
make region-export PROJECT=out/water-flat ARGS="--x 4000 --y 4000 --width 512 --height 512 --borders"
```

#### Globe

`world-globe` draws an overview that a spherical world already has, so that shapes near the poles can
be judged. It generates nothing and changes no export. Flat and wrapped worlds are rejected.

| Options | Source drawn |
| --- | --- |
| none | `overview/heightmap.png`, grey by height |
| `--water major` | `overview-major/water-preview.png` |
| `--biomes`, with `--season` | `overview-biomes-<season>/biome-preview.png` |

A source that was not exported is an error that names the `world-overview` command to run, and so is
a source file that no longer matches its hash in `coverage.json`.

```sh
make world-overview PROJECT=out/water-sphere ARGS="--biomes"
make world-globe PROJECT=out/water-sphere ARGS="--biomes"
make world-globe PROJECT=out/water-sphere ARGS="--biomes --lon 100 --lat 30"
make world-globe PROJECT=out/water-sphere ARGS="--biomes --html"
```

The export is `globes/globe-<hash>/` with `globe.png`, `metadata.json` and `README.md`; the hash is
of the metadata, so each source and centre has its own directory, never replaced. `globe.png` holds
four orthographic views: centred on `--lon` and `--lat` (0 and 0 by default), on the opposite point,
on the north pole and on the south pole. Each view is `2 * columns / pi` pixels across, 652 for the
default 1024 columns, so the picture is 1304 by 1304. The rim is darkened and there is no sun. In
Python, `write_globe(out, definition, biomes=True)`.

`--html` adds `globe.html`, a viewer in one file: open it in a browser with WebGL 2, then drag or
press the arrow keys to turn the globe, and use the mouse wheel, plus or minus to zoom. It holds its
picture and code, loads nothing from a server or another file, and starts on `--lon` and `--lat`. It
shows the same source pixels, so zooming adds no detail. It is presentation only: the generator never
reads it back.

### World commands and location selection

Each command reads the saved definition; continuation does not accept seed, geography, dimensions
or erosion overrides. `world-create` creates a new directory with only `world.json` and
`coverage.json`. `world-info` reopens a project and prints its immutable definition and completed
coverage. `world-overview` adds the optional overview once. `world-select` returns a validated
region centred near the chosen overview position. `region-export` writes that grid or a directly
specified grid. All commands print JSON; use `make -s` to hide Make's echoed command when parsing it.
`PROJECT` is required, and paths containing spaces are supported.

Overview-first, bounded flat world (16,000,000 metres on each side):

```sh
make world-create PROJECT=out/flat-world \
  ARGS="--seed 42 --geometry flat --geography continent --width-m 16000000 --height-m 16000000 --overview-resolution 64 --erosion-iterations 4"
make world-overview PROJECT=out/flat-world
# View overview/heightmap.png; pixel centres use half-integers.
make world-select PROJECT=out/flat-world \
  ARGS="--overview-x 32.5 --overview-y 32.5 --width 512 --height 512"
# This selection is (8125000, 8125000) metres. Its JSON grid gives these integer edges:
make region-export PROJECT=out/flat-world \
  ARGS="--x 8124744 --y 8124744 --width 512 --height 512"
make world-info PROJECT=out/flat-world
# Later, reopen and add the eastern neighbour with the same saved generation settings.
make region-export PROJECT=out/flat-world \
  ARGS="--x 8125256 --y 8124744 --width 512 --height 512"
```

Region-first, spherical world, using direct metre offsets without an overview:

```sh
make world-create PROJECT=out/sphere-world \
  ARGS="--seed 42 --geometry sphere --geography region --extent region --radius-m 6000000 --overview-resolution 32 --erosion-iterations 2"
make region-export PROJECT=out/sphere-world \
  ARGS="--x -256 --y -256 --width 512 --height 512 --anchor-lon 45 --anchor-lat 0"
make world-info PROJECT=out/sphere-world
make region-export PROJECT=out/sphere-world \
  ARGS="--x 256 --y -256 --width 512 --height 512 --anchor-lon 45 --anchor-lat 0"
# Generate the optional overview later; it does not change either region.
make world-overview PROJECT=out/sphere-world
# With 64 columns and 32 rows, this maps back to longitude 45, latitude 0.
make world-select PROJECT=out/sphere-world \
  ARGS="--overview-x 40 --overview-y 16 --width 512 --height 512"
```

For a flat region-first workflow, use `region-export --x/--y` as world metre edges without an
anchor, then optionally generate an overview. For a spherical overview-first workflow, generate
the overview, select a position, then use the returned grid including `anchor_lon`/`anchor_lat`.
No overview image is needed to evaluate the saved sampling lattice, so `world-select` also works
before writing one. To select another location on an existing spherical grid, pass its same
`--anchor-lon` and `--anchor-lat` to `world-select`; otherwise the selected location becomes a new
projection anchor. Do not recenter individual partitions of an existing area.

`world-select` prints `position` (metres for flat worlds, longitude/latitude degrees for spheres),
`pixel_span_m` (physical overview pixel spans at that position), `grid`, `max_scale_error` and
`world_id`. It rounds the region origin down to integer metres, so the output centre can differ
from the selected point by less than a metre along each grid axis. The reported position remains
the exact overview selection. Exports use the grid's half-integer cell centres and shared datum.
Selections that cannot fit the requested grid/context within world or distortion limits fail;
they are not silently moved or resized. Only flat x may wrap, using `--boundary wrap_x` at creation.

`world-create` accepts the geometry, geography, extent, dimensions/radius, boundary, overview
resolution and vertical datum fields described above, plus the four regional controls. Heights
are in metres and `--sea-level-m` is an absolute datum, unlike the legacy normalized
`generate --sea-level`. Defaults are `--height-min-m 0 --height-range-m 400 --sea-level-m 80`,
`--overview-resolution 512`, `--extent world`, `--boundary bounded`, and the regional control
defaults in the table. Geometry, geography and seed must be explicit.

```sh
make world-create ARGS="--help" PROJECT=unused
make world-select ARGS="--help" PROJECT=unused
make region-export ARGS="--help" PROJECT=unused
make test ARGS="tests/test_world_cli.py tests/test_regional.py"
```

Worlds without hydrology have no world-linked water: their metadata reports `water.status=omitted`,
null coverage/resolution and `exact_global_drainage=false`, alongside `omitted_layers`. The
overview's sea-datum shading is not a water network. For worlds with hydrology see
[regional water](#regional-water) and the [biome layers](#biome-layers). No export runs local-edge
ocean flooding. For countries and their borders see [countries](#countries), for towns, villages and
fortresses see [settlements](#settlements), for the roads between towns [roads](#roads).

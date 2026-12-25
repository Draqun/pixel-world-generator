# Changelog

Release notes are assembled from `changelog.d/` fragments. Do not edit generated entries by hand.

<!-- towncrier release notes start -->

## [0.45.0] - 2026-12-25

### Added

- Add Make-accessible world creation, resume/inspection, overview selection and regional export
  commands with JSON results for flat and spherical projects. Validate
  fresh-process workflows, request-order determinism and all-artifact goldens in generator 0.7.0;
  legacy terrain/water samples are unchanged. Saved older projects require their recorded generator.
- Add `region-export --biomes` for worlds with hydrology. Its first layer is `slope.png`, the steepness
  of the exported heightmap in degrees. Default exports are unchanged.
- Add `region-export --settlements --roads`: roads between the towns of neighbouring places. Generator 0.27.0.
- Add `region-export --settlements`, which places towns on a fixed lattice of the world and writes
  `settlements.json`, `settlements.png` and `settlements-preview.png`. Generator 0.20.0.
- Add `region-export --water auto|none|detailed`: regions of hydrology-enabled worlds now export
  one-metre `water.png`, connected-feature `water.json` and `water-preview.png` by default
  (`auto`); terrain bytes are the same with and without them, and `write_region` takes the same
  `water` values. Regional `water.json` positions are displaced world positions, river bank outlines
  included, within 1 m of `water.png`; the preview shades each region by its own relief. Add `make water-world-reference` for reference overviews and crops.
- Add `world-create --hydrology hierarchical`: worlds with a persistent water network whose overview
  and regional terrain is lowered under rivers, lakes and sea, identically across every export
  partition. Generator 0.8.0 and world schema 3 require new
  projects; terrain of worlds without hydrology and standalone maps is unchanged.
- Add `world-globe --html`, a self-contained page that turns the globe in a browser.
- Add `world-overview --borders`: countries of the whole world with capitals and natural borders.
  Generator 0.33.0.
- Add `world-overview --settlements`: a map of the major towns of the whole world. Fine water of worlds
  is computed faster. Generator 0.24.0.
- Add `world-overview --water none|major`: hydrology-enabled worlds can export a generalised
  major-water overview to `overview-major/` (water.png, water.json, water-preview.png) with the same
  heightmap bytes as the terrain-only overview, which is unchanged. Overview publication is now
  staged and rolls back on interruption. Published region and overview directories now take the
  project directory's permission bits, including setgid; regions were owner-only (0700) before.
- Add an interactive terrain generator with editable parameters and terminal or system image previews.
- Add an internal cell-owned world hydrology backbone with validated model definitions, global drainage, shared shoreline geometry and deterministic water feature identities.
- Add coordinate-keyed regional terrain and aligned 16-bit PNG/R16 exports with a shared world
  datum, preserved overview anchors, bounded-context erosion and transactional coverage publication.
  Flat wrapping and anchored spherical grids preserve overlapping samples and partitioned exports.
  Generator 0.6.0 requires new world projects; legacy terrain and water pixels remain unchanged.
- Add deterministic sea connectivity and depression drainage with recorded water datum.
- Add exact drainage accumulation and bounded river symbols.
- Add immutable, versioned flat and spherical world projects with resumable manifests, separate canonical coverage indexes, cube-sphere coordinates and bounded-distortion local projection helpers.
- Add independent starting extent and geography choices, deterministic bounded world overviews with recorded projections and physical scale, reference sample coordinates and coarse-landform fixtures. Bump generator to 0.5.0 and project schema to 2.
- Add internal canonical world-water refinement with shared flux ports, smaller connected rivers and lakes, stable cross-region geometry and bounded query work.
- Add the biome desert (ID 6) and moisture by latitude to spherical worlds: wetter near the equator,
  drier in the subtropics. Generator 0.19.0.
- Add the biome tundra (ID 7) to spherical worlds, between forest or grassland and the polar snow.
  Generator 0.17.0.
- Add villages and fortresses to `region-export --settlements`. Generator 0.21.0.
- Biome layers make land drier where high ground or distance cuts it off from the sea, and coasts
  wetter. Generator 0.14.0; worlds with water must be created again.
- Biome maps show savanna on spherical worlds and steppe on all worlds, where there was only grassland before.
- Draw a saved overview of a spherical world as a globe with `world-globe`: front, back and both poles.
- Export the categorical water layer with validated CLI controls and metadata.
- Generate deterministic English file and scale guides for standalone maps, world projects, overviews and regional exports, plus linked entry-point guides for both reference suites. Include area guides in publication hashes and preserve older projects without retrofitting.
- Hydrology-enabled worlds get their own coarse relief, several oceans, deeper backbone lakes only,
  rivers that cut through shallow depressions instead of standing above them,
  and major rivers selected relative to the world with two-pixel main stems. Generator 0.9.0; terrain
  of worlds without hydrology is unchanged.
- Lead roads round small lakes, cross rivers by bridges and fords, and join villages to the roads by lanes. Generator 0.34.0.
- Plan physically scaled worlds and consistent regional terrain generation.
- Plan water, biomes, settlements, transport, borders and terrain layouts with OpenSpec requirements, designs, implementation slices and recovered decision sources.
- Show country borders on regions with `region-export --borders`, store the countries of a world in its project and let borders wander over open land. Generator 0.35.0.
- Show major roads between major towns with `world-overview --roads`, and let regions follow them. Generator 0.38.0.
- Specify an interactive CLI for configuring and previewing generated worlds.
- Specify generated output READMEs with file descriptions, physical scale and reference-suite navigation.
- Specify globally consistent hierarchical water, optional major-water world overviews and detailed regional waterways in five implementation slices.
- `--season summer`, `autumn` or `winter` with `--biomes` moves the polar snow of spherical worlds.
  Spring is the default.
- `region-export --biomes` also writes `biome.png` and a coloured `biome-preview.png`: water,
  grassland, forest, wetland, rock and, on spheres, polar snow with an irregular edge.
- `region-export --biomes` also writes `moisture.png`: large wet and dry zones fixed to the world, and
  wetter ground within 128 m of rivers and lakes.
- `region-export --settlements --borders` lists the country of every settlement in `borders.json`.
- `world-overview --biomes` writes the biome map of the whole world to `overview-biomes-spring/`.

### Changed

- Add a table-only roadmap with the remaining closeout work and the ordered world-generation stages.
- Allow bridges up to 100 m, lead roads over a brook instead of round its spring where that is shorter, and explain how to repair damaged road files (generator 0.43.0).
- Archive the finished plans for biomes, climate bands, the globe, settlements, savanna and steppe, and add their rules to the main specs.
- Archive the finished plans for world water, roads and bridges, and borders, and add their rules to the main specs.
- Clarify persistent world projects, region-first continuation and optional overviews; consolidate geography planning and update the roadmap.
- Classify rock from 7 degrees over 16 metres instead of 15 degrees over one metre, so that it forms
  outcrops on steep hills. Generator 0.18.0.
- Draw small rivers as curves instead of right-angled steps.
- Give small lakes irregular shores instead of rounded boxes, slope their beds, and raise dry ground beside a lake to its water level. Generator version 0.15.0.
- Join the banks of neighbouring lakes smoothly, without a visible edge between them (generator 0.41.0).
- Leave out small lakes that would stand more than 3.5 m above the ground around them (generator 0.40.0).
- Let finer rivers and new lakes follow the ground instead of standing above it. There are fewer small
  lakes on large worlds. Generator 0.23.0.
- Let villages look for small rivers, so more of them stand near water. Generator 0.26.0.
- Plan a globe view of saved spherical overviews, with an optional viewer for the browser.
- Plan countries and borders for saved worlds: the same line on the world map and in every one-metre
  region, along rivers where possible.
- Plan deserts, tundra and moisture by latitude for spherical worlds, in two slices.
- Plan roads, bridges and fords for saved worlds: the same roads in every region, and major roads on the
  world map.
- Plan towns, villages and fortresses for saved worlds: the same places on the world map and in every
  one-metre region.
- Planned savanna and steppe as two new kinds of open land beside grassland.
- Require a map preview with its location and reproduction commands in the description of every pull request that changes generated maps.
- Rewrite the biome plan for saved worlds: slope, moisture, biomes, drier land behind mountains and
  seasonal polar snow, in six slices.
- Rivers of hydrology-enabled worlds no longer run mostly along the generation grid on whole-world
  overviews: each cell drains down the slope at an angle, and larger courses are smoothed over several
  cells. Generator 0.11.0; worlds with water must be created again, terrain of worlds without
  hydrology is unchanged.
- Rivers, lake shores and coasts of hydrology-enabled worlds bend naturally instead of following the
  generation grid, and fine lakes have rounded outlines. The overview `water.json` holds that
  displaced geometry as outline rings with a stated tolerance (`major-water-overview-v2`) and is much
  smaller. Generator 0.10.0; terrain of worlds without hydrology is unchanged.
- Run the tests of CI in parallel, so a check takes less time.
- Side rivers of hydrology-enabled worlds join at a slant that points downstream, and neighbouring
  rivers on even slopes merge sooner. Generator 0.12.0; worlds with water must be created again,
  terrain of worlds without hydrology is unchanged.
- Speed up generation of worlds with hydrology, most on Earth-sized and very detailed worlds. Output is
  unchanged.
- Synchronize the accepted generated output documentation specification, archive the completed change and remove it from both active roadmap queues.
- Synchronize the interactive CLI specification, archive interactive-typer-cli after owner acceptance, and update both roadmaps to remove the completed change and renumber the remaining queue.
- Synchronize the surface-water specification, archive water-generation after owner acceptance, and update the roadmap to distinguish completed standalone water from planned global hydrology.
- Synchronize world geography, regional materialization and terrain specifications after owner acceptance, archive planetary-world-regions, and update roadmap and documentation links.
- Test five more rules of settlements and correct outdated shares of biomes and settlements in the docs.

### Fixed

- Avoid an unsupported cross-platform fixed hash for spherical projection metadata. Keep full
  same-platform artifact determinism comparisons and check spherical corner coordinates with a
  numerical tolerance; the flat-world fixed golden and generator output remain unchanged.
- Bring back small lakes whose outlet is a dry valley, if they are at least 3 m deep. Generator 0.39.0.
- Close-ups of small worlds with hydrology no longer show a regular pattern of dots in the terrain.
  Generator 0.13.0; worlds with water must be created again, terrain of worlds without hydrology is
  unchanged.
- Correct the public roadmap's water-generation status and archive link, and require both roadmaps to stay current when synchronizing specs or archiving changes.
- Export roads at the join of wrapped worlds without an error, and show the repair hint in every export that needs a damaged road file (generator 0.44.0).
- Keep large rivers from meeting like two crossing roads. Some rivers of every large world take another
  way. Generator 0.25.0.
- Keep roads out of the water between their bridges and fords, also where two brooks are close together (generator 0.45.0).
- Keep the bed of a small lake below its water when a higher lake is close to it (generator 0.42.0).
- Remove archived changes from active roadmap queues, use reference-project status markers and task counts, and document lifecycle update rules for both roadmaps.
- Remove straight edges and square corners from patches of forest, desert, grassland and wetland. The
  places of biomes change in every world. Generator 0.22.0.
- Remove the regular pattern of dots from the terrain of worlds without hydrology too. This changes
  their terrain; standalone maps are unchanged. Generator 0.16.0.
- Repair `make water-world-reference`, which failed after the biome tundra was added.
- Repair a test of the interactive form that failed at random on busy machines.


## [0.1.0] - 2026-11-10

### Added

- Check changelog fragments on pull requests and publish versioned packages through a manual GitHub Actions release workflow.

### Changed

- Publish the release-management specification and archive the completed changelog and release automation change.

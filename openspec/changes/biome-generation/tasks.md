# Tasks

Prerequisite: the world water contract is on main; archiving globally-consistent-water does not block
this change. Each numbered section is one PR; open it before the next. For every section include
tests and docs, run make check, add a changelog fragment and update both roadmaps. Show the listed
images to the owner.

## 1. Slope layer on regions

Owner sees: `slope.png` of a hilly region with river banks.

- [x] 1.1 Add pure metre slope in `biomes.py` and `region-export --biomes` for hydrology-enabled worlds, with one pixel of context that does not count against the budget; verify flat and 45 degree ramps, world edges, wrap, a 1024 x 1024 export and split-equals-whole.
- [x] 1.2 Publish `slope.png` with metadata and guide text; verify unchanged bytes without the switch, rejection without hydrology and repeat hashes.

## 2. Moisture layer on regions

Owner sees: `moisture.png` with climate patches and wet bands along lakes and rivers.

- [x] 2.1 Add distance to fresh water from canonical geometry, with the anchor taper for finer water, in flat, wrapped and spherical worlds; verify against brute force, split, shifted and seam-crossing windows.
- [x] 2.2 Add the climate field from `world.biomes.moisture` and export `moisture.png`; verify stream isolation and repeat hashes, and report time and memory.

## 3. Biome layer on regions

Owner sees: `biome-preview.png` of a lake shore, a river valley and hills.

- [x] 3.1 Add natural slope and classification with recorded precedence; verify threshold equality, water precedence and no rock on carved banks.
- [x] 3.2 Add polar snow with its irregular edge from `world.biomes.snow` (spheres only); verify both caps, a varying edge latitude, none on flat worlds, seam continuity and stream isolation.
- [x] 3.3 Export `biome.png` and `biome-preview.png` with legend and guide text; verify alignment with `water.png`, the same bytes with `--water none`, and order, reopen and partition hashes.

## 4. Whole-world biome overview

Owner sees: a biome map of the whole world next to region crops of the same places.

- [x] 4.1 Add `world-overview --biomes` publishing `overview-biomes-spring/` with major-water symbols on the preview only; verify anchor agreement with regions on flat, wrapped and spherical worlds, both export orders and untouched existing files.
- [x] 4.2 Extend `make water-world-reference` with biome overviews and crops; report the biome shares, tune thresholds only with the owner and document the limits.

## 5. Drier land behind mountains

Owner sees: the world moisture and biome maps before and after, for an Earth-sized and a 4000 km
world.

- [x] 5.1 Add the backbone dryness field with its interpolation; verify a ridge between sea and lowland, growing with distance, no sea, the small-world factor, wrap and cube-seam continuity and repeat hashes.
- [x] 5.2 Subtract it from moisture in regions and the overview; verify anchor agreement, unchanged terrain and water, and report biome shares, time and memory for seeds 42 and 7.

## 6. Seasons

Owner sees: the four season world maps side by side.

- [x] 6.1 Add `--season` to `region-export` and `world-overview` with `--biomes`, recorded in metadata, with `overview-biomes-<season>/`; verify summer and winter shifts, identical spring and autumn rasters, rejection on flat worlds and without `--biomes`, coexistence and unchanged other files.
- [x] 6.2 Extend the reference target with the season maps and document the limits.

## Workflow follow-up

- After the final PR and owner visual confirmation, synchronize biome-classification and archive.
- Settlement-generation may be reconciled after this change is merged.

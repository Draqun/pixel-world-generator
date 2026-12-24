# Tasks

Prerequisite: biome-generation is merged and archived, so that its specification can be modified.
Each numbered section is one PR; open it before the next. For every section include tests and docs,
run make check, add a changelog fragment and update both roadmaps. Show the listed images to the
owner.

## 1. Tundra

Owner sees: the Earth 42 and Earth 7 world maps before and after, in spring, summer and winter, and a
1 m region on the tundra edge.

- [x] 1.1 Add the band offset from `world.biomes.bands` on spheres; verify its bound, a varying edge latitude, seam and pole continuity, stream isolation and repeat hashes.
- [x] 1.2 Add tundra (ID 7) with precedence, colour, preview smoothing, metadata and guide text; verify snow over tundra in every season, anchor agreement, unchanged flat and wrapped rasters, and report time and memory.

## 2. Desert and the latitude bands of moisture

Owner sees: the world biome and moisture maps before and after, and 1 m regions of a river in a
desert and of a desert edge.

- [x] 2.1 Add `band(t)` to moisture on spheres; verify the table values, unchanged flat and wrapped moisture, unchanged wetland width, split-equals-whole and anchor agreement.
- [x] 2.2 Add desert (ID 6) with its moisture and latitude limits; verify threshold equality and no desert at 45 degrees or beyond, extend the reference target, report biome shares, tune constants only with the owner and document the limits.

## Workflow follow-up

- After the final PR and owner visual confirmation, synchronize biome-classification and archive.
- Settlement-generation: no towns or villages on desert or tundra.

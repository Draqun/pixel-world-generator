# Tasks

Prerequisite: biome-generation slices 1 to 3 merged. Each numbered section is one PR; open it before
the next. For every section include tests and docs, run make check, add a changelog fragment and
update both roadmaps. Show the listed images to the owner.

## 1. Towns on regions

Owner sees: preview of a town at a river join and one on a coast.

- [x] 1.1 Add the town lattice and major-tile choice for flat, wrapped and spherical worlds in `settlements.py`; verify tile addresses across the wrap join and cube faces, stream isolation and order independence.
- [x] 1.2 Add the two-step site choice and footprint mask; verify dry in-tile centres, slope and buildable limits, the same site under a wider water query and stable ties.
- [x] 1.3 Add `region-export --settlements` with `settlements.json`, `settlements.png` and a preview; verify overlapping regions agree, unchanged bytes without the switch, rejection without hydrology and repeat hashes, and report time and memory.

## 2. Villages and fortresses

Owner sees: a preview of a 4 km area with all three kinds.

- [x] 2.1 Add village tiles with their suppression rule; verify town bytes unchanged and no overlapping footprints.
- [x] 2.2 Add fortresses with prominence scoring; verify one per town tile, the distance to the town and repeat hashes.

## 3. Major towns on the overview

Owner sees: overview maps of a 256 km, a 4000 km and an Earth-sized world.

- [ ] 3.1 Add `world-overview --settlements`; verify that every listed town equals the one in a region of the same place, both export orders and untouched existing files.
- [ ] 3.2 Extend the reference target with settlement maps; report counts and times, tune constants only with the owner.

## Workflow follow-up

- After the last PR and owner visual confirmation, synchronize settlement-placement and archive.
- Revise roads-and-bridges and border-generation for saved worlds before building them.

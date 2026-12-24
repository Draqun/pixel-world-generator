# Tasks

Prerequisite: climate-bands is merged. The numbered section is one PR. Include tests and docs, run make
check, add a changelog fragment and update both roadmaps. Show the listed images to the owner.

## 1. Savanna and steppe

Owner sees: the Earth 42, Earth 7 and flat 256 km world maps before and after, and 1 m regions of the
edges desert to savanna and grassland to steppe.

- [ ] 1.1 Split grassland into savanna (ID 8) and steppe (ID 9); verify threshold equality, that only former grassland samples change, no savanna on flat and wrapped worlds, anchor agreement, tile and region agreement and repeat hashes.
- [ ] 1.2 Add colours, preview smoothing, metadata, guide text, README and docs; verify that settlements stay the same, extend the reference target, and report biome shares and export time.

## Workflow follow-up

- After the PR and owner visual confirmation, synchronize biome-classification and archive, after climate-bands.

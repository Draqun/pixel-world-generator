# Tasks

Prerequisite: settlement-generation slice 1 (major towns). Roads are not needed. Section 3 also needs
settlement slices 2 and 3. Each numbered section is one PR; open it before the next. For every section
include tests and docs, run make check, add a changelog fragment and update both roadmaps. Show the
listed images to the owner.

## 1. Countries on the world overview

Owner sees: whole-world country maps of a 256 km and an Earth-sized world, seeds 42 and 7.

- [ ] 1.1 Add capitals, growth, corner weights and river stretches in `borders.py`; verify the count rule with 0, 1 and many major towns, each capital in its own country, one connected piece per country on the mesh, islands, the wrap join, cube-face edges and repeat results.
- [ ] 1.2 Add `world-overview --borders` with `borders.png`, `borders.json` and a preview; verify sea is 0, values match the JSON, neighbours, unchanged bytes without the switch and repeat hashes; report time and memory.

## 2. Natural lines and regions

Owner sees: close-ups along a river and across open land, beside the overview of the same place.

- [ ] 2.1 Add the wiggle; verify two different countries 2 m to each side of every river stretch, capitals unchanged, no detached piece larger than a few pixels, and continuity at wrap and cube seams.
- [ ] 2.2 Store the countries in the project on first need and add `region-export --borders`; verify identical bytes with and without the stored file, identical overlapping and adjoining regions, agreement with overview pixels, unchanged bytes without the switch and repeat hashes; report time and memory for a 1 km region, the largest one.

## 3. Countries of settlements

Owner sees: a preview of a region crossed by a border, with its settlements coloured by country.

- [ ] 3.1 Add the `settlements` list to `borders.json` when both switches are given; verify every record of `settlements.json` appears once, the centre rule next to the line, and that `settlements.json` is unchanged.

## Workflow follow-up

- After the last PR and owner visual confirmation, synchronize territory-borders and archive.

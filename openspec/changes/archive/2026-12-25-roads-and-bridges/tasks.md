# Tasks

Prerequisite: settlement-generation slice 1 (towns). Section 3 also needs its slice 2, section 4 its
slice 3. Each numbered section is one PR; open it before the next. For every section include tests and
docs, run make check, add a changelog fragment and update both roadmaps. Show the listed images to the
owner.

## 1. Town roads on regions

Owner sees: a preview of a 4 km area with roads between towns, stopping at water.

- [x] 1.1 Add nodes, the neighbourhood rule and the coarse route in `roads.py`; verify order independence, shared stretches, sea and lake rejection, the wrap join and cube-face edges.
- [x] 1.2 Add smooth lines, town ends and `region-export --roads` with `roads.png`, `roads.json` and a preview, leaving water unpainted; verify identical overlapping regions, unchanged bytes without the switch and repeat hashes, and report time and memory.

## 2. Bridges, fords and lake detours

Sections 2 and 3 are one PR, because both change the same lines of code.

Owner sees: close-ups of a bridge, a ford and a road bending round a lake.

- [x] 2.1 Lead the wet stretches of roads anew and round small lakes; verify no road pixel on a lake, recorded gaps and identical overlapping regions, and report time (target under 10 s per 1 km region on flat worlds).
- [x] 2.2 Add square bridges and fords with their records; verify banks dry, the angle, the length limit, joins, double crossings and crossings near a cut.

## 3. Village lanes

Owner sees: a preview of one town tile with its lanes.

- [x] 3.1 Add the lane tree and village ends; verify town road bytes unchanged, no doubled lanes and order independence.

## 4. Major roads and the overview

Owner sees: an overview of major roads beside region crops of the same places.

- [x] 4.1 Add major lines between the nodes of major tiles and `world-overview --roads`; verify no line on sea or lake pixels and repeat hashes.
- [x] 4.2 Make regions follow the lines; verify agreement per tile, report the distance between both and the cost on 256 km and Earth-sized worlds.

## Workflow follow-up

- After the last PR and owner visual confirmation, synchronize transport-network and archive.
- Revise border-generation for saved worlds before building it.

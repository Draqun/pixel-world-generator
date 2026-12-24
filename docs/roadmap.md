# Roadmap

Only unfinished work is listed below. Remove archived changes from the queue; their history
remains in `openspec/changes/archive/` and the changelog.

| Order | Change | Scope | Status / next step |
| --- | --- | --- | --- |
| 1 | [globally-consistent-water](../openspec/changes/globally-consistent-water/tasks.md) | Shared hierarchical water, optional major-water overview and smaller regional waterways | ✅ 30/30 tasks complete; enabled worlds have believable relief, natural water shapes, irregular small lakes, rivers that no longer follow the routing grid and join at natural angles, conditioned terrain, a major-water overview and detailed regional water; awaiting owner acceptance, then spec sync and archive |
| 2 | [biome-generation](../openspec/changes/biome-generation/tasks.md) | Physical slope, moisture, biome and seasonal snow layers of saved worlds | ✅ Complete; 13/13 tasks; 0 slices remaining; awaiting the owner's acceptance |
| 3 | [climate-bands](../openspec/changes/climate-bands/tasks.md) | Deserts, tundra and moisture by latitude on spherical worlds | ✅ 4/4 tasks complete; awaiting owner acceptance and archive |
| 4 | [globe-preview](../openspec/changes/globe-preview/tasks.md) | Saved overviews of spherical worlds seen as a globe | ✅ Complete; 3/3 tasks; 0 slices remaining; awaiting the owner's acceptance |
| 5 | [settlement-generation](../openspec/changes/settlement-generation/tasks.md) | Towns, villages and fortresses | ✅ 7/7 tasks complete; 0 slices remaining; awaiting owner acceptance and archive |
| 6 | [roads-and-bridges](../openspec/changes/roads-and-bridges/tasks.md) | Terrain-aware roads and river crossings | 🚧 In progress; 2/7 tasks; 3 slices remaining: bridges, village lanes, major roads |
| 7 | [border-generation](../openspec/changes/border-generation/tasks.md) | Territories and border layers | 📝 0/5 tasks; 3 slices; plan revised for saved worlds; needs the first settlement slice, not roads |
| 8 | [grassland-kinds](../openspec/changes/grassland-kinds/tasks.md) | Savanna and steppe instead of one kind of open land | ✅ 2/2 tasks complete; awaiting the owner's decision on the plan and the maps |

## Status legend

- 📝 Proposed: artifacts exist but implementation has not started; an unlinked entry still needs a proposal.
- 🚧 In progress: proposal or implementation work is underway, including an open PR.
- ✅ Complete: all tasks are checked; owner acceptance, spec synchronization or archive remains.
- ⏸️ Blocked: the row names the dependency or decision needed to continue.
- 📦 Archived: complete and archived; remove the row from this queue.

Task counts come from `openspec list --json`. Keep them and slice counts current as work lands.

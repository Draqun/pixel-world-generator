# World hydrology implementation status

Worlds created with `--hydrology hierarchical` have a persistent water network, and their overview
and regional terrain are conditioned to it. The overview can optionally show major water; regions
have no water layer yet. Worlds without hydrology keep their terrain bytes, and standalone water
is unchanged.

The next slice adds detailed regional water. See the
[tracked tasks](../openspec/changes/globally-consistent-water/tasks.md).

## Major-water overview

`world-overview --water none|major`, or `write_overview(..., water=...)`. `none` is the default and
keeps `overview/` (coverage ID `overview`). `major` publishes `overview-major/` under its own ID
with the same `heightmap.png` bytes, `water.png`, `water.json`, `water-preview.png`,
`metadata.json` and `README.md`. It never rewrites the other variant, regions or `world.json`.
`major` on a world without hydrology, `detailed`, `exact` and unknown values are rejected before
generation. `world-select` needs no image and behaves the same with either variant.

Selection uses the saved thresholds on backbone features only: every modelled sea, lakes by
`major_lake_area_m2` (1 km²), rivers and wide world outlets by `major_river_area_m2` (1,000 km² of
estimated drainage). `water.png` samples physical sea and lake footprints at pixel centres (sea over
lake over river), then draws each river as an 8-connected line at least one pixel wide, across the
wrapped join, the longitude seam and the poles. A sea or selected lake marks at least one pixel per
backbone node, and a lake's nodes are joined along its drainage links, so a narrow lake does not
break a river path. A river passing through a lake that is filtered out is carried through it.

An export is staged and then renamed into place before it is indexed. A process killed between
those two steps leaves a directory that `coverage.json` does not list; delete it by hand and retry.

`water.json` is compact canonical JSON in world coordinates (metres, or longitude/latitude degrees):
feature IDs, kinds, upstream and downstream IDs, lake outlet IDs, sea and lake polygons, river lines
with node surface elevations, physical width and estimated drainage area. A reference to a filtered
feature is listed under `omitted_upstream_ids`, `omitted_downstream_ids` or `omitted_outlet_id`.
Filtered water is counted in `omitted_by_presentation`; it remains part of the model.

Known limits, measured with seed 42 and default settings:

- Backbone cells of large worlds drain far more than 1,000 km² each, so nearly every land cell
  carries a "major" river. At 4,000 km and on an Earth-sized sphere the rivers form a dense mesh.
- A lake is any filled backbone depression of any size; on the Earth-sized sphere one covers a
  large part of the globe.
- The Earth-sized `water.json` is about 18.5 MB (about 105,000 polygons); the 4,000 km flat
  examples are about 2 MB.

## Definition and publication boundary

`pixel_world.world.HydrologyDefinition` is immutable. Its default model is `none`;
`hierarchical-v1` enables the backbone, its refinement and terrain conditioning. Its canonical dictionary includes all
settings and versioned constants. Loading a dictionary rejects missing/unknown fields, invalid
units/ranges, unsupported model versions and altered constants. Model identity hashes this full
definition together with the immutable world definition; coverage, file paths and display mode
are excluded.

Schema 3 saves the expanded definition in `world.json`, so `world_id` covers it and the choice
cannot change later. Creating an enabled project validates the model before any write. Projects
from older generators are rejected without migration; continue them with their recorded generator.

No generated hydrology snapshot is advertised as a stable public output format. The internal
snapshot exists for repeatability checks and records its format, model/world identities,
parameters, geometry units, routing, estimated areas, feature IDs and authoritative ocean facets.
Generation functions do no I/O.

## Global topology and physical area

The default backbone has 64 cells along a flat world's longest axis or each of six sphere faces.
Flat grids preserve physical aspect ratio and wrap only x when configured. Wrapped grids have
at least two x cells. Only real outer edges are drainage outlets; neither cube-face boundaries
nor export edges create outlets.

Every quadrilateral cell owns one routing site at its centre, its physical local source area
and at most one downstream cell/outlet. Each has four canonical edge-midpoint ports. Routing
and local budgets are not assigned to shared geometry vertices. This representation is directly
used as the parent of a 4 by 4 refinement patch; incoming flux crosses its shared ports.

Integer cube coordinates identify shared sphere edges and corners exactly, using the same
x-before-y-before-z ownership order as the existing atlas. The sphere has `6*n*n` parent cells
for face resolution `n`. Each cell's area is the sum of two spherical-triangle areas, not an
image-pixel area. Those areas sum to the sphere surface area, and accumulated source areas are
conserved up to floating-point roundoff. Their interpretation as fine-terrain catchments remains
approximate. Across wrapped edges, geometric triangles retain local unwrapped coordinates.

Shoreline geometry is separate: each quad has eight conforming triangles joining its centre,
edge midpoints and corners. Shared edge heights average the adjacent source-cell elevations;
corner heights take their maximum. This conservative corner rule prevents diagonal low cells
from inventing an ocean connection across an intervening dry cell. It is a recorded coarse
interpolation convention, not a promise to recover fine coastlines. Shared points are owned once
across face seams, and poles are covered by the same geometry.

## Oceans, lakes and rivers

Below-datum connectivity uses the complete graph. In bounded flat worlds, only low components
connected to real world boundaries seed ocean. Wrapped worlds first consider their real north
and south boundaries. If a wrapped world has no such ocean, or for spheres, the largest low
component by physical area becomes the model ocean; ties use the smallest canonical cell ID.
Other enclosed low components are basins. If no sample is below datum, ocean is absent.

Priority-flood begins at ocean sites and actual world outlets. A closed ocean-free sphere uses
its lowest cell as an identified terminal basin root, with canonical-ID tie-breaking. Routes
are acyclic and water surfaces do not rise downstream. Retained depressions share a surface and
one deterministic spill connection; changing routes within a lake recalculates ranks and
accumulation. A terminal basin root is not automatically an invented positive-depth lake.

Lake selection uses recorded minimum area and maximum retained depth, retaining the connected
wet footprint when it qualifies. River selection uses model-estimated accumulated square metres.
Width is `min(max_channel_width_m, max(1, sqrt(area_m2 / 1_000_000)))` metres.
River geometry passes through the canonical shared outlet port; world outlets extend to the
actual world boundary rather than stopping at the edge cell centre. Stable IDs identify
rivers, lakes, ocean components, terminal basins and true world outlets. Downstream references
skip dry, subthreshold channel sites and still resolve to another feature or a true root.

Ocean geometry is fixed by clipping the backbone triangles at the sea datum and retaining only
the selected ocean components. Shared intersections use one arithmetic direction per edge.
Future regional materialization consumes these facets; it cannot infer a new ocean connection
from local elevations. Coarse islands remain dry, but sub-backbone straits and coastal islands
are unresolved. Conditioning keeps the sea bed below the
datum inside these facets.

## Canonical refinement and shared geometry

`pixel_world.water_refinement` refines a complete parent into sixteen children, regardless of
export rectangles. Cell IDs contain the face, depth and global grid indices. Exact rational
flat coordinates and primitive integer cube vectors identify ports across levels, wrapped
edges and spherical seams. Each shared port carries one position, surface elevation and
model-estimated drainage area.

A patch subdivides only its parent's local physical source area, with a residual correction.
Imported area enters exactly once at its canonical owning child. Child accumulation replaces
the coarse allocation; it never adds that allocation again. All children drain through an
acyclic graph to the prescribed parent outlet. No upstream fine patch is evaluated.

Parent-keyed routing uses the existing coordinate terrain as a suitability field. Published
river geometry, widths and profiles remain immutable. Orthogonal child channel paths pass
through their transport ports and stop at the first physical receiver. A candidate is excluded
if that contact would create a lower sink than the containing child's prescribed outlet; it
cannot divert the parent drainage budget into incidental water. Prescribed low inlets
receive constrained routes around higher inherited carriers. Boundary-only channels constrain
transport only when an incoming port carries their profile; an incidental boundary crossing is
not an additional inlet. Sea and lake planes determine the wet surface where they cover a
river curve. Ordinary child interfaces crossing an active inherited
carrier use that curve's surface; upstream potentials accommodate the shared datum without
changing the carrier's exact locked ports. The coarse snapshot remains unchanged.

New channel geometry records the prescribed datum at every transport point it crosses,
including bends coinciding with an inlet. A low inlet may reach the exact parent outlet at a
shared corner instead of crossing a higher edge midpoint. Before accepting a new carrier,
check that it preserves access from the known inlets of every affected child. This uses at
most sixteen fixed-size routing graphs; it generates no finer terrain or geometry. Conflicting
candidates are excluded deterministically.

New tributaries use the same physical-area thresholds and width rule as the backbone. New
lakes belong to a common canonical parent, share one surface and retain a physical spill path,
even when its river symbol is below threshold. Coarse lakes gain explicit outlet descriptors
without changing their original records. New lake polygons reserve a dry bank of 1/16 of a
child span along their outer boundary, avoiding unrelated transport ports; their thresholds
use the actual polygon area. They exclude inherited water footprints and channel widths.
The same feature ID, complete geometry and profile are returned across crops and query order.
Features below the saved finest scale remain unresolved; this is procedural drainage, not an
exact solution of the eventual metre-resolution heightmap.

The internal query takes face-grid windows in coarse-cell units. It expands them by a fixed
128 m context, splits wrapped windows and maps spherical edge/corner context onto adjacent
faces. It returns complete ancestor-owned features touching the canonical working patches;
regional raster clipping is pending a later slice.

## Overview anchors

Every overview pixel centre is an anchor: its height is fixed by the coarse geography and backbone
water only, so a region and the overview agree there whichever is exported first. The lattice comes
from the saved `overview_resolution`, not from exported images.

Finer water therefore keeps clear of anchors. The centreline of a new river stays at least half its
width plus 1 m away, and a new lake contains no anchor and none within 1 m of its shore. A
conflicting river is retried once on a bounded detour inside its child cells, then omitted; a
conflicting lake is omitted. The outcome belongs to the model and never depends on the request.
Backbone water is exempt because it defines the anchor heights.

This costs detail in small worlds with a dense overview: at 16 km and the default resolution of 512,
anchors are about 31 m apart, so no new lake of the minimum 4,096 m² fits. Lower
`--overview-resolution` to keep small lakes. Planetary worlds are practically unaffected.

## Terrain conditioning

`pixel_world.conditioning.WaterConditioner` runs after regional relief and erosion and only lowers
terrain. Each wet bed is at least one 16-bit height step below its water surface. River banks blend
back to untouched terrain at twice the channel width from the centreline, at most 128 m; sea and
lake banks end 128 m from the shore. Beyond that, terrain is identical to an unconditioned world.
Overlapping constraints take the lowest bed. A surface too low to encode a submerged bed is an
error, not a dry pixel.

The result depends only on position, original height and canonical geometry, so tiles, crops and
request order give identical samples. Finer influence fades to zero within 1 m of an anchor.
Dry ground beside a river may still lie below its surface: conditioning never builds levees.

## Determinism and resource limits

The coarse heights use the existing `world.geography` stream; routing and topology consume no
random numbers. Drawing from the independent `world.water.backbone`, `world.water.refinement`
or `world.water.basins` namespaces cannot change the backbone. Refinement uses
`world.water.refinement:<canonical-parent-id>` rather than query order. No global
random state or unordered traversal decides results.

Preflight arithmetic caps backbone cells and supporting geometry vertices at 1,048,576 each before mesh allocation.
It rejects worlds that cannot reach the configured finest span (default 64 m) with at most 16
fourfold refinements, unrepresentable physical area and vertical encoding that cannot leave a
submerged height quantum below sea. Ocean and feature geometry share an aggregate 1,048,576-vertex limit checked
while building pure results, before any publication. Work scales with the bounded coarse graph,
never a metre-resolution world raster. Queries accept at most 64 windows. Arithmetic preflight
counts the union of intersecting canonical patches and ancestors, rejecting more than 65,536
patches before terrain sampling. Geometry, including spill descriptors, has an aggregate
1,048,576-vertex cap. Depth-first evaluation holds only the ancestor stack (at most the saved
depth), returns bounded geometry and retains no fine cache. Work does not expand into fine
upstream catchments; excessive requests fail instead of silently reducing detail.

Run the focused regression checks through the existing target:

```sh
make test ARGS="tests/test_world_water.py tests/test_water_refinement.py tests/test_conditioning.py tests/test_world_terrain_water.py"
```

Tests cover definition round trips, no-write rejection, shared geometry, physical area, ocean-free
and enclosed-basin cases, lake spill ownership, root flux conservation, stable feature connections,
allocation preflight, local/imported area conservation, deep profile constraints, cropped and
seam-crossing queries, bounded work and repeated serialized output hashes. These checks do not establish visual
quality, exact fine-terrain drainage or production performance.

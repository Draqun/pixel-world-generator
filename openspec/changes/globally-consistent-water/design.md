# Design

## Context

See proposal.md for motivation. `WorldDefinition` currently has schema 2 and includes the
installed generator version in its content identity. `overview_resolution` defines a saved
sampling lattice, not just a freely changeable image size. `generate_overview` samples the coarse
geography field; `generate_region` adds coordinate-keyed detail and bounded erosion while
restoring those reference samples. Keep that agreement.

`water.drainage` seeds every image boundary, and `accumulation` counts standalone raster cells.
Neither constitutes global world hydrology. `region_metadata` and `write_region` currently reject
all water except `none`. `write_overview` publishes a single `overview` coverage record;
`write_region` already stages files and preserves indexed output on interruption. The standalone
Textual interface is not a saved-world browser; extending it is outside this change.

The owner's requested behavior is two world views (without water or with the largest waterways),
with smaller rivers and water bodies revealed by regional generation. Technical choices below
are this proposal's recommendations, not claims of prior owner approval or proven performance.

## Goals / Non-Goals

**Goals:** One immutable procedural water geography; world-space continuity and deterministic
materialization; explicit coarse/fine fidelity; bounded work; channels consistent with terrain.
Support bounded flat worlds, wrap-x worlds and spheres, including seams and poles.

**Non-Goals:** Exact planetary metre-scale runoff, rainfall/discharge simulation, seasonal water,
deltas or braided channels, underground flow, water animation, game integration, arbitrary zoom
UI, retrofitting old exports or implementing downstream biome/settlement/transport proposals.
Small water means features above a finite recorded generation scale, not every possible puddle.

## Decisions

### 1. Use a hierarchical procedural model

Alternatives considered:

- Run the existing solver per requested region: cheap, but changes outlets with export bounds.
  Even a fixed halo cannot resolve arbitrarily distant drainage dependencies. Rejected.
- Solve the complete world at one metre, possibly out of core: closer to exact drainage but work
  and storage scale with world area and defeat deferred planetary materialization. Rejected.
- Solve a bounded global backbone and deterministically refine canonical cells on demand:
  selected. Preserves geography while explicitly approximating catchments and fine terrain.

This adapts the general idea of hydrology-driven procedural terrain, rather than claiming to
implement a published algorithm verbatim. Background: [Genevaux et al., 2013](https://www.cs.purdue.edu/cgvlab/www/publications/Genevaux13ToG/).
Use priority-flood for bounded routing problems, with explicit seeds and stable tie-breaking;
see [Barnes et al., 2014](https://arxiv.org/abs/1511.04463). Neither source proves this proposed
hierarchy's continuity; synthetic invariants and reference fixtures are required evidence.

Add a pure `world_water.py` module, keeping I/O in `writer.py` and CLI orchestration in
`world_cli.py`. Reuse `step_rng` with separate `world.water.backbone`, `world.water.refinement`
and `world.water.basins` names, then stable keys from canonical cell/feature identifiers.
Never advance a shared RNG according to query traversal order. Keep legacy `water.py` unchanged
unless extracting a genuinely reusable primitive preserves its standalone regression fixtures.

### 2. Persist the model separately from presentation

Add a validated hydrology definition in schema 3: `model` is `none` or `hierarchical-v1`, with
all versioned generation constants expanded in saved JSON. New project creation retains `none`
as the compatibility default; `--hydrology hierarchical` explicitly enables the new model.
Algorithm changes bump the generator version. Model identity hashes the immutable generation
definition and water parameters; paths, coverage, caches and display mode are excluded.

Proposed v1 constants/defaults (implementation decisions, adjustable during review):

| Setting | Default / limit | Role |
| --- | --- | --- |
| Backbone resolution | 64 cells per long flat axis / per cube-face axis | Global topology, independent of overview image |
| Refinement factor | 4 per axis | Canonical child cells, at most 16 per parent |
| Target finest cell span | 64 m | Routing detail, not output pixel size |
| Maximum refinement depth | 16 | Reject worlds that cannot reach the target within this depth |
| Minimum river drainage estimate | 1,000,000 m² | Physical feature selection |
| Minimum lake area / retained depth | 4,096 m² / 0.5 m | Physical feature selection |
| Minimum depth of a coarse backbone lake | 8 m, at most 2% of the height range | Shallower coarse depressions are crossed by rivers |
| Minimum sea share on wrapped or spherical worlds | 0.5% of the world surface | Ocean selection |
| Major river / river system / main stem | 8 / 24 / 48 mean backbone cells | Overview presentation defaults |
| Major lake display threshold | 1,000,000 m² | Overview presentation default |
| Physical channel width cap | 64 m | Bounded feature/context footprint |

Sub-64 m routing is unresolved, although continuous geometry is sampled into one-metre exports.
Do not call a one-metre raster a one-metre catchment solution. Very small worlds can have no
qualifying rivers or lakes; this is a valid processed result. Validate positive finite sizes,
consistent thresholds, depth and width limits and vertical encoding before project creation.
Presentation thresholds only filter existing physical features and cannot create new water.

### 3. Backbone topology and oceans

For flat worlds use a rectangular cell graph with physical aspect ratio (at least one cell on
each axis); wrap x only when recorded. For spheres use six canonical cube-face grids and shared
edge ownership via `coordinates.py`; compute cell areas and distances on the sphere, not as
latitude-independent image pixels. IDs are topology + face + level + integer cell coordinates;
fixed face ordering and smallest canonical ID break edge/corner ties.

Sample coarse geography, build below-sea connected components and record ocean roots. On bounded
flat worlds, only components connected to actual below-datum world boundaries seed sea. On
wrapped and spherical worlds, every below-datum component covering at least the recorded minimum
share of the world surface is sea as well. If no component qualifies, select the largest one, ties
by smallest cell ID; other enclosed components remain basins. A wrapped world's real north/south
boundary components always qualify. If none is below datum, there is no ocean.
This is a recorded coarse ocean convention, not a proof of exact fine-resolution connectivity.

Priority-flood from ocean roots and real bounded-world outlets establishes an acyclic drainage
forest, filled levels, depression groups and topological ranks. A fully closed ocean-free graph
uses its lowest cell (ID tie-break) as an explicit terminal basin root. Lakes have stable basin
IDs, spill surfaces and outlet connections; terminal lakes are explicitly marked without an
invented sea or region-edge outlet. Assign physical cell-area budgets and accumulate in stable
topological order. Counts are exact on this chosen graph; their interpretation as real terrain
catchment area is approximate. Major features are selected from this complete backbone.

Implementation detail for slice 1: each quadrilateral parent owns one centre routing site,
its physical cell area and one prescribed downstream edge port or true world outlet. Incoming
flux and the cell's own source area remain distinct. Spherical areas sum the two physical
triangles of each quad. Integer cube keys make shared edge/corner ownership exact. Retained lake
cells route to one deterministic spill before recomputing ranks and accumulation.

Shoreline geometry uses a separate fixed eight-triangle fan per cell: centre, shared edge
midpoints and corners. Edge and corner heights average the adjacent centre samples, so a shore
crosses the grid at a slant. A corner whose low cells meet only diagonally takes the maximum,
preventing them from connecting across a dry cell.
This supplies a continuous piecewise-linear coarse shoreline while the parent routing domains
remain quadrilateral. Future refinements consume the prescribed shared ports and frozen geometry.
The internal definition round-trips independently; saved schema 3 and enabled-world persistence
remain in slice 3, so earlier slices cannot publish incompatible unconditioned worlds.

#### Coarse relief of enabled worlds

The six-wave geography field is smooth at backbone scale. Drainage over it runs in parallel lines
and never converges: the median cell drained 3 to 7 cells. Enabled worlds therefore use value
noise of several octaves, keyed by coordinates and drawn from `world.water.backbone`. Wavelengths
are fixed fractions of the long flat axis or cube-face edge, so relief matches the backbone at any
world size. For the `world` and `region` geographies it replaces the six waves; for `island`,
`continent` and `peninsula` it is added to the chosen shape. The peninsula shape is widened and gets
weaker relief, because the old one left almost no land for rivers. Island and peninsula relief fades out far below sea
level, so land never reaches a world edge that must be sea. Disabled worlds keep the old
coarse field, and so their overviews. Adding relief to routing only was tested and rejected: rivers
then cut 18 to 42 m deep into terrain that does not show a valley, and coastlines disagree with the
ground.

Coarse depressions shallower than the recorded depth are not lakes; rivers cut through their sill
instead of crossing on the fill, so backbone river surfaces follow the ground downstream. The sill
that holds a retained lake is never cut, because that would drain the lake. This only affects
backbone lakes. Fine lakes keep their own smaller threshold. A lake outlet that carries a visible
river (one above the river area threshold) is drawn from the shore, not from the next cell centre.
An outlet below that threshold stays a dry connection descriptor.

### 4. Refine canonical cells, never output rectangles

A refinement patch is one whole parent cell and its 4 by 4 child graph. Its inputs are the parent
routing rank, inherited channel/basin geometry, outlet ports, surfaces and drainage budget.
Construct shared ports once using the canonical owner of each parent edge; transport coordinates
across face seams through the canonical cube mapping. Opposite sides consume the same port data.

Each patch samples the existing coordinate-keyed terrain as a suitability field. Route child
tributaries with an explicitly seeded priority-flood toward inherited channels, inherited lakes,
or the parent's prescribed outlet. No child chooses an arbitrary patch edge as an outlet.
All internal paths decrease a stable routing rank; all external transitions inherit the parent
DAG. Parent river geometry and parent lake footprints/surfaces are immutable obstacles/targets:
refinement adds features but cannot meander an already published parent river or resize its lake.
Geometry may be subdivided without changing its world-space locus.

Keep two quantities separate: the parent's local source area and imported upstream flux.
Subdivide only local source area among children by physical area in fixed order, with a residual
correction so the sum equals the parent local area. Inject each imported port flux exactly once
at its owning child. Accumulate through the child DAG, requiring parent outlet flux to equal
parent local area plus all imported flux (or record that budget at a terminal basin). A parent
cell has one prescribed downstream outlet; children cannot repartition its flux to a different
neighbour. Refined contributions replace coarse allocation, never supplement it. These are
procedural drainage budgets, not recomputed fine-terrain catchments. Width is a bounded monotone
function of that model budget,
`min(64, max(1, sqrt(area_m2 / 1_000_000)))` metres. No later query changes a parent width.

The internal implementation uses carrier paths with exact rational/cube-vector port identities. A
new channel is routed along centres and edge midpoints of children, which has right angles, and is
then curved before it is accepted: it keeps every port it passes and crosses each edge at a right
angle, turns as an arc in between, and swings to a random side where it would run straight through a
child. The curve is cut at the first water it touches and passes the same checks as the straight
line (receiver level, low inlets, overview anchors); if none of three curves passes, the straight
line stays. Finer patches inherit the curve itself, so their rivers end on it and their lakes keep
clear of it. Rejected: routing on straight lines and bending the finished rivers of a query. Finer
water then knew only the straight line: bent rivers crossed each other, ran through lakes and over
anchors, and a brook could reach its moved receiver through tiles that did not list it. A lake drains into
water of its own patch, and a curve, unlike a line along a patch border, passes through one patch only,
which cost about a quarter of the new lakes. So a lake with an outlet below the river threshold may
drain through the patch outlet instead, to the water known downstream, if it is at least 3 m deep.
Rejected: the same without a depth, which made up to three times as many lakes as before the curves,
and a minimum catchment, which fitted worlds of 256 km or of 4,000 km but not both. A new lake is left
out if the ground around it, where its bank ends, is by its median more than 3.5 m below it: it would
stand on a visible mound. Rejected: lowering such lakes. All those more than 2 m above the ground in
the measured windows stood at the level of their outlet, so a lower lake would drain uphill. Curves also cross grandchildren at places where no
tree keeps every carrier a little more often. Constraints stop at the prescribed outgoing interface; boundary-only curves carry
transport only when an imported port matches their profile. Sea/lake polygons take surface
precedence over covered curve segments. Ordinary child interfaces crossing an active inherited
carrier use that curve's surface; upstream potentials accommodate the shared datum without
changing the carrier's exact locked ports. Low prescribed inlets use constrained least-excavation
routes around higher immutable carriers. The same holds where no tree keeps every carrier at
all (`_carrier_route` raises): the patch then grows by priority over the connected child grid, with
carriers directing their own cells only while all sixteen stay reachable, and every surface between
the one downstream and the lowest inlet or carrier level upstream. This is total by construction;
the price is a child budget that may cross a drawn river below its level. Routes that succeed with
every carrier are unchanged. New geometry is excluded if its first physical
contact lies below the containing child's prescribed outlet, preventing a new incidental sink.
New curves explicitly preserve all crossed transport-point datums. Low inlet paths may use
an exact shared outlet corner instead of a higher edge midpoint. Candidate carriers undergo a
bounded, terrain-free feasibility check of the sixteen child routing graphs and are excluded
if they block an existing lower inlet. Query order never participates in those choices.
New basin outlines reserve 1/16 child-span banks on their outer boundary, keeping their surface
away from unrelated transport ports; lake thresholds use the final outline's physical area. A patch
that already touches a lake gets no new one: what is left of its depression would be a sliver beside
that lake. Channels may cross a depression that holds no lake.
Explicit shore-to-receiver spill descriptors remain present below the river display threshold.
The query accepts at most 64 windows and streams intersecting canonical patches depth first,
with no persistent fine cache. A fixed 128 m context crosses wrapped and cube-face boundaries.

New small basins belong to a canonical parent and must lie inside that parent's dry footprint;
their outlets join its prescribed drainage. Larger basins crossing child cells are defined by
the common ancestor, not independently fitted by the children. A basin crossing an export edge
is therefore still one feature.

Ocean geometry has a separate authoritative rule: build a continuous piecewise-linear
below-datum footprint from the backbone samples, clip it to the identified ocean components,
and freeze that polygon geometry. Use the fixed conforming fan triangulation described above and
shared edge intersections/ownership, including cube corners; all distances and surface geometry
are interpreted in world space. Refinement can subdivide its edges but cannot discover straits,
new coastal islands or new ocean connectivity. An isolated fine below-datum depression outside
that footprint is eligible for freshwater, never a new ocean seed. Coarse-representable islands
are retained; coastal islands smaller than the backbone representation remain unresolved. This
choice trades fine coastline discovery for bounded, order-independent ocean identity. Sea bed
conditioning below the common sea datum makes the footprint consistent with fine terrain.

Compute only intersecting canonical cells, their ancestors and bounded geometry influence
neighbours, in sorted order. The full global backbone is bounded; refinement never recursively
follows upstream siblings. A query's detail depth comes from the saved model and physical cell
span, never viewport size or available RAM. A region includes all supported levels intersecting
it; overview selection uses major backbone features. Generating a larger regional rectangle
cannot reveal a different network at common sample positions.

### 5. Condition terrain without making visibility affect it

The existing unconstrained fine relief can obstruct a prescribed coarse river. Painting water
through a mountain is not an acceptable solution. For enabled worlds, make channels/basins a
coordinate-defined terrain constraint, evaluated after regional relief and erosion. Inherited
channel surfaces descend between routing nodes; fill plateaus have equal surfaces and acyclic
rank. Lakes have one horizontal surface at the modelled spill elevation or terminal level.

Within the physical wet footprint (including the authoritative ocean polygon), lower the bed
below the water surface by at least one world height quantum, with a bounded bank transition out to twice the channel width (maximum 128 m).
Ocean and lake bank transitions are likewise bounded to 128 m from their fixed shorelines.
Use an analytic distance/profile field from canonical world geometry; overlapping constraints
combine by minimum bed elevation in a stable order.
Within 128 m of a lake, dry ground is raised to at least the lake's surface at the shore, fading out
with distance; otherwise land beside a lake lies below its water, by up to 4.9 m in 0.12.0. Between
lakes the height is a mean of the ground and of each lake's surface, weighted by the distance to that
lake. Rejected: the highest of the single banks, which left a straight crease halfway between two
lakes. Lakes are added in the order of their level and name, so a region equals its parts. It keeps
the 32 m and 8 m octaves of the terrain detail and slopes down to rivers over 24 m. The bed of a lake
is raised likewise within 24 m of the shore, up to one quantum below the surface: raising the dry
side alone left a step of 0.8 m (median) at the waterline. Nothing is raised at overview anchors,
which leaves pits of about 1 m radius there, or beside seas. Basin conditioning similarly guarantees a
submerged bed inside the authoritative footprint. Quantization must leave at least one uint16
step of positive depth; reject unrepresentable configurations before publication rather than
clipping them into dry water pixels. Outside influence footprints terrain is unchanged.

Fine erosion is a pre-conditioning operation. Evaluate the same constraints at overview reference
positions; final regional anchor restoration uses the conditioned reference value. Define every
protected reference value from raw coarse geography plus backbone-only
conditioning, independent of requested refinement depth. Finer-only conditioning tapers to zero
at these known world-lattice positions. When a fine feature is first constructed, treat anchor
clearance circles as routing obstacles: the water of a new river (half its physical width, or
0.75 m if that is more) stays at least 1 m from an anchor; the entire new lake wet footprint, including its interior,
excludes the closed 1 m neighbourhood of every protected anchor. Inherited
backbone wet geometry is exempt because it already defines the reference value. Use the saved
overview lattice, not whichever image has been generated. Route tributaries around obstacles
with deterministic ties; omit an infeasible new candidate deterministically from the model,
never only from one request. Fine lake candidates with conflicting anchors are similarly
excluded. Record this placement limitation and test a tributary detour; do not let fine wet
pixels at anchors violate positive depth or change the protected reference value.

This changes terrain only for the explicitly enabled new generation model, with independent
streams. `--water none` hides files/overlay but still uses this conditioned terrain. Selection
thresholds or symbolic widths in an overview must not feed back into terrain conditioning.
Keep preview.png in regional output terrain-derived; the overview water overlay has its own file.

#### Natural shapes

Backbone and child cells give rectangular lakes, right-angle rivers and jagged coasts. Routing,
flux, identities and saved geometry stay on that grid, the carrier. A real position is mapped onto
the carrier before anything is evaluated there: coordinate-keyed noise displacements from the
`world.water.displacement` stream, applied octave by octave with amplitude a small fraction of each
octave's wavelength (at most of half the width on a wrapped world, whose noise lattice holds at least
two periods) so that every step is invertible, then a smoothing of the larger courses over several
cells, then a smooth deformation of each backbone cell where the river turns, which makes the right
angle a slant. All steps are homeomorphisms, so connections survive, and neighbouring tiles evaluate
the same function. Fine terrain detail is read after the noise and before the other two steps.

The whole enabled world is displaced, relief included, not only the water: displacements as large
as a backbone cell would otherwise push seas onto hills and leave ground below the datum dry.
World edges map onto themselves. The wrap join, cube seams and poles stay continuous. Query context
covers the carrier positions of the requested pixels, and region and overview agree at every
overview anchor.

Physical width and bank distances are measured on the carrier and vary locally with the
displacement; this is recorded in metadata. A river is wet within 0.75 m of its course in the
world, whatever its width: 0.75 m exceeds half a pixel diagonal, so every course wets an
8-connected line on the one-metre raster.

Anchors are fixed world positions and finer water is routed on the carrier. The anchors that can
matter to a cell are carried forward, and the 1 m clearance is multiplied by the stretch of the
displacement towards each one, with 12% added because it is measured at the anchor only. Where overview samples are 3.5 m or less apart there
is no room for finer water between them and none is added, which also bounds the anchors per cell.

Sea, backbone lake and terminal shores are cut at corner heights averaged over the incident cells,
except that a corner whose low cells meet only diagonally takes the maximum, so water never crosses
a dry cell.

A fine lake is one irregular outline inside its children: a union of discs of changing radius, from
the centre of the outlet's child to the widest place within reach and into up to two bays, with a
shore rippled by noise from the patch's own stream. A disc takes 0.69 of the room between the dry
banks, and ripples and blending need the rest, so there are no necks and the shore never follows a
child. The outline is saved with convex parts, which the conditioner and the biome layers test
points against; distances are measured to the outline. Flooding a noisy bowl up to a level was tried
first: it left necks, and the shore still followed the children.

The price is coverage: a lake covers about a quarter of its children, so fewer depressions reach the
minimum area, and lake area falls more than the number of lakes: from 34.2 to 13.5 km² in sampled
windows of 4,000 km worlds, for 83 and 65 lakes. Default worlds of 4 to 16 km never had new lakes,
for want of finer cells or because of dense overview anchors. Worlds of 4 and 8 km with a coarser
backbone, made from Python, lost all of theirs. Children a lake leaves dry, or that get no lake at
all, carry their river on, so there are more rivers and some are wider than before.

Levels in a patch are breached like those of the backbone, after routing and before anything is
drawn. The priority flood gives the tree; then each child is lowered to the lowest ground on the
course above it, bounded below by the child it drains to, the patch outlet and levels that inherited
water prescribes. The port between two children takes the level of the lower one. Averaging the two
centres instead, as before, put ports up to several metres above the ground there, and every finer
patch had to flood up to its port. The ground is also sampled at four points between neighbouring
centres, because kilometres lie between the nodes of a coarse course; twelve points gained nothing.
A new lake takes the lowest level of its children rather than the fill: at the fill it stood above
its shore and the raised bank looked like a dam. Backbone water keeps its levels, so what drains to
backbone water that is above the ground nearby still stands above it.

The overview `water.json` holds displaced geometry. The convex facets of a feature are dissolved
into outline rings (even-odd), and rings and river lines are subdivided until they are within a
quarter of an overview pixel of their true course; the tolerance is recorded in the file. The
facets alone would exceed the vertex budget once densified on an Earth-sized world. The format is
`major-water-overview-v2`.

On a whole-world overview one backbone cell is only a few pixels, so displacements within a cell do
not hide the grid. Two further steps do, to a large degree:

- Receivers: a cell drains to one of its strictly lower neighbours that the flood reached earlier,
  drawn from the `world.water.routing` stream in proportion to the drop times the square root of the
  area that neighbour has gathered so far, highest-flooded cells first. Paths stay acyclic and surfaces, lakes and
  sills do not depend on the draw. Equal levels flood in random order. A river with a choice avoids
  being the third into a cell, where the four arms would form a cross; if every
  way down has two already, it draws among them all. Cells with one way down are
  counted first, or half of the crosses would stay. It moves 1 to 3% of the
  cells, and because the displacement follows the channels, everything drawn from them shifts too: by a
  median of 34 m on 4,000 km and Earth-sized worlds, and by up to a cell beside a moved river. Ending the smaller
  side river further down the outflow would remove every cross, but its slanted course cuts finer
  cells at places their routing cannot follow: about one patch per join fell back to the last-resort
  tree. Without the area, even slopes
  carried parallel rivers one cell apart; the full area instead of its root gave more T-shaped joins
  and more stretch.
- Course smoothing: channels draining at least four cells are averaged along their path over
  several cells and get a small random bend from the `world.water.smoothing` stream. The result is an
  offset per half-cell vertex, interpolated by a quadratic B-spline. The difference between
  neighbouring offsets is limited so that the warp's Lipschitz constant is below 1 (0.88 flat, 0.90
  on a sphere), which makes it invertible. World edges and cube corners stay in place.
- Joins: cells meet only across edges, so inflows arrive at 90 or 180 degrees. A larger side river is
  smoothed towards the stem above the join, and where the stem runs straight the cell centre moves downstream as far as in a bend. The bend share is 0.75 instead of
  0.8, which pays for the extra stretch.

The two only work together: receivers alone leave steps on the grid (axis share 50% on an
Earth-sized world), smoothing alone leaves parallel combs. Stronger smoothing lowers the axis share
by one more point but stretches lakes and banks beyond what 0.10.0 did, so the noise displacement was
weakened to make room for it. Fine terrain detail is read before smoothing and bend cuts; reading it
after them showed as streaks in close-ups.

Terrain detail used to be multiplied by a gate that is zero at every overview anchor. Where the 512 m
and 128 m octaves are far from zero, the gate itself became visible: a regular field of dots 31 m
apart on a 16 km world. All saved worlds now subtract, per octave, a Catmull-Rom interpolation of the
octave's values at the anchors. An anchor acts about two octave lengths far, at most to the
second anchor and never across a pole. Octaves of at least twice the anchor spacing are dropped,
because anchors that close cancel them. The detail is scaled by 0.5, the mean of the old gate on flat
worlds; on spheres that gate also faded towards the poles and its mean was 1/3. At full strength the
ground beside rivers lay about twice as far below the water. Correcting all octaves together drew
rings around the poles of small spheres. Erosion still uses the gate, which shows on small worlds
from an erosion strength of about 0.1.

A 16 km world loses most of its detail height this way (standard deviation 1.07 m before, 0.16 m now;
median dry slope 5.2 before, 2.6 degrees now), because most of it was the pattern. Larger worlds keep
more: their anchors are further apart than the octaves are long.

Worlds without hydrology got the same correction one generator later, so their regions changed once
while their overviews did not. They use the same half weight: on worlds of 256 km and more it gives a
median detail slope of 1.9 degrees (1.7 with the gate) and a 95th percentile of 4.2 (5.4 with the
gate). Full weight would double both.

Refinement routes water at carrier positions, so it reads the detail at the real position where a
region shows that ground. Correcting at the carrier position instead left the routed ground 1.0 m
(root mean square) off the shown ground at 256 km; now it is 0.04 m. The inverse displacement stops
at a quarter of the anchor spacing: a closer one costs several times as much for centimetres.

Two other cures for straight courses were rejected. A finer backbone at 128 cells per axis took 2.5
times as long for the 4000 km overview (5.8 s against 2.3 s) with a `water.json` 4 times as large,
and the Earth sphere exceeded the ocean vertex budget. Diagonal (8-way) routing would need corner
ports shared by four cells and a rule against crossing diagonals in the refinement, so the 4-way
backbone stays; some parallel rivers a few cells apart on even slopes and T-shaped joins remain a
known limit.

### 6. Export interfaces and products

Extend existing Make-accessible commands; no second workflow or UI is needed:

```sh
make world-create PROJECT=out/world ARGS="--seed 42 --geometry sphere --geography world --radius-m 6371000 --hydrology hierarchical"
make world-overview PROJECT=out/world ARGS="--water none"
make world-overview PROJECT=out/world ARGS="--water major"
make region-export PROJECT=out/world ARGS="--x 0 --y 0 --width 512 --height 512 --anchor-lon 0 --anchor-lat 0 --water detailed"
```

These examples extend existing option names and become executable docs/tests. The Python writers
accept keyword-only water mode. `world-overview` defaults to `none`; `region-export` defaults to `auto` (detailed for
enabled worlds, none otherwise), resolved before metadata hashing. Explicit `none` omits water;
`major` is overview-only and `detailed` is region-only. Continue rejecting `exact`, unknown modes
and water requests for disabled worlds before generation or writes. No `coarse` alias is added.

An absolute river threshold is not selective: one backbone cell of a large world exceeds
1,000 km². A river is major when it drains at least 8 mean backbone cells and at least the minimum
river area, and belongs to a system whose mouth drains at least 24 cells. Main stems of at least
48 cells, or six times the river threshold where the minimum river area is larger, use a two-pixel
symbol. A lake is shown from 1 km² of its saved outline, the measure finer lakes use, not of the
cells that drain into it. These are presentation rules and never change terrain.

Keep `overview/` and coverage ID `overview` for terrain-only output. Major presentation uses
`overview-major/` and ID `overview-major`, with the same heightmap.png bytes and coordinate
selection, plus water.png, water.json and `water-preview.png` (terrain shading with blue water).
Generalize major river symbols to at least one overview pixel. Categorical overview pixels
represent generalized depiction, not exact fractional physical coverage. Sea and lake precedence
matches detailed output. A second variant never overwrites the first; retrying the same variant
continues to fail through no-overwrite publication. Variant choice is not world identity.

Region outputs retain heightmap.png, heightmap.r16, preview.png, metadata.json and README.md;
detailed mode adds physical-footprint water.png and water.json. Sample categories at canonical
pixel centres, using sea > lake > river precedence. Avoid partition-dependent image-space dilation.
Water.json includes canonical feature IDs, kind, parent ID, connected upstream/downstream IDs,
world-space geometry, modelled channel width and bank outlines, node surface elevations and
estimated drainage area; list
only intersecting features, retaining referenced outside-feature IDs and clipping provenance.
The network can be continuous even where a subpixel footprint has no sampled wet pixel.

Metadata records seed, generator/model versions and identity, all parameters, units, geometry,
resolved hierarchy/finest scale, source graph scale, approximation status, category legend,
presentation thresholds and generalization, unresolved detail and `exact_global_drainage=false`.
Separate omitted-by-presentation from unsupported-by-model. Water JSON/geometries use physical
coordinates and SI units, not metre-looking longitude values; spherical positions explicitly use
longitude/latitude degrees while widths/elevations/distances use metres.

Extend the writer's staged publication to both overview variants and every added artifact.
Include JSON, water PNG, overlay and README in coverage hashes. Preserve previous files/index on
write failure, cancellation and interruption, including the existing post-index-commit semantics.
Do not persist timestamps, execution order, absolute paths or timing results in generated artifacts.

### 7. Bound resources and prove the hierarchy before exposing it

Keep existing overview and regional raster/context caps of 1,048,576 samples. Cap backbone cells
at 1,048,576, a request at 65,536 refinement patches and 1,048,576 geometry vertices. Stream or
batch local graph/feature evaluation with a 64 MiB disposable in-memory cache cap; do not retain
all visited patches. Preflight depth and intersecting cell counts arithmetically. While building
bounded pure results, count actual feature complexity and reject excessive work before opening
any output directory. A failure must not leave project state or coverage partly updated.

Before CLI exposure, prove parent budget conservation, no cycles, stable ports, no recursive
upstream expansion, matching physical geometry across sphere faces and positive post-quantization
water depth. Synthetic fixtures must include ocean-free flats, enclosed below-datum basins, a coarse-representable coastal island and seam-crossing coast,
confluences, outlet lakes, a small lake crossing an export edge, inherited river versus fine
mountain relief and a river crossing an overview anchor. A failed invariant blocks delivery;
request-dependent feature removal is not a valid repair.

Use `make water-world-reference` for seed-42 flat bounded, wrap-x and spherical seam/pole examples,
with both overview modes, detailed confluence and small-lake crops, overlays and a suite README.
Choose/record additional deterministic seeds when seed 42 lacks a required feature. Measure peak
RSS, generated patch/vertex counts and wall time outside deterministic data. Publish measurements
and verify complexity on equal-sized requests in small versus planetary extents. Do not claim a
hardware speed target before measuring it; cap violations fail explicitly.

## Risks / Trade-offs

- Procedural drainage differs from exact runoff → label estimates and unresolved scales; reject exact mode.
- Coarse ocean topology misses narrow straits → record backbone scale and inherit its decisions;
  increasing it creates a different world, never patches existing exports.
- Immutable parent paths can look angular; conditioning can carve conspicuous trenches → inspect
  reference maps before acceptance; changing the construction requires a version bump.
- Anchor protection can exclude a small feature near a reference sample → record the constraint,
  test it explicitly and never let output bounds change the result.
- Seam/corner ownership and fixed drainage budgets are the hardest new logic → prove them with
  synthetic graphs before shipping presentation or detailed export support.
- Fixed resource caps reject some requests → actionable errors; no approximate fallback under an exact label.
- This is a larger slice than standalone water → seven PR sections; each stops after its PR opens.
- Enabled and disabled worlds with the same seed now have different relief → documented; hydrology is
  part of world identity and cannot be toggled on an existing project.

## Migration Plan

1. Introduce the validated definition/model and internal backbone, then canonical refinement.
   Until the required conditioning and export tests pass, reject public enabled-world generation
   rather than publishing incomplete terrain with a supposedly finished model version.
2. Ship terrain conditioning with the new schema/generator version before first enabled-world
   publication. Make the pending overview capability explicit until its slice lands.
3. Add major overview variants, then regional detailed products and reference evidence. Every
   slice runs make check and carries a changelog fragment and updated task counts in both roadmaps.
4. Keep standalone output pixel fixtures stable; deliberately update version-bearing metadata
   fixtures. Older saved generator versions continue to fail with the existing actionable error;
   use their recorded generator to resume. Do not add an unrelated compatibility migration.
5. Roll back by using the earlier generator with its own projects or creating a fresh disabled
   project. Do not downgrade/rewrite an enabled project or modify registered exports.
6. Do not archive until the owner accepts the completed reference outputs. Only then synchronize
   specs/archive and update both roadmaps. Biome reconciliation is a separate later change.

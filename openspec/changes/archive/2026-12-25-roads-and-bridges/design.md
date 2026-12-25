# Design

## Context

Settlements live on a lattice of town tiles of about 8 km. A region computes only the tiles around it,
so roads must too. Terrain is smooth: slopes rarely matter. Water matters: rivers are at most 64 m
wide, most under 10 m, and fine lakes are common in places. Fine water is expensive to ask for (a
10 km box took 36 to 45 s), so a road corridor cannot be queried as a whole.

Figures come from a throwaway prototype (flat 16 km and 256 km worlds, seeds 42 and 7) on a 20-core
machine at load 16 to 37, so times are upper values.

## Goals / Non-Goals

**Goals:** natural-looking roads; the same roads in every export; region cost independent of world size.
**Non-Goals:** ferries, tunnels, terrain levelling or carving, streets, traffic, road names.

## Decisions

### Three kinds of road

| Class | Joins | Width |
|---|---|---|
| lane | a village to the roads of its town tile | 3 m |
| road | neighbouring town tiles | 5 m |
| major | major towns | 7 m |

### Nodes and pairs, from cheap data only

- Every town tile with dry ground has one **node**: the centre of the box in which its town is searched
  (settlement step 1, no fine water), moved to dry ground off backbone rivers. Towns avoid desert and
  tundra, roads do not, so a tile where only such places are free has a node too. In a tile without a
  town the two roads that lie most straight ahead of each other pass near the node as one road, and the
  others join it. If all roads of such a tile come from one side, they end at the node.
- Two of the 8 neighbouring tiles are joined unless a third tile next to both has a node closer to each
  of them than they are to each other, with dry straight lines to both (relative neighbourhood rule).
  This gives an irregular mesh without crossing or doubled links, and it needs only the tiles around.

### Two stages

1. **Coarse route, no fine water.** A* on a 64 m grid inside the box of the two tiles. Cost per metre:
   `1 + (slope / 6 degrees)^2 + 0.9 x noise`, plus a surcharge beside backbone rivers. Sea, backbone
   lakes and slopes over 30 degrees are blocked. The surcharge reaches at least 0.75 of a cell from the
   river, or crossings cost nothing. The search stays within 2 km of the box around the two nodes. In 63
   pairs no road was lost by that and one took another way. No route means no road.
2. **Fine legs.** The drawn line is checked against fine water. Only the stretches that touch water are
   led anew, within 300 m of the box around them; wet stretches less than 192 m apart are led as one. A
   region computes the stretches whose box, with 100 m more, comes near it, each to its end.

Natural shapes come from five rules:

- noise in the cost (600 m and 230 m, stream `roads.wander`) makes routes wander on flat ground;
- the grid is a fixed subdivision of the town tiles and moves go in 16 directions, so routes that
  share ground share cells and merge in a Y instead of running side by side;
- smoothing looks only a few cells along the route, so shared stretches stay identical;
- ground near a node that already has a road costs half, or roads run in parallel there;
- the drawn line is a curve, never the grid path.

### Town and village ends

- If a tile has a town, its roads are cut 768 m from the node and continue to the town centre on a
  16 m grid. They end at the edge of the footprint. The town is computed only for regions near it.
- Lanes grow one tree per tile: villages in order of distance from the node, each by the cheapest way
  to the nearest road, not to the node, which a road may pass at some distance. Only in a tile without
  roads do they lead to the node. A lane that comes within 15 m of another way becomes one with it.
  Lanes use the village search box and end at the village itself.
- A node or end that falls in water moves to the nearest dry ground.

### Water

- **Lake in the way:** the stretch is routed again on an 8 m grid around the water.
- **River:** where the line crosses it, the road bends to cross at a right angle. A river up to 2 m
  wide is a **ford**. A wider one gets a straight **bridge** from bank to bank plus 3 m each side.
- Deck length limit: 100 m. Channels are at most 64 m wide, but the bent land widens some.
- Less than 120 m below a source, a second search with a price on the ground upstream of it looks for a
  ford. The road takes it unless the way round the source is shorter.
- The line is checked after it is drawn: if it is in water beside its decks, it is searched again without
  those decks. The best line found is kept, so this never makes a gap. A loop in it is cut off.
- Crossing places are fixed by the river, at most 6 m apart on the ground, so roads share them. The price
  prefers narrow ones, and it keeps a road that crosses twice to one bank.
- No bridge stands within 20 m of a river join; the road moves along the river.
- Sea and lakes are never bridged. If a stretch has no dry way, the road is split there, and `roads.json`
  lists the place in `gaps`.

### Major roads and the overview

- One search over the overview pixels, started from the nodes of all major tiles at once, links
  neighbouring major tiles. It uses nodes because finding the towns themselves takes minutes: 3 for a
  256 km world and 9 for an Earth-sized one. The same neighbourhood rule thins the links. This is complete, bounded by the overview size
  and the same for every export.
- The overview draws these lines, smoothed. It shows no town roads or lanes.
- A region follows them: consecutive town tiles of a line are always joined, and their road is `major`.
  If the town area of a tile is within 1024 m of the line, the node stays and the road leads into the
  town; else the node moves onto the line. Tiles that the line only clips are passed by. Town roads
  nearby merge into the major road.
- Finding the lines takes about a minute, on 256 km as on an Earth-sized world, so the project stores
  them once in `major-roads/`, as it stores countries.

### Files

`--roads` needs `--settlements`. `roads.png` is uint8: 0 none, 1 lane, 2 road, 3 major road,
4 bridge, 5 ford. Where they overlap the higher of bridge, ford, major, road, lane wins. No road pixel
lies on water unless it is a bridge or a ford. The heightmap is not changed.

`roads.json` holds three lists, each sorted by ID. All `x`, `y` are export pixels and may lie outside
a region; `world` is metres or longitude and latitude.

| roads | Meaning |
|---|---|
| `id` | `road:<tile>/<tile>` (lower address first) or `lane:<village tile>` |
| `class` | `lane`, `road`, `major` |
| `from`, `to` | tile addresses; `town:<address>` in `settlements.json` is the town there |
| `lines` | pieces inside the export, as `[x, y]` points about 8 m apart |
| `gaps` | places with no dry way, as `world` positions; usually empty |

| bridges and fords | Meaning |
|---|---|
| `id` | `bridge:<x>:<y>` (or `ford:`), the centre in the world to 1 m |
| `road_ids` | the roads that use it; they share one record |
| `ends`, `world_ends` | the two bank points |
| `length_m`, `width_m` | deck length and road width |
| `river_id`, `river_width_m` | the water feature crossed |
| `ground_m` | exported height at both ends; null outside the export |

### What borders need

Nothing from region roads. Capitals are major towns. The current border draft lets territory cross
water only on exported bridges, which cannot work for a whole world: borders should be computed on the
overview, at most using the major road lines.

### Code

A pure `roads.py`: nodes, pairs, routing and crossing geometry from arrays. It reuses the settlement
lattice, natural terrain, `FreshWater`, `query_water` and `WaterConditioner`. Streams
`roads.wander` and `roads.major`. Constants are versioned and recorded in metadata.

## Measured

| | 16 km | 256 km |
|---|---|---|
| coarse route per pair | 0.3 s | 0.2 to 0.4 s |
| fine leg of 512 m, median | 0.4 to 1.4 s | 0.8 to 1.9 s |
| town roads of one 1 km region, without lanes or town ends | 12 s | 16 and 30 s |
| river crossings | 4 in 16 km of road | 12 and 18 in 82 to 85 km |
| road on water outside bridges | 0.02% of length | 0.14% and 0.15% |
| lake detours (failed) | 0 | 6 (0) and 20 (0) |

The widest crossing was 21 m of water, and the two banks differed by at most 0.4 m in height.
Overlapping 1 km regions gave identical legs in all three cases tried. Without moving cuts clear of
water, 4 of 8 lake detours failed.

## Risks / Trade-offs

- [Roads are slow] With fine legs a 1 km region took 12 to 30 s more in the prototype, which converts
  every river of a query for every leg (about 1 s) and repeats queries. Slice 1 draws each line whole,
  without fine water, and takes 2 s on flat and 7 s on Earth-sized worlds. With fine water and lanes the
  built version takes 5 s on 16 km, 9 and 13 s on 256 km and 16 s on Earth-sized worlds, so the target of
  10 s on flat worlds is missed in one of two 256 km regions.
- [A road can stop at water a longer way could pass] Routes stay inside the box of their two tiles.
- [The overview may join what a region cannot] Water narrower than a pixel is invisible to it.
- [Road bytes change between slices] Slices 2 to 4 move roads; each follows the generator version rule.
- [Not prototyped] Spheres and wrapped worlds, fords and river joins as written here, cancelling double
  crossings, and major roads inside regions.
- [Not measured] Earth-sized and 4000 km worlds, where fine water queries are several times slower.

## Migration Plan

Additive and opt-in; exports without `--roads` stay byte-identical. Rollback removes the switch and
`roads.py`.

## Rejected Alternatives

- One world-wide network: cannot be built for millions of settlements.
- Routing each pair on fine water: minutes per road.
- Settlement positions as nodes: every region would first have to search 9 towns.
- Straight lines or plain grid paths: straight runs and 45 degree kinks.
- Routing each road around the earlier ones across tiles: results would depend on the order.

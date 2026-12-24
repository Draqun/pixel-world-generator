"""Serialize generated map layers and metadata."""

import base64
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import asdict, fields
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from pixel_world import __version__
from pixel_world.biomes import (
    BIOME_LAYER,
    BIOMES,
    MOISTURE_LAYER,
    PREVIEW_LAYER,
    ROCK_STEP_M,
    SLOPE_LAYER,
    check_region_biomes,
    overview_biome_metadata,
    overview_layers,
    region_biome_metadata,
    region_layers,
)
from pixel_world.borders import (
    BORDER_LAYER,
    BORDER_PREVIEW_LAYER,
    BORDER_RECORDS_LAYER,
    Countries,
    border_document,
    border_metadata,
    border_preview,
    border_raster,
    check_borders,
    countries_record,
    region_border_preview,
    settlement_countries,
    stored_countries,
    world_countries,
)
from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.globe import (
    BACKGROUND,
    RIM_DARKENING,
    SUBSAMPLES,
    draw_globe,
    globe_diameter,
    view_centres,
)
from pixel_world.major_roads import (
    MajorLine,
    check_road_overview,
    followed,
    major_lines,
    major_road_metadata,
    major_roads_record,
    overview_road_document,
    overview_roads,
    stored_major_roads,
    tiles_without_a_line,
)
from pixel_world.params import Params
from pixel_world.png import encode_png, read_png, write_png8, write_png16
from pixel_world.region_water import (
    GEOMETRY_TOLERANCE_M,
    check_region_water,
    generate_region_water,
    region_water_document,
    region_water_metadata,
    region_water_preview,
)
from pixel_world.regional import Region, generate_region, region_metadata
from pixel_world.roads import (
    ROAD_LEGEND,
    ROAD_RECORDS_LAYER,
    ROADS_LAYER,
    ROADS_PREVIEW_LAYER,
    check_region_roads,
    region_road_document,
    region_road_metadata,
    region_roads,
)
from pixel_world.settlements import (
    LEGEND,
    MASK_LAYER,
    RECORDS_LAYER,
    SETTLEMENT_PREVIEW_LAYER,
    check_region_settlements,
    major_towns,
    overview_settlement_document,
    overview_settlement_metadata,
    overview_settlement_preview,
    region_settlement_document,
    region_settlement_metadata,
    region_settlements,
    world_sites,
)
from pixel_world.world import (
    CoverageRecord,
    HydrologyDefinition,
    WorldDefinition,
    WorldProject,
    canonical_json,
)
from pixel_world.world_overview_water import (
    check_overview_water,
    draw_major_water,
    major_water,
    overview_water_document,
    overview_water_metadata,
    overview_water_preview,
    overview_water_raster,
)


def _file_table(files: dict[str, str]) -> str:
    return "| File | Purpose |\n| --- | --- |\n" + "".join(
        f"| [{name}]({name}) | {purpose} |\n" for name, purpose in sorted(files.items())
    )


def _standalone_readme(params: Params) -> str:
    files = {
        "README.md": "This generated guide.",
        "heightmap.png": "Authoritative 16-bit single-channel grayscale height data.",
        "heightmap.r16": "The same uint16 values, headerless little-endian, row-major.",
        "preview.png": "8-bit grayscale preview only; do not use for terrain heights.",
        "water.png": "8-bit categorical labels: 0 = dry, 1 = sea, 2 = lake, 3 = river.",
        "metadata.json": "Seed, generator version, all parameters and water legend.",
    }
    return f"""# Standalone map

{_file_table(files)}
## Scale and interpretation

All rasters are {params.size} × {params.size} pixels; 1 pixel = 1 metre horizontally.
The origin is top-left, x right and y down. Raw rows use the same orientation.
Height grayscale runs from dark (low) to light (high). Heights are locally normalized
for this standalone map; they do not share a world-project datum.
Decode a 16-bit value as `height_m = value / 65535 * {params.height_range_m}`.
The encoded minimum is 0 m; the full range is {params.height_range_m} m.
Sea level is {params.sea_level * params.height_range_m} m above that minimum;
subtract it for sea-relative elevation. The preview loses height precision.
Water is a label map, not grayscale elevation or water depth.
Biomes, settlements, roads and borders are absent.

This guide is generated deterministically with the data. See metadata.json for the
recorded generation inputs; this directory can be moved without changing the data.
"""


def _world_description(world: WorldDefinition) -> str:
    if world.geometry == "flat":
        dimensions = (
            f"width {world.width_m} m × height {world.height_m} m; {world.boundary} boundary"
        )
    else:
        dimensions = f"radius {world.radius_m} m; complete sphere"
    return (
        f"Geometry: {world.geometry}; {dimensions}.\n"
        f"Geography: {world.geography}; extent: {world.extent}.\n"
    )


def _hydrology_note(world: WorldDefinition, *, shown: str = "none") -> str:
    if world.hydrology.model == "none":
        return ""
    layers = {
        "major": "Major water only is depicted; smaller water is omitted from this\npresentation,",
        "detailed": "Detailed water of this region is included; outside it and below the finest\n"
        "saved scale,",
        "none": "Water layers are omitted from the\nexport;",
        "project": "Regional exports include water layers by default, the terrain-only overview\n"
        "omits them;",
    }[shown]
    return (
        f"\nHydrology: {world.hydrology.model}; model identity\n"
        f"`{world.hydrology.model_id(world)}`.\n"
        f"Terrain is water-conditioned for this model. {layers} the water is not absent from "
        "the world. Drainage area is model-estimated,\n"
        "not an exact metre-scale catchment. Projects from older generator versions are not\n"
        "migrated; continue them with their recorded generator.\n"
    )


def _project_readme(world: WorldDefinition) -> str:
    files = {
        "README.md": "This static generated guide; later exports do not rewrite it.",
        "world.json": (
            "Immutable world definition: identity, seed, versions, dimensions, "
            "datum and parameters."
        ),
        "coverage.json": "Live index of completed areas and their artifact SHA-256 hashes.",
    }
    absent = "World-linked water, biomes, settlements, roads and borders are absent."
    if world.hydrology.model != "none":
        absent = (
            "The optional `overview-major/` directory holds the same terrain with a generalised\n"
            "major-water layer. Regional exports add water.png, water.json and water-preview.png\n"
            "unless exported with --water none.\n"
            "Exports with --biomes add biome layers, `overview-biomes-<season>/` for the world.\n"
            "Regional exports with --settlements add towns, villages and fortresses,\n"
            "with --roads also the roads between towns, the lanes of villages, bridges and fords.\n"
            "`overview-settlements/` shows the major towns of the world, `overview-borders/` its\n"
            "countries. Regional exports with --borders show which country each pixel is in; the\n"
            "first export with borders stores the countries in `countries/`.\n"
            "`overview-roads/` shows the major roads of the world; the first export that needs\n"
            "them stores their lines in `major-roads/`."
        )
    return f"""# World project

{_world_description(world)}{_hydrology_note(world, shown="project")}
{_file_table(files)}
The optional `overview/` directory is created only when an overview is exported;
its README.md explains the coarse heightmap.png and metadata.json.
The optional `regions/` directory contains `region-<request-hash>/` exports, each
with README.md, heightmap.png, heightmap.r16 and metadata.json. These directories
may not exist yet. Consult coverage.json for what has actually been generated.

Each export belongs to this saved definition, regardless of export order.
Area guides are generated, hash-indexed artifacts: editing one invalidates its
coverage hash. Older projects without guides remain readable and are not retrofitted.
{absent}
"""


def _area_readme(world: WorldDefinition, meta: dict) -> str:
    regional = "grid" in meta
    files = {
        "README.md": "This generated, hash-indexed guide; edits invalidate the coverage hash.",
        "heightmap.png": "Authoritative 16-bit single-channel grayscale height samples.",
    }
    if regional:
        files["heightmap.r16"] = "The same uint16 values, headerless little-endian, row-major."
    files["metadata.json"] = (
        "World identity, seed, version, sampling, projection and vertical datum."
    )
    included = "layers" in meta["water"]
    major, detailed = included and not regional, included and regional
    if included:
        kept = "Intersecting" if detailed else "Major"
        files["water.png"] = "Categorical uint8 water labels, aligned with heightmap.png."
        files["water.json"] = f"{kept} water features, connections, modelled widths and surfaces."
        files["water-preview.png"] = (
            "Relief shading of this region with blue water; preview only."
            if detailed
            else "RGB terrain shading with blue water; preview only."
        )
    if "slope" in meta:
        files[SLOPE_LAYER] = "Uint8 slope of heightmap.png, aligned with it."
    if "biome" in meta:
        files[MOISTURE_LAYER] = "Uint8 moisture proxy, aligned with heightmap.png."
        files[BIOME_LAYER] = "Categorical uint8 biome IDs, aligned with heightmap.png."
        files[PREVIEW_LAYER] = "Biome colours under a light hillshade; preview only."
    if "settlements" in meta and not regional:
        files[RECORDS_LAYER] = "The major towns of the whole world."
        files[SETTLEMENT_PREVIEW_LAYER] = "Town markers over the biome map; preview only."
    elif "settlements" in meta:
        files[RECORDS_LAYER] = "Settlements whose footprint disc shows in this region."
        files[MASK_LAYER] = "Categorical uint8 settlement footprints, aligned with heightmap.png."
        files[SETTLEMENT_PREVIEW_LAYER] = "Footprints over relief and water; preview only."
    if "roads" in meta and not regional:
        files[ROAD_RECORDS_LAYER] = "Major roads of the world: the tiles they join, their lines."
        files[ROADS_LAYER] = "Categorical uint8 roads, aligned with heightmap.png."
        files[ROADS_PREVIEW_LAYER] = "Major roads over relief and major water; preview only."
    elif "roads" in meta:
        files[ROAD_RECORDS_LAYER] = "Roads, bridges and fords that show in this region."
        files[ROADS_LAYER] = "Categorical uint8 roads, aligned with heightmap.png."
        files[ROADS_PREVIEW_LAYER] = "Roads over the settlement preview; preview only."
    if "borders" in meta:
        files[BORDER_RECORDS_LAYER] = "Countries of the world: value, capital and neighbours."
        files[BORDER_LAYER] = "Categorical uint8 countries, aligned with heightmap.png."
        files[BORDER_PREVIEW_LAYER] = (
            "Countries, borders and any settlements over relief; preview only."
        )
    projection = meta["projection"]
    if regional:
        grid = meta["grid"]
        kind = "Regional terrain"
        sampling = (
            f"Dimensions: {grid['width']} × {grid['height']} pixels. Grid origin: "
            f"({grid['x_m']}, {grid['y_m']}) m.\n"
            "Sampling: 1 pixel = 1 metre on the regional grid; samples are at pixel centres.\n"
        )
        if world.geometry == "sphere":
            sampling += (
                f"Projection: {projection['name']}, fixed anchor longitude "
                f"{projection['anchor_lon']}°, latitude {projection['anchor_lat']}°.\n"
                "Maximum scale distortion including erosion context: "
                f"{projection['max_scale_error']}.\n"
                "One-metre grid spacing has projection distortion away from the anchor;\n"
                "see metadata.json projection limits and world corners.\n"
            )
        else:
            sampling += "Projection: flat; the grid uses world metres.\n"
    else:
        kind = "World overview"
        sampling = (
            f"Dimensions: {meta['columns']} × {meta['rows']} pixels. "
            f"Projection: {projection['name']}.\n"
            "This is coarse, projection-dependent sampling at pixel centres.\n"
            "Coastlines between samples and fine terrain are unresolved; samples do not\n"
            "represent uniform land/sea footprints. No regional erosion is applied.\n"
        )
        if world.geometry == "flat":
            sampling += (
                f"Pixel spacing: {projection['pixel_width_m']} m horizontally, "
                f"{projection['pixel_height_m']} m vertically.\n"
            )
        else:
            sampling += (
                f"Longitude step: {projection['longitude_step_degrees']}°; "
                f"latitude step: {projection['latitude_step_degrees']}°.\n"
                "The top edge is 90° N, left edge 180° W; longitude increases right,\n"
                "latitude decreases down. "
                f"Equatorial pixel spacing: {projection['equatorial_pixel_width_m']} m; "
                f"north-south spacing: {projection['pixel_height_m']} m.\n"
                "East-west span = equatorial span * cos(latitude); poles collapse.\n"
            )
    omitted = ", ".join(meta["omitted_layers"])
    unavailable = (
        "No world-linked water or exact global\ndrainage is available."
        if world.hydrology.model == "none"
        else "Exact global drainage is\nnot available."
    )
    if major:
        water = meta["water"]
        limits = water["thresholds"]
        shading = (
            "Water comes from water.png, not from sea-datum height shading.\n\n"
            "## Major water\n\n"
            "water.png labels: 0 = dry, 1 = sea, 2 = lake, 3 = river; sea takes precedence\n"
            "over lake, lake over river. It is a generalised depiction of the whole world:\n"
            "every modelled sea, lakes of at least "
            f"{limits['major_lake_area_m2']} m2 and rivers\n"
            "with an estimated drainage area of at least "
            f"{limits['major_river_drainage_area_m2']} m2,\n"
            "in river systems draining at least "
            f"{limits['major_system_drainage_area_m2']} m2 at the mouth.\n"
            "Rivers and small lakes are drawn at least one overview pixel wide, main stems\n"
            f"from {limits['main_stem_drainage_area_m2']} m2 two pixels. That symbolic\n"
            "width is not physical; water.json records modelled width_m and surfaces in metres,\n"
            "in world coordinates. Smaller tributaries and lakes are filtered out of this image\n"
            f"({water['omitted_by_presentation']['river']} river reaches, "
            f"{water['omitted_by_presentation']['lake']} lakes of the backbone) but stay in the\n"
            "model. Detail finer than the backbone is not shown; region-export shows local\n"
            "water. Terrain is conditioned to this water. water-preview.png is the overlay."
        )
        preview = ""
    elif detailed:
        water = meta["water"]
        shading = (
            "Water comes from water.png, not from sea-datum height shading.\n\n"
            "## Detailed water\n\n"
            "water.png labels: 0 = dry, 1 = sea, 2 = lake, 3 = river; sea takes precedence\n"
            "over lake, lake over river. Each pixel is the physical water footprint at its\n"
            "centre, except that a river is wet at least 0.75 m either side of its course, so\n"
            "it stays connected. Terrain is conditioned to this water, from the same evaluation."
            "\n\n"
            "water-preview.png shades the land by its relief within this region alone (hillshade\n"
            "from the north-west and a height ramp, both stretched to the region), so its greys\n"
            "do not compare between regions; read heights from the heightmap.\n\n"
            "water.json lists the features that intersect this region, with whole, unclipped\n"
            "river lines (`clipped` marks those that leave it), and the river bank outlines and\n"
            "sea and lake polygons that meet it, in world coordinates, within "
            f"{GEOMETRY_TOLERANCE_M} m of\n"
            "water.png: IDs, kind, parent cell, upstream and downstream IDs, width_m (modelled;\n"
            "the banks hold the width in the world), surfaces in metres and estimated drainage.\n"
            "Referenced features that are not listed are in `outside_region_ids`; finer\n"
            "tributaries outside the region, and a sea's inflows there, are not enumerated.\n"
            "A lake's `dry_connection` is\n"
            "an outlet too small to be a river: it is not water and not in water.png.\n"
            "Routing and water features are resolved down to "
            f"{water['resolution_m']} m cells;\n"
            "smaller water is unresolved."
        )
        preview = ""
    elif "borders" in meta and not regional:
        shading = (
            "## Countries\n\n"
            "borders.png = 0 on the sea, else the value of a country in borders.json. Lakes and\n"
            "rivers belong to a country. A border is where two neighbouring values above 0\n"
            "differ. Capitals are major towns of the world (their IDs are those of settlements);\n"
            "neighbours are the countries that share a border outside the sea; a very short\n"
            "contact can be missing. Countries belong to the world: a value means the same\n"
            "country in every export that has borders.\n"
            "borders-preview.png is for looking at: countries tinted, borders dark, capitals\n"
            "white with a dark centre, major water blue. Borders are as coarse as the water\n"
            "backbone."
        )
        preview = ""
    elif "roads" in meta and not regional:
        shading = (
            "## Major roads\n\n"
            "Major roads join neighbouring major towns of the world, or the crossroads of a major\n"
            "tile without a town. roads.png = 3 where such a road passes through a pixel, else 0;\n"
            "it is 0 on the sea and on lakes of major water. A pixel is far wider than a road.\n"
            "roads.json lists every road: a stable id, the two large tiles it joins\n"
            "(town:<tile> in settlements.json is the town there) and its lines as [x, y] pixel\n"
            "positions from the top left corner of the image. Roads that share ground each list\n"
            "it. A road that starts on a water pixel begins at the shore of this image. Lines on\n"
            "a map that wraps may run past its left or right edge: take x modulo the width.\n"
            "Other roads exist too: only region exports show them.\n\n"
            "roads-preview.png is for looking at: major roads dark red, major water blue, major\n"
            "towns and crossroads white with a dark centre."
        )
        preview = ""
    elif "biome" in meta:
        shading = (
            "## Reading this overview\n\n"
            "Each pixel is the sample at its centre, under the rules of --biomes regions, so it\n"
            "shows the same moisture and biome as a region that samples the same point. Only\n"
            "backbone water exists here. Most rivers are far narrower than a pixel: only\n"
            "biome-preview.png draws major water on top, and biome.png does not hold those\n"
            "symbols. Where samples are more than 128 m apart, the preview also smooths forest\n"
            "edges and lone samples; biome.png keeps every sample."
        )
        preview = ""
    elif "settlements" in meta and not regional:
        size = meta["settlements"]["majors"]["block_tiles"]
        shading = (
            "## Major towns\n\n"
            f"The world is divided into blocks of {size} x {size} town tiles. Each names at most\n"
            "one major tile, and settlements.json lists the town of each that has a fitting site:\n"
            "a stable id, world position, pixel x and y here, coast flag and fresh_water_m, the\n"
            "distance to lake or river water. A region export with --settlements around a listed\n"
            "position holds the same town at the same position. ground_m is null, because a\n"
            "sample of this overview is not the ground of a town. Other towns, villages and\n"
            "fortresses exist too: only region exports show them.\n\n"
            "settlements-preview.png marks every listed town on the spring biome map with major\n"
            "water: a white dot in red, with a white and a dark rim. The dot is the position; a\n"
            "marker is far larger than its town."
        )
        preview = ""
    else:
        shading = "Sea-datum height shading does not supply a water mask or river network."
        preview = "" if "borders" in meta else " No preview image is exported here."
    if "slope" in meta:
        shading += (
            "\n\n## Slope\n\n"
            "slope.png is the steepness of the exported heightmap, from central differences of\n"
            "samples one metre apart: degrees = value / 255 * 90, so black is level ground.\n"
            "It takes one sample beyond the region, so neighbouring regions agree along their\n"
            "shared edge; differences are one-sided only at real world edges. Carved river banks\n"
            "are included."
        )
        if world.geometry == "sphere":
            shading += (
                "\nOn a sphere it is measured along the projected grid, within the scale error."
            )
    if "moisture" in meta:
        shading += (
            "\n\n## Moisture\n\n"
            "moisture.png = value / 255 is an artistic moisture proxy, not a climate simulation:\n"
            "a climate field fixed to the world, wetter within "
            f"{meta['moisture']['water_reach_m']:.0f} m of lake and river water\n"
            "(not the sea), unevenly, and drier where the way from the sea is long or climbs high\n"
            "ground. Small worlds are hardly affected. On spheres it is also wetter near the\n"
            "equator and drier in the subtropics."
        )
    if "biome" in meta:
        legend = ", ".join(f"{code} = {name}" for code, name in BIOMES.items())
        limits = meta["biome"]["thresholds"]
        snow = meta["biome"]["snow"]
        north, south = snow["north_line_degrees"], snow["south_line_degrees"]
        shading += (
            "\n\n## Biomes\n\n"
            f"biome.png labels: {legend}.\n"
            "The first matching rule wins: water (any water of this world, exported or not);\n"
            f"rock, natural slope of {limits['rock_slope_degrees']:.0f} "
            f"degrees or more over {2 * limits['rock_slope_step_metres']} m; snow,\n"
            f"spheres only, poleward of irregular lines near {north} degrees north and {south} "
            "south;\n"
            "wetland, wet ground beside lake or river water, wider in damp zones, broken in dry "
            "ones\n"
            f"and never past {meta['moisture']['water_reach_m']:.0f} m, at most "
            f"{limits['wetland_max_slope_degrees']:.0f} degrees steep;\n"
            "tundra, spheres only, poleward of irregular lines near "
            f"{meta['biome']['tundra']['min_degrees']:.0f} degrees north and south;\n"
            f"forest, moisture {limits['wetland_and_forest_min_moisture']} or more; "
            "desert, spheres only, moisture below "
            f"{meta['biome']['desert']['max_moisture']} and nearer the equator than\n"
            f"irregular lines near {meta['biome']['desert']['max_degrees']:.0f} degrees;\n"
            "savanna, spheres only, nearer the equator than irregular lines near "
            f"{meta['biome']['savanna']['max_degrees']:.0f} degrees;\n"
            f"steppe, moisture below {meta['biome']['steppe']['max_moisture']}; "
            "grassland, the rest.\n"
            "Natural slope is that of the land before erosion and water carve it, so river banks\n"
            "are not rock. Rock compares its heights "
            f"{limits['rock_slope_step_metres']} m to each side, not as slope.png does.\n"
            "biome-preview.png is for looking at: water blue, grassland light olive,\n"
            "forest dark green, wetland grey-green, rock grey-brown, snow white, tundra pale "
            "grey-khaki, desert sand,\nsavanna dark yellow, steppe pale olive.\n\n"
            f"Season: {meta['season']}, a northern-hemisphere name. A season changes only snow."
        )
    if "settlements" in meta and regional:
        kinds = [meta["settlements"][name] for name in ("town", "village", "fortress")]
        radii, slopes = (
            "{:.0f}, {:.0f} and {:.0f}".format(*(kind[key] for kind in kinds))
            for key in ("radius_m", "max_slope_degrees")
        )
        legend = ", ".join(f"{code} = {name}" for name, code in LEGEND.items())
        shading += (
            "\n\n## Settlements\n\n"
            f"{MASK_LAYER} labels: {legend}.\n"
            f"A footprint is the disc of {radii} m around the centre of a town, village\n"
            "and fortress, without water and without ground whose natural slope over one metre\n"
            f"exceeds {slopes} degrees. Heights are not levelled.\n\n"
            f"{RECORDS_LAYER} lists every settlement whose footprint disc shows in this region:\n"
            "a stable id, major flag, world position, pixel x and y of the centre (outside the\n"
            "image when only an edge shows; ground_m is then null), coast flag and fresh_water_m,\n"
            f"the distance to lake or river water, at most {kinds[0]['river_join_m']:.0f}.\n"
            "Each is the same in every region that shows it and in every season. No town or\n"
            "village stands on desert or tundra; a fortress may. A tile of the world without a\n"
            "fitting site stays empty.\n"
            f"{SETTLEMENT_PREVIEW_LAYER}: towns red, villages yellow, fortresses violet, discs\n"
            "outlined, centres white."
        )
    if "roads" in meta and regional:
        legend = ", ".join(f"{code} = {name}" for name, code in ROAD_LEGEND.items())
        shading += (
            "\n\n## Roads\n\n"
            f"{ROADS_LAYER} labels: {legend}. A road is {meta['roads']['width_m']:.0f} m wide,\n"
            f"a lane {meta['roads']['lane_width_m']:.0f} m, "
            f"a major road {meta['roads']['major_width_m']:.0f} m.\n"
            "Roads join neighbouring large tiles of the world, from the edge of the footprint of\n"
            "the town or, in a tile without one, from a crossroads. They keep off steep ground,\n"
            "go round lakes and the sea, and cross rivers square to their course: brooks by\n"
            f"a ford, rivers over {meta['roads']['water']['widest_ford_m']:.0f} m wide by a "
            "bridge. Only bridges and fords\ncover water. Lanes lead from villages to the "
            "nearest road.\n"
            "Major roads (class major) follow the lines that world-overview --roads shows, from\n"
            "large tile to large tile. A town that lies away from such a line has a road to it.\n\n"
            f"{ROAD_RECORDS_LAYER} lists every road that shows in this region: a stable id, its\n"
            "class, the tiles it joins (town:<tile> in settlements.json is the town there; a lane\n"
            "leads from village:<tile> to the roads of a large tile) and\n"
            "its lines: [x, y] points about 8 m apart, in metres from the top left corner of the\n"
            "image, so a pixel is their whole part. The first and last may lie outside. Roads\n"
            "that share ground each list it. gaps are places in the world where a road has no\n"
            "dry way.\n"
            "bridges and fords have a stable id, the roads that use them, both ends on dry\n"
            "ground, their length and the river below; ground_m is null for an end outside the\n"
            "image. Every region shows the same roads."
        )
    if "borders" in meta and regional:
        shading += (
            "\n\n## Countries\n\n"
            f"{BORDER_LAYER} = 0 on the sea, else the value of a country in\n"
            f"{BORDER_RECORDS_LAYER}, which lists every country of the world. A border is where\n"
            "two neighbouring values above 0 differ.\n"
            "A position has the same country in every export of this world. Where a border runs\n"
            "along a river, the two banks belong to different countries.\n"
            f"{BORDER_PREVIEW_LAYER}: countries tinted over this region's relief, borders dark."
        )
        if "settlements" in meta:
            shading += (
                f"\n\n{BORDER_RECORDS_LAYER} also lists `settlements`: the id of every record of\n"
                f"{RECORDS_LAYER} and the country at its centre, also where the footprint reaches\n"
                "across the line. In the preview the dry land of a footprint takes the darkened\n"
                "colour of that country, with a ring in the colour of its kind and a white centre."
            )
            if "roads" in meta:
                shading += " Roads are drawn too."
    return f"""# {kind}

{_world_description(world)}{
        _hydrology_note(world, shown="major" if major else "detailed" if detailed else "none")
    }
{_file_table(files)}
## Scale and interpretation

{sampling}
Image origin is top-left, x right and y down. Height grayscale runs from dark (low)
to light (high), using the shared world encoding, without per-export normalization.
Decode `height_m = {meta["height_min_m"]} + value / 65535 * {meta["height_range_m"]}`.
The encoded minimum is {meta["height_min_m"]} m; the full range is {meta["height_range_m"]} m.
Sea datum is {meta["sea_level_m"]} m; subtract it from height_m for sea-relative elevation.
{shading}

Omitted layers: {omitted}. {unavailable}{preview}
See metadata.json for the recorded contract and coverage.json at the project root
for artifact hashes. The project definition is world.json; this guide stays unchanged
when neighbours or a later overview are generated.
"""


def write_world(
    out: Path, height: NDArray[np.uint16], water: NDArray[np.uint8], params: Params
) -> None:
    """Write aligned terrain and water layers with their generation parameters."""
    preview = ((height.astype(np.uint32) + 128) // 257).astype(np.uint8)
    fields = params.to_dict()
    meta = {
        "generator_version": __version__,
        "seed": fields.pop("seed"),
        "params": fields,
        "sea_level_m": params.sea_level * params.height_range_m,
        "layers": {"water.png": {"0": "dry", "1": "sea", "2": "lake", "3": "river"}},
    }
    out.mkdir(parents=True, exist_ok=True)
    write_png16(out / "heightmap.png", height)
    (out / "heightmap.r16").write_bytes(height.astype("<u2").tobytes())
    write_png8(out / "preview.png", preview)
    write_png8(out / "water.png", water)
    (out / "metadata.json").write_text(
        json.dumps(meta, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )

    (out / "README.md").write_text(_standalone_readme(params), encoding="utf-8")


def create_project(out: Path, definition: WorldDefinition) -> WorldProject:
    """Create project files without replacing an existing directory or its contents."""
    if not isinstance(definition, WorldDefinition):
        raise ValueError("definition must be a WorldDefinition")
    if definition.hydrology.model != "none":
        base, cells = water_model(definition)  # the actual model must build before any write
        WaterConditioner(base, cells=cells)
    manifest = canonical_json({"world_id": definition.world_id, "definition": definition.to_dict()})
    coverage = canonical_json({"schema_version": 1, "world_id": definition.world_id, "areas": []})
    out.parent.mkdir(parents=True, exist_ok=True)
    out.mkdir()
    try:
        (out / "world.json").write_bytes(manifest)
        (out / "coverage.json").write_bytes(coverage)
        (out / "README.md").write_text(_project_readme(definition), encoding="utf-8")
    except OSError:
        for name in ("world.json", "coverage.json", "README.md"):
            (out / name).unlink(missing_ok=True)
        out.rmdir()
        raise
    return WorldProject(definition)


def load_project(out: Path, expected: WorldDefinition | None = None) -> WorldProject:
    """Read validated state; mismatched settings and unsupported versions never mutate files."""
    try:
        manifest = json.loads((out / "world.json").read_text(encoding="utf-8"))
        if set(manifest) != {"world_id", "definition"}:
            raise ValueError("invalid world manifest")
        saved = manifest["definition"]
        recorded = saved.get("generator_version") if isinstance(saved, dict) else None
        if isinstance(recorded, str) and recorded != __version__:
            raise ValueError(
                f"project records generator_version {recorded!r} but this is {__version__}; "
                "continue it with the recorded generator (projects are not migrated)"
            )
        if not isinstance(saved, dict) or set(saved) != {
            field.name for field in fields(WorldDefinition)
        }:
            raise ValueError(
                "incomplete or unknown world definition fields; use the recorded generator"
            )
        hydrology = HydrologyDefinition.from_dict(saved["hydrology"])
        definition = WorldDefinition(**(saved | {"hydrology": hydrology}))
        if manifest["world_id"] != definition.world_id:
            raise ValueError("world identity does not match definition")
        if expected is not None and expected != definition:
            raise ValueError("incompatible project settings; create a new project instead")
        index = json.loads((out / "coverage.json").read_text(encoding="utf-8"))
        if (
            set(index) != {"schema_version", "world_id", "areas"}
            or type(index["schema_version"]) is not int
            or index["schema_version"] != 1
            or index["world_id"] != definition.world_id
            or not isinstance(index["areas"], list)
        ):
            raise ValueError("invalid or incompatible coverage index")
        records = tuple(CoverageRecord(**area) for area in index["areas"])
        return WorldProject(definition, records)
    except (TypeError, KeyError, AttributeError) as error:
        raise ValueError("invalid project data") from error


def write_coverage(out: Path, project: WorldProject) -> None:
    """Atomically index complete artifacts without touching the immutable world manifest."""
    # shortcut: writes require one process per project; add locking before parallel generation.
    existing = load_project(out, expected=project.definition)
    records = {record.area_id: record for record in project.coverage}
    if any(records.get(record.area_id) != record for record in existing.coverage):
        raise ValueError("existing coverage cannot be removed or replaced")
    for record in project.coverage:
        if record.area_id in (COUNTRIES_AREA, MAJOR_ROADS_AREA):  # says how to repair them
            _check_stored(out, record, record.area_id.replace("-", " "))
        for name, digest in record.artifacts:
            path = out / name
            if not path.resolve().is_relative_to(out.resolve()):
                raise ValueError("artifact escapes the project directory")
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != digest:
                raise ValueError(f"artifact hash mismatch: {name}")
    payload = canonical_json(
        {
            "schema_version": 1,
            "world_id": project.definition.world_id,
            "areas": [asdict(record) for record in project.coverage],
        }
    )
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=out, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, out / "coverage.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _refuse_existing(project: WorldProject, area_id: str, directory: Path, taken: str) -> None:
    """Never replace an export, nor delete a directory this process did not create."""
    if any(record.area_id == area_id for record in project.coverage):
        raise FileExistsError(taken)
    if directory.exists():
        raise FileExistsError(
            f"{directory} already exists but is not indexed in coverage.json (an interrupted "
            "export can leave this); delete it by hand and retry"
        )


def _publish(
    out: Path, project: WorldProject, area_id: str, directory: Path, files: dict[str, bytes]
) -> None:
    """Stage every file, rename the directory into place, then index the hashes atomically."""
    parent_existed = directory.parent.exists()
    directory.parent.mkdir(exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=f".{area_id.split('-')[0]}-", dir=directory.parent))
    try:
        staged.chmod(out.stat().st_mode & 0o7777)  # mkdtemp is owner-only; keep setgid
        for name, data in files.items():
            with (staged / name).open("wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(staged, directory)
        record = CoverageRecord(
            area_id,
            tuple(
                (
                    (directory / name).relative_to(out).as_posix(),
                    hashlib.sha256(data).hexdigest(),
                )
                for name, data in files.items()
            ),
        )
        write_coverage(out, WorldProject(project.definition, (*project.coverage, record)))
    except BaseException:
        # Decided from disk: a signal can arrive between any rename and the next statement.
        renamed = not staged.exists()
        # A signal can arrive after the atomic index commit; indexed files must survive.
        if renamed and any(r.area_id == area_id for r in load_project(out).coverage):
            raise
        shutil.rmtree(directory if renamed else staged)
        if not parent_existed:
            directory.parent.rmdir()
        raise


def _compact_json(document: dict) -> bytes:
    """Unlike other project JSON: planetary polygon lists are large."""
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return (text + "\n").encode("utf-8")


def write_overview(
    out: Path,
    definition: WorldDefinition,
    pixels: NDArray[np.uint16],
    *,
    water: str = "none",
) -> None:
    """Publish one overview variant once and index it, preserving old project data."""
    from pixel_world.overview import overview_metadata
    from pixel_world.png import encode_png

    check_overview_water(definition, water)
    project = load_project(out, expected=definition)
    meta = overview_metadata(definition, pixels)
    area_id = "overview" if water == "none" else "overview-major"
    directory = out / area_id
    _refuse_existing(
        project,
        area_id,
        directory,
        f"{area_id} already exists; overview exports are never replaced",
    )
    files = {"heightmap.png": encode_png(pixels)}
    if water == "major":
        major = major_water(definition)
        raster = overview_water_raster(definition, major)
        files["water.png"] = encode_png(raster)
        files["water.json"] = _compact_json(overview_water_document(definition, major))
        files["water-preview.png"] = encode_png(overview_water_preview(pixels, raster))
        meta = overview_water_metadata(definition, major, meta)
    files["metadata.json"] = canonical_json(meta)
    files["README.md"] = _area_readme(definition, meta).encode("utf-8")
    _publish(out, project, area_id, directory, files)


def _biome_overview(
    world: WorldDefinition, season: str = "spring"
) -> tuple[NDArray[np.uint16], dict[str, NDArray[np.uint8]]]:
    from pixel_world.overview import generate_overview

    kept = {}
    pixels = generate_overview(world, kept=kept)
    drawn = np.zeros_like(kept["category"])
    draw_major_water(world, major_water(world), drawn)
    return pixels, overview_layers(world, pixels, kept, drawn != 0, season)


def write_biome_overview(out: Path, definition: WorldDefinition, season: str = "spring") -> Path:
    """Publish `overview-biomes-<season>/` once and index it; other overviews keep their bytes."""
    from pixel_world.overview import overview_metadata
    from pixel_world.png import encode_png

    check_region_biomes(definition, True, season)
    project = load_project(out, expected=definition)
    area_id = f"overview-biomes-{season}"
    directory = out / area_id
    _refuse_existing(
        project,
        area_id,
        directory,
        f"{area_id} already exists; overview exports are never replaced",
    )
    pixels, arrays = _biome_overview(definition, season)
    meta = overview_biome_metadata(overview_metadata(definition, pixels), season)
    files = {
        "heightmap.png": encode_png(pixels),
        **{name: encode_png(array) for name, array in arrays.items()},
        "metadata.json": canonical_json(meta),
        "README.md": _area_readme(definition, meta).encode("utf-8"),
    }
    _publish(out, project, area_id, directory, files)
    return directory


def write_settlement_overview(
    out: Path, definition: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> Path:
    """Publish `overview-settlements/` once and index it: the major towns of the whole world."""
    from pixel_world.overview import overview_metadata
    from pixel_world.png import encode_png

    check_region_settlements(definition, True)
    project = load_project(out, expected=definition)
    area_id = "overview-settlements"
    directory = out / area_id
    _refuse_existing(
        project,
        area_id,
        directory,
        f"{area_id} already exists; overview exports are never replaced",
    )
    pixels, arrays = _biome_overview(definition)
    towns = major_towns(definition, progress)
    preview = overview_settlement_preview(definition, arrays[PREVIEW_LAYER], towns)
    document = overview_settlement_document(definition, pixels.shape, towns)
    meta = overview_settlement_metadata(definition, overview_metadata(definition, pixels))
    files = {
        "heightmap.png": encode_png(pixels),
        RECORDS_LAYER: canonical_json(document),
        SETTLEMENT_PREVIEW_LAYER: encode_png(preview),
        "metadata.json": canonical_json(meta),
        "README.md": _area_readme(definition, meta).encode("utf-8"),
    }
    _publish(out, project, area_id, directory, files)
    return directory


COUNTRIES_AREA = "countries"
MAJOR_ROADS_AREA = "major-roads"


def _check_stored(out: Path, record: CoverageRecord, what: str) -> None:
    for name, digest in record.artifacts:
        path = out / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(
                f"stored {what} are missing or changed: {name} does not match coverage.json; "
                f"restore the file, or delete {record.area_id}/ and its entry in coverage.json, "
                "and the next export that needs it stores the same again"
            )


def _water_overview(definition: WorldDefinition) -> tuple[NDArray, NDArray, dict]:
    """The overview heights, its water with the symbols of major water, and what was kept."""
    from pixel_world.overview import generate_overview

    kept = {}
    pixels = generate_overview(definition, kept=kept)
    water = kept["category"].copy()
    draw_major_water(definition, major_water(definition), water)
    return pixels, water, kept


def project_countries(
    out: Path, definition: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> Countries:
    """The countries of a project: the first export that needs them stores them in `countries/`.

    A stored file that changed, or belongs to another world, is refused rather than replaced.
    """
    from pixel_world.png import encode_png, read_png

    project = load_project(out, expected=definition)
    record = next((r for r in project.coverage if r.area_id == COUNTRIES_AREA), None)
    directory = out / COUNTRIES_AREA
    if record is None:
        _refuse_existing(project, COUNTRIES_AREA, directory, "countries are already stored")
        countries = world_countries(definition, progress)
        document, labels = countries_record(definition, countries)
        files = {"countries.json": canonical_json(document), "labels.png": encode_png(labels)}
        _publish(out, project, COUNTRIES_AREA, directory, files)
        return countries
    _check_stored(out, record, "countries")
    document = json.loads((directory / "countries.json").read_text(encoding="utf-8"))
    return stored_countries(definition, document, read_png(directory / "labels.png")[0])


def write_border_overview(
    out: Path, definition: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> Path:
    """Publish `overview-borders/` once and index it; other overviews keep their bytes."""
    from pixel_world.overview import overview_metadata
    from pixel_world.png import encode_png

    check_borders(definition, True)
    project = load_project(out, expected=definition)
    area_id = "overview-borders"
    directory = out / area_id
    _refuse_existing(
        project,
        area_id,
        directory,
        f"{area_id} already exists; overview exports are never replaced",
    )
    countries = project_countries(out, definition, progress)
    project = load_project(out, expected=definition)  # the countries may be new to the index
    pixels, water, kept = _water_overview(definition)
    values = border_raster(water_model(definition)[0], countries, kept["carrier"], kept["category"])
    meta = border_metadata(overview_metadata(definition, pixels))
    preview = border_preview(definition, countries, pixels, values, water)
    files = {
        "heightmap.png": encode_png(pixels),
        BORDER_LAYER: encode_png(values),
        BORDER_RECORDS_LAYER: canonical_json(border_document(definition, countries)),
        BORDER_PREVIEW_LAYER: encode_png(preview),
        "metadata.json": canonical_json(meta),
        "README.md": _area_readme(definition, meta).encode("utf-8"),
    }
    _publish(out, project, area_id, directory, files)
    return directory


def project_major_roads(
    out: Path,
    definition: WorldDefinition,
    progress: Callable[[int, int], None] | None = None,
    overview: tuple[NDArray, NDArray] | None = None,
) -> list[MajorLine]:
    """The major roads of a project, stored in `major-roads/` like the countries.

    `overview` spares drawing its heights and water again.
    """
    project = load_project(out, expected=definition)
    record = next((r for r in project.coverage if r.area_id == MAJOR_ROADS_AREA), None)
    directory = out / MAJOR_ROADS_AREA
    if record is None:
        _refuse_existing(project, MAJOR_ROADS_AREA, directory, "major roads are already stored")
        pixels, water = overview or _water_overview(definition)[:2]
        lines = major_lines(definition, pixels, water, progress)
        files = {"major-roads.json": _compact_json(major_roads_record(definition, lines))}
        _publish(out, project, MAJOR_ROADS_AREA, directory, files)
        return lines
    _check_stored(out, record, "major roads")
    document = json.loads((directory / "major-roads.json").read_text(encoding="utf-8"))
    return stored_major_roads(definition, document)


def write_road_overview(
    out: Path, definition: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> Path:
    """Publish `overview-roads/` once and index it; other overviews keep their bytes."""
    from pixel_world.overview import overview_metadata

    check_road_overview(definition, True)
    project = load_project(out, expected=definition)
    area_id = "overview-roads"
    directory = out / area_id
    _refuse_existing(
        project,
        area_id,
        directory,
        f"{area_id} already exists; overview exports are never replaced",
    )
    pixels, water, _ = _water_overview(definition)
    lines = project_major_roads(out, definition, progress, (pixels, water))
    project = load_project(out, expected=definition)  # the lines may be new to the index
    records, mask, preview = overview_roads(definition, lines, pixels, water)
    meta = major_road_metadata(overview_metadata(definition, pixels))
    meta["roads"]["major_tiles_without_a_line"] = tiles_without_a_line(definition, lines)
    document = overview_road_document(definition, pixels.shape, records)
    files = {
        "heightmap.png": encode_png(pixels),
        ROADS_LAYER: encode_png(mask),
        ROAD_RECORDS_LAYER: _compact_json(document),
        ROADS_PREVIEW_LAYER: encode_png(preview),
        "metadata.json": canonical_json(meta),
        "README.md": _area_readme(definition, meta).encode("utf-8"),
    }
    _publish(out, project, area_id, directory, files)
    return directory


def _globe_viewer(image: NDArray[np.uint8], view: dict) -> bytes:
    """`globe.html`: the packaged template with the picture and starting point filled in."""
    page = Path(__file__).with_name("globe.html").read_text(encoding="utf-8")
    values = {
        "LON": str(view["lon"]),
        "LAT": str(view["lat"]),
        "RIM": str(RIM_DARKENING),
        "BACKGROUND": ", ".join(map(str, BACKGROUND)),
        "IMAGE": "data:image/png;base64," + base64.b64encode(encode_png(image)).decode("ascii"),
    }
    for name, value in values.items():
        page = page.replace(f"__{name}__", value)
    return page.encode("utf-8")


def _globe_readme(world: WorldDefinition, meta: dict) -> str:
    files = {
        "README.md": "This generated, hash-indexed guide; edits invalidate the coverage hash.",
        "globe.png": "Four views of the sphere; a picture to look at, not data.",
        "metadata.json": "World identity, source file and its hash, and every drawing parameter.",
    }
    viewer = ""
    if "viewer" in meta:
        files["globe.html"] = "Self-contained viewer: open it in a browser to turn the globe."
        viewer = """
## Turning the globe

Open globe.html in a browser with WebGL 2. Drag or press the arrow keys to turn it; the mouse
wheel, plus and minus zoom. It starts on the centre of the top left view and needs no network or
other file. It shows the same source pixels, so zooming adds no detail. It is presentation only.
"""
    source = meta["source"]
    lon, lat = (meta["views"][0][key] for key in ("lon", "lat"))
    look = (
        "Grey is terrain height, darker is lower."
        if source["file"] == "heightmap.png"
        else "Colours and relief shading are those of the source. The shading is lit from the\n"
        "north-west of the map, so its direction turns around the poles."
    )
    return f"""# Globe

{_world_description(world)}
{_file_table(files)}
## Reading the picture

Drawn from {source["area"]}/{source["file"]} of this project; nothing was generated.
Views are orthographic, as seen from very far away, two rows of two:

- top left: centred on longitude {lon}°, latitude {lat}°, north up;
- top right: the opposite point;
- bottom left: the north pole, longitude {lon}° pointing down;
- bottom right: the south pole, longitude {lon}° pointing up.

{look}
The rim is darkened to show the curve; there is no sun. Scale is true only at the centre of a
view, and the picture holds no more detail than its source.
{viewer}"""


def write_globe(
    out: Path,
    definition: WorldDefinition,
    *,
    water: str = "none",
    biomes: bool = False,
    season: str = "spring",
    lon: float = 0.0,
    lat: float = 0.0,
    html: bool = False,
) -> Path:
    """Draw a saved overview as `globes/globe-<hash>/`; generates nothing, replaces nothing."""
    if definition.geometry != "sphere":
        raise ValueError("world-globe needs a spherical world; flat and wrapped worlds have none")
    check_overview_water(definition, water)
    check_region_biomes(definition, biomes, season)
    if biomes and water != "none":
        raise ValueError("choose --biomes or --water major, not both")
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError("--lon must be within -180..180 and --lat within -90..90")
    if biomes:
        area, name, options = f"overview-biomes-{season}", "biome-preview.png", "--biomes"
        options += f" --season {season}"
    elif water == "major":
        area, name, options = "overview-major", "water-preview.png", "--water major"
    else:
        area, name, options = "overview", "heightmap.png", ""

    project = load_project(out, expected=definition)
    recorded = {path: digest for record in project.coverage for path, digest in record.artifacts}
    digest = recorded.get(f"{area}/{name}")
    if digest is None:
        arguments = f' ARGS="{options}"' if options else ""
        raise ValueError(
            f"no {area}/ in this project; export it first: "
            f'make world-overview PROJECT="{out}"{arguments}'
        )
    source = out / area / name
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
        raise ValueError(
            f"{source} is missing or differs from its hash in coverage.json; restore the file "
            "or use a fresh project"
        )
    image = read_png(source)[0]
    if image.ndim == 2:  # heights: the grey of the major-water preview, without the water
        image = overview_water_preview(image, np.zeros(image.shape, np.uint8))

    meta = {
        "kind": "globe",
        "world_id": definition.world_id,
        "seed": definition.seed,
        "generator_version": __version__,
        "source": {"area": area, "file": name, "sha256": digest},
        "projection": "orthographic",
        "views": [{"lon": x, "lat": y} for x, y in view_centres(lon, lat)],
        "layout": "two rows of two, in the order of views",
        "diameter_px": globe_diameter(image.shape[1]),
        "rim_darkening": RIM_DARKENING,
        "background_rgb": list(BACKGROUND),
        "sampling": (
            "bilinear, wrapped in longitude and continued across the poles; "
            f"{SUBSAMPLES} x {SUBSAMPLES} samples per pixel"
        ),
    }
    if html:  # absent otherwise, so a globe without a viewer keeps its identity
        meta["viewer"] = "globe.html"
    metadata = canonical_json(meta)
    area_id = "globe-" + hashlib.sha256(metadata).hexdigest()
    directory = out / "globes" / area_id
    _refuse_existing(
        project, area_id, directory, "this globe already exists; exports are never replaced"
    )
    files = {
        "globe.png": encode_png(draw_globe(image, lon, lat)),
        "metadata.json": metadata,
        "README.md": _globe_readme(definition, meta).encode("utf-8"),
    }
    if html:
        files["globe.html"] = _globe_viewer(image, meta["views"][0])
    _publish(out, project, area_id, directory, files)
    return directory


def write_region(
    out: Path,
    definition: WorldDefinition,
    region: Region,
    *,
    water: str = "auto",
    biomes: bool = False,
    season: str = "spring",
    settlements: bool = False,
    roads: bool = False,
    borders: bool = False,
    progress: Callable[[int, int], None] | None = None,
) -> Path:
    """Publish complete region artifacts once, then register their hashes atomically."""
    from pixel_world.png import encode_png

    water = check_region_water(definition, water)
    check_region_biomes(definition, biomes, season)
    check_region_settlements(definition, settlements)
    check_region_roads(settlements, roads)
    check_borders(definition, borders)
    project = load_project(out, expected=definition)
    meta = region_metadata(definition, region)
    if water == "detailed":
        meta = region_water_metadata(definition, meta)
    if biomes:
        meta = region_biome_metadata(meta, season)
    if settlements:
        meta = region_settlement_metadata(definition, meta)
    if roads:
        meta = region_road_metadata(meta)
    if borders:
        meta = border_metadata(meta)
    metadata = canonical_json(meta)
    area_id = "region-" + hashlib.sha256(metadata).hexdigest()
    directory = out / "regions" / area_id
    if not directory.resolve().is_relative_to(out.resolve()):
        raise ValueError("artifact escapes the project directory")
    _refuse_existing(
        project,
        area_id,
        directory,
        "region already exists; select another area or use a fresh project",
    )
    # Slopes read samples beyond the region.
    margin = ROCK_STEP_M if biomes else 1 if settlements else 0
    kept = {} if biomes or settlements or borders else None
    if water == "detailed" or kept is not None:  # both read the region's water and categories
        ringed, category, found = generate_region_water(
            definition, region, margin=margin, kept=kept
        )
    else:
        ringed = generate_region(definition, region, margin=margin)
    pixels = ringed[margin : margin + region.height, margin : margin + region.width]
    if water == "detailed":
        layers = {
            "water.png": encode_png(category),
            "water.json": _compact_json(region_water_document(definition, region, found)),
            "water-preview.png": encode_png(region_water_preview(pixels, category)),
        }
    else:
        layers = {}
    if biomes:
        arrays = region_layers(definition, region, ringed, category, found, kept, season)
        layers |= {name: encode_png(array) for name, array in arrays.items()}
    settled, road_mask = [], None
    if settlements:
        sites = world_sites(definition, found)
        records, mask, preview = region_settlements(
            definition, region, pixels, category, kept["natural"], sites
        )
        settled = records
        document = region_settlement_document(definition, region, records)
        layers |= {
            RECORDS_LAYER: canonical_json(document),
            MASK_LAYER: encode_png(mask),
            SETTLEMENT_PREVIEW_LAYER: encode_png(preview),
        }
    if roads:
        major = followed(definition, project_major_roads(out, definition))
        project = load_project(out, expected=definition)  # the lines may be new to the index
        records, mask, preview = region_roads(
            definition, region, sites, pixels, category, preview, major
        )
        road_mask = mask
        layers |= {
            ROAD_RECORDS_LAYER: _compact_json(region_road_document(definition, region, records)),
            ROADS_LAYER: encode_png(mask),
            ROADS_PREVIEW_LAYER: encode_png(preview),
        }
    if borders:
        countries = project_countries(out, definition, progress)
        project = load_project(out, expected=definition)  # the countries may be new to the index
        base = water_model(definition)[0]
        values = border_raster(base, countries, kept["carrier"], category)
        document = border_document(definition, countries)
        if settlements:
            document["settlements"] = settlement_countries(base, countries, settled)
        preview = region_border_preview(
            countries,
            pixels,
            values,
            category,
            road_mask,
            (settled, document.get("settlements", [])),
        )
        layers |= {
            BORDER_LAYER: encode_png(values),
            BORDER_RECORDS_LAYER: canonical_json(document),
            BORDER_PREVIEW_LAYER: encode_png(preview),
        }
    files = {
        "heightmap.png": encode_png(pixels),
        "heightmap.r16": pixels.astype("<u2").tobytes(),
        **layers,
        "metadata.json": metadata,
        "README.md": _area_readme(definition, meta).encode("utf-8"),
    }
    _publish(out, project, area_id, directory, files)
    return directory

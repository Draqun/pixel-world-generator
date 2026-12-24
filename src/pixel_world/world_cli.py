"""Project lifecycle, overview selection and regional export commands."""

import json
import math
from dataclasses import asdict
from pathlib import Path

import click
import typer

from pixel_world.biomes import check_region_biomes
from pixel_world.borders import check_borders
from pixel_world.coordinates import lonlat_to_local
from pixel_world.major_roads import check_road_overview
from pixel_world.overview import (
    generate_overview,
    overview_scale,
    overview_shape,
    overview_to_world,
)
from pixel_world.regional import Region, region_context, regional_controls
from pixel_world.settlements import check_region_settlements
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_overview_water import check_overview_water
from pixel_world.writer import (
    create_project,
    load_project,
    write_biome_overview,
    write_border_overview,
    write_globe,
    write_overview,
    write_region,
    write_road_overview,
    write_settlement_overview,
)

PROJECT_OPTION = typer.Option(..., "--project")
HYDROLOGY_MODELS = {"none": "none", "hierarchical": "hierarchical-v1"}
SEASON_HELP = "spring, summer, autumn or winter, by northern names; spheres with --biomes only"


def world_create(
    project: Path = PROJECT_OPTION,
    seed: int = typer.Option(..., "--seed"),
    geometry: str = typer.Option(..., "--geometry", help="flat or sphere"),
    geography: str = typer.Option(
        ..., "--geography", help="region, world, island, peninsula or continent"
    ),
    extent: str = "world",
    width_m: float | None = None,
    height_m: float | None = None,
    radius_m: float | None = None,
    boundary: str = "bounded",
    height_min_m: float = 0.0,
    height_range_m: float = 400.0,
    sea_level_m: float = 80.0,
    overview_resolution: int = 512,
    detail_amplitude_m: float = 8.0,
    erosion_iterations: int = 0,
    erosion_strength: float = 0.02,
    erosion_talus: float = 0.01,
    hydrology: str = typer.Option("none", "--hydrology", help="none or hierarchical"),
) -> None:
    """Create a new saved world definition without generating any rasters."""
    try:
        if hydrology not in HYDROLOGY_MODELS:
            raise ValueError("unsupported hydrology; use none or hierarchical")
        definition = WorldDefinition(
            seed=seed,
            hydrology=HydrologyDefinition(model=HYDROLOGY_MODELS[hydrology]),
            geometry=geometry,
            geography=geography,
            extent=extent,
            width_m=width_m,
            height_m=height_m,
            radius_m=radius_m,
            boundary=boundary,
            height_min_m=height_min_m,
            height_range_m=height_range_m,
            sea_level_m=sea_level_m,
            overview_resolution=overview_resolution,
            parameters=(
                ("detail_amplitude_m", detail_amplitude_m),
                ("erosion_iterations", erosion_iterations),
                ("erosion_strength", erosion_strength),
                ("erosion_talus", erosion_talus),
            ),
        )
        regional_controls(definition)
        overview_shape(definition)
        create_project(project, definition)
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    typer.echo(
        json.dumps({"project": str(project), "world_id": definition.world_id}, sort_keys=True)
    )


def world_info(project: Path = PROJECT_OPTION) -> None:
    """Resume a saved project and print its definition and completed coverage as JSON."""
    try:
        state = load_project(project)
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    world = state.definition
    enabled = world.hydrology.model != "none"
    typer.echo(
        json.dumps(
            {
                "hydrology": {
                    "model": world.hydrology.model,
                    "model_id": world.hydrology.model_id(world) if enabled else None,
                    "terrain_conditioning": enabled,
                    "drainage_area": "model-estimated" if enabled else None,
                    "exact_global_drainage": False,
                    "water_layers": (
                        "major overview water (world-overview --water major); "
                        "detailed regional water (region-export, default --water auto)"
                        if enabled
                        else "none; this world was created without hydrology"
                    ),
                },
                "world_id": state.definition.world_id,
                "definition": state.definition.to_dict(),
                "coverage": [asdict(record) for record in state.coverage],
            },
            sort_keys=True,
        )
    )


def world_overview(
    project: Path = PROJECT_OPTION,
    water: str = typer.Option(
        "none", help="none (terrain only) or major (adds generalised major water)"
    ),
    biomes: bool = typer.Option(
        False, "--biomes", help="Publish the biome map of the whole world (hydrology worlds only)"
    ),
    season: str = typer.Option("spring", "--season", help=SEASON_HELP),
    settlements: bool = typer.Option(
        False,
        "--settlements",
        help="Publish the major towns of the whole world (hydrology worlds only; takes minutes)",
    ),
    borders: bool = typer.Option(
        False, "--borders", help="Publish the countries of the whole world (hydrology worlds only)"
    ),
    roads: bool = typer.Option(
        False, "--roads", help="Publish the major roads of the whole world (hydrology worlds only)"
    ),
) -> None:
    """Add a coarse overview to a saved project, preserving existing regional exports."""
    try:
        world = load_project(project).definition
        check_overview_water(world, water)
        check_region_biomes(world, biomes, season)
        check_region_settlements(world, settlements)
        if settlements and (biomes or water != "none"):
            raise ValueError(
                "--settlements cannot be combined with --biomes or --water major: its preview "
                "already draws both"
            )
        check_borders(world, borders)
        if borders and (biomes or settlements or water != "none"):
            raise ValueError(
                "--borders cannot be combined with --biomes, --settlements or --water major"
            )
        check_road_overview(world, roads)
        if roads and (biomes or settlements or borders or water != "none"):
            raise ValueError(
                "--roads cannot be combined with --biomes, --settlements, --borders or "
                "--water major"
            )
        if biomes and water != "none":
            raise ValueError(
                "--biomes cannot be combined with --water major: the biome preview already draws "
                "major water"
            )
        if borders:
            typer.echo("placing the capitals, then drawing the map", err=True)
            directory = write_border_overview(project, world, _report_capitals)
        elif roads:
            typer.echo("drawing the map, then searching the major towns", err=True)
            directory = write_road_overview(project, world, _report_towns)
        elif biomes:
            directory = write_biome_overview(project, world, season)
        elif settlements:
            typer.echo("drawing the map, then placing the major towns", err=True)
            directory = write_settlement_overview(project, world, _report_towns)
        else:
            write_overview(project, world, generate_overview(world), water=water)
            directory = project / ("overview" if water == "none" else "overview-major")
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    typer.echo(
        json.dumps({"directory": str(directory), "world_id": world.world_id}, sort_keys=True)
    )


def _report_towns(done: int, total: int) -> None:
    """One line before the first town and about ten in all; standard output stays JSON."""
    if done == total or done % math.ceil(total / 10) == 0:
        typer.echo(f"major towns: {done} of {total} tiles searched", err=True)


def _report_capitals(done: int, total: int) -> None:
    """Like `_report_towns`; fewer than `total` capitals are found where sites run out."""
    if total and (done == total or done % math.ceil(total / 10) == 0):
        typer.echo(f"capitals: {done} of {total} placed", err=True)


def world_globe(
    project: Path = PROJECT_OPTION,
    water: str = typer.Option(
        "none", help="none (the terrain overview) or major (the major-water overview)"
    ),
    biomes: bool = typer.Option(False, "--biomes", help="Draw the biome overview of --season"),
    season: str = typer.Option(
        "spring", "--season", help="spring, summer, autumn or winter; with --biomes only"
    ),
    lon: float = typer.Option(0.0, "--lon", help="Longitude at the centre of the first view"),
    lat: float = typer.Option(0.0, "--lat", help="Latitude at the centre of the first view"),
    html: bool = typer.Option(
        False, "--html", help="Also write globe.html, which turns the globe in a browser"
    ),
) -> None:
    """Draw a saved overview of a spherical world as a globe: four views in one picture."""
    try:
        world = load_project(project).definition
        directory = write_globe(
            project,
            world,
            water=water,
            biomes=biomes,
            season=season,
            lon=lon,
            lat=lat,
            html=html,
        )
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    typer.echo(
        json.dumps({"directory": str(directory), "world_id": world.world_id}, sort_keys=True)
    )


def world_select(
    project: Path = PROJECT_OPTION,
    overview_x: float = typer.Option(
        ..., "--overview-x", help="Continuous image-edge pixel coordinate"
    ),
    overview_y: float = typer.Option(
        ..., "--overview-y", help="Continuous image-edge pixel coordinate"
    ),
    width: int = 512,
    height: int = 512,
    anchor_lon: float | None = None,
    anchor_lat: float | None = None,
) -> None:
    """Return a validated metre grid centred near an overview selection; no image is required."""
    try:
        world = load_project(project).definition
        first, second = overview_to_world(world, overview_x, overview_y)
        # Validate dimensions and paired anchor before arithmetic or coordinate conversion.
        grid = Region(0, 0, width, height, anchor_lon=anchor_lon, anchor_lat=anchor_lat)
        if world.geometry == "sphere":
            if anchor_lon is None:
                grid = Region(0, 0, width, height, anchor_lon=first, anchor_lat=second)
            x, y = lonlat_to_local(grid.anchor_lon, grid.anchor_lat, first, second, world.radius_m)
        else:
            x, y = first, second
        grid = Region(
            math.floor(x - width / 2),
            math.floor(y - height / 2),
            width,
            height,
            anchor_lon=grid.anchor_lon,
            anchor_lat=grid.anchor_lat,
        )
        _, scale_error = region_context(world, grid)
        span = overview_scale(world, first, second)
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    typer.echo(
        json.dumps(
            {
                "world_id": world.world_id,
                "position": [first, second],
                "position_units": "metres" if world.geometry == "flat" else "degrees",
                "pixel_span_m": span,
                "grid": asdict(grid),
                "max_scale_error": scale_error,
            },
            sort_keys=True,
        )
    )


def region_export(
    project: Path = PROJECT_OPTION,
    x: int = typer.Option(..., "--x", help="Left grid edge in metres"),
    y: int = typer.Option(..., "--y", help="Top grid edge in metres"),
    width: int = 512,
    height: int = 512,
    anchor_lon: float | None = None,
    anchor_lat: float | None = None,
    water: str = typer.Option(
        "auto", help="auto (detailed for hydrology worlds, none otherwise), none or detailed"
    ),
    biomes: bool = typer.Option(
        False,
        "--biomes",
        help="Add slope, moisture and biome layers (hydrology worlds only)",
    ),
    season: str = typer.Option("spring", "--season", help=SEASON_HELP),
    settlements: bool = typer.Option(
        False,
        "--settlements",
        help="Add towns, villages and fortresses (hydrology worlds only)",
    ),
    roads: bool = typer.Option(
        False, "--roads", help="Add the roads between towns (needs --settlements)"
    ),
    borders: bool = typer.Option(
        False, "--borders", help="Add the countries (hydrology worlds only; first takes minutes)"
    ),
) -> None:
    """Export terrain and optional water, biome, settlement, road and border layers."""
    try:
        world = load_project(project).definition
        grid = Region(x, y, width, height, anchor_lon=anchor_lon, anchor_lat=anchor_lat)
        directory = write_region(
            project,
            world,
            grid,
            water=water,
            biomes=biomes,
            season=season,
            settlements=settlements,
            roads=roads,
            borders=borders,
            progress=_report_capitals,
        )
    except (ValueError, OSError) as error:
        raise click.BadParameter(str(error)) from error
    typer.echo(
        json.dumps({"directory": str(directory), "world_id": world.world_id}, sort_keys=True)
    )

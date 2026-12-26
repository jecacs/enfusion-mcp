"""Bounded terrain reads from the stock Workbench NET API."""

from __future__ import annotations

import math
from typing import Annotated, Final, Literal

from pydantic import Field

from .models import StrictModel
from .net_api import JsonValue, NetApiClient
from .path_types import ResourceName

MAX_TILE_INDEX: Final = 65_535
MAX_TILE_SAMPLES: Final = 65_536
MIN_TERRAIN_RESOLUTION: Final = 2
MAX_TERRAIN_RESOLUTION: Final = 2_147_483_647
MAX_MATERIALS: Final = 1_024
MAX_MATERIAL_NAME_LENGTH: Final = 512

TerrainTileIndex = Annotated[int, Field(strict=True, ge=0, le=MAX_TILE_INDEX)]
_MaterialName = Annotated[str, Field(min_length=1, max_length=MAX_MATERIAL_NAME_LENGTH)]


class TerrainTileInput(StrictModel):
    tile_x: TerrainTileIndex
    tile_y: TerrainTileIndex


class TerrainTileOutOfRangeError(ValueError):
    """The requested tile is outside the grid reported by Workbench."""


class _TerrainReadOutput(StrictModel):
    ok: Literal[True] = True
    project_verified: Literal[False] = False


class TerrainInfoOutput(_TerrainReadOutput):
    resolution_x: int
    resolution_y: int
    tiles_x: int
    tiles_y: int
    unit_scale: float = Field(gt=0.0)
    tile_vertices_x: int
    tile_vertices_y: int


class TerrainMaterialsOutput(_TerrainReadOutput):
    materials: list[_MaterialName] = Field(max_length=MAX_MATERIALS)


class TerrainTileCorners(StrictModel):
    """Corner samples indexed by array rows and columns."""

    first_row_first_column: float
    first_row_last_column: float
    last_row_first_column: float
    last_row_last_column: float


class TerrainTileOutput(_TerrainReadOutput):
    tile_x: TerrainTileIndex
    tile_y: TerrainTileIndex
    vertices_x: int
    vertices_y: int
    sample_count: int = Field(ge=1, le=MAX_TILE_SAMPLES)
    min_height: float
    max_height: float
    corner_samples: TerrainTileCorners


def _object_response(payload: JsonValue, endpoint: str) -> dict[str, JsonValue]:
    if not isinstance(payload, dict):
        raise ValueError(f"{endpoint} must return an object")
    return payload


def _grid_axis(resolution: JsonValue, tiles: JsonValue) -> tuple[int, int, int]:
    if (
        type(resolution) is not int
        or not MIN_TERRAIN_RESOLUTION <= resolution <= MAX_TERRAIN_RESOLUTION
    ):
        raise ValueError("Terrain resolution must be an integer in the supported vertex range")
    if type(tiles) is not int or not 1 <= tiles <= MAX_TILE_INDEX + 1:
        raise ValueError("Terrain tile count must be an integer in the supported range")
    intervals, remainder = divmod(resolution - 1, tiles)
    if remainder:
        raise ValueError("Terrain resolution minus one must be divisible by the tile count")
    return resolution, tiles, intervals + 1


def _finite_number(value: JsonValue, field: str) -> float:
    if type(value) is not int and type(value) is not float:
        raise ValueError(f"{field} must contain finite numbers")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"{field} must contain finite numbers") from None
    if not math.isfinite(number):
        raise ValueError(f"{field} must contain finite numbers")
    return number


def _material_name(value: JsonValue) -> str:
    if (
        type(value) is not str
        or not 1 <= len(value) <= MAX_MATERIAL_NAME_LENGTH
        or not value.isprintable()
        or value != value.strip()
    ):
        raise ValueError("Terrain material must be a bounded engine resource name")
    # Qualify plain relative paths for the common resource syntax check.
    qualified = value if value.startswith(("{", "$")) else f"$materials:{value}"
    try:
        ResourceName(qualified)
    except ValueError:
        raise ValueError("Terrain material must be a relative engine resource name") from None
    return value


async def terrain_info(client: NetApiClient) -> TerrainInfoOutput:
    """Read and validate the grid metadata for terrain index zero."""
    raw = await client.call("GetTerrainInfo", {"terrainIndex": 0})
    payload = _object_response(raw, "GetTerrainInfo")
    resolution_x, tiles_x, tile_vertices_x = _grid_axis(
        payload.get("resolutionX"), payload.get("tilesX")
    )
    resolution_y, tiles_y, tile_vertices_y = _grid_axis(
        payload.get("resolutionY"), payload.get("tilesY")
    )
    return TerrainInfoOutput(
        resolution_x=resolution_x,
        resolution_y=resolution_y,
        tiles_x=tiles_x,
        tiles_y=tiles_y,
        unit_scale=_finite_number(payload.get("unitScale"), "unitScale"),
        tile_vertices_x=tile_vertices_x,
        tile_vertices_y=tile_vertices_y,
    )


async def terrain_materials(client: NetApiClient) -> TerrainMaterialsOutput:
    """Read the engine resource names in terrain zero's surface palette."""
    raw = await client.call("GetSurfaceMaterials", {"terrainIndex": 0})
    materials = _object_response(raw, "GetSurfaceMaterials").get("materials")
    if not isinstance(materials, list) or len(materials) > MAX_MATERIALS:
        raise ValueError("Terrain materials must be a bounded list")
    return TerrainMaterialsOutput(materials=[_material_name(value) for value in materials])


async def terrain_tile(client: NetApiClient, tile_x: int, tile_y: int) -> TerrainTileOutput:
    """Read one terrain-zero tile and report statistics in array order."""
    indices = TerrainTileInput(tile_x=tile_x, tile_y=tile_y)
    info = await terrain_info(client)
    if indices.tile_x >= info.tiles_x or indices.tile_y >= info.tiles_y:
        raise TerrainTileOutOfRangeError("Tile indices must be inside the reported terrain grid")
    vertices_x, vertices_y = info.tile_vertices_x, info.tile_vertices_y
    sample_count = vertices_x * vertices_y
    if sample_count > MAX_TILE_SAMPLES:
        raise ValueError("Terrain tile exceeds the supported sample count")

    raw = await client.call(
        "GetTileHeightmap", {"terrainIndex": 0, "tileX": indices.tile_x, "tileY": indices.tile_y}
    )
    heightmap = _object_response(raw, "GetTileHeightmap").get("heightMap")
    if not isinstance(heightmap, list) or len(heightmap) != sample_count:
        raise ValueError("Terrain height map must match the expected tile sample count")
    samples = [_finite_number(value, "heightMap") for value in heightmap]
    return TerrainTileOutput(
        tile_x=indices.tile_x,
        tile_y=indices.tile_y,
        vertices_x=vertices_x,
        vertices_y=vertices_y,
        sample_count=sample_count,
        min_height=min(samples),
        max_height=max(samples),
        corner_samples=TerrainTileCorners(
            first_row_first_column=samples[0],
            first_row_last_column=samples[vertices_x - 1],
            last_row_first_column=samples[-vertices_x],
            last_row_last_column=samples[-1],
        ),
    )

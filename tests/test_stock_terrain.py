from __future__ import annotations

from collections.abc import Mapping
from typing import cast

import pytest
from pydantic import ValidationError

from enfusion_mcp.net_api import (
    JsonValue,
    NetApiClient,
    NetApiError,
    NetApiErrorCode,
    NetApiPhase,
    WorkbenchApiError,
)
from enfusion_mcp.stock_terrain import (
    MAX_MATERIAL_NAME_LENGTH,
    MAX_MATERIALS,
    TerrainTileInput,
    TerrainTileOutOfRangeError,
    terrain_info,
    terrain_materials,
    terrain_tile,
)

GRID: dict[str, JsonValue] = {
    "resolutionX": 5,
    "resolutionY": 7,
    "tilesX": 2,
    "tilesY": 2,
    "unitScale": 2,
}
INFO_REQUEST = ("GetTerrainInfo", {"terrainIndex": 0})
MATERIALS_REQUEST = ("GetSurfaceMaterials", {"terrainIndex": 0})
TILE_REQUEST = ("GetTileHeightmap", {"terrainIndex": 0, "tileX": 0, "tileY": 0})


class FakeNetClient:
    def __init__(self, *outcomes: JsonValue | NetApiError) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, Mapping[str, JsonValue] | None]] = []

    async def call(self, endpoint: str, params: Mapping[str, JsonValue] | None) -> JsonValue:
        self.calls.append((endpoint, params))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, NetApiError):
            raise outcome
        return outcome


async def test_info_returns_only_unverified_grid_metadata() -> None:
    client = FakeNetClient({**GRID, "worldPath": "/tmp/private-addon/test.ent"})

    output = await terrain_info(cast(NetApiClient, client))

    assert client.calls == [INFO_REQUEST]
    assert output.model_dump() == {
        "ok": True,
        "project_verified": False,
        "resolution_x": 5,
        "resolution_y": 7,
        "tiles_x": 2,
        "tiles_y": 2,
        "unit_scale": 2.0,
        "tile_vertices_x": 3,
        "tile_vertices_y": 4,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("resolutionX", None),
        ("resolutionX", 0),
        ("resolutionX", 1),
        ("resolutionX", 4),
        ("resolutionX", 5.0),
        ("resolutionX", "5"),
        ("resolutionX", 2**31),
        ("resolutionY", 8),
        ("tilesX", 0),
        ("tilesX", -1),
        ("tilesX", True),
        ("tilesX", 2.0),
        ("tilesY", 65537),
        ("unitScale", False),
        ("unitScale", 0.0),
        ("unitScale", -1.0),
        ("unitScale", float("nan")),
        ("unitScale", float("inf")),
        ("unitScale", 10**400),
    ],
)
async def test_tile_stops_before_heightmap_on_invalid_grid(field: str, value: JsonValue) -> None:
    client = FakeNetClient({**GRID, field: value})

    with pytest.raises(ValueError):
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert client.calls == [INFO_REQUEST]


@pytest.mark.parametrize("payload", [None, [], {}])
async def test_info_rejects_missing_grid_metadata(payload: JsonValue) -> None:
    client = FakeNetClient(payload)

    with pytest.raises(ValueError):
        await terrain_info(cast(NetApiClient, client))

    assert client.calls == [INFO_REQUEST]


@pytest.mark.parametrize(
    "materials",
    [[], ["{aabbccddeeff1234}Terrain/Grass.emat", "Terrain/Wet Ground.emat", "$demo:Sand.emat"]],
)
async def test_materials_preserves_accepted_resource_names(materials: list[JsonValue]) -> None:
    client = FakeNetClient({"materials": materials})

    output = await terrain_materials(cast(NetApiClient, client))

    assert client.calls == [MATERIALS_REQUEST]
    assert output.model_dump() == {"ok": True, "project_verified": False, "materials": materials}


@pytest.mark.parametrize(
    "payload",
    [None, [], {}, {"materials": {}}, {"materials": ["Grass.emat"] * (MAX_MATERIALS + 1)}],
)
async def test_materials_rejects_missing_malformed_or_oversized_lists(payload: JsonValue) -> None:
    client = FakeNetClient(payload)

    with pytest.raises(ValueError):
        await terrain_materials(cast(NetApiClient, client))

    assert client.calls == [MATERIALS_REQUEST]


@pytest.mark.parametrize(
    "name",
    [
        "",
        " ",
        False,
        7,
        "a" * (MAX_MATERIAL_NAME_LENGTH + 1),
        "Terrain/Grass\x00.emat",
        "Terrain/Grass\n.emat",
        "/tmp/private-addon/Grass.emat",
        r"C:\private-addon\Grass.emat",
        "C:/private-addon/Grass.emat",
        r"\\server\share\Grass.emat",
        "../Terrain/Grass.emat",
        "{aabbccddeeff1234}/tmp/private-addon/Grass.emat",
        "$demo:/tmp/private-addon/Grass.emat",
        "{invalid}Terrain/Grass.emat",
    ],
)
async def test_materials_rejects_invalid_names_with_fixed_diagnostics(name: JsonValue) -> None:
    client = FakeNetClient({"materials": ["Grass.emat", name]})

    with pytest.raises(ValueError, match=r"^Terrain material must be .* engine resource name$"):
        await terrain_materials(cast(NetApiClient, client))

    assert client.calls == [MATERIALS_REQUEST]


def test_tile_input_rejects_extra_parameters() -> None:
    with pytest.raises(ValidationError, match="terrain_index"):
        TerrainTileInput.model_validate({"tile_x": 0, "tile_y": 0, "terrain_index": 1})


@pytest.mark.parametrize(
    "tile_x,tile_y", [(True, 0), (0, False), (1.0, 0), (0, 0.0), (-1, 0), (0, 65536), ("0", 0)]
)
async def test_tile_rejects_input_before_any_request(tile_x: object, tile_y: object) -> None:
    client = FakeNetClient()

    with pytest.raises(ValidationError):
        await terrain_tile(cast(NetApiClient, client), cast(int, tile_x), cast(int, tile_y))

    assert client.calls == []


@pytest.mark.parametrize("tile_x,tile_y", [(2, 0), (0, 2)])
async def test_tile_outside_the_grid_never_requests_heightmap(tile_x: int, tile_y: int) -> None:
    client = FakeNetClient(GRID)

    with pytest.raises(TerrainTileOutOfRangeError):
        await terrain_tile(cast(NetApiClient, client), tile_x, tile_y)

    assert client.calls == [INFO_REQUEST]


async def test_tile_preflights_sample_limit_before_heightmap_request() -> None:
    oversized_grid = {**GRID, "resolutionX": 257, "resolutionY": 257, "tilesX": 1, "tilesY": 1}
    client = FakeNetClient(oversized_grid, oversized_grid)

    info = await terrain_info(cast(NetApiClient, client))
    with pytest.raises(ValueError, match="exceeds the supported sample count"):
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert info.tile_vertices_x == info.tile_vertices_y == 257
    assert client.calls == [INFO_REQUEST, INFO_REQUEST]


async def test_tiles_share_edge_corners_and_output_omits_raw_samples() -> None:
    left: dict[str, JsonValue] = {"heightMap": [1, 2, 3, 5, -90, 7, 9, 10, 11, 13, 14, 15]}
    right: dict[str, JsonValue] = {"heightMap": [3, 20, 30, 7, 40, 50, 11, 60, 70, 15, 99, 80]}
    client = FakeNetClient(GRID, left, GRID, right)

    left_tile = await terrain_tile(cast(NetApiClient, client), 0, 1)
    right_tile = await terrain_tile(cast(NetApiClient, client), 1, 1)

    assert client.calls == [
        INFO_REQUEST,
        ("GetTileHeightmap", {"terrainIndex": 0, "tileX": 0, "tileY": 1}),
        INFO_REQUEST,
        ("GetTileHeightmap", {"terrainIndex": 0, "tileX": 1, "tileY": 1}),
    ]
    assert left_tile.model_dump() == {
        "ok": True,
        "project_verified": False,
        "tile_x": 0,
        "tile_y": 1,
        "vertices_x": 3,
        "vertices_y": 4,
        "sample_count": 12,
        "min_height": -90.0,
        "max_height": 15.0,
        "corner_samples": {
            "first_row_first_column": 1.0,
            "first_row_last_column": 3.0,
            "last_row_first_column": 13.0,
            "last_row_last_column": 15.0,
        },
    }
    assert left_tile.corner_samples.first_row_last_column == (
        right_tile.corner_samples.first_row_first_column
    )
    assert left_tile.corner_samples.last_row_last_column == (
        right_tile.corner_samples.last_row_first_column
    )
    assert right_tile.max_height == 99.0


async def test_tile_accepts_a_129_by_129_grid() -> None:
    client = FakeNetClient(
        {**GRID, "resolutionX": 257, "resolutionY": 257},
        {"heightMap": [1.25] * (129 * 129)},
    )

    output = await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert output.sample_count == 129 * 129
    assert output.min_height == output.max_height == 1.25
    assert client.calls == [INFO_REQUEST, TILE_REQUEST]


async def test_tile_accepts_maximum_supported_indices() -> None:
    client = FakeNetClient(
        {**GRID, "resolutionX": 65537, "resolutionY": 65537, "tilesX": 65536, "tilesY": 65536},
        {"heightMap": [1, 2, 3, 4]},
    )

    output = await terrain_tile(cast(NetApiClient, client), 65535, 65535)

    assert output.tile_x == output.tile_y == 65535
    assert output.sample_count == 4
    assert client.calls == [
        INFO_REQUEST,
        ("GetTileHeightmap", {"terrainIndex": 0, "tileX": 65535, "tileY": 65535}),
    ]


@pytest.mark.parametrize(
    "payload",
    [None, [], {}, {"heightMap": None}, {"heightMap": [1] * 11}, {"heightMap": [1] * 13}],
)
async def test_tile_rejects_malformed_heightmap(payload: JsonValue) -> None:
    client = FakeNetClient(GRID, payload)

    with pytest.raises(ValueError):
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert client.calls == [INFO_REQUEST, TILE_REQUEST]


@pytest.mark.parametrize(
    "value", [True, "2", None, [], {}, float("nan"), float("inf"), -float("inf"), 10**400]
)
async def test_tile_validates_interior_samples(value: JsonValue) -> None:
    client = FakeNetClient(GRID, {"heightMap": [0] * 4 + [value] + [0] * 7})

    with pytest.raises(ValueError, match="heightMap must contain finite numbers"):
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert client.calls == [INFO_REQUEST, TILE_REQUEST]


async def test_tile_propagates_metadata_transport_failure() -> None:
    error = NetApiError(NetApiErrorCode.TIMEOUT, "Synthetic timeout", phase=NetApiPhase.RESPONSE)
    client = FakeNetClient(error)

    with pytest.raises(NetApiError) as raised:
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert raised.value is error
    assert client.calls == [INFO_REQUEST]


async def test_tile_propagates_heightmap_api_failure() -> None:
    error = WorkbenchApiError("NotAvailable", "Synthetic rejection")
    client = FakeNetClient(GRID, error)

    with pytest.raises(NetApiError) as raised:
        await terrain_tile(cast(NetApiClient, client), 0, 0)

    assert raised.value is error
    assert client.calls == [INFO_REQUEST, TILE_REQUEST]


async def test_materials_propagates_api_failure() -> None:
    error = WorkbenchApiError("NotAvailable", "Synthetic rejection")
    client = FakeNetClient(error)

    with pytest.raises(NetApiError) as raised:
        await terrain_materials(cast(NetApiClient, client))

    assert raised.value is error
    assert client.calls == [MATERIALS_REQUEST]

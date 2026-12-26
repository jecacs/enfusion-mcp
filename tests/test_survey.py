from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, CallToolResult, TextContent
from test_service_planning import _config

from enfusion_mcp.net_api import (
    CallKind,
    JsonValue,
    NetApiClient,
    WorkbenchApiError,
    encode_request,
)
from enfusion_mcp.survey import SURVEY_INSTRUCTIONS, create_survey_server

_TOOLS = ("projects_get", "selection_get", "terrain_info", "terrain_materials", "terrain_tile")
_SCENE_ENDPOINT = "EnfusionMCP_ReadScene"
_SCENE_PROTOCOL = "enfusion-mcp-scene-v1"
_TERRAIN_INFO: JsonValue = {
    "resolutionX": 5,
    "resolutionY": 3,
    "tilesX": 2,
    "tilesY": 1,
    "unitScale": 2.0,
}
_PRIVATE_PAYLOAD = "/private/" + "confidential" * 512


class OfflineNetApiClient(NetApiClient):
    def __init__(self, replies: dict[str, JsonValue | Exception] | None = None) -> None:
        super().__init__(host="127.0.0.1", port=5775)
        self.replies = {} if replies is None else replies
        self.frames: list[bytes] = []

    async def _single_attempt(self, request: bytes, *, api_func: str, kind: CallKind) -> JsonValue:
        assert kind is CallKind.READ_ONLY
        self.frames.append(request)
        reply = self.replies[api_func]
        if isinstance(reply, Exception):
            raise reply
        return reply


def _error_text(result: CallToolResult) -> str:
    assert result.is_error is True
    assert result.structured_content is None
    assert len(result.content) == 1
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


def _structured_content(result: CallToolResult) -> dict[str, Any]:
    assert result.is_error is False
    payload = result.structured_content
    assert isinstance(payload, dict)
    assert len(result.content) == 1
    assert isinstance(result.content[0], TextContent)
    assert json.loads(result.content[0].text) == payload
    return payload


async def test_exact_stock_survey_schema_and_annotations() -> None:
    workbench = OfflineNetApiClient()
    async with Client(create_survey_server(workbench)) as client:
        listed = await client.list_tools()
        assert client.instructions == SURVEY_INSTRUCTIONS
        assert "current world and project copy unverified" in SURVEY_INSTRUCTIONS
        assert "total selection count unknown" in SURVEY_INSTRUCTIONS
        assert (
            "Do not use these results to plan, authorize, or perform writes" in SURVEY_INSTRUCTIONS
        )

    assert [tool.name for tool in listed.tools] == list(_TOOLS)
    for tool in listed.tools:
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False
        assert tool.output_schema is not None
        assert tool.output_schema["additionalProperties"] is False
        assert tool.input_schema["type"] == "object"
        assert tool.input_schema["additionalProperties"] is False
        properties = tool.input_schema["properties"]
        if tool.name == "terrain_tile":
            assert list(properties) == ["tile_x", "tile_y"]
            assert tool.input_schema["required"] == ["tile_x", "tile_y"]
            for schema in properties.values():
                assert schema["type"] == "integer"
                assert schema["minimum"] == 0
                assert schema["maximum"] == 65_535
        else:
            assert properties == {}
            assert not tool.input_schema.get("required")
    assert workbench.frames == []


async def test_stock_survey_reads_only_the_fixed_requests() -> None:
    workbench = OfflineNetApiClient(
        {
            "GetLoadedProjects": {"Loaded Projects": ["SyntheticAddon"]},
            "GetSelectedEntities": {},
            "GetTerrainInfo": _TERRAIN_INFO,
            "GetSurfaceMaterials": {"materials": ["Synthetic/soil.emat"]},
            "GetTileHeightmap": {"heightMap": list(range(9))},
        }
    )
    async with Client(create_survey_server(workbench)) as client:
        projects = _structured_content(await client.call_tool("projects_get", {}))
        selection = _structured_content(await client.call_tool("selection_get", {}))
        grid = _structured_content(await client.call_tool("terrain_info", {}))
        materials = _structured_content(await client.call_tool("terrain_materials", {}))
        tile = _structured_content(
            await client.call_tool("terrain_tile", {"tile_x": 1, "tile_y": 0})
        )

    assert projects["projects"] == ["SyntheticAddon"]
    assert selection["returned_count"] == 0
    assert selection["selection_count"] is None
    assert selection["coverage"] == "unknown"
    assert (grid["tile_vertices_x"], grid["tile_vertices_y"]) == (3, 3)
    assert materials["materials"] == ["Synthetic/soil.emat"]
    assert (tile["sample_count"], tile["min_height"], tile["max_height"]) == (9, 0.0, 8.0)
    assert all(
        result["project_verified"] is False
        for result in (projects, selection, grid, materials, tile)
    )
    assert workbench.frames == [
        encode_request("EnfusionMCP", "GetLoadedProjects"),
        encode_request("EnfusionMCP", "GetSelectedEntities"),
        encode_request("EnfusionMCP", "GetTerrainInfo", {"terrainIndex": 0}),
        encode_request("EnfusionMCP", "GetSurfaceMaterials", {"terrainIndex": 0}),
        encode_request("EnfusionMCP", "GetTerrainInfo", {"terrainIndex": 0}),
        encode_request(
            "EnfusionMCP", "GetTileHeightmap", {"terrainIndex": 0, "tileX": 1, "tileY": 0}
        ),
    ]


@pytest.mark.parametrize("name", _TOOLS[:-1])
async def test_no_argument_tools_reject_additional_fields(name: str) -> None:
    workbench = OfflineNetApiClient()
    async with Client(create_survey_server(workbench)) as client:
        result = await client.call_tool(name, {_PRIVATE_PAYLOAD: "attacker data"})

    assert (
        _error_text(result) == f"Invalid arguments for {name}. Provide an empty arguments object."
    )
    assert workbench.frames == []


@pytest.mark.parametrize("value", [True, False, None, 1.0, 1.1, "1", -1, 65_536])
async def test_tile_indices_must_be_strict_bounded_integers(value: Any) -> None:
    workbench = OfflineNetApiClient()
    async with Client(create_survey_server(workbench)) as client:
        for arguments in ({"tile_x": value, "tile_y": 0}, {"tile_x": 0, "tile_y": value}):
            result = await client.call_tool("terrain_tile", arguments)
            assert "Provide only integer tile_x and tile_y" in _error_text(result)
    assert workbench.frames == []


@pytest.mark.parametrize("arguments", [{}, {"tile_x": 0}, {"tile_x": 0, "tile_y": 0, "tileZ": 0}])
async def test_tile_requires_exactly_two_axes(arguments: dict[str, Any]) -> None:
    workbench = OfflineNetApiClient()
    async with Client(create_survey_server(workbench)) as client:
        result = await client.call_tool("terrain_tile", arguments)
    assert "Invalid arguments for terrain_tile" in _error_text(result)
    assert workbench.frames == []


async def test_unknown_or_disabled_tool_calls_are_protocol_errors() -> None:
    workbench = OfflineNetApiClient()
    async with Client(create_survey_server(workbench)) as client:
        for name in ("scene_snapshot", "vegetation_apply", "GetLoadedProjects", _PRIVATE_PAYLOAD):
            with pytest.raises(MCPError, match="Unknown tool") as captured:
                await client.call_tool(name, {})
            assert captured.value.code == INVALID_PARAMS
    assert workbench.frames == []


async def test_tile_outside_the_reported_grid_does_not_read_heights() -> None:
    workbench = OfflineNetApiClient({"GetTerrainInfo": _TERRAIN_INFO})
    async with Client(create_survey_server(workbench)) as client:
        result = await client.call_tool("terrain_tile", {"tile_x": 65_535, "tile_y": 0})
    assert "outside the terrain grid" in _error_text(result)
    assert workbench.frames == [
        encode_request("EnfusionMCP", "GetTerrainInfo", {"terrainIndex": 0})
    ]


@pytest.mark.parametrize(
    "reply",
    [
        WorkbenchApiError(_PRIVATE_PAYLOAD, _PRIVATE_PAYLOAD),
        {"Loaded Projects": [_PRIVATE_PAYLOAD]},
        RuntimeError(_PRIVATE_PAYLOAD),
    ],
)
async def test_stock_survey_errors_are_bounded_and_do_not_leak_data(
    reply: JsonValue | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    workbench = OfflineNetApiClient({"GetLoadedProjects": reply})
    async with Client(create_survey_server(workbench)) as client:
        result = await client.call_tool("projects_get", {})

    message = _error_text(result)
    assert len(message) < 256
    assert "/private/" not in message
    assert "/private/" not in caplog.text
    assert workbench.frames == [encode_request("EnfusionMCP", "GetLoadedProjects")]


async def test_bridge_mode_dispatches_scene_snapshot_with_the_configured_world(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    workbench = OfflineNetApiClient(
        {
            _SCENE_ENDPOINT: {
                "status": "ok",
                "protocolVersion": _SCENE_PROTOCOL,
                "worldPath": config.allowed_world.value,
                "worldAbsolutePath": r"C:\project\world.ent",
                "subscene": 0,
                "cameraPosition": {"x": 0, "y": 0, "z": 0},
                "cameraDirection": {"x": 0, "y": 0, "z": 1},
                "selectionCount": 0,
                "selection": [],
            }
        }
    )
    async with Client(create_survey_server(workbench, bridge_config=config)) as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == [
            *_TOOLS,
            "scene_snapshot",
        ]
        invalid = await client.call_tool("scene_snapshot", {"expectedWorld": "attacker data"})
        assert "Provide an empty arguments object" in _error_text(invalid)
        assert workbench.frames == []
        result = _structured_content(await client.call_tool("scene_snapshot", {}))
    assert result["project_verified"] is True
    assert result["world_path"] == config.allowed_world.value
    assert result["selection_count"] == 0
    assert workbench.frames == [
        encode_request(
            "EnfusionMCP",
            _SCENE_ENDPOINT,
            {
                "protocolVersion": _SCENE_PROTOCOL,
                "expectedWorld": config.allowed_world.value,
            },
        )
    ]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (WorkbenchApiError(_PRIVATE_PAYLOAD, _PRIVATE_PAYLOAD), "unavailable or rejected"),
        ({"status": "error", "errorCode": "EDITOR_BUSY"}, "cannot read the current editor context"),
        ({"status": "ok", "private": _PRIVATE_PAYLOAD}, "incompatible or unverified reply"),
    ],
)
async def test_scene_failure_has_a_sanitized_diagnostic_and_no_stock_fallback(
    tmp_path: Path, reply: JsonValue | Exception, expected: str
) -> None:
    config = _config(tmp_path)
    workbench = OfflineNetApiClient({_SCENE_ENDPOINT: reply})
    async with Client(create_survey_server(workbench, bridge_config=config)) as client:
        result = await client.call_tool("scene_snapshot", {})

    message = _error_text(result)
    assert expected in message
    assert "/private/" not in message
    assert workbench.frames == [
        encode_request(
            "EnfusionMCP",
            _SCENE_ENDPOINT,
            {
                "protocolVersion": _SCENE_PROTOCOL,
                "expectedWorld": config.allowed_world.value,
            },
        )
    ]

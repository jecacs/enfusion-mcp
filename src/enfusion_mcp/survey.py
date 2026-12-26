"""Opt-in, read-only MCP survey using stock Workbench NET API handlers."""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Awaitable, Sequence
from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, InputRequiredResult, TextContent
from pydantic_core import ValidationError

from . import __version__, scene, stock_selection, stock_terrain
from .config import ConfigurationError, ServerConfig
from .models import NoToolArguments, StrictModel
from .net_api import NetApiClient, NetApiError, NetApiErrorCode
from .scene import SceneSnapshotOutput, SceneUnavailableError
from .server import READ_ONLY_ANNOTATIONS, SafeMCPServer, ToolEnvelopeMiddleware
from .stock_selection import ProjectsOutput, SelectionOutput
from .stock_terrain import (
    TerrainInfoOutput,
    TerrainMaterialsOutput,
    TerrainTileIndex,
    TerrainTileInput,
    TerrainTileOutOfRangeError,
    TerrainTileOutput,
)

SURVEY_INSTRUCTIONS = """Read-only inspection using stock Workbench handlers.
Stock results leave the current world and project copy unverified. Project
names alone cannot identify the active project. Stock selection coverage is
incomplete or unknown even when the response contains entities. Report the
returned entries and keep the total selection count unknown. Terrain reads
describe terrain index 0 and do not establish a verified world origin, scene
revision, or surface at a point.
Do not use these results to plan, authorize, or perform writes.
"""

_BRIDGE_INSTRUCTIONS = """
scene_snapshot uses the installed read-only scene handler and checks the
configured project and world. On success, its reported selection count matches
its snapshot entries. Use its coverage limitations when interpreting the camera
and selection. A failed scene read leaves scene context unavailable.
"""

_USAGE = "Usage: python -m enfusion_mcp.survey [--bridge]"


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


class SurveyMCPServer(SafeMCPServer):
    def __init__(self, *, with_bridge: bool) -> None:
        models: dict[str, type[StrictModel]] = {
            "projects_get": NoToolArguments,
            "selection_get": NoToolArguments,
            "terrain_info": NoToolArguments,
            "terrain_materials": NoToolArguments,
            "terrain_tile": TerrainTileInput,
        }
        if with_bridge:
            models["scene_snapshot"] = NoToolArguments
        self._input_models = models
        super().__init__(
            name="enfusion-mcp-survey",
            version=__version__,
            instructions=SURVEY_INSTRUCTIONS + (_BRIDGE_INSTRUCTIONS if with_bridge else ""),
            log_level="WARNING",
            middleware=[ToolEnvelopeMiddleware()],
        )

    @staticmethod
    def _invalid_arguments(name: str, _error: ValidationError) -> CallToolResult:
        if name == "terrain_tile":
            return _error_result(
                "Invalid arguments for terrain_tile. Provide only integer tile_x and tile_y "
                "values within the advertised range."
            )
        return _error_result(f"Invalid arguments for {name}. Provide an empty arguments object.")

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[None, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        # The SDK may attach rejected input or reply data to tool exceptions.
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError:
            return _error_result("Stock survey tool dispatch failed.")


async def _survey_result(read: Awaitable[StrictModel], *, bridge: bool = False) -> CallToolResult:
    try:
        output = await read
    except NetApiError as error:
        source = "EnfusionMCP_ReadScene" if bridge else "Workbench NET API"
        message = f"{source} read failed ({error.code.value})."
        if bridge and error.code == NetApiErrorCode.API_ERROR:
            message = "EnfusionMCP_ReadScene is unavailable or rejected the read."
        return _error_result(message)
    except SceneUnavailableError:
        return _error_result("EnfusionMCP_ReadScene cannot read the current editor context.")
    except TerrainTileOutOfRangeError:
        return _error_result("Tile coordinates are outside the terrain grid reported by Workbench.")
    except ValueError:
        message = (
            "EnfusionMCP_ReadScene returned an incompatible or unverified reply."
            if bridge
            else "Workbench returned an invalid stock survey reply."
        )
        return _error_result(message)

    payload = output.model_dump(mode="json")
    text = json.dumps(
        payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=payload, is_error=False
    )


def create_survey_server(
    client: NetApiClient,
    *,
    bridge_config: ServerConfig | None = None,
) -> MCPServer[None]:
    """Register survey reads without calling Workbench."""
    mcp = SurveyMCPServer(with_bridge=bridge_config is not None)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
    async def projects_get() -> Annotated[CallToolResult, ProjectsOutput]:
        """Read loaded project names. These do not identify the active addon copy."""
        return await _survey_result(stock_selection.projects_get(client))

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
    async def selection_get() -> Annotated[CallToolResult, SelectionOutput]:
        """Read returned selection entries. The total and coverage remain unknown."""
        return await _survey_result(stock_selection.selection_get(client))

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
    async def terrain_info() -> Annotated[CallToolResult, TerrainInfoOutput]:
        """Read vertex and tile dimensions and sample spacing for terrain index 0."""
        return await _survey_result(stock_terrain.terrain_info(client))

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
    async def terrain_materials() -> Annotated[CallToolResult, TerrainMaterialsOutput]:
        """Read the surface palette for terrain index 0 without any paint assignments."""
        return await _survey_result(stock_terrain.terrain_materials(client))

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
    async def terrain_tile(
        tile_x: TerrainTileIndex, tile_y: TerrainTileIndex
    ) -> Annotated[CallToolResult, TerrainTileOutput]:
        """Read heights for one tile of terrain index 0 after checking the reported grid."""
        return await _survey_result(stock_terrain.terrain_tile(client, tile_x, tile_y))

    if bridge_config is not None:
        config = bridge_config

        @mcp.tool(annotations=READ_ONLY_ANNOTATIONS, structured_output=True)
        async def scene_snapshot() -> Annotated[CallToolResult, SceneSnapshotOutput]:
            """Read a bounded camera and selection snapshot through the installed scene handler."""
            return await _survey_result(scene.scene_snapshot(client, config), bridge=True)

    return mcp


def main(argv: Sequence[str] | None = None) -> int:
    """Validate the safe configuration and start the chosen survey over STDIO."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments in (["-h"], ["--help"]):
        print(_USAGE, file=sys.stderr)
        return 0
    with_bridge = arguments == ["--bridge"]
    if arguments and not with_bridge:
        print(f"Invalid survey arguments.\n{_USAGE}", file=sys.stderr)
        return 2

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stderr)],
        force=True,
    )
    logger = logging.getLogger(__name__)
    try:
        config = ServerConfig.from_env()
    except (ConfigurationError, OSError):
        logger.error("refusing unsafe startup: invalid stock survey configuration")
        return 2

    client = NetApiClient(*config.workbench_address)
    server = create_survey_server(client, bridge_config=config if with_bridge else None)
    logger.info("starting stock survey STDIO profile")
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

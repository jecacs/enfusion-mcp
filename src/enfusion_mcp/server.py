"""Vendor-neutral MCP surface for the mandatory safe profile."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, Protocol
from uuid import UUID

from mcp.server import MCPServer
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INVALID_PARAMS,
    CallToolResult,
    InputRequiredResult,
    TextContent,
    Tool,
    ToolAnnotations,
)
from pydantic import Field
from pydantic_core import ValidationError

from . import __version__
from .models import (
    CanonicalUUIDString,
    NoToolArguments,
    PaletteItem,
    StrictModel,
    VegetationApplyInput,
    VegetationApplyOutput,
    VegetationCatalogOutput,
    VegetationPlanInput,
    VegetationPlanOutput,
    WorkbenchStatusOutput,
    WorldContextOutput,
)

SERVER_INSTRUCTIONS = """Safe Arma Reforger vegetation workflow.
For a first apply, call vegetation_plan and show the actual placements and count,
including any partial fill. Get user approval for the exact reviewed plan before
calling vegetation_apply with its plan ID and a new UUID idempotency key.
Planning reads Workbench and stores an immutable plan in the local shared ledger.
Apply can create at most 100 entities as one Undo batch. World saving is manual.
Keep the original plan ID and UUID. For an unresolved post-send operation, call
vegetation_apply directly with that pair to reconcile, even if the Shape is no
longer selected. Skip new planning and new keys during recovery. If the MCP reply
is missing and the send state is unclear, inspect the binding with the local
maintenance command first. A PLANNED or PRE_SEND_FAILED plan can send a create on
an explicit same-key retry if it remains eligible. PRE_SEND_FAILED can also
record a bridge rejection with proven zero effects.
MCP annotations are client hints, not a security boundary; the server validates
every constraint regardless of client behaviour. Do not treat client name,
session ID, model name, or NET API Client ID as an identity or credential.
"""

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

ADDITIVE_WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)


_TOOL_INPUT_MODELS: dict[str, type[StrictModel]] = {
    "workbench_status": NoToolArguments,
    "world_context": NoToolArguments,
    "vegetation_catalog": NoToolArguments,
    "vegetation_plan": VegetationPlanInput,
    "vegetation_apply": VegetationApplyInput,
}


class ToolEnvelopeMiddleware:
    """Require an object when the wire envelope supplies arguments."""

    async def __call__(
        self,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        params = ctx.params
        if (
            ctx.method == "tools/call"
            and isinstance(params, Mapping)
            and "arguments" in params
            and not isinstance(params["arguments"], dict)
        ):
            raise MCPError(INVALID_PARAMS, "tools/call arguments must be an object")
        return await call_next(ctx)


def _normalize_plan_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    normalized = arguments.copy()
    for field in ("count", "seed"):
        value = normalized.get(field)
        if type(value) is float and value.is_integer():
            normalized[field] = int(value)
    palette = normalized.get("palette")
    if isinstance(palette, list):
        # A direct Python caller may supply prebuilt models. Validate their
        # fields even if model_construct/model_copy bypassed their validators.
        normalized["palette"] = [
            vars(item) if isinstance(item, PaletteItem) else item for item in palette
        ]
    return normalized


def _tool_validation_error(name: str, error: ValidationError) -> CallToolResult:
    messages = [f"Invalid arguments for {name}."]
    detail_limit = 8
    issues = error.errors(include_url=False, include_context=False, include_input=False)
    for issue in issues[:detail_limit]:
        location = ".".join(str(part) for part in issue["loc"])
        reason = issue["msg"].removeprefix("Value error, ")[:120]
        messages.append(f"{location!r:.100} — {reason}" if location else reason)
    if len(issues) > detail_limit:
        messages.append(f"{len(issues) - detail_limit} additional argument errors.")
    return CallToolResult(
        content=[TextContent(type="text", text="\n".join(messages))],
        is_error=True,
    )


class SafeMCPServer(MCPServer[None]):
    """MCPServer that publishes the same strict object boundary it enforces."""

    _input_models: Mapping[str, type[StrictModel]] = _TOOL_INPUT_MODELS
    _invalid_arguments = staticmethod(_tool_validation_error)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context[None, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        if type(arguments) is not dict:
            raise MCPError(INVALID_PARAMS, "tools/call arguments must be an object")
        model = self._input_models.get(name)
        if model is None:
            raise MCPError(INVALID_PARAMS, "Unknown tool")
        if model is VegetationPlanInput:
            arguments = _normalize_plan_arguments(arguments)
        try:
            model.model_validate(arguments)
        except ValidationError as error:
            return self._invalid_arguments(name, error)
        return await super().call_tool(name, arguments, context)

    async def list_tools(self) -> list[Tool]:
        tools = await super().list_tools()
        strict_tools = []
        for tool in tools:
            schema = dict(tool.input_schema)
            schema["additionalProperties"] = False
            strict_tools.append(tool.model_copy(update={"input_schema": schema}))
        return strict_tools


class ToolService(Protocol):
    """Business service used by MCP registration and easy to fake in tests."""

    async def workbench_status(self) -> WorkbenchStatusOutput: ...

    async def world_context(self) -> WorldContextOutput: ...

    async def vegetation_catalog(self) -> VegetationCatalogOutput: ...

    async def vegetation_plan(self, request: VegetationPlanInput) -> VegetationPlanOutput: ...

    async def vegetation_apply(
        self, plan_id: str, idempotency_key: UUID
    ) -> VegetationApplyOutput: ...


def _call_result(
    output: WorkbenchStatusOutput
    | WorldContextOutput
    | VegetationCatalogOutput
    | VegetationPlanOutput
    | VegetationApplyOutput,
) -> CallToolResult:
    payload = output.model_dump(mode="json")
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=payload,
        is_error=not output.ok,
    )


def create_server(service: ToolService) -> MCPServer[None]:
    """Create the exact five-tool safe MCP server."""

    mcp: MCPServer[None] = SafeMCPServer(
        name="enfusion-mcp",
        version=__version__,
        instructions=SERVER_INSTRUCTIONS,
        log_level="WARNING",
        middleware=[ToolEnvelopeMiddleware()],
    )

    @mcp.tool(
        name="workbench_status",
        description=(
            "Read Workbench reachability, running modules, and script compilation status. "
            "Start Steam, Proton, and Workbench manually when needed."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
        structured_output=True,
    )
    async def workbench_status() -> Annotated[CallToolResult, WorkbenchStatusOutput]:
        return _call_result(await service.workbench_status())

    @mcp.tool(
        name="world_context",
        description=(
            "Read the open world and subscene, active layer, terrain bounds, and selected Shape. "
            "Report project verification, bridge compatibility, and planning blockers."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
        structured_output=True,
    )
    async def world_context() -> Annotated[CallToolResult, WorldContextOutput]:
        return _call_result(await service.world_context())

    @mcp.tool(
        name="vegetation_catalog",
        description=(
            "Read the versioned exact prefab allowlist, catalog readiness, and create policy."
        ),
        annotations=READ_ONLY_ANNOTATIONS,
        structured_output=True,
    )
    async def vegetation_catalog() -> Annotated[CallToolResult, VegetationCatalogOutput]:
        return _call_result(await service.vegetation_catalog())

    @mcp.tool(
        name="vegetation_plan",
        description=(
            "Read context and one batched terrain sample, deterministically plan at most 100 "
            "allowlisted entities, and add an immutable plan to the local ledger. Workbench "
            "access is read-only. Use scale_min <= scale_max and unique palette prefabs. "
            "Review the actual accepted count, including any partial fill."
        ),
        annotations=ADDITIVE_WRITE_ANNOTATIONS,
        structured_output=True,
    )
    async def vegetation_plan(  # noqa: PLR0913, PLR0917 - flat MCP schema is intentional
        count: Annotated[int, Field(ge=1, le=100)],
        seed: Annotated[int, Field(ge=0, le=4_294_967_295)],
        min_spacing_m: Annotated[float, Field(gt=0.0, le=1_000.0)],
        max_slope_deg: Annotated[float, Field(ge=0.0, lt=90.0)],
        target_layer: Annotated[
            str, Field(pattern=r"^(MCP_Preview|MCP_Vegetation)$", max_length=32)
        ],
        palette: Annotated[list[PaletteItem], Field(min_length=1, max_length=32)],
        scale_min: Annotated[float, Field(gt=0.0, le=10.0)],
        scale_max: Annotated[float, Field(gt=0.0, le=10.0)],
    ) -> Annotated[CallToolResult, VegetationPlanOutput]:
        request = VegetationPlanInput.model_validate(
            {
                "count": count,
                "seed": seed,
                "min_spacing_m": min_spacing_m,
                "max_slope_deg": max_slope_deg,
                "target_layer": target_layer,
                "palette": palette,
                "scale_min": scale_min,
                "scale_max": scale_max,
            }
        )
        return _call_result(await service.vegetation_plan(request))

    @mcp.tool(
        name="vegetation_apply",
        description=(
            "Get user approval for the exact reviewed plan before first apply as one Undo "
            "batch. World saving is manual. Reconcile unresolved post-send results directly "
            "with the original plan ID and UUID, even with no Shape selected. If an MCP reply "
            "is missing and send state is unclear, use local maintenance inspection first. "
            "An eligible PLANNED or PRE_SEND_FAILED plan can send a create on the same key."
        ),
        annotations=ADDITIVE_WRITE_ANNOTATIONS,
        structured_output=True,
    )
    async def vegetation_apply(
        plan_id: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$", max_length=64)],
        idempotency_key: CanonicalUUIDString,
    ) -> Annotated[CallToolResult, VegetationApplyOutput]:
        return _call_result(await service.vegetation_apply(plan_id, UUID(idempotency_key)))

    return mcp

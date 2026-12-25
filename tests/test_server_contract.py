from __future__ import annotations

import json
from uuid import UUID

import pytest
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, CallToolResult, TextContent

from enfusion_mcp.models import (
    CatalogEntry,
    PaletteItem,
    ToolErrorInfo,
    VegetationApplyOutput,
    VegetationCatalogOutput,
    VegetationPlanInput,
    VegetationPlanOutput,
    WorkbenchStatusOutput,
    WorldContextOutput,
)
from enfusion_mcp.server import SERVER_INSTRUCTIONS, create_server


class FakeService:
    def __init__(self) -> None:
        self.plan_calls = 0
        self.status_calls = 0
        self.context_calls = 0
        self.apply_calls = 0
        self.last_request: VegetationPlanInput | None = None

    async def workbench_status(self) -> WorkbenchStatusOutput:
        self.status_calls += 1
        return WorkbenchStatusOutput(
            ok=True,
            reachable=True,
            workbench_running=True,
            world_editor_running=True,
            message="fake ready",
        )

    async def world_context(self) -> WorldContextOutput:
        self.context_calls += 1
        return WorldContextOutput(ok=True, world_path="$myaddon:world.ent", selection_count=0)

    async def vegetation_catalog(self) -> VegetationCatalogOutput:
        return VegetationCatalogOutput(
            ok=True,
            version="test-v1",
            catalog_hash="0" * 64,
            production_ready=False,
            entries=[
                CatalogEntry(
                    resource_name="{0000000000000000}Synthetic/TestBush.et",
                    label="Synthetic",
                    provenance="test only",
                )
            ],
            warnings=["synthetic"],
        )

    async def vegetation_plan(self, request: VegetationPlanInput) -> VegetationPlanOutput:
        self.plan_calls += 1
        self.last_request = request
        return VegetationPlanOutput(
            ok=False,
            algorithm_version="not-ready",
            requested_count=request.count,
            error=ToolErrorInfo(
                code="NOT_READY",
                message="planner arrives at Checkpoint C",
            ),
        )

    async def vegetation_apply(self, plan_id: str, idempotency_key: UUID) -> VegetationApplyOutput:
        self.apply_calls += 1
        return VegetationApplyOutput(
            ok=False,
            plan_id=plan_id,
            operation_id=str(idempotency_key),
            state="PRE_SEND_FAILED",
            error=ToolErrorInfo(
                code="NOT_READY",
                message="apply arrives at Checkpoint C",
            ),
        )


def _plan_arguments() -> dict[str, object]:
    return {
        "count": 1,
        "seed": 0,
        "min_spacing_m": 1.0,
        "max_slope_deg": 30.0,
        "target_layer": "MCP_Preview",
        "palette": [{"prefab": "{0000000000000000}Synthetic/TestBush.et", "weight": 1.0}],
        "scale_min": 1.0,
        "scale_max": 1.0,
    }


def _validation_message(result: CallToolResult) -> str:
    assert result.is_error is True
    assert result.structured_content is None
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


@pytest.mark.asyncio
async def test_exact_safe_tool_surface_annotations_and_instructions() -> None:
    service = FakeService()
    server = create_server(service)

    async with Client(server) as client:
        tools = await client.list_tools()
        by_name = {tool.name: tool for tool in tools.tools}

        assert list(by_name) == [
            "workbench_status",
            "world_context",
            "vegetation_catalog",
            "vegetation_plan",
            "vegetation_apply",
        ]
        assert client.instructions == SERVER_INSTRUCTIONS

        for name in (
            "workbench_status",
            "world_context",
            "vegetation_catalog",
        ):
            annotations = by_name[name].annotations
            assert annotations is not None
            assert annotations.read_only_hint is True
            assert annotations.destructive_hint is False
            assert annotations.idempotent_hint is True
            assert annotations.open_world_hint is False

        plan = by_name["vegetation_plan"]
        assert plan.annotations is not None
        assert plan.annotations.read_only_hint is False
        assert plan.annotations.destructive_hint is False
        assert plan.annotations.idempotent_hint is False
        assert plan.annotations.open_world_hint is False
        assert plan.description and "immutable plan" in plan.description
        assert "exact reviewed plan" in SERVER_INSTRUCTIONS
        assert "original plan ID and UUID" in SERVER_INSTRUCTIONS
        assert "PRE_SEND_FAILED" in SERVER_INSTRUCTIONS

        apply_description = by_name["vegetation_apply"].description
        assert apply_description and "original plan ID and UUID" in apply_description
        apply_annotations = by_name["vegetation_apply"].annotations
        assert apply_annotations is not None
        assert apply_annotations.read_only_hint is False
        assert apply_annotations.destructive_hint is False
        assert apply_annotations.idempotent_hint is False
        assert apply_annotations.open_world_hint is False

        assert all(tool.output_schema is not None for tool in tools.tools)
        assert all(tool.input_schema.get("additionalProperties") is False for tool in tools.tools)


@pytest.mark.asyncio
async def test_structured_output_and_error_flag() -> None:
    server = create_server(FakeService())
    async with Client(server) as client:
        catalog = await client.call_tool("vegetation_catalog", {})
        assert catalog.is_error is False
        assert catalog.structured_content is not None
        assert catalog.structured_content["catalog_hash"] == "0" * 64

        apply = await client.call_tool(
            "vegetation_apply",
            {"plan_id": "a" * 64, "idempotency_key": "00000000-0000-4000-8000-000000000001"},
        )
        assert apply.is_error is True
        assert apply.structured_content is not None
        assert apply.structured_content["error"]["code"] == "NOT_READY"
        assert apply.structured_content["created_count"] == 0
        assert apply.structured_content["matched_count"] == 0


@pytest.mark.asyncio
async def test_apply_output_schema_and_content_separate_creations_from_matches() -> None:
    class ReconcilingService(FakeService):
        async def vegetation_apply(
            self, plan_id: str, idempotency_key: UUID
        ) -> VegetationApplyOutput:
            return VegetationApplyOutput(
                ok=True,
                plan_id=plan_id,
                operation_id=str(idempotency_key),
                state="APPLIED",
                created_count=0,
                matched_count=5,
                reconciled=True,
            )

    async with Client(create_server(ReconcilingService())) as client:
        tools = await client.list_tools()
        apply_tool = next(tool for tool in tools.tools if tool.name == "vegetation_apply")
        assert apply_tool.output_schema is not None
        counts = apply_tool.output_schema["properties"]
        for field in ("created_count", "matched_count"):
            assert counts[field]["type"] == "integer"
            assert counts[field]["minimum"] == 0
            assert counts[field]["maximum"] == 100

        result = await client.call_tool(
            "vegetation_apply",
            {"plan_id": "a" * 64, "idempotency_key": "00000000-0000-4000-8000-000000000001"},
        )

    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["created_count"] == 0
    assert result.structured_content["matched_count"] == 5
    assert result.structured_content["reconciled"] is True
    assert isinstance(result.content[0], TextContent)
    assert json.loads(result.content[0].text) == result.structured_content


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"count": 0}, "count"),
        ({"count": "1"}, "count"),
        ({"count": True}, "count"),
        ({"count": 1.5}, "count"),
        ({"seed": "1"}, "seed"),
        ({"seed": False}, "seed"),
        ({"seed": 1.5}, "seed"),
        ({"min_spacing_m": "1.0"}, "min_spacing_m"),
        ({"palette": [{"prefab": "A", "weight": "1.0"}]}, "palette.0.weight"),
        ({"APIFunc": "EnfusionMCP_VegetationApply"}, "APIFunc"),
        ({"scale_min": 2.0}, "scale_min must be <= scale_max"),
        ({"palette": [{"prefab": "A", "weight": 1.0}] * 2}, "palette prefabs must be unique"),
    ],
)
@pytest.mark.asyncio
async def test_coercive_or_extra_plan_arguments_never_reach_service(
    overrides: dict[str, object],
    reason: str,
) -> None:
    service = FakeService()
    async with Client(create_server(service)) as client:
        result = await client.call_tool("vegetation_plan", _plan_arguments() | overrides)
    assert reason in _validation_message(result)
    assert service.plan_calls == 0


@pytest.mark.asyncio
async def test_integral_json_counts_and_seeds_match_the_input_schema() -> None:
    service = FakeService()
    async with Client(create_server(service)) as client:
        result = await client.call_tool(
            "vegetation_plan", _plan_arguments() | {"count": 1.0, "seed": 4_294_967_295.0}
        )
    assert result.structured_content and result.structured_content["error"]["code"] == "NOT_READY"
    assert service.plan_calls == 1
    assert service.last_request is not None
    assert type(service.last_request.count) is int and service.last_request.count == 1
    assert type(service.last_request.seed) is int and service.last_request.seed == 4_294_967_295


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
@pytest.mark.asyncio
async def test_nonfinite_numbers_are_rejected_before_typed_tool_dispatch(value: float) -> None:
    service = FakeService()
    result = await create_server(service).call_tool(
        "vegetation_plan", _plan_arguments() | {"count": value, "seed": value}
    )
    assert isinstance(result, CallToolResult)
    assert "count" in _validation_message(result)
    assert "seed" in _validation_message(result)
    assert service.plan_calls == 0


@pytest.mark.asyncio
async def test_prebuilt_palette_models_cannot_skip_strict_argument_validation() -> None:
    service = FakeService()
    server = create_server(service)
    valid = PaletteItem(prefab="Synthetic", weight=1.0)
    malformed = valid.model_copy(update={"weight": True})

    result = await server.call_tool("vegetation_plan", _plan_arguments() | {"palette": [malformed]})
    assert isinstance(result, CallToolResult)
    assert "palette.0.weight" in _validation_message(result)
    assert service.plan_calls == 0

    await server.call_tool("vegetation_plan", _plan_arguments() | {"palette": [valid]})
    assert service.plan_calls == 1


@pytest.mark.asyncio
async def test_unknown_tool_is_a_protocol_error() -> None:
    async with Client(create_server(FakeService())) as client:
        with pytest.raises(MCPError) as captured:
            await client.call_tool("missing_tool", {})
    assert captured.value.code == INVALID_PARAMS


@pytest.mark.asyncio
async def test_validation_diagnostics_are_bounded_and_omit_rejected_values() -> None:
    service = FakeService()
    arguments = _plan_arguments() | {f"{index}{'x' * 1000}": "discard-me" for index in range(10)}
    result = await create_server(service).call_tool("vegetation_plan", arguments)
    assert isinstance(result, CallToolResult)
    message = _validation_message(result)
    assert len(message) < 2048
    assert "2 additional argument errors" in message
    assert "discard-me" not in message
    assert service.plan_calls == 0


@pytest.mark.parametrize(
    "idempotency_key",
    [
        "00000000000040008000000000000001",
        "{00000000-0000-4000-8000-000000000001}",
        "00000000-0000-0000-0000-000000000000",
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa".upper(),
    ],
)
@pytest.mark.asyncio
async def test_apply_rejects_noncanonical_or_nil_uuid(idempotency_key: str) -> None:
    service = FakeService()
    async with Client(create_server(service)) as client:
        result = await client.call_tool(
            "vegetation_apply",
            {"plan_id": "a" * 64, "idempotency_key": idempotency_key},
        )
    assert "idempotency_key" in _validation_message(result)
    assert service.apply_calls == 0


@pytest.mark.parametrize("tool_name", ["workbench_status", "world_context"])
@pytest.mark.asyncio
async def test_extra_read_tool_arguments_do_not_reach_service(tool_name: str) -> None:
    service = FakeService()
    async with Client(create_server(service)) as client:
        result = await client.call_tool(tool_name, {"APIFunc": "attacker"})
    assert "APIFunc" in _validation_message(result)
    assert service.status_calls == 0
    assert service.context_calls == 0


@pytest.mark.asyncio
async def test_uuid_v7_is_accepted_without_normalizing_client_spelling() -> None:
    key = "01941f29-7c00-7000-8000-000000000001"
    async with Client(create_server(FakeService())) as client:
        result = await client.call_tool(
            "vegetation_apply",
            {"plan_id": "a" * 64, "idempotency_key": key},
        )
    assert result.is_error is True
    assert result.structured_content is not None
    assert result.structured_content["operation_id"] == key

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from typing import Self, cast
from uuid import UUID

import pytest

from enfusion_mcp.bridge_models import BRIDGE_BUILD_ID, BRIDGE_PROTOCOL_VERSION
from enfusion_mcp.catalog import VegetationCatalog
from enfusion_mcp.config import ServerConfig
from enfusion_mcp.coordinator import CoordinatorError, CoordinatorErrorCode
from enfusion_mcp.ledger import Ledger, OperationState, PlanValidationError, RetirementEvidence
from enfusion_mcp.locking import LockMode, LockTimeoutError, TargetLockManager, TargetScope
from enfusion_mcp.models import CatalogEntry, PaletteItem, VegetationPlanInput
from enfusion_mcp.net_api import JsonValue, NetApiClient
from enfusion_mcp.path_types import ResourceName
from enfusion_mcp.service import SafeRuntimeService

PREFAB = "{0000000000000001}Prefabs/Synthetic/Bush.et"


def _config(
    tmp_path: Path, *, world: str = "$myaddon:world.ent", project_name: str = "project"
) -> ServerConfig:
    prefix = tmp_path / "prefix"
    drive_c = prefix / "drive_c"
    project = drive_c / project_name
    world_file = project / ResourceName(world).relative_path
    world_file.parent.mkdir(parents=True, exist_ok=True)
    world_file.touch()
    (prefix / "dosdevices").mkdir(exist_ok=True)
    drive_link = prefix / "dosdevices/c:"
    if not drive_link.is_symlink():
        drive_link.symlink_to(drive_c)
    return ServerConfig.from_env(
        {
            "ENFUSION_PLATFORM_MODE": "native-linux-proton",
            "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
            "ENFUSION_PROTON_PREFIX": str(prefix),
            "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
            "ENFUSION_WORKBENCH_PORT": "5775",
            "ENFUSION_PROJECT_HOST_PATH": str(project),
            "ENFUSION_PROJECT_ENGINE_PATH": rf"C:\{project_name}",
            "ENFUSION_ALLOWED_WORLD": world,
            "ENFUSION_SAFE_MODE": "1",
            "ENFUSION_STATE_DIR": str(tmp_path / ".state"),
        }
    )


def _catalog(*, create_enabled: bool = True) -> VegetationCatalog:
    return VegetationCatalog(
        version="synthetic-v1",
        entries=(
            CatalogEntry(resource_name=PREFAB, label="Synthetic bush", provenance="unit test"),
        ),
        production_ready=True,
        create_enabled=create_enabled,
    )


class PlanningNetClient:
    def __init__(
        self,
        catalog_hash: str,
        *,
        selection_count: int = 1,
        world: str = "$myaddon:world.ent",
        world_absolute_path: str | None = None,
    ) -> None:
        self.catalog_hash = catalog_hash
        self.selection_count = selection_count
        self.world = world
        relative_world = ResourceName(world).relative_path.replace("/", "\\")
        self.world_absolute_path = world_absolute_path or rf"C:\project\{relative_world}"
        self.context_calls = 0
        self.terrain_calls = 0
        self.last_batch_size = 0
        self.last_terrain_params: Mapping[str, JsonValue] | None = None
        self.omitted_context_field: str | None = None
        self.context_reply_overrides: dict[str, JsonValue] = {}
        self.context_error_code = ""
        self.create_enabled = False
        self.active_layer_locked = False
        self.has_terrain = True
        self.terrain_y = 5.0
        self.terrain_reply_overrides: dict[str, JsonValue] = {}

    @property
    def workbench_address(self) -> tuple[str, int]:
        return ("127.0.0.1", 5775)

    async def call(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
        **_kwargs: object,
    ) -> JsonValue:
        if api_func == "EnfusionMCP_GetContext":
            self.context_calls += 1
            context: dict[str, JsonValue] = {
                "status": "error" if self.context_error_code else "ok",
                "errorCode": self.context_error_code,
                "message": "test",
                "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
                "bridgeBuildId": BRIDGE_BUILD_ID,
                "catalogHash": self.catalog_hash,
                "worldPath": self.world,
                "worldAbsolutePath": self.world_absolute_path,
                "mode": "edit",
                "currentSubscene": 0,
                "currentLayerId": 7,
                "activeLayerPath": "MCP_Preview",
                "activeLayerLocked": self.active_layer_locked,
                "createEnabled": self.create_enabled,
                "terrainBounds": {
                    "minX": 0.0,
                    "minY": -100.0,
                    "minZ": 0.0,
                    "maxX": 100.0,
                    "maxY": 100.0,
                    "maxZ": 100.0,
                },
                "selectionCount": self.selection_count,
                "selectedName": "PlantingArea",
                "selectedClass": "PolylineShapeEntity",
                "polygonCompatible": True,
                "shapeClosed": True,
                "shapePointsWorld": [
                    {"x": 10.0, "y": 0.0, "z": 10.0},
                    {"x": 40.0, "y": 0.0, "z": 10.0},
                    {"x": 40.0, "y": 0.0, "z": 40.0},
                    {"x": 10.0, "y": 0.0, "z": 40.0},
                ],
                **self.context_reply_overrides,
            }
            if self.omitted_context_field is not None:
                del context[self.omitted_context_field]
            return context
        if api_func == "EnfusionMCP_TerrainSample":
            self.terrain_calls += 1
            assert params is not None
            self.last_terrain_params = params
            points = params["points"]
            assert isinstance(points, list)
            self.last_batch_size = len(points)
            results: list[JsonValue] = []
            for point in points:
                assert isinstance(point, dict)
                results.append(
                    {
                        "requestedX": point["x"],
                        "requestedZ": point["z"],
                        "terrainY": self.terrain_y,
                        "normalX": 0.0,
                        "normalY": 1.0,
                        "normalZ": 0.0,
                        "hasTerrain": self.has_terrain,
                    }
                )
            return {
                "status": "ok",
                "errorCode": "",
                "message": "test",
                "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
                "bridgeBuildId": BRIDGE_BUILD_ID,
                "catalogHash": self.catalog_hash,
                "worldPath": self.world,
                "worldAbsolutePath": self.world_absolute_path,
                "subscene": 0,
                "results": results,
                "warnings": [],
                **self.terrain_reply_overrides,
            }
        raise AssertionError(f"unexpected endpoint {api_func}")

    async def call_mutation(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        del api_func, params
        raise AssertionError("planning must not mutate")

    async def call_reconcile(
        self,
        api_func: str,
        params: Mapping[str, JsonValue],
    ) -> JsonValue:
        del api_func, params
        raise AssertionError("planning must not reconcile")


class ApplyingNetClient(PlanningNetClient):
    def __init__(self, catalog_hash: str, *, world_absolute_path: str | None = None) -> None:
        super().__init__(catalog_hash, world_absolute_path=world_absolute_path)
        self.create_enabled = True
        self.mutation_calls = 0
        self.reconcile_calls = 0
        self.reconcile_state = "COMPLETE"
        self.reconcile_error_code: str | None = None
        self.mutation_error: Exception | None = None
        self.mutation_state = "COMPLETE"
        self.mutation_error_code: str | None = None
        self.mutation_created_count: int | None = None

    @staticmethod
    def _operation_response(
        params: Mapping[str, JsonValue],
        *,
        mode: str,
        state: str,
        created_count: int,
        error_code: str | None = None,
    ) -> JsonValue:
        count = params["count"]
        names = params["entityNames"]
        assert isinstance(count, int) and not isinstance(count, bool)
        assert isinstance(names, list)
        complete = state == "COMPLETE"
        none = state == "NONE"
        return {
            "status": "ok" if complete or none else "error",
            "errorCode": "" if complete or none else error_code or state,
            "message": f"fake {state}",
            "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
            "bridgeBuildId": params["bridgeBuildId"],
            "catalogHash": params["catalogHash"],
            "planId": params["planId"],
            "operationId": params["operationId"],
            "mode": mode,
            "state": state,
            "expectedCount": count,
            "matchingCount": count if complete else 0,
            "createdCount": created_count,
            "rollbackVerified": state == "ROLLBACK_VERIFIED",
            "entityNames": names[:created_count],
        }

    async def call_mutation(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        assert api_func == "EnfusionMCP_VegetationApply"
        assert params is not None
        self.mutation_calls += 1
        if self.mutation_error is not None:
            raise self.mutation_error
        count = params["count"]
        assert isinstance(count, int) and not isinstance(count, bool)
        created_count = self.mutation_created_count
        if created_count is None:
            created_count = count if self.mutation_state == "COMPLETE" else 0
        return self._operation_response(
            params,
            mode="create",
            state=self.mutation_state,
            created_count=created_count,
            error_code=self.mutation_error_code,
        )

    async def call_reconcile(
        self,
        api_func: str,
        params: Mapping[str, JsonValue],
    ) -> JsonValue:
        assert api_func == "EnfusionMCP_VegetationApply"
        self.reconcile_calls += 1
        return self._operation_response(
            params,
            mode="reconcile",
            state=self.reconcile_state,
            created_count=0,
            error_code=self.reconcile_error_code,
        )


def _service(  # noqa: PLR0913 - fixture configures project identity and database contention
    tmp_path: Path,
    client: PlanningNetClient,
    catalog: VegetationCatalog,
    *,
    world: str = "$myaddon:world.ent",
    project_name: str = "project",
    busy_timeout_seconds: float = 5.0,
) -> tuple[SafeRuntimeService, Ledger]:
    config = _config(tmp_path, world=world, project_name=project_name)
    ledger = Ledger(
        config.state_dir.path, allowed_root=tmp_path, busy_timeout_seconds=busy_timeout_seconds
    )
    locks = TargetLockManager(config.state_dir.path, allowed_root=tmp_path)
    scope = TargetScope.derive(
        workbench_host=config.workbench_host,
        workbench_port=config.workbench_port,
        project_host_path=config.project_host_path.path,
        project_engine_path=config.project_engine_path.value,
        world=config.allowed_world.value,
    )
    return (
        SafeRuntimeService(
            config,
            cast(NetApiClient, client),
            catalog=catalog,
            ledger=ledger,
            lock_manager=locks,
            target_scope=scope,
        ),
        ledger,
    )


def _request(seed: int = 0) -> VegetationPlanInput:
    return VegetationPlanInput(
        count=5,
        seed=seed,
        min_spacing_m=1.0,
        max_slope_deg=30.0,
        target_layer="MCP_Preview",
        palette=[PaletteItem(prefab=PREFAB, weight=1.0)],
        scale_min=0.8,
        scale_max=1.2,
    )


@pytest.mark.asyncio
async def test_world_context_maps_every_staged_bridge_field(tmp_path: Path) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, _ledger = _service(tmp_path, client, catalog)
    result = await service.world_context()
    assert result.ok is True
    assert result.world_path == "$myaddon:world.ent"
    assert result.mode == "edit"
    assert result.subscene == 0
    assert result.current_layer_id == 7
    assert result.active_layer_path == "MCP_Preview"
    assert result.selection_count == 1
    assert result.selected_name == "PlantingArea"
    assert result.selected_class == "PolylineShapeEntity"
    assert result.polygon_compatible is True
    assert result.shape_closed is True
    assert len(result.shape_points_world) == 4
    assert result.terrain_bounds is not None
    assert result.bridge_protocol_version == BRIDGE_PROTOCOL_VERSION
    assert result.bridge_build_id == BRIDGE_BUILD_ID
    assert result.catalog_hash == catalog.catalog_hash
    assert result.bridge_compatible and result.project_verified and result.catalog_ready
    assert result.bridge_create_enabled is False and result.create_enabled is False
    assert result.active_layer_locked is False and result.plan_blocker is None
    assert "C:" not in result.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "world",
    [
        "$myaddon:world.ent",
        "$another_project:Worlds/Island.ent",
        "{0123456789ABCDEF}Worlds/Terrain.ent",
    ],
)
async def test_context_and_planning_accept_the_configured_world(
    tmp_path: Path,
    world: str,
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash, world=world)
    service, ledger = _service(tmp_path, client, catalog, world=world)

    context = await service.world_context()
    plan = await service.vegetation_plan(_request())

    assert context.ok is True
    assert context.world_path == world
    assert plan.ok is True
    assert plan.plan_id is not None
    assert ledger.count_plans() == 1
    assert client.terrain_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "open_world",
    ["$other:world.ent", "$myaddon:other.ent"],
)
async def test_different_world_is_denied_before_terrain_or_plan_persistence(
    tmp_path: Path,
    open_world: str,
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash, world=open_world)
    service, ledger = _service(tmp_path, client, catalog)

    context = await service.world_context()
    plan = await service.vegetation_plan(_request())

    assert context.ok is False
    assert context.error is not None
    assert context.error.code == "WORLD_NOT_ALLOWED"
    assert plan.ok is False
    assert plan.error is not None
    assert plan.error.code == "WORLD_NOT_ALLOWED"
    assert client.terrain_calls == 0
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_context_and_plan_refuse_world_file_from_duplicate_project(tmp_path: Path) -> None:
    catalog = _catalog()
    observed_path = r"C:\other-copy\world.ent"
    _config(tmp_path, project_name="other-copy")
    client = PlanningNetClient(catalog.catalog_hash, world_absolute_path=observed_path)
    service, ledger = _service(tmp_path, client, catalog)

    context = await service.world_context()
    plan = await service.vegetation_plan(_request())

    assert not context.ok and not plan.ok
    assert context.error is not None and context.error.code == "PROJECT_UNVERIFIED"
    assert plan.error is not None and plan.error.code == "PROJECT_UNVERIFIED"
    assert "other-copy" not in context.model_dump_json()
    assert "other-copy" not in plan.model_dump_json()
    assert client.terrain_calls == ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_duplicate_project_roots_do_not_share_applicable_plans(tmp_path: Path) -> None:
    catalog = _catalog()
    first_client = ApplyingNetClient(catalog.catalog_hash)
    second_client = ApplyingNetClient(
        catalog.catalog_hash, world_absolute_path=r"C:\copy\world.ent"
    )
    first, first_ledger = _service(tmp_path, first_client, catalog)
    second, second_ledger = _service(tmp_path, second_client, catalog, project_name="copy")
    original_plan = await first.vegetation_plan(_request())
    duplicate_plan = await second.vegetation_plan(_request())
    assert original_plan.ok and original_plan.plan_id is not None
    assert duplicate_plan.ok and duplicate_plan.plan_id is not None
    assert original_plan.plan_id != duplicate_plan.plan_id
    assert first_ledger.database_path == second_ledger.database_path
    assert second_ledger.count_plans() == 2
    key = UUID("00000000-0000-4000-8000-000000000001")

    refused = await second.vegetation_apply(original_plan.plan_id, key)

    assert not refused.ok and refused.error is not None
    assert refused.error.code == "INVALID_STORED_PLAN"
    assert first_ledger.get_operation_for_plan(original_plan.plan_id) is None
    assert second_client.context_calls == 1
    assert second_client.mutation_calls == second_client.reconcile_calls == 0

    applied = await first.vegetation_apply(original_plan.plan_id, key)
    assert applied.ok and first_client.mutation_calls == 1

    refused_replay = await second.vegetation_apply(original_plan.plan_id, key)

    assert not refused_replay.ok and refused_replay.error is not None
    assert refused_replay.error.code == "INVALID_STORED_PLAN"
    assert second_client.context_calls == 1
    assert second_client.mutation_calls == second_client.reconcile_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "missing_field", ["worldAbsolutePath", "currentSubscene", "activeLayerLocked"]
)
async def test_incomplete_success_context_is_rejected(tmp_path: Path, missing_field: str) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.omitted_context_field = missing_field
    service, ledger = _service(tmp_path, client, catalog)

    context = await service.world_context()
    plan = await service.vegetation_plan(_request())

    assert not context.ok and context.error is not None and context.error.code == "INVALID_RESPONSE"
    assert not plan.ok and plan.error is not None and plan.error.code == "INVALID_RESPONSE"
    assert "C:" not in context.model_dump_json()
    assert "C:" not in plan.model_dump_json()
    assert client.terrain_calls == ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_locked_active_layer_prevents_sampling_and_plan_persistence(tmp_path: Path) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.active_layer_locked = True
    service, ledger = _service(tmp_path, client, catalog)

    context = await service.world_context()
    assert context.ok and context.active_layer_locked is True
    assert context.plan_blocker is not None and context.plan_blocker.code == "LAYER_LOCKED"
    plan = await service.vegetation_plan(_request())

    assert not plan.ok and plan.error is not None and plan.error.code == "LAYER_LOCKED"
    assert client.terrain_calls == ledger.count_plans() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "error_code"),
    [
        ({"selectionCount": 0}, "INVALID_SELECTION"),
        ({"selectedName": ""}, "SHAPE_UNNAMED"),
        ({"polygonCompatible": False}, "SELECTION_NOT_SHAPE"),
        ({"shapeClosed": False}, "SHAPE_NOT_CLOSED"),
        ({"currentLayerId": -1, "activeLayerPath": ""}, "TARGET_LAYER_NOT_ACTIVE"),
    ],
)
async def test_context_reports_actionable_planning_snapshot_errors(
    tmp_path: Path, override: dict[str, JsonValue], error_code: str
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.context_reply_overrides = override
    service, ledger = _service(tmp_path, client, catalog)

    context = await service.world_context()
    plan = await service.vegetation_plan(_request())

    assert context.ok and context.bridge_compatible and context.project_verified
    assert context.plan_blocker is not None and context.plan_blocker.code == error_code
    assert not plan.ok and plan.error is not None
    assert plan.error.code == error_code and plan.error.message == context.plan_blocker.message
    assert client.terrain_calls == ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_invalid_bridge_error_code_becomes_structured_invalid_response(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.context_error_code = "bad code"
    service, _ledger = _service(tmp_path, client, catalog)
    result = await service.world_context()
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INVALID_RESPONSE"


@pytest.mark.asyncio
async def test_service_plans_with_exactly_one_batched_terrain_call_and_persists(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)

    first = await service.vegetation_plan(_request(seed=0))
    assert first.ok is True
    assert first.plan_id is not None
    assert len(first.placements) == 5
    assert first.review is not None
    assert first.review.world_path == "$myaddon:world.ent"
    assert first.review.selected_name == "PlantingArea"
    assert first.review.selected_class == "PolylineShapeEntity"
    assert first.review.accepted_count == 5 and first.review.prefab_counts == {PREFAB: 5}
    assert first.review.effective_limits.model_dump() == {
        "min_spacing_m": 1.0,
        "max_slope_deg": 30.0,
        "scale_min": 0.8,
        "scale_max": 1.2,
    }
    assert client.context_calls == 1
    assert client.terrain_calls == 1
    assert 1 <= client.last_batch_size <= 1000
    assert client.last_terrain_params is not None
    assert {key: value for key, value in client.last_terrain_params.items() if key != "points"} == {
        "bridgeBuildId": BRIDGE_BUILD_ID,
        "catalogHash": catalog.catalog_hash,
        "worldPath": "$myaddon:world.ent",
        "worldAbsolutePath": r"C:\project\world.ent",
        "subscene": 0,
        "targetLayer": "MCP_Preview",
        "targetLayerId": 7,
        "selectedName": "PlantingArea",
        "selectedClass": "PolylineShapeEntity",
        "shapePointsWorld": [
            {"x": 10.0, "y": 0.0, "z": 10.0},
            {"x": 40.0, "y": 0.0, "z": 10.0},
            {"x": 40.0, "y": 0.0, "z": 40.0},
            {"x": 10.0, "y": 0.0, "z": 40.0},
        ],
    }
    assert "C:" not in first.model_dump_json()
    persisted = ledger.get_plan(first.plan_id)
    assert persisted.state is OperationState.PLANNED

    operation = ledger.bind_operation(
        plan_id=first.plan_id,
        idempotency_key="00000000-0000-4000-8000-000000000001",
    )
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)
    ledger.transition_operation(operation.operation_id, OperationState.APPLIED)

    second = await service.vegetation_plan(_request(seed=0))
    assert second.ok is True
    assert second.plan_id == first.plan_id
    assert second.created_at == first.created_at
    assert second.expires_at == first.expires_at
    assert second.review is not None and second.review.state == "APPLIED"
    assert second.review.eligibility_code == "RECONCILE_ONLY"
    assert second.review.operation_id == operation.operation_id
    assert not second.review.create_eligible
    assert ledger.get_plan(first.plan_id).state is OperationState.APPLIED


@pytest.mark.asyncio
async def test_underfilled_review_gives_actual_count_and_effective_limits(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, _ledger = _service(tmp_path, client, catalog)
    request = _request().model_copy(update={"min_spacing_m": 100.0, "scale_min": 0.8000001})

    plan = await service.vegetation_plan(request)

    assert plan.ok and plan.review is not None
    assert plan.requested_count == 5 and plan.review.accepted_count == len(plan.placements) == 1
    assert plan.review.prefab_counts == {PREFAB: 1}
    assert plan.review.effective_limits.scale_min == 0.800001
    assert plan.review.eligibility_code == "UNDERFILLED_REVIEW" and plan.review.create_eligible
    assert "UNDERFILLED" in plan.warnings


@pytest.mark.asyncio
async def test_repeated_expired_plan_preserves_lifetime_and_blocks_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, _ledger = _service(tmp_path, client, catalog)

    class Yesterday(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            return super().now(tz) - timedelta(days=1)

    with monkeypatch.context() as backdated:
        backdated.setattr("enfusion_mcp.service.datetime", Yesterday)
        first = await service.vegetation_plan(_request())
    repeated = await service.vegetation_plan(_request())

    assert first.ok and repeated.ok and repeated.plan_id is not None
    assert repeated.plan_id == first.plan_id
    assert repeated.created_at == first.created_at and repeated.expires_at == first.expires_at
    assert repeated.review is not None and repeated.review.expired
    assert (
        repeated.review.eligibility_code == "PLAN_EXPIRED" and not repeated.review.create_eligible
    )
    assert "Repeating unchanged inputs preserves the original expiry" in repeated.review.next_action
    assert "such as the seed, then review the new plan" in repeated.review.next_action

    key = UUID("00000000-0000-4000-8000-000000000001")
    refused = await service.vegetation_apply(repeated.plan_id, key)
    assert refused.error is not None and refused.error.code == "PLAN_EXPIRED"
    assert (client.context_calls, client.mutation_calls, client.reconcile_calls) == (2, 0, 0)
    changed = await service.vegetation_plan(_request(seed=1))
    assert changed.ok and changed.plan_id != repeated.plan_id
    assert changed.review is not None and changed.review.create_eligible


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "switched_value", "error_code"),
    [
        ("worldPath", "$myaddon:another.ent", "STALE_WORLD"),
        ("worldAbsolutePath", r"C:\another-project\world.ent", "STALE_PROJECT"),
        ("worldAbsolutePath", "C:/project/world.ent", "STALE_PROJECT"),
        ("subscene", 1, "STALE_WORLD"),
        ("bridgeBuildId", "different-build", "BRIDGE_BUILD_MISMATCH"),
        ("catalogHash", "0" * 64, "CATALOG_MISMATCH"),
    ],
)
async def test_terrain_echoes_do_not_establish_snapshot_identity(
    tmp_path: Path, field: str, switched_value: JsonValue, error_code: str
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.terrain_reply_overrides[field] = switched_value
    client.terrain_y = 37.0
    service, ledger = _service(tmp_path, client, catalog)

    result = await service.vegetation_plan(_request())

    assert not result.ok and result.plan_id is None
    assert result.error is not None and result.error.code == error_code
    assert "C:" not in result.model_dump_json()
    assert client.terrain_calls == 1
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_service_returns_ledger_error_when_plan_cannot_be_persisted(tmp_path: Path) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog, busy_timeout_seconds=0.01)

    with closing(sqlite3.connect(ledger.database_path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        failed = await service.vegetation_plan(_request())

    assert not failed.ok and failed.plan_id is None
    assert failed.error is not None and failed.error.code == "LEDGER_ERROR"
    assert not failed.error.retryable and not failed.error.unknown_outcome
    assert ledger.count_plans() == 0
    assert client.terrain_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["prepare", "store"])
async def test_planning_worker_yields_loop_and_holds_target_lock_through_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    loop = asyncio.get_running_loop()
    main_thread = threading.get_ident()
    entered = asyncio.Event()
    proceed = threading.Event()
    target, method = (
        (service, "_prepare_terrain_request") if phase == "prepare" else (ledger, "store_plan")
    )
    original: Callable[..., object] = getattr(target, method)

    def blocked_worker(*args: object, **kwargs: object) -> object:
        loop.call_soon_threadsafe(entered.set)
        assert threading.get_ident() != main_thread
        assert proceed.wait(timeout=5.0), "test did not release the planning worker"
        return original(*args, **kwargs)

    monkeypatch.setattr(target, method, blocked_worker)
    planning = asyncio.create_task(service.vegetation_plan(_request()))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        context = await asyncio.wait_for(service.world_context(), timeout=2.0)
        assert context.ok and not planning.done()

        planning.cancel()
        await asyncio.sleep(0)
        planning.cancel()
        await asyncio.sleep(0)
        assert not planning.done()
        with pytest.raises(LockTimeoutError):
            async with service._lock_manager.exclusive(service._target_scope, wait_limit=0):
                pytest.fail("exclusive lock released while the planning worker was still active")
    finally:
        proceed.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(planning, timeout=2.0)
    async with service._lock_manager.exclusive(service._target_scope, wait_limit=0):
        assert ledger.count_plans() == (1 if phase == "store" else 0)
    assert client.terrain_calls == (1 if phase == "store" else 0)


@pytest.mark.asyncio
async def test_service_treats_plan_validation_by_ledger_as_storage_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)

    def reject_plan(**_kwargs: object) -> None:
        raise PlanValidationError(f"internal failure: {ledger.database_path}")

    monkeypatch.setattr(ledger, "store_plan", reject_plan)

    failed = await service.vegetation_plan(_request())

    assert not failed.ok and failed.plan_id is None
    assert failed.error is not None and failed.error.code == "LEDGER_ERROR"
    assert str(ledger.database_path) not in failed.error.model_dump_json()


@pytest.mark.asyncio
async def test_invalid_selection_stops_before_terrain_and_persistence(tmp_path: Path) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash, selection_count=0)
    service, ledger = _service(tmp_path, client, catalog)
    result = await service.vegetation_plan(_request())
    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INVALID_SELECTION"
    assert client.context_calls == 1
    assert client.terrain_calls == 0
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("updates", "error_code"),
    [
        (
            {"palette": [{"prefab": "{0000000000000099}NotAllowlisted.et", "weight": 1.0}]},
            "PREFAB_NOT_ALLOWED",
        ),
        ({"palette": [{"prefab": PREFAB, "weight": 1e-12}]}, "INVALID_PALETTE_WEIGHT"),
        ({"min_spacing_m": 1e-12}, "INVALID_SPACING"),
        ({"scale_min": 1e-12, "scale_max": 1e-12}, "INVALID_SCALE"),
        ({"max_slope_deg": 89.999999999}, "INVALID_SLOPE"),
    ],
)
async def test_planner_semantic_input_errors_never_request_context(
    tmp_path: Path, updates: dict[str, object], error_code: str
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    fields = _request().model_dump()
    fields.update(updates)
    request = VegetationPlanInput.model_validate(fields)

    result = await service.vegetation_plan(request)

    assert not result.ok
    assert result.error is not None and result.error.code == error_code
    assert client.context_calls == client.terrain_calls == 0
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "updates",
    [
        {"count": 101},
        {"seed": -1},
        {"palette": []},
        {"scale_min": float("nan")},
        {"target_layer": ["MCP_Preview"]},
    ],
)
async def test_direct_service_revalidates_unchecked_model_copies(
    tmp_path: Path, updates: dict[str, object]
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    unchecked = _request().model_copy(update=updates)

    result = await service.vegetation_plan(unchecked)

    assert not result.ok
    assert result.error is not None and result.error.code == "INVALID_REQUEST"
    assert client.context_calls == client.terrain_calls == 0
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_direct_service_revalidates_mutated_nested_palette(tmp_path: Path) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    request = _request()
    request.palette.append(request.palette[0])

    result = await service.vegetation_plan(request)

    assert not result.ok
    assert result.error is not None and result.error.code == "INVALID_REQUEST"
    assert client.context_calls == client.terrain_calls == 0
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_zero_placements_preserves_underfilled_stats_without_storing_a_plan(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = PlanningNetClient(catalog.catalog_hash)
    client.has_terrain = False
    service, ledger = _service(tmp_path, client, catalog)

    result = await service.vegetation_plan(_request())

    assert not result.ok
    assert result.plan_id is None and result.placements == []
    assert result.error is not None and result.error.code == "NO_VALID_PLACEMENTS"
    assert result.warnings == ["UNDERFILLED"]
    assert result.rejection_stats["no_terrain"] == client.last_batch_size == 64
    assert result.rejection_stats["accepted"] == 0
    assert result.rejection_stats["candidate_attempts"] >= 64
    assert ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_service_apply_is_create_once_then_reconcile_only_and_marks_undo(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, _ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.ok and planned.plan_id is not None
    key = "00000000-0000-4000-8000-000000000001"

    first = await service.vegetation_apply(planned.plan_id, UUID(key))
    assert first.ok is True
    assert first.state == "APPLIED"
    assert first.operation_id == key
    assert first.reconciled is False
    assert (first.created_count, first.matched_count) == (5, 5)
    assert client.mutation_calls == 1

    repeated = await service.vegetation_apply(planned.plan_id, UUID(key))
    assert repeated.ok is True
    assert repeated.reconciled is True
    assert (repeated.created_count, repeated.matched_count) == (0, 5)
    assert client.mutation_calls == 1
    assert client.reconcile_calls == 1

    conflicting = await service.vegetation_apply(
        planned.plan_id,
        UUID("00000000-0000-4000-8000-000000000002"),
    )
    assert conflicting.ok is False
    assert conflicting.error is not None
    assert conflicting.error.code == "OPERATION_CONFLICT"
    assert client.mutation_calls == 1

    client.reconcile_state = "NONE"
    undone = await service.vegetation_apply(planned.plan_id, UUID(key))
    assert undone.ok is False
    assert undone.state == "UNDONE"
    assert undone.error is not None
    assert undone.error.code == "UNDONE"
    assert undone.error.unknown_outcome is False
    assert (undone.created_count, undone.matched_count) == (0, 0)
    assert client.mutation_calls == 1
    undid_plan = await service.vegetation_plan(_request())
    assert undid_plan.review is not None and undid_plan.review.state == "UNDONE"
    assert undid_plan.plan_id == planned.plan_id
    assert undid_plan.expires_at == planned.expires_at and not undid_plan.review.create_eligible
    guidance = undid_plan.review.next_action
    assert "Repeating unchanged inputs returns the same undone plan" in guidance
    assert "such as the seed, then review the new plan" in undid_plan.review.next_action


@pytest.mark.asyncio
async def test_verified_rollback_review_requires_resolving_create_failure(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.mutation_state = "ROLLBACK_VERIFIED"
    client.mutation_error_code = "CREATE_FAILED"
    client.mutation_created_count = 1
    service, _ledger = _service(tmp_path, client, catalog)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")
    failed = await service.vegetation_apply(plan.plan_id, key)
    assert failed.state == "ROLLBACK_VERIFIED"

    repeated = await service.vegetation_plan(_request())

    assert repeated.plan_id == plan.plan_id and repeated.review is not None
    assert repeated.review.state == "ROLLBACK_VERIFIED" and not repeated.review.create_eligible
    assert "Resolve the cause of the failed create" in repeated.review.next_action
    assert "such as the seed, then review the new plan" in repeated.review.next_action
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)


@pytest.mark.asyncio
async def test_unready_catalog_rejects_plan_and_apply_before_bridge_io(tmp_path: Path) -> None:
    catalog = VegetationCatalog(version="unverified", entries=(), production_ready=False)
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    key = UUID("00000000-0000-4000-8000-000000000001")

    plan = await service.vegetation_plan(_request())
    apply = await service.vegetation_apply("a" * 64, key)

    assert plan.error is not None and plan.error.code == "CATALOG_NOT_READY"
    assert apply.error is not None and apply.error.code == "CATALOG_NOT_READY"
    assert client.context_calls == client.terrain_calls == 0
    assert client.mutation_calls == client.reconcile_calls == ledger.count_plans() == 0


@pytest.mark.asyncio
async def test_read_only_build_plans_but_cannot_create_and_can_reconcile(tmp_path: Path) -> None:
    enabled_catalog = _catalog()
    enabled_client = ApplyingNetClient(enabled_catalog.catalog_hash)
    enabled, _ = _service(tmp_path, enabled_client, enabled_catalog)
    existing_plan = await enabled.vegetation_plan(_request())
    assert existing_plan.ok and existing_plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")
    assert (await enabled.vegetation_apply(existing_plan.plan_id, key)).ok

    catalog = _catalog(create_enabled=False)
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    context = await service.world_context()
    plan = await service.vegetation_plan(_request(seed=1))
    assert context.ok and context.catalog_ready and context.bridge_create_enabled
    assert context.create_enabled is False
    assert plan.ok and plan.plan_id is not None and plan.review is not None
    assert plan.review.eligibility_code == "CREATE_DISABLED" and not plan.review.create_eligible

    a_new_key = UUID("00000000-0000-4000-8000-000000000002")
    refused = await service.vegetation_apply(plan.plan_id, a_new_key)
    refused_conflict = await service.vegetation_apply(existing_plan.plan_id, a_new_key)

    assert refused.error is not None and refused.error.code == "CREATE_DISABLED"
    assert refused_conflict.error is not None and refused_conflict.error.code == "CREATE_DISABLED"
    assert (client.context_calls, client.mutation_calls, client.reconcile_calls) == (2, 0, 0)
    assert ledger.get_operation_for_plan(plan.plan_id) is None

    recovered = await service.vegetation_apply(existing_plan.plan_id, key)

    assert recovered.ok and recovered.reconciled and recovered.operation_id == str(key)
    assert (client.context_calls, client.mutation_calls, client.reconcile_calls) == (2, 0, 1)


@pytest.mark.asyncio
async def test_bridge_create_gate_preserves_review_but_rejects_apply(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.create_enabled = False
    service, ledger = _service(tmp_path, client, catalog)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None and plan.review is not None
    assert not plan.review.create_eligible and plan.review.eligibility_code == "CREATE_DISABLED"

    key = UUID("00000000-0000-4000-8000-000000000001")
    refused = await service.vegetation_apply(plan.plan_id, key)

    assert refused.error is not None and refused.error.code == "STALE_CONTEXT"
    assert client.mutation_calls == client.reconcile_calls == 0
    assert ledger.get_operation_for_plan(plan.plan_id) is None


@pytest.mark.asyncio
async def test_service_preserves_proven_handler_rejection_code(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.mutation_state = "REJECTED"
    client.mutation_error_code = "LAYER_NOT_FOUND"
    service, _ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.ok and planned.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")

    result = await service.vegetation_apply(planned.plan_id, key)

    assert result.ok is False
    assert result.state == "PRE_SEND_FAILED"
    assert result.error is not None
    assert result.error.code == "LAYER_NOT_FOUND"
    assert result.error.unknown_outcome is False
    assert (result.created_count, result.matched_count) == (0, 0)

    review = (await service.vegetation_plan(_request())).review
    assert review is not None and review.eligibility_code == "SAME_KEY_ONLY"
    assert review.operation_id == str(key) and review.create_eligible

    retried = await service.vegetation_apply(planned.plan_id, key)

    assert not retried.ok and retried.state == "PRE_SEND_FAILED"
    assert retried.error is not None and retried.error.code == "LAYER_NOT_FOUND"
    assert retried.error.unknown_outcome is False
    assert (client.mutation_calls, client.reconcile_calls) == (2, 0)


@pytest.mark.asyncio
async def test_service_fences_ambiguous_rejection_and_reconciles_same_key(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.mutation_state = "REJECTED"
    client.mutation_error_code = "UNKNOWN_OUTCOME"
    client.reconcile_state = "NONE"
    service, ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.ok and planned.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")

    first = await service.vegetation_apply(planned.plan_id, key)

    operation = ledger.get_operation(str(key))
    assert operation.state is OperationState.UNKNOWN
    assert not first.ok and first.state == "UNKNOWN"
    assert first.error is not None and first.error.unknown_outcome is True
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)

    other_plan = await service.vegetation_plan(_request(seed=1))
    assert other_plan.ok and other_plan.plan_id is not None
    assert other_plan.plan_id != planned.plan_id
    assert other_plan.review is not None and not other_plan.review.create_eligible
    assert other_plan.review.eligibility_code == "TARGET_OPERATION_UNRESOLVED"
    assert other_plan.review.operation_id is None
    blocked = await service.vegetation_apply(
        other_plan.plan_id, UUID("00000000-0000-4000-8000-000000000002")
    )

    assert not blocked.ok
    assert blocked.error is not None and blocked.error.code == "TARGET_OPERATION_UNRESOLVED"
    assert blocked.error.unknown_outcome is True
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)

    repeated = await service.vegetation_apply(planned.plan_id, key)

    assert not repeated.ok and repeated.reconciled and repeated.state == "UNKNOWN"
    assert repeated.error is not None and repeated.error.unknown_outcome is True
    assert ledger.get_operation(str(key)).state is OperationState.UNKNOWN
    assert (client.mutation_calls, client.reconcile_calls) == (1, 1)

    review = (await service.vegetation_plan(_request())).review
    assert review is not None and review.eligibility_code == "RECONCILE_ONLY"
    assert review.state == "UNKNOWN" and review.operation_id == str(key)
    assert not review.retired and not review.create_eligible


@pytest.mark.asyncio
async def test_retired_plan_retains_binding_and_lifetime_in_review(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.mutation_error = TimeoutError("lost fake reply")
    service, ledger = _service(tmp_path, client, catalog)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")
    assert (await service.vegetation_apply(plan.plan_id, key)).state == "UNKNOWN"
    inspection = ledger.inspect_operation(plan_id=plan.plan_id)
    assert inspection.events
    scope = service._target_scope
    evidence = RetirementEvidence(
        target_scope_digest=scope.digest,
        operator="synthetic operator",
        reviewed_by="synthetic reviewer",
        backup_reference="test-only backup",
        clients_quiesced_reference="test-only client check",
        queued_actions_excluded_reference="test-only queue check",
        verified_project_state_reference="test-only restored state",
        decision_reference="test-only disposition",
    )
    with service._lock_manager.sync_lock(scope, LockMode.EXCLUSIVE) as lock:
        ledger.retire_operation(
            plan_id=plan.plan_id,
            operation_id=str(key),
            target_scope=scope,
            expected_state=OperationState.UNKNOWN,
            expected_event_id=inspection.events[-1].event_id,
            evidence=evidence,
            target_lock=lock,
        )

    repeated = await service.vegetation_plan(_request())

    assert repeated.ok and repeated.plan_id == plan.plan_id
    assert repeated.expires_at == plan.expires_at and repeated.created_at == plan.created_at
    assert repeated.review is not None and repeated.review.state == "UNKNOWN"
    assert repeated.review.operation_id == str(key) and repeated.review.retired
    assert repeated.review.eligibility_code == "OPERATION_RETIRED"
    assert not repeated.review.create_eligible
    assert "test-only" not in repeated.model_dump_json()
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)


@pytest.mark.asyncio
async def test_service_marks_coordinator_unknown_outcome_in_structured_error(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, _ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.ok and planned.plan_id is not None
    client.mutation_error = TimeoutError("lost after fake mutation")

    result = await service.vegetation_apply(
        planned.plan_id,
        UUID("00000000-0000-4000-8000-000000000003"),
    )

    assert result.ok is False
    assert result.state == "UNKNOWN"
    assert result.error is not None
    assert result.error.code == "UNKNOWN_OUTCOME"
    assert result.error.unknown_outcome is True


@pytest.mark.asyncio
async def test_service_ledger_failure_before_send_preserves_request_ids(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog, busy_timeout_seconds=0.01)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")

    with closing(sqlite3.connect(ledger.database_path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        failed = await service.vegetation_apply(plan.plan_id, key)

    assert not failed.ok and failed.state == "PRE_SEND_FAILED"
    assert failed.plan_id == plan.plan_id and failed.operation_id == str(key)
    assert failed.error is not None and failed.error.code == "LEDGER_ERROR"
    assert not failed.error.retryable and not failed.error.unknown_outcome
    assert ledger.get_operation_for_plan(plan.plan_id) is None
    assert (client.mutation_calls, client.reconcile_calls) == (0, 0)


@pytest.mark.asyncio
async def test_service_ledger_unavailable_has_conservative_apply_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")

    def deny_binding_read(_plan_id: str) -> None:
        raise PermissionError(f"permission denied: {ledger.database_path}")

    monkeypatch.setattr(ledger, "get_operation_for_plan", deny_binding_read)

    failed = await service.vegetation_apply(plan.plan_id, key)

    assert not failed.ok and failed.state == "UNKNOWN"
    assert failed.plan_id == plan.plan_id and failed.operation_id == str(key)
    assert failed.error is not None and failed.error.code == "LEDGER_ERROR"
    assert not failed.error.retryable and failed.error.unknown_outcome
    assert failed.error.details == {"state_subject": "ledger_unavailable"}
    assert str(ledger.database_path) not in failed.error.model_dump_json()
    assert (client.mutation_calls, client.reconcile_calls) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True], ids=["completed", "cancelled"])
async def test_service_ledger_failure_after_send_preserves_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel: bool
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog, busy_timeout_seconds=0.01)
    plan = await service.vegetation_plan(_request())
    assert plan.ok and plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")
    original_mutation = client.call_mutation

    with closing(sqlite3.connect(ledger.database_path)) as writer:

        async def hold_write_lock_after_send(
            api_func: str, params: Mapping[str, JsonValue] | None = None
        ) -> JsonValue:
            response = await original_mutation(api_func, params)
            assert ledger.get_operation(str(key)).state is OperationState.SENDING
            writer.execute("BEGIN IMMEDIATE")
            if cancel:
                task = asyncio.current_task()
                assert task is not None
                task.cancel()
                await asyncio.sleep(0)
            return response

        monkeypatch.setattr(client, "call_mutation", hold_write_lock_after_send)
        apply = asyncio.create_task(service.vegetation_apply(plan.plan_id, key))
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await apply
        else:
            failed = await apply
            assert not failed.ok and failed.state == "SENDING"
            assert failed.plan_id == plan.plan_id and failed.operation_id == str(key)
            assert failed.error is not None and failed.error.code == "LEDGER_ERROR"
            assert not failed.error.retryable and failed.error.unknown_outcome
            assert (failed.created_count, failed.matched_count) == (0, 0)

    assert ledger.get_operation(str(key)).state is OperationState.SENDING
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)

    recovered = await service.vegetation_apply(plan.plan_id, key)

    assert recovered.ok and recovered.reconciled and recovered.state == "APPLIED"
    assert recovered.plan_id == plan.plan_id and recovered.operation_id == str(key)
    assert (recovered.created_count, recovered.matched_count) == (0, 5)
    assert ledger.get_operation(str(key)).state is OperationState.APPLIED
    assert (client.mutation_calls, client.reconcile_calls) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("recorded_state", [OperationState.APPLIED, OperationState.UNKNOWN])
async def test_service_preserves_editor_busy_reconciliation_rejection(
    tmp_path: Path, recorded_state: OperationState
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    if recorded_state is OperationState.UNKNOWN:
        client.mutation_error = TimeoutError("lost after fake mutation")
    service, ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.ok and planned.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")
    first = await service.vegetation_apply(planned.plan_id, key)
    assert first.state == recorded_state.value
    events = ledger.operation_events(str(key))

    client.reconcile_state = "REJECTED"
    client.reconcile_error_code = "EDITOR_BUSY"
    repeated = await service.vegetation_apply(planned.plan_id, key)

    assert not repeated.ok and repeated.reconciled and repeated.state == recorded_state.value
    assert repeated.error is not None and repeated.error.code == "EDITOR_BUSY"
    assert repeated.error.unknown_outcome is (recorded_state is OperationState.UNKNOWN)
    assert (repeated.created_count, repeated.matched_count) == (0, 0)
    assert ledger.get_operation(str(key)).state is recorded_state
    assert ledger.operation_events(str(key)) == events
    assert (client.mutation_calls, client.reconcile_calls) == (1, 1)


@pytest.mark.asyncio
async def test_service_preserves_rollback_failed_uncertainty(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    client.mutation_state = client.mutation_error_code = "ROLLBACK_FAILED"
    client.mutation_created_count = 1
    client.reconcile_state = "NONE"
    service, ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    other_plan = await service.vegetation_plan(_request(seed=1))
    assert planned.ok and planned.plan_id is not None
    assert other_plan.ok and other_plan.plan_id is not None
    key = UUID("00000000-0000-4000-8000-000000000001")

    first = await service.vegetation_apply(planned.plan_id, key)

    assert not first.ok and first.state == "ROLLBACK_FAILED"
    assert first.error is not None and first.error.code == "ROLLBACK_FAILED"
    assert first.error.unknown_outcome is True
    assert (first.created_count, first.matched_count) == (1, 0)

    blocked = await service.vegetation_apply(
        other_plan.plan_id, UUID("00000000-0000-4000-8000-000000000002")
    )

    assert not blocked.ok
    assert blocked.error is not None and blocked.error.code == "TARGET_OPERATION_UNRESOLVED"
    assert blocked.error.unknown_outcome is True
    assert (client.mutation_calls, client.reconcile_calls) == (1, 0)

    repeated = await service.vegetation_apply(planned.plan_id, key)

    assert not repeated.ok and repeated.reconciled and repeated.state == "ROLLBACK_FAILED"
    assert repeated.error is not None and repeated.error.code == "ROLLBACK_FAILED"
    assert repeated.error.unknown_outcome is True
    assert (repeated.created_count, repeated.matched_count) == (0, 0)
    assert ledger.get_operation(str(key)).state is OperationState.ROLLBACK_FAILED
    assert (client.mutation_calls, client.reconcile_calls) == (1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("recorded_state", "unknown"),
    [
        (OperationState.SENDING, True),
        (OperationState.UNKNOWN, True),
        (OperationState.APPLIED, False),
        (OperationState.ROLLBACK_FAILED, True),
    ],
)
async def test_coordinator_error_preserves_existing_binding_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recorded_state: OperationState,
    unknown: bool,
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.plan_id is not None
    key = "00000000-0000-4000-8000-000000000004"
    operation = ledger.bind_operation(plan_id=planned.plan_id, idempotency_key=key)
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)
    if recorded_state is not OperationState.SENDING:
        ledger.transition_operation(operation.operation_id, recorded_state)

    async def fail_before_result(*_args: object) -> None:
        raise CoordinatorError(CoordinatorErrorCode.LOCK_FAILED, "injected lock failure")

    monkeypatch.setattr(service._coordinator, "apply", fail_before_result)

    result = await service.vegetation_apply(planned.plan_id, UUID(key))

    assert not result.ok
    assert result.state == recorded_state.value
    assert result.plan_id == planned.plan_id and result.operation_id == key
    assert result.error is not None
    assert result.error.code == "LOCK_FAILED"
    assert result.error.unknown_outcome is unknown
    assert result.error.details["state_subject"] == "requested_operation"
    assert result.error.details["existing_state"] == recorded_state.value
    assert client.mutation_calls == client.reconcile_calls == 0


@pytest.mark.asyncio
async def test_new_key_conflict_reports_blocked_unknown_operation_without_mixing_ids(
    tmp_path: Path,
) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    planned = await service.vegetation_plan(_request())
    assert planned.plan_id is not None
    old_key = "00000000-0000-4000-8000-000000000005"
    new_key = "00000000-0000-4000-8000-000000000006"
    operation = ledger.bind_operation(plan_id=planned.plan_id, idempotency_key=old_key)
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)
    ledger.transition_operation(operation.operation_id, OperationState.UNKNOWN)

    result = await service.vegetation_apply(planned.plan_id, UUID(new_key))

    assert not result.ok
    assert result.plan_id == planned.plan_id and result.operation_id == new_key
    assert result.state == "PRE_SEND_FAILED"
    assert result.error is not None and result.error.code == "OPERATION_CONFLICT"
    assert result.error.unknown_outcome is True
    assert result.error.details == {
        "state_subject": "requested_invocation",
        "existing_plan_id": planned.plan_id,
        "existing_operation_id": old_key,
        "existing_state": "UNKNOWN",
    }
    assert client.mutation_calls == client.reconcile_calls == 0


@pytest.mark.asyncio
async def test_other_plan_unknown_blocker_is_explicit_in_apply_error(tmp_path: Path) -> None:
    catalog = _catalog()
    client = ApplyingNetClient(catalog.catalog_hash)
    service, ledger = _service(tmp_path, client, catalog)
    first = await service.vegetation_plan(_request(seed=0))
    second = await service.vegetation_plan(_request(seed=1))
    assert first.plan_id is not None and second.plan_id is not None
    old_key = "00000000-0000-4000-8000-000000000007"
    new_key = "00000000-0000-4000-8000-000000000008"
    operation = ledger.bind_operation(plan_id=first.plan_id, idempotency_key=old_key)
    ledger.transition_operation(operation.operation_id, OperationState.SENDING)
    ledger.transition_operation(operation.operation_id, OperationState.UNKNOWN)

    result = await service.vegetation_apply(second.plan_id, UUID(new_key))

    assert not result.ok
    assert result.plan_id == second.plan_id and result.operation_id == new_key
    assert result.state == "PRE_SEND_FAILED"
    assert result.error is not None and result.error.code == "TARGET_OPERATION_UNRESOLVED"
    assert result.error.unknown_outcome is True
    assert result.error.details == {
        "state_subject": "requested_invocation",
        "existing_plan_id": first.plan_id,
        "existing_operation_id": old_key,
        "existing_state": "UNKNOWN",
    }
    assert client.mutation_calls == client.reconcile_calls == 0

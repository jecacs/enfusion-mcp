from __future__ import annotations

import asyncio
import json
import multiprocessing
import os
import threading
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from datetime import UTC, datetime
from multiprocessing.connection import Connection
from pathlib import Path
from typing import ClassVar, cast

import pytest

from enfusion_mcp import coordinator as coordinator_module
from enfusion_mcp.bridge_models import (
    BRIDGE_BUILD_ID,
    BRIDGE_PROTOCOL_VERSION,
    BridgeVegetationApplyRequest,
)
from enfusion_mcp.coordinator import (
    VEGETATION_ENDPOINT,
    ApplyCoordinator,
    BridgeClient,
    CoordinatorError,
    CoordinatorErrorCode,
    ReconciliationClassification,
)
from enfusion_mcp.ledger import (
    InvalidOperationTransitionError,
    Ledger,
    OperationRecord,
    OperationState,
    RetirementEvidence,
)
from enfusion_mcp.locking import LockMode, LockTimeoutError, TargetLockManager, TargetScope
from enfusion_mcp.models import Vec3
from enfusion_mcp.net_api import (
    JsonValue,
    NetApiClient,
    NetApiError,
    NetApiErrorCode,
    NetApiPhase,
    decode_int32_le,
    decode_pascal_string,
    encode_pascal_string,
)
from enfusion_mcp.planner import (
    ALGORITHM_VERSION,
    PLAN_SCHEMA_VERSION,
    ValidatedPolygon,
    validate_polygon,
)

_KEY_ONE = "11111111-1111-4111-8111-111111111111"
_KEY_TWO = "22222222-2222-4222-8222-222222222222"
_CREATED = datetime(2020, 1, 1, tzinfo=UTC)
_EXPIRES = datetime(2100, 1, 1, tzinfo=UTC)
_CATALOG_HASH = "c" * 64
_PROJECT_ENGINE_PATH = r"C:\users\steamuser\Documents\My Games\ExampleMap"
_WORLD_ABSOLUTE_PATH = _PROJECT_ENGINE_PATH + r"\world.ent"
_ALLOWED_PREFABS = frozenset(
    f"{{A{index:015X}}}Prefabs/Vegetation/Bush_{index}.et" for index in range(100)
)
_SHAPE_NAME = "Посадочная Shape"
_SHAPE_CLASS = "ShapeEntity"
_SHAPE_POINTS = (
    Vec3(x=0.0, y=4.0, z=0.0),
    Vec3(x=30.0, y=4.0, z=0.0),
    Vec3(x=30.0, y=4.0, z=30.0),
    Vec3(x=0.0, y=4.0, z=30.0),
)
_POLYGON = validate_polygon(_SHAPE_POINTS)
_CANONICAL_RING = [{"x": point.x, "y": point.y, "z": point.z} for point in _POLYGON.points_world]


def _plan_payload(root: Path, *, seed: int = 0, count: int = 2) -> dict[str, object]:
    placements: list[dict[str, object]] = [
        {
            "index": index,
            "prefab": f"{{A{index:015X}}}Prefabs/Vegetation/Bush_{index}.et",
            "positionUm": {
                "x": 10_000_000 + index * 3_000_000,
                "y": 4_250_000,
                "z": 20_000_000,
            },
            "yawMicrodegrees": 45_000_000 + index * 1_000_000,
            "scalePpm": 900_000 + index * 100_000,
        }
        for index in range(count)
    ]
    return {
        "algorithmVersion": ALGORITHM_VERSION,
        "schemaVersion": PLAN_SCHEMA_VERSION,
        "catalog": {"hash": _CATALOG_HASH, "version": "synthetic-v1"},
        "context": {
            "worldPath": "$myaddon:world.ent",
            "worldAbsolutePath": _WORLD_ABSOLUTE_PATH,
            "targetScopeDigest": _target_scope(root).digest,
            "currentSubscene": 7,
            "currentLayerId": 42,
            "activeLayerPath": "MCP_Preview",
            "mode": "edit",
            "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
            "bridgeBuildId": BRIDGE_BUILD_ID,
        },
        "shape": {
            "name": _SHAPE_NAME,
            "class": _SHAPE_CLASS,
            "hash": _POLYGON.shape_hash,
            "pointsWorldUm": [
                {
                    "x": round(point.x * 1_000_000),
                    "y": round(point.y * 1_000_000),
                    "z": round(point.z * 1_000_000),
                }
                for point in _POLYGON.points_world
            ],
        },
        "targetLayer": "MCP_Preview",
        "constraints": {
            "count": count,
            "minSpacingUm": 2_500_000,
            "maxSlopeMicrodegrees": 28_000_000,
            "scaleMinPpm": 800_000,
            "scaleMaxPpm": 1_200_000,
            "terrainYEpsilonUm": 20_000,
        },
        "quantization": {
            "coordinateMicrometersPerMeter": 1_000_000,
            "angleMicrodegreesPerDegree": 1_000_000,
            "scalePartsPerUnit": 1_000_000,
        },
        "seed": seed,
        "placements": placements,
        "plannerOnlyMetadata": {"rejections": {"slope": 3}},
    }


def _target_scope(
    root: Path,
    *,
    port: int = 5775,
    project_dir: str = "active-project",
) -> TargetScope:
    return TargetScope.derive(
        workbench_host="127.0.0.1",
        workbench_port=port,
        project_host_path=root / project_dir,
        project_engine_path=_PROJECT_ENGINE_PATH,
        world="$myaddon:world.ent",
    )


def _components(
    root: Path, *, port: int = 5775, project_dir: str = "active-project"
) -> tuple[Ledger, TargetLockManager, TargetScope]:
    state_dir = root / "state"
    ledger = Ledger(state_dir, allowed_root=root)
    locks = TargetLockManager(state_dir, allowed_root=root)
    scope = _target_scope(root, port=port, project_dir=project_dir)
    return ledger, locks, scope


def _store_plan(ledger: Ledger, *, seed: int = 0, count: int = 2) -> str:
    return ledger.save_plan(
        _plan_payload(ledger.state_dir.parent, seed=seed, count=count),
        created_at=_CREATED,
        expires_at=_EXPIRES,
    ).plan_id


def _set_plan_field(plan: dict[str, object], path: str, value: object) -> None:
    section, separator, field = path.partition(".")
    if not separator:
        plan[section] = value
        return
    nested = plan.get(section)
    if not isinstance(nested, dict):
        raise TypeError(f"test plan section {section} is not an object")
    nested[field] = value


def _required_string(params: Mapping[str, JsonValue], key: str) -> str:
    value = params[key]
    if not isinstance(value, str):
        raise TypeError(f"{key} is not a string")
    return value


def _required_integer(params: Mapping[str, JsonValue], key: str) -> int:
    value = params[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{key} is not an integer")
    return value


def _context_response() -> dict[str, JsonValue]:
    return {
        "status": "ok",
        "errorCode": "",
        "message": "context",
        "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
        "bridgeBuildId": BRIDGE_BUILD_ID,
        "catalogHash": _CATALOG_HASH,
        "worldPath": "$myaddon:world.ent",
        "worldAbsolutePath": _WORLD_ABSOLUTE_PATH,
        "mode": "edit",
        "currentSubscene": 7,
        "currentLayerId": 42,
        "activeLayerPath": "MCP_Preview",
        "activeLayerLocked": False,
        "createEnabled": True,
        "terrainBounds": {
            "minX": -20.0,
            "minY": -20.0,
            "minZ": -20.0,
            "maxX": 100.0,
            "maxY": 100.0,
            "maxZ": 100.0,
        },
        "selectionCount": 1,
        "selectedName": _SHAPE_NAME,
        "selectedClass": _SHAPE_CLASS,
        "polygonCompatible": True,
        "shapeClosed": True,
        "shapePointsWorld": [{"x": point.x, "y": point.y, "z": point.z} for point in _SHAPE_POINTS],
    }


class ScriptedBridge:
    _ERROR_CODES: ClassVar[dict[str, str]] = {
        "COMPLETE": "",
        "NONE": "",
        "PARTIAL": "PARTIAL_OPERATION",
        "CHANGED": "ENTITY_CONFLICT",
        "ROLLBACK_VERIFIED": "CREATE_FAILED",
        "ROLLBACK_FAILED": "ROLLBACK_FAILED",
        "UNKNOWN": "UNKNOWN_OUTCOME",
        "REJECTED": "LAYER_NOT_FOUND",
    }

    def __init__(self) -> None:
        self.read_calls: list[tuple[str, Mapping[str, JsonValue] | None]] = []
        self.mutation_calls: list[dict[str, JsonValue]] = []
        self.reconcile_calls: list[dict[str, JsonValue]] = []
        self.context_error: Exception | None = None
        self.context_response_override: JsonValue | None = None
        self.mutation_error: Exception | None = None
        self.reconcile_error: Exception | None = None
        self.mutation_state = "COMPLETE"
        self.mutation_error_code: str | None = None
        self.response_bridge_build_id: str | None = None
        self.response_catalog_hash: str | None = None
        self.mutation_created_count: int | None = None
        self.mutation_response_override: JsonValue | None = None
        self.mutation_fields: dict[str, JsonValue] = {}
        self.reconciliation = ReconciliationClassification.COMPLETE
        self.reconcile_fields: dict[str, JsonValue] = {}
        self.delay_seconds = 0.0
        self.active_mutations = 0
        self.maximum_active_mutations = 0
        self.mutation_entered = asyncio.Event()

    async def call(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        self.read_calls.append((api_func, params))
        if api_func != "EnfusionMCP_GetContext":
            raise ValueError(f"unexpected read endpoint: {api_func}")
        if self.context_error is not None:
            raise self.context_error
        if self.context_response_override is not None:
            return self.context_response_override
        return _context_response()

    async def call_mutation(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        assert api_func == VEGETATION_ENDPOINT
        if params is None:
            raise TypeError("coordinator must provide mutation params")
        copied = dict(params)
        self.mutation_calls.append(copied)
        self.active_mutations += 1
        self.maximum_active_mutations = max(self.maximum_active_mutations, self.active_mutations)
        self.mutation_entered.set()
        try:
            if self.delay_seconds:
                await asyncio.sleep(self.delay_seconds)
            if self.mutation_error is not None:
                raise self.mutation_error
            if self.mutation_response_override is not None:
                return self.mutation_response_override
            expected = _required_integer(copied, "count")
            created = self.mutation_created_count
            if created is None:
                created = expected if self.mutation_state == "COMPLETE" else 0
            matching = {"COMPLETE": expected, "PARTIAL": expected - 1}.get(self.mutation_state, 0)
            names_value = copied["entityNames"]
            if not isinstance(names_value, list):
                raise TypeError("entityNames is not an array")
            return {
                "status": "ok" if self.mutation_state == "COMPLETE" else "error",
                "errorCode": self.mutation_error_code or self._ERROR_CODES[self.mutation_state],
                "message": f"scripted {self.mutation_state}",
                "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
                "bridgeBuildId": self.response_bridge_build_id or copied["bridgeBuildId"],
                "catalogHash": self.response_catalog_hash or copied["catalogHash"],
                "state": self.mutation_state,
                "planId": _required_string(copied, "planId"),
                "operationId": _required_string(copied, "operationId"),
                "mode": "create",
                "expectedCount": expected,
                "matchingCount": matching,
                "createdCount": created,
                "rollbackVerified": self.mutation_state == "ROLLBACK_VERIFIED",
                "entityNames": names_value[:created],
                **self.mutation_fields,
            }
        finally:
            self.active_mutations -= 1

    async def call_reconcile(
        self,
        api_func: str,
        params: Mapping[str, JsonValue],
    ) -> JsonValue:
        assert api_func == VEGETATION_ENDPOINT
        copied = dict(params)
        self.reconcile_calls.append(copied)
        if self.reconcile_error is not None:
            raise self.reconcile_error
        expected = _required_integer(copied, "count")
        matched = {
            ReconciliationClassification.COMPLETE: expected,
            ReconciliationClassification.PARTIAL: expected - 1,
            ReconciliationClassification.CHANGED: expected - 1,
            ReconciliationClassification.NONE: 0,
        }[self.reconciliation]
        ok = self.reconciliation in {
            ReconciliationClassification.COMPLETE,
            ReconciliationClassification.NONE,
        }
        return {
            "status": "ok" if ok else "error",
            "errorCode": self._ERROR_CODES[self.reconciliation.value],
            "message": f"scripted {self.reconciliation.value}",
            "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
            "bridgeBuildId": self.response_bridge_build_id or copied["bridgeBuildId"],
            "catalogHash": self.response_catalog_hash or copied["catalogHash"],
            "planId": _required_string(copied, "planId"),
            "operationId": _required_string(copied, "operationId"),
            "mode": "reconcile",
            "state": self.reconciliation.value,
            "expectedCount": expected,
            "matchingCount": matched,
            "createdCount": 0,
            "rollbackVerified": False,
            "entityNames": [],
            **self.reconcile_fields,
        }


def _validate_world_path(value: str) -> None:
    if value.replace("/", "\\") != _WORLD_ABSOLUTE_PATH:
        raise ValueError(f"{value} is outside the synthetic project")


def _coordinator(
    root: Path,
    bridge: BridgeClient,
    *,
    port: int = 5775,
    project_dir: str = "active-project",
) -> tuple[ApplyCoordinator, Ledger]:
    ledger, locks, scope = _components(root, port=port, project_dir=project_dir)
    return (
        ApplyCoordinator(
            ledger=ledger,
            lock_manager=locks,
            target_scope=scope,
            bridge=bridge,
            expected_catalog_hash=_CATALOG_HASH,
            expected_prefabs=_ALLOWED_PREFABS,
            expected_world_path="$myaddon:world.ent",
            validate_observed_world_path=_validate_world_path,
        ),
        ledger,
    )


class ProcessFileBridge:
    def __init__(self, log_path: Path, marker_path: Path, *, delay: float = 0.0) -> None:
        self.log_path = log_path
        self.marker_path = marker_path
        self.delay = delay

    def _log(self, entry: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(f"{entry}\n")

    async def call(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        if api_func != "EnfusionMCP_GetContext" or params is not None:
            raise ValueError("unexpected process bridge read request")
        self._log("context")
        return _context_response()

    async def call_mutation(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        if params is None:
            raise TypeError("missing mutation params")
        self._log("mutation:start")
        if self.delay:
            await asyncio.sleep(self.delay)
        plan_id = _required_string(params, "planId")
        operation_id = _required_string(params, "operationId")
        count = _required_integer(params, "count")
        self.marker_path.write_text(f"{plan_id}\n{operation_id}\n{count}\n", encoding="utf-8")
        self._log("mutation:end")
        names_value = params["entityNames"]
        if not isinstance(names_value, list):
            raise TypeError("entityNames is not an array")
        return {
            "status": "ok",
            "errorCode": "",
            "message": "created",
            "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
            "bridgeBuildId": params["bridgeBuildId"],
            "catalogHash": params["catalogHash"],
            "state": "COMPLETE",
            "planId": plan_id,
            "operationId": operation_id,
            "mode": "create",
            "expectedCount": count,
            "matchingCount": count,
            "createdCount": count,
            "rollbackVerified": False,
            "entityNames": names_value,
        }

    async def call_reconcile(
        self,
        api_func: str,
        params: Mapping[str, JsonValue],
    ) -> JsonValue:
        self._log("reconcile")
        expected = _required_integer(params, "count")
        complete = self.marker_path.exists()
        return {
            "status": "ok",
            "errorCode": "",
            "message": "reconciled",
            "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
            "bridgeBuildId": params["bridgeBuildId"],
            "catalogHash": params["catalogHash"],
            "planId": _required_string(params, "planId"),
            "operationId": _required_string(params, "operationId"),
            "mode": "reconcile",
            "state": "COMPLETE" if complete else "NONE",
            "expectedCount": expected,
            "matchingCount": expected if complete else 0,
            "createdCount": 0,
            "rollbackVerified": False,
            "entityNames": [],
        }


class CrashingProcessBridge(ProcessFileBridge):
    async def call_mutation(
        self,
        api_func: str,
        params: Mapping[str, JsonValue] | None = None,
    ) -> JsonValue:
        if params is None:
            raise TypeError("missing mutation params")
        self._log("mutation:crash")
        plan_id = _required_string(params, "planId")
        operation_id = _required_string(params, "operationId")
        count = _required_integer(params, "count")
        self.marker_path.write_text(f"{plan_id}\n{operation_id}\n{count}\n", encoding="utf-8")
        os._exit(23)


def _process_apply(  # noqa: PLR0913, PLR0917 - multiprocessing target uses primitives
    root_text: str,
    plan_id: str,
    key: str,
    log_text: str,
    marker_text: str,
    connection: Connection,
) -> None:
    root = Path(root_text)
    bridge = ProcessFileBridge(Path(log_text), Path(marker_text), delay=0.15)
    coordinator, _ledger = _coordinator(root, bridge)
    connection.send("ready")
    connection.recv()
    try:
        result = asyncio.run(coordinator.apply(plan_id, key))
    except CoordinatorError as exc:
        connection.send(("error", exc.code.value))
    else:
        connection.send(
            ("result", result.state.value, result.reconciled, result.error_code is None)
        )
    finally:
        connection.close()


def _process_crash_during_apply(
    root_text: str,
    plan_id: str,
    key: str,
    log_text: str,
    marker_text: str,
) -> None:
    root = Path(root_text)
    bridge = CrashingProcessBridge(Path(log_text), Path(marker_text))
    coordinator, _ledger = _coordinator(root, bridge)
    asyncio.run(coordinator.apply(plan_id, key))


async def test_first_apply_uses_exact_trusted_flat_envelope_and_persists_applied(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.ok
    assert result.state is OperationState.APPLIED
    assert result.created_count == 2
    assert result.matched_count == 2
    assert not result.reconciled
    assert bridge.read_calls == [("EnfusionMCP_GetContext", None)]
    assert len(bridge.mutation_calls) == 1
    assert bridge.reconcile_calls == []
    envelope = bridge.mutation_calls[0]
    assert set(envelope) == {
        "mode",
        "planId",
        "operationId",
        "bridgeBuildId",
        "catalogHash",
        "worldPath",
        "worldAbsolutePath",
        "subscene",
        "targetLayer",
        "targetLayerId",
        "selectedName",
        "selectedClass",
        "shapePointsWorld",
        "count",
        "minSpacingM",
        "maxSlopeDeg",
        "scaleMin",
        "scaleMax",
        "terrainYEpsilon",
        "prefabs",
        "entityNames",
        "x",
        "y",
        "z",
        "yaw",
        "scale",
    }
    assert envelope["mode"] == "create"
    assert envelope["planId"] == plan_id
    assert envelope["operationId"] == _KEY_ONE
    assert envelope["operationId"] == ledger.get_operation(_KEY_ONE).idempotency_key
    assert envelope["bridgeBuildId"] == BRIDGE_BUILD_ID
    assert envelope["catalogHash"] == _CATALOG_HASH
    assert envelope["worldPath"] == "$myaddon:world.ent"
    assert envelope["worldAbsolutePath"] == _WORLD_ABSOLUTE_PATH
    assert envelope["subscene"] == 7
    assert envelope["targetLayer"] == "MCP_Preview"
    assert envelope["targetLayerId"] == 42
    assert envelope["selectedName"] == _SHAPE_NAME
    assert envelope["selectedClass"] == _SHAPE_CLASS
    assert envelope["shapePointsWorld"] == _context_response()["shapePointsWorld"]
    assert envelope["count"] == 2
    assert envelope["minSpacingM"] == 2.5
    assert envelope["maxSlopeDeg"] == 28.0
    assert envelope["scaleMin"] == 0.8
    assert envelope["scaleMax"] == 1.2
    assert envelope["terrainYEpsilon"] == 0.02
    assert envelope["x"] == [10.0, 13.0]
    assert envelope["entityNames"] == [
        f"EnfusionMCP_{plan_id}_0",
        f"EnfusionMCP_{plan_id}_1",
    ]
    assert "placements" not in envelope
    assert "plannerOnlyMetadata" not in envelope
    assert (
        BridgeVegetationApplyRequest.model_validate(envelope).model_dump(by_alias=True) == envelope
    )
    assert ledger.get_plan(plan_id).state is OperationState.APPLIED


async def test_lost_mutation_response_becomes_unknown_then_same_key_reconciles_only(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("response lost")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    unknown = await coordinator.apply(plan_id, _KEY_ONE)
    bridge.mutation_error = None
    recovered = await coordinator.apply(plan_id, _KEY_ONE)

    assert unknown.state is OperationState.UNKNOWN
    assert unknown.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert recovered.ok
    assert recovered.reconciled
    assert recovered.classification is ReconciliationClassification.COMPLETE
    assert len(bridge.mutation_calls) == 1
    assert len(bridge.reconcile_calls) == 1
    assert bridge.reconcile_calls[0] == {
        **bridge.mutation_calls[0],
        "mode": "reconcile",
        "shapePointsWorld": _CANONICAL_RING,
    }
    assert ledger.get_operation(_KEY_ONE).state is OperationState.APPLIED


async def test_new_key_for_bound_unknown_plan_conflicts_without_bridge_call(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = ConnectionError("lost")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    await coordinator.apply(plan_id, _KEY_ONE)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_TWO)

    assert captured.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert len(bridge.mutation_calls) == 1
    assert bridge.reconcile_calls == []


async def test_missing_and_expired_plans_fail_before_any_bridge_call(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)

    with pytest.raises(CoordinatorError) as missing:
        await coordinator.apply("a" * 64, _KEY_ONE)
    assert missing.value.code is CoordinatorErrorCode.PLAN_NOT_FOUND

    expired = ledger.save_plan(
        _plan_payload(tmp_path),
        created_at=datetime(2020, 1, 1, tzinfo=UTC),
        expires_at=datetime(2020, 1, 2, tzinfo=UTC),
    )
    with pytest.raises(CoordinatorError) as stale:
        await coordinator.apply(expired.plan_id, _KEY_ONE)
    assert stale.value.code is CoordinatorErrorCode.PLAN_EXPIRED
    assert ledger.get_operation_for_plan(expired.plan_id) is None
    assert bridge.read_calls == []
    assert bridge.mutation_calls == []
    assert bridge.reconcile_calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("selectionCount", 0),
        ("selectedName", "Другая Shape"),
        ("selectedClass", "GenericEntity"),
        ("polygonCompatible", False),
        ("shapeClosed", False),
        ("mode", "game"),
        ("currentSubscene", 8),
        ("currentLayerId", 43),
        ("activeLayerPath", "MCP_Vegetation"),
        ("activeLayerLocked", True),
        ("createEnabled", False),
        ("catalogHash", "d" * 64),
        ("worldPath", "$other:world.ent"),
        ("worldAbsolutePath", r"C:\another-project\world.ent"),
        ("worldAbsolutePath", _WORLD_ABSOLUTE_PATH.replace("\\", "/")),
        ("bridgeProtocolVersion", "old-protocol"),
        ("bridgeBuildId", "old-build"),
    ],
)
async def test_stale_new_apply_context_never_binds_or_mutates(
    tmp_path: Path, field: str, value: JsonValue
) -> None:
    bridge = ScriptedBridge()
    stale_context = _context_response()
    stale_context[field] = value
    bridge.context_response_override = stale_context
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.STALE_CONTEXT
    if field == "worldAbsolutePath":
        assert isinstance(value, str) and value not in str(captured.value)
    assert ledger.get_operation_for_plan(plan_id) is None
    assert bridge.read_calls == [("EnfusionMCP_GetContext", None)]
    assert bridge.mutation_calls == []
    assert bridge.reconcile_calls == []


async def test_changed_shape_world_points_fail_hash_preflight_before_binding(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    stale_context = _context_response()
    stale_context["shapePointsWorld"] = [
        {"x": 0.0, "y": 4.0, "z": 0.0},
        {"x": 30.0, "y": 4.0, "z": 0.0},
        {"x": 31.0, "y": 4.0, "z": 30.0},
        {"x": 0.0, "y": 4.0, "z": 30.0},
    ]
    bridge.context_response_override = stale_context
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.STALE_CONTEXT
    assert "hash changed" in str(captured.value)
    assert ledger.get_operation_for_plan(plan_id) is None
    assert len(bridge.read_calls) == 1
    assert bridge.mutation_calls == []


async def test_create_sends_fresh_binary32_ring_after_canonical_preflight(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    context = _context_response()
    # This nonzero binary32 value and the stored zero share one micrometre bin.
    points = (Vec3(x=2.0**-23, y=4.0, z=0.0), *_SHAPE_POINTS[1:])
    reversed_ring = tuple(reversed(points))
    rotated = (*reversed_ring[1:], reversed_ring[0])
    assert validate_polygon(rotated).shape_hash == _POLYGON.shape_hash
    expected_ring: list[JsonValue] = [
        {"x": point.x, "y": point.y, "z": point.z} for point in rotated
    ]
    context["shapePointsWorld"] = expected_ring
    bridge.context_response_override = context
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    assert (await coordinator.apply(plan_id, _KEY_ONE)).ok

    envelope = bridge.mutation_calls[0]
    assert envelope["shapePointsWorld"] == expected_ring
    assert envelope["x"] == [10.0, 13.0]
    assert envelope["y"] == [4.25, 4.25]
    assert envelope["z"] == [20.0, 20.0]
    assert envelope["yaw"] == [45.0, 46.0]
    assert envelope["scale"] == [0.9, 1.0]
    assert (await coordinator.reconcile(plan_id, _KEY_ONE)).ok
    assert bridge.reconcile_calls[0]["shapePointsWorld"] == _CANONICAL_RING


@pytest.mark.parametrize("failure_kind", ["malformed", "handler_error", "transport"])
async def test_context_preflight_failures_are_typed_and_never_bind(
    tmp_path: Path, failure_kind: str
) -> None:
    bridge = ScriptedBridge()
    if failure_kind == "malformed":
        malformed = _context_response()
        malformed["unexpectedField"] = True
        bridge.context_response_override = malformed
    elif failure_kind == "handler_error":
        rejected = _context_response()
        rejected["status"] = "error"
        rejected["errorCode"] = "EDITOR_BUSY"
        rejected["message"] = "editor busy"
        bridge.context_response_override = rejected
    else:
        bridge.context_error = ConnectionError("read-only context unavailable")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.CONTEXT_PREFLIGHT_FAILED
    assert ledger.get_operation_for_plan(plan_id) is None
    assert len(bridge.read_calls) == 1
    assert bridge.mutation_calls == []
    assert bridge.reconcile_calls == []


async def test_existing_same_key_reconcile_ignores_current_selection_preflight(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("response lost")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    unknown = await coordinator.apply(plan_id, _KEY_ONE)
    assert unknown.state is OperationState.UNKNOWN
    assert len(bridge.read_calls) == 1
    stale_context = _context_response()
    stale_context.update(
        selectionCount=0,
        activeLayerPath="DifferentLayer",
        activeLayerLocked=True,
        createEnabled=False,
    )
    bridge.context_response_override = stale_context
    bridge.mutation_error = None

    reconciled = await coordinator.apply(plan_id, _KEY_ONE)

    assert reconciled.ok
    assert reconciled.reconciled
    assert len(bridge.read_calls) == 1
    assert len(bridge.mutation_calls) == 1
    assert len(bridge.reconcile_calls) == 1


@pytest.mark.parametrize(
    ("classification", "expected_state", "expected_code", "matched_count"),
    [
        (ReconciliationClassification.COMPLETE, OperationState.APPLIED, None, 3),
        (
            ReconciliationClassification.PARTIAL,
            OperationState.PARTIAL,
            CoordinatorErrorCode.PARTIAL_OPERATION,
            2,
        ),
        (
            ReconciliationClassification.CHANGED,
            OperationState.ENTITY_CONFLICT,
            CoordinatorErrorCode.ENTITY_CONFLICT,
            2,
        ),
        (
            ReconciliationClassification.NONE,
            OperationState.UNKNOWN,
            CoordinatorErrorCode.UNKNOWN_OUTCOME,
            0,
        ),
    ],
)
async def test_unknown_operation_reconciliation_classifies_without_second_create(
    tmp_path: Path,
    classification: ReconciliationClassification,
    expected_state: OperationState,
    expected_code: CoordinatorErrorCode | None,
    matched_count: int,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = RuntimeError("fault injection after possible send")
    bridge.reconciliation = classification
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger, count=3)
    await coordinator.apply(plan_id, _KEY_ONE)
    bridge.mutation_error = None

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is expected_state
    assert result.error_code is expected_code
    assert result.reconciled
    assert result.created_count == 0
    assert result.matched_count == matched_count
    assert len(bridge.mutation_calls) == 1
    assert len(bridge.reconcile_calls) == 1


async def test_reconciliation_none_changes_previously_applied_to_undone(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    applied = await coordinator.apply(plan_id, _KEY_ONE)
    assert applied.ok
    bridge.reconciliation = ReconciliationClassification.NONE

    undone = await coordinator.apply(plan_id, _KEY_ONE)

    assert undone.state is OperationState.UNDONE
    assert undone.error_code is CoordinatorErrorCode.UNDONE
    assert undone.reconciled
    assert undone.created_count == undone.matched_count == 0
    assert len(bridge.mutation_calls) == 1
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNDONE


@pytest.mark.parametrize(
    ("bridge_state", "expected_state", "expected_code", "counts"),
    [
        (
            "ROLLBACK_VERIFIED",
            OperationState.ROLLBACK_VERIFIED,
            CoordinatorErrorCode.MUTATION_ROLLED_BACK,
            (1, 0),
        ),
        (
            "ROLLBACK_FAILED",
            OperationState.ROLLBACK_FAILED,
            CoordinatorErrorCode.ROLLBACK_FAILED,
            (1, 0),
        ),
        (
            "PARTIAL",
            OperationState.PARTIAL,
            CoordinatorErrorCode.PARTIAL_OPERATION,
            (0, 1),
        ),
        (
            "CHANGED",
            OperationState.ENTITY_CONFLICT,
            CoordinatorErrorCode.ENTITY_CONFLICT,
            (0, 0),
        ),
        (
            "UNKNOWN",
            OperationState.UNKNOWN,
            CoordinatorErrorCode.UNKNOWN_OUTCOME,
            (0, 0),
        ),
    ],
)
async def test_mutation_report_persists_rollback_and_fault_states(
    tmp_path: Path,
    bridge_state: str,
    expected_state: OperationState,
    expected_code: CoordinatorErrorCode,
    counts: tuple[int, int],
) -> None:
    created_count, matched_count = counts
    bridge = ScriptedBridge()
    bridge.mutation_state = bridge_state
    bridge.mutation_created_count = created_count
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is expected_state
    assert result.error_code is expected_code
    assert result.created_count == (0 if bridge_state == "ROLLBACK_VERIFIED" else created_count)
    assert result.matched_count == matched_count
    assert ledger.get_plan(plan_id).state is expected_state


async def test_proven_handler_rejection_preserves_exact_code_and_same_key_can_retry(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = "REJECTED"
    bridge.mutation_error_code = "LAYER_NOT_FOUND"
    bridge.mutation_created_count = 0
    bridge.mutation_fields["message"] = f"synthetic missing layer in {_WORLD_ABSOLUTE_PATH}"
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    rejected = await coordinator.apply(plan_id, _KEY_ONE)

    assert rejected.state is OperationState.PRE_SEND_FAILED
    assert rejected.error_code == "LAYER_NOT_FOUND"
    assert rejected.message and _WORLD_ABSOLUTE_PATH not in rejected.message
    assert ledger.get_operation(_KEY_ONE).state is OperationState.PRE_SEND_FAILED
    assert ledger.operation_events(_KEY_ONE)[-1] == (
        "SENDING",
        "PRE_SEND_FAILED",
        f"Workbench rejected before editor action: LAYER_NOT_FOUND: "
        f"synthetic missing layer in {_WORLD_ABSOLUTE_PATH}",
    )
    assert len(bridge.mutation_calls) == 1

    bridge.mutation_state = "COMPLETE"
    bridge.mutation_error_code = None
    bridge.mutation_created_count = None
    bridge.mutation_fields.clear()
    applied = await coordinator.apply(plan_id, _KEY_ONE)

    assert applied.ok
    assert applied.state is OperationState.APPLIED
    assert len(bridge.mutation_calls) == 2
    assert bridge.reconcile_calls == []


async def test_rejected_response_claiming_entity_effects_is_unknown(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = "REJECTED"
    bridge.mutation_error_code = "LAYER_NOT_FOUND"
    bridge.mutation_created_count = 1
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN


async def test_create_complete_with_an_existing_batch_reports_only_matches(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_created_count = 0
    coordinator, ledger = _coordinator(tmp_path, bridge)

    result = await coordinator.apply(_store_plan(ledger), _KEY_ONE)

    assert result.ok
    assert result.created_count == 0
    assert result.matched_count == 2
    assert not result.reconciled


async def test_failed_post_commit_verification_preserves_observed_matches(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = "UNKNOWN"
    bridge.mutation_error_code = "POST_COMMIT_VERIFICATION_FAILED"
    bridge.mutation_created_count = 2
    bridge.mutation_fields["matchingCount"] = 1
    coordinator, ledger = _coordinator(tmp_path, bridge)

    result = await coordinator.apply(_store_plan(ledger), _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.created_count == 2
    assert result.matched_count == 1
    assert result.message and result.message.startswith("POST_COMMIT_VERIFICATION_FAILED:")


@pytest.mark.parametrize(
    ("state", "created", "fields"),
    [
        ("COMPLETE", 0, {"entityNames": ["unexpected"]}),
        ("COMPLETE", 1, {}),
        ("COMPLETE", 2, {"matchingCount": 1}),
        ("COMPLETE", 2, {"rollbackVerified": True}),
        ("COMPLETE", 2, {"status": "error", "errorCode": "LAYER_NOT_FOUND"}),
        ("COMPLETE", 2, {"mode": "reconcile"}),
        ("COMPLETE", 2, {"operationId": _KEY_TWO}),
        ("COMPLETE", 2, {"planId": "f" * 64}),
        ("COMPLETE", 2, {"bridgeProtocolVersion": "old-protocol"}),
        ("COMPLETE", 2, {"expectedCount": 3}),
        ("REJECTED", 0, {"errorCode": "UNKNOWN_OUTCOME"}),
        ("REJECTED", 0, {"errorCode": "INVALID_OPERATION_ID"}),
        ("REJECTED", 0, {"errorCode": "UNRECOGNIZED_REJECTION"}),
        ("REJECTED", 0, {"matchingCount": 1}),
        ("PARTIAL", 1, {}),
        ("PARTIAL", 0, {"errorCode": "ENTITY_CONFLICT"}),
        ("CHANGED", 0, {"matchingCount": 2}),
        ("ROLLBACK_VERIFIED", 1, {"errorCode": "ROLLBACK_FAILED"}),
        ("ROLLBACK_VERIFIED", 1, {"rollbackVerified": False}),
        ("ROLLBACK_FAILED", 0, {}),
        ("ROLLBACK_FAILED", 1, {"matchingCount": 1}),
        ("UNKNOWN", 0, {"errorCode": "LAYER_NOT_FOUND"}),
        ("UNKNOWN", 0, {"matchingCount": 1}),
        ("UNKNOWN", 1, {"errorCode": "POST_COMMIT_VERIFICATION_FAILED"}),
        ("UNKNOWN", 2, {"errorCode": "POST_COMMIT_VERIFICATION_FAILED", "matchingCount": 2}),
    ],
)
async def test_inconsistent_mutation_reply_fences_the_target(
    tmp_path: Path, state: str, created: int, fields: dict[str, JsonValue]
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = state
    bridge.mutation_created_count = created
    bridge.mutation_fields = fields
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert result.created_count == result.matched_count == 0
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN
    with pytest.raises(CoordinatorError) as blocked:
        await coordinator.apply(_store_plan(ledger, seed=2), _KEY_TWO)
    assert blocked.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    bridge.reconciliation = ReconciliationClassification.NONE
    assert (await coordinator.apply(plan_id, _KEY_ONE)).state is OperationState.UNKNOWN
    assert len(bridge.mutation_calls) == len(bridge.reconcile_calls) == 1


async def test_create_with_names_out_of_plan_order_is_unknown(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    bridge.mutation_fields["entityNames"] = [
        f"EnfusionMCP_{plan_id}_1",
        f"EnfusionMCP_{plan_id}_0",
    ]

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME


@pytest.mark.parametrize(
    ("state", "rejection"),
    [
        (OperationState.UNKNOWN, "EDITOR_BUSY"),
        (OperationState.UNKNOWN, "PROJECT_UNVERIFIED"),
        (OperationState.ROLLBACK_FAILED, "STALE_WORLD"),
        (OperationState.APPLIED, "LAYER_NOT_FOUND"),
        (OperationState.PLANNED, "EDITOR_BUSY"),
        (OperationState.SENDING, "EDITOR_BUSY"),
    ],
)
async def test_read_only_rejections_keep_reason_and_durable_history(
    tmp_path: Path, state: OperationState, rejection: str
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
    if state is not OperationState.PLANNED:
        ledger.transition_operation(_KEY_ONE, OperationState.SENDING)
        if state is not OperationState.SENDING:
            ledger.transition_operation(_KEY_ONE, state)
    before = ledger.operation_events(_KEY_ONE)
    bridge.reconcile_fields.update(
        status="error",
        errorCode=rejection,
        state="REJECTED",
        matchingCount=0,
        message=f"reason includes {_WORLD_ABSOLUTE_PATH}",
    )

    result = await coordinator.reconcile(plan_id, _KEY_ONE)

    assert result.state is state
    assert result.error_code == rejection
    assert result.message == f"Workbench rejected read-only reconciliation ({rejection})"
    assert result.created_count == result.matched_count == 0
    assert ledger.operation_events(_KEY_ONE) == before
    assert bridge.mutation_calls == []


@pytest.mark.parametrize(
    "fields",
    [
        {"state": "REJECTED", "status": "error", "errorCode": "LAYER_LOCKED", "matchingCount": 0},
        {"state": "REJECTED", "status": "error", "errorCode": "EDITOR_BUSY", "matchingCount": 1},
        {"state": "CHANGED", "status": "error", "errorCode": "PARTIAL_OPERATION"},
        {"state": "CHANGED", "status": "error", "errorCode": "ENTITY_CONFLICT"},
        {"rollbackVerified": True},
        {"expectedCount": 3},
    ],
)
async def test_inconsistent_reconciliation_reply_cannot_clear_unknown(
    tmp_path: Path, fields: dict[str, JsonValue]
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("lost reply")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    assert (await coordinator.apply(plan_id, _KEY_ONE)).state is OperationState.UNKNOWN
    bridge.reconcile_fields = fields
    before = ledger.operation_events(_KEY_ONE)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.BRIDGE_PROTOCOL_ERROR
    assert result.created_count == result.matched_count == 0
    assert ledger.operation_events(_KEY_ONE) == before
    assert len(bridge.mutation_calls) == len(bridge.reconcile_calls) == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("response_bridge_build_id", "old-bridge"),
        ("response_catalog_hash", "d" * 64),
    ],
)
async def test_mutation_response_identity_mismatch_is_unknown(
    tmp_path: Path,
    field: str,
    value: str,
) -> None:
    bridge = ScriptedBridge()
    setattr(bridge, field, value)
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN


@pytest.mark.parametrize("initial_state", ["PARTIAL", "ROLLBACK_FAILED"])
async def test_reconcile_none_cannot_verify_cleanup_after_partial_or_failed_rollback(
    tmp_path: Path, initial_state: str
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = initial_state
    bridge.mutation_created_count = 1 if initial_state == "ROLLBACK_FAILED" else 0
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    first = await coordinator.apply(plan_id, _KEY_ONE)
    assert first.state in {OperationState.PARTIAL, OperationState.ROLLBACK_FAILED}
    bridge.reconciliation = ReconciliationClassification.NONE

    verified = await coordinator.apply(plan_id, _KEY_ONE)

    assert verified.state is first.state
    assert verified.error_code in {
        CoordinatorErrorCode.PARTIAL_OPERATION,
        CoordinatorErrorCode.ROLLBACK_FAILED,
    }
    assert verified.reconciled
    assert len(bridge.mutation_calls) == 1
    assert len(bridge.reconcile_calls) == 1
    other_plan = _store_plan(ledger, seed=2)
    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(other_plan, _KEY_TWO)
    assert captured.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED


@pytest.mark.parametrize(
    "invalid_response",
    [
        None,
        {"state": "APPLIED"},
        {
            "state": "APPLIED",
            "planId": "f" * 64,
            "operationId": _KEY_ONE,
            "createdCount": 2,
        },
        {
            "state": "APPLIED",
            "planId": "placeholder",
            "operationId": _KEY_ONE,
            "createdCount": 1,
        },
    ],
)
async def test_untrustworthy_mutation_response_is_unknown(
    tmp_path: Path, invalid_response: JsonValue
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_response_override = invalid_response
    # None selects the default valid response, so replace it with a non-object.
    if invalid_response is None:
        bridge.mutation_response_override = []
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    if (
        isinstance(bridge.mutation_response_override, dict)
        and bridge.mutation_response_override.get("planId") == "placeholder"
    ):
        bridge.mutation_response_override["planId"] = plan_id

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN


async def test_existing_planned_binding_is_proven_unsent_and_can_create_with_same_key(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    ledger.bind_operation(
        plan_id=plan_id,
        idempotency_key=_KEY_ONE,
        now=datetime(2025, 1, 1, tzinfo=UTC),
    )

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.APPLIED
    assert result.ok
    assert len(bridge.read_calls) == 1
    assert len(bridge.mutation_calls) == 1
    assert bridge.reconcile_calls == []


async def test_proven_pre_send_failure_allows_only_explicit_same_key_create_retry(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = NetApiError(
        NetApiErrorCode.CONNECTION_REFUSED,
        "connection refused before write",
        phase=NetApiPhase.CONNECT,
        send_started=False,
    )
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)

    first = await coordinator.apply(plan_id, _KEY_ONE)

    assert first.state is OperationState.PRE_SEND_FAILED
    assert first.error_code is CoordinatorErrorCode.PRE_SEND_FAILED
    assert ledger.get_operation(_KEY_ONE).state is OperationState.PRE_SEND_FAILED
    from_state, to_state, detail = ledger.operation_events(_KEY_ONE)[-1]
    assert (from_state, to_state) == ("SENDING", "PRE_SEND_FAILED")
    assert detail is not None and detail.startswith("mutation request proven unsent:")
    assert len(bridge.mutation_calls) == 1

    with pytest.raises(CoordinatorError) as conflict:
        await coordinator.apply(plan_id, _KEY_TWO)
    assert conflict.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert len(bridge.mutation_calls) == 1

    bridge.mutation_error = None
    second = await coordinator.apply(plan_id, _KEY_ONE)
    assert second.ok
    assert second.state is OperationState.APPLIED
    assert len(bridge.mutation_calls) == 2
    assert bridge.reconcile_calls == []


async def test_reconciliation_transport_failure_preserves_unknown_state(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("lost mutation response")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    await coordinator.apply(plan_id, _KEY_ONE)
    bridge.reconcile_error = ConnectionError("read-only request failed")

    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.RECONCILIATION_FAILED
    assert result.reconciled
    assert len(bridge.mutation_calls) == 1


async def test_cancellation_after_sending_is_durably_unknown(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.delay_seconds = 30
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    task = asyncio.create_task(coordinator.apply(plan_id, _KEY_ONE))
    await asyncio.wait_for(bridge.mutation_entered.wait(), timeout=2)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN


async def test_real_net_api_cancellation_is_fenced_and_replay_only_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = ScriptedBridge()
    replies.reconciliation = ReconciliationClassification.NONE
    sent = asyncio.Event()
    closed: list[str] = []
    requests: list[str] = []

    class WorkbenchWriter:
        def __init__(self, reader: asyncio.StreamReader) -> None:
            self.reader = reader
            self.payload: dict[str, JsonValue] = {}
            self.request_kind = ""

        def is_closing(self) -> bool:
            return False

        def can_write_eof(self) -> bool:
            return False

        def write(self, data: bytes) -> None:
            _, offset = decode_int32_le(data)
            _, offset = decode_pascal_string(data, offset)
            _, offset = decode_pascal_string(data, offset)
            payload_text, _ = decode_pascal_string(data, offset)
            self.payload = json.loads(payload_text)

        async def drain(self) -> None:
            reply: JsonValue
            if self.payload["APIFunc"] == "EnfusionMCP_GetContext":
                self.request_kind = "context"
                reply = _context_response()
            elif self.payload["mode"] == "create":
                self.request_kind = "create"
                requests.append(self.request_kind)
                sent.set()
                return
            else:
                assert self.payload["mode"] == "reconcile"
                self.request_kind = "reconcile"
                reply = await replies.call_reconcile(VEGETATION_ENDPOINT, self.payload)
            self.reader.feed_data(
                encode_pascal_string("Ok") + encode_pascal_string(json.dumps(reply))
            )
            self.reader.feed_eof()
            requests.append(self.request_kind)

        def close(self) -> None:
            closed.append(self.request_kind)
            self.reader.feed_eof()

        async def wait_closed(self) -> None:
            return None

    async def fake_connect(
        _host: str, _port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader = asyncio.StreamReader()
        return reader, cast(asyncio.StreamWriter, WorkbenchWriter(reader))

    monkeypatch.setattr(asyncio, "open_connection", fake_connect)
    client = NetApiClient("127.0.0.1", 5775)
    coordinator, ledger = _coordinator(tmp_path, client)
    plan_id = _store_plan(ledger)
    invocation = asyncio.create_task(coordinator.apply(plan_id, _KEY_ONE))
    await asyncio.wait_for(sent.wait(), timeout=2)
    invocation.cancel("caller cancelled apply")

    with pytest.raises(asyncio.CancelledError, match="caller cancelled apply"):
        await invocation
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN
    assert "cancelled after durable SENDING" in (ledger.get_operation(_KEY_ONE).detail or "")
    with pytest.raises(CoordinatorError) as fenced:
        await coordinator.apply(_store_plan(ledger, seed=2), _KEY_TWO)
    assert fenced.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    recovered = await coordinator.apply(plan_id, _KEY_ONE)
    assert recovered.reconciled and recovered.state is OperationState.UNKNOWN
    assert requests == closed == ["context", "create", "reconcile"]


async def test_geometry_validation_runs_off_loop_with_caller_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    loop_thread = threading.get_ident()
    caller_context = ContextVar[str]("caller_context")
    validations: list[int] = []

    def validate_off_loop(points: Sequence[Vec3]) -> ValidatedPolygon:
        assert threading.get_ident() != loop_thread
        assert caller_context.get() == "test operation"
        validations.append(len(bridge.read_calls))
        return validate_polygon(points)

    monkeypatch.setattr(coordinator_module, "validate_polygon", validate_off_loop)
    token = caller_context.set("test operation")
    try:
        created = await coordinator.apply(plan_id, _KEY_ONE)
        reconciled = await coordinator.reconcile(plan_id, _KEY_ONE)
    finally:
        caller_context.reset(token)

    assert created.ok and reconciled.ok
    assert validations == [0, 1, 1]  # Stored plan, live preflight, stored plan on reconcile.


async def test_repeated_cancellation_during_claim_holds_lock_and_never_sends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    bridge.reconciliation = ReconciliationClassification.NONE
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    _, independent_locks, scope = _components(tmp_path)
    claim_started = asyncio.Event()
    release_claim = threading.Event()
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    transition = ledger.transition_operation

    def pause_claim(
        operation_id: str,
        to_state: OperationState,
        *,
        expected_state: OperationState,
        target_endpoint: str,
        detail: str | None,
    ) -> OperationRecord:
        assert threading.get_ident() != loop_thread
        updated = transition(
            operation_id,
            to_state,
            expected_state=expected_state,
            target_endpoint=target_endpoint,
            detail=detail,
        )
        if to_state is OperationState.SENDING:
            loop.call_soon_threadsafe(claim_started.set)
            assert release_claim.wait(timeout=5), "test must release the worker"
        return updated

    monkeypatch.setattr(ledger, "transition_operation", pause_claim)
    invocation = asyncio.create_task(coordinator.apply(plan_id, _KEY_ONE))
    try:
        await asyncio.wait_for(claim_started.wait(), timeout=5)
        for reason in ("cancel apply", "cancel again"):
            assert invocation.cancel(reason)
            checkpoint = asyncio.Event()
            loop.call_soon(checkpoint.set)
            await checkpoint.wait()
            assert not invocation.done()
        with pytest.raises(LockTimeoutError):
            async with independent_locks.exclusive(scope, wait_limit=0):
                pytest.fail("endpoint lock escaped the still-running claim")
        assert bridge.mutation_calls == []
    finally:
        release_claim.set()
    with pytest.raises(asyncio.CancelledError, match="cancel apply"):
        await invocation

    assert bridge.mutation_calls == []
    assert ledger.get_operation(_KEY_ONE).state is OperationState.SENDING
    with pytest.raises(CoordinatorError) as fenced:
        await coordinator.apply(_store_plan(ledger, seed=2), _KEY_TWO)
    assert fenced.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    result = await coordinator.apply(plan_id, _KEY_ONE)
    assert result.reconciled and result.state is OperationState.UNKNOWN
    assert bridge.mutation_calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("targetLayer", "default"),
        ("catalog.hash", "not-a-hash"),
        ("constraints.terrainYEpsilonUm", 50_001),
        ("constraints.minSpacingUm", 0),
        ("context.currentSubscene", True),
        ("context.bridgeBuildId", "old-bridge"),
        ("context.targetScopeDigest", "b" * 64),
        ("context.worldAbsolutePath", r"C:\another-project\world.ent"),
        ("schemaVersion", 1),
        ("shape.hash", "d" * 64),
        ("placements", []),
    ],
)
async def test_invalid_stored_plan_never_binds_or_calls_bridge(
    tmp_path: Path, field: str, value: object
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    payload = _plan_payload(tmp_path)
    _set_plan_field(payload, field, value)
    plan = ledger.save_plan(payload, created_at=_CREATED, expires_at=_EXPIRES)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan.plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.INVALID_STORED_PLAN
    if field == "context.worldAbsolutePath":
        assert isinstance(value, str) and value not in str(captured.value)
    assert ledger.get_operation_for_plan(plan.plan_id) is None
    assert bridge.read_calls == []
    assert bridge.mutation_calls == []
    assert bridge.reconcile_calls == []


async def test_stored_prefab_outside_running_exact_catalog_never_reaches_bridge(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    payload = _plan_payload(tmp_path)
    placements = payload["placements"]
    assert isinstance(placements, list)
    first = placements[0]
    assert isinstance(first, dict)
    first["prefab"] = "{FFFFFFFFFFFFFFFF}Prefabs/Vegetation/NotAllowed.et"
    plan = ledger.save_plan(payload, created_at=_CREATED, expires_at=_EXPIRES)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan.plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.INVALID_STORED_PLAN
    assert ledger.get_operation_for_plan(plan.plan_id) is None
    assert bridge.read_calls == []
    assert bridge.mutation_calls == []


@pytest.mark.parametrize(
    ("catalog_hash", "world_path"),
    [("d" * 64, "$myaddon:world.ent"), (_CATALOG_HASH, "$other:world.ent")],
)
async def test_running_server_identity_mismatch_stops_before_binding_or_bridge(
    tmp_path: Path,
    catalog_hash: str,
    world_path: str,
) -> None:
    bridge = ScriptedBridge()
    ledger, locks, scope = _components(tmp_path)
    coordinator = ApplyCoordinator(
        ledger=ledger,
        lock_manager=locks,
        target_scope=scope,
        bridge=bridge,
        expected_catalog_hash=catalog_hash,
        expected_prefabs=_ALLOWED_PREFABS,
        expected_world_path=world_path,
        validate_observed_world_path=_validate_world_path,
    )
    plan_id = _store_plan(ledger)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.INVALID_STORED_PLAN
    assert ledger.get_operation_for_plan(plan_id) is None
    assert bridge.mutation_calls == []
    assert bridge.reconcile_calls == []


async def test_same_world_in_another_project_cannot_create_or_reconcile(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    other_bridge = ScriptedBridge()
    other, _ = _coordinator(tmp_path, other_bridge, project_dir="duplicate-project")
    plan_id = _store_plan(ledger)

    with pytest.raises(CoordinatorError, match="different configured Workbench target") as create:
        await other.apply(plan_id, _KEY_ONE)
    assert create.value.code is CoordinatorErrorCode.INVALID_STORED_PLAN
    assert ledger.get_operation_for_plan(plan_id) is None

    assert (await coordinator.apply(plan_id, _KEY_ONE)).ok
    before = ledger.operation_events(_KEY_ONE)
    for apply_or_reconcile in (other.apply, other.reconcile):
        with pytest.raises(CoordinatorError, match="different configured Workbench target") as poll:
            await apply_or_reconcile(plan_id, _KEY_ONE)
        assert poll.value.code is CoordinatorErrorCode.INVALID_STORED_PLAN
    assert other_bridge.read_calls == []
    assert other_bridge.mutation_calls == other_bridge.reconcile_calls == []
    assert ledger.operation_events(_KEY_ONE) == before


async def test_two_independent_client_coordinators_serialize_mutations(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.delay_seconds = 0.05
    first_coordinator, first_ledger = _coordinator(tmp_path, bridge)
    second_coordinator, second_ledger = _coordinator(tmp_path, bridge)
    first_plan = _store_plan(first_ledger, seed=1)
    second_plan = _store_plan(second_ledger, seed=2)

    results = await asyncio.gather(
        first_coordinator.apply(first_plan, _KEY_ONE),
        second_coordinator.apply(second_plan, _KEY_TWO),
    )

    assert all(result.ok for result in results)
    assert bridge.maximum_active_mutations == 1
    assert len(bridge.mutation_calls) == 2


async def test_net_api_client_satisfies_required_bridge_protocol_without_network(
    tmp_path: Path,
) -> None:
    client = NetApiClient("127.0.0.1", 5775)
    coordinator, ledger = _coordinator(tmp_path, client)
    plan_id = _store_plan(ledger)
    # The explicit call would use the network, which is outside this test.  The
    # construction itself is statically checked against BridgeClient by mypy.
    assert coordinator is not None
    assert plan_id


def test_two_stdio_processes_share_one_create_and_one_reconciliation(tmp_path: Path) -> None:
    ledger, _locks, _scope_value = _components(tmp_path)
    plan_id = _store_plan(ledger)
    log_path = tmp_path / "bridge.log"
    marker_path = tmp_path / "entities.marker"
    context = multiprocessing.get_context("spawn")
    parent_one, child_one = context.Pipe()
    parent_two, child_two = context.Pipe()
    common = (str(tmp_path), plan_id, _KEY_ONE, str(log_path), str(marker_path))
    first = context.Process(target=_process_apply, args=(*common, child_one))
    second = context.Process(target=_process_apply, args=(*common, child_two))
    first.start()
    second.start()
    child_one.close()
    child_two.close()
    assert parent_one.recv() == "ready"
    assert parent_two.recv() == "ready"
    parent_one.send("go")
    parent_two.send("go")
    results = [parent_one.recv(), parent_two.recv()]
    first.join(timeout=10)
    second.join(timeout=10)
    parent_one.close()
    parent_two.close()

    assert first.exitcode == 0
    assert second.exitcode == 0
    assert all(result[0] == "result" and result[1] == "APPLIED" for result in results)
    assert {result[2] for result in results} == {False, True}
    log = log_path.read_text(encoding="utf-8").splitlines()
    assert log.count("mutation:start") == 1
    assert log.count("mutation:end") == 1
    assert log.count("reconcile") == 1
    assert log.count("context") == 1


async def test_process_crash_after_mutation_is_recovered_and_never_resent(
    tmp_path: Path,
) -> None:
    ledger, _locks, _scope_value = _components(tmp_path)
    plan_id = _store_plan(ledger)
    log_path = tmp_path / "crash-bridge.log"
    marker_path = tmp_path / "crash-entities.marker"
    context = multiprocessing.get_context("spawn")
    process = context.Process(
        target=_process_crash_during_apply,
        args=(str(tmp_path), plan_id, _KEY_ONE, str(log_path), str(marker_path)),
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 23

    bridge = ProcessFileBridge(log_path, marker_path)
    restarted, restarted_ledger = _coordinator(tmp_path, bridge)
    assert restarted_ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN

    result = await restarted.apply(plan_id, _KEY_ONE)

    assert result.ok
    assert result.reconciled
    assert result.classification is ReconciliationClassification.COMPLETE
    log = log_path.read_text(encoding="utf-8").splitlines()
    assert log.count("mutation:crash") == 1
    assert log.count("mutation:start") == 0
    assert log.count("reconcile") == 1
    assert log.count("context") == 1


@pytest.mark.parametrize(
    "unresolved_state",
    ["UNKNOWN", "PARTIAL", "ROLLBACK_FAILED", "CHANGED"],
)
async def test_unresolved_target_blocks_other_plan_before_context_or_mutation(
    tmp_path: Path, unresolved_state: str
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = unresolved_state
    bridge.mutation_created_count = 1 if unresolved_state == "ROLLBACK_FAILED" else 0
    coordinator, ledger = _coordinator(tmp_path, bridge)
    first_plan = _store_plan(ledger, seed=1)
    second_plan = _store_plan(ledger, seed=2)
    await coordinator.apply(first_plan, _KEY_ONE)
    read_count = len(bridge.read_calls)

    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(second_plan, _KEY_TWO)

    assert captured.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    assert captured.value.blocking_operation == ledger.get_operation(_KEY_ONE)
    assert len(bridge.read_calls) == read_count
    assert len(bridge.mutation_calls) == 1
    assert ledger.get_operation_for_plan(second_plan) is None


async def test_unknown_absence_keeps_target_blocked_but_complete_reconcile_unlocks(
    tmp_path: Path,
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("lost after send")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    first_plan = _store_plan(ledger, seed=1)
    second_plan = _store_plan(ledger, seed=2)
    await coordinator.apply(first_plan, _KEY_ONE)
    bridge.reconciliation = ReconciliationClassification.NONE
    absent = await coordinator.apply(first_plan, _KEY_ONE)
    assert absent.state is OperationState.UNKNOWN
    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(second_plan, _KEY_TWO)
    assert captured.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    bridge.reconciliation = ReconciliationClassification.COMPLETE
    confirmed = await coordinator.apply(first_plan, _KEY_ONE)
    assert confirmed.ok
    bridge.mutation_error = None
    assert (await coordinator.apply(second_plan, _KEY_TWO)).ok
    assert len(bridge.mutation_calls) == 2


async def test_key_bound_to_another_plan_conflicts_before_context(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    first_plan = _store_plan(ledger, seed=1)
    second_plan = _store_plan(ledger, seed=2)
    assert (await coordinator.apply(first_plan, _KEY_ONE)).ok
    read_count = len(bridge.read_calls)
    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(second_plan, _KEY_ONE)
    assert captured.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert captured.value.blocking_operation == ledger.get_operation(_KEY_ONE)
    assert len(bridge.read_calls) == read_count
    assert len(bridge.mutation_calls) == 1


@pytest.mark.parametrize("legacy_binding", [False, True])
async def test_cross_endpoint_binding_race_rejects_the_losing_sender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_binding: bool
) -> None:
    losing_bridge = ScriptedBridge()
    losing_coordinator, ledger = _coordinator(tmp_path, losing_bridge)
    peer_ledger, _, peer_scope = _components(tmp_path, port=5776)
    plan_id = _store_plan(ledger)
    if legacy_binding:
        ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
    losing_preflight = losing_bridge.call

    async def preflight_after_peer_claim(
        api_func: str, params: Mapping[str, JsonValue] | None = None
    ) -> JsonValue:
        response = await losing_preflight(api_func, params)
        # Exercise the durable claim independently of the schema-2 scope guard.
        peer_ledger.bind_operation(
            plan_id=plan_id, idempotency_key=_KEY_ONE, target_endpoint=peer_scope.endpoint_canonical
        )
        peer_ledger.transition_operation(
            _KEY_ONE, OperationState.SENDING, target_endpoint=peer_scope.endpoint_canonical
        )
        return response

    monkeypatch.setattr(losing_bridge, "call", preflight_after_peer_claim)
    with pytest.raises(CoordinatorError, match="different Workbench endpoint") as captured:
        await losing_coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert losing_bridge.mutation_calls == losing_bridge.reconcile_calls == []
    with pytest.raises(CoordinatorError, match="different Workbench endpoint"):
        await losing_coordinator.reconcile(plan_id, _KEY_ONE)
    assert losing_bridge.reconcile_calls == []
    assert ledger.get_operation(_KEY_ONE).state is OperationState.SENDING
    assert ledger.inspect_operation(operation_id=_KEY_ONE).target_endpoint == (
        peer_scope.endpoint_canonical
    )


async def test_binding_completed_by_peer_only_reconciles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    bridge.reconciliation = ReconciliationClassification.NONE
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    bind = ledger.bind_operation
    transition = ledger.transition_operation

    def bind_with_peer_claim(
        *, plan_id: str, idempotency_key: str, target_endpoint: str
    ) -> OperationRecord:
        operation = bind(
            plan_id=plan_id, idempotency_key=idempotency_key, target_endpoint=target_endpoint
        )
        return transition(
            operation.operation_id,
            OperationState.SENDING,
            expected_state=OperationState.PLANNED,
            target_endpoint=target_endpoint,
        )

    monkeypatch.setattr(ledger, "bind_operation", bind_with_peer_claim)
    result = await coordinator.apply(plan_id, _KEY_ONE)

    assert result.state is OperationState.UNKNOWN
    assert result.reconciled
    assert bridge.mutation_calls == []
    assert len(bridge.reconcile_calls) == 1
    assert [event[:2] for event in ledger.operation_events(_KEY_ONE)] == [
        ("PLANNED", "SENDING"),
        ("SENDING", "UNKNOWN"),
    ]


async def test_failed_claim_rechecks_binding_before_reconciling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    peer_ledger, _, peer_scope = _components(tmp_path, port=5776)
    plan_id = _store_plan(ledger)
    ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
    transition = ledger.transition_operation

    def claim_with_endpoint_race(
        operation_id: str,
        to_state: OperationState,
        *,
        expected_state: OperationState,
        target_endpoint: str,
        detail: str | None,
    ) -> OperationRecord:
        assert to_state is OperationState.SENDING
        peer_ledger.transition_operation(operation_id, OperationState.PRE_SEND_FAILED)
        try:
            return transition(
                operation_id,
                to_state,
                expected_state=expected_state,
                detail=detail,
                target_endpoint=target_endpoint,
            )
        except InvalidOperationTransitionError:
            peer_ledger.transition_operation(
                operation_id, OperationState.SENDING, target_endpoint=peer_scope.endpoint_canonical
            )
            raise

    monkeypatch.setattr(ledger, "transition_operation", claim_with_endpoint_race)
    with pytest.raises(CoordinatorError, match="different Workbench endpoint") as captured:
        await coordinator.apply(plan_id, _KEY_ONE)

    assert captured.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert bridge.mutation_calls == bridge.reconcile_calls == []
    assert ledger.get_operation(_KEY_ONE).state is OperationState.SENDING


async def test_retired_operation_cannot_be_replayed_or_reconciled(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("lost reply")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    _, locks, scope = _components(tmp_path)
    plan_id = _store_plan(ledger)
    assert (await coordinator.apply(plan_id, _KEY_ONE)).state is OperationState.UNKNOWN
    before = ledger.inspect_operation(operation_id=_KEY_ONE)
    with locks.sync_lock(scope, LockMode.EXCLUSIVE) as handle:
        retired = ledger.retire_operation(
            plan_id=plan_id,
            operation_id=_KEY_ONE,
            target_scope=scope,
            expected_state=OperationState.UNKNOWN,
            expected_event_id=before.events[-1].event_id,
            evidence=RetirementEvidence(
                target_scope_digest=scope.digest,
                operator="fixture operator",
                reviewed_by="fixture reviewer",
                backup_reference="fixture backup",
                clients_quiesced_reference="fixture quiescence",
                queued_actions_excluded_reference="fixture queue inspection",
                verified_project_state_reference="fixture project inspection",
                decision_reference="fixture decision",
            ),
            target_lock=handle,
        )

    for apply_or_reconcile in (coordinator.apply, coordinator.reconcile):
        with pytest.raises(CoordinatorError, match="binding is permanently retired") as captured:
            await apply_or_reconcile(plan_id, _KEY_ONE)
        assert captured.value.code is CoordinatorErrorCode.OPERATION_CONFLICT
    assert len(bridge.mutation_calls) == 1
    assert bridge.reconcile_calls == []
    after = ledger.inspect_operation(operation_id=_KEY_ONE)
    assert after.operation == before.operation
    assert after.events == before.events
    assert after.retirement == retired
    bridge.mutation_error = None
    assert (await coordinator.apply(_store_plan(ledger, seed=2), _KEY_TWO)).ok


@pytest.mark.parametrize(
    "initial_state", [None, OperationState.PLANNED, OperationState.PRE_SEND_FAILED]
)
async def test_expiry_at_final_send_claim_rejects_every_path_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial_state: OperationState | None
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    if initial_state is not None:
        ledger.bind_operation(plan_id=plan_id, idempotency_key=_KEY_ONE)
        if initial_state is OperationState.PRE_SEND_FAILED:
            ledger.transition_operation(_KEY_ONE, OperationState.PRE_SEND_FAILED)
    original_transition = ledger.transition_operation

    def expires_at_claim(  # noqa: PLR0913 - exact ledger method signature
        operation_id: str,
        to_state: OperationState,
        *,
        expected_state: OperationState | None = None,
        detail: str | None = None,
        now: datetime | None = None,
        target_endpoint: str | None = None,
    ) -> OperationRecord:
        return original_transition(
            operation_id,
            to_state,
            expected_state=expected_state,
            detail=detail,
            now=_EXPIRES if to_state is OperationState.SENDING else now,
            target_endpoint=target_endpoint,
        )

    monkeypatch.setattr(ledger, "transition_operation", expires_at_claim)
    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(plan_id, _KEY_ONE)
    assert captured.value.code is CoordinatorErrorCode.PLAN_EXPIRED
    assert len(bridge.read_calls) == 1
    assert bridge.mutation_calls == []
    assert ledger.get_operation(_KEY_ONE).state is (initial_state or OperationState.PLANNED)


async def test_large_unexpected_response_field_cannot_prevent_durable_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    original_call = bridge.call_mutation

    async def malformed_call(
        api_func: str, params: Mapping[str, JsonValue] | None = None
    ) -> JsonValue:
        response = await original_call(api_func, params)
        assert isinstance(response, dict)
        response["x" * 10_000] = 0
        return response

    monkeypatch.setattr(bridge, "call_mutation", malformed_call)
    result = await coordinator.apply(plan_id, _KEY_ONE)
    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    record = ledger.get_operation(_KEY_ONE)
    assert record.state is OperationState.UNKNOWN
    assert record.detail is not None and len(record.detail) <= 4096
    assert "truncated sha256=" in record.detail
    recovered = await coordinator.apply(plan_id, _KEY_ONE)
    assert recovered.ok and recovered.reconciled
    assert len(bridge.mutation_calls) == 1


async def test_large_backend_exception_still_records_unknown(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = RuntimeError("fault" * 10_000)
    coordinator, ledger = _coordinator(tmp_path, bridge)
    result = await coordinator.apply(_store_plan(ledger), _KEY_ONE)
    assert result.state is OperationState.UNKNOWN
    record = ledger.get_operation(_KEY_ONE)
    assert record.detail is not None and len(record.detail) <= 4096
    assert "truncated sha256=" in record.detail


async def test_unknown_then_partial_then_absent_still_blocks_new_plan(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("lost after send")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    plan_id = _store_plan(ledger)
    await coordinator.apply(plan_id, _KEY_ONE)
    bridge.reconciliation = ReconciliationClassification.PARTIAL
    assert (await coordinator.apply(plan_id, _KEY_ONE)).state is OperationState.PARTIAL
    bridge.reconciliation = ReconciliationClassification.NONE
    absent = await coordinator.apply(plan_id, _KEY_ONE)
    assert absent.state is OperationState.PARTIAL
    assert absent.error_code is CoordinatorErrorCode.PARTIAL_OPERATION
    with pytest.raises(CoordinatorError) as captured:
        await coordinator.apply(_store_plan(ledger, seed=1), _KEY_TWO)
    assert captured.value.code is CoordinatorErrorCode.TARGET_OPERATION_UNRESOLVED
    assert len(bridge.mutation_calls) == 1


async def test_verified_rollback_claim_with_surviving_matches_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_state = "ROLLBACK_VERIFIED"
    bridge.mutation_created_count = 1
    coordinator, ledger = _coordinator(tmp_path, bridge)
    original_call = bridge.call_mutation

    async def contradictory_call(
        api_func: str, params: Mapping[str, JsonValue] | None = None
    ) -> JsonValue:
        response = await original_call(api_func, params)
        assert isinstance(response, dict)
        response["matchingCount"] = 1
        return response

    monkeypatch.setattr(bridge, "call_mutation", contradictory_call)
    result = await coordinator.apply(_store_plan(ledger), _KEY_ONE)
    assert result.state is OperationState.UNKNOWN
    assert result.error_code is CoordinatorErrorCode.UNKNOWN_OUTCOME
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN


async def test_unknown_plan_blocks_different_plan_in_another_process(tmp_path: Path) -> None:
    bridge = ScriptedBridge()
    bridge.mutation_error = TimeoutError("response lost after mutation send")
    coordinator, ledger = _coordinator(tmp_path, bridge)
    first_plan = _store_plan(ledger, seed=1)
    second_plan = _store_plan(ledger, seed=2)
    assert (await coordinator.apply(first_plan, _KEY_ONE)).state is OperationState.UNKNOWN
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    log_path = tmp_path / "second-process.log"
    process = context.Process(
        target=_process_apply,
        args=(str(tmp_path), second_plan, _KEY_TWO, str(log_path), str(tmp_path / "marker"), child),
    )
    process.start()
    child.close()
    assert parent.poll(10)
    assert parent.recv() == "ready"
    parent.send("go")
    assert parent.poll(10)
    result = parent.recv()
    process.join(timeout=10)
    parent.close()
    assert process.exitcode == 0
    assert result == ("error", "TARGET_OPERATION_UNRESOLVED")
    assert not log_path.exists()  # No context, mutation or reconciliation reached the fake.
    assert ledger.get_operation_for_plan(second_plan) is None
    assert ledger.get_operation(_KEY_ONE).state is OperationState.UNKNOWN

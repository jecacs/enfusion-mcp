"""Strict Python side of the staged Python ↔ Enforce JSON contract."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from .catalog import BRIDGE_BUILD_ID as _CATALOG_BRIDGE_BUILD_ID
from .models import CanonicalUUIDString, StrictModel, TargetLayer

BRIDGE_PROTOCOL_VERSION = "enfusion-mcp-bridge-v2"
BRIDGE_BUILD_ID = _CATALOG_BRIDGE_BUILD_ID
BRIDGE_ERROR_CODE_PATTERN = r"^(?:|[A-Z][A-Z0-9_]*)$"
MAX_CONTEXT_POINTS = 1024
MAX_TERRAIN_POINTS = 1000
MAX_SHAPE_POINTS = 1000
MAX_WORLD_RESOURCE_LENGTH = 512
MAX_WORLD_ABSOLUTE_PATH_LENGTH = 4096
MAX_PLACEMENTS = 100
FULL_CIRCLE_DEGREES = 360.0

# Failures after the handler has echoed a canonical identity and before any edit action.
# INVALID_REQUEST, INVALID_MODE and INVALID_OPERATION_ID cannot echo a valid binding.
VEGETATION_RECONCILE_REJECTION_CODES = frozenset(
    {
        "BRIDGE_BUILD_MISMATCH",
        "CATALOG_MISMATCH",
        "INVALID_WORLD",
        "INVALID_SUBSCENE",
        "LAYER_NOT_ALLOWED",
        "INVALID_CARDINALITY",
        "CATALOG_NOT_READY",
        "INVALID_ENTITY_NAME",
        "INVALID_TRANSFORM",
        "WORLD_EDITOR_NOT_RUNNING",
        "WORLD_EDITOR_API_UNAVAILABLE",
        "PROJECT_UNVERIFIED",
        "STALE_PROJECT",
        "STALE_WORLD",
        "LAYER_NOT_FOUND",
        "STALE_LAYER",
        "EDIT_MODE_REQUIRED",
        "PREFAB_MODE_FORBIDDEN",
        "EDITOR_BUSY",
        "WORLD_UNAVAILABLE",
    }
)
VEGETATION_CREATE_REJECTION_CODES = VEGETATION_RECONCILE_REJECTION_CODES | {
    "MUTATION_IMPLEMENTATION_UNVALIDATED",
    "INVALID_CONSTRAINT",
    "INVALID_SCALE",
    "STALE_SHAPE",
    "LAYER_LOCKED",
    "TERRAIN_UNAVAILABLE",
    "INVALID_TERRAIN_BOUNDS",
    "OUTSIDE_TERRAIN_BOUNDS",
    "STALE_TERRAIN",
    "SPACING_VIOLATION",
    "BEGIN_ACTION_FAILED",
}
_APPLY_STATE_ERROR_CODES = {
    "COMPLETE": frozenset({""}),
    "NONE": frozenset({""}),
    "PARTIAL": frozenset({"PARTIAL_OPERATION"}),
    "CHANGED": frozenset({"ENTITY_CONFLICT"}),
    "ROLLBACK_VERIFIED": frozenset({"CREATE_FAILED"}),
    "ROLLBACK_FAILED": frozenset({"ROLLBACK_FAILED"}),
    "UNKNOWN": frozenset({"UNKNOWN_OUTCOME", "POST_COMMIT_VERIFICATION_FAILED"}),
}
_APPLY_CREATE_ONLY_STATES = frozenset({"ROLLBACK_VERIFIED", "ROLLBACK_FAILED", "UNKNOWN"})


def _to_camel(name: str) -> str:
    head, *tail = name.split("_")
    return head + "".join(part.capitalize() for part in tail)


class BridgeModel(StrictModel):
    """Strict lowerCamelCase wire model shared with staged handler RegV names."""

    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
        alias_generator=_to_camel,
        validate_by_alias=True,
        validate_by_name=False,
        serialize_by_alias=True,
    )


class BridgeVec3(BridgeModel):
    x: float
    y: float
    z: float


class BridgeTerrainBounds(BridgeModel):
    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.min_x > self.max_x or self.min_y > self.max_y or self.min_z > self.max_z:
            raise ValueError("terrain bounds must be ordered")
        return self


class _ObservedWorldResponse(BridgeModel):
    status: Literal["ok", "error"]
    error_code: str = Field(max_length=64, pattern=BRIDGE_ERROR_CODE_PATTERN)
    message: str = Field(max_length=2048)
    bridge_protocol_version: str = Field(min_length=1, max_length=64)
    bridge_build_id: str = Field(min_length=1, max_length=128)
    catalog_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    world_path: str = Field(max_length=MAX_WORLD_RESOURCE_LENGTH)
    world_absolute_path: str = Field(max_length=MAX_WORLD_ABSOLUTE_PATH_LENGTH)

    @model_validator(mode="after")
    def coherent_status(self) -> Self:
        if self.status == "error" and not self.error_code:
            raise ValueError("error response requires errorCode")
        if self.status == "ok":
            if self.error_code:
                raise ValueError("successful response must not carry errorCode")
            if not self.world_path or not self.world_absolute_path:
                raise ValueError("successful response requires observed world paths")
        return self


class BridgeContextResponse(_ObservedWorldResponse):
    mode: Literal["edit", "game", "prefab", "no_world_editor", "unknown"]
    current_subscene: int = Field(ge=-1)
    current_layer_id: int = Field(ge=-1)
    active_layer_path: str = Field(max_length=MAX_WORLD_RESOURCE_LENGTH)
    active_layer_locked: bool
    create_enabled: bool
    terrain_bounds: BridgeTerrainBounds | None
    selection_count: int = Field(ge=0)
    selected_name: str = Field(max_length=256)
    selected_class: str = Field(max_length=256)
    polygon_compatible: bool
    shape_closed: bool
    shape_points_world: list[BridgeVec3] = Field(max_length=MAX_CONTEXT_POINTS)

    @model_validator(mode="after")
    def coherent_snapshot(self) -> Self:
        if self.status == "ok" and (
            self.current_subscene < 0
            or self.terrain_bounds is None
            or self.mode in {"no_world_editor", "unknown"}
        ):
            raise ValueError("successful context requires editor mode, subscene and terrain bounds")
        return self


class BridgeTerrainPointRequest(BridgeModel):
    x: float = Field(ge=-1_000_000.0, le=1_000_000.0)
    z: float = Field(ge=-1_000_000.0, le=1_000_000.0)


class _WorldSnapshotRequest(BridgeModel):
    bridge_build_id: str = Field(min_length=1, max_length=128)
    catalog_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    world_path: str = Field(min_length=1, max_length=MAX_WORLD_RESOURCE_LENGTH)
    world_absolute_path: str = Field(min_length=1, max_length=MAX_WORLD_ABSOLUTE_PATH_LENGTH)
    subscene: int = Field(ge=0)
    target_layer: TargetLayer
    target_layer_id: int = Field(ge=0)
    selected_name: str = Field(min_length=1, max_length=256)
    selected_class: str = Field(min_length=1, max_length=256)
    shape_points_world: list[BridgeVec3] = Field(min_length=3, max_length=MAX_SHAPE_POINTS)


class BridgeTerrainSampleRequest(_WorldSnapshotRequest):
    points: list[BridgeTerrainPointRequest] = Field(
        min_length=1,
        max_length=MAX_TERRAIN_POINTS,
    )


class BridgeTerrainSample(BridgeModel):
    requested_x: float
    requested_z: float
    terrain_y: float
    normal_x: float
    normal_y: float
    normal_z: float
    has_terrain: bool


class BridgeTerrainSampleResponse(_ObservedWorldResponse):
    subscene: int = Field(ge=-1)
    results: list[BridgeTerrainSample] = Field(max_length=MAX_TERRAIN_POINTS)
    warnings: list[str] = Field(max_length=64)

    @model_validator(mode="after")
    def coherent_snapshot(self) -> Self:
        if self.status == "ok" and (self.subscene < 0 or not self.results):
            raise ValueError("successful terrain response requires observed subscene and results")
        return self


class BridgeVegetationApplyRequest(_WorldSnapshotRequest):
    mode: Literal["create", "reconcile"]
    plan_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation_id: CanonicalUUIDString
    count: int = Field(ge=1, le=MAX_PLACEMENTS)
    min_spacing_m: float = Field(gt=0.0, le=1_000.0)
    max_slope_deg: float = Field(ge=0.0, lt=90.0)
    scale_min: float = Field(gt=0.0, le=10.0)
    scale_max: float = Field(gt=0.0, le=10.0)
    terrain_y_epsilon: float = Field(gt=0.0, le=0.05)
    prefabs: list[str] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    entity_names: list[str] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    x: list[float] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    y: list[float] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    z: list[float] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    yaw: list[float] = Field(min_length=1, max_length=MAX_PLACEMENTS)
    scale: list[float] = Field(min_length=1, max_length=MAX_PLACEMENTS)

    @model_validator(mode="after")
    def cardinality_and_ranges(self) -> Self:
        arrays = (
            self.prefabs,
            self.entity_names,
            self.x,
            self.y,
            self.z,
            self.yaw,
            self.scale,
        )
        if any(len(values) != self.count for values in arrays):
            raise ValueError("all placement arrays must have exactly count items")
        if self.scale_min > self.scale_max:
            raise ValueError("scaleMin must be <= scaleMax")
        if any(not 0.0 <= yaw < FULL_CIRCLE_DEGREES for yaw in self.yaw):
            raise ValueError("yaw values must be in [0, 360)")
        if any(not self.scale_min <= value <= self.scale_max for value in self.scale):
            raise ValueError("scale values must be inside declared range")
        return self


class BridgeVegetationApplyResponse(BridgeModel):
    status: Literal["ok", "error"]
    error_code: str = Field(max_length=64, pattern=BRIDGE_ERROR_CODE_PATTERN)
    message: str = Field(max_length=2048)
    bridge_protocol_version: str = Field(min_length=1, max_length=64)
    bridge_build_id: str = Field(min_length=1, max_length=128)
    catalog_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    operation_id: CanonicalUUIDString
    mode: Literal["create", "reconcile"]
    state: Literal[
        "COMPLETE",
        "NONE",
        "PARTIAL",
        "CHANGED",
        "ROLLBACK_VERIFIED",
        "ROLLBACK_FAILED",
        "UNKNOWN",
        "REJECTED",
    ]
    expected_count: int = Field(ge=1, le=MAX_PLACEMENTS)
    matching_count: int = Field(ge=0, le=MAX_PLACEMENTS)
    created_count: int = Field(ge=0, le=MAX_PLACEMENTS)
    rollback_verified: bool
    entity_names: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        max_length=MAX_PLACEMENTS
    )

    @model_validator(mode="after")
    def coherent_status(self) -> Self:
        if (self.status == "ok") != (self.state in {"COMPLETE", "NONE"}):
            raise ValueError("apply response status is inconsistent with state")
        if self.mode == "create" and self.state == "NONE":
            raise ValueError("create response must not report NONE")
        if self.mode == "reconcile" and self.state in _APPLY_CREATE_ONLY_STATES:
            raise ValueError("read-only reconciliation reported a create-only state")
        if self.state == "REJECTED":
            codes = (
                VEGETATION_CREATE_REJECTION_CODES
                if self.mode == "create"
                else VEGETATION_RECONCILE_REJECTION_CODES
            )
        else:
            codes = _APPLY_STATE_ERROR_CODES[self.state]
        if self.error_code not in codes:
            raise ValueError("apply response errorCode is inconsistent with state or mode")
        return self

    @model_validator(mode="after")
    def coherent_creations(self) -> Self:
        expected = self.expected_count
        created = self.created_count
        if created > expected or len(self.entity_names) != created:
            raise ValueError("apply response createdCount and entityNames are inconsistent")
        if self.rollback_verified != (self.state == "ROLLBACK_VERIFIED"):
            raise ValueError("rollbackVerified is inconsistent with apply response state")
        if created and (
            self.mode == "reconcile" or self.state in {"PARTIAL", "CHANGED", "REJECTED"}
        ):
            raise ValueError("read-only observation or rejection reported creations")
        if self.state == "COMPLETE" and created not in {0, expected}:
            raise ValueError("COMPLETE must report either zero creations or a full new batch")
        if self.error_code == "POST_COMMIT_VERIFICATION_FAILED" and created != expected:
            raise ValueError("post-commit verification failure must follow a full create")
        if self.state == "ROLLBACK_FAILED" and not created:
            raise ValueError("failed rollback requires at least one attempted entity creation")
        return self

    @model_validator(mode="after")
    def coherent_matches(self) -> Self:
        expected = self.expected_count
        matching = self.matching_count
        if self.state == "COMPLETE":
            if matching != expected:
                raise ValueError("COMPLETE must prove a full matching batch")
        elif self.state == "PARTIAL":
            if not 0 < matching < expected:
                raise ValueError("PARTIAL must match some but not all planned entities")
        elif self.state == "CHANGED" or self.error_code == "POST_COMMIT_VERIFICATION_FAILED":
            if matching >= expected:
                raise ValueError("failed batch verification must have a non-matching entity")
        elif matching:
            raise ValueError("apply response state cannot report matching entities")
        return self

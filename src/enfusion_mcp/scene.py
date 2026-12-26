"""Read-only scene snapshots from the standalone Workbench bridge candidate."""

from __future__ import annotations

from typing import Annotated, Final, Literal, Self

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic.alias_generators import to_camel

from .config import ServerConfig
from .models import StrictModel, Vec3
from .net_api import NetApiClient

_ENDPOINT: Final = "EnfusionMCP_ReadScene"
_PROTOCOL_VERSION: Final = "enfusion-mcp-scene-v1"
_MAX_SELECTION: Final = 64
_MAX_POINTS: Final = 1024
_MAX_CLASS_LENGTH: Final = 128
_MAX_WORLD_PATH_LENGTH: Final = 512
_MAX_ABSOLUTE_PATH_LENGTH: Final = 4096
_MAX_COORDINATE: Final = 1_000_000.0
_INVALID_RESPONSE: Final = "Scene bridge returned an invalid response"
_BUILTIN_SHAPE_KINDS: Final = {"SplineShapeEntity": "spline", "PolylineShapeEntity": "polyline"}
_Coordinate = Annotated[float, Field(ge=-_MAX_COORDINATE, le=_MAX_COORDINATE)]


class SceneUnavailableError(ValueError):
    """The scene bridge rejected the read."""


class SceneVector(Vec3):
    """A bounded vector as reported by Workbench."""

    x: _Coordinate
    y: _Coordinate
    z: _Coordinate


class SceneSelectionEntry(StrictModel):
    """One selected source with its direct hierarchy and native shape geometry."""

    class_name: str = Field(min_length=1, max_length=_MAX_CLASS_LENGTH)
    parent_class: str = Field(max_length=_MAX_CLASS_LENGTH)
    parent_index: int = Field(ge=-1, lt=_MAX_SELECTION)
    child_count: int = Field(ge=0)
    shape_kind: Literal["none", "polyline", "spline"]
    closed: bool
    point_count: int = Field(ge=0, le=_MAX_POINTS)
    points: list[SceneVector] = Field(max_length=_MAX_POINTS)
    in_tangents: list[SceneVector] = Field(max_length=_MAX_POINTS)
    out_tangents: list[SceneVector] = Field(max_length=_MAX_POINTS)

    @field_validator("class_name", "parent_class")
    @classmethod
    def valid_class_label(cls, value: str) -> str:
        if value and (
            not value.isprintable()
            or value != value.strip()
            or value in {".", ".."}
            or any(separator in value for separator in "/\\:")
        ):
            raise ValueError("Expected a printable class label")
        return value

    @model_validator(mode="after")
    def coherent_geometry(self) -> Self:
        expected_kind = _BUILTIN_SHAPE_KINDS.get(self.class_name)
        if expected_kind is not None and self.shape_kind != expected_kind:
            raise ValueError("Shape kind must match the built-in source class")
        if self.point_count != len(self.points):
            raise ValueError("Shape point count must match the points array")
        if self.shape_kind == "none" and (self.closed or self.point_count):
            raise ValueError("An entity without a shape cannot have shape geometry")
        tangent_count = self.point_count if self.shape_kind == "spline" else 0
        if len(self.in_tangents) != tangent_count or len(self.out_tangents) != tangent_count:
            raise ValueError("Shape tangent counts must match the shape kind and point count")
        return self


class _SceneView(StrictModel):
    world_path: str = Field(min_length=1, max_length=_MAX_WORLD_PATH_LENGTH)
    subscene: int = Field(ge=0)
    camera_position: SceneVector
    camera_direction: SceneVector
    selection_count: int = Field(ge=0, le=_MAX_SELECTION)

    @field_validator("camera_direction")
    @classmethod
    def nonzero_direction(cls, value: SceneVector) -> SceneVector:
        if (value.x, value.y, value.z) == (0.0, 0.0, 0.0):
            raise ValueError("Camera direction must be nonzero")
        return value


class _SceneSelectionReply(SceneSelectionEntry):
    model_config = ConfigDict(alias_generator=to_camel)


class _SceneReply(_SceneView):
    model_config = ConfigDict(alias_generator=to_camel)

    status: Literal["ok"]
    protocol_version: Literal["enfusion-mcp-scene-v1"]
    world_absolute_path: str = Field(min_length=1, max_length=_MAX_ABSOLUTE_PATH_LENGTH)
    selection: list[_SceneSelectionReply] = Field(max_length=_MAX_SELECTION)

    @model_validator(mode="after")
    def coherent_selection(self) -> Self:
        if self.selection_count != len(self.selection):
            raise ValueError("Selection count must match the selection array")
        if sum(entry.point_count for entry in self.selection) > _MAX_POINTS:
            raise ValueError("Selection exceeds the total shape point budget")

        selected_children = [0] * self.selection_count
        for entry in self.selection:
            parent = entry.parent_index
            if parent == -1:
                continue
            if (
                parent >= self.selection_count
                or self.selection[parent].class_name != entry.parent_class
            ):
                raise ValueError("Selected parent must have the reported class")
            selected_children[parent] += 1
        for index, count in enumerate(selected_children):
            if count > self.selection[index].child_count:
                raise ValueError("Selected children exceed the source child count")
            self._check_parent_chain(index)
        return self

    def _check_parent_chain(self, index: int) -> None:
        visited: set[int] = set()
        while index != -1:
            if index in visited:
                raise ValueError("Selected parent chain must be acyclic")
            visited.add(index)
            index = self.selection[index].parent_index


class SceneSnapshotOutput(_SceneView):
    """One project-verified scene observation."""

    ok: Literal[True] = True
    project_verified: Literal[True] = True
    selection: list[SceneSelectionEntry] = Field(max_length=_MAX_SELECTION)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Shape points and tangents are native SDK values. Their coordinate frame and "
            "tangent semantics are unverified.",
            "Camera viewport and direction normalization are unverified.",
        ]
    )


async def scene_snapshot(client: NetApiClient, config: ServerConfig) -> SceneSnapshotOutput:
    """Read one snapshot and verify it against the configured world and project copy."""
    if client.workbench_address != config.workbench_address:
        raise ValueError("NET API client target does not match the validated server configuration")

    world_path = config.allowed_world.value
    payload = await client.call(
        _ENDPOINT, {"protocolVersion": _PROTOCOL_VERSION, "expectedWorld": world_path}
    )
    if isinstance(payload, dict) and payload.get("status") == "error":
        if not isinstance(payload.get("errorCode"), str):
            raise ValueError(_INVALID_RESPONSE)
        raise SceneUnavailableError("Scene bridge rejected the read")
    try:
        reply = _SceneReply.model_validate(payload)
    except ValidationError:
        raise ValueError(_INVALID_RESPONSE) from None
    if reply.world_path != world_path:
        raise ValueError("Scene bridge world does not match the configured world")
    try:
        config.validate_observed_world_path(reply.world_absolute_path)
    except ValueError:
        raise ValueError("Scene bridge project could not be verified") from None

    return SceneSnapshotOutput(
        world_path=world_path,
        subscene=reply.subscene,
        camera_position=reply.camera_position,
        camera_direction=reply.camera_direction,
        selection_count=reply.selection_count,
        selection=list(reply.selection),
    )

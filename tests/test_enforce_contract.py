from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from enfusion_mcp.bridge_models import (
    BRIDGE_BUILD_ID,
    BRIDGE_PROTOCOL_VERSION,
    VEGETATION_CREATE_REJECTION_CODES,
    VEGETATION_RECONCILE_REJECTION_CODES,
    BridgeContextResponse,
    BridgeTerrainBounds,
    BridgeTerrainPointRequest,
    BridgeTerrainSample,
    BridgeTerrainSampleRequest,
    BridgeTerrainSampleResponse,
    BridgeVec3,
    BridgeVegetationApplyRequest,
    BridgeVegetationApplyResponse,
)
from enfusion_mcp.catalog import PRODUCTION_CATALOG
from enfusion_mcp.models import Vec3
from enfusion_mcp.planner import validate_polygon

ROOT = Path(__file__).resolve().parents[1]
HANDLER_DIR = ROOT / "bridge/Scripts/WorkbenchGame/EnfusionMCP"
HANDLERS = sorted(HANDLER_DIR.glob("EnfusionMCP_*.c"))
ENFORCE_SOURCE_TOKENS = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|[{}]')
CREATE_GATE = 'if (req.mode == "create" && !MUTATION_IMPLEMENTATION_VALIDATED)'
EXPECTED_TARGET_ARGS = (
    "api",
    "req.worldPath",
    "req.worldAbsolutePath",
    "req.subscene",
    "req.targetLayer",
    "req.targetLayerId",
)
EXPECTED_SELECTION_ARGS = ("req.selectedName", "req.selectedClass", "req.shapePointsWorld")


def _source(name: str) -> str:
    return (HANDLER_DIR / name).read_text()


def _class_body(source: str, class_name: str) -> str:
    match = re.search(rf"\bclass\s+{re.escape(class_name)}\b[^{{]*\{{", source)
    assert match is not None, f"missing class {class_name}"
    return _braced_body(source, match.end() - 1)


def _wire_fields(source: str, class_name: str) -> set[str]:
    body = _class_body(source, class_name)
    registered = set(re.findall(r'\bRegV\("([A-Za-z][A-Za-z0-9]*)"\)', body))
    packed_arrays = set(re.findall(r'\bStartArray\("([A-Za-z][A-Za-z0-9]*)"\)', body))
    return registered | packed_arrays


def _schema_fields(model: type[BaseModel]) -> set[str]:
    schema: dict[str, Any] = model.model_json_schema(by_alias=True)
    return set(schema["properties"])


def _json_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return "object"
    if "type" in schema:
        value = schema["type"]
        assert isinstance(value, str)
        if value == "array":
            items = schema.get("items")
            assert isinstance(items, dict)
            return f"array[{_json_type(items)}]"
        return value
    variants = schema.get("anyOf")
    assert isinstance(variants, list)
    non_null = [item for item in variants if item.get("type") != "null"]
    assert len(non_null) == 1
    return _json_type(non_null[0])


def _c_wire_types(source: str, class_name: str) -> dict[str, str]:
    body = _class_body(source, class_name)
    declarations = {
        name: c_type.strip()
        for c_type, name in re.findall(
            r"^\s*((?:ref\s+)?array<[^;]+>|ref\s+[A-Za-z_]\w*|string|int|float|bool)"
            r"\s+([A-Za-z_]\w*)\s*;",
            body,
            flags=re.MULTILINE,
        )
    }
    wire_types: dict[str, str] = {}
    c_to_json = {"string": "string", "int": "integer", "float": "number", "bool": "boolean"}
    for field in _wire_fields(source, class_name):
        variable = field
        if variable not in declarations:
            variable = "m_a" + field[0].upper() + field[1:]
        c_type = declarations[variable]
        if "array<" in c_type:
            element_type = c_type[c_type.index("array<") + len("array<") : c_type.rindex(">")]
            element_type = element_type.removeprefix("ref ").strip()
            element_json_type = c_to_json.get(element_type, "object")
            wire_types[field] = f"array[{element_json_type}]"
        elif c_type.startswith("ref "):
            wire_types[field] = "object"
        else:
            wire_types[field] = c_to_json[c_type]
    return wire_types


def _schema_types(model: type[BaseModel]) -> dict[str, str]:
    schema: dict[str, Any] = model.model_json_schema(by_alias=True)
    return {name: _json_type(value) for name, value in schema["properties"].items()}


def _block_after(source: str, marker: str) -> str:
    marker_index = source.index(marker)
    opening = source.index("{", marker_index + len(marker))
    return _braced_body(source, opening)


def _braced_body(source: str, opening: int) -> str:
    depth = 1
    for token in ENFORCE_SOURCE_TOKENS.finditer(source, opening + 1):
        if token[0] == "{":
            depth += 1
        elif token[0] == "}":
            depth -= 1
            if depth == 0:
                return source[opening + 1 : token.start()]
    raise AssertionError(f"unbalanced source block at offset {opening}")


def _call_arguments(source: str, call: str) -> list[tuple[str, ...]]:
    return [
        tuple(argument.strip() for argument in arguments.split(","))
        for arguments in re.findall(rf"\b{re.escape(call)}\(([^()]*)\)", source)
    ]


def test_exact_staged_handler_manifest_and_registration_prefix() -> None:
    assert [path.name for path in HANDLERS] == [
        "EnfusionMCP_GetContext.c",
        "EnfusionMCP_TerrainSample.c",
        "EnfusionMCP_VegetationApply.c",
    ]
    for path in HANDLERS:
        source = path.read_text()
        assert re.search(rf"class\s+{re.escape(path.stem)}\s*:\s*NetApiHandler", source)
        assert "UNVERIFIED_LIVE" in source


def test_each_installable_handler_has_self_contained_mit_upstream_attribution() -> None:
    expected = (
        "SPDX-License-Identifier: MIT",
        "Adapted JsonApiStruct/NetApiHandler patterns",
        "https://github.com/steffenbk/enfusion-mcp-BK",
        "Upstream commit: 0acfa884228477043c6b4c2b8c7f0c270d648398",
        "See the source repository NOTICE.md for complete attribution.",
    )
    for path in HANDLERS:
        header = "\n".join(path.read_text().splitlines()[:12])
        assert all(line in header for line in expected), path.name


@pytest.mark.parametrize(
    ("filename", "class_name", "model"),
    [
        ("EnfusionMCP_GetContext.c", "EnfusionMCP_GetContextRequest", None),
        ("EnfusionMCP_GetContext.c", "EnfusionMCP_GetContextResponse", BridgeContextResponse),
        (
            "EnfusionMCP_TerrainSample.c",
            "EnfusionMCP_TerrainSampleRequest",
            BridgeTerrainSampleRequest,
        ),
        (
            "EnfusionMCP_TerrainSample.c",
            "EnfusionMCP_TerrainSampleResponse",
            BridgeTerrainSampleResponse,
        ),
        (
            "EnfusionMCP_VegetationApply.c",
            "EnfusionMCP_VegetationApplyRequest",
            BridgeVegetationApplyRequest,
        ),
        (
            "EnfusionMCP_VegetationApply.c",
            "EnfusionMCP_VegetationApplyResponse",
            BridgeVegetationApplyResponse,
        ),
    ],
)
def test_top_level_python_models_match_real_handler_wire_fields(
    filename: str,
    class_name: str,
    model: type[BaseModel] | None,
) -> None:
    handler_fields = _wire_fields(_source(filename), class_name)
    expected = set() if model is None else _schema_fields(model)
    assert handler_fields == expected


@pytest.mark.parametrize(
    ("filename", "class_name", "model"),
    [
        ("EnfusionMCP_GetContext.c", "EnfusionMCP_GetContextResponse", BridgeContextResponse),
        (
            "EnfusionMCP_TerrainSample.c",
            "EnfusionMCP_TerrainSampleRequest",
            BridgeTerrainSampleRequest,
        ),
        (
            "EnfusionMCP_TerrainSample.c",
            "EnfusionMCP_TerrainSampleResponse",
            BridgeTerrainSampleResponse,
        ),
        (
            "EnfusionMCP_VegetationApply.c",
            "EnfusionMCP_VegetationApplyRequest",
            BridgeVegetationApplyRequest,
        ),
        (
            "EnfusionMCP_VegetationApply.c",
            "EnfusionMCP_VegetationApplyResponse",
            BridgeVegetationApplyResponse,
        ),
    ],
)
def test_top_level_python_scalar_object_and_array_types_match_handler_declarations(
    filename: str,
    class_name: str,
    model: type[BaseModel],
) -> None:
    assert _c_wire_types(_source(filename), class_name) == _schema_types(model)


@pytest.mark.parametrize(
    ("filename", "class_name", "model"),
    [
        ("EnfusionMCP_GetContext.c", "EnfusionMCP_ContextVec3", BridgeVec3),
        ("EnfusionMCP_GetContext.c", "EnfusionMCP_ContextTerrainBounds", BridgeTerrainBounds),
        (
            "EnfusionMCP_TerrainSample.c",
            "EnfusionMCP_TerrainPointRequest",
            BridgeTerrainPointRequest,
        ),
        ("EnfusionMCP_TerrainSample.c", "EnfusionMCP_TerrainSampleItem", BridgeTerrainSample),
    ],
)
def test_nested_python_models_match_real_handler_regv_fields(
    filename: str,
    class_name: str,
    model: type[BaseModel],
) -> None:
    assert _wire_fields(_source(filename), class_name) == _schema_fields(model)
    assert _c_wire_types(_source(filename), class_name) == _schema_types(model)


@pytest.mark.parametrize("model", [BridgeTerrainSampleRequest, BridgeVegetationApplyRequest])
def test_snapshot_request_fields_are_required_by_python_before_connection(
    model: type[BaseModel],
) -> None:
    # This is the Python boundary, not evidence of Enforce decoder behaviour.
    schema = model.model_json_schema(by_alias=True)
    assert set(schema["required"]) == set(schema["properties"])


@pytest.mark.parametrize(
    ("handler", "model"),
    [
        ("EnfusionMCP_GetContext", BridgeContextResponse),
        ("EnfusionMCP_TerrainSample", BridgeTerrainSampleResponse),
        ("EnfusionMCP_VegetationApply", BridgeVegetationApplyResponse),
    ],
)
def test_response_requires_every_always_packed_handler_field(
    handler: str,
    model: type[BaseModel],
) -> None:
    schema = model.model_json_schema(by_alias=True)
    handler_fields = _wire_fields(_source(f"{handler}.c"), f"{handler}Response")
    assert set(schema["required"]) == handler_fields


def test_trusted_rejection_codes_match_staged_handler_by_mode() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    assert 'string state = "REJECTED"' in source
    response = _block_after(source, "override JsonApiStruct GetResponse")
    shared, create_only = response.split('if (req.mode == "reconcile")', maxsplit=1)
    rejected = re.compile(r'Fail\(\s*response,\s*"([A-Z_]+)",\s*"[^"]*"\s*\);')
    # These three branches cannot echo the same canonical identity and valid mode.
    invalid_identity = {"INVALID_REQUEST", "INVALID_MODE", "INVALID_OPERATION_ID"}
    shared_failures = set(rejected.findall(shared))
    assert invalid_identity <= shared_failures
    gate_failures = set(rejected.findall(_block_after(response, CREATE_GATE)))
    assert gate_failures == {"MUTATION_IMPLEMENTATION_UNVALIDATED"}

    snapshot = _class_body(_source("EnfusionMCP_GetContext.c"), "EnfusionMCP_EditorSnapshot")
    returned_code = re.compile(r'\breturn\s+"([A-Z_]+)";')
    common_checks = _block_after(snapshot, "string CheckTarget(") + _block_after(
        snapshot, "static string CheckEditState("
    )
    reconcile_failures = (shared_failures - invalid_identity - gate_failures) | set(
        returned_code.findall(common_checks)
    )
    assert reconcile_failures == VEGETATION_RECONCILE_REJECTION_CODES
    selection = _block_after(snapshot, "string CheckActiveSelection(")
    create_failures = (
        reconcile_failures
        | gate_failures
        | set(returned_code.findall(selection))
        | set(rejected.findall(create_only))
    )
    assert create_failures == VEGETATION_CREATE_REJECTION_CODES


def test_missing_zero_valid_scalars_have_invalid_enforce_defaults() -> None:
    """Inspect actual constructors; live JSON type/cardinality decoding is separate."""

    terrain = _source("EnfusionMCP_TerrainSample.c")
    point = _class_body(terrain, "EnfusionMCP_TerrainPointRequest")
    constructor = _block_after(point, "void EnfusionMCP_TerrainPointRequest()")
    for axis in ("x", "z"):
        assert f"{axis} = 1000001.0;" in constructor
    context = _source("EnfusionMCP_GetContext.c")
    vertex = _class_body(context, "EnfusionMCP_ContextVec3")
    constructor = _block_after(vertex, "void EnfusionMCP_ContextVec3()")
    for axis in ("x", "y", "z"):
        assert f"{axis} = 1000001.0;" in constructor
    assert "Math.AbsFloat(value) <= 1000000.0" in context

    terrain_request = _class_body(terrain, "EnfusionMCP_TerrainSampleRequest")
    constructor = _block_after(terrain_request, "void EnfusionMCP_TerrainSampleRequest()")
    assert "subscene = -1;" in constructor
    assert "targetLayerId = -1;" in constructor

    apply = _source("EnfusionMCP_VegetationApply.c")
    request = _class_body(apply, "EnfusionMCP_VegetationApplyRequest")
    constructor = _block_after(request, "void EnfusionMCP_VegetationApplyRequest()")
    assert "subscene = -1;" in constructor
    assert "targetLayerId = -1;" in constructor
    assert "maxSlopeDeg = -1.0;" in constructor
    response = _block_after(apply, "override JsonApiStruct GetResponse")
    begin = response.index("api.BeginEntityAction(")
    assert response.index("if (req.subscene < 0)") < begin
    assert response.index("req.maxSlopeDeg < 0") < begin


def test_bridge_models_accept_only_exact_lower_camel_wire_names() -> None:
    wire = {
        "requestedX": 1.0,
        "requestedZ": 2.0,
        "terrainY": 3.0,
        "normalX": 0.0,
        "normalY": 1.0,
        "normalZ": 0.0,
        "hasTerrain": True,
    }
    parsed = BridgeTerrainSample.model_validate(wire)
    assert parsed.model_dump(mode="json") == wire

    wrong_spelling = dict(wire)
    wrong_spelling["requested_x"] = wrong_spelling.pop("requestedX")
    with pytest.raises(ValidationError):
        BridgeTerrainSample.model_validate(wrong_spelling)


def _observed_response() -> dict[str, Any]:
    return {
        "status": "ok",
        "errorCode": "",
        "message": "",
        "bridgeProtocolVersion": BRIDGE_PROTOCOL_VERSION,
        "bridgeBuildId": BRIDGE_BUILD_ID,
        "catalogHash": PRODUCTION_CATALOG.catalog_hash,
        "worldPath": "$project:Worlds/Test.ent",
        "worldAbsolutePath": r"Z:\TestAddon\Worlds\Test.ent",
    }


def _context_response() -> dict[str, Any]:
    return {
        **_observed_response(),
        "mode": "edit",
        "currentSubscene": 0,
        "currentLayerId": -1,
        "activeLayerPath": "",
        "activeLayerLocked": False,
        "createEnabled": False,
        "terrainBounds": {
            "minX": 0.0,
            "minY": 0.0,
            "minZ": 0.0,
            "maxX": 10.0,
            "maxY": 10.0,
            "maxZ": 10.0,
        },
        "selectionCount": 0,
        "selectedName": "",
        "selectedClass": "",
        "polygonCompatible": False,
        "shapeClosed": False,
        "shapePointsWorld": [],
    }


def _terrain_response() -> dict[str, Any]:
    return {
        **_observed_response(),
        "subscene": 0,
        "results": [
            {
                "requestedX": 1.0,
                "requestedZ": 2.0,
                "terrainY": 3.0,
                "normalX": 0.0,
                "normalY": 1.0,
                "normalZ": 0.0,
                "hasTerrain": True,
            }
        ],
        "warnings": [],
    }


@pytest.mark.parametrize(
    ("model", "wire", "subscene_field"),
    [
        (BridgeContextResponse, _context_response(), "currentSubscene"),
        (BridgeTerrainSampleResponse, _terrain_response(), "subscene"),
    ],
    ids=["context", "terrain"],
)
def test_observed_snapshot_retains_typed_rejection_with_unknown_identity(
    model: type[BridgeContextResponse] | type[BridgeTerrainSampleResponse],
    wire: dict[str, Any],
    subscene_field: str,
) -> None:
    assert model.model_validate(wire).model_dump(mode="json") == wire

    unobserved = {**wire, "worldPath": "", "worldAbsolutePath": "", subscene_field: -1}
    with pytest.raises(ValidationError, match="requires observed world paths"):
        model.model_validate(unobserved)

    rejected = {**unobserved, "status": "error", "errorCode": "PROJECT_UNVERIFIED"}
    assert model.model_validate(rejected).error_code == "PROJECT_UNVERIFIED"
    for error_code in ("", "project_unverified", 1):
        with pytest.raises(ValidationError):
            model.model_validate({**rejected, "errorCode": error_code})


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("currentSubscene", -1),
        ("mode", "unknown"),
        ("activeLayerLocked", 0),
        ("createEnabled", "false"),
        ("terrainBounds", None),
    ],
)
def test_context_rejects_incomplete_or_untyped_success_snapshot(field: str, invalid: Any) -> None:
    wire = _context_response()
    with pytest.raises(ValidationError) as raised:
        BridgeContextResponse.model_validate({**wire, field: invalid})
    assert "input_value" not in str(raised.value)
    del wire[field]
    with pytest.raises(ValidationError, match=field):
        BridgeContextResponse.model_validate(wire)


@pytest.mark.parametrize(("field", "invalid"), [("subscene", -1), ("results", [])])
def test_terrain_rejects_incomplete_success_snapshot(field: str, invalid: Any) -> None:
    wire = _terrain_response()
    with pytest.raises(ValidationError):
        BridgeTerrainSampleResponse.model_validate({**wire, field: invalid})
    del wire[field]
    with pytest.raises(ValidationError, match=field):
        BridgeTerrainSampleResponse.model_validate(wire)


def _world_snapshot_request() -> dict[str, Any]:
    return {
        "bridgeBuildId": BRIDGE_BUILD_ID,
        "catalogHash": PRODUCTION_CATALOG.catalog_hash,
        "worldPath": "$project:Worlds/Test.ent",
        "worldAbsolutePath": r"Z:\TestAddon\Worlds\Test.ent",
        "subscene": 0,
        "targetLayer": "MCP_Preview",
        "targetLayerId": 1,
        "selectedName": "vegetationPolygon",
        "selectedClass": "PolylineShapeEntity",
        "shapePointsWorld": [
            {"x": 1.0, "y": 1.0, "z": 1.0},
            {"x": 2.0, "y": 1.0, "z": 1.0},
            {"x": 2.0, "y": 1.0, "z": 2.0},
        ],
    }


def _apply_request(mode: str) -> dict[str, Any]:
    return {
        **_world_snapshot_request(),
        "mode": mode,
        "planId": "a" * 64,
        "operationId": "00000000-0000-4000-8000-000000000001",
        "count": 1,
        "minSpacingM": 1.0,
        "maxSlopeDeg": 30.0,
        "scaleMin": 1.0,
        "scaleMax": 1.0,
        "terrainYEpsilon": 0.05,
        "prefabs": ["$project:Prefabs/Test.et"],
        "entityNames": ["Test"],
        "x": [1.0],
        "y": [1.0],
        "z": [1.0],
        "yaw": [0.0],
        "scale": [1.0],
    }


@pytest.mark.parametrize(
    ("model", "request_wire"),
    [
        (BridgeTerrainSampleRequest, {**_world_snapshot_request(), "points": [{"x": 1, "z": 2}]}),
        (BridgeVegetationApplyRequest, _apply_request("create")),
        (BridgeVegetationApplyRequest, _apply_request("reconcile")),
    ],
    ids=["terrain", "create", "reconcile"],
)
def test_world_snapshot_request_bounds_path_and_shape(
    model: type[BridgeTerrainSampleRequest] | type[BridgeVegetationApplyRequest],
    request_wire: dict[str, Any],
) -> None:
    assert model.model_validate(request_wire).model_dump(mode="json") == request_wire
    maximum_path = "Z:\\" + ("a" * 4093)
    assert model.model_validate({**request_wire, "worldAbsolutePath": maximum_path})
    with pytest.raises(ValidationError, match="worldAbsolutePath"):
        model.model_validate({**request_wire, "worldAbsolutePath": maximum_path + "a"})

    points = request_wire["shapePointsWorld"]
    assert model.model_validate({**request_wire, "shapePointsWorld": [points[0]] * 1000})
    for invalid_points in (points[:2], [points[0]] * 1001, [{"x": 0.0, "y": 0.0}, *points]):
        with pytest.raises(ValidationError, match="shapePointsWorld"):
            model.model_validate({**request_wire, "shapePointsWorld": invalid_points})
    with pytest.raises(ValidationError, match="targetLayerId"):
        model.model_validate({**request_wire, "targetLayerId": -1})


def test_bridge_and_catalog_fingerprints_are_embedded_exactly() -> None:
    apply = _source("EnfusionMCP_VegetationApply.c")
    context = _source("EnfusionMCP_GetContext.c")
    terrain = _source("EnfusionMCP_TerrainSample.c")
    snapshot = _class_body(context, "EnfusionMCP_EditorSnapshot")
    assert f'BRIDGE_PROTOCOL_VERSION = "{BRIDGE_PROTOCOL_VERSION}";' in snapshot
    assert f'BRIDGE_BUILD_ID = "{BRIDGE_BUILD_ID}";' in snapshot
    assert f'CATALOG_HASH = "{PRODUCTION_CATALOG.catalog_hash}";' in apply
    for handler, source in (
        ("GetContext", context),
        ("TerrainSample", terrain),
        ("VegetationApply", apply),
    ):
        response = _class_body(source, f"EnfusionMCP_{handler}Response")
        assert "bridgeProtocolVersion = EnfusionMCP_EditorSnapshot.BRIDGE_PROTOCOL_VERSION;" in (
            response
        )
        assert "bridgeBuildId = EnfusionMCP_EditorSnapshot.BRIDGE_BUILD_ID;" in response
        assert "catalogHash = EnfusionMCP_VegetationApply.CATALOG_HASH;" in response
    assert 'RegV("bridgeBuildId")' in _class_body(apply, "EnfusionMCP_VegetationApplyRequest")
    response = _class_body(apply, "EnfusionMCP_VegetationApplyResponse")
    assert 'RegV("bridgeBuildId")' in response
    assert 'RegV("catalogHash")' in response


def test_wire_array_element_types_and_nested_handler_classes_are_exact() -> None:
    terrain = _source("EnfusionMCP_TerrainSample.c")
    apply = _source("EnfusionMCP_VegetationApply.c")
    terrain_request = _class_body(terrain, "EnfusionMCP_TerrainSampleRequest")
    assert "ref array<ref EnfusionMCP_TerrainPointRequest> points;" in terrain_request
    assert "ref array<ref EnfusionMCP_TerrainSampleItem> m_aResults;" in _class_body(
        terrain, "EnfusionMCP_TerrainSampleResponse"
    )
    apply_request = _class_body(apply, "EnfusionMCP_VegetationApplyRequest")
    for request in (terrain_request, apply_request):
        assert "ref array<ref EnfusionMCP_ContextVec3> shapePointsWorld;" in request
    for field in ("prefabs", "entityNames"):
        assert f"ref array<string> {field};" in apply_request
    for field in ("x", "y", "z", "yaw", "scale"):
        assert f"ref array<float> {field};" in apply_request
    assert "ref array<string> m_aEntityNames;" in _class_body(
        apply, "EnfusionMCP_VegetationApplyResponse"
    )


def test_context_and_terrain_handlers_are_statically_read_only() -> None:
    forbidden = (
        "BeginEntityAction(",
        "CreateEntity(",
        "DeleteEntity(",
        "SetVariableValue(",
        "ClearEntitySelection(",
        "Save(",
        "CreateSubsceneLayer(",
    )
    for name in ("EnfusionMCP_GetContext.c", "EnfusionMCP_TerrainSample.c"):
        source = _source(name)
        assert all(token not in source for token in forbidden)


def test_context_uses_documented_world_and_shape_coordinate_contract() -> None:
    source = _source("EnfusionMCP_GetContext.c")
    read_world = _block_after(source, "bool ReadWorld(")
    assert read_world.index("api.GetWorldPath(worldPath);") < read_world.index(
        "Workbench.GetAbsolutePath(worldPath, absolutePath, true)"
    )
    assert 'worldAbsolutePath = "";' in read_world
    assert "subscene = api.GetCurrentSubScene();" in read_world
    response = _block_after(source, "override JsonApiStruct GetResponse")
    assert 'Fail(response, "PROJECT_UNVERIFIED",' in _block_after(
        response, "if (!snapshot.ReadWorld(api)"
    )
    for field in ("worldPath", "worldAbsolutePath"):
        assert f"response.{field} = snapshot.{field};" in response
    assert "response.currentSubscene = snapshot.subscene;" in response
    assert "response.activeLayerLocked = api.IsEntityLayerLockedHierarchy(" in response
    assert "createEnabled = EnfusionMCP_VegetationApply.MUTATION_IMPLEMENTATION_VALIDATED;" in (
        _class_body(source, "EnfusionMCP_GetContextResponse")
    )
    assert "api.GetSelectedEntitiesCount()" in source
    assert "PolylineShapeEntity.Cast" in source
    assert ".IsClosed()" in source
    read_shape = _block_after(source, "static string ReadShapeWorldPoints(")
    assert "ReadShapeWorldPoints(polygon, worldPoints)" in response
    assert ".GetPointsPositions(" in read_shape
    assert ".CoordToParent(" in read_shape
    terrain_failure = source.index(
        'Fail(response, "TERRAIN_UNAVAILABLE", "Terrain bounds are unavailable")'
    )
    success = source.index('response.status = "ok";')
    assert "if (!worldEditor.GetTerrainBounds(boundsMin, boundsMax))" in source
    assert terrain_failure < success


def test_terrain_uses_one_batched_array_and_documented_sampling_contract() -> None:
    source = _source("EnfusionMCP_TerrainSample.c")
    assert 'RegV("points")' in source
    assert "typedRequest.points.Count() > 1000" in source
    assert "api.TryGetTerrainSurfaceY(" in source
    assert "SCR_TerrainHelper.GetTerrainNormal(" in source
    assert 'StartArray("results")' in source
    assert "response.m_aResults.Count() != typedRequest.points.Count()" in source
    assert "BoundsAreFiniteAndOrdered(boundsMin, boundsMax)" in source
    assert "if (!world)" in source
    assert "&& EnfusionMCP_EditorSnapshot.IsFiniteCoordinate(terrainY)" in source
    assert "IsFiniteVector(normalPosition)" in source
    assert "IsFiniteVector(normal)" in source
    assert "IsFiniteCoordinate(normalLength)" in source
    assert "IsFiniteCoordinate(normalizedX)" in source
    assert "IsFiniteCoordinate(normalizedY)" in source
    assert "IsFiniteCoordinate(normalizedZ)" in source


def test_terrain_verifies_target_and_selection_before_and_after_sampling() -> None:
    source = _source("EnfusionMCP_TerrainSample.c")
    check_snapshot = _block_after(source, "static string CheckSnapshot(")
    assert _call_arguments(check_snapshot, "snapshot.CheckTarget") == [EXPECTED_TARGET_ARGS]
    assert _call_arguments(check_snapshot, "snapshot.CheckActiveSelection") == [
        ("api", "req.targetLayerId", *EXPECTED_SELECTION_ARGS)
    ]
    assert (
        check_snapshot.index("snapshot.CheckTarget(")
        < check_snapshot.index("return code;")
        < check_snapshot.index("snapshot.CheckActiveSelection(")
    )
    response = _block_after(source, "override JsonApiStruct GetResponse")
    check = "code = CheckSnapshot(api, typedRequest, snapshot);"
    first = response.index(check)
    sampling = response.index("api.TryGetTerrainSurfaceY(")
    last_result = response.index("response.m_aResults.Insert(item);")
    same_world = response.index("if (api != worldEditor.GetApi() || world != api.GetWorld())")
    second = response.index(check, first + len(check))
    success = response.index('response.status = "ok";')
    assert first < sampling < last_result < same_world < second < success
    for phase in (response[first:sampling], response[second:success]):
        failure = _block_after(phase, 'if (code != "")')
        assert "Fail(response, code," in failure
        assert "return response;" in failure

    for field in ("worldPath", "worldAbsolutePath", "subscene"):
        assert second < response.index(f"response.{field} = snapshot.{field};") < success
        assert not re.search(rf"response\.{field}\s*=\s*typedRequest\.", response)
    failure = _block_after(source, "static void Fail(")
    assert "response.m_aResults.Clear();" in failure


def test_snapshot_matches_full_shape_ring_with_either_winding_and_start_vertex() -> None:
    source = _source("EnfusionMCP_GetContext.c")
    ring = _block_after(source, "static bool RingMatches(")
    assert "count < 3 || count > MAX_POLYGON_POINTS || count != expected.Count()" in ring
    assert "MAX_POLYGON_POINTS = 1000;" in source
    for axis in ("x", "y", "z"):
        assert f"!IsFiniteCoordinate(point.{axis})" in ring
    assert "for (int start = 0; start < count; start++)" in ring
    assert "for (int direction = -1; direction <= 1; direction += 2)" in ring
    assert "(start + direction * i + count) % count" in ring
    assert "!ShapePointMatches(observed[start], expected[0])" in ring
    assert "ShapePointMatches(observed[observedIndex], expected[i])" in ring


def test_shape_comparison_distinguishes_stale_vertex_within_one_micrometre() -> None:
    original_x = 4.0
    edited_x = 4.000000953674316
    assert 0.0 < edited_x - original_x < 0.000001

    unchanged = (Vec3(x=0.0, y=0.0, z=0.0), Vec3(x=0.0, y=0.0, z=4.0))
    original = validate_polygon((*unchanged, Vec3(x=original_x, y=0.0, z=4.0)))
    edited = validate_polygon((*unchanged, Vec3(x=edited_x, y=0.0, z=4.0)))
    assert original.shape_hash != edited.shape_hash

    source = _source("EnfusionMCP_GetContext.c")
    point = _block_after(source, "static bool ShapePointMatches(")
    assert " ".join(point.split()) == (
        "return observed[0] == expected.x"
        " && observed[1] == expected.y"
        " && observed[2] == expected.z;"
    )


def test_primitive_arrays_use_item_string_not_empty_named_store() -> None:
    combined = "\n".join(path.read_text() for path in HANDLERS)
    assert "ItemString(" in combined
    assert 'StoreString("",' not in combined


def test_apply_is_fail_closed_on_empty_exact_catalog_before_mutation() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    allowlist = _class_body(source, "EnfusionMCP_VegetationApply")
    allowlist_start = allowlist.index("static bool IsAllowedPrefab")
    allowlist_end = allowlist.index("static bool CardinalityIsExact")
    allowlist_body = allowlist[allowlist_start:allowlist_end]
    assert "return false;" in allowlist_body
    assert ".Contains(" not in allowlist_body
    assert ".IndexOf(" not in allowlist_body
    assert source.index("IsAllowedPrefab(req.prefabs") < source.index("api.BeginEntityAction(")


def test_apply_compile_live_gate_dominates_every_create_mutation() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    handler = _class_body(source, "EnfusionMCP_VegetationApply")
    response_body = _block_after(handler, "override JsonApiStruct GetResponse")
    assert "static const bool MUTATION_IMPLEMENTATION_VALIDATED = false;" in handler
    assert "MUTATION_IMPLEMENTATION_VALIDATED = true" not in handler

    gate = response_body.index(CREATE_GATE)
    closed = _block_after(response_body, CREATE_GATE)
    assert '"MUTATION_IMPLEMENTATION_UNVALIDATED"' in closed
    assert "return response;" in closed
    editor = response_body.index("Workbench.GetModule(WorldEditor)")
    inventory = response_body.index("if (!inventory.Scan(api))")
    begin = response_body.index('api.BeginEntityAction("EnfusionMCP vegetation')
    create = response_body.index("api.CreateEntity(")
    rename = response_body.index("api.RenameEntity(")
    cleanup = response_body.index("CleanupCreated(api, created, rollbackInventory)")
    assert gate < editor < inventory < begin < create < rename < cleanup

    reconcile = response_body.index('if (req.mode == "reconcile")')
    reconcile_branch = _block_after(response_body, 'if (req.mode == "reconcile")')
    assert inventory < reconcile < begin
    assert "return response;" in reconcile_branch
    assert all(
        mutation not in reconcile_branch
        for mutation in (
            "BeginEntityAction(",
            "EndEntityAction(",
            "CreateEntity(",
            "DeleteEntity(",
            "RenameEntity(",
            "SetVariableValue(",
        )
    )


def test_scale_uses_checked_editor_source_writes_inside_cleanup_responsibility() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    response_body = _block_after(
        _class_body(source, "EnfusionMCP_VegetationApply"),
        "override JsonApiStruct GetResponse",
    )
    begin = response_body.index('api.BeginEntityAction("EnfusionMCP vegetation')
    assert response_body.index("req.scaleMin <= 0 || req.scaleMin > req.scaleMax") < begin
    assert response_body.index("req.scale[scaleIndex] < req.scaleMin") < begin
    assert response_body.index("req.scale[scaleIndex] > req.scaleMax") < begin
    assert '"UNSUPPORTED_SCALE"' not in response_body
    assert "req.scaleMin != 1.0" not in response_body
    cleanup_ownership = response_body.index("created.Insert(source);")
    setter = response_body.index('api.SetVariableValue(source, null, "scale",')
    verification = response_body.index(
        "if (!EntityMatches(api, source, req, createIndex, layerId))"
    )
    rollback = response_body.index("if (createFailed)")
    end = response_body.index('api.EndEntityAction("EnfusionMCP vegetation "')
    assert begin < cleanup_ownership < setter < verification < rollback < end
    setter_failure = _block_after(
        response_body,
        'if (!api.SetVariableValue(source, null, "scale", req.scale[createIndex].ToString()))',
    )
    assert "createFailed = true;" in setter_failure
    assert "break;" in setter_failure
    assert 'source.Get("scale", currentSourceScale)' in response_body
    assert "Math.AbsFloat(currentSourceScale - req.scale[createIndex]) > SCALE_EPSILON" in (
        response_body
    )
    matches = _block_after(source, "static bool EntityMatches")
    assert 'source.Get("scale", sourceScale)' in matches
    assert "Math.AbsFloat(sourceScale - req.scale[index]) > SCALE_EPSILON" in matches
    assert "Math.AbsFloat(actualScale - req.scale[index]) > SCALE_EPSILON" in matches
    for forbidden in (
        ".SetScale(",
        ".SetOrigin(",
        ".SetAngles(",
        ".SetYawPitchRoll(",
    ):
        assert forbidden not in source


def test_apply_uses_finite_exact_and_circular_transform_comparison() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    entity_matches = _block_after(source, "static bool EntityMatches")
    circular = _block_after(source, "static float CircularYawDifference")
    assert "while (difference >= 360.0)" in circular
    assert "if (difference > 180.0)" in circular
    assert "entity.GetYawPitchRoll()" in entity_matches
    assert "OrientationMatches(yawPitchRoll, req.yaw[index])" in entity_matches
    assert "IsFiniteVector(position)" in entity_matches
    assert "IsFiniteBounded(actualScale)" in entity_matches
    assert "ancestor.GetResourceName() != req.prefabs[index]" in entity_matches
    assert ".GetResourceName().GetPath()" not in source


def test_yaw_source_api_and_orientation_axes_match_official_documented_contract() -> None:
    """Source/API regression, not execution of Enforce or proof of engine transforms.

    Official IEntity documents GetYawPitchRoll as yaw/pitch/roll and GetAngles
    as X/Y/Z. Bohemia's SampleWorldEditorTool writes yaw to angleY after
    CreateEntity(..., vector.Zero). This checks those actual call sites.
    """

    source = _source("EnfusionMCP_VegetationApply.c")
    assert ".GetAngles()" not in source
    orientation = _block_after(source, "static bool OrientationMatches")
    assert "IsFiniteVector(yawPitchRoll)" in orientation
    comparisons = re.findall(
        r"CircularYawDifference\(yawPitchRoll\[(\d)\], ([^)]+)\) <= TRANSFORM_EPSILON",
        orientation,
    )
    assert comparisons == [("0", "plannedYaw"), ("1", "0"), ("2", "0")]

    response = _block_after(source, "override JsonApiStruct GetResponse")
    creation = response[response.index("IEntitySource source = api.CreateEntity(") :]
    create_arguments = creation[: creation.index(");")]
    assert "vector.Zero" in create_arguments
    assert "req.yaw" not in create_arguments
    cleanup_ownership = response.index("created.Insert(source);")
    setter = response.index('api.SetVariableValue(source, null, "angleY",')
    assert cleanup_ownership < setter
    failure = _block_after(
        response,
        'if (!api.SetVariableValue(source, null, "angleY", req.yaw[createIndex].ToString()))',
    )
    assert "createFailed = true;" in failure
    assert "break;" in failure
    assert 'source.Get("angleY", currentSourceYaw)' in response
    assert "CircularYawDifference(currentSourceYaw, req.yaw[createIndex]) > TRANSFORM_EPSILON" in (
        response
    )


def test_apply_requires_exact_observed_target_before_inspecting_entities() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    response = _block_after(source, "override JsonApiStruct GetResponse")
    assert "ALLOWED_WORLD" not in source
    assert not re.search(r'"[^"\n]*\.ent"', source)

    empty_world = _block_after(response, 'if (req.worldPath == ""')
    assert 'Fail(response, "INVALID_WORLD",' in empty_world
    assert "return response;" in empty_world
    assert response.index('if (req.worldPath == ""') < response.index(
        "CheckTarget(api, req, snapshot)"
    )
    assert not re.search(r"req\.world(?:Absolute)?Path\s*=(?!=)", response)

    delegated = _block_after(source, "static string CheckTarget(")
    assert "return snapshot.CheckTarget(" in delegated
    assert _call_arguments(delegated, "snapshot.CheckTarget") == [EXPECTED_TARGET_ARGS]

    context = _source("EnfusionMCP_GetContext.c")
    target = _block_after(context, "string CheckTarget(")
    assert "string code = CheckEditState(api);" in target
    guards = (
        ('if (code != "")', "return code;"),
        ("if (!ReadWorld(api)", 'return "PROJECT_UNVERIFIED";'),
        (
            "if (worldPath != expectedWorld || subscene < 0 || subscene != expectedSubscene)",
            'return "STALE_WORLD";',
        ),
        ("if (worldAbsolutePath != expectedAbsolutePath)", 'return "STALE_PROJECT";'),
        ("api.GetSubsceneLayerId(subscene, targetLayer)", None),
        (
            "api.GetSubsceneLayerPath(subscene, observedLayerId) != targetLayer",
            'return "LAYER_NOT_FOUND";',
        ),
        ("if (observedLayerId != targetLayerId)", 'return "STALE_LAYER";'),
    )
    positions = [target.index(marker) for marker, _ in guards]
    assert positions == sorted(positions)
    for (marker, failure), index in zip(guards, positions, strict=True):
        if failure is not None:
            assert failure in target[index : target.index(";", index + len(marker)) + 1]


def test_apply_rechecks_editor_terrain_layer_and_conflicts_before_begin() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    response = _block_after(source, "override JsonApiStruct GetResponse")
    begin = response.index('api.BeginEntityAction("EnfusionMCP vegetation')
    required_before_begin = (
        "api.TryGetTerrainSurfaceY(",
        "SCR_TerrainHelper.GetTerrainNormal(",
        "BoundsAreFiniteAndOrdered(boundsMin, boundsMax)",
        "!IsFiniteBounded(currentY)",
        "IsFiniteVector(normalPosition)",
        "IsFiniteVector(normal)",
        "IsFiniteBounded(normalLength)",
        "IsFiniteBounded(normalizedY)",
        "SPACING_VIOLATION",
        "PARTIAL_OPERATION",
        "ENTITY_CONFLICT",
    )
    assert all(response.index(token) < begin for token in required_before_begin)
    assert "CreateSubsceneLayer(" not in source
    assert "targetLayer = 0" not in source

    last_target = response.rindex("code = CheckTarget(api, req, snapshot);", 0, begin)
    last_selection = response.rindex("snapshot.CheckActiveSelection(", 0, begin)
    last_world = response.rindex("if (api != worldEditor.GetApi() || world != api.GetWorld())")
    assert response.index('if (req.mode == "reconcile")') < last_world
    assert response.index("SPACING_VIOLATION") < last_world < last_target < last_selection < begin
    failure = _block_after(response[last_selection:begin], 'if (code != "")')
    assert "Fail(response, code," in failure
    assert "return response;" in failure

    expected_args = ("api", "layerId", *EXPECTED_SELECTION_ARGS)
    assert _call_arguments(response, "snapshot.CheckActiveSelection") == [expected_args] * 2
    assert _call_arguments(
        _block_after(response, 'if (req.mode == "create")'), "snapshot.CheckActiveSelection"
    ) == [expected_args]

    context = _source("EnfusionMCP_GetContext.c")
    selection = _block_after(context, "string CheckActiveSelection(")
    assert (
        selection.index("api.GetCurrentEntityLayerId() != targetLayerId")
        < selection.index("api.IsEntityLayerLockedHierarchy(subscene, targetLayerId)")
        < selection.index("api.GetSelectedEntitiesCount() != 1")
    )
    assert "selectedSource.GetName() != selectedName" in selection
    assert "selectedSource.GetClassName() != selectedClass" in selection
    assert "!polygon.IsClosed()" in selection
    assert (
        'if (ReadShapeWorldPoints(polygon, observedPoints) != ""'
        ' || !RingMatches(observedPoints, expectedPoints)) return "STALE_SHAPE";'
    ) in " ".join(selection.split())


def test_reconcile_checks_editor_stability_then_skips_create_only_preflight() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    response_body = _block_after(
        _class_body(source, "EnfusionMCP_VegetationApply"),
        "override JsonApiStruct GetResponse",
    )
    target_call = "code = CheckTarget(api, req, snapshot);"
    first_target = response_body.index(target_call)
    inventory = response_body.index("if (!inventory.Scan(api))")
    name_check = response_body.index("inventory.Find(req.entityNames[existingIndex])", inventory)
    same_world = response_body.index("if (api != worldEditor.GetApi() || world != api.GetWorld())")
    second_target = response_body.index(target_call, first_target + len(target_call))
    changed_count = "if (api.GetEditorEntityCount() != inventory.editorEntityCount)"
    stable_inventory = response_body.index(changed_count)
    classification = response_body.index("response.matchingCount = matchingCount;")
    reconcile_exit = response_body.index('if (req.mode == "reconcile")')
    terrain_bounds = response_body.index("worldEditor.GetTerrainBounds(")
    terrain_sample = response_body.index("api.TryGetTerrainSurfaceY(")
    spacing = response_body.index("SPACING_VIOLATION")
    begin = response_body.index('api.BeginEntityAction("EnfusionMCP vegetation')

    assert first_target < inventory <= name_check < same_world < second_target < stable_inventory
    assert stable_inventory < classification < reconcile_exit < terrain_bounds
    assert terrain_bounds < terrain_sample < spacing < begin
    assert spacing < response_body.rindex(changed_count, 0, begin)
    for phase in (
        response_body[first_target:inventory],
        response_body[second_target:classification],
    ):
        failure = _block_after(phase, 'if (code != "")')
        assert "Fail(response, code," in failure
        assert "return response;" in failure
    for marker in (
        "if (!inventory.Scan(api))",
        "if (!entry)",
        changed_count,
    ):
        failure = _block_after(response_body, marker)
        assert 'Fail(response, "EDITOR_BUSY",' in failure
        assert "return response;" in failure

    context = _source("EnfusionMCP_GetContext.c")
    edit_state = _block_after(context, "static string CheckEditState(")
    for guard, code in (
        ("if (api.IsGameMode())", "EDIT_MODE_REQUIRED"),
        ("if (api.IsPrefabEditMode())", "PREFAB_MODE_FORBIDDEN"),
        ("if (api.IsDoingEditAction() || api.UndoOrRedoIsRestoring())", "EDITOR_BUSY"),
        ("if (!api.GetWorld())", "WORLD_UNAVAILABLE"),
    ):
        assert re.search(rf'{re.escape(guard)}\s+return "{code}";', edit_state)

    reconcile_return = _block_after(response_body, 'if (req.mode == "reconcile")')
    assert "return response;" in reconcile_return
    reconciliation_region = response_body[inventory:reconcile_exit] + reconcile_return
    assert re.search(r"if \(entry\.multiplicity == 0\)\s+continue;", reconciliation_region)
    assert (
        "if (entry.multiplicity == 1 && EntityMatches(api, entry.uniqueSource, req, existingIndex, "
        "layerId))" in reconciliation_region
    )
    assert re.search(r"matchingCount\+\+;\s+else\s+entityConflict = true;", reconciliation_region)
    conflict = _block_after(reconciliation_region, "if (entityConflict)")
    assert '"ENTITY_CONFLICT"' in conflict and '"CHANGED"' in conflict
    assert "return response;" in conflict
    for state in ('"COMPLETE"', '"PARTIAL"', '"CHANGED"', '"NONE"'):
        assert state in reconciliation_region
    for create_only in (
        "CheckActiveSelection(",
        "GetSelectedEntity(",
        "GetCurrentEntityLayerId(",
        "IsEntityLayerLockedHierarchy(",
        "GetTerrainBounds(",
        "TryGetTerrainSurfaceY(",
        "GetTerrainNormal(",
        "SPACING_VIOLATION",
        "BeginEntityAction(",
        "CreateEntity(",
        "DeleteEntity(",
        "RenameEntity(",
    ):
        assert create_only not in reconciliation_region


def test_apply_inventory_scans_once_per_observation_phase() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    assert len(re.findall(r"\bGetEditorEntity\s*\(", source)) == 1
    inventory = _class_body(source, "EnfusionMCP_VegetationInventory")
    scan = _block_after(inventory, "bool Scan(")
    assert len(re.findall(r"\b(?:for|foreach|while)\s*\(", scan)) == 1
    scan_loop = _block_after(scan, "for (int entityIndex = 0;")
    assert "entityIndex < editorEntityCount; entityIndex++" in scan
    assert "api.GetEditorEntity(entityIndex)" in scan_loop
    assert re.search(r"if \(editorEntityCount < 0\)\s+return false;", scan)
    assert re.search(
        r"if \(!candidate \|\| \(removedSources && removedSources\.Contains\(candidate\)\)\)"
        r"\s+return false;",
        scan_loop,
    )
    assert "return api.GetEditorEntityCount() == editorEntityCount;" in scan
    assert "Find(candidate.GetName())" in scan_loop
    assert "return entries.Get(name);" in _block_after(inventory, "Entry Find(")
    assert "entry.multiplicity++;" in scan_loop
    assert re.search(
        r"if \(entry\.multiplicity == 1\)\s+entry\.uniqueSource = candidate;"
        r"\s+else\s+entry\.uniqueSource = null;",
        scan_loop,
    )

    response = _block_after(source, "override JsonApiStruct GetResponse")
    assert re.findall(r"\b(\w+)\.Scan\(", response) == [
        "inventory",
        "rollbackInventory",
        "postEndInventory",
    ]
    assert response.count("new EnfusionMCP_VegetationInventory(req.entityNames)") == 3
    assert len(re.findall(r"\.Scan\s*\(", source)) == 3

    matches = _block_after(source, "static bool EntityMatches")
    assert "source.GetName() != req.entityNames[index]" in matches
    assert "source.GetSubScene() != req.subscene || source.GetLayerID() != layerId" in matches


def test_post_end_verification_counts_matches_after_any_discrepancy() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    exact_batch = _block_after(source, "static bool VerifyExactBatch")
    loop = "for (int verifyIndex = 0; verifyIndex < req.count; verifyIndex++)"
    assert exact_batch.index("matchingCount = 0;") < exact_batch.index(loop)

    # A missing, duplicate or changed entry at any index leaves later entries eligible.
    assert " ".join(_block_after(exact_batch, loop).split()) == (
        "EnfusionMCP_VegetationInventoryEntry entry = inventory.Find(req.entityNames[verifyIndex]);"
        " if (entry && entry.multiplicity == 1 "
        "&& EntityMatches(api, entry.uniqueSource, req, verifyIndex, layerId)) matchingCount++;"
    )
    assert " ".join(exact_batch.split()).endswith("} return matchingCount == req.count;")

    response = _block_after(source, "override JsonApiStruct GetResponse")
    failure = _block_after(response, "if (!postEndMatches)")
    assert "response.matchingCount = postEndMatchingCount;" in failure
    assert '"POST_COMMIT_VERIFICATION_FAILED"' in failure
    assert '"UNKNOWN"' in failure
    assert "return response;" in failure


def test_apply_has_conservative_rollback_post_end_verification_and_no_save() -> None:
    source = _source("EnfusionMCP_VegetationApply.c")
    response_body = _block_after(
        _class_body(source, "EnfusionMCP_VegetationApply"),
        "override JsonApiStruct GetResponse",
    )
    assert "if (!api.BeginEntityAction(" in source
    cleanup_helper = _block_after(source, "static bool CleanupCreated(")
    assert "IEntitySource source = created[i];" in cleanup_helper
    assert "deleted = false;" in _block_after(cleanup_helper, "if (!source)")
    delete = cleanup_helper.index("if (!api.DeleteEntity(source))")
    track = "rollbackInventory.TrackName(source.GetName());"
    assert cleanup_helper.index(track) < delete
    delete_failure = _block_after(cleanup_helper, "if (!api.DeleteEntity(source))")
    assert "deleted = false;" in delete_failure
    assert track in delete_failure

    begin = response_body.index("api.BeginEntityAction(")
    assert (
        response_body.index(
            "rollbackInventory = new EnfusionMCP_VegetationInventory(req.entityNames);"
        )
        < begin
    )
    created = response_body.index("created.Insert(source);")
    source_tracking = response_body.index("createdSources.Insert(source);")
    rename = response_body.index("api.RenameEntity(source, req.entityNames[createIndex]);")
    assert begin < created < source_tracking < response_body.index(track) < rename
    assert rename < response_body.rindex(track) < response_body.index("if (!renamed || !source)")

    rollback = _block_after(response_body, "if (createFailed)")
    cleanup = rollback.index(
        "bool cleanupSucceeded = CleanupCreated(api, created, rollbackInventory);"
    )
    rollback_end = rollback.index('api.EndEntityAction("EnfusionMCP vegetation rollback")')
    same_target = "IsSameTarget(worldEditor, api, world, req, snapshot)"
    rollback_scan = rollback.index("rollbackInventory.Scan(api, createdSources)")
    rolled_back = rollback.index(
        "response.rollbackVerified = cleanupSucceeded && rollbackObserved;"
    )
    assert cleanup < rollback_end < rollback.index(same_target) < rollback_scan
    assert rollback_scan < rollback.rindex(same_target) < rolled_back
    assert "&& rollbackInventory.editorEntityCount == inventory.editorEntityCount" in rollback
    assert "&& api.GetEditorEntityCount() == rollbackInventory.editorEntityCount" in rollback
    assert "&& !rollbackInventory.foundTrackedName;" in rollback
    assert re.search(
        r'else if \(response\.createdCount == 0\)\s+Fail\(response, "UNKNOWN_OUTCOME",',
        rollback,
    )
    assert '"ROLLBACK_FAILED"' in rollback

    normal_end = response_body.index(
        'bool actionEnded = api.EndEntityAction("EnfusionMCP vegetation "'
    )
    post_end = response_body.index("VerifyExactBatch(api, req, layerId, postEndInventory,")
    post_scan = response_body.index("postEndInventory.Scan(api)")
    assert normal_end < post_scan < post_end
    assert response_body[normal_end:post_end].count("api.EndEntityAction(") == 1
    assert "CleanupCreated(" not in response_body[normal_end:post_end]
    assert "rollbackEnd" not in source
    assert "cleanupAfterEndFailure" not in source
    assert source.count("api.EndEntityAction(") == 2

    assert same_target in response_body[normal_end:post_scan]
    post_end_guard = _block_after(response_body[post_end:], f"if (!{same_target}")
    assert "postEndMatches = false;" in post_end_guard
    assert "postEndMatchingCount = 0;" in post_end_guard
    assert "api.GetEditorEntityCount() != postEndInventory.editorEntityCount" in response_body
    assert '"UNKNOWN_OUTCOME"' in source
    assert "Save(" not in source
    assert "Regenerate" not in source


def test_known_upstream_field_mismatch_names_are_not_reintroduced() -> None:
    schemas = {
        "context": _schema_fields(BridgeContextResponse),
        "terrain": _schema_fields(BridgeTerrainSampleResponse),
        "apply": _schema_fields(BridgeVegetationApplyResponse),
    }
    combined_fields = set().union(*schemas.values())
    # The new contract deliberately uses unambiguous targetLayer/entityNames/
    # selectionCount. It never mixes the old TypeScript/handler pairs below.
    assert (
        not {
            "layerPath",
            "layerID",
            "entityName",
            "name",
            "selectedEntities",
            "selected",
            "totalCount",
            "total",
        }
        & combined_fields
    )

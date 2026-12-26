from __future__ import annotations

import re
from pathlib import Path

import pytest

SOURCE_PATH = (
    Path(__file__).resolve().parents[1]
    / "survey_bridge/Scripts/WorkbenchGame/EnfusionSurvey/EnfusionMCP_ReadScene.c"
)
PACK_FIELDS = re.compile(r'\b(Store\w+|StartArray)\("(\w+)"')
COMMENTS_OR_STRINGS = re.compile(r'//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"')


@pytest.fixture(scope="module")
def source() -> str:
    return SOURCE_PATH.read_text(encoding="utf-8")


def _class_body(source: str, name: str) -> str:
    match = re.search(rf"^class {name} : \w+\n\{{\n(.*?)^\}}", source, re.MULTILINE | re.DOTALL)
    assert match is not None, name
    return match[1]


def _in_order(body: str, *snippets: str) -> None:
    offset = 0
    for snippet in snippets:
        offset = body.index(snippet, offset) + len(snippet)


def test_standalone_endpoint_and_request(source: str) -> None:
    assert "UNVERIFIED_LIVE" in source
    assert re.findall(r"^class (\w+) : NetApiHandler$", source, re.MULTILINE) == [
        "EnfusionMCP_ReadScene"
    ]
    assert "APIFunc: EnfusionMCP_ReadScene" in source
    request = _class_body(source, "EnfusionMCP_SceneRequest")
    assert re.findall(r'\bRegV\("(\w+)"\)', source) == ["protocolVersion", "expectedWorld"]
    assert re.findall(r"^\s*string (\w+);", request, re.MULTILINE) == [
        "protocolVersion",
        "expectedWorld",
    ]
    assert 'PROTOCOL_VERSION = "enfusion-mcp-scene-v1";' in source
    assert "return new EnfusionMCP_SceneRequest();" in source
    assert "response.protocolVersion = PROTOCOL_VERSION;" in source


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("SceneError", {"status": "StoreString", "errorCode": "StoreString"}),
        ("SceneVec3", {"x": "StoreFloat", "y": "StoreFloat", "z": "StoreFloat"}),
        (
            "SceneEntity",
            {
                "className": "StoreString",
                "parentClass": "StoreString",
                "parentIndex": "StoreInteger",
                "childCount": "StoreInteger",
                "shapeKind": "StoreString",
                "closed": "StoreBoolean",
                "pointCount": "StoreInteger",
                "points": "StartArray",
                "inTangents": "StartArray",
                "outTangents": "StartArray",
            },
        ),
        (
            "SceneResponse",
            {
                "status": "StoreString",
                "protocolVersion": "StoreString",
                "worldPath": "StoreString",
                "worldAbsolutePath": "StoreString",
                "subscene": "StoreInteger",
                "cameraPosition": "StoreObject",
                "cameraDirection": "StoreObject",
                "selectionCount": "StoreInteger",
                "selection": "StartArray",
            },
        ),
    ],
)
def test_exact_packed_fields(source: str, name: str, fields: dict[str, str]) -> None:
    body = _class_body(source, "EnfusionMCP_" + name)
    assert "override void OnPack()" in body
    assert sorted(PACK_FIELDS.findall(body)) == sorted(
        (operation, name) for name, operation in fields.items()
    )
    assert "if (" not in body
    assert body.count("EndArray();") == list(fields.values()).count("StartArray")


def test_unconditional_arrays_use_matching_order_and_cardinality(source: str) -> None:
    for class_name, fields in (
        ("EnfusionMCP_SceneResponse", ("selection",)),
        ("EnfusionMCP_SceneEntity", ("points", "inTangents", "outTangents")),
    ):
        body = _class_body(source, class_name)
        for field in fields:
            _in_order(body, f"{field} = {{}};", f'StartArray("{field}");')
            assert re.search(
                rf'StartArray\("{field}"\);\s*'
                rf"foreach \(\w+ (\w+) : {field}\)\s*ItemObject\(\1\);\s*EndArray\(\);",
                body,
            )
    assert 'StoreInteger("selectionCount", selection.Count());' in source


def test_validate_mode_version_world_and_selection_budget_before_scene_reads(source: str) -> None:
    assert "MAX_WORLD_PATH_LENGTH = 512;" in source
    assert "MAX_WORLD_ABSOLUTE_PATH_LENGTH = 4096;" in source
    assert "MAX_SELECTION = 64;" in source
    assert "MAX_CLASS_LENGTH = 128;" in source
    _in_order(
        source,
        "EnfusionMCP_SceneRequest.Cast(request)",
        "typedRequest.expectedWorld.Length() > MAX_WORLD_PATH_LENGTH",
        "typedRequest.protocolVersion != PROTOCOL_VERSION",
        "Workbench.GetModule(WorldEditor)",
        "if (!worldEditor)",
        "worldEditor.GetApi()",
        "if (!api)",
        "api.IsGameMode()",
        "api.IsPrefabEditMode()",
        "api.IsDoingEditAction() || api.UndoOrRedoIsRestoring()",
        "if (!api.GetWorld())",
        "api.GetWorldPath(worldPath)",
        "worldPath != typedRequest.expectedWorld || subscene < 0",
        "ReadAbsoluteWorldPath(worldPath, worldAbsolutePath)",
        "api.GetSelectedEntitiesCount()",
        "selectionCount < 0 || selectionCount > MAX_SELECTION",
        "SCR_WorldEditorToolHelper.GetWorldEditorCameraPosition(cameraDirection)",
        "api.GetSelectedEntity(index)",
        "api.SourceToEntity(source)",
    )
    assert "Workbench.GetAbsolutePath(worldPath, absolutePath, true)" in source
    assert "absolutePath.Length() > MAX_WORLD_ABSOLUTE_PATH_LENGTH" in source
    assert "!IsFiniteVector(cameraPosition) || !IsFiniteVector(cameraDirection)" in source
    assert "cameraDirection[0] == 0 && cameraDirection[1] == 0 && cameraDirection[2] == 0" in source


def test_read_native_geometry_with_bounded_total_and_source_hierarchy(source: str) -> None:
    assert "MAX_POINTS = 1024;" in source
    assert "MAX_COORDINATE = 1000000.0;" in source
    assert "value == value && Math.AbsFloat(value) <= MAX_COORDINATE" in source
    assert "parentIndex = -1;" in source
    assert 'shapeKind = "none";' in source
    _in_order(
        source,
        "api.GetSelectedEntity(index)",
        "if (!source || sources.Find(source) != -1)",
        "sources.Insert(source)",
        "int remainingPoints = MAX_POINTS",
        "foreach (IEntitySource source : sources)",
        "if (!entity)",
        "entry.className = source.GetClassName()",
        "entry.childCount = source.GetNumChildren()",
        "entry.className.Length() > MAX_CLASS_LENGTH",
        "BaseContainer parent = source.GetParent()",
        "entry.parentClass = parent.GetClassName()",
        "entry.parentClass.Length() > MAX_CLASS_LENGTH",
        "BaseContainer selectedContainer = sources[parentIndex]",
        "if (selectedContainer == parent)",
        "entry.parentIndex = parentIndex",
        "ReadShape(entity, entry, remainingPoints)",
        "remainingPoints -= entry.pointCount",
        "response.selection.Insert(entry)",
        "if (!SelectionIsConsistent(response.selection))",
        "return response;",
    )
    assert "selection[parentIndex].className != selection[index].parentClass" in source
    assert "selectedChildren[parentIndex] > selection[parentIndex].childCount" in source
    assert "if (depth >= count)" in source
    _in_order(
        source,
        "SplineShapeEntity.Cast(entity)",
        "PolylineShapeEntity.Cast(entity)",
        'entry.shapeKind = "spline"',
        'entry.shapeKind = "polyline"',
        "int pointCount = shape.GetPointCount()",
        "if (pointCount < 0 || pointCount > remainingPoints)",
        "shape.GetPointsPositions(positions)",
        "if (positions.Count() != pointCount)",
        "entry.closed = shape.IsClosed()",
        "!IsFiniteVector(position)",
        "entry.points.Insert(new EnfusionMCP_SceneVec3(position))",
        "if (spline)",
        "spline.GetTangents(index, inTangent, outTangent)",
        "!IsFiniteVector(inTangent) || !IsFiniteVector(outTangent)",
        "entry.inTangents.Insert(new EnfusionMCP_SceneVec3(inTangent))",
        "entry.outTangents.Insert(new EnfusionMCP_SceneVec3(outTangent))",
    )


def test_rejections_use_only_fixed_codes(source: str) -> None:
    assert 'StoreString("status", "ok");' in source
    assert 'StoreString("status", "error");' in source
    constructor_arguments = set(re.findall(r"new EnfusionMCP_SceneError\(([^()]*)\)", source))
    assert constructor_arguments == {
        '"INVALID_REQUEST"',
        '"PROTOCOL_MISMATCH"',
        '"WORLD_EDITOR_NOT_RUNNING"',
        '"WORLD_EDITOR_API_UNAVAILABLE"',
        '"EDIT_MODE_REQUIRED"',
        '"PREFAB_MODE_FORBIDDEN"',
        '"EDITOR_BUSY"',
        '"WORLD_UNAVAILABLE"',
        '"STALE_WORLD"',
        '"PROJECT_UNVERIFIED"',
        '"CAMERA_UNAVAILABLE"',
        '"SELECTION_LIMIT"',
        '"SELECTION_UNAVAILABLE"',
        "code",
    }
    _in_order(
        source,
        "string code = ReadShape(entity, entry, remainingPoints);",
        'if (code != "")',
        "return new EnfusionMCP_SceneError(code);",
    )
    assert set(re.findall(r'\breturn "([A-Z_]+)";', source)) == {
        "SHAPE_LIMIT",
        "SHAPE_UNAVAILABLE",
        "INVALID_SHAPE_COORDINATE",
    }


def test_handler_calls_only_fixed_reads_and_local_serialization(source: str) -> None:
    code = COMMENTS_OR_STRINGS.sub("", source)
    calls = set(re.findall(r"\b(?:\w+\.)?\w+(?=\s*\()", code))
    assert calls == {
        "EndArray",
        "EnfusionMCP_SceneEntity",
        "EnfusionMCP_SceneError",
        "EnfusionMCP_SceneRequest",
        "EnfusionMCP_SceneRequest.Cast",
        "EnfusionMCP_SceneResponse",
        "EnfusionMCP_SceneVec3",
        "GetRequest",
        "GetResponse",
        "IsFiniteCoordinate",
        "IsFiniteVector",
        "ItemObject",
        "Math.AbsFloat",
        "OnPack",
        "PolylineShapeEntity.Cast",
        "ReadAbsoluteWorldPath",
        "ReadShape",
        "RegV",
        "SCR_WorldEditorToolHelper.GetWorldEditorCameraPosition",
        "SelectionIsConsistent",
        "ShapeEntity.Cast",
        "SplineShapeEntity.Cast",
        "StartArray",
        "StoreBoolean",
        "StoreFloat",
        "StoreInteger",
        "StoreObject",
        "StoreString",
        "Vector",
        "Workbench.GetAbsolutePath",
        "Workbench.GetModule",
        "absolutePath.Length",
        "absolutePath.Replace",
        "absolutePath.Substring",
        "api.GetCurrentSubScene",
        "api.GetSelectedEntitiesCount",
        "api.GetSelectedEntity",
        "api.GetWorld",
        "api.GetWorldPath",
        "api.IsDoingEditAction",
        "api.IsGameMode",
        "api.IsPrefabEditMode",
        "api.SourceToEntity",
        "api.UndoOrRedoIsRestoring",
        "className.Length",
        "drive.ToAscii",
        "drive.ToUpper",
        "expectedWorld.Length",
        "expectedWorld.StartsWith",
        "for",
        "foreach",
        "if",
        "inTangents.Insert",
        "outTangents.Insert",
        "parent.GetClassName",
        "parentClass.Length",
        "points.Insert",
        "positions.Count",
        "selectedChildren.Resize",
        "selection.Count",
        "selection.Insert",
        "shape.GetPointCount",
        "shape.GetPointsPositions",
        "shape.IsClosed",
        "source.GetClassName",
        "source.GetNumChildren",
        "source.GetParent",
        "sources.Find",
        "sources.Insert",
        "spline.GetTangents",
        "worldEditor.GetApi",
    }

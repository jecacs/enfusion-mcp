from __future__ import annotations

from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from enfusion_mcp.config import ServerConfig
from enfusion_mcp.net_api import JsonValue, NetApiClient, WorkbenchApiError
from enfusion_mcp.scene import SceneSnapshotOutput, SceneUnavailableError, scene_snapshot

_WORLD = "$synthetic:Worlds/Map.ent"
_WORLD_ABSOLUTE = r"C:\synthetic-addon\Worlds\Map.ent"
_PRIVATE = "/private/synthetic/editor-diagnostic"


@pytest.fixture
def config(tmp_path: Path) -> ServerConfig:
    prefix = tmp_path / "synthetic-prefix"
    drive = prefix / "drive_c"
    project = drive / "synthetic-addon"
    (project / "Worlds").mkdir(parents=True)
    (project / "Worlds" / "Map.ent").touch()
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices/c:").symlink_to(drive, target_is_directory=True)
    return ServerConfig.from_env(
        {
            "ENFUSION_PLATFORM_MODE": "native-linux-proton",
            "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
            "ENFUSION_PROTON_PREFIX": str(prefix),
            "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
            "ENFUSION_WORKBENCH_PORT": "5775",
            "ENFUSION_PROJECT_HOST_PATH": str(project),
            "ENFUSION_PROJECT_ENGINE_PATH": r"C:\synthetic-addon",
            "ENFUSION_ALLOWED_WORLD": _WORLD,
            "ENFUSION_SAFE_MODE": "1",
            "ENFUSION_STATE_DIR": str(tmp_path / "state"),
        }
    )


def vector(x: float = -1.25, y: float = 2.5, z: float = 0.0) -> dict[str, JsonValue]:
    return {"x": x, "y": y, "z": z}


def entry(**overrides: JsonValue) -> dict[str, JsonValue]:
    return {
        "className": "GenericEntity",
        "parentClass": "",
        "parentIndex": -1,
        "childCount": 0,
        "shapeKind": "none",
        "closed": False,
        "pointCount": 0,
        "points": [],
        "inTangents": [],
        "outTangents": [],
        **overrides,
    }


def reply(*selection: dict[str, JsonValue], **overrides: JsonValue) -> dict[str, JsonValue]:
    return {
        "status": "ok",
        "protocolVersion": "enfusion-mcp-scene-v1",
        "worldPath": _WORLD,
        "worldAbsolutePath": _WORLD_ABSOLUTE,
        "subscene": 2,
        "cameraPosition": {"x": 1_000_000, "y": 2, "z": -1_000_000},
        "cameraDirection": vector(),
        "selectionCount": len(selection),
        "selection": list(selection),
        **overrides,
    }


def stub_client(config: ServerConfig, payload: JsonValue) -> Mock:
    client = Mock(spec=NetApiClient)
    client.workbench_address = config.workbench_address
    client.call.return_value = payload
    return client


async def test_empty_snapshot_uses_only_the_fixed_request_and_verified_world(
    config: ServerConfig,
) -> None:
    client = stub_client(config, reply())

    snapshot = await scene_snapshot(cast(NetApiClient, client), config)

    client.call.assert_awaited_once_with(
        "EnfusionMCP_ReadScene",
        {"protocolVersion": "enfusion-mcp-scene-v1", "expectedWorld": _WORLD},
    )
    assert snapshot.ok is snapshot.project_verified is True
    assert snapshot.world_path == _WORLD
    assert snapshot.subscene == 2
    assert snapshot.camera_position.model_dump() == vector(1_000_000, 2, -1_000_000)
    assert snapshot.camera_direction.model_dump() == vector()
    assert snapshot.selection_count == 0
    assert snapshot.selection == []
    assert not config.state_dir.path.exists()
    rendered = snapshot.model_dump(mode="json", by_alias=True)
    assert rendered.keys() == {
        "ok",
        "project_verified",
        "world_path",
        "subscene",
        "camera_position",
        "camera_direction",
        "selection_count",
        "selection",
        "limitations",
    }
    assert _WORLD_ABSOLUTE not in repr(rendered)


async def test_preserves_mixed_selection_hierarchy_and_native_shape_values(
    config: ServerConfig,
) -> None:
    generator = entry(className="ForestGeneratorEntity", parentClass="SplineShape", parentIndex=1)
    spline = entry(
        className="SplineShape",
        childCount=2,
        shapeKind="spline",
        closed=True,
        pointCount=2,
        points=[vector(), vector(0.0, -5.0, 7.5)],
        inTangents=[vector(0.0, -2.0, 0.0), vector(0.0, 0.0, -4.0)],
        outTangents=[vector(4.0, 6.0, 3.0), vector(8.0, 1.0, 4.0)],
    )
    polyline = entry(
        className="PolylineShape",
        parentClass="UnselectedEntity",
        shapeKind="polyline",
        pointCount=1,
        points=[vector(3.0, 2.0, 1.0)],
    )
    client = stub_client(config, reply(generator, spline, polyline))

    snapshot = await scene_snapshot(cast(NetApiClient, client), config)

    assert snapshot.selection_count == 3
    assert [item.class_name for item in snapshot.selection] == [
        "ForestGeneratorEntity",
        "SplineShape",
        "PolylineShape",
    ]
    assert [item.parent_index for item in snapshot.selection] == [1, -1, -1]
    assert [item.parent_class for item in snapshot.selection] == [
        "SplineShape",
        "",
        "UnselectedEntity",
    ]
    assert snapshot.model_dump(mode="json", by_alias=True)["selection"][1] == {
        "class_name": "SplineShape",
        "parent_class": "",
        "parent_index": -1,
        "child_count": 2,
        "shape_kind": "spline",
        "closed": True,
        "point_count": 2,
        "points": spline["points"],
        "in_tangents": spline["inTangents"],
        "out_tangents": spline["outTangents"],
    }
    assert any("coordinate frame" in line and "unverified" in line for line in snapshot.limitations)
    assert (
        SceneSnapshotOutput.model_json_schema(mode="serialization")["$defs"]["SceneSelectionEntry"][
            "properties"
        ].keys()
        == snapshot.model_dump()["selection"][1].keys()
    )


async def test_accepts_the_exact_selection_and_shape_budgets(config: ServerConfig) -> None:
    name = "C" * 128
    selection = [
        entry(className=name, parentClass=name, parentIndex=index + 1, childCount=int(index > 0))
        for index in range(63)
    ]
    points: list[JsonValue] = [vector() for _ in range(1024)]
    selection.append(
        entry(
            className=name,
            childCount=1,
            shapeKind="spline",
            pointCount=1024,
            points=points,
            inTangents=points,
            outTangents=points,
        )
    )
    client = stub_client(config, reply(*selection))

    snapshot = await scene_snapshot(cast(NetApiClient, client), config)

    assert snapshot.selection_count == 64
    assert snapshot.selection[62].parent_index == 63
    assert snapshot.selection[63].point_count == 1024


async def test_wrong_client_target_fails_before_any_call(config: ServerConfig) -> None:
    client = stub_client(config, reply())
    client.workbench_address = ("127.0.0.1", 5776)

    with pytest.raises(ValueError, match="NET API client target does not match"):
        await scene_snapshot(cast(NetApiClient, client), config)

    client.call.assert_not_awaited()


async def test_explicit_error_sanitizes_the_code_and_ignores_diagnostics(
    config: ServerConfig,
) -> None:
    client = stub_client(config, {"status": "error", "errorCode": _PRIVATE, "detail": _PRIVATE})

    with pytest.raises(SceneUnavailableError, match=r"^Scene bridge rejected the read$") as caught:
        await scene_snapshot(cast(NetApiClient, client), config)

    assert _PRIVATE not in repr(caught.value)
    assert caught.value.__cause__ is None


async def test_propagates_transport_error(config: ServerConfig) -> None:
    error = WorkbenchApiError("MissingFunction", _PRIVATE)
    client = stub_client(config, None)
    client.call.side_effect = error

    with pytest.raises(WorkbenchApiError) as caught:
        await scene_snapshot(cast(NetApiClient, client), config)

    assert caught.value is error
    client.call.assert_awaited_once()


async def test_world_name_must_match_exact_configured_resource(config: ServerConfig) -> None:
    client = stub_client(config, reply(worldPath="$elsewhere:Worlds/Map.ent"))

    with pytest.raises(
        ValueError, match=r"^Scene bridge world does not match the configured world$"
    ):
        await scene_snapshot(cast(NetApiClient, client), config)


async def test_identical_world_file_in_another_project_copy_is_rejected(
    config: ServerConfig,
) -> None:
    duplicate = config.project_host_path.path.parent / "private-addon-copy" / "Worlds" / "Map.ent"
    duplicate.parent.mkdir(parents=True)
    duplicate.hardlink_to(config.project_host_path.path / "Worlds" / "Map.ent")
    client = stub_client(config, reply(worldAbsolutePath=r"C:\private-addon-copy\Worlds\Map.ent"))

    with pytest.raises(ValueError, match=r"^Scene bridge project could not be verified$") as caught:
        await scene_snapshot(cast(NetApiClient, client), config)

    assert "private-addon-copy" not in repr(caught.value)
    assert caught.value.__cause__ is None


async def test_missing_world_file_cannot_verify_project(config: ServerConfig) -> None:
    (config.project_host_path.path / "Worlds" / "Map.ent").unlink()
    client = stub_client(config, reply())

    with pytest.raises(ValueError, match=r"^Scene bridge project could not be verified$"):
        await scene_snapshot(cast(NetApiClient, client), config)


@pytest.mark.parametrize(
    "payload",
    [None, [], {}, {"status": "error"}, {"status": "error", "errorCode": True}],
)
async def test_missing_or_malformed_envelopes_fail_as_invalid_responses(
    config: ServerConfig, payload: JsonValue
) -> None:
    client = stub_client(config, payload)

    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$") as caught:
        await scene_snapshot(cast(NetApiClient, client), config)

    assert type(caught.value) is ValueError


@pytest.mark.parametrize("required", list(reply()))
async def test_success_requires_every_wire_field(config: ServerConfig, required: str) -> None:
    payload = reply()
    del payload[required]

    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$"):
        await scene_snapshot(cast(NetApiClient, stub_client(config, payload)), config)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "Ok"),
        ("protocolVersion", "enfusion-mcp-scene-v2"),
        ("worldAbsolutePath", _PRIVATE * 150),
        ("subscene", -1),
        ("subscene", False),
        ("subscene", 0.0),
        ("selectionCount", -1),
        ("selectionCount", True),
        ("selectionCount", 1),
        ("selectionCount", 65),
        ("selection", None),
        ("selection", [entry()] * 65),
        ("cameraPosition", [1, 2, 3]),
        ("cameraPosition", {"x": 1, "z": 3}),
        ("cameraPosition", {"x": "1", "y": 2, "z": 3}),
        ("cameraPosition", {"x": True, "y": 2, "z": 3}),
        ("cameraPosition", {"x": 10**400, "y": 2, "z": 3}),
        ("cameraPosition", vector(float("inf"))),
        ("cameraPosition", vector(float("nan"))),
        ("cameraPosition", vector(-1_000_000.01)),
        ("cameraDirection", vector(0.0, -0.0, 0.0)),
        ("cameraDirection", vector(0.0, 1_000_000.01, 0.0)),
        (_PRIVATE, _PRIVATE),
    ],
)
async def test_invalid_success_fields_use_a_fixed_message(
    config: ServerConfig, field: str, value: JsonValue
) -> None:
    payload = reply(**{field: value})

    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$") as caught:
        await scene_snapshot(cast(NetApiClient, stub_client(config, payload)), config)

    assert type(caught.value) is ValueError
    assert _PRIVATE not in repr(caught.value)
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "selected",
    [
        entry(className=""),
        entry(className="c" * 129),
        entry(parentClass="p" * 129),
        entry(parentIndex=-2),
        entry(parentIndex=True),
        entry(parentIndex=1),
        entry(childCount=-1),
        entry(childCount=0.0),
        entry(shapeKind="polygon"),
        entry(closed=1),
        entry(closed=True),
        entry(pointCount=1, points=[vector()]),
        entry(shapeKind="polyline", pointCount=1),
        entry(shapeKind="polyline", pointCount=1025, points=[vector()] * 1025),
        entry(shapeKind="polyline", points=[vector()] * 1025),
        entry(shapeKind="polyline", outTangents=[vector()]),
        entry(shapeKind="spline", pointCount=1, points=[vector()], inTangents=[vector()]),
        entry(shapeKind="spline", pointCount=1, points=[vector(float("-inf"))]),
        entry(shape_kind="none"),
        {key: value for key, value in entry().items() if key != "outTangents"},
    ],
)
async def test_invalid_selection_fields(
    config: ServerConfig, selected: dict[str, JsonValue]
) -> None:
    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$"):
        await scene_snapshot(cast(NetApiClient, stub_client(config, reply(selected))), config)


@pytest.mark.parametrize(
    ("class_name", "shape_kind"),
    [
        ("SplineShapeEntity", "none"),
        ("SplineShapeEntity", "polyline"),
        ("PolylineShapeEntity", "none"),
        ("PolylineShapeEntity", "spline"),
    ],
)
async def test_exact_shape_class_requires_its_matching_kind(
    config: ServerConfig, class_name: str, shape_kind: str
) -> None:
    payload = reply(entry(className=class_name, shapeKind=shape_kind))

    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$"):
        await scene_snapshot(cast(NetApiClient, stub_client(config, payload)), config)


@pytest.mark.parametrize(
    ("class_name", "shape_kind"),
    [
        ("SplineShapeEntity", "spline"),
        ("PolylineShapeEntity", "polyline"),
        ("CustomSplineShapeEntity", "spline"),
        ("CustomPolylineShapeEntity", "polyline"),
        ("CustomEntity", "none"),
    ],
)
async def test_matching_builtin_and_custom_shape_classes_are_accepted(
    config: ServerConfig, class_name: str, shape_kind: str
) -> None:
    payload = reply(entry(className=class_name, shapeKind=shape_kind))

    snapshot = await scene_snapshot(cast(NetApiClient, stub_client(config, payload)), config)

    assert snapshot.selection[0].class_name == class_name
    assert snapshot.selection[0].parent_class == ""
    assert snapshot.selection[0].shape_kind == shape_kind


@pytest.mark.parametrize("field", ["className", "parentClass"])
@pytest.mark.parametrize(
    "label",
    [
        " ",
        " LeadingSpace",
        "TrailingSpace ",
        ".",
        "..",
        _PRIVATE,
        r"Folder\ClassName",
        "C:ClassName",
        "Class\x00Name",
        "Class\nName",
        "Class\u202eName",
    ],
)
async def test_malformed_class_labels_are_rejected(
    config: ServerConfig, field: str, label: str
) -> None:
    payload = reply(entry(**{field: label}))

    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$"):
        await scene_snapshot(cast(NetApiClient, stub_client(config, payload)), config)


@pytest.mark.parametrize(
    "selection",
    [
        [entry(parentIndex=0, parentClass="GenericEntity", childCount=1)],
        [
            entry(parentIndex=1, parentClass="GenericEntity", childCount=1),
            entry(parentIndex=2, parentClass="GenericEntity", childCount=1),
            entry(parentIndex=0, parentClass="GenericEntity", childCount=1),
        ],
        [entry(parentIndex=1, parentClass="OtherClass"), entry(childCount=1)],
        [entry(parentIndex=1, parentClass="GenericEntity"), entry()],
        [
            entry(parentIndex=2, parentClass="GenericEntity"),
            entry(parentIndex=2, parentClass="GenericEntity"),
            entry(childCount=1),
        ],
        [
            entry(shapeKind="polyline", pointCount=512, points=[vector()] * 512),
            entry(shapeKind="polyline", pointCount=513, points=[vector()] * 513),
        ],
    ],
    ids=[
        "self-parent",
        "cycle",
        "wrong-parent-class",
        "zero-children",
        "too-few-children",
        "budget",
    ],
)
async def test_inconsistent_selection_is_rejected(
    config: ServerConfig, selection: list[dict[str, JsonValue]]
) -> None:
    with pytest.raises(ValueError, match=r"^Scene bridge returned an invalid response$"):
        await scene_snapshot(cast(NetApiClient, stub_client(config, reply(*selection))), config)

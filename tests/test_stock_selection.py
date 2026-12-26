from __future__ import annotations

from typing import cast
from unittest.mock import Mock

import pytest

from enfusion_mcp.models import Vec3
from enfusion_mcp.net_api import JsonValue, NetApiClient, WorkbenchApiError
from enfusion_mcp.stock_selection import (
    MAX_PROJECT_NAME_LENGTH,
    MAX_PROJECTS,
    MAX_RESOURCE_NAME_LENGTH,
    MAX_SELECTION_ENTRIES,
    projects_get,
    selection_get,
)

_GENERATOR = "{0123456789ABCDEF}Prefabs/Forest Generator.et"
_NEARBY_PREFAB = "$test_addon:Prefabs/Молодое дерево.et"


def transform(x: float = 11.25) -> list[JsonValue]:
    return [1, 0, 0, 0, 1, 0, 0, 0, 1, x, 2.5, -12.75]


def entity(resource_name: JsonValue = _GENERATOR, x: float = 11.25) -> dict[str, JsonValue]:
    return {"resourceName": resource_name, "transform": transform(x)}


def stub_client(payload: JsonValue) -> Mock:
    client = Mock(spec=NetApiClient)
    client.call.return_value = payload
    return client


async def test_projects_use_actual_wire_key_and_preserve_order() -> None:
    client = stub_client({"Loaded Projects": ["Test Addon", "Baza Łąkowa", "Test Addon"]})

    result = await projects_get(cast(NetApiClient, client))

    client.call.assert_awaited_once_with("GetLoadedProjects")
    assert result.ok is True
    assert result.project_verified is False
    assert result.projects == ["Test Addon", "Baza Łąkowa", "Test Addon"]
    assert result.limitations


async def test_empty_projects_list_is_a_valid_observation() -> None:
    client = stub_client({"Loaded Projects": []})

    result = await projects_get(cast(NetApiClient, client))

    assert result.projects == []
    assert result.project_verified is False


async def test_selection_preserves_duplicates_nearby_entries_and_transform_order() -> None:
    client = stub_client({"entities": [entity(), entity(_NEARBY_PREFAB, x=11.25001), entity()]})

    result = await selection_get(cast(NetApiClient, client))

    client.call.assert_awaited_once_with("GetSelectedEntities")
    assert result.ok is True
    assert result.project_verified is False
    assert result.coverage == "unknown"
    assert result.selection_count is None
    assert result.returned_count == 3
    assert result.limitations
    assert [entry.resource_name for entry in result.entries] == [
        _GENERATOR,
        _NEARBY_PREFAB,
        _GENERATOR,
    ]
    assert [entry.transform for entry in result.entries] == [
        transform(),
        transform(11.25001),
        transform(),
    ]
    assert result.entries[0] == result.entries[2]
    assert result.entries[0].position == Vec3(x=11.25, y=2.5, z=-12.75)
    assert result.entries[1].position.x == 11.25001
    assert result.model_dump(mode="json")["entries"][0] == {
        "resource_name": _GENERATOR,
        "transform": transform(),
        "position": {"x": 11.25, "y": 2.5, "z": -12.75},
    }


@pytest.mark.parametrize("payload", [{}, {"entities": []}], ids=["omitted", "empty-list"])
async def test_missing_or_empty_entities_keep_coverage_unknown(payload: JsonValue) -> None:
    result = await selection_get(cast(NetApiClient, stub_client(payload)))

    assert result.ok is True
    assert result.project_verified is False
    assert result.entries == []
    assert result.returned_count == 0
    assert result.selection_count is None
    assert result.coverage == "unknown"


async def test_same_wire_reply_for_generator_only_and_spline_with_generator() -> None:
    generator_only = stub_client({"entities": [entity()]})
    spline_with_generator = stub_client({"entities": [entity()]})

    generator_result = await selection_get(cast(NetApiClient, generator_only))
    mixed_result = await selection_get(cast(NetApiClient, spline_with_generator))

    assert generator_result == mixed_result
    assert mixed_result.returned_count == 1
    assert mixed_result.selection_count is None
    assert mixed_result.coverage == "unknown"


async def test_omitted_and_empty_resource_names_preserve_unprefabbed_objects() -> None:
    client = stub_client({"entities": [{"transform": transform()}, entity("")]})

    result = await selection_get(cast(NetApiClient, client))

    assert result.returned_count == 2
    assert [entry.resource_name for entry in result.entries] == [None, None]
    assert [entry.transform for entry in result.entries] == [transform(), transform()]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"loadedProjects": ["Test Addon"]},
        {"Loaded Projects": "Test Addon"},
        {"Loaded Projects": [17]},
        {"Loaded Projects": [""]},
        {"Loaded Projects": ["."]},
        {"Loaded Projects": [".."]},
        {"Loaded Projects": ["Addon\t"]},
        {"Loaded Projects": ["addons/Synthetic"]},
        {"Loaded Projects": ["/private/synthetic/addon"]},
        {"Loaded Projects": [r"C:\private\synthetic\addon"]},
        {"Loaded Projects": [r"\\host\share\addon"]},
        {"Loaded Projects": ["C:addon"]},
        {"Loaded Projects": ["P" * (MAX_PROJECT_NAME_LENGTH + 1)]},
        {"Loaded Projects": ["Addon"] * (MAX_PROJECTS + 1)},
        {"Loaded Projects": [], "/private/synthetic/addon": True},
    ],
)
async def test_projects_reject_invalid_responses_with_fixed_message(payload: JsonValue) -> None:
    client = stub_client(payload)

    with pytest.raises(ValueError) as caught:
        await projects_get(cast(NetApiClient, client))

    assert str(caught.value) == "GetLoadedProjects returned an invalid response"
    client.call.assert_awaited_once_with("GetLoadedProjects")


@pytest.mark.parametrize(
    "payload",
    (
        None,
        [],
        {"entities": None},
        {"entities": {}},
        {"entities": [None]},
        {"entities": [{"resourceName": _GENERATOR}]},
        {"entities": [{"transform": transform(), "instanceId": "synthetic-id"}]},
        {"entities": [], "selectionCount": 3},
        {"entities": [], "/private/synthetic/addon": True},
        {"entities": [entity()] * (MAX_SELECTION_ENTRIES + 1)},
        {"entities": [entity(), entity("/private/synthetic/prefab.et")]},
    ),
)
async def test_selection_rejects_malformed_responses_with_fixed_message(payload: JsonValue) -> None:
    client = stub_client(payload)

    with pytest.raises(ValueError) as caught:
        await selection_get(cast(NetApiClient, client))

    assert str(caught.value) == "GetSelectedEntities returned an invalid response"
    client.call.assert_awaited_once_with("GetSelectedEntities")


@pytest.mark.parametrize(
    "raw_transform",
    [
        None,
        "1 0 0 0 1 0 0 0 1 11.25 2.5 -12.75",
        transform()[:-1],
        [*transform(), 0],
        [*transform()[:-1], "-12.75"],
        [*transform()[:-1], True],
        [*transform()[:-1], float("nan")],
        [*transform()[:-1], float("inf")],
        [*transform()[:-1], float("-inf")],
        [*transform()[:-1], 10**400],
    ],
)
async def test_selection_rejects_invalid_transforms(raw_transform: JsonValue) -> None:
    client = stub_client({"entities": [{"transform": raw_transform}]})

    with pytest.raises(ValueError, match="GetSelectedEntities returned an invalid response"):
        await selection_get(cast(NetApiClient, client))


@pytest.mark.parametrize(
    "resource_name",
    [
        None,
        False,
        " ",
        "/private/synthetic/prefab.et",
        r"C:\private\synthetic\prefab.et",
        r"\\host\share\prefab.et",
        "{0123456789ABCDEF}/private/synthetic/prefab.et",
        "{0123456789ABCDEF}../prefab.et",
        "{0123456789ABCDEF}.. /prefab.et",
        "{0123456789ABCDEF}Folder//prefab.et",
        "{0123456789ABCDEF}Folder/prefab.et\x00",
        "{0123456789ABCDEF}Folder/prefab.et\x1b",
        "$test_addon:Folder/prefab.et ",
        "$test_addon:" + "x" * MAX_RESOURCE_NAME_LENGTH + ".et",
    ],
)
async def test_selection_rejects_malformed_resource_names(resource_name: JsonValue) -> None:
    client = stub_client({"entities": [entity(resource_name)]})

    with pytest.raises(ValueError, match="GetSelectedEntities returned an invalid response"):
        await selection_get(cast(NetApiClient, client))


async def test_projects_and_selection_accept_values_at_size_limits() -> None:
    project_name = "P" * MAX_PROJECT_NAME_LENGTH
    projects_client = stub_client({"Loaded Projects": [project_name] * MAX_PROJECTS})
    prefix = "{0123456789ABCDEF}Prefabs/"
    resource_name = prefix + "r" * (MAX_RESOURCE_NAME_LENGTH - len(prefix) - 3) + ".et"
    entities: list[JsonValue] = [entity(resource_name)] * MAX_SELECTION_ENTRIES
    selection_client = stub_client({"entities": entities})

    projects = await projects_get(cast(NetApiClient, projects_client))
    selection = await selection_get(cast(NetApiClient, selection_client))

    assert projects.projects == [project_name] * MAX_PROJECTS
    assert selection.returned_count == MAX_SELECTION_ENTRIES
    assert selection.entries[-1].resource_name == resource_name


async def test_stock_reads_propagate_transport_errors_to_the_integration_boundary() -> None:
    error = WorkbenchApiError("SyntheticError", "synthetic test payload")
    for read in (projects_get, selection_get):
        client = stub_client(None)
        client.call.side_effect = error

        with pytest.raises(WorkbenchApiError) as caught:
            await read(cast(NetApiClient, client))

        assert caught.value is error

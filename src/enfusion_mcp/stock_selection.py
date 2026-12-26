"""Bounded observations from the stock Workbench project and selection handlers."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, Field, ValidationError

from .models import StrictModel, Vec3
from .net_api import NetApiClient
from .path_types import ResourceName

MAX_PROJECTS = 256
MAX_PROJECT_NAME_LENGTH = 128
MAX_SELECTION_ENTRIES = 1024
MAX_RESOURCE_NAME_LENGTH = 512
TRANSFORM_SIZE = 12


def _validate_name_component(value: str) -> str:
    if (
        not value.isprintable()
        or value != value.strip()
        or value.endswith(".")
        or any(character in value for character in '/\\:<>"|?*')
    ):
        raise ValueError("expected a printable relative name component")
    return value


def _validate_resource_name(value: str) -> str:
    resource = ResourceName(value)
    for component in resource.relative_path.split("/"):
        _validate_name_component(component)
    return value


_ProjectName = Annotated[
    str,
    Field(min_length=1, max_length=MAX_PROJECT_NAME_LENGTH),
    AfterValidator(_validate_name_component),
]
_ResourceName = Annotated[
    str,
    Field(min_length=1, max_length=MAX_RESOURCE_NAME_LENGTH),
    AfterValidator(_validate_resource_name),
]
_Transform = Annotated[list[float], Field(min_length=TRANSFORM_SIZE, max_length=TRANSFORM_SIZE)]


class _ProjectsReply(StrictModel):
    projects: list[_ProjectName] = Field(alias="Loaded Projects", max_length=MAX_PROJECTS)


class _SelectionRecord(StrictModel):
    resource_name: _ResourceName | Literal[""] = Field(default="", alias="resourceName")
    transform: _Transform


class _SelectionReply(StrictModel):
    entities: list[_SelectionRecord] = Field(default_factory=list, max_length=MAX_SELECTION_ENTRIES)


class ProjectsOutput(StrictModel):
    """Project names reported by the running Workbench."""

    ok: Literal[True] = True
    project_verified: Literal[False] = False
    projects: list[_ProjectName] = Field(max_length=MAX_PROJECTS)
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Loaded project names alone cannot identify the active addon copy or world."
        ]
    )


class SelectionEntry(StrictModel):
    """One stock record, with a null resource name for an unprefabbed object."""

    resource_name: _ResourceName | None
    transform: _Transform
    position: Vec3


class SelectionOutput(StrictModel):
    """Records from one selection read with explicitly unknown editor coverage."""

    ok: Literal[True] = True
    project_verified: Literal[False] = False
    entries: list[SelectionEntry] = Field(max_length=MAX_SELECTION_ENTRIES)
    returned_count: int = Field(ge=0, le=MAX_SELECTION_ENTRIES)
    selection_count: None = None
    coverage: Literal["unknown"] = "unknown"
    limitations: list[str] = Field(
        default_factory=lambda: [
            "Workbench may omit selected objects, including splines. The total is unknown.",
            "The reply supplies no stable entity IDs or verified project identity.",
            "Positions are the final three transform values. Their coordinate frame is unverified.",
        ]
    )


async def projects_get(client: NetApiClient) -> ProjectsOutput:
    """Read the loaded project names using the fixed stock command."""
    payload = await client.call("GetLoadedProjects")
    try:
        reply = _ProjectsReply.model_validate(payload)
    except ValidationError:
        raise ValueError("GetLoadedProjects returned an invalid response") from None
    return ProjectsOutput(projects=reply.projects)


async def selection_get(client: NetApiClient) -> SelectionOutput:
    """Read the records the stock handler returned for the editor selection."""
    payload = await client.call("GetSelectedEntities")
    try:
        reply = _SelectionReply.model_validate(payload)
    except ValidationError:
        raise ValueError("GetSelectedEntities returned an invalid response") from None

    entries: list[SelectionEntry] = []
    for record in reply.entities:
        x, y, z = record.transform[-3:]
        entries.append(
            SelectionEntry(
                resource_name=record.resource_name or None,
                transform=record.transform,
                position=Vec3(x=x, y=y, z=z),
            )
        )
    return SelectionOutput(entries=entries, returned_count=len(entries))

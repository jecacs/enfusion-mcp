"""Versioned exact vegetation prefab allowlist for the installed build."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import Field

from ._catalog_metadata import (
    BRIDGE_BUILD_ID,
    CATALOG_COMPATIBILITY,
    CATALOG_ENTRIES,
    CATALOG_HASH,
    CATALOG_VERSION,
    CREATE_ENABLED,
)
from .models import CatalogEntry, StrictModel, VegetationCatalogOutput
from .path_types import ResourceName

CATALOG_SCHEMA_VERSION = 1


class CatalogCompatibility(StrictModel):
    """The tested Tools and addon build plus its retained evidence reference."""

    tools_build: str = Field(min_length=1, max_length=128)
    addon_id: str = Field(min_length=1, max_length=128)
    addon_version: str = Field(min_length=1, max_length=128)
    evidence_reference: str = Field(min_length=1, max_length=512)
    evidence_source: Literal["workbench", "fixture"]


def _canonical_catalog_bytes(catalog: VegetationCatalog) -> bytes:
    payload: dict[str, object] = {
        "entries": [entry.model_dump(mode="json") for entry in catalog.entries],
        "schema_version": CATALOG_SCHEMA_VERSION,
        "version": catalog.version,
    }
    if catalog.compatibility is not None:
        payload["compatibility"] = catalog.compatibility.model_dump(mode="json")
    return json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()


@dataclass(frozen=True, slots=True)
class VegetationCatalog:
    """Immutable catalog with exact, nominally validated resource names."""

    version: str
    entries: tuple[CatalogEntry, ...]
    production_ready: bool
    create_enabled: bool = False
    compatibility: CatalogCompatibility | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        resources = [ResourceName(entry.resource_name).value for entry in self.entries]
        if len(resources) != len(set(resources)):
            raise ValueError("catalog resource names must be unique")
        if self.production_ready and not self.entries:
            raise ValueError("a production-ready catalog cannot be empty")
        if type(self.create_enabled) is not bool:
            raise TypeError("catalog create_enabled must be a bool")
        if self.create_enabled and not self.production_ready:
            raise ValueError("creation requires a production-ready catalog")

    @property
    def catalog_hash(self) -> str:
        return hashlib.sha256(_canonical_catalog_bytes(self)).hexdigest()

    def contains(self, resource_name: str) -> bool:
        """Return exact membership; no substring, glob, or normalization."""
        try:
            validated = ResourceName(resource_name)
        except (TypeError, ValueError):
            return False
        return any(entry.resource_name == validated.value for entry in self.entries)

    def as_output(self) -> VegetationCatalogOutput:
        warnings = []
        if not self.production_ready:
            warnings.append(
                "PRODUCTION_CATALOG_UNVERIFIED: no vegetation prefab can be proven from the "
                "read-only reference; planning and apply fail closed"
            )
        elif not self.create_enabled:
            warnings.append("CREATE_DISABLED: this build supports vegetation planning")
        return VegetationCatalogOutput(
            ok=True,
            version=self.version,
            catalog_hash=self.catalog_hash,
            production_ready=self.production_ready,
            create_enabled=self.create_enabled,
            entries=list(self.entries),
            warnings=warnings,
        )


PRODUCTION_CATALOG = VegetationCatalog(
    version=CATALOG_VERSION,
    entries=tuple(
        CatalogEntry(resource_name=resource, label=label, provenance=provenance)
        for resource, label, provenance in CATALOG_ENTRIES
    ),
    production_ready=bool(CATALOG_ENTRIES),
    create_enabled=CREATE_ENABLED,
    compatibility=(
        None
        if CATALOG_COMPATIBILITY is None
        else CatalogCompatibility.model_validate(CATALOG_COMPATIBILITY)
    ),
)
if (PRODUCTION_CATALOG.production_ready and PRODUCTION_CATALOG.compatibility is None) or (
    PRODUCTION_CATALOG.compatibility is not None
    and PRODUCTION_CATALOG.compatibility.evidence_source != "workbench"
):
    raise ValueError("the runtime catalog requires Workbench verification evidence")
if PRODUCTION_CATALOG.catalog_hash != CATALOG_HASH:
    raise ValueError("generated catalog hash does not match the runtime catalog")

__all__ = [
    "BRIDGE_BUILD_ID",
    "CATALOG_SCHEMA_VERSION",
    "CATALOG_VERSION",
    "PRODUCTION_CATALOG",
    "CatalogCompatibility",
    "VegetationCatalog",
]

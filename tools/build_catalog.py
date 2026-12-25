"""Build or check one matched Python and Enforce source artifact offline."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Literal

from pydantic import Field

from enfusion_mcp.bridge_models import BRIDGE_PROTOCOL_VERSION
from enfusion_mcp.catalog import CATALOG_SCHEMA_VERSION, CatalogCompatibility, VegetationCatalog
from enfusion_mcp.models import CatalogEntry, StrictModel
from enfusion_mcp.path_types import ResourceName

Profile = Literal["read-only", "planning", "write"]
_ROOT: Final = Path(__file__).resolve().parents[1]
_DEFAULT_MANIFEST: Final = Path("tools/vegetation_catalog.json")
_PYTHON_PACKAGE: Final = Path("src/enfusion_mcp")
_METADATA: Final = _PYTHON_PACKAGE / "_catalog_metadata.py"
_BRIDGE: Final = Path("bridge/Scripts/WorkbenchGame/EnfusionMCP")
_CONTEXT: Final = _BRIDGE / "EnfusionMCP_GetContext.c"
_TERRAIN: Final = _BRIDGE / "EnfusionMCP_TerrainSample.c"
_APPLY: Final = _BRIDGE / "EnfusionMCP_VegetationApply.c"
_HANDLERS: Final = (_CONTEXT, _TERRAIN, _APPLY)
_PROTOCOL: Final = "enfusion-mcp-bridge-v2"
_READ_ONLY_BUILD_ID: Final = f"{_PROTOCOL}-read-only"
_ALLOWLIST_START: Final = "\t\t// BEGIN GENERATED VEGETATION ALLOWLIST\n"
_ALLOWLIST_END: Final = "\t\t// END GENERATED VEGETATION ALLOWLIST\n"
_BUILD_MANIFEST: Final = Path("artifact.json")


class _ManifestEntry(CatalogEntry):
    resource_type: Literal["entity_prefab"]
    provenance_source: Literal["workbench", "fixture"]


class _CatalogManifest(StrictModel):
    schema_version: int
    version: str = Field(min_length=1, max_length=128)
    compatibility: CatalogCompatibility | None
    entries: list[_ManifestEntry]


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate manifest field {key!r}")
        result[key] = value
    return result


def _read_manifest(path: Path) -> _CatalogManifest:
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_json_object)
    return _CatalogManifest.model_validate(data)


def _require_text(value: str, field: str) -> None:
    if not value or value.strip() != value or not value.isprintable():
        raise ValueError(f"{field} must be nonempty trimmed printable text")


def _catalog_for(
    manifest: _CatalogManifest,
    profile: Profile,
    *,
    fixture: bool = False,
) -> VegetationCatalog:
    if manifest.schema_version != CATALOG_SCHEMA_VERSION:
        raise ValueError("unsupported catalog manifest schema_version")
    _require_text(manifest.version, "version")
    compatibility = manifest.compatibility
    if profile == "read-only":
        if manifest.entries or compatibility is not None:
            raise ValueError("the read-only profile requires the empty default manifest")
        return VegetationCatalog(manifest.version, (), production_ready=False)
    if not manifest.entries or compatibility is None:
        raise ValueError("candidates require resources and tested Tools/addon compatibility")
    expected_source = "fixture" if fixture else "workbench"
    if compatibility.evidence_source != expected_source:
        raise ValueError(f"candidate compatibility evidence must come from {expected_source}")
    for field in ("tools_build", "addon_id", "addon_version", "evidence_reference"):
        _require_text(getattr(compatibility, field), field)

    entries = []
    for entry in manifest.entries:
        if entry.provenance_source != expected_source:
            raise ValueError(f"candidate prefab provenance must come from {expected_source}")
        _require_text(entry.label, "label")
        _require_text(entry.provenance, "provenance")
        resource = ResourceName(entry.resource_name)
        _require_text(resource.value, "resource_name")
        if not resource.relative_path.endswith(".et") or any(
            char in resource.value for char in '<>"|?*'
        ):
            raise ValueError(f"expected an exact .et entity prefab resource: {resource.value!r}")
        entries.append(
            CatalogEntry(
                resource_name=resource.value,
                label=entry.label,
                provenance=entry.provenance,
            )
        )
    return VegetationCatalog(
        manifest.version,
        tuple(entries),
        production_ready=True,
        create_enabled=profile == "write",
        compatibility=compatibility,
    )


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_anchor(source: str, anchor: str, path: Path) -> None:
    if source.count(anchor) != 1:
        raise ValueError(f"bridge source drift in {path.name} at {anchor.strip()!r}")


def _replace(source: str, old: str, new: str, path: Path) -> str:
    _require_anchor(source, old, path)
    return source.replace(old, new, 1)


def _metadata_source(
    catalog: VegetationCatalog,
    build_id: str,
    bridge: dict[Path, bytes],
) -> bytes:
    lines = [
        '"""Generated by tools.build_catalog from the reviewed build catalog."""',
        "",
        f"BRIDGE_BUILD_ID = {_json_text(build_id)}",
        f"CATALOG_VERSION = {_json_text(catalog.version)}",
        f"CATALOG_HASH = {_json_text(catalog.catalog_hash)}",
        f"CREATE_ENABLED = {catalog.create_enabled}",
        "BRIDGE_SOURCE_SHA256: tuple[tuple[str, str], ...] = (",
    ]
    for path in _HANDLERS:
        lines.extend(
            [
                "    (",
                f"        {_json_text(path.name)},",
                f"        {_json_text(_sha(bridge[path]))},",
                "    ),",
            ]
        )
    lines.append(")")
    if catalog.compatibility is None:
        lines.append("CATALOG_COMPATIBILITY: dict[str, str] | None = None")
    else:
        lines.append("CATALOG_COMPATIBILITY: dict[str, str] | None = {")
        lines.extend(
            f"    {_json_text(key)}: {_json_text(value)},"
            for key, value in sorted(catalog.compatibility.model_dump().items())
        )
        lines.append("}")
    entry_type = "CATALOG_ENTRIES: tuple[tuple[str, str, str], ...]"
    if not catalog.entries:
        lines.append(f"{entry_type} = ()")
    else:
        lines.append(f"{entry_type} = (")
        for entry in catalog.entries:
            lines.extend(
                [
                    "    (",
                    f"        {_json_text(entry.resource_name)},",
                    f"        {_json_text(entry.label)},",
                    f"        {_json_text(entry.provenance)},",
                    "    ),",
                ]
            )
        lines.append(")")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_sources(
    root: Path,
    profile: Profile,
    catalog: VegetationCatalog,
    default_hash: str,
) -> tuple[str, dict[Path, bytes]]:
    """Render exact reviewed slots. Fixture rendering is usable only by tests."""
    bridge = {path: (root / path).read_bytes() for path in _HANDLERS}
    build_id = _READ_ONLY_BUILD_ID
    if profile != "read-only":
        identity = _json_text(
            {
                "bridge_templates": {path.name: _sha(bridge[path]) for path in _HANDLERS},
                "catalog_hash": catalog.catalog_hash,
            }
        ).encode("utf-8")
        fixture = catalog.compatibility and catalog.compatibility.evidence_source == "fixture"
        marker = "-fixture" if fixture else ""
        build_id = f"{_PROTOCOL}{marker}-{profile}-{_sha(identity)}"

    rendered = {path: data.decode("utf-8") for path, data in bridge.items()}
    # One authority for identity/gates, with every response echoing those values.
    required_replies = (
        "bridgeProtocolVersion = EnfusionMCP_EditorSnapshot.BRIDGE_PROTOCOL_VERSION;",
        "bridgeBuildId = EnfusionMCP_EditorSnapshot.BRIDGE_BUILD_ID;",
        "catalogHash = EnfusionMCP_VegetationApply.CATALOG_HASH;",
    )
    for path in _HANDLERS:
        for line in required_replies:
            _require_anchor(rendered[path], f"\t\t{line}\n", path)
    context = rendered[_CONTEXT]
    protocol = f'\tstatic const string BRIDGE_PROTOCOL_VERSION = "{_PROTOCOL}";\n'
    _require_anchor(context, protocol, _CONTEXT)
    capability = (
        "\t\tcreateEnabled = EnfusionMCP_VegetationApply.MUTATION_IMPLEMENTATION_VALIDATED;\n"
    )
    _require_anchor(context, capability, _CONTEXT)
    build_constant = "\tstatic const string BRIDGE_BUILD_ID = "
    rendered[_CONTEXT] = _replace(
        context,
        f'{build_constant}"{_READ_ONLY_BUILD_ID}";\n',
        f'{build_constant}"{build_id}";\n',
        _CONTEXT,
    )

    apply = rendered[_APPLY]
    hash_constant = "\tstatic const string CATALOG_HASH = "
    apply = _replace(
        apply,
        f'{hash_constant}"{default_hash}";\n',
        f'{hash_constant}"{catalog.catalog_hash}";\n',
        _APPLY,
    )
    gate = "\tstatic const bool MUTATION_IMPLEMENTATION_VALIDATED = "
    enabled = "true" if catalog.create_enabled else "false"
    apply = _replace(apply, f"{gate}false;\n", f"{gate}{enabled};\n", _APPLY)
    comparisons = "".join(
        f"\t\tif (prefab == {_json_text(entry.resource_name)})\n\t\t\treturn true;\n"
        for entry in catalog.entries
    )
    body = "\t\treturn false;\n"
    rendered[_APPLY] = _replace(
        apply,
        _ALLOWLIST_START + body + _ALLOWLIST_END,
        _ALLOWLIST_START + comparisons + body + _ALLOWLIST_END,
        _APPLY,
    )
    files = {path: source.encode("utf-8") for path, source in rendered.items()}
    files[_METADATA] = _metadata_source(catalog, build_id, files)
    return build_id, files


def _artifact_files(
    root: Path,
    manifest: _CatalogManifest,
    profile: Profile,
    default_hash: str,
) -> dict[Path, bytes]:
    catalog = _catalog_for(manifest, profile)
    build_id, files = _render_sources(root, profile, catalog, default_hash)
    package_files = sorted((root / _PYTHON_PACKAGE).rglob("*.py"))
    for path in package_files:
        relative = path.relative_to(root)
        if relative != _METADATA:
            files[relative] = path.read_bytes()
    for filename in ("pyproject.toml", "README.md", "LICENSE", "NOTICE.md", "uv.lock"):
        files[Path(filename)] = (root / filename).read_bytes()
    typed = _PYTHON_PACKAGE / "py.typed"
    files[typed] = (root / typed).read_bytes()
    files[Path("catalog.json")] = (manifest.model_dump_json(indent=2) + "\n").encode("utf-8")
    index = {
        "profile": profile,
        "bridge_protocol": _PROTOCOL,
        "bridge_build_id": build_id,
        "catalog_hash": catalog.catalog_hash,
        "catalog_version": catalog.version,
        "create_enabled": catalog.create_enabled,
        "sha256": {path.as_posix(): _sha(data) for path, data in files.items()},
    }
    files[_BUILD_MANIFEST] = (json.dumps(index, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return files


def _output_directory(root: Path, output: Path) -> Path:
    destination = output.resolve()
    if destination in {root, root / "build"} or (
        root in destination.parents and root / "build" not in destination.parents
    ):
        raise ValueError("use a fresh directory under build/ or outside the source checkout")
    return destination


def _write(output: Path, files: dict[Path, bytes]) -> None:
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for path, data in files.items():
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _check(output: Path, files: dict[Path, bytes], *, exact: bool) -> None:
    for path, expected in files.items():
        existing = output / path
        if existing.is_symlink() or not existing.is_file() or existing.read_bytes() != expected:
            raise ValueError(f"stale or missing generated file: {path}")
    if exact:
        actual = {
            path.relative_to(output)
            for path in output.rglob("*")
            if path.is_symlink() or not path.is_dir()
        }
        if actual != files.keys():
            unexpected = sorted(map(str, actual - files.keys()))
            raise ValueError(f"unexpected generated files: {unexpected}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument(
        "--profile",
        choices=("read-only", "planning", "write"),
        default="read-only",
    )
    parser.add_argument("--manifest", type=Path, help="reviewed Workbench resource manifest")
    parser.add_argument("--output", type=Path, help="separate build directory")
    parser.add_argument("--check", action="store_true", help="compare the artifact without writing")
    args = parser.parse_args(argv)
    if args.output is None and (not args.check or args.profile != "read-only" or args.manifest):
        parser.error("provide --output or use --check to verify the staged read-only build")
    if (args.manifest is None) != (args.profile == "read-only"):
        parser.error("provide --manifest only for planning or write profiles")

    try:
        if BRIDGE_PROTOCOL_VERSION != _PROTOCOL:
            raise ValueError("Python protocol does not match the v2 bridge templates")
        default = _read_manifest(_ROOT / _DEFAULT_MANIFEST)
        default_catalog = _catalog_for(default, "read-only")
        if args.output is None:
            _, files = _render_sources(
                _ROOT,
                "read-only",
                default_catalog,
                default_catalog.catalog_hash,
            )
            _check(_ROOT, files, exact=False)
        else:
            output = _output_directory(_ROOT, args.output)
            manifest = default if args.manifest is None else _read_manifest(args.manifest)
            files = _artifact_files(_ROOT, manifest, args.profile, default_catalog.catalog_hash)
            if args.check:
                _check(output, files, exact=True)
            else:
                _write(output, files)
    except (OSError, ValueError) as error:
        print(f"catalog build refused: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

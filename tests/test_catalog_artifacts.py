from __future__ import annotations

import hashlib
import importlib.util
import json
import runpy
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from enfusion_mcp.catalog import BRIDGE_BUILD_ID, PRODUCTION_CATALOG

_ROOT = Path(__file__).resolve().parents[1]
if TYPE_CHECKING:
    from tools import build_catalog as builder
else:
    spec = importlib.util.spec_from_file_location(
        "catalog_build_tool", _ROOT / "tools/build_catalog.py"
    )
    assert spec is not None and spec.loader is not None
    builder = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = builder
    spec.loader.exec_module(builder)

_RESOURCES = (
    "{0000000000000001}Prefabs/Synthetic/A.et",
    "{0000000000000002}Prefabs/Synthetic/B.et",
)


def _entry(resource: str) -> dict[str, str]:
    return {
        "resource_name": resource,
        "resource_type": "entity_prefab",
        "label": "Synthetic label",
        "provenance": "synthetic/observations",
        "provenance_source": "fixture",
    }


def _compatibility() -> dict[str, str]:
    return {
        "tools_build": "synthetic-tools-1",
        "addon_id": "synthetic-addon",
        "addon_version": "1",
        "evidence_reference": "synthetic/tools-addon-check",
        "evidence_source": "fixture",
    }


def _manifest(**changes: object) -> builder._CatalogManifest:
    data: dict[str, object] = {
        "schema_version": 1,
        "version": "synthetic-v1",
        "compatibility": _compatibility(),
        "entries": [_entry(resource) for resource in _RESOURCES],
    }
    return builder._CatalogManifest.model_validate(data | changes)


def test_default_and_fixture_sources_are_deterministic_and_exact(tmp_path: Path) -> None:
    manifest = _manifest()
    default_hash = PRODUCTION_CATALOG.catalog_hash
    variants: tuple[builder.Profile, ...] = ("planning", "write")
    catalogs = [builder._catalog_for(manifest, profile, fixture=True) for profile in variants]
    assert catalogs[0].catalog_hash == catalogs[1].catalog_hash
    build_ids = {BRIDGE_BUILD_ID}

    for profile, catalog in zip(variants, catalogs, strict=True):
        build_id, files = builder._render_sources(_ROOT, profile, catalog, default_hash)
        assert (build_id, files) == builder._render_sources(_ROOT, profile, catalog, default_hash)
        assert build_id.startswith(f"enfusion-mcp-bridge-v2-fixture-{profile}-")
        build_ids.add(build_id)
        first = tmp_path / profile / "first"
        second = tmp_path / profile / "second"
        builder._write(first, files)
        builder._write(second, files)
        builder._check(first, files, exact=True)
        assert not (first / "pyproject.toml").exists()
        assert all((first / path).read_bytes() == (second / path).read_bytes() for path in files)

        metadata = runpy.run_path(str(first / builder._METADATA))
        assert metadata["BRIDGE_BUILD_ID"] == build_id
        assert metadata["CATALOG_VERSION"] == manifest.version
        assert metadata["CATALOG_HASH"] == catalog.catalog_hash
        assert metadata["CREATE_ENABLED"] is (profile == "write")
        assert tuple(entry[0] for entry in metadata["CATALOG_ENTRIES"]) == _RESOURCES
        assert metadata["CATALOG_COMPATIBILITY"] == _compatibility()
        for path in builder._HANDLERS:
            assert (
                dict(metadata["BRIDGE_SOURCE_SHA256"])[path.name]
                == hashlib.sha256(files[path]).hexdigest()
            )

        context = files[builder._CONTEXT].decode()
        apply = files[builder._APPLY].decode()
        assert f'BRIDGE_BUILD_ID = "{build_id}";' in context
        assert f'CATALOG_HASH = "{catalog.catalog_hash}";' in apply
        assert (
            f"MUTATION_IMPLEMENTATION_VALIDATED = {str(catalog.create_enabled).lower()};" in apply
        )
        assert apply.count("if (prefab == ") == len(_RESOURCES)
        assert all(f'if (prefab == "{resource}")' in apply for resource in _RESOURCES)
        assert files[builder._TERRAIN] == (_ROOT / builder._TERRAIN).read_bytes()

    assert len(build_ids) == 3
    assert builder.main(["--check"]) == 0
    assert not PRODUCTION_CATALOG.entries
    assert not PRODUCTION_CATALOG.create_enabled
    assert all(
        resource.encode() not in (_ROOT / path).read_bytes()
        for resource in _RESOURCES
        for path in (*builder._HANDLERS, builder._METADATA)
    )


def test_manifest_provenance_and_tools_compatibility_change_source_identity() -> None:
    catalogs = (
        builder._catalog_for(_manifest(), "planning", fixture=True),
        builder._catalog_for(
            _manifest(compatibility=_compatibility() | {"tools_build": "synthetic-tools-2"}),
            "planning",
            fixture=True,
        ),
        builder._catalog_for(
            _manifest(
                entries=[
                    _entry(_RESOURCES[0]) | {"provenance": "other-evidence"},
                    _entry(_RESOURCES[1]),
                ]
            ),
            "planning",
            fixture=True,
        ),
    )
    assert len({catalog.catalog_hash for catalog in catalogs}) == len(catalogs)
    build_ids = {
        builder._render_sources(_ROOT, "planning", catalog, PRODUCTION_CATALOG.catalog_hash)[0]
        for catalog in catalogs
    }
    assert len(build_ids) == len(catalogs)


@pytest.mark.parametrize(
    ("resource", "error"),
    [
        ("{0000000000000001}Materials/A.emat", "exact .et entity prefab"),
        ("{0000000000000001}Prefabs/*.et", "exact .et entity prefab"),
        ('{0000000000000001}Prefabs/Bad"Name.et', "exact .et entity prefab"),
        ("Prefabs/A.et", "ResourceName must start"),
    ],
)
def test_manifest_rejects_non_prefab_or_ambiguous_names(resource: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        builder._catalog_for(_manifest(entries=[_entry(resource)]), "planning", fixture=True)


def test_manifest_rejects_duplicates_wrong_types_and_missing_compatibility() -> None:
    duplicate = _manifest(entries=[_entry(_RESOURCES[0]), _entry(_RESOURCES[0])])
    with pytest.raises(ValueError, match="resource names must be unique"):
        builder._catalog_for(duplicate, "planning", fixture=True)
    with pytest.raises(ValidationError, match="resource_type"):
        _manifest(entries=[_entry(_RESOURCES[0]) | {"resource_type": "material"}])
    with pytest.raises(ValidationError, match="schema_version"):
        _manifest(schema_version=True)
    with pytest.raises(ValueError, match="tested Tools/addon compatibility"):
        builder._catalog_for(_manifest(compatibility=None), "planning", fixture=True)


def test_cli_refuses_fixture_candidates_even_with_workbench_compatibility(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture_path = tmp_path / "fixture.json"
    output = tmp_path / "candidate"
    for compatibility in (_compatibility(), _compatibility() | {"evidence_source": "workbench"}):
        fixture_path.write_text(_manifest(compatibility=compatibility).model_dump_json())
        assert (
            builder.main(
                [
                    "--profile",
                    "write",
                    "--manifest",
                    str(fixture_path),
                    "--output",
                    str(output),
                ]
            )
            == 2
        )
        assert "must come from workbench" in capsys.readouterr().err
        assert not output.exists()


def test_cli_checks_read_only_bundle_and_refuses_existing_or_stale_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "read-only"
    args = ["--output", str(output)]
    assert builder.main(args) == 0
    assert builder.main([*args, "--check"]) == 0
    assert builder.main(args) == 2
    assert "File exists" in capsys.readouterr().err
    artifact = json.loads((output / "artifact.json").read_bytes())
    assert artifact["bridge_build_id"] == BRIDGE_BUILD_ID
    assert artifact["catalog_hash"] == PRODUCTION_CATALOG.catalog_hash
    assert artifact["create_enabled"] is False
    for relative, digest in artifact["sha256"].items():
        assert hashlib.sha256((output / relative).read_bytes()).hexdigest() == digest
    assert (output / "pyproject.toml").is_file()
    assert (output / "src/enfusion_mcp/catalog.py").is_file()

    unexpected = output / "unexpected"
    unexpected.symlink_to(tmp_path, target_is_directory=True)
    assert builder.main([*args, "--check"]) == 2
    assert "unexpected generated files" in capsys.readouterr().err
    unexpected.unlink()
    (output / builder._APPLY).write_text("altered", encoding="utf-8")
    assert builder.main([*args, "--check"]) == 2
    assert "stale or missing generated file" in capsys.readouterr().err


def test_check_refuses_source_anchor_and_unanchored_template_drift(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for path in (*builder._HANDLERS, builder._DEFAULT_MANIFEST, builder._METADATA):
        copy = tmp_path / path
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes((_ROOT / path).read_bytes())
    monkeypatch.setattr(builder, "_ROOT", tmp_path)
    assert builder.main(["--check"]) == 0
    apply = tmp_path / builder._APPLY
    original = apply.read_text(encoding="utf-8")
    apply.write_text(original.replace(builder._ALLOWLIST_START, ""), encoding="utf-8")
    assert builder.main(["--check"]) == 2
    assert "bridge source drift" in capsys.readouterr().err
    apply.write_text(original + "\n", encoding="utf-8")
    assert builder.main(["--check"]) == 2
    assert "stale or missing generated file" in capsys.readouterr().err


def test_installed_catalog_rejects_synthetic_metadata(tmp_path: Path) -> None:
    output = tmp_path / "read-only"
    assert builder.main(["--output", str(output)]) == 0
    catalog = builder._catalog_for(_manifest(), "write", fixture=True)
    _, fixture_sources = builder._render_sources(
        _ROOT, "write", catalog, PRODUCTION_CATALOG.catalog_hash
    )
    (output / builder._METADATA).write_bytes(fixture_sources[builder._METADATA])
    candidate_src = output / "src"
    command = "import sys; sys.path.insert(0, sys.argv[1]); import enfusion_mcp.catalog"
    result = subprocess.run(  # noqa: S603 - fixed code and a test-owned path
        [sys.executable, "-c", command, str(candidate_src)],
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )
    assert result.returncode != 0
    assert "the runtime catalog requires Workbench verification evidence" in result.stderr

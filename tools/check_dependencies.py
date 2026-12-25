"""Check the project's dependency sources and artifact pins offline."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import Final

_ROOT: Final = Path(__file__).resolve().parents[1]
_REGISTRY: Final = "https://pypi.org/simple"
_PROJECT_NAME = re.compile(r"[A-Za-z0-9]+(?:[._-]+[A-Za-z0-9]+)*")
_LOCKED_VERSION = re.compile(
    r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?(?:\+[a-z0-9]+(?:\.[a-z0-9]+)*)?"
)
_REQUIREMENT = re.compile(rf"({_PROJECT_NAME.pattern})(?:\s*\[[^]@]*\])?\s*([<>=!~(][^@]*)?")
_ARTIFACT_URL = re.compile(r"https://files\.pythonhosted\.org/packages/[A-Za-z0-9._~%+/-]+")
_SHA256 = re.compile(r"sha256:[0-9a-fA-F]{64}")
_SUMMARY_LIMIT: Final = 20
_PIN_LABEL_LIMIT: Final = 100
_SOURCE_SETTINGS: Final = frozenset(
    {
        "allow-insecure-host",
        "build-constraint-dependencies",
        "constraint-dependencies",
        "default-index",
        "extra-build-dependencies",
        "extra-index-url",
        "find-links",
        "index",
        "index-url",
        "no-index",
        "override-dependencies",
        "sources",
    }
)

_ArtifactPins = dict[str, str]
_LockedVersions = dict[tuple[str, str], _ArtifactPins]


def _read_toml(path: Path, label: str) -> dict[str, object]:
    try:
        with path.open("rb") as file:
            return tomllib.load(file)
    except (OSError, ValueError):
        raise ValueError(f"cannot read valid TOML from {label}") from None


def _table(value: object, location: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{location} must be a table")
    return value


def _normalized_name(name: str) -> str:
    return re.sub(r"[._-]+", "-", name).lower()


def _check_artifact(
    artifact: object, location: str, extensions: tuple[str, ...], pins: _ArtifactPins
) -> None:
    fields = _table(artifact, location)
    url = fields.get("url")
    if not isinstance(url, str) or not _ARTIFACT_URL.fullmatch(url) or not url.endswith(extensions):
        raise ValueError(f"{location} must use an HTTPS files.pythonhosted.org distribution URL")
    pin = fields.get("hash")
    if not isinstance(pin, str) or not _SHA256.fullmatch(pin):
        raise ValueError(f"{location} must pin a SHA-256 digest with 64 hexadecimal digits")
    pin = pin.lower()
    if pins.setdefault(url, pin) != pin:
        raise ValueError(f"{location} conflicts with another digest for the same artifact URL")


def _check_artifacts(package: dict[str, object], location: str, pins: _ArtifactPins) -> None:
    wheels = package.get("wheels")
    if not isinstance(wheels, list) or not wheels:
        raise ValueError(f"{location} must include a pinned wheel")
    for index, wheel in enumerate(wheels, 1):
        _check_artifact(wheel, f"{location} wheel #{index}", (".whl",), pins)
    if "sdist" in package:
        _check_artifact(package["sdist"], f"{location} sdist", (".tar.gz", ".zip"), pins)


def _locked_versions(path: Path, label: str, project_name: str | None = None) -> _LockedVersions:
    lock = _read_toml(path, label)
    packages = lock.get("package")
    if not isinstance(packages, list) or not packages:
        raise ValueError(f"{label} must contain a package list")

    editable_name: str | None = None
    versions: _LockedVersions = {}
    for index, value in enumerate(packages, 1):
        location = f"{label} package #{index}"
        package = _table(value, location)
        name, version, source = package.get("name"), package.get("version"), package.get("source")
        if not isinstance(name, str) or not _PROJECT_NAME.fullmatch(name):
            raise ValueError(f"{location} must have a valid package name")
        if not isinstance(version, str) or not _LOCKED_VERSION.fullmatch(version):
            raise ValueError(f"{location} must have an exact version")
        name = _normalized_name(name)
        if name == project_name or (project_name is None and source == {"editable": "."}):
            if editable_name is not None or source != {"editable": "."}:
                raise ValueError(f"{location} must appear once as the editable project at '.'")
            if "wheels" in package or "sdist" in package:
                raise ValueError(f"{location} must use the editable checkout for installation")
            editable_name = name
            continue
        if source != {"registry": _REGISTRY}:
            raise ValueError(f"{location} must use the default PyPI index")
        _check_artifacts(package, location, versions.setdefault((name, version), {}))

    if editable_name is None:
        raise ValueError(f"{label} must include the editable project at '.'")
    if any(name == editable_name for name, _ in versions):
        raise ValueError(f"{label} must contain the editable project only once")
    return versions


def _check_requirements(
    requirements: object,
    location: str,
    versions: dict[str, set[str]],
    *,
    build: bool = False,
    group: bool = False,
) -> None:
    if not isinstance(requirements, list) or (build and not requirements):
        raise ValueError(f"{location} must list its requirements")
    for index, requirement in enumerate(requirements, 1):
        entry = f"{location} entry #{index}"
        if group and isinstance(requirement, dict) and requirement.keys() == {"include-group"}:
            continue
        if not isinstance(requirement, str):
            raise ValueError(f"{entry} must be a registry requirement")
        unmarked, _, marker = requirement.partition(";")
        match = _REQUIREMENT.fullmatch(unmarked.strip())
        if not match:
            raise ValueError(f"{entry} must be a registry requirement")
        # uv resolves project markers, but does not check build pins against the lock.
        conditional = bool(marker.strip())
        locked = versions.get(_normalized_name(match[1]), set())
        if (build or not conditional) and not locked:
            raise ValueError(f"{entry} must have a matching package in uv.lock")
        specifier = match[2] or ""
        if build and (not specifier.startswith("==") or specifier[2:].strip() not in locked):
            raise ValueError(f"{entry} must use an exact '==' pin matching uv.lock")


def _check_uv_settings(value: object, location: str) -> None:
    settings = _table(value, location)
    forbidden = _SOURCE_SETTINGS.intersection(settings)
    if forbidden:
        names = ", ".join(sorted(forbidden))
        raise ValueError(f"remove dependency source settings from {location} ({names})")


def check_dependencies(root: Path, base_lock: Path | None = None) -> None:
    project = _read_toml(root / "pyproject.toml", "pyproject.toml")
    metadata = _table(project.get("project"), "[project]")
    name = metadata.get("name")
    if not isinstance(name, str) or not _PROJECT_NAME.fullmatch(name):
        raise ValueError("[project] must have a valid package name")
    project_name = _normalized_name(name)
    current = _locked_versions(root / "uv.lock", "uv.lock", project_name)
    versions: dict[str, set[str]] = {}
    for package, version in current:
        versions.setdefault(package, set()).add(version)

    build = _table(project.get("build-system"), "[build-system]")
    if "backend-path" in build:
        raise ValueError("remove the local backend-path from [build-system]")
    _check_requirements(build.get("requires"), "build-system.requires", versions, build=True)
    _check_requirements(metadata.get("dependencies", []), "project.dependencies", versions)
    for field, optional in (
        ("project.optional-dependencies", metadata.get("optional-dependencies", {})),
        ("dependency-groups", project.get("dependency-groups", {})),
    ):
        for requirements in _table(optional, field).values():
            _check_requirements(requirements, field, versions, group=field == "dependency-groups")

    tool = _table(project.get("tool", {}), "[tool]")
    uv = _table(tool.get("uv", {}), "[tool.uv]")
    _check_uv_settings(uv, "[tool.uv]")
    _check_uv_settings(uv.get("pip", {}), "[tool.uv.pip]")
    _check_requirements(uv.get("dev-dependencies", []), "tool.uv.dev-dependencies", versions)
    uv_path = root / "uv.toml"
    if uv_path.exists():
        config = _read_toml(uv_path, "uv.toml")
        _check_uv_settings(config, "uv.toml")
        _check_uv_settings(config.get("pip", {}), "uv.toml [pip]")

    if base_lock is not None:
        baseline = _locked_versions(base_lock, "base uv.lock")
        _compare_locks(baseline, current)


def _pin_label(package: tuple[str, str]) -> str:
    label = "==".join(package)
    if len(label) > _PIN_LABEL_LIMIT:
        return f"{label[:_PIN_LABEL_LIMIT]}..."
    return label


def _compare_locks(baseline: _LockedVersions, current: _LockedVersions) -> None:
    for package in sorted(baseline.keys() & current.keys()):
        old_pins, new_pins = baseline[package], current[package]
        if any(old_pins[url] != new_pins[url] for url in old_pins.keys() & new_pins.keys()):
            label = _pin_label(package)
            raise ValueError(f"{label} changed the digest for an existing artifact URL")

    for label, packages in (
        ("New locked packages", current.keys() - baseline.keys()),
        ("Removed locked packages", baseline.keys() - current.keys()),
    ):
        print(f"{label} ({len(packages)})")
        for package in sorted(packages)[:_SUMMARY_LIMIT]:
            print(f"  {_pin_label(package)}")
        if len(packages) > _SUMMARY_LIMIT:
            print(f"  ... {len(packages) - _SUMMARY_LIMIT} more")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-lock", type=Path, help="compare the current lock with this file")
    args = parser.parse_args()
    try:
        check_dependencies(_ROOT, args.base_lock)
    except ValueError as error:
        print(f"Dependency policy failed. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

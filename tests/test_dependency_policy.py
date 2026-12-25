from __future__ import annotations

from pathlib import Path

import pytest

from tools.check_dependencies import check_dependencies

_PYPI = 'source = { registry = "https://pypi.org/simple" }'
_CDN = "https://files.pythonhosted.org/packages"
_PIN = "sha256:" + "a" * 64
_NEW_PIN = "sha256:" + "b" * 64
_PRIVATE = "https://user:fixture-secret@blocked.invalid/simple"
_BUILD_REQ = 'requires = ["fixture-build==1.0"]'
_DIRECT_REQ = "dependencies = [\"fixture-runtime[feature]==2.0; python_version >= '3.11'\"]"
_DEV_REQ = 'dev = [{ include-group = "lint" }, "fixture-build>=1"]'
_LOCAL = 'source = { editable = "." }'
_TRANSITIVE = 'name = "pywin32"\nversion = "312"\n'


def _package(name: str, version: str, *, sdist: bool = False) -> str:
    wheel = f"{_CDN}/{name}-{version}-py3-none-any.whl"
    archive = f"{_CDN}/{name}-{version}.tar.gz"
    return (
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n{_PYPI}\n'
        f'wheels = [{{ url = "{wheel}", hash = "{_PIN}" }}]\n'
        + (f'sdist = {{ url = "{archive}", hash = "{_PIN}" }}\n' if sdist else "")
    )


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        f"""\
[build-system]
{_BUILD_REQ}
build-backend = "fixture_build"

[project]
name = "fixture-project"
version = "0.1.0a0"
{_DIRECT_REQ}

[project.optional-dependencies]
feature = ["fixture-runtime"]

[dependency-groups]
{_DEV_REQ}
lint = ["fixture-build"]

[tool.uv]
compile-bytecode = true
""",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "fixture-project"\nversion = "0.1.0a0"\n'
        + _LOCAL
        + '\ndependencies = [{ name = "fixture-runtime" }]\n'
        + _package("fixture-build", "1.0", sdist=True)
        + _package("fixture-runtime", "2.0", sdist=True)
        + 'dependencies = [{ name = "pywin32", marker = "sys_platform == \'win32\'" }]\n'
        + _package("pywin32", "312"),
        encoding="utf-8",
    )
    return tmp_path


def _replace(path: Path, original: str, replacement: str) -> None:
    content = path.read_text(encoding="utf-8")
    assert content.count(original) == 1
    path.write_text(content.replace(original, replacement), encoding="utf-8")


def test_accepts_local_project_and_pypi_runtime_dev_and_wheel_only_transitive(
    checkout: Path,
) -> None:
    check_dependencies(checkout)


@pytest.mark.parametrize(
    "source",
    [
        f'source = {{ registry = "{_PRIVATE}" }}',
        'source = { registry = "https://pypi.org/simple/" }',
        f'source = {{ git = "{_PRIVATE}" }}',
        f'source = {{ url = "{_PRIVATE}" }}',
        'source = { path = "../pywin32" }',
        _LOCAL,
    ],
)
def test_rejects_unapproved_transitive_sources(checkout: Path, source: str) -> None:
    _replace(checkout / "uv.lock", _TRANSITIVE + _PYPI, _TRANSITIVE + source)
    with pytest.raises(ValueError, match=r"uv.lock package #4 must use the default PyPI index"):
        check_dependencies(checkout)


@pytest.mark.parametrize("source", [_PYPI, 'source = { editable = "../fixture-project" }', ""])
def test_requires_local_root_project(checkout: Path, source: str) -> None:
    _replace(checkout / "uv.lock", _LOCAL, source)
    with pytest.raises(ValueError, match=r"must appear once as the editable project"):
        check_dependencies(checkout)


@pytest.mark.parametrize("version", ["", ">=312", "312.*"])
def test_requires_exact_locked_version(checkout: Path, version: str) -> None:
    _replace(checkout / "uv.lock", _TRANSITIVE, f'name = "pywin32"\nversion = "{version}"\n')
    with pytest.raises(ValueError, match="must have an exact version"):
        check_dependencies(checkout)


@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        (f'url = "{_CDN}/pywin32-312-py3-none-any.whl", ', "", "wheel #1 must use an HTTPS"),
        (f"{_CDN}/pywin32", f"{_PRIVATE}/pywin32", "wheel #1 must use an HTTPS"),
        (
            f"{_CDN}/pywin32",
            "http://files.pythonhosted.org/packages/pywin32",
            "wheel #1 must use an HTTPS",
        ),
        (
            f"{_CDN}/pywin32",
            "https://files.pythonhosted.org.blocked.invalid/packages/pywin32",
            "wheel #1 must use an HTTPS",
        ),
        (
            f'pywin32-312-py3-none-any.whl", hash = "{_PIN}',
            'pywin32-312-py3-none-any.whl", hash = "sha256:no',
            "wheel #1 must pin a SHA-256",
        ),
        (
            f'fixture-build-1.0.tar.gz", hash = "{_PIN}',
            'fixture-build-1.0.tar.gz", hash = "md5:abc',
            "sdist must pin a SHA-256",
        ),
        (
            _package("pywin32", "312"),
            f"\n[[package]]\n{_TRANSITIVE}{_PYPI}\n",
            "must include a pinned wheel",
        ),
    ],
)
def test_rejects_malformed_or_missing_artifacts(
    checkout: Path, original: str, replacement: str, message: str
) -> None:
    _replace(checkout / "uv.lock", original, replacement)
    with pytest.raises(ValueError, match=message):
        check_dependencies(checkout)


@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        (_BUILD_REQ, 'requires = ["fixture-build>=1.0"]', "must use an exact '==' pin"),
        (_BUILD_REQ, 'requires = ["fixture-build==2.0"]', "must use an exact '==' pin"),
        (_BUILD_REQ, 'requires = ["unlocked-build==1.0"]', "must have a matching package"),
        (
            _BUILD_REQ,
            "requires = [\"fixture-build==2.0; python_version < '0'\"]",
            "must use an exact '==' pin",
        ),
        (
            _BUILD_REQ,
            "requires = [\"unlocked-build==1.0; python_version < '0'\"]",
            "must have a matching package",
        ),
        (
            _BUILD_REQ,
            f'requires = ["fixture-build @ {_PRIVATE}"]',
            "must be a registry requirement",
        ),
        (_BUILD_REQ, _BUILD_REQ + '\nbackend-path = ["backend"]', "remove the local backend-path"),
        (
            _DIRECT_REQ,
            f'dependencies = ["fixture-runtime @ {_PRIVATE}"]',
            "must be a registry requirement",
        ),
        (
            'feature = ["fixture-runtime"]',
            f'feature = ["fixture-runtime @ {_PRIVATE}"]',
            "must be a registry requirement",
        ),
        (_DEV_REQ, f'dev = ["fixture-build @ {_PRIVATE}"]', "must be a registry requirement"),
        (
            "compile-bytecode = true",
            f'default-index = "{_PRIVATE}"',
            "remove dependency source settings",
        ),
        (
            "compile-bytecode = true",
            '[tool.uv.sources]\nfixture-build = { path = "../fixture" }',
            "remove dependency source settings",
        ),
    ],
)
def test_rejects_unlocked_or_overridden_project_requirements(
    checkout: Path, original: str, replacement: str, message: str
) -> None:
    _replace(checkout / "pyproject.toml", original, replacement)
    with pytest.raises(ValueError, match=message) as error:
        check_dependencies(checkout)
    assert _PRIVATE not in str(error.value)
    assert "fixture-secret" not in str(error.value)


def test_rejects_index_override_in_uv_config(checkout: Path) -> None:
    (checkout / "uv.toml").write_text(f'index-url = "{_PRIVATE}"\n', encoding="utf-8")
    with pytest.raises(ValueError, match=r"remove dependency source settings from uv\.toml"):
        check_dependencies(checkout)


def test_accepts_unlocked_requirement_with_unsatisfiable_marker(checkout: Path) -> None:
    _replace(
        checkout / "pyproject.toml",
        _DIRECT_REQ,
        _DIRECT_REQ[:-1] + ", \"legacy-fallback; python_version < '0'\"]",
    )
    check_dependencies(checkout)


def _base_lock(checkout: Path) -> Path:
    baseline = checkout / "base.lock"
    baseline.write_bytes((checkout / "uv.lock").read_bytes())
    return baseline


def test_compares_baseline_after_project_rename(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = _base_lock(checkout)
    for path in ("pyproject.toml", "uv.lock"):
        _replace(checkout / path, 'name = "fixture-project"', 'name = "renamed-project"')

    check_dependencies(checkout, baseline)
    assert capsys.readouterr().out.splitlines() == [
        "New locked packages (0)",
        "Removed locked packages (0)",
    ]


def test_reports_new_and_removed_versions(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = _base_lock(checkout)
    _replace(checkout / "uv.lock", _package("pywin32", "312"), _package("pywin32", "313"))
    check_dependencies(checkout, baseline)
    assert capsys.readouterr().out.splitlines() == [
        "New locked packages (1)",
        "  pywin32==313",
        "Removed locked packages (1)",
        "  pywin32==312",
    ]


def test_caps_comparison_summary(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    baseline = _base_lock(checkout)
    with (checkout / "uv.lock").open("a", encoding="utf-8") as file:
        file.writelines(_package(f"extra-{number}", "1") for number in range(25))

    check_dependencies(checkout, baseline)
    summary = capsys.readouterr().out.splitlines()
    assert summary[0] == "New locked packages (25)"
    assert summary[-2:] == ["  ... 5 more", "Removed locked packages (0)"]
    assert len(summary) == 23


def test_rejects_changed_pin_for_existing_artifact(checkout: Path) -> None:
    baseline = _base_lock(checkout)
    _replace(
        checkout / "uv.lock",
        f'pywin32-312-py3-none-any.whl", hash = "{_PIN}',
        f'pywin32-312-py3-none-any.whl", hash = "{_NEW_PIN}',
    )
    with pytest.raises(ValueError, match=r"pywin32==312 changed the digest") as error:
        check_dependencies(checkout, baseline)
    assert _CDN not in str(error.value)
    assert _NEW_PIN not in str(error.value)

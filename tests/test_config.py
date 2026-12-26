from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from enfusion_mcp.config import (
    REQUIRED_ENVIRONMENT,
    ConfigurationError,
    ServerConfig,
    Settings,
)
from enfusion_mcp.path_types import EnginePath, HostPath, PathValidationError, ResourceName


class _StringSubclass(str):
    pass


class _IntegerSubclass(int):
    pass


@pytest.fixture
def valid_environment(tmp_path: Path) -> Iterator[dict[str, str]]:
    prefix = tmp_path / "Proton Prefix"
    drive_c = prefix / "drive_c"
    dosdevices = prefix / "dosdevices"
    project = drive_c / "users" / "steamuser" / "Моя карта"
    state = tmp_path / "repository" / ".state"
    project.mkdir(parents=True)
    state.mkdir(parents=True)
    dosdevices.mkdir()
    (dosdevices / "c:").symlink_to(drive_c, target_is_directory=True)

    yield {
        "ENFUSION_PLATFORM_MODE": "native-linux-proton",
        "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
        "ENFUSION_PROTON_PREFIX": os.fspath(prefix),
        "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
        "ENFUSION_WORKBENCH_PORT": "5775",
        "ENFUSION_PROJECT_HOST_PATH": os.fspath(project),
        "ENFUSION_PROJECT_ENGINE_PATH": r"C:\users\steamuser\Моя карта",
        "ENFUSION_ALLOWED_WORLD": "$myaddon:world.ent",
        "ENFUSION_SAFE_MODE": "1",
        "ENFUSION_STATE_DIR": os.fspath(state),
    }


def test_valid_safe_configuration_is_frozen_and_typed(
    valid_environment: dict[str, str],
) -> None:
    config = ServerConfig.from_env(valid_environment)

    assert Settings is ServerConfig
    assert config.platform_mode == "native-linux-proton"
    assert config.steam_tools_app_id == 1874910
    assert config.workbench_address == ("127.0.0.1", 5775)
    assert config.proton_prefix == HostPath(valid_environment["ENFUSION_PROTON_PREFIX"])
    assert config.project_host_path == HostPath(valid_environment["ENFUSION_PROJECT_HOST_PATH"])
    assert config.project_engine_path == EnginePath(
        valid_environment["ENFUSION_PROJECT_ENGINE_PATH"]
    )
    assert config.allowed_world == ResourceName("$myaddon:world.ent")
    assert config.safe_mode is True
    assert config.state_dir == HostPath(valid_environment["ENFUSION_STATE_DIR"])
    with pytest.raises(AttributeError):
        config.workbench_port = 1234  # type: ignore[assignment,misc]


def test_dataclass_replace_cannot_bypass_safe_runtime_invariants(
    valid_environment: dict[str, str],
) -> None:
    config = ServerConfig.from_env(valid_environment)
    with pytest.raises(ConfigurationError, match="safe profile requires exactly"):
        replace(config, workbench_host="localhost")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "world",
    [
        "$myaddon:world.ent",
        "$another_project:Worlds/Island.ent",
        "{0123456789ABCDEF}Worlds/Terrain.ent",
    ],
)
def test_target_world_is_explicitly_configurable(
    valid_environment: dict[str, str],
    world: str,
) -> None:
    original = ServerConfig.from_env(valid_environment)
    valid_environment["ENFUSION_ALLOWED_WORLD"] = world

    configured = ServerConfig.from_env(valid_environment)

    assert configured.allowed_world == ResourceName(world)
    assert replace(original, allowed_world=ResourceName(world)) == configured


@pytest.mark.parametrize(
    "world",
    [
        "world.ent",
        "/project/world.ent",
        r"C:\project\world.ent",
        "$myaddon:../world.ent",
        "$myaddon:/world.ent",
        "$myaddon:world.ent\x00suffix",
    ],
)
def test_target_world_must_be_a_valid_resource_name(
    valid_environment: dict[str, str],
    world: str,
) -> None:
    valid_environment["ENFUSION_ALLOWED_WORLD"] = world

    with pytest.raises(ConfigurationError) as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == "ENFUSION_ALLOWED_WORLD"


def test_direct_config_requires_typed_target_world(
    valid_environment: dict[str, str],
) -> None:
    config = ServerConfig.from_env(valid_environment)

    with pytest.raises(ConfigurationError, match="must be a ResourceName") as captured:
        replace(config, allowed_world="$myaddon:world.ent")  # type: ignore[arg-type]
    assert captured.value.field == "allowed_world"


def test_target_world_enforces_the_bridge_character_limit(
    valid_environment: dict[str, str],
) -> None:
    prefix = "$myaddon:Worlds/"
    suffix = ".ent"
    maximum = f"{prefix}{'Ж' * (512 - len(prefix) - len(suffix))}{suffix}"
    valid_environment["ENFUSION_ALLOWED_WORLD"] = maximum
    config = ServerConfig.from_env(valid_environment)
    assert config.allowed_world.value == maximum

    too_long = f"{maximum}x"
    valid_environment["ENFUSION_ALLOWED_WORLD"] = too_long
    with pytest.raises(ConfigurationError, match="512 characters") as env_error:
        ServerConfig.from_env(valid_environment)
    assert env_error.value.field == "ENFUSION_ALLOWED_WORLD"

    with pytest.raises(ConfigurationError, match="512 characters") as direct_error:
        replace(config, allowed_world=ResourceName(too_long))
    assert direct_error.value.field == "allowed_world"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("platform_mode", _StringSubclass("native-linux-proton")),
        ("steam_tools_app_id", 1_874_910.0),
        ("steam_tools_app_id", _IntegerSubclass(1_874_910)),
        ("workbench_host", _StringSubclass("127.0.0.1")),
        ("workbench_port", 5_775.0),
        ("workbench_port", _IntegerSubclass(5_775)),
        ("safe_mode", 1),
    ],
)
def test_direct_config_rejects_equal_values_with_wrong_builtin_type(
    valid_environment: dict[str, str],
    field: str,
    value: object,
) -> None:
    config = ServerConfig.from_env(valid_environment)

    with pytest.raises(ConfigurationError, match="safe profile requires exactly") as captured:
        replace(config, **{field: value})  # type: ignore[arg-type]
    assert captured.value.field == field


@pytest.mark.parametrize("missing", REQUIRED_ENVIRONMENT)
def test_every_required_environment_variable_is_fail_closed(
    valid_environment: dict[str, str],
    missing: str,
) -> None:
    del valid_environment[missing]

    with pytest.raises(ConfigurationError, match="required environment variable is missing"):
        ServerConfig.from_env(valid_environment)


@pytest.mark.parametrize("empty", REQUIRED_ENVIRONMENT)
def test_empty_environment_values_are_rejected(
    valid_environment: dict[str, str],
    empty: str,
) -> None:
    valid_environment[empty] = ""

    with pytest.raises(ConfigurationError, match="must not be empty"):
        ServerConfig.from_env(valid_environment)


def test_unknown_enfusion_environment_variable_is_fail_closed(
    valid_environment: dict[str, str],
) -> None:
    valid_environment["ENFUSION_WORKBENCH_HOTS"] = "127.0.0.1"
    valid_environment["ENFUSION_UNSAFE_FUTURE_OPTION"] = "1"

    with pytest.raises(ConfigurationError, match="unknown ENFUSION_") as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == ("ENFUSION_UNSAFE_FUTURE_OPTION,ENFUSION_WORKBENCH_HOTS")


def test_unrelated_process_environment_variables_remain_allowed(
    valid_environment: dict[str, str],
) -> None:
    valid_environment["PATH"] = "/usr/bin"
    valid_environment["HOME"] = "/synthetic/home"
    valid_environment["CLAUDE_PROJECT_DIR"] = "/synthetic/project"

    assert ServerConfig.from_env(valid_environment).safe_mode is True


@pytest.mark.parametrize(
    ("field", "unsafe_value"),
    [
        ("ENFUSION_PLATFORM_MODE", "windows"),
        ("ENFUSION_PLATFORM_MODE", "native-linux-proton "),
        ("ENFUSION_STEAM_TOOLS_APP_ID", "1874880"),
        ("ENFUSION_STEAM_TOOLS_APP_ID", "01874910"),
        ("ENFUSION_WORKBENCH_HOST", "localhost"),
        ("ENFUSION_WORKBENCH_HOST", "0.0.0.0"),  # noqa: S104 - rejection fixture
        ("ENFUSION_WORKBENCH_HOST", "::1"),
        ("ENFUSION_WORKBENCH_PORT", "5776"),
        ("ENFUSION_WORKBENCH_PORT", "05775"),
        ("ENFUSION_SAFE_MODE", "0"),
        ("ENFUSION_SAFE_MODE", "true"),
    ],
)
def test_security_boundary_values_must_match_exactly(
    valid_environment: dict[str, str],
    field: str,
    unsafe_value: str,
) -> None:
    valid_environment[field] = unsafe_value

    with pytest.raises(ConfigurationError, match="requires exactly") as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == field


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("ENFUSION_PROTON_PREFIX", "relative/prefix"),
        ("ENFUSION_PROJECT_HOST_PATH", "relative/project"),
        ("ENFUSION_STATE_DIR", "relative/state"),
    ],
)
def test_host_directories_must_be_absolute(
    valid_environment: dict[str, str],
    field: str,
    replacement: str,
) -> None:
    valid_environment[field] = replacement

    with pytest.raises(ConfigurationError, match="must be absolute"):
        ServerConfig.from_env(valid_environment)


@pytest.mark.parametrize(
    "field",
    ["ENFUSION_PROTON_PREFIX", "ENFUSION_PROJECT_HOST_PATH"],
)
def test_host_directories_must_exist(
    valid_environment: dict[str, str],
    tmp_path: Path,
    field: str,
) -> None:
    valid_environment[field] = os.fspath(tmp_path / f"missing-{field}")

    with pytest.raises(ConfigurationError, match="cannot be resolved"):
        ServerConfig.from_env(valid_environment)


def test_missing_state_leaf_is_allowed_but_its_parent_must_exist(
    valid_environment: dict[str, str],
    tmp_path: Path,
) -> None:
    missing_state = tmp_path / "existing-repository" / ".state"
    missing_state.parent.mkdir()
    valid_environment["ENFUSION_STATE_DIR"] = os.fspath(missing_state)

    assert ServerConfig.from_env(valid_environment).state_dir == HostPath(os.fspath(missing_state))
    assert not missing_state.exists()

    valid_environment["ENFUSION_STATE_DIR"] = os.fspath(tmp_path / "missing-repository" / ".state")
    with pytest.raises(ConfigurationError, match="parent cannot be resolved"):
        ServerConfig.from_env(valid_environment)


def test_state_directory_must_be_canonical(
    valid_environment: dict[str, str],
    tmp_path: Path,
) -> None:
    real_state = Path(valid_environment["ENFUSION_STATE_DIR"])
    alias = tmp_path / "state-alias"
    alias.symlink_to(real_state, target_is_directory=True)
    valid_environment["ENFUSION_STATE_DIR"] = os.fspath(alias)

    with pytest.raises(ConfigurationError, match="path must be canonical"):
        ServerConfig.from_env(valid_environment)


def test_project_engine_path_must_match_real_dosdevices_mapping(
    valid_environment: dict[str, str],
) -> None:
    valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = r"C:\users\steamuser\Other Map"

    with pytest.raises(ConfigurationError, match="does not map") as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == "ENFUSION_PROJECT_ENGINE_PATH"


def test_equivalent_project_drive_aliases_store_the_preferred_spelling(
    valid_environment: dict[str, str],
    tmp_path: Path,
) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    project = Path(valid_environment["ENFUSION_PROJECT_HOST_PATH"])
    (prefix / "dosdevices" / "z:").symlink_to(tmp_path, target_is_directory=True)
    (prefix / "dosdevices" / "d:").symlink_to(prefix / "drive_c", target_is_directory=True)
    (project.parent / "project alias").symlink_to(project, target_is_directory=True)
    preferred = ServerConfig.from_env(valid_environment)
    z_alias = "z:\\" + "\\".join(project.relative_to(tmp_path).parts)
    d_alias = r"D:\users\steamuser\Моя карта"
    symlink_alias = r"C:\users\steamuser\project alias"

    for alias in (z_alias, d_alias, symlink_alias):
        valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = alias
        assert ServerConfig.from_env(valid_environment) == preferred
        assert replace(preferred, project_engine_path=EnginePath(alias)) == preferred


def test_project_engine_path_rejects_an_existing_project_copy(
    valid_environment: dict[str, str],
    tmp_path: Path,
) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    duplicate_drive = tmp_path / "duplicate-drive"
    duplicate_project = duplicate_drive / "users" / "steamuser" / "Моя карта"
    duplicate_project.mkdir(parents=True)
    (prefix / "dosdevices" / "d:").symlink_to(duplicate_drive, target_is_directory=True)
    config = ServerConfig.from_env(valid_environment)
    wrong_project = r"D:\users\steamuser\Моя карта"
    valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = wrong_project

    with pytest.raises(ConfigurationError, match="does not map"):
        ServerConfig.from_env(valid_environment)
    with pytest.raises(ConfigurationError, match="does not map"):
        replace(config, project_engine_path=EnginePath(wrong_project))


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        (r"Q:\users\steamuser\Моя карта", "unknown Wine drive"),
        (r"C:\users\steamuser.\Моя карта", "ambiguous"),
        ("C:\\users\\steamuser\\Моя карта ", "ambiguous"),
        ("C:\\users\\steamuser\\\ud800", "cannot be resolved"),
    ],
)
def test_project_engine_path_rejects_unknown_and_ambiguous_mappings(
    valid_environment: dict[str, str],
    path: str,
    reason: str,
) -> None:
    valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = path

    with pytest.raises(ConfigurationError, match=reason) as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == "ENFUSION_PROJECT_ENGINE_PATH"


def test_project_engine_path_rejects_unc_and_device_paths(
    valid_environment: dict[str, str],
) -> None:
    valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = r"\\?\C:\users\steamuser\Моя карта"

    with pytest.raises(ConfigurationError, match="device paths are forbidden"):
        ServerConfig.from_env(valid_environment)


def test_broken_dosdevice_mapping_fails_closed(valid_environment: dict[str, str]) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    mapping = prefix / "dosdevices" / "c:"
    mapping.unlink()
    mapping.symlink_to(prefix / "missing-drive", target_is_directory=True)

    with pytest.raises(ConfigurationError, match="broken dosdevices mapping"):
        ServerConfig.from_env(valid_environment)


def test_unrelated_disconnected_drive_allows_config_and_world_validation(
    valid_environment: dict[str, str],
) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    (prefix / "dosdevices" / "d:").symlink_to(prefix / "offline-volume", target_is_directory=True)
    (Path(valid_environment["ENFUSION_PROJECT_HOST_PATH"]) / "world.ent").touch()

    config = ServerConfig.from_env(valid_environment)
    assert config.project_engine_path == EnginePath(
        valid_environment["ENFUSION_PROJECT_ENGINE_PATH"]
    )
    config.validate_observed_world_path(config.project_engine_path.value + r"\world.ent")

    disconnected_path = "D" + config.project_engine_path.value[1:]
    valid_environment["ENFUSION_PROJECT_ENGINE_PATH"] = disconnected_path
    with pytest.raises(ConfigurationError, match="broken dosdevices mapping for Wine drive D:"):
        ServerConfig.from_env(valid_environment)
    with pytest.raises(PathValidationError, match=r"^observed world path could not be verified$"):
        config.validate_observed_world_path(disconnected_path + r"\world.ent")


def test_config_requires_requested_drive_when_an_alias_can_reach_the_project(
    valid_environment: dict[str, str],
) -> None:
    config = ServerConfig.from_env(valid_environment)
    (config.project_host_path.path / "world.ent").touch()
    prefix = config.proton_prefix.path
    dosdevices = prefix / "dosdevices"
    (dosdevices / "z:").symlink_to(prefix / "drive_c", target_is_directory=True)
    (dosdevices / "c:").unlink()
    (dosdevices / "c:").symlink_to(prefix / "offline-volume", target_is_directory=True)

    with pytest.raises(
        ConfigurationError, match="broken dosdevices mapping for Wine drive C:"
    ) as captured:
        ServerConfig.from_env(valid_environment)
    assert captured.value.field == "ENFUSION_PROJECT_ENGINE_PATH"

    original_world = config.project_engine_path.value + r"\world.ent"
    with pytest.raises(PathValidationError, match=r"^observed world path could not be verified$"):
        config.validate_observed_world_path(original_world)
    config.validate_observed_world_path("Z" + original_world[1:])


@pytest.mark.parametrize("resource_prefix", ["$myaddon:", "{0123456789ABCDEF}"])
def test_observed_world_accepts_both_resource_forms_and_exact_drive_aliases(
    valid_environment: dict[str, str],
    tmp_path: Path,
    resource_prefix: str,
) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    project = Path(valid_environment["ENFUSION_PROJECT_HOST_PATH"])
    world = project / "Worlds" / "Моя карта.ent"
    world.parent.mkdir()
    world.touch()
    (prefix / "dosdevices" / "z:").symlink_to(tmp_path, target_is_directory=True)
    valid_environment["ENFUSION_ALLOWED_WORLD"] = resource_prefix + "Worlds/Моя карта.ent"
    config = ServerConfig.from_env(valid_environment)

    config.validate_observed_world_path(config.project_engine_path.value + r"\Worlds\Моя карта.ent")
    config.validate_observed_world_path("z:/" + world.relative_to(tmp_path).as_posix())


@pytest.mark.parametrize(
    "world_absolute_path",
    [
        "",
        "world.ent",
        r"C:/users/steamuser/Моя карта\world.ent",
        "//?/C:/users/steamuser/Моя карта/world.ent",
        "//server/share/world.ent",
        "/users/steamuser/Моя карта/world.ent",
        r"C:\users\steamuser\Моя карта\..\Моя карта\world.ent",
        r"Q:\users\steamuser\Моя карта\world.ent",
        r"C:\users\steamuser\Моя карта\world.ent.",
        "C:\\users\\steamuser\\Моя карта\\world.ent ",
        r"C:\users\steamuser\Моя карта\WORLD.ENT",
        r"C:\users\steamuser\Моя карта\WORLD~1.ENT",
        r"C:\users\steamuser\Моя карта\world.ent:stream",
        r"C:\users\steamuser\Моя карта\Other\world.ent",
        r"C:\users\steamuser\Моя карта\alias.ent",
        "C:\\users\\steamuser\\Моя карта\\\ud800.ent",
    ],
)
def test_unverified_observed_world_path_has_a_path_free_error(
    valid_environment: dict[str, str],
    tmp_path: Path,
    world_absolute_path: str,
) -> None:
    config = ServerConfig.from_env(valid_environment)
    project = config.project_host_path.path
    world = project / "world.ent"
    world.touch()
    (project / "alias.ent").symlink_to(world)
    other_world = project / "Other" / "world.ent"
    other_world.parent.mkdir()
    other_world.touch()

    with pytest.raises(PathValidationError) as captured:
        config.validate_observed_world_path(world_absolute_path)
    assert str(captured.value) == "observed world path could not be verified"
    assert captured.value.__cause__ is None


@pytest.mark.parametrize("kind", ["missing", "directory", "symlink", "fifo"])
def test_observed_world_must_be_an_existing_canonical_regular_file(
    valid_environment: dict[str, str],
    kind: str,
) -> None:
    config = ServerConfig.from_env(valid_environment)
    world = config.project_host_path.path / "world.ent"
    if kind == "directory":
        world.mkdir()
    elif kind == "symlink":
        actual = world.parent / "actual.ent"
        actual.touch()
        world.symlink_to(actual)
    elif kind == "fifo":
        os.mkfifo(world)

    with pytest.raises(PathValidationError, match="observed world path could not be verified"):
        config.validate_observed_world_path(config.project_engine_path.value + r"\world.ent")


def test_observed_world_rejects_an_identical_file_in_another_project(
    valid_environment: dict[str, str],
    tmp_path: Path,
) -> None:
    prefix = Path(valid_environment["ENFUSION_PROTON_PREFIX"])
    duplicate_drive = tmp_path / "duplicate-drive"
    duplicate_project = duplicate_drive / "users" / "steamuser" / "Моя карта"
    duplicate_project.mkdir(parents=True)
    (prefix / "dosdevices" / "d:").symlink_to(duplicate_drive, target_is_directory=True)
    config = ServerConfig.from_env(valid_environment)
    expected = config.project_host_path.path / "world.ent"
    expected.touch()
    duplicate = duplicate_project / "world.ent"
    duplicate.hardlink_to(expected)
    assert expected.samefile(duplicate)

    with pytest.raises(PathValidationError, match="observed world path could not be verified"):
        config.validate_observed_world_path(r"D:\users\steamuser\Моя карта\world.ent")


def test_observed_world_reloads_dosdevices_and_rejects_invalid_mapping(
    valid_environment: dict[str, str],
) -> None:
    config = ServerConfig.from_env(valid_environment)
    (config.project_host_path.path / "world.ent").touch()
    mapping = config.proton_prefix.path / "dosdevices" / "c:"
    mapping.unlink()
    mapping.symlink_to(config.proton_prefix.path / "missing-drive", target_is_directory=True)

    with pytest.raises(PathValidationError, match="observed world path could not be verified"):
        config.validate_observed_world_path(config.project_engine_path.value + r"\world.ent")


def test_state_directory_cannot_be_inside_proton_prefix_or_project(
    valid_environment: dict[str, str],
) -> None:
    prefix_state = Path(valid_environment["ENFUSION_PROTON_PREFIX"]) / "state"
    prefix_state.mkdir()
    valid_environment["ENFUSION_STATE_DIR"] = os.fspath(prefix_state)
    with pytest.raises(ConfigurationError, match="outside the Proton prefix"):
        ServerConfig.from_env(valid_environment)

    project_state = Path(valid_environment["ENFUSION_PROJECT_HOST_PATH"]) / ".state"
    project_state.mkdir()
    valid_environment["ENFUSION_STATE_DIR"] = os.fspath(project_state)
    with pytest.raises(ConfigurationError, match="outside the Proton prefix"):
        ServerConfig.from_env(valid_environment)


def test_from_env_without_argument_reads_process_environment(
    valid_environment: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in REQUIRED_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    for name, value in valid_environment.items():
        monkeypatch.setenv(name, value)

    assert ServerConfig.from_env().allowed_world == ResourceName("$myaddon:world.ent")


def test_client_or_agent_identity_is_not_required(valid_environment: dict[str, str]) -> None:
    assert not any("AGENT" in name or "CLIENT" in name for name in REQUIRED_ENVIRONMENT)
    assert ServerConfig.from_env(valid_environment).safe_mode is True

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from textwrap import dedent

import pytest
from mcp import StdioServerParameters
from mcp.types import INVALID_PARAMS, METHOD_NOT_FOUND
from test_stdio_blackbox import (
    _CLIENT_INFO,
    _MODERN,
    _close_stdio,
    _request_message,
    _stdio_process,
)

_WORLD_CONTENTS = b"synthetic world"
_NETWORK_GUARD = "STDIO test network guard active"
_NETWORK_VIOLATION = "STDIO test attempted network access"


@pytest.fixture
def survey_parameters(tmp_path: Path) -> StdioServerParameters:
    prefix = tmp_path / "prefix"
    project = tmp_path / "project"
    project.mkdir()
    (project / "world.ent").write_bytes(_WORLD_CONTENTS)
    dosdevices = prefix / "dosdevices"
    dosdevices.mkdir(parents=True)
    (dosdevices / "z:").symlink_to(tmp_path)

    support = tmp_path / "support"
    support.mkdir()
    (support / "sitecustomize.py").write_text(
        dedent(f"""\
            import socket
            import sys

            def guard(event, args):
                inet_socket = event == "socket.__new__" and args[1] in (
                    socket.AF_INET, socket.AF_INET6
                )
                if inet_socket or event in ("socket.connect", "socket.getaddrinfo"):
                    print({_NETWORK_VIOLATION!r}, file=sys.stderr, flush=True)
                    raise RuntimeError({_NETWORK_VIOLATION!r})

            sys.addaudithook(guard)
            print({_NETWORK_GUARD!r}, file=sys.stderr, flush=True)
            """),
        encoding="utf-8",
    )
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "enfusion_mcp.survey"],
        cwd=tmp_path,
        env={
            "PYTHONPATH": str(support),
            "PYTHONDONTWRITEBYTECODE": "1",
            "ENFUSION_PLATFORM_MODE": "native-linux-proton",
            "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
            "ENFUSION_PROTON_PREFIX": str(prefix),
            "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
            "ENFUSION_WORKBENCH_PORT": "5775",
            "ENFUSION_PROJECT_HOST_PATH": str(project),
            "ENFUSION_PROJECT_ENGINE_PATH": r"Z:\project",
            "ENFUSION_ALLOWED_WORLD": "$synthetic:world.ent",
            "ENFUSION_SAFE_MODE": "1",
            "ENFUSION_STATE_DIR": str(tmp_path / "state"),
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [False, True], ids=["stock", "bridge-opt-in"])
async def test_survey_stdio_discovery_and_rejection(
    survey_parameters: StdioServerParameters, tmp_path: Path, bridge: bool
) -> None:
    expected_tools = [
        "projects_get",
        "selection_get",
        "terrain_info",
        "terrain_materials",
        "terrain_tile",
    ]
    if bridge:
        survey_parameters.args.append("--bridge")
        expected_tools.append("scene_snapshot")

    meta = {
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": _MODERN,
            "io.modelcontextprotocol/clientInfo": _CLIENT_INFO,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }
    async with _stdio_process(survey_parameters) as process:
        discovery = await _request_message(process, 1, "server/discover", meta)
        assert _MODERN in discovery["result"]["supportedVersions"]
        listing = await _request_message(process, 2, "tools/list", meta)
        tools = listing["result"]["tools"]
        assert sorted(tool["name"] for tool in tools) == sorted(expected_tools)
        for tool in tools:
            assert tool["annotations"]["readOnlyHint"] is True
            assert tool["annotations"]["destructiveHint"] is False
            assert tool["inputSchema"]["additionalProperties"] is False
            assert tool["outputSchema"]["additionalProperties"] is False
            if tool["name"] == "scene_snapshot":
                assert tool["inputSchema"].get("properties", {}) == {}

        unknown_method = await _request_message(process, 3, "survey/unknown", meta)
        assert unknown_method["error"]["code"] == METHOD_NOT_FOUND
        invalid_calls: tuple[dict[str, object], ...] = (
            {"name": "vegetation_apply", "arguments": {}},
            {"name": "projects_get", "arguments": []},
        )
        if not bridge:
            invalid_calls += ({"name": "scene_snapshot", "arguments": {}},)
        for request_id, request in enumerate(invalid_calls, start=4):
            rejected = await _request_message(process, request_id, "tools/call", meta | request)
            assert rejected["error"]["code"] == INVALID_PARAMS

        invalid_arguments = await _request_message(
            process, 7, "tools/call", meta | {"name": "projects_get", "arguments": {"extra": 1}}
        )
        assert invalid_arguments["result"]["isError"] is True
        stderr = await _close_stdio(process)

    assert _NETWORK_GUARD in stderr
    assert _NETWORK_VIOLATION not in stderr
    assert "starting stock survey STDIO profile" in stderr
    assert not (tmp_path / "state").exists()
    world = tmp_path / "project" / "world.ent"
    assert list(world.parent.iterdir()) == [world]
    assert world.read_bytes() == _WORLD_CONTENTS


@pytest.mark.asyncio
async def test_survey_stdio_refuses_missing_safe_mode(
    survey_parameters: StdioServerParameters, tmp_path: Path
) -> None:
    assert survey_parameters.env is not None
    del survey_parameters.env["ENFUSION_SAFE_MODE"]
    async with _stdio_process(survey_parameters) as process:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=5)
        assert process.returncode == 2
    assert stdout == b""
    assert _NETWORK_GUARD.encode() in stderr
    assert _NETWORK_VIOLATION.encode() not in stderr
    assert b"refusing unsafe startup: invalid stock survey configuration" in stderr
    assert str(tmp_path).encode() not in stderr
    assert not (tmp_path / "state").exists()

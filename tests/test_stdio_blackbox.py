from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.types import INVALID_PARAMS
from test_service_planning import ApplyingNetClient, _catalog, _request, _service

from enfusion_mcp.models import CatalogEntry
from enfusion_mcp.net_api import JsonValue
from enfusion_mcp.server import create_server

_LEGACY = "2025-11-25"
_MODERN = "2026-07-28"
_CLIENT_INFO = {"name": "generic-blackbox", "version": "1.0"}
_IDEMPOTENCY_KEY = "00000000-0000-4000-8000-000000000001"
_MAX_PREFAB = "{0000000000000001}" + "Synthetic/" * 48 + "Synthetic01.et"


def _safe_env(tmp_path: Path) -> dict[str, str]:
    prefix = tmp_path / "prefix"
    project = tmp_path / "project"
    state = tmp_path / "state"
    dosdevices = prefix / "dosdevices"
    dosdevices.mkdir(parents=True)
    project.mkdir()
    (dosdevices / "z:").symlink_to(tmp_path)
    return {
        **os.environ,
        "ENFUSION_PLATFORM_MODE": "native-linux-proton",
        "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
        "ENFUSION_PROTON_PREFIX": str(prefix),
        "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
        "ENFUSION_WORKBENCH_PORT": "5775",
        "ENFUSION_PROJECT_HOST_PATH": str(project),
        "ENFUSION_PROJECT_ENGINE_PATH": r"Z:\project",
        "ENFUSION_ALLOWED_WORLD": "$myaddon:world.ent",
        "ENFUSION_SAFE_MODE": "1",
        "ENFUSION_STATE_DIR": str(state),
    }


def _stdio_parameters(tmp_path: Path) -> StdioServerParameters:
    root = Path(__file__).resolve().parents[1]
    return StdioServerParameters(
        command=str(root / ".venv/bin/enfusion-mcp"),
        args=[],
        cwd=root,
        env=_safe_env(tmp_path),
    )


@pytest.mark.asyncio
async def test_modern_stdio_discovery_and_generic_contract(tmp_path: Path) -> None:
    async with Client(_stdio_parameters(tmp_path)) as client:
        tools = await client.list_tools()
        assert client.protocol_version == "2026-07-28"
        assert [tool.name for tool in tools.tools] == [
            "workbench_status",
            "world_context",
            "vegetation_catalog",
            "vegetation_plan",
            "vegetation_apply",
        ]
        result = await client.call_tool("vegetation_catalog", {})
        assert result.structured_content is not None
        assert result.structured_content["production_ready"] is False


async def _write_message(process: asyncio.subprocess.Process, message: dict[str, Any]) -> None:
    assert process.stdin is not None
    process.stdin.write((json.dumps(message, separators=(",", ":")) + "\n").encode())
    await process.stdin.drain()


async def _read_message(process: asyncio.subprocess.Process) -> dict[str, Any]:
    assert process.stdout is not None
    line = await asyncio.wait_for(process.stdout.readline(), timeout=5)
    assert line.endswith(b"\n")
    value = json.loads(line)
    assert isinstance(value, dict)
    return value


@asynccontextmanager
async def _stdio_process(
    params: StdioServerParameters,
) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await asyncio.create_subprocess_exec(
        params.command,
        *params.args,
        cwd=params.cwd,
        env=params.env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024 * 1024,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()


async def _request_message(
    process: asyncio.subprocess.Process,
    request_id: int,
    method: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    await _write_message(
        process, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
    )
    reply = await _read_message(process)
    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == request_id
    return reply


async def _connect(process: asyncio.subprocess.Process, protocol_version: str) -> dict[str, Any]:
    if protocol_version == _MODERN:
        meta = {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": _MODERN,
                "io.modelcontextprotocol/clientInfo": _CLIENT_INFO,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        }
        discovered = await _request_message(process, 1, "server/discover", meta)
        assert _MODERN in discovered["result"]["supportedVersions"]
        assert "original plan ID and UUID" in discovered["result"]["instructions"]
        return meta

    initialized = await _request_message(
        process,
        1,
        "initialize",
        {"protocolVersion": _LEGACY, "capabilities": {}, "clientInfo": _CLIENT_INFO},
    )
    assert initialized["result"]["protocolVersion"] == _LEGACY
    assert "original plan ID and UUID" in initialized["result"]["instructions"]
    await _write_message(
        process, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
    )
    return {}


async def _close_stdio(process: asyncio.subprocess.Process) -> str:
    assert process.stdin is not None
    process.stdin.close()
    await asyncio.wait_for(process.wait(), timeout=5)
    assert process.returncode == 0
    assert process.stdout is not None
    assert await process.stdout.read() == b""
    assert process.stderr is not None
    return (await process.stderr.read()).decode()


@pytest.mark.parametrize("protocol_version", [_MODERN, _LEGACY])
@pytest.mark.asyncio
async def test_stdio_lifecycle_and_protocol_errors(tmp_path: Path, protocol_version: str) -> None:
    async with _stdio_process(_stdio_parameters(tmp_path)) as process:
        meta = await _connect(process, protocol_version)
        listed = await _request_message(process, 2, "tools/list", meta)
        assert len(listed["result"]["tools"]) == 5

        malformed_calls: tuple[dict[str, Any], ...] = (
            {"name": "unknown_tool", "arguments": {}},
            {"arguments": {}},
            {"name": 42},
            {"name": "vegetation_catalog", "arguments": []},
            {"name": "vegetation_catalog", "arguments": None},
        )
        for request_id, invalid_call in enumerate(malformed_calls, start=3):
            reply = await _request_message(process, request_id, "tools/call", meta | invalid_call)
            assert reply["error"]["code"] == INVALID_PARAMS
            assert "result" not in reply

        invalid = await _request_message(
            process,
            8,
            "tools/call",
            meta | {"name": "vegetation_plan", "arguments": {"count": "1"}},
        )
        assert invalid["result"]["isError"] is True
        assert "'count'" in invalid["result"]["content"][0]["text"]
        if protocol_version == _MODERN:
            assert invalid["result"]["resultType"] == "complete"
            assert "io.modelcontextprotocol/serverInfo" in invalid["result"]["_meta"]
        else:
            assert "resultType" not in invalid["result"]

        valid = await _request_message(
            process, 9, "tools/call", meta | {"name": "vegetation_catalog"}
        )
        assert valid["result"]["structuredContent"]["production_ready"] is False
        assert "starting safe STDIO profile" in await _close_stdio(process)


def _synthetic_stdio_parameters(tmp_path: Path, scenario: str) -> StdioServerParameters:
    script = Path(__file__).resolve()
    return StdioServerParameters(
        command=sys.executable,
        args=[str(script), str(tmp_path), scenario],
        cwd=script.parents[1],
    )


class _StdioNetClient(ApplyingNetClient):
    def __init__(self, catalog_hash: str, scenario: str) -> None:
        super().__init__(catalog_hash)
        self.scenario = scenario
        self.status_calls = 0
        if scenario == "lost-reply":
            self.mutation_error = TimeoutError("synthetic Workbench reply lost after send")
        if scenario == "reattached":
            self.selection_count = 0

    async def call(
        self, api_func: str, params: Mapping[str, JsonValue] | None = None, **kwargs: object
    ) -> JsonValue:
        if api_func == "IsWorkbenchRunning":
            self.status_calls += 1
            return {"IsRunning": True, "ScriptsCompiled": False}
        if api_func == "IsWorldEditorRunning":
            self.status_calls += 1
            return {"IsRunning": True}
        result = await super().call(api_func, params, **kwargs)
        if self.scenario == "stale" and api_func == "EnfusionMCP_TerrainSample":
            self.active_layer_locked = True
        return result


def _serve_synthetic_stdio(tmp_path: Path, scenario: str) -> None:
    catalog = replace(
        _catalog(create_enabled=True),
        entries=(CatalogEntry(resource_name=_MAX_PREFAB, label="Synthetic", provenance="test"),),
    )
    client = _StdioNetClient(catalog.catalog_hash, scenario)
    service, _ledger = _service(tmp_path, client, catalog)
    create_server(service).run(transport="stdio")
    counts = [
        client.context_calls,
        client.terrain_calls,
        client.mutation_calls,
        client.reconcile_calls,
    ]
    sys.stderr.write(f"Synthetic bridge call counts {json.dumps(counts)}\n")
    sys.stderr.write(f"Synthetic status probe count {client.status_calls}\n")


async def _structured_tool_call(
    process: asyncio.subprocess.Process,
    request_id: int,
    meta: dict[str, Any],
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    reply = await _request_message(
        process, request_id, "tools/call", meta | {"name": name, "arguments": arguments}
    )
    result = reply["result"]
    structured = result["structuredContent"]
    assert isinstance(structured, dict)
    assert result["isError"] is not structured["ok"]
    assert json.loads(result["content"][0]["text"]) == structured
    return structured


@pytest.mark.asyncio
async def test_stdio_projects_false_and_missing_compilation_flags(tmp_path: Path) -> None:
    async with _stdio_process(_synthetic_stdio_parameters(tmp_path, "status")) as process:
        meta = await _connect(process, _MODERN)
        status = await _structured_tool_call(process, 2, meta, "workbench_status", {})
        assert status["reachable"] is True
        assert status["workbench_running"] is True
        assert status["world_editor_running"] is True
        assert status["workbench_scripts_compiled"] is False
        assert status["world_editor_scripts_compiled"] is None
        stderr = await _close_stdio(process)
        assert "Synthetic bridge call counts [0, 0, 0, 0]" in stderr
        assert "Synthetic status probe count 2" in stderr


@pytest.mark.parametrize(
    ("scenario", "error_code", "call_counts"),
    [("stale", "STALE_CONTEXT", "[2, 1, 0, 0]"), ("lost-reply", "UNKNOWN_OUTCOME", "[2, 1, 1, 0]")],
)
@pytest.mark.asyncio
async def test_stdio_full_plan_stale_apply_and_lost_reply_reattachment(
    tmp_path: Path, scenario: str, error_code: str, call_counts: str
) -> None:
    async with _stdio_process(_synthetic_stdio_parameters(tmp_path, scenario)) as process:
        meta = await _connect(process, _MODERN)
        arguments = _request(seed=42).model_dump(mode="json") | {
            "count": 100.0,
            "palette": [{"prefab": _MAX_PREFAB, "weight": 1.0}],
        }
        plan = await _structured_tool_call(process, 2, meta, "vegetation_plan", arguments)
        assert plan["ok"] is True, plan["error"]
        assert plan["requested_count"] == len(plan["placements"]) == 100
        assert all(len(placement["prefab"]) == 512 for placement in plan["placements"])
        assert plan["review"]["accepted_count"] == 100
        assert plan["review"]["eligibility_code"] == "REVIEW_REQUIRED"
        apply_arguments = {"plan_id": plan["plan_id"], "idempotency_key": _IDEMPOTENCY_KEY}
        rejected = await _structured_tool_call(
            process, 3, meta, "vegetation_apply", apply_arguments
        )
        assert rejected["error"]["code"] == error_code
        assert rejected["error"]["unknown_outcome"] is (scenario == "lost-reply")
        assert f"Synthetic bridge call counts {call_counts}" in await _close_stdio(process)

    if scenario == "lost-reply":
        async with _stdio_process(_synthetic_stdio_parameters(tmp_path, "reattached")) as process:
            meta = await _connect(process, _MODERN)
            recovered = await _structured_tool_call(
                process, 2, meta, "vegetation_apply", apply_arguments
            )
            assert recovered["ok"] is True
            assert recovered["reconciled"] is True
            assert recovered["state"] == "APPLIED"
            assert recovered["operation_id"] == _IDEMPOTENCY_KEY
            assert (recovered["created_count"], recovered["matched_count"]) == (0, 100)
            assert "Synthetic bridge call counts [0, 0, 0, 1]" in await _close_stdio(process)


def test_runtime_has_no_model_vendor_imports() -> None:
    source_root = Path(__file__).resolve().parents[1] / "src/enfusion_mcp"
    banned = ("openai", "anthropic", "langchain", "langgraph", "codex", "claude")
    source = "\n".join(path.read_text() for path in source_root.glob("*.py")).lower()
    for name in banned:
        assert f"import {name}" not in source
        assert f"from {name}" not in source


if __name__ == "__main__":
    _serve_synthetic_stdio(Path(sys.argv[1]), sys.argv[2])

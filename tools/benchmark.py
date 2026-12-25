"""V07 offline benchmark. Run with PYTHONPATH=tests .venv/bin/python tools/benchmark.py."""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import selectors
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

import test_planner as planner_fixtures
import test_service_planning as service_fixtures

from enfusion_mcp.planner import (
    ALGORITHM_VERSION,
    NoTerrainCandidatesError,
    TerrainBounds,
    finalize_vegetation_plan,
    prepare_vegetation_plan,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from enfusion_mcp.models import Vec3, VegetationPlanInput
    from enfusion_mcp.net_api import JsonValue
    from enfusion_mcp.planner import PlanningContext
    from enfusion_mcp.service import SafeRuntimeService

_SECONDS_PER_MILLISECOND = 0.001
_PROBE_INTERVAL = 0.005
_LOCK_HOLD = 0.125
_BOUNDS = TerrainBounds(0.0, -100.0, 0.0, 4096.0, 100.0, 4096.0)
_SQLITE_WRITER = """
import sqlite3
import sys
import time
from contextlib import closing

with closing(sqlite3.connect(sys.argv[1], isolation_level=None, timeout=1.0)) as connection:
    connection.execute("BEGIN IMMEDIATE")
    started = time.perf_counter()
    print("ready", flush=True)
    time.sleep(float(sys.argv[2]))
    connection.execute("ROLLBACK")
    print(time.perf_counter() - started, flush=True)
"""


def _milliseconds(seconds: float) -> float:
    return round(seconds / _SECONDS_PER_MILLISECOND, 3)


def _corridor(width: float, *, vertices_per_side: int = 2) -> tuple[Vec3, ...]:
    offsets = tuple(3000.0 * index / (vertices_per_side - 1) for index in range(vertices_per_side))
    return tuple(
        [planner_fixtures._point(offset, offset) for offset in offsets]
        + [planner_fixtures._point(offset, offset + width) for offset in reversed(offsets)]
    )


def _measure_planner(
    context: PlanningContext,
    request: VegetationPlanInput,
    repeats: int,
) -> dict[str, object]:
    catalog = planner_fixtures._catalog()
    preparation_times = []
    finalization_times = []
    stats: dict[str, int] = {}
    sampled = 0
    outcome = ""
    for _ in range(repeats):
        started = time.perf_counter()
        try:
            prepared = prepare_vegetation_plan(context, request, catalog)
        except NoTerrainCandidatesError as error:
            preparation_times.append(time.perf_counter() - started)
            stats = dict(error.rejection_stats)
            outcome = error.code
        else:
            preparation_times.append(time.perf_counter() - started)
            sampled = len(prepared.terrain_queries)
            samples = planner_fixtures._flat_samples(prepared.terrain_queries)
            started = time.perf_counter()
            plan = finalize_vegetation_plan(
                prepared, samples, created_at=planner_fixtures.CREATED_AT
            )
            finalization_times.append(time.perf_counter() - started)
            stats = dict(plan.rejection_stats)
            outcome = plan.warnings[0] if plan.warnings else "COMPLETE"
    return {
        "vertices": len(context.shape_points_world),
        "requested": request.count,
        "candidate_attempts": stats["candidate_attempts"],
        "outside_polygon": stats["polygon_outside"],
        "sampled": sampled,
        "accepted": stats["accepted"],
        "outcome": outcome,
        "prepare_median_ms": _milliseconds(median(preparation_times)),
        "finalize_median_ms": (
            _milliseconds(median(finalization_times)) if finalization_times else None
        ),
    }


def _measure_inventory() -> dict[str, int | float]:
    requested = tuple(f"requested-{index}" for index in range(100))
    unrelated = tuple(f"source-{index}" for index in range(99_900))
    sources = unrelated + requested[:-1] + (requested[0],)

    started = time.perf_counter()
    repeated = {name: sum(source == name for source in sources) for name in requested}
    repeated_ms = _milliseconds(time.perf_counter() - started)
    started = time.perf_counter()
    one_pass = dict.fromkeys(requested, 0)
    for source in sources:
        if source in one_pass:
            one_pass[source] += 1
    one_pass_ms = _milliseconds(time.perf_counter() - started)
    if one_pass != repeated:
        raise RuntimeError("Inventory models disagree on name multiplicities")

    return {
        "sources": len(sources),
        "requested_names": len(requested),
        "absent_names": list(one_pass.values()).count(0),
        "duplicate_names": list(one_pass.values()).count(2),
        "repeated_lookup_count": len(sources) * len(requested),
        "one_pass_lookup_count": len(sources),
        "python_repeated_ms": repeated_ms,
        "python_one_pass_ms": one_pass_ms,
    }


class _ThinStripClient(service_fixtures.PlanningNetClient):
    async def call(
        self, api_func: str, params: Mapping[str, JsonValue] | None = None, **kwargs: object
    ) -> JsonValue:
        response = await super().call(api_func, params, **kwargs)
        if api_func == "EnfusionMCP_GetContext":
            assert isinstance(response, dict)
            response["shapePointsWorld"] = [
                {"x": point.x, "y": point.y, "z": point.z}
                for point in _corridor(0.25, vertices_per_side=500)
            ]
            response["terrainBounds"] = {
                "minX": _BOUNDS.min_x,
                "minY": _BOUNDS.min_y,
                "minZ": _BOUNDS.min_z,
                "maxX": _BOUNDS.max_x,
                "maxY": _BOUNDS.max_y,
                "maxZ": _BOUNDS.max_z,
            }
        return response


async def _context_probe(service: SafeRuntimeService, scheduled: float) -> tuple[float, float]:
    loop = asyncio.get_running_loop()
    await asyncio.sleep(max(0.0, scheduled - loop.time()))
    started = loop.time()
    response = await service.world_context()
    if not response.ok:
        raise RuntimeError(f"Synthetic world_context failed: {response.error}")
    return _milliseconds(started - scheduled), _milliseconds(loop.time() - scheduled)


async def _measure_service(
    service: SafeRuntimeService,
    request: VegetationPlanInput,
    *,
    expected: str,
) -> dict[str, float | int | str]:
    loop = asyncio.get_running_loop()
    started = loop.time()
    async with asyncio.TaskGroup() as group:
        probe = group.create_task(_context_probe(service, started + _PROBE_INTERVAL))
        plan = await service.vegetation_plan(request)
        duration = _milliseconds(loop.time() - started)
    late_by, probe_elapsed = probe.result()
    outcome = "OK" if plan.ok else plan.error.code if plan.error else "MISSING_ERROR"
    if outcome != expected:
        raise RuntimeError(f"Synthetic vegetation_plan expected {expected}, got {outcome}")
    return {
        "placement_count": len(plan.placements),
        "outcome": outcome,
        "plan_ms": duration,
        "probe_late_ms": late_by,
        "probe_due_to_response_ms": probe_elapsed,
    }


async def _measure_contended_service(
    service: SafeRuntimeService, database: Path, request: VegetationPlanInput
) -> dict[str, float | int | str]:
    # This child talks only to the fixture database and ends independently even
    # when the service blocks the asyncio event loop.
    with subprocess.Popen(  # noqa: ASYNC220, S603 - fixture setup before timing
        [sys.executable, "-c", _SQLITE_WRITER, str(database), str(_LOCK_HOLD)],
        stdout=subprocess.PIPE,
        text=True,
    ) as writer:
        assert writer.stdout is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(writer.stdout, selectors.EVENT_READ)
                if not selector.select(timeout=3.0) or writer.stdout.readline().strip() != "ready":
                    raise RuntimeError("The synthetic writer could not acquire its SQLite lock")
            timing = await _measure_service(service, request, expected="OK")
            elapsed, _ = writer.communicate(timeout=3.0)
            if writer.returncode != 0:
                raise RuntimeError("The synthetic writer could not release its SQLite lock")
            timing["lock_hold_ms"] = _milliseconds(float(elapsed))
            return timing
        finally:
            if writer.poll() is None:
                writer.kill()


async def _measure_responsiveness(root: Path) -> dict[str, dict[str, float | int | str]]:
    catalog = service_fixtures._catalog()
    regular, ledger = service_fixtures._service(
        root / "regular",
        service_fixtures.PlanningNetClient(catalog.catalog_hash),
        catalog,
        busy_timeout_seconds=1.0,
    )
    thin, _ = service_fixtures._service(
        root / "thin", _ThinStripClient(catalog.catalog_hash), catalog
    )
    request = service_fixtures._request().model_copy(update={"count": 1})
    control = await _measure_service(regular, request, expected="OK")
    geometry = await _measure_service(
        thin,
        request.model_copy(update={"count": 20, "min_spacing_m": 5.0}),
        expected="NO_TERRAIN_CANDIDATES",
    )

    sqlite = await _measure_contended_service(
        regular, ledger.database_path, request.model_copy(update={"seed": 1})
    )
    return {"control": control, "thin_strip": geometry, "sqlite_writer": sqlite}


def _planner_cases(repeats: int) -> dict[str, dict[str, object]]:
    open_context = planner_fixtures._context(
        points=planner_fixtures._rectangle(1000.0), bounds=_BOUNDS
    )
    cases = {
        f"open_{count}": (open_context, planner_fixtures._request(count=count))
        for count in (1, 10, 100)
    }
    corridor_request = planner_fixtures._request(count=20, min_spacing_m=5.0)
    for label, width, vertices_per_side in (
        ("corridor_025m", 0.25, 2),
        ("corridor_1m", 1.0, 2),
        ("strip_1000_vertices", 0.25, 500),
    ):
        cases[label] = (
            planner_fixtures._context(
                points=_corridor(width, vertices_per_side=vertices_per_side), bounds=_BOUNDS
            ),
            corridor_request,
        )
    return {
        label: _measure_planner(context, request, repeats)
        for label, (context, request) in cases.items()
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=3, help="repetitions per pure planner case")
    parser.add_argument(
        "--section",
        choices=("all", "planner", "inventory", "service"),
        default="all",
        help="run the full benchmark or just one section",
    )
    options = parser.parse_args()
    if options.repeats < 1:
        parser.error("--repeats must be positive")

    results: dict[str, object] = {
        "python_version": platform.python_version(),
        "sqlite_version": sqlite3.sqlite_version,
        "planner_algorithm": ALGORITHM_VERSION,
    }
    if options.section in {"all", "planner"}:
        results["planner_repeats"] = options.repeats
        results["planner"] = _planner_cases(options.repeats)
    if options.section in {"all", "inventory"}:
        results["synthetic_name_inventory"] = _measure_inventory()
    if options.section in {"all", "service"}:
        with TemporaryDirectory(prefix="enfusion-mcp-benchmark-") as directory:
            results["service_responsiveness"] = asyncio.run(
                _measure_responsiveness(Path(directory))
            )
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

from __future__ import annotations

import json
import struct
from dataclasses import replace
from decimal import ROUND_UP, Inexact, Rounded, localcontext
from typing import TYPE_CHECKING

import pytest
import test_planner as planner_fixtures
import test_service_planning as service_fixtures

from enfusion_mcp.planner import (
    PlannerError,
    PlanningContext,
    PreparedVegetationPlan,
    TerrainBounds,
    TerrainSample,
    finalize_vegetation_plan,
    plan_vegetation,
    prepare_vegetation_plan,
    underfilled_output,
    validate_vegetation_input,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _short_echo(value: float) -> float:
    short = float(format(value, ".9g"))
    assert planner_fixtures._wire_f32(short) == value
    return short


@pytest.mark.parametrize("offset", [1_000.0, 10_000.0])
def test_equivalent_engine_spellings_have_one_plan(offset: float) -> None:
    catalog = planner_fixtures._catalog()
    request = planner_fixtures._request(seed=42)
    wire = planner_fixtures._wire_f32
    height = wire(18.123456)
    vertices = tuple(
        planner_fixtures._point(wire(point.x + offset), wire(point.z + offset), height)
        for point in planner_fixtures._rectangle(wire(29.89123))
    )
    bounds = (wire(offset - 1.23456), -100.0, 0.0, wire(offset + 30.78912), height, 20_000.0)
    short_vertices = tuple(
        planner_fixtures._point(_short_echo(point.x), _short_echo(point.z), _short_echo(point.y))
        for point in vertices
    )

    def prepare(short: bool) -> PreparedVegetationPlan:
        context = planner_fixtures._context(
            points=short_vertices if short else vertices,
            bounds=TerrainBounds(*(_short_echo(value) if short else value for value in bounds)),
        )
        return prepare_vegetation_plan(context, request, catalog)

    exact, shortened = prepare(short=False), prepare(short=True)
    exact_samples = tuple(
        replace(sample, normal_x=wire(0.6), normal_y=wire(0.8))
        for sample in planner_fixtures._flat_samples(exact.terrain_queries, y=height)
    )
    short_samples = tuple(
        replace(
            sample,
            requested_x=_short_echo(sample.requested_x),
            requested_z=_short_echo(sample.requested_z),
            terrain_y=_short_echo(height),
            normal_x=_short_echo(wire(0.6)),
            normal_y=_short_echo(wire(0.8)),
        )
        for sample in exact_samples
    )
    assert any(
        first.requested_x != second.requested_x
        for first, second in zip(exact_samples, short_samples, strict=True)
    )

    expected = finalize_vegetation_plan(
        exact, exact_samples, created_at=planner_fixtures.CREATED_AT
    )
    result = finalize_vegetation_plan(
        shortened, short_samples, created_at=planner_fixtures.CREATED_AT
    )

    assert exact.terrain_queries == shortened.terrain_queries
    assert len(result.placements) == request.count
    assert result.canonical_json == expected.canonical_json
    assert result.plan_id == expected.plan_id


def test_equivalent_heights_hash_identically_in_the_same_context() -> None:
    prepared = prepare_vegetation_plan(
        planner_fixtures._context(), planner_fixtures._request(), planner_fixtures._catalog()
    )
    height = 16.000051498413086
    short = _short_echo(height)
    assert height != short
    exact, shortened = (
        finalize_vegetation_plan(
            prepared,
            planner_fixtures._flat_samples(prepared.terrain_queries, y=value),
            created_at=planner_fixtures.CREATED_AT,
        )
        for value in (height, short)
    )
    assert exact.plan_id == shortened.plan_id


def test_echo_one_binary32_step_away_is_rejected_within_the_same_micrometre() -> None:
    context = planner_fixtures._context(points=planner_fixtures._rectangle(1.0))
    prepared = prepare_vegetation_plan(
        context, planner_fixtures._request(count=1), planner_fixtures._catalog()
    )
    samples = list(planner_fixtures._flat_samples(prepared.terrain_queries))
    requested_x = samples[0].requested_x
    bits = int.from_bytes(struct.pack("<f", requested_x), "little")
    adjacent: float = struct.unpack("<f", (bits + 1).to_bytes(4, "little"))[0]
    assert round(requested_x * 1_000_000) == round(adjacent * 1_000_000)
    samples[0] = replace(samples[0], requested_x=adjacent)

    plan = finalize_vegetation_plan(prepared, samples, created_at=planner_fixtures.CREATED_AT)

    assert dict(plan.rejection_stats)["invalid_terrain_result"] == 1
    assert plan.placements[0].position.x != round(requested_x * 1_000_000) / 1_000_000


@pytest.mark.parametrize(
    "invalidate",
    [
        pytest.param(lambda sample: replace(sample, requested_x=1_000_001.0), id="x-bound"),
        pytest.param(lambda sample: replace(sample, requested_z=float("inf")), id="z-infinite"),
        pytest.param(lambda sample: replace(sample, terrain_y=1_000_001.0), id="y-bound"),
        pytest.param(lambda sample: replace(sample, normal_x=1e100), id="normal-wire-overflow"),
        pytest.param(lambda sample: replace(sample, normal_z=10**400), id="normal-int-overflow"),
    ],
)
def test_invalid_wire_measurements_count_as_invalid_terrain_results(
    invalidate: Callable[[TerrainSample], TerrainSample],
) -> None:
    prepared = prepare_vegetation_plan(
        planner_fixtures._context(), planner_fixtures._request(), planner_fixtures._catalog()
    )
    samples = list(planner_fixtures._flat_samples(prepared.terrain_queries))
    samples[-1] = invalidate(samples[-1])

    plan = finalize_vegetation_plan(prepared, samples, created_at=planner_fixtures.CREATED_AT)

    assert dict(plan.rejection_stats)["invalid_terrain_result"] == 1


@pytest.mark.parametrize("precision", [8, 28])
def test_decimal_context_does_not_affect_plan_or_set_caller_flags(precision: int) -> None:
    context = planner_fixtures._context(
        points=tuple(
            planner_fixtures._point(point.x + 10_000.0, point.z + 10_000.0)
            for point in planner_fixtures._rectangle()
        ),
        bounds=TerrainBounds(0.0, -100.0, 0.0, 20_000.0, 100.0, 20_000.0),
    )
    request = planner_fixtures._request(seed=42, scale_min=0.81234567, scale_max=1.23456789)
    catalog = planner_fixtures._catalog()
    args = (context, request, catalog, planner_fixtures._flat_samples)
    baseline = plan_vegetation(*args, created_at=planner_fixtures.CREATED_AT)

    with localcontext(prec=precision, rounding=ROUND_UP, Emax=9, Emin=-9) as ambient:
        ambient.traps[Inexact] = True
        ambient.traps[Rounded] = True
        ambient.clear_flags()
        planned = plan_vegetation(*args, created_at=planner_fixtures.CREATED_AT)
        assert not any(ambient.flags.values())

    assert planned.canonical_json == baseline.canonical_json


@pytest.mark.parametrize(
    ("minimum", "maximum", "expected_ppm"),
    [
        (0.8, 1.2, (800_000, 1_200_000)),
        (1.2, 1.2, (1_200_000, 1_200_000)),
        (1.0000009, 1.0000014, (1_000_001, 1_000_001)),
        (0.8000002, 1.2000008, (800_001, 1_200_000)),
    ],
)
def test_emitted_and_canonical_scales_respect_the_effective_interval(
    minimum: float, maximum: float, expected_ppm: tuple[int, int]
) -> None:
    catalog = planner_fixtures._catalog()
    request = planner_fixtures._request(scale_min=minimum, scale_max=maximum)
    prepared = prepare_vegetation_plan(planner_fixtures._context(), request, catalog)
    plan = finalize_vegetation_plan(
        prepared,
        planner_fixtures._flat_samples(prepared.terrain_queries),
        created_at=planner_fixtures.CREATED_AT,
    )
    constraints = json.loads(plan.canonical_json)["constraints"]
    wire = planner_fixtures._wire_f32

    assert (prepared.scale_min_units, prepared.scale_max_units) == expected_ppm
    assert (constraints["scaleMinPpm"], constraints["scaleMaxPpm"]) == expected_ppm
    for placement in plan.placements:
        assert minimum <= placement.scale <= maximum
        assert wire(minimum) <= wire(placement.scale) <= wire(maximum)


@pytest.mark.asyncio
async def test_empty_scale_interval_is_rejected_before_service_calls(tmp_path: Path) -> None:
    catalog = service_fixtures._catalog()
    client = service_fixtures.PlanningNetClient(catalog.catalog_hash)
    service, ledger = service_fixtures._service(tmp_path, client, catalog)
    request = service_fixtures._request().model_copy(
        update={"scale_min": 1.0000002, "scale_max": 1.0000004},
    )

    result = await service.vegetation_plan(request)

    assert not result.ok
    assert result.error is not None and result.error.code == "INVALID_SCALE"
    assert "representable" in result.error.message
    assert client.context_calls == client.terrain_calls == 0
    assert ledger.count_plans() == 0


def test_interval_without_a_whole_ppm_scale_is_invalid() -> None:
    request = planner_fixtures._request(scale_min=1.0000002, scale_max=1.0000004)

    with pytest.raises(PlannerError) as captured:
        validate_vegetation_input(request, planner_fixtures._catalog())

    assert captured.value.code == "INVALID_SCALE"


def _corridor(width: float) -> PlanningContext:
    point = planner_fixtures._point
    return planner_fixtures._context(
        points=(point(0, 0), point(3000, 3000), point(3000, 3000 + width), point(0, width)),
        bounds=TerrainBounds(-1.0, -100.0, -1.0, 4096.0, 100.0, 4096.0),
    )


def test_exhausted_thin_corridor_budget_is_reported_without_sampling() -> None:
    request = planner_fixtures._request(count=20, seed=0, min_spacing_m=5)

    with pytest.raises(PlannerError) as captured:
        prepare_vegetation_plan(_corridor(0.25), request, planner_fixtures._catalog())
    output = underfilled_output(request, captured.value)

    assert output.error is not None and output.error.code == "NO_TERRAIN_CANDIDATES"
    assert "attempt budget" in output.error.message
    assert output.rejection_stats["candidate_attempts"] == 10_000
    assert output.rejection_stats["polygon_outside"] == 10_000
    assert output.rejection_stats["no_terrain"] == output.rejection_stats["slope_exceeded"] == 0


def test_thin_corridor_can_return_a_partial_plan_after_exhausting_the_budget() -> None:
    request = planner_fixtures._request(count=20, seed=0, min_spacing_m=5)
    plan = plan_vegetation(
        _corridor(1.0),
        request,
        planner_fixtures._catalog(),
        planner_fixtures._flat_samples,
        created_at=planner_fixtures.CREATED_AT,
    )
    stats = dict(plan.rejection_stats)

    assert stats["candidate_attempts"] == 10_000
    assert stats["polygon_outside"] == 9_993
    assert stats["accepted"] == len(plan.placements) == 7
    assert plan.warnings == ("UNDERFILLED",)

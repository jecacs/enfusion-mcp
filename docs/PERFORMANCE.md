# Offline vegetation performance

From the Python repository root, using the existing development environment:

```sh
PYTHONPATH=tests .venv/bin/python tools/benchmark.py
```

The command prints JSON with planner timings, service responsiveness, and name
inventory counts. It reuses the planner and service test fixtures and creates
its own temporary synthetic Wine project and SQLite ledger. The service uses
an in-process fake bridge. Run the same command after changing the planner,
service, or ledger. The default is three pure-planner runs per case.
`--repeats 1` runs each case once for a faster check. Use `--section service`
when comparing changes that affect only the service's event loop. Compare
captures from the same machine under similar load.

## What the benchmark measures

- The open square is 1,000 m on each side. Requests for 1, 10, and 100
  placements run with seed 0, 1 m spacing, and synthetic flat ground. The
  planner reports elapsed preparation and finalization separately. Synthetic
  terrain reply construction is outside the finalization measurement.
- The [G04 corridors](AUDIT_2026-12-24.md#product-gaps-and-performance-limits)
  span 3,000 m on both X and Z, with 0.25 m or 1 m offsets along Z.
  Their 20-placement request uses seed 0 and 5 m spacing. The maximum-vertex
  stress case subdivides both long sides of the 0.25 m corridor into 500
  vertices each, so generation still exhausts all 10,000 attempts.
- The synthetic inventory has 100,000 sources and 100 requested names. It
  includes one absent name and one duplicate. The Python models compare
  repeated full scans with a single traversal while verifying identical name
  multiplicities. Timings cover Python strings and dictionaries. Lookup
  counts illustrate the Enforce inventory access pattern per observation phase
  before V07.
- The service sample runs actual `vegetation_plan` and schedules a concurrent
  `world_context` call 5 ms after starting each plan. It reports when the
  context call could first run and its response time relative to that
  deadline. The three cases are an uncontended one-placement request, the
  1,000-vertex strip, and a one-placement request while another connection
  holds a `BEGIN IMMEDIATE` transaction on the same ledger for 125 ms.
  The writer runs in a separate process and the second plan uses another seed.

## Baseline before V07 service offload

Captured 2026-12-25 on Linux x86-64, AMD Ryzen 9 5950X, CPython 3.11.16, and
SQLite 3.53.1. The checkout included the V03 planner, the V04 read-only bridge
protocol, and the V05 service. Pure planner rows are medians from
`--section planner --repeats 3`. The inventory and service rows are from one
full run with `--repeats 1` in the same execution environment used for the
threaded comparison.

| Planner case | Vertices | Requested | Attempts | Sampled | Accepted | Prepare (ms) | Finalize (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Open square | 4 | 1 | 64 | 64 | 1 | 1.144 | 1.422 |
| Open square | 4 | 10 | 100 | 100 | 10 | 1.573 | 2.394 |
| Open square | 4 | 100 | 1,000 | 1,000 | 100 | 15.236 | 48.353 |
| G04 corridor, 0.25 m Z offset | 4 | 20 | 10,000 | 0 | 0 | 104.989 | — |
| G04 corridor, 1 m Z offset | 4 | 20 | 10,000 | 7 | 7 | 110.602 | 0.988 |
| Subdivided corridor, 0.25 m Z offset | 1,000 | 20 | 10,000 | 0 | 0 | 5,376.957 | — |

Both empty corridors returned `NO_TERRAIN_CANDIDATES`. The 1 m corridor
rejected 9,993 attempts outside its polygon and returned `UNDERFILLED`.

| Python inventory model | Source lookups | Elapsed (ms) |
| --- | ---: | ---: |
| Repeated scan for each requested name | 10,000,000 | 397.348 |
| Single scan for all requested names | 100,000 | 3.535 |

| Service case | Plan (ms) | Context probe late (ms) | Context response after deadline (ms) |
| --- | ---: | ---: | ---: |
| Uncontended control | 5.183 | 0.235 | 0.682 |
| 1,000-vertex strip | 4,914.567 | 4,909.639 | 4,913.461 |
| Contended SQLite writer | 136.586 | 131.700 | 133.113 |

The SQLite writer held its transaction for 125.162 ms. Both one-placement
requests completed successfully. The strip completed with
`NO_TERRAIN_CANDIDATES`, so its delay came before the terrain request and
SQLite write.

## After V07 service offload

The matching `--repeats 1` run used the same host, Python, SQLite, fixtures,
and 5 ms probe deadline.

| Service case | Plan (ms) | Context probe late (ms) | Context response after deadline (ms) |
| --- | ---: | ---: | ---: |
| Uncontended control | 8.321 | 0.947 | 2.029 |
| 1,000-vertex strip | 5,038.226 | 8.425 | 94.050 |
| Contended SQLite writer | 137.970 | 0.764 | 1.546 |

The strip still exhausted the attempt budget and took about five seconds.
The context call started 8.425 ms after its deadline during that work, and
the response arrived 94.050 ms after the deadline. The writer held the
transaction for 125.144 ms and the contended plan still took about 138 ms.
The context response arrived 1.546 ms after its deadline during the wait.
The placement counts and outcomes matched the baseline.

Use these local observations to compare revisions on the same host. Runtime
latency and timeout margin with the actual decoder and editor inventory need
Workbench qualification under [V10](DEV_PLAN.md#v10).

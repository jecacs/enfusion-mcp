# Engineering handoff

This page records implementation progress and the next verification step.
The [development plan](DEV_PLAN.md) defines acceptance criteria. For setup,
start with the [user guides](README.md#set-up-a-client). For the status of an
individual editor operation, use the [local ledger](MAINTENANCE.md).

## Resume point

**V01–V07 verified offline · D01 ready · V08 pending bridge qualification · 2026-12-26**

The default build remains read-only. The Python server, bridge sources,
tests and catalog builder are available in the repository. No production
vegetation prefabs have been verified and the editor integration remains
experimental.

**Next step** · Start [D01](DEV_PLAN.md#d01) with a synthetic test of
Proton path mapping, shared SQLite state and sender identity across
container restarts. The goal is a Docker-only installation for Linux users.
No Docker implementation or published image is available yet.

**Workbench preflight · 2026-12-26** · Based on `65bc1d1`, the native client
started with an unrelated disconnected Proton drive and obtained both module
statuses through STDIO. The [path guide](LINUX_PROTON.md#path-and-resource-checks)
covers drive failures. All five [survey tools](SCENE_SURVEY.md#stock-reads)
also completed through a separate STDIO session against stock Workbench.
The default five vegetation tools are unchanged.

**Selection evidence.** The [stock handler tests](NET_API_PROTOCOL.md#reading-workbench-without-the-bridge)
compared the NET API with the operator's selection in the editor.
Single and multiple prefab selections matched the editor counts. Each prefab
returned a resource and a 12-value transform. The original transform was
unchanged in the group. A selected Forest Generator returned only its own
resource and transform. Selecting the parent `SplineShapeEntity` directly
produced `Ok` with `{}` twice while the editor showed one selected object.
Selecting both showed two objects in the editor. Both stock replies matched
the generator-only result. For [M01](DEV_PLAN.md#stage-2-agent-assisted-level-design),
test identical replies for different editor selections and keep the total
unknown without independent evidence. Numeric positions still need a
comparison with Object Properties.
Use the module frame in `tests/test_net_api.py` for offline transport checks.
The stock replies establish neither the active world file nor bridge readiness.

**Scene bridge.** The tested Workbench build rejected `EvaluateScript` as
an undefined function. No MCP profile calls it. The separate `--bridge`
survey option exposes `scene_snapshot` for camera, hierarchy, polyline
and spline inspection. Only the Python contract and Enforce source have
offline evidence. Resume at the [scene qualification checklist](SCENE_SURVEY.md#qualification-checklist)
after approval for a disposable copy. The handler is independent of V08.

**Repository checks** · Consult [the security policy](../SECURITY.md) for
the lockfile and repository checks. Keep the existing Linux matrix green.
Review Dependabot proposals manually, including changes to pinned actions.

**Editor boundary** · [V08](DEV_PLAN.md#v08) requires a disposable addon
copy and a separately approved, read-only trial. Before any installation,
check the revision and the [handler hashes](#offline-evidence).

```sh
git status --short --branch
git log -1 --oneline
.venv/bin/python -m tools.build_catalog --check
sha256sum bridge/Scripts/WorkbenchGame/EnfusionMCP/*.c
```

If the hashes differ, review the source changes and repeat the affected
checks. Do not start the editor, install files or connect to a real endpoint
as part of offline development. Only after the target and installation have
been approved and the operator has opened Workbench manually, follow the
[initial editor checks](BRIDGE_INSTALLATION_PLAN.md#first-live-validation).
Stop on any script error. Write testing requires a separate V10 decision.

## Compatibility and remaining evidence

Keep plan schema 2, the v2 placement algorithm, bridge protocol v2 and
ledger schema 3 together. Resolve outstanding operations with the matching
runtime before upgrading. Never infer the original project for a legacy plan.

Script compilation, real decoder precision, world identity across addon
copies, native inventory semantics, resource loading, transform readback,
rollback and Undo need editor evidence. [Level design operations](DESIGN_MCP.md)
remain a proposal for the stage after the first vegetation release.

## Offline evidence

| Check | Result at the accepted revision |
| --- | --- |
| Local survey and preflight changes based on `65bc1d1` | On 2026-12-26, `.venv/bin/pytest -q` passed all 1,052 tests in the existing Python 3.11 environment and a clean Python 3.14 install from `uv.lock`. The latter also passed the [development checks](../README.md#development) including package validation |
| [Linux CI for `268a297`](https://github.com/jecacs/enfusion-mcp/actions/runs/51794765379) | All 726 tests passed on each of Python 3.11, 3.12, 3.13 and 3.14. Ruff, mypy, lockfile, generated catalog and package checks passed |
| Package verification | All 726 tests passed locally on CPython 3.11.16 with the installed wheel and tests extracted from the source distribution using existing locked dependencies |
| Enforce contract | 58 tests inspected the staged source. Workbench compilation was outside the test environment |
| Ledger upgrades | Temporary databases from `1a633cb` and `12cb93c` migrated from schemas 1 and 2 to schema 3 with event history and unresolved operations preserved |
| [Audit regressions](AUDIT_2026-12-24.md) | Equivalent terrain echoes produced identical 12-placement plans. An ambiguous create reply led to one create and one reconciliation |

The [first CI run](https://github.com/jecacs/enfusion-mcp/actions/runs/51794278214)
exposed a test server shutdown hang. [The fix](https://github.com/jecacs/enfusion-mcp/commit/268a297aa49de4ecbaef0f352ec487961491d2c8)
closes active connections before waiting for shutdown. Check the
[latest matrix](https://github.com/jecacs/enfusion-mcp/actions/workflows/ci.yml)
for the exact revision being released.

The read-only build ID is `enfusion-mcp-bridge-v2-read-only`. The empty
allowlist and disabled create switch are intentional. The generated
[metadata](../src/enfusion_mcp/_catalog_metadata.py) pins these files.

| Staged handler | SHA-256 at offline acceptance |
| --- | --- |
| `EnfusionMCP_GetContext.c` | `30ce62a0945ecda93819f31060e8854bc95a7f1e02a464e574e675b011428f8e` |
| `EnfusionMCP_TerrainSample.c` | `321004ad7471299fa0980393caa56f9813203f52d673a8c3092d88d52c5ece2e` |
| `EnfusionMCP_VegetationApply.c` | `87afc028611b02025306cae0545a246b07aa0ebb1924a00ec8273615a642a1c6` |

## Task register

Use [delivery dependencies](DEV_PLAN.md#delivery-order) and the
[second-stage plan](DEV_PLAN.md#stage-2-agent-assisted-level-design) to decide
what can start. Rows are in default pickup order. The resume point names the
primary task. Independent tasks may run concurrently under separate owners.

| ID | Status | Owner | Last verified step or reason to wait |
| --- | --- | --- | --- |
| [V01](DEV_PLAN.md#v01) | DONE | — | 2026-12-25 · [Validated response and recovery rules](VEGETATION_MCP.md#apply-and-reconciliation) |
| [V02](DEV_PLAN.md#v02) | DONE | — | 2026-12-25 · [Schema 3, locks and maintenance](MAINTENANCE.md) |
| [V03](DEV_PLAN.md#v03) | DONE | — | 2026-12-25 · [Binary32, decimal and scale regressions](../tests/test_terrain_precision.py) |
| [V04](DEV_PLAN.md#v04) | DONE | — | 2026-12-25 · [Offline v2 snapshot contract](ENFORCE_BRIDGE.md#version-2-integration-contract). Real project evidence awaits V08 |
| [V05](DEV_PLAN.md#v05) | DONE | — | 2026-12-25 · [Both STDIO lifecycles, stale context, maximum batch and reattachment](../tests/test_stdio_blackbox.py) |
| [V06](DEV_PLAN.md#v06) | DONE | — | 2026-12-25 · [Read-only generation and synthetic candidate tests](CATALOG.md). No real resources validated |
| [V07](DEV_PLAN.md#v07) | DONE | — | 2026-12-25 · [Inventory and responsiveness](PERFORMANCE.md), [hosted Python matrix](#offline-evidence). Native timings await V10 |
| [D01](DEV_PLAN.md#d01) | READY | — | Docker packaging without host Python. Begin with offline mount and state tests |
| [V08](DEV_PLAN.md#v08) | BLOCKED | — | Stock module checks passed. Next, obtain a disposable target and approval to install and validate the three staged handlers |
| [V09](DEV_PLAN.md#v09) | QUEUED | — | Real resources and planning |
| [V10](DEV_PLAN.md#v10) | QUEUED | — | Controlled writes and Undo |
| [V11](DEV_PLAN.md#v11) | QUEUED | — | Release and upgrade drill |
| M01 | QUEUED | — | Stock reads available separately. The scene bridge needs qualification. Site coverage and catalog queries remain open |
| M02 | QUEUED | — | Site design and preview |
| M03 | QUEUED | — | Objects and houses |
| M04 | QUEUED | — | Revisions and layers |
| M05 | QUEUED | — | Terrain heights |
| M06 | QUEUED | — | Surface materials |
| M07 | QUEUED | — | Native forests |
| M08 | QUEUED | — | Editable fences |
| M09 | QUEUED | — | Integrated site and revision |
| M10 | QUEUED | — | Extensions |

## Updating the handoff

The integrating contributor maintains this record. For parallel work,
record one owner and a file scope per active task. Keep the primary task
first in the resume point and preserve other contributors' checkpoints.

| Status | When to use it |
| --- | --- |
| `QUEUED` | Prerequisites remain |
| `READY` | Dependencies are satisfied and the task is available |
| `ACTIVE` | A contributor has claimed the work |
| `PAUSED` | Work can resume from a recorded step |
| `BLOCKED` | A specific prerequisite, decision or authorization is missing |
| `REVIEW` | An implementation is ready for independent review |
| `DONE` | Scope, applicable tests, documentation and independent review are complete |

Refresh the record after significant changes and before handing work over.
Check the working tree against the recorded revision. A stale claim requires
an ownership check. For a paused task, include enough evidence to continue
without repeating a completed step.

```text
Task and step / status / date / owner and file scope
Base revision / commit or outstanding paths
Last verified step / decisions and invariants
Commands actually run / results and pending checks
Review findings / blockers and conditions to resume
Next action / file and symbol / expected result
```

When a package closes, link its evidence, update dependent tasks and
identify the next unfinished step. Keep instructions for private targets,
operational approvals and project data outside this repository.

# Engineering handoff

Read [AGENTS.md](../AGENTS.md) first. This file tracks development progress
across sessions. The [plan](DEV_PLAN.md) defines the work. The runtime ledger
remains the authority for actual Workbench operations.

## Resume point

**V01–V07 accepted offline · V08 blocked · 2026-12-25 · No active writer**

**Owner instruction** · Do not launch the editor. The completed assignment
ends before Workbench. No Steam or Proton launch, real addon or user-state
access, handler installation, port 5775 request, live validation or mutation
was performed. Future editor work needs the owner's explicit scope. Never
infer that an editor session is running or that a previous approval applies.

**Next step** · [V08](DEV_PLAN.md#v08) is the first unverified package.
For an offline continuation, verify the current revision, rerun
`.venv/bin/python -m tools.build_catalog --check` and compare the staged
hashes with the [offline record](#offline-evidence). If they differ, review
the source changes and repeat affected checks. Do not copy any files into
an addon. Once the owner has selected a disposable copy, approved the
specific installation and read checks, and opened Workbench manually,
follow the [installation procedure](BRIDGE_INSTALLATION_PLAN.md#installation-procedure).
Start with module statuses and `ValidateScripts`. Stop on any script error.
A live write remains a separate V10 decision.

## Working tree and evidence

- **Code baseline** · V01–V07 was developed against `main` at
  `12cb93cef87eedebb3320eb8c712e6323f1ab6b2`. The offline implementation,
  tests, CI workflow and documentation travel together in this revision.
  Check `git status --short --branch` and `git log -1 --oneline` before
  resuming. No package release or deployment is included.
- **Decisions** · The checked-in profile is read-only. Plan schema 2,
  algorithm v2, bridge protocol v2 and ledger schema 3 must travel together.
  Resolve outstanding operations with the corresponding runtime before
  upgrading. Never infer the original project for a legacy plan.
- **Unverified** · Script compilation, actual decoder precision, world
  identity across real copies, native inventory semantics, resource loading,
  transform readback, rollback and Undo require future Workbench validation.
  Stage 2 [design operations](DESIGN_MCP.md) follow the vegetation release.

## Offline evidence

The lead and independent reviewers checked the local candidate on Linux,
CPython 3.11.16. All delegated development and review used GPT-6.2 Sol.
The original [audit](AUDIT_2026-12-24.md) describes the earlier revision.

- `.venv/bin/pytest -q --tb=short` passed **726 tests** in the checkout.
  The same 726 passed from an extracted sdist using the installed wheel and
  the existing local dependency set. The 58 Enforce contract tests inspect
  source. No Enforce runtime ran. The restricted sandbox prevented asyncio
  worker wakeups in some probes. The full runs used normal local process
  support and only synthetic projects, temporary ledgers and fake listeners.
- Ruff lint and format, strict mypy including tools, offline lock verification,
  the default catalog check, offline sdist/wheel build and Twine checks passed.
  The [CI workflow](../.github/workflows/ci.yml) passed actionlint.
  Check the [hosted Python 3.11–3.14 matrix](https://github.com/jecacs/enfusion-mcp/actions/workflows/ci.yml)
  for the exact revision under review. Require a passing run before release.
  See [V07](DEV_PLAN.md#v07) and the [verification commands](DEV_PLAN.md#v11).
- The [first hosted run](https://github.com/jecacs/enfusion-mcp/actions/runs/51794278214)
  on `91b4041` exposed a test fixture hang. The fake TCP server waited for
  active connections before cancelling deliberately stalled handlers.
  The follow-up closes those connections before awaiting server shutdown.
  A bounded local probe reproduced the hang on Python 3.12 and 3.14 and
  passed three times each on 3.11, 3.12 and 3.14 after the fix.
- Real schema 1 and 2 implementations from `1a633cb` and `12cb93c` created
  temporary databases. Schema 3 preserved uncertain bindings and history.
  Review also verified that a malformed database is refused before WAL
  changes and retirement cannot mix two project or endpoint identities.
- A05 now produces one create and one reconciliation for the injected
  uncertain outcome. A04 produces identical 12-placement plans for both
  echo representations. Follow-up fixes cover cancellation during TCP and
  writer teardown, invalid Unicode, fresh Shape vertices and complete match
  counts after a failed editor verification.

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
| [V07](DEV_PLAN.md#v07) | DONE | — | 2026-12-25 · [Inventory and responsiveness](PERFORMANCE.md), local CI checks and [test server cleanup](../tests/test_net_api.py). Check hosted results for the current SHA |
| [V08](DEV_PLAN.md#v08) | BLOCKED | — | Owner requested no editor launch. Await approved disposable target, installation and live read scope |
| [V09](DEV_PLAN.md#v09) | QUEUED | — | Real resources and planning |
| [V10](DEV_PLAN.md#v10) | QUEUED | — | Controlled writes and Undo |
| [V11](DEV_PLAN.md#v11) | QUEUED | — | Release and upgrade drill |
| M01 | QUEUED | — | Survey and catalog |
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

Only the lead edits this file. A solo agent acts as lead. Delegated agents
send progress, check results and remaining work to the lead.

1. **Claim.** The lead rechecks the latest record and working tree, then sets
   the assigned row to `ACTIVE` with an owner and file scope before work
   starts. A stale claim requires checking actual work and ownership.
   `QUEUED` means prerequisites remain. Set `READY` once they are met.
2. **Checkpoint.** Replace the resume point and working-tree notes with
   actual evidence. Use the template below per unfinished assignment.
   Keep the main assignment first. Retain the other owners' checkpoints.
   Update after a failing regression, a fix, review feedback and verification.
   Include failing commands and checks still pending, even for partial work.
3. **Pause or review.** Use `PAUSED` for unfinished work ready to resume,
   `BLOCKED` for an obstacle with a named unblock condition, or `REVIEW`
   for a candidate awaiting review. Release ownership when no longer editing.
   Preserve any open findings and state whether checks predate the latest diff.
4. **Finish.** Mark `DONE` only after the package's acceptance criteria,
   applicable verification, documentation and independent review pass.
   Retain a dated summary and evidence reference in its row. Reopen the row
   if later evidence invalidates completion. Re-evaluate dependencies.
   Point the next agent at unfinished work first, otherwise the first eligible
   `READY` task. If none can proceed, record the exact blocker or completion.
5. **Transfer.** Compare this record with Git status before leaving.
   Carry local edits with the handoff. Keep machine paths, credentials,
   private map data and live operation identifiers out of repository docs.
   Refer to the appropriate private evidence location when needed.

```text
Package / step / status / date / owner and file scope
Branch and base revision / current change reference or uncommitted paths
Last verified step / decisions and invariants to preserve
Checks actually run / outcomes / failures / checks still pending
Review findings / blockers and conditions to resume / live actions if any
Exact next action / file and symbol / command / expected result
```

## Prompt for a new session

> Continue development in the Python enfusion-mcp repository. From the arma
> workspace, enter enfusion-mcp/ first. Read AGENTS.md and docs/HANDOFF.md,
> verify the checkout, then resume the recorded step
> using docs/DEV_PLAN.md. Preserve existing work and respect ownership and
> live-operation boundaries. Update the handoff with results and the exact
> next action before stopping. Keep repository changes and agent assignments
> in English.

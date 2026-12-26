# Enfusion MCP development plan

**Next development task** · [D01 · Docker distribution](#d01) will let a
Linux user start the MCP server without installing Python or uv on the host.
The [handoff](HANDOFF.md#resume-point) tracks progress and dependencies.
The [stock Workbench checks](NET_API_PROTOCOL.md#reading-workbench-without-the-bridge)
leave custom bridge qualification as a separate [V08](#v08) milestone.
The [survey profile](SCENE_SURVEY.md) is available independently. Its
optional scene bridge has a separate [qualification checklist](SCENE_SURVEY.md#qualification-checklist).

**Baseline** · 2026-12-24 · `main` at `12cb93c` · `0.1.0a0`

**Product direction · 2026-12-25** · An agent should take a level design
brief, inspect the map, design a complete site, carry out the reviewed edits
and revise individual parts on request. The map author sets the intent and
constraints. The agent chooses compatible assets and works out the geometry.
See the [example brief and acceptance scenarios](LEVEL_DESIGN.md).

**Delivery decision** · Ship a usable vegetation workflow first. Build the
[level design workflow](#stage-2-agent-assisted-level-design) in the second
stage. The [audit](AUDIT_2026-12-24.md) records
the failing cases, affected lines and evidence limits. The [A–C plan](IMPLEMENTATION_PLAN.md)
is historical. See the [task register](HANDOFF.md#task-register) for progress.

## What counts as a working vegetation release

A map author opens a configured addon under Linux/Proton, activates an existing
`MCP_Preview` or `MCP_Vegetation` layer, selects one named, closed polygon,
chooses tested vegetation prefabs and reviews a reproducible placement list.
One approved application creates up to 100 unsaved entities in one editor
action. The author can check an uncertain response from another client,
undo the entire batch with one Ctrl+Z and decide when to save manually.

Keep the five vegetation STDIO tools, one loopback endpoint and a shared local ledger.
Preserve the 30-minute immutable TTL, exact resource membership, bounded
planning, one terrain batch, and endpoint-wide serialization. No automatic
launch, install, save, layer creation, script evaluation or general NET API
proxy. No automatic create retry. Every operation must remain tied to the
reviewed project, world, subscene, layer, Shape, build and catalog.

**Verification boundary** · Synthetic catalogs exercise the workflow offline.
The checked-in profile has no verified prefabs and the staged bridge rejects
creation independently. Passing the Python suite does not remove either
restriction. See [catalog builds](CATALOG.md), [local maintenance](MAINTENANCE.md)
and [offline measurements](PERFORMANCE.md).

## Delivery order

P0 blocks accepting a write candidate. P1 is required for the first supported release.
P2 denotes work that can follow it. D01 is the next independent packaging
task. The existing native release path remains available without Docker.
V01–V07 and D01 use synthetic data only.
V08 onward requires the specific live access described below. An owner is the
component responsible for the change. Integrate overlapping files sequentially.

| Order | Priority | Package and owner | Requires | Audit |
| --- | --- | --- | --- | --- |
| [V01](#v01) | P0 | Trustworthy responses · transport and coordinator | None | A05, A08 |
| [V02](#v02) | P0 | Reliable state and recovery · ledger | Start in parallel with V01, integrate coordinator changes after V01 | A06, A07, A13, G02 |
| [V03](#v03) | P0 | Stable geometry and numeric contract · planner | Independent of V01/V02 | A04, A12, G04 |
| [V04](#v04) | P0 | Project identity and editor snapshot · Python and Enforce | V01–V03 | A01–A03, A09, A11 |
| [V05](#v05) | P1 | Readiness, review and recovery UX · MCP and CLI | V04 | A08–A11, G02 |
| [V06](#v06) | P0 | Catalog and candidate builds · packaging | V04, can overlap V05 | G01 |
| [V07](#v07) | P1 | Large maps and regression checks · bridge and tests | V05, V06 | G03, G04 |
| [D01](#d01) | Next | Docker distribution and client setup · packaging | V07, independent of live editor access | Installation usability |
| [V08](#v08) | P0 | Read-only Workbench qualification · integration | V01–V07 and reviewed installation | A01–A04, A09, A14, G01 |
| [V09](#v09) | P0 | Verified resources and first live plan · content and QA | V08 | G01 |
| [V10](#v10) | P0 | Controlled writes, rollback and Undo · release QA | V09, separate candidate and plan approvals | A01–A08, G01–G03 |
| [V11](#v11) | P1 | Release and upgrade drill · maintainer | V10 and independent review | G01–G04 |

For each package, add the regression, implement the smallest correction, run
the focused tests and update the named contract before integrating. Keep
the [architecture](ARCHITECTURE.md) and [operating guide](MULTI_AGENT.md)
consistent with the resulting state transitions.

## Stage 1 · Vegetation

### V01

**Make create and reconcile outcomes unambiguous.** Change `net_api.py`,
`bridge_models.py`, `coordinator.py` and the apply output in `models.py`
and `service.py`. Document the outcomes in [VEGETATION_MCP.md](VEGETATION_MCP.md).

| Step | Work and evidence |
| --- | --- |
| V01.1 | Turn the [A05 injected reply](AUDIT_2026-12-24.md#same-key-replay-example) into a failing regression in [test_service_planning.py](../tests/test_service_planning.py). Assert ledger state, public uncertainty, endpoint blocking and create/reconcile counts. Preserve the legitimate rejection control |
| V01.2 | Reject duplicate keys in [net_api.py](../src/enfusion_mcp/net_api.py). Cover nested and top-level duplicates in [test_net_api.py](../tests/test_net_api.py), including a malformed reply after a mutation send |
| V01.3 | Match [coordinator.py](../src/enfusion_mcp/coordinator.py) and [bridge_models.py](../src/enfusion_mcp/bridge_models.py) to the [Apply handler](../bridge/Scripts/WorkbenchGame/EnfusionMCP/EnfusionMCP_VegetationApply.c). Test the response matrix below in [test_coordinator.py](../tests/test_coordinator.py) |
| V01.4 | Carry rejection reasons, uncertainty, observed matches and creation counts through the service and MCP output. Verify the public contract and update the workflow docs. Run the package checks and obtain independent review |

- Reject duplicate JSON keys at every nesting level before model validation.
  Check response identity, mode, state, status, error code, counts, names and
  rollback flag together. Enumerate the actual pre-action rejection codes from
  Apply. An unrecognized or contradictory create result after transmission
  must leave the ledger fenced. Preserve bounded diagnostics.
- Separate a proven unsent attempt from a trusted pre-action rejection in
  the event history. Only those two cases allow an explicit same-key retry of
  a still-valid plan after fresh preflight. Keep existing unsent `PLANNED`
  crash recovery. An operation with an uncertain send can only reconcile.
- On read-only rejection return the original `EDITOR_BUSY`, `STALE_WORLD` or
  layer reason and preserve durable state. Report zero creations on reconcile
  and expose matches separately. Use one uncertainty rule across first response,
  conflicting plans and replay, including `ROLLBACK_FAILED`.

| Required regression | Expected result |
| --- | --- |
| Create returns `COMPLETE` for N planned entities | Require `status=ok`, no error, N matches and no rollback. Accept exactly two cases. A newly created batch reports N creations and the full ordered names. An already matching batch reports zero creations, an empty names list and no new editor action. Reject every mixed case |
| `REJECTED + UNKNOWN_OUTCOME`, duplicate state, mismatched IDs or malformed reply after send | `UNKNOWN`, other plans blocked, same key only reconciles, exactly one create call |
| Proven `LAYER_NOT_FOUND` before the action, no effects | Explicit same-key retry may create after the layer and preflight are valid |
| Lost reply, then `NONE` and later `COMPLETE` | Remain blocked on `NONE`, confirm `APPLIED` only on a complete consistent observation |
| `APPLIED` then `NONE` | `UNDONE`, no recreation. Record observed absence without claiming how the user removed the batch |
| Partial, conflict, failed rollback, busy editor | Preserve history and existing fence. No automatic resolution on absence or failed observation |

### V02

**Keep the ledger usable during contention and recovery.** Own `ledger.py`,
`locking.py`, the claim and storage-error paths in `coordinator.py` and
`service.py`, and a local maintenance command outside MCP.

- Serialize first-open, schema checks and migrations across processes. Check
  eligibility before changing WAL mode. Bound busy waits. Sample time inside
  the binding transaction and keep the final expiry check at the send claim.
  Use an absolute monotonic deadline for repeated file-lock acquisition.
- Require an actual atomic transition from a sendable state. A no-op
  `SENDING → SENDING` cannot confer ownership. Recheck endpoint binding on
  race and reconciliation paths. Keep one lock per endpoint across all projects.
- Translate storage failures to typed results. Preserve original IDs and any
  trusted state. When the result cannot be persisted after send, report
  uncertainty even if the editor replied successfully. Never invent a safe
  retry or mask task cancellation.
- Provide local inspection by plan/key, blocking operation and event history.
  For irrecoverable uncertainty, first quiesce cooperating clients, back up
  state, rule out any queued editor action and verify the original project
  against a known restored or independently checked state. Require a reviewed
  operator decision with evidence. Under the endpoint lock, recheck binding
  and state in one transaction, permanently retire just that binding and record
  the disposition. Retain the original history. Refuse live senders, ambiguous
  legacy targets and insufficient evidence. Never clear by absence alone,
  delete the ledger, change state roots or expose a force-reset tool.

**Accept** · Race 2 and 8 processes on fresh databases, check unsupported
databases remain unchanged, and test upgrades from schemas 1 and 2. Simulate
expiry while waiting, delayed polling with a zero-wait control, crash at bind,
two-endpoint helper races, and SQLite failure before and after transmission.
After a crash between binding and the send claim, explicit same-key apply may
proceed after a fresh preflight and TTL check. After a crash with a durable
`SENDING` claim or an uncertain result, the next same-key call must only
reconcile. Concurrent retirement and send cannot revive the old plan.
A second unresolved operation must stay blocked.

### V03

**Normalize the engine's numeric representation.** Own `planner.py` and the
numeric fixtures in `test_planner.py` and `test_service_planning.py`.

- Convert measured coordinates back to finite, bounded binary32 before
  comparison. Compare each ordered X/Z echo with the actual query at that
  precision. Apply one documented normalization to Y, normals, Shape vertices
  and bounds before quantization, filtering or hashing. Avoid a broad epsilon
  that accepts a different sample.
- Isolate decimal precision, rounding and traps. For scale, intersect the
  user interval with values representable by the plan and the wire. Reject
  empty intervals before I/O. Report actual limits. Keep PCG32 draw order
  stable unless explicitly versioning a new algorithm.
- Retain attempt and rejection counters on `NO_TERRAIN_CANDIDATES`. Distinguish
  exhausted candidate budget, no terrain and excessive slope. Keep the 10,000
  attempts, 1,000 sample points and 100 placements bounded.

**Accept** · Repeat the [A04 example](AUDIT_2026-12-24.md#terrain-echo-example)
at 1 km and 10 km. Short and long representations produce the same plan.
Reject reordered echoes and echoes that differ by one binary32 step. Test equivalent heights,
precision 8 and 28 with traps, near-90° slope, narrow scales, thin strips,
concave shapes, rotation of the starting vertex and reversed winding. Freeze
golden vectors by version. Bump algorithm identity if outputs change.

### V04

**Bind the plan to one observed editor target.** Change `config.py`,
`path_types.py`, `planner.py`, `service.py`, `coordinator.py`, `bridge_models.py`
and all three staged handlers together. Bump plan schema, protocol and build
identity. Define the following contract and test each boundary.

| Boundary | Required check |
| --- | --- |
| Startup | Resolve the configured Wine path back to the canonical project and derive one preferred spelling for equivalent aliases. Enforce the bridge world length at startup. Test aliases, different roots, ambiguous components and 512/513 characters |
| Stored plan | Include the full `TargetScope.digest` in canonical identity. Verify for create and reconcile before bridge I/O. Keep absolute host paths out of public results. Never infer an old plan's project from current settings |
| Context | Require all success fields. Obtain independent evidence of the actual owning project, world and subscene in Workbench. Map observed paths through the configured prefix. Return an explicit unverified state if identity cannot be established |
| Terrain | Send expected identity and stable selection context with the points. Compare with the observed project, world, subscene, mode, active layer and Shape. Return observed identity, build, protocol and catalog hash. Discard changed or mixed responses before persistence |
| Create | Keep Python preflight. Carry the expected layer ID, name/class and canonical polygon evidence. In the handler, re-read project, world, subscene, edit/Undo status, active layer, hierarchy lock and selection immediately before `BeginEntityAction`. Compare actual geometry with the same winding and rotation rules. Preserve terrain, spacing and collision checks |
| Reconcile | Verify physical target, layer identity and stable editor view. Reject game/prefab or incomplete views before classifying absence. Changes to current selection, terrain or active layer must not prevent inspection of the original batch |

**Accept** · Two roots with the same world cannot share an applicable plan.
Changing world during sampling stores nothing. Switching layer, editing the
polygon, or opening a duplicate checkout after preflight never starts an
action. Include a positive case for the equivalent ring. A client-supplied
or echoed target cannot establish the open editor's identity. Prove the real
lookup in V08. If the build cannot distinguish copies, keep writing disabled.

### V05

**Make the five tools usable from a fresh client.** Own `server.py`,
`models.py`, `service.py`, `cli.py`, `CLIENT_CONFIG_*.md` and
[SECURITY_SAFE_MODE.md](SECURITY_SAFE_MODE.md).

- Separate reachability, running modules, script compilation, bridge
  compatibility, catalog readiness and write enablement. Show unknown values
  explicitly. Add actionable diagnostics for missing handlers, wrong world,
  no selection, unnamed/open/spline Shapes, inactive or locked target layers,
  and invalid path mappings. The server must never start the editor.
- Return a compact review summary with world, layer, Shape, requested and
  accepted count, prefabs, effective constraints, warnings, expiry, durable
  state and eligibility. Keep exact placements accessible. Repeating an
  expired, applied, unknown or undone plan must preserve its original lifetime
  and explain the next safe action. A partial fill requires review of the
  actual count. Never change the seed silently.
- Distinguish first apply from recovery in discovery text. A lost response
  needs the original plan ID and UUID directly, even with no Shape selected.
  Reflect the local additive write in plan annotations and examples. Keep a
  separate user approval for applying the exact reviewed plan.
- Align errors with the negotiated [MCP tools contract](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).
  Distinguish bad envelopes and unknown tools from known-tool validation
  errors. Name the violated scale or palette rule. Align integral JSON numbers
  with the published schema while rejecting booleans, fractions and strings.

**Accept** · Test modern discovery and legacy initialize over real STDIO,
including malformed arguments, missing compile flags, stale plans, reattachment
after a lost reply and the largest successful result. Check structured content,
error indicators, zero unexpected editor calls and clean stdout.

### V06

**Build Python and Enforce from one reviewed catalog.** Own `catalog.py`,
the generated sections of Context and Apply, a versioned resource manifest,
a deterministic build/check command, `test_catalog.py` and
`test_enforce_contract.py`. Implement the three artifacts described in the
[installation guide](BRIDGE_INSTALLATION_PLAN.md#requirements-before-live-planapply).

| Artifact | Resource policy | Allowed effect |
| --- | --- | --- |
| Read-only qualification | Empty production catalog, write switch closed | Verify the transport, decoder, editor identity and terrain |
| Planning candidate | Exact verified resources, same membership and hash in Python and Enforce, switch closed | Generate and inspect plans. Reject create before sending |
| Write candidate | Same approved membership, distinct build ID, reviewed compile-time enablement | Exercise the normal apply handler on a disposable, backed-up test target after specific approval |

Use one authoritative manifest for resource name, label, provenance and tested
Tools/addon compatibility. Verify prefab type and exact resource equality.
Keep write capability independent of catalog readiness. No client option may
open a closed build. Replace tests tied only to literal `false` with assertions
for each artifact while enforcing a closed default. A build allowed to undergo
testing still needs V10 acceptance before release.

**Accept** · Generate twice from two synthetic entries and compare bytes,
membership, version, hash and all build IDs. Fail on drift, duplicates, invalid
types, stale output or fixture leakage into production. An old bridge or a
different catalog cannot apply a new plan. Review the three source hashes and
the matching Python package for each candidate.

### V07

**Bound work on larger maps.** Own the inventory helpers in Apply, performance
fixtures, tests and CI. Collect requested name multiplicities in one editor
scan per phase. Rebuild the view after changes. Keep duplicate detection,
source identity checks, cross-subscene conflicts and rollback verification.
Profile the synchronous polygon and SQLite work under concurrent requests.
If it stalls STDIO, isolate bounded pure computation and blocking storage work
while preserving lock ownership, cancellation and send ordering.

**Accept** · Assert one inventory traversal per observation phase, including
duplicate names and cleanup. Benchmark 1, 10 and 100 placements, 1,000 points,
a dense map and the thin polygon from G04. Record timings and client
responsiveness. Qualify against the configured response timeout with margin
in V10. Never use a larger timeout or retry as the sole fix.

**Offline acceptance** · Configure the Linux matrix for each supported
Python version, lint the workflow and run the frozen checks, both MCP
lifecycles and package verification locally on Linux. Keep live checks opt-in.

**Hosted verification** · The [Linux matrix for `268a297`](https://github.com/jecacs/enfusion-mcp/actions/runs/51794765379)
passed on Python 3.11–3.14. Require a passing run for the specific release
revision before V11. This matrix uses simulated editor responses.

### D01

**Docker distribution · Planned.** A Linux map author with Docker Engine
and an MCP client should be able to build and start the server without a
host Python installation, uv, a virtual environment or a model API key.
Keep the native checkout workflow for developers. Workbench and Proton
remain on the host. Docker packaging does not enable vegetation creation.

| Step | Deliverable | Acceptance |
| --- | --- | --- |
| D01.1 | A reproducible image build using the locked project dependencies, a minimal runtime and a restricted build context | Build from a clean checkout with Docker alone. Exclude development caches, local configuration, state, project files and credentials. Verify the default catalog, bridge identity and closed write capability |
| D01.2 | A direct STDIO launch configuration for MCP clients using `docker run --rm -i` without a TTY | Demonstrate discovery, tool listing, `vegetation_catalog` and clean shutdown on stdin EOF. Keep stdout reserved for MCP. No background HTTP server or published port |
| D01.3 | Linux networking, Proton drive mapping and persistent state | Test host loopback access with a fake listener. Verify both project path spellings, a second checkout rejection, read-only project access and a private writable state directory that survives container replacement |
| D01.4 | Client examples, maintenance instructions and a Linux CI smoke test | Exercise startup, inspection, a restart and two concurrent clients on synthetic fixtures. Document backup, upgrades, ownership, failure diagnosis and how to return to the native setup |

**First implementation step** · Design the mount and identity tests against
[config.py](../src/enfusion_mcp/config.py), [path_types.py](../src/enfusion_mcp/path_types.py)
and [ledger.py](../src/enfusion_mcp/ledger.py) before writing client examples.

- Use the existing loopback-only transport. Evaluate Linux host networking
  for the host's `127.0.0.1:5775`. Document its isolation trade-off. Never
  broaden the Workbench listener or require access to the Docker socket
  inside the server container.
- Preserve the canonical project and world identity across native and
  container clients. Expose only necessary mapping evidence and project data
  as read-only. Test `dosdevices` links with C: and Z: mappings, spaces,
  Unicode, paths outside the prefix and missing targets. Do not mount the
  entire host root to satisfy a drive alias.
- Run with an appropriate non-root UID/GID. Share one persistent local
  directory for the SQLite database, sidecars and endpoint lock. Test
  concurrent startup and a lost reply across container recreation. A PID
  in one container cannot establish sender liveness in another. Prove that
  the owner and recovery checks work across PID namespaces or reject
  unsupported sharing modes explicitly. Never clear a pending operation
  on container exit or change its identity to avoid a conflict.

**Exit** · From a clean Linux host with no Python tooling, use a documented
Docker-only command to build and a client configuration to run the default
profile. Verify all five tools are discoverable, state survives restart,
and ambiguous writes cannot be repeated. Prove the tests use temporary
data and no real editor. Record limitations for V08. A prebuilt registry
image, version tags and publication require a separate release decision.

## Live acceptance for stage 1

The following steps describe future work. Each installation needs a reviewed
destination, project backup outside the addon, collision check, exact source
revision and file manifest with installed hashes. Follow the [installation
procedure](BRIDGE_INSTALLATION_PLAN.md#installation-procedure) for each build.
Use a disposable copy for testing. Start Tools manually and rerun
`ValidateScripts` with `Configuration=WORKBENCH` after each change. Record the
Tools, game, Proton, addon, Python, bridge and catalog versions with the results.
Keep paths and project-specific evidence private. Installation and read access
do not grant permission to apply a plan.

### V08

**Preliminary result · 2026-12-26** · The stock module calls worked through
STDIO. A separate read-only client confirmed that stock Tools can also
return project names, selection responses, terrain dimensions, surface
resources and a height tile without installing addon scripts.
See [observed replies and limits](NET_API_PROTOCOL.md#reading-workbench-without-the-bridge).
Keep these observations separate from the bridge acceptance criteria below.

**Qualify read-only integration before relying on any live plan.** Use the
closed artifact. Resolve actual [NET API](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/Page_NetApi.html)
behavior with a reviewed local probe using fixed calls outside the public MCP
surface. Save sanitized wire fixtures for Python regression tests.

1. Verify both module statuses, successful compilation, registration and
   decoding for all three handlers. Test the disabled apply path using a
   rejection that cannot open an action. Record success literal, byte lengths,
   UTF-8, half-close and EOF behavior. If EOF is delayed, revise framing against
   the observed protocol and test complete, truncated and trailing data.
2. Compare two addon copies sharing a world resource. Verify the owning path,
   exact world representation, root layer path/ID, missing-layer sentinel,
   hierarchy lock and subscene identity. Check game, prefab, busy and Undo modes.
3. Compare a known rectangle and concave polygon with translated, rotated and
   parented selections. Validate the [Shape point frame](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceShapeEntity.html)
   and [coordinate transform](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceIEntity.html)
   against editor coordinates. Reject unqualified variants with a reason.
4. Sample 1, 64 and 1,000 ordered points, including zero, boundaries, distant
   coordinates, slopes, holes and water. Record precision, Y, normals and
   [terrain helper](https://community.bistudio.com/wikidata/external-data/arma-reforger/ArmaReforgerScriptAPIPublic/interfaceSCR__TerrainHelper.html)
   behavior. Check missing/null values, malformed arrays and out-of-range counts.
   Establish how submerged terrain is reported before promising dry placement.

**Exit** · Clean compilation, reproducible wire fixtures, independently
verified identity and geometry, zero world edits. A failure goes back to the
owning package and a fresh closed build. Document unsupported conditions.

### V09

**Prove a usable palette and real preview.** In the qualified editor, select
a small set of trees and shrubs, verify each loads as a vegetation prefab
under its exact resource name and record its dependencies. Include at least
two distinct entries to exercise weighted choice. Generate and install the
planning candidate. Confirm Python and Enforce agree on every entry.

**Exit** · Generate 8–12 placements on `MCP_Preview`. Verify position,
height, slope, scale, spacing and containment against the editor. Repeat with
the same seed, then reverse winding. Expect the same ID, original expiry and
no world changes. Demonstrate rejection of unlisted prefabs and stale targets.
The preview remains local. A later write build requires a new plan.

### V10

**Test the actual write candidate.** Independently review the candidate and
its manifest. Install only on the approved test copy. Repeat V08 read checks
and verify the candidate's write capability without sending create.
Review a fresh plan for 8–12 objects and its UUID. Obtain approval for the exact
unexpired plan before application. Use separately approved plans for
additional mutation cases. Retain the ledger and capture before/after counts,
source and runtime transforms, editor action history and MCP responses.

| Exercise | Pass condition |
| --- | --- |
| First application | Exactly the reviewed names, prefabs, layer and transforms survive `EndEntityAction`. Check yaw wrap, zero pitch/roll, varying scale and position against the [documented tolerances](ENFORCE_BRIDGE.md#editor-source-transforms). No automatic save |
| Second client and lost reply | Original key observes the same batch, including after process restart. No second create. Other keys conflict. An unresolved send blocks unrelated plans on the endpoint |
| Stale or locked target | Change the project, world, subscene, active layer, Shape, terrain or lock after review. No inappropriate editor action begins. Busy observations leave state unchanged |
| Mid-batch failure | Exercise creation, setter and verification failures first, midway and last. Every owned source is removed on verified rollback. Check history after action end. Failed cleanup or action end stays fenced. Never delete unrelated entities |
| Undo and restoration | One Ctrl+Z removes the entire successful batch and leaves unrelated edits intact. Same-key inspection reports `UNDONE`. Test Redo and changed or partial batches without recreating them |
| Limits and persistence | Check 1 and 100 objects on representative scenes, both allowed layers and mixed prefabs. Separately test a manual save and reopen of a disposable copy with approval. Confirm resource, name, transform and reconciliation stability |

Use controlled fixtures to provoke failures. If an instrumented build is
necessary, record its separate hashes and repeat applicable acceptance on
the intended release bytes. An unexercised critical case remains open.
Stop on unexplained state. Preserve the ledger and project evidence, isolate
the copy and follow V02 before attempting another write.

### V11

**Release only the qualified artifact.** Rehearse a clean install and a
previous-version upgrade. Resolve outstanding operations with the matching
runtime before replacing it. Stop all cooperating clients, back up shared
state, verify migration on a copy, then update clients and handlers together.
Rehearse downgrade on a test copy both before and after a post-upgrade send,
including an unresolved result. Return to the previous matched runtime and
bridge only if the previous version can read the schema and all required
operation history and enforce every fence. Otherwise refuse downgrade, keep
clients stopped and recover with a compatible build. Never restore an older
ledger over a possible later send.

- [ ] Confirm the V07 hosted Linux matrix passed for the release revision.
- [ ] Run the commands below on the final revision. Verify wheel contents,
      source distribution with the three handlers and documentation, locked
      dependencies and a clean-client STDIO smoke test.
- [ ] Record tested versions, manifests, sanitized V08–V10 evidence, timings,
      known map limitations and a troubleshooting guide. Update README,
      client examples, bridge installation, protocol, state and upgrade docs.
- [ ] Obtain independent review of the final diff and evidence. Requalify
      changed artifacts. Publish only under separate release authorization.

```sh
uv sync --frozen
uv lock --check --offline
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/python -m tools.build_catalog --check
.venv/bin/pytest -q
out=$(mktemp -d)
uv build --no-build-isolation --offline --out-dir "$out"
.venv/bin/twine check "$out"/*
```

## Stage 2. Agent-assisted level design

**Start after V11.** The next release must support complete sites and follow-up
edits. Keep the five-tool profile available. Add a separately enabled design
profile using the same Python server, bridge and shared operation ledger.
The [level design specification](LEVEL_DESIGN.md) defines the agent workflow
and acceptance scenarios. The [interface proposal](DESIGN_MCP.md) maps each
capability to a package. The [architecture](ARCHITECTURE.md#proposed-level-design-architecture)
describes shared state and recovery. Use the [task register](HANDOFF.md#task-register)
to identify active work.
P2 means after the vegetation release.

| ID | Owner and deliverable | Depends on | Acceptance |
| --- | --- | --- | --- |
| M01 · Survey | Bridge and service. Bounded site queries, terrain profiles, existing footprints, nearby context, protected areas, supported operations and catalog search | V11 | Verify a rotated selection, a large partial survey and a context change between pages. Missing coverage remains visible |
| M02 · Site design | Python planner and MCP. Turn a brief into zones, access paths, placement constraints, a dimensioned top-down preview and a revision diff | M01 | Produce a reviewable site with no editor mutations or hand-entered coordinates. Reject an infeasible layout with its blocking constraint |
| M03 · Objects and houses | Catalog, planner and entity handler. Place props and buildings verified to leave terrain unchanged, using footprints, entrances and foundation rules | M02 | Complete the initial [house and yard](LEVEL_DESIGN.md#house-and-yard) placement on suitable ground. Check terrain, collisions, access, save/reopen and Undo |
| M04 · Revision and layers | Coordinator and entity handler. Track authored parts, move/rotate/scale supported selections, explicitly create or activate layers where qualified | M03 | Complete the house and yard revision without duplicating the house or touching unrelated content. Reject stale or locked changes, preserve manual edits |
| M05 · Sculpt | Terrain planner and handler. Local raise/lower, flatten, grade, smooth and feather, with cut/fill preview | M02 | Qualify base versus modified heights and prove bounded edits, readback and recovery across a tile edge |
| M06 · Paint | Surface catalog and handler. Choose a terrain material, paint a masked area or path, blend edges and preserve neighbouring surfaces | M02 | Prove actual material coverage, unchanged surroundings, capacity checks and recovery independently of height edits |
| M07 · Forest | Shape and generator handlers. Create or edit a native Forest Generator, presets, exclusions and density controls. Retain direct planting for individual trees | M02 | Move a contour and verify regeneration after reopen. Check clearings, generated counts and editor history |
| M08 · Fences | Shape and generator handlers. Create editable Wall Generator runs, corners, slopes and gate openings | M07 shared Shape support | Reverse the path, move a gate and verify joins and the opening after regeneration. No loose-prop substitution |
| M09 · Integrated sites | Agent workflow, coordinator and QA. Compose and revise a multi-step site, covering structures, props, terrain, materials and both generators | M03–M08 | Pass the [military service yard](LEVEL_DESIGN.md#military-service-yard) scenario, including interruption, restart and a later design change |
| M10 · Extensions | Specialist tools. Road splines, broader linear placement, masks, density presets and improved sampling for thin regions | M09 | Verify the G04 corridor cases, road grade, clearance and each new operation's persistence and Undo before enabling writes |

After M02, prototype sculpt, paint and native generators independently of
object placement. Keep one owner for shared schema and coordinator changes.

For M01, build on the [stock survey reads](SCENE_SURVEY.md#stock-reads).
The stock profile preserves unknown coverage even when entries are present.
The staged `scene_snapshot` reads the editor selection directly. Qualify
its selection count, camera, selected parent indices and native shape
geometry on a disposable target before using them in a site survey.
If a future survey combines both sources, require evidence that they refer
to the same selection before comparing counts. A verified count of two
with only one stock entry means partial coverage. Compare nearby tiles
with known terrain before relying on world coordinates.
Keep coverage explicit when world identity, terrain origin or freshness
cannot be established. Never infer placement eligibility from these reads.

M01 catalog queries must distinguish verified dimensions, style tags and
unknowns. M02 must deliver a scaled local preview independent of image capture.
In M09, test camera movement and viewport capture separately, compare matched
views and record any outstanding visual checks in the [trial evidence](LEVEL_DESIGN.md#evidence-for-each-trial).
M03 and M04 exclude automatic grading. Qualify those prefab effects separately
after M05. Both M07 and M08 must pass the [generator recovery test](LEVEL_DESIGN.md#generator-recovery-test).
Run each editor experiment on a disposable copy with its own reviewed scope.
The first useful design milestone is M03 on existing ground. M09 completes
the requested cross-tool workflow. A preview-only capability remains an open
delivery item. M10 can follow separately.

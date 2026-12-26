# Architecture

The default alpha implements the [five vegetation tools](../README.md#what-it-provides).
The independent [survey profile](SCENE_SURVEY.md) reuses the strict MCP
input boundary, configuration, Proton path checks and NET API client.
It never opens the ledger or calls a vegetation handler.
Production planning and creation are disabled. The
[level design architecture](#proposed-level-design-architecture) below is a
proposal for the next stage. It adds no callable tools to this build.

## Trust boundaries

The MCP client is untrusted input. MCP annotations are hints to a host, never an
authorization mechanism. Every input is validated before any network
connection. The Python server is the policy enforcement point. It connects
over loopback. Workbench controls its own [listener](../SECURITY.md#operating-boundaries).
The client ID provides no authentication.

```text
MCP host -> vegetation STDIO process -> shared SQLite ledger and endpoint lock
         |               |
         |               +-> stock module checks or vegetation bridge
         |
         +-> survey STDIO process -> stock reads or optional scene bridge
```

Both processes open one TCP connection per NET API request to the manually
started Workbench instance at `127.0.0.1:5775`. A single `terrain_tile` call
uses two connections to check the grid and then read the requested tile.

## Components

- `config`: fail-closed environment parsing and safe-profile validation.
- `path_types`: nominal host, Wine, engine, and resource types plus real
  `dosdevices` mapping and project containment.
- `net_api`: byte-exact request/response framing and phase-aware timeouts.
- `catalog`: an exact prefab allowlist with a canonical content hash.
- `planner`: pure PCG32-based deterministic geometry and canonical plan hash.
- `ledger` stores immutable plans, operation history and reviewed retirements.
- `maintenance` inspects the existing ledger outside MCP and records
  reviewed retirement decisions under the endpoint lock.
- `offload` keeps bounded CPU and storage work off the event loop. The
  awaiting caller retains its endpoint lock until a worker finishes even
  when the caller receives cancellation.
- `locking`: in-process async lock plus crash-released `fcntl.flock`.
- `service` assembles context, samples terrain and stores plans.
- `coordinator` validates stored plans, claims sends and reconciles outcomes.
- `server`: exactly five safe-profile MCP tools and structured results.
- `bridge/`: staged Enforce handlers. These are never auto-installed.
- `survey`, `stock_selection` and `stock_terrain` implement fixed stock reads
  for the active Workbench session. The replies lack verified world identity.
- `scene` and `survey_bridge/` implement the opt-in scene snapshot contract.
  The handler is a separate, unqualified Enforce candidate. Its native
  geometry stays outside the vegetation planner.

## Mutation state machine

```text
PLANNED -> SENDING -> APPLIED -> UNDONE
              |          ^
              +-> UNKNOWN +-- reconcile observes a complete matching batch
              |      +-> PARTIAL / ENTITY_CONFLICT
              +-> PRE_SEND_FAILED (unsent or rejected before editor changes)
              +-> ROLLBACK_VERIFIED / ROLLBACK_FAILED
```

After request transmission begins, a mutation transport failure becomes
`UNKNOWN_OUTCOME`. The same idempotency key may reconcile but may not resubmit
the create batch. An unresolved operation blocks new create requests for every
plan on the same Workbench endpoint, including after process restart. Absence
during reconciliation leaves an unknown operation UNKNOWN; only absence after
confirmed application can establish UNDONE. Entity names are a deterministic
function of plan hash and placement
index, which gives reconciliation a stable observation target.

Only a recognized pre-action rejection with zero reported effects can
return a sent request to `PRE_SEND_FAILED`. Inconsistent state, code,
mode, identity or counts make the creation result uncertain. Reconciliation
reports observed matches separately from the creation count.

The durable send claim rechecks plan expiry and the endpoint's unresolved
operations in one SQLite transaction. Diagnostic messages are bounded before
storage; oversized error text cannot prevent a critical state transition.

The service checks the configured project scope at construction. Plan
schema 2 includes the complete target digest and the observed world file.
Both create and reconciliation validate the binding before bridge I/O.
The lock remains endpoint-wide so cooperating hosts using the same state
directory still serialize writes when their project settings differ.
Ledger schema 3 can retire an irrecoverable binding after [operator
review](MAINTENANCE.md). The original state and event history survive.

## Protocol compatibility

The official `mcp` Python SDK is pinned. The [STDIO tests](../tests/test_stdio_blackbox.py)
cover discovery on 2026-07-28 and the legacy 2025-11-25 initialize flow.
Model choice and provider credentials stay in the client.

## Proposed level design architecture

Keep the agent in the MCP client. The agent turns “a small farm facing the
road” into design decisions. Python checks whether the chosen buildings fit,
calculates the work and records the reviewed result. Enforce observes and
changes the open editor through narrowly defined operations. The same
contract should work from Codex, Claude or a local agent with MCP support.

```text
Map author  ── brief, boundaries, feedback ──► Agent in MCP client
    ▲                                                │
    │ plan, observed result and remaining issues     │ STDIO
    │                                                ▼
    └────────────────────────────────────── Python MCP server
                                             ├─ survey and asset catalog
                                             ├─ spatial checks and layout
                                             ├─ preview and revision diff
                                             └─ execution and verification
                                                 │             │
                                      loopback NET API     SQLite + flock
                                                 ▼
                                         Enforce handlers
                                    ┌────────────┼─────────────┐
                               terrain        entities     Shapes and
                            height + paint    and layers   generators
                                    └────────────┼─────────────┘
                                                 ▼
                                        Workbench World Editor
```

These are responsibilities inside the existing server and bridge. Add code
as each [roadmap package](DEV_PLAN.md#stage-2-agent-assisted-level-design)
needs it. Keep the vegetation profile available with its original tool names.
Use one shared endpoint lock and operation history across profiles. An
unresolved terrain edit must also stop a vegetation or object write.

### What survives a conversation

| Reference | What it identifies | When it changes |
| --- | --- | --- |
| `site_id` | The area being designed in one verified project, world and subscene | A different target requires a different site |
| `survey_id` | A bounded observation including geometry, surrounding context, coverage gaps and resource versions | Refresh after relevant edits, incomplete observations or a context switch |
| `part_id` | A logical member such as the second hangar, linked to verified editor sources | Preserve across movement. Record replacement explicitly. Never infer ownership from a name alone |
| `revision_id` | The design intent, authored parts, dependencies, constraints and parent revision | A changed design creates a new revision |
| `plan_id` | An immutable, time-limited set of exact edits derived from a revision and survey | Recompute and review when inputs or required effects change. Re-reading an identical plan cannot extend its lifetime |
| `idempotency_key` | One execution of the reviewed plan, with durable evidence per step | Keep the same key across disconnects, client changes and inspection |

Store enough information locally to reconstruct a revision and check its
parts against the editor after a restart. Workbench remains authoritative
for what currently exists. A conversation transcript or an old screenshot
cannot establish that a previous change is still present.

### Execution and revision rules

1. **Observe and draft.** Read bounded site data and catalog entries.
   Record the assumptions, units, coordinate frame and confidence of each
   measurement. The draft identifies affected areas and dependencies.
   Render it locally before changing the editor.
2. **Freeze the reviewed work.** Resolve approved assets and exact operations.
   Include indirect effects such as a brush's falloff and a generator's
   possible spread. Define acceptable measured results and failure conditions.
   Record the unmodified surroundings needed for comparison.
3. **Execute one dependent step at a time.** Under the endpoint lock,
   verify target identity, expiry and expected state before each new write.
   Persist the send claim before crossing NET API. After the editor action,
   record observed effects before advancing. Check the next step against the
   original survey plus verified changes already made by this execution.
4. **Stop when the evidence changes.** If the new grade no longer fits the
   approved foundation, preserve the completed work and propose a revised
   layout. Do not silently substitute a building or change its placement.
   Expiry prevents another write but must still allow inspection.
5. **Recover by observation.** Keep the one-to-one binding between plan and
   key. Under the endpoint lock, the coordinator can record verified results
   during operation inspection without changing the map. Any unresolved
   effect still blocks writes in both profiles. Show completed, uncertain
   and untouched parts separately. Only an explicit eligible same-key apply
   can continue provably unsent steps. Document actual Undo boundaries.
6. **Revise by comparing three states.** Compare the last verified site,
   current editor state and proposed design. Retain unrelated manual edits.
   Surface conflicts on changed parts. Recompute only dependent work and
   show a fresh diff before applying it.

See the [proposed MCP interface](DESIGN_MCP.md) for the client boundary and
[editor acceptance scenarios](LEVEL_DESIGN.md#acceptance-scenarios) for
the evidence required before calling a site complete.

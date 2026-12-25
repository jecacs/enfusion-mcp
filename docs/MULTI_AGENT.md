# Multiple MCP hosts and processes

Codex, Claude, an IDE, and a local/self-hosted orchestration process will usually
launch independent STDIO server processes. There is no shared Python heap, and
client/model/session names are not security identities.

## Coordination invariant

Every cooperating process must use the same canonical absolute
`ENFUSION_STATE_DIR` on a local Linux filesystem. Client configs also have to
name the same Workbench host/port, canonical project root, world, bridge
protocol/build, and catalog. The complete trusted scope is checked for exact
service/config agreement, while the actual file-lock namespace is deliberately
coarser: every configuration aimed at the same Workbench endpoint
`host:port` shares one lock. Thus conflicting project/world metadata cannot
split two cooperating writers that still reach the same Workbench process. The
client never supplies either scope.

If clients use different state directories, they are different coordination
domains. The server cannot manufacture a cross-process guarantee across them.
NFS and other remote filesystems are unsupported for SQLite + `flock`.

V1 treats the parent of the explicitly configured `ENFUSION_STATE_DIR` as an
operator-trusted storage root. Ledger checks then protect the state leaf against
symlink/type/ownership/mode escapes; they do not independently decide which
global directory the operator may authorize. Shipped client examples use the
server checkout's `.state` directory as a placeholder. Choose a local path
outside the addon and Proton prefix, and configure every cooperating client
with that same canonical path.

## Layers of coordination

1. An in-process async read/write lock coordinates coroutines.
2. A Workbench-endpoint-scoped Linux `fcntl.flock` coordinates processes and is
   released by the kernel on process death.
3. SQLite transactions and unique constraints bind one immutable plan to at
   most one operation/idempotency key and preserve state across restarts.

Planning holds a shared lock across context → one terrain batch → persistence.
Apply and reconcile hold the exclusive target lock. Multiple plans can coexist;
their context/sample/persist sequences exclude cooperating apply requests.
Standalone status/context reads do not acquire this lock and may observe an
intermediate editor state. They never mutate the world.

The async lock wait limit covers both the in-process queue and `flock`
acquisition. It does not limit the duration of work after acquisition.

The lock file is stable and must not be unlinked/recreated while processes are
running because `flock` attaches to an inode.

## Durable operation semantics

**If a reply is missing or contradictory, keep the original plan ID and
UUID.** The current five tools have no dedicated inspection call.
`vegetation_apply` with that key can still send a create for an unsent
`PLANNED` binding or `PRE_SEND_FAILED`. If a reconciliation-only state
cannot be independently confirmed in the original ledger, stop and preserve
the evidence for operator review. Do not try another key or plan. The
[proposed design inspection tool](DESIGN_MCP.md#proposed-tools) is future work.

The map-independent revision changes package, executable, handler, and protocol
identities. Resolve outstanding operations with the matching previous
runtime/bridge before upgrading, then stop all cooperating clients and back up
their shared state. Update every client and installed handler together. Old
plans keep their original identity and are not interchangeable with new plans;
deleting state or choosing a fresh directory cannot resolve an old outcome.
See [ENFORCE_BRIDGE.md](ENFORCE_BRIDGE.md#upgrading-an-existing-installation).

When upgrading from schema 1 or 2, first stop **all old Python MCP processes** and
back up the shared state directory while no process holds it open. Restart every
client with this same code revision. The new process migrates the database
transactionally; already-running old code cannot enforce the new endpoint
guard. Do not mix old and new server revisions against the same ledger.

Before the first mutation attempt, the operation is transactionally moved to
`SENDING` with process ownership metadata. A dead owner's `SENDING` state
is recovered as `UNKNOWN`. A missing client reply cannot establish that the
sender has exited.

`PRE_SEND_FAILED` covers both a proven unsent transport failure and an
allowlisted handler rejection with zero effects. Their event details differ.
An explicit same-key call can send create again after preflight. A
contradictory rejection now leaves the operation unresolved. Inspect older
records with the matching runtime before upgrading.

The send claim checks TTL again atomically, including retries after a proven
pre-send failure. Expiry during an awaited context preflight prevents sending.

When the operation is durably `UNKNOWN`, a same-key call can only reconcile.
A second create request is forbidden. A different key conflicts with the
existing binding.
Full matching entities may confirm `APPLIED`; partial or changed entities become
`PARTIAL`/`ENTITY_CONFLICT`; absence after a previously confirmed application
becomes `UNDONE`, never silent reapplication.

Kernel lock release after a timeout or crash does not prove that Workbench has
finished the request. Durable endpoint binding therefore blocks **all new
create requests**, including different plan IDs, while that endpoint has an
unresolved operation. SQLite schema migration preserves older records; legacy
unresolved records with no endpoint binding conservatively block every target
until their history can be reconciled. Do not delete the ledger or switch state
directories to bypass a block.

Observing no entities after `UNKNOWN` leaves the endpoint blocked. For
local inspection and reviewed retirement, use the separate
[maintenance procedure](MAINTENANCE.md). Schema 3 preserves the original
history and records the disposition of a retired binding separately.
Retirement releases only that binding's block and permanently forbids reusing
it. Absence alone never proves that retirement is safe.

Unresolved here includes `SENDING`, `UNKNOWN`, `PARTIAL`, `ROLLBACK_FAILED`,
and `ENTITY_CONFLICT`. Absence alone does not turn a partial/failed rollback
into a verified rollback. Reconciliation also refuses to classify a batch
while the editor is doing an edit action or restoring Undo/Redo.

Apply error outputs retain the requested plan/operation IDs. For that exact
binding, `state` reflects the ledger. For a new conflicting invocation,
`state=PRE_SEND_FAILED` describes that invocation only; `error.details` names
the existing blocking plan/operation/state, and `unknown_outcome` preserves its
uncertainty. `details.state_subject` makes this distinction explicit.

## Residual concurrency

Manual Workbench edits and direct NET API callers do not take these locks.
Python checks the selected Shape and active layer in a request preceding
create. The v2 handler checks the actual world file, subscene, target layer
and stable editor view. It verifies the active layer and the selected Shape
again just before starting the action. Its behavior during real editor
events and Undo still requires [live qualification](DEV_PLAN.md#v08).

# Design decisions and evidence limits

This historical record covers the design decisions made during the initial
Checkpoints A–C. It distinguishes source and simulated evidence from properties
that require live Workbench validation. See the [project history](README.md#project-history)
for later revisions and the [safe mode contract](SECURITY_SAFE_MODE.md) for
current behavior.

## Accepted strengths

- Explicit permission gates for bridge installation, live reads, and mutation.
- A narrow STDIO-only Python server with no model/provider dependency.
- Plan before apply; stored immutable transforms; exact allowlists; no arbitrary
  file, script, endpoint, shell, save, launch, delete, or layer-create tool.
- Durable SQLite operation identity plus process-local and Linux interprocess
  locking for cooperating STDIO processes.
- No automatic mutation retry after transmission begins; unknown outcomes are
  reconciled only.
- Byte-exact, bounded framing; nominal path types; real dosdevices mappings;
  deterministic PRNG/planner; canonical plan hashes.
- MCP annotations are client hints and never a security boundary.
- Python/fake/static tests do not claim live Enforce compatibility.

## Clarifications adopted

1. **MCP lifecycle.** MCP 2026-07-28 uses `server/discover`. Legacy clients use
   `initialize`. The Checkpoint B tests covered both with official SDK 2.1.1.
2. **Plan annotation.** The checkpoint used `readOnlyHint=true` to describe
   read-only access to the Workbench world. Planning can insert an immutable
   record in SQLite. The current tool advertises `readOnlyHint=false` to
   account for that local write. See the [current annotations](SECURITY_SAFE_MODE.md#what-annotations-do-and-do-not-mean).
3. **Expiry.** A deterministic plan has immutable creation/expiry metadata.
   Repeating identical input never renews an expired/applied/unknown/undone
   plan. A new workflow must change a hashed input such as seed.
4. **Ledger boundary.** Enforce cannot read the Linux SQLite ledger. Python
   proves plan/key/state binding; the handler independently proves physical
   safety constraints and observable entity reconciliation. The server does not
   claim to defend Workbench against another same-user process calling NET API
   directly.
5. **Project identity.** Resource path and GUID cannot cryptographically prove
   which duplicate host checkout Workbench loaded. Bridge protocol/build and
   catalog hashes strengthen evidence, but host identity remains a live residual
   risk.
6. **Shape geometry.** V1 accepts only polygon-compatible closed shapes whose
   returned points form straight segments. Spline-like shapes are rejected
   unless a future version defines deterministic tessellation.
7. **Numbers.** "Exact" means the handler-observed finite engine values after
   one documented fixed-point quantization. Geometry and hashing use that
   representation; strict JSON rejects NaN/Infinity and normalizes negative
   zero.
8. **Terrain normal.** The bridge contract carries all three normal components,
   not only `normalY`, so Python can validate/normalize it before calculating
   `degrees(atan2(hypot(normal_x, normal_z), normal_y))`.
9. **Unknown outcomes.** Any timeout, socket failure, malformed frame/UTF-8/JSON,
   or invalid response after the first mutation byte may have been sent is
   `UNKNOWN_OUTCOME`, unless a trusted handler result explicitly proves that no
   mutation started or rollback completed.
10. **Locks.** Multi-process safety is conditional on all cooperating processes
    using the same canonical absolute local `ENFUSION_STATE_DIR`. Planning holds
    a shared lock across context/sample/persist; apply/reconcile holds an
    exclusive lock. The file-lock namespace is Workbench-endpoint-wide, even
    when two misconfigured processes disagree on project/world metadata. NFS
    and other remote filesystems are unsupported.
11. **Layer paths.** V1 accepts exactly the two root-level paths
    `MCP_Preview`/`MCP_Vegetation`; live validation must establish Workbench's
    sentinel/round-trip behaviour and hierarchy lock check.
12. **Protocol success literal.** `Ok` is an upstream compatibility assumption
    until a permitted live capture confirms it. Golden tests use literal bytes
    and state their provenance.
13. **Catalog/live-sequence dependency.** The checkpoint staged a read-capable,
    create-disabled bridge with an empty production catalog, so live planning
    was unavailable. The [current qualification sequence](BRIDGE_INSTALLATION_PLAN.md#requirements-before-live-planapply)
    retains that closed default and separates read-only validation, verified
    resource planning, and controlled write testing into distinct builds.

## Claims deliberately deferred

Static staged handler review cannot prove Enforce compilation, actual prefab
loading/resource-name representation, transform round-tripping, rollback
history semantics, or that a batch is removed by exactly one Ctrl+Z. Checkpoint C
kept the create path independently hard-disabled. The current staged v2
read-only build retains that gate. Live validation still requires approval.

The initial checkpoints did not inspect an active addon, so their reports do
not establish destination identity or the absence of file collisions. Actual
installation must verify those properties for the chosen addon.

Review the exact source files, hashes, and destination before installing a
bridge revision. A changed revision requires a new installation decision.
Enabling create does not authorize application: review and explicitly approve
the exact new plan before mutation. No project-specific confirmation phrase is
required. See [BRIDGE_INSTALLATION_PLAN.md](BRIDGE_INSTALLATION_PLAN.md).

## Evidence labels

- `STATIC_VERIFIED`: source/API/contract inspection.
- `PYTHON_SIMULATED`: unit, subprocess, fake TCP, or fault-injection evidence.
- `ENFORCE_COMPILED`: permitted live `ValidateScripts` passed.
- `LIVE_READ_VERIFIED`: permitted live context/terrain evidence.
- `LIVE_MUTATION_VERIFIED`: permitted create/reconcile/Undo smoke evidence.
- `UNVERIFIED_LIVE`: requires a later permission gate.

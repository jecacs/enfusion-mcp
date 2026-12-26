# Safe mode security contract

The server supports only `ENFUSION_SAFE_MODE=1`. Any missing, unknown, contradictory,
or unsafe configuration prevents the STDIO server from starting.

## Server guarantees

- Workbench target is literal `127.0.0.1:5775`.
- Platform and Tools app ID are exactly `native-linux-proton` and `1874910`.
- `ENFUSION_ALLOWED_WORLD` is required and selects one exact world resource.
  There is no default map or wildcard: live context and plan identity must
  match the configured value, and the bridge checks the requested world against
  the currently open Workbench world before reconciliation or mutation.
- The configured engine path must resolve through real Proton `dosdevices`
  mappings to the configured project root. Equivalent drive aliases normalize
  to the longest matching mapped root, with drive letter as the tie-breaker.
- Shared state uses one required canonical absolute local directory outside the
  project and Proton prefix.
- The server never starts Steam/Proton/Workbench, creates a proxy/listener,
  installs/uninstalls handlers, executes a shell/script, saves a world, creates
  a layer, writes project files, or proxies arbitrary endpoints.
- The default profile registers exactly five vegetation tools. The separate
  [survey profile](SCENE_SURVEY.md) registers five read-only tools.
  An explicit `--bridge` adds only `scene_snapshot` to that profile.
  Stock observations can describe a different open world. The server
  reports `project_verified=false` and never uses them to authorize writes.
- Every tool input is validated before any NET API connection.
- Placement prefabs come only from an exact server-owned allowlist.
- Apply loads immutable transforms from SQLite rather than accepting them from
  a client.
- Mutations are serialized across cooperating processes and never
  automatically retried after transmission starts.
- An unresolved operation blocks new create requests for every plan aimed at
  the same Workbench endpoint, not just attempts to reuse one plan ID.
- Failed mutation responses preserve typed uncertainty even if their
  diagnostics are oversized; unrelated pre-send failures do not erase a
  previously stored operation state.
- An unresolved post-send operation requires the same plan ID and UUID for
  direct reconciliation. Use local maintenance inspection if the MCP reply
  is missing and send state is unclear. `PRE_SEND_FAILED` can represent a
  proven unsent request or a proven effect-free bridge rejection. An eligible
  `PLANNED` or `PRE_SEND_FAILED` plan can send a create on a same-key retry.
- MCP wire output uses stdout exclusively; diagnostics use stderr.

The current production vegetation catalog is intentionally empty because no
real vegetation resource can be proven from the permitted read-only reference.
This makes plan/apply fail closed rather than turning fixture strings into a
production allowlist.

## What annotations do and do not mean

MCP annotations help compatible clients choose approval UX. They do not grant
or enforce authority. The server validates the same policy even if a client
ignores, removes, or misinterprets annotations.

`vegetation_plan` has `readOnlyHint=false` and `destructiveHint=false` because
it can add an immutable plan record to the local SQLite ledger. Its Workbench
access is read-only. Repeated calls can add different plans if the observed
context changes.

`vegetation_apply` is additive, not a deletion tool, so it has
`destructiveHint=false`; it still mutates unsaved editor state and creates an
Undo history point. It remains `idempotentHint=false` until live lost-response,
reconcile, partial, conflict, and Ctrl+Z behaviour is proven end to end.

## Client-side approval

Clients should ask for approval of the exact reviewed plan before the first
`vegetation_apply` and use their local policies for the three read-only tools
and additive plan storage. See the [first apply and recovery workflow](CLIENT_CONFIG_GENERIC.md#first-apply-and-recovery).

## Out of scope

The server does not protect Workbench from another same-user process that calls
NET API directly, from manual user edits, from an owner modifying SQLite/source,
or from other pre-existing handlers. NET API client ID is not a credential.

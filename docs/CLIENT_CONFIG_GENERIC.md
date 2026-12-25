# Generic STDIO client configuration

An MCP host should launch the audited local executable directly. It must not
resolve an npm/PyPI package, use a shell command string, or start Workbench.

Replace every `/path/to/...` value and `C:\path\to\addon` with your actual
deployment paths. The host and engine addon paths must resolve to the same
directory through the configured Proton prefix. `$myaddon:world.ent` is an
example: set the required `ENFUSION_ALLOWED_WORLD` to your world's exact resource
name. Server startup validates these paths; complete the
[bridge setup](BRIDGE_INSTALLATION_PLAN.md) before using Workbench tools.

Many hosts accept the following standard-shaped JSON (consult the host's own
schema for its outer key):

```json
{
  "mcpServers": {
    "enfusion-mcp": {
      "command": "/path/to/enfusion-mcp/.venv/bin/enfusion-mcp",
      "args": [],
      "env": {
        "ENFUSION_PLATFORM_MODE": "native-linux-proton",
        "ENFUSION_STEAM_TOOLS_APP_ID": "1874910",
        "ENFUSION_PROTON_PREFIX": "/path/to/proton-prefix",
        "ENFUSION_WORKBENCH_HOST": "127.0.0.1",
        "ENFUSION_WORKBENCH_PORT": "5775",
        "ENFUSION_PROJECT_HOST_PATH": "/path/to/addon",
        "ENFUSION_PROJECT_ENGINE_PATH": "C:\\path\\to\\addon",
        "ENFUSION_ALLOWED_WORLD": "$myaddon:world.ent",
        "ENFUSION_SAFE_MODE": "1",
        "ENFUSION_STATE_DIR": "/path/to/enfusion-mcp/.state"
      }
    }
  }
}
```

Every independent process must use the exact same absolute state path to share
operation identity and the mutation lock. The state directory may initially be
absent; the server creates it with private permissions. Its parent must exist.
Keep it outside the addon directory and Proton prefix. The `.state` path below
the server checkout is suitable when that checkout is separate from both.

Apply the local read policy to `workbench_status`, `world_context`, and
`vegetation_catalog`. Configure `vegetation_plan` as an additive write to the
local ledger and prompt explicitly for `vegetation_apply`. The server enforces
validation, ledger, and locking independently of the client's approval policy.

## First apply and recovery

1. Call `vegetation_plan` and review the exact stored placements and actual
   accepted count, including any partial fill. Planning reads Workbench and
   adds an immutable plan to the shared ledger.
2. Obtain user approval for that exact plan. Call `vegetation_apply` with its
   `plan_id` and a new UUID `idempotency_key`. Keep both values. Apply can edit
   the unsaved world as one Undo batch. The user saves the world manually.
3. If a durable operation has an unresolved post-send outcome, call
   `vegetation_apply` directly with the original plan ID and key to reconcile.
   The original Shape can be deselected. Skip planning and generating a new
   key during recovery.

If the MCP reply is missing and it is unclear whether a send occurred, use
[local maintenance inspection](MAINTENANCE.md#inspect-an-operation) with both
original identifiers before retrying. Read `error` alongside the durable state
when a reply is available. `PRE_SEND_FAILED` can represent a proven unsent
request or a proven effect-free bridge rejection. After resolving the reported
cause, an explicit same-key call on an eligible `PLANNED` or `PRE_SEND_FAILED`
plan can send a create.

A malformed tool request or unknown tool name returns a JSON-RPC error. A
known tool's invalid arguments return a tool result with `isError=true` and
diagnostic text. See the [MCP tools contract](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#error-handling).

If exporting the world resource in a shell for diagnostics, quote the dollar
sign, for example:

```console
export ENFUSION_ALLOWED_WORLD='$myaddon:world.ent'
```

The server itself never reads `.env`; configuration must be passed explicitly
by the host.

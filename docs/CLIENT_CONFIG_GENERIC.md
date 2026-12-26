# Generic STDIO client configuration

Configure your MCP host to launch the installed `enfusion-mcp` executable
directly as a local STDIO process. Pass the executable, arguments and
environment as separate values. The local catalog check works with Workbench
closed. For editor integration the server uses the NET API at `127.0.0.1:5775`.

Replace the example paths and `$myaddon:world.ent` with your installation paths
and the exact world resource name. The host and engine addon paths must point
to the same directory through the configured Proton prefix. The example uses
`C:` mapped to the prefix's `drive_c` directory. Pass all ten `ENFUSION_*`
values in the process environment. The server does not read `.env` files.
See [Linux and Proton path mapping](LINUX_PROTON.md#configure-the-prefix-and-addon).
For the separate read-only survey, keep the same environment and use the
[survey command and arguments](SCENE_SURVEY.md#connect-a-client) instead.
The rest of this page describes the default vegetation profile.

Use the process settings below with your client's configuration format.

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
        "ENFUSION_PROJECT_HOST_PATH": "/path/to/proton-prefix/drive_c/path/to/addon",
        "ENFUSION_PROJECT_ENGINE_PATH": "C:\\path\\to\\addon",
        "ENFUSION_ALLOWED_WORLD": "$myaddon:world.ent",
        "ENFUSION_SAFE_MODE": "1",
        "ENFUSION_STATE_DIR": "/path/to/enfusion-mcp/.state"
      }
    }
  }
}
```

Use the same canonical, absolute `ENFUSION_STATE_DIR` on a local Linux
filesystem for every process that connects to this Workbench endpoint, even
when they target different worlds. Keep it outside the addon and Proton
prefix. Its parent directory must exist. The server creates a missing state
directory with private permissions (`0700`). See [shared state](MULTI_AGENT.md#coordination-invariant).

## Check the connection

1. Call `vegetation_catalog` with `{}` to check the connection to the server.
   The default catalog has no entries. Both `production_ready` and
   `create_enabled` are false.
2. To evaluate the editor integration, follow the
   [bridge installation guide](BRIDGE_INSTALLATION_PLAN.md) on a disposable
   addon and start Workbench manually through Steam and Proton.
3. Call `workbench_status` to check reachability and read the module running
   and script compilation flags. An `ok` result means the probes succeeded.
   A `null` flag means Workbench did not report that value.
4. Call `world_context` to check `bridge_compatible` and `project_verified`
   for the open world. Check `plan_blocker` even when context is available.
   See the [requirements for live planning and apply](BRIDGE_INSTALLATION_PLAN.md#requirements-before-live-planapply).

Treat `workbench_status`, `world_context` and `vegetation_catalog` as read-only
tools in the client. Treat `vegetation_plan` as a write to the local ledger and
require user approval for `vegetation_apply`. The server enforces its own
validation and shared-state checks.

## First apply and recovery

1. On a validated build with the required catalog, call `vegetation_plan`
   and review the exact placements and accepted count, including any partial
   fill. Check the stored plan's expiry, `review.eligibility_code` and
   `review.next_action`. Planning reads Workbench and records an immutable
   plan in the shared ledger.
2. For an eligible first apply, obtain approval for that exact plan and call
   `vegetation_apply` with its `plan_id` and a new UUID `idempotency_key`. Keep
   both values. Inspect the result in Workbench and save manually if desired.
   The editor batch is designed for one Undo, which still needs live validation.

For a confirmed unresolved post-send outcome, call `vegetation_apply` with
the original plan ID and key to reconcile. The original Shape can be deselected.
Keep the original ledger and use the matching server and bridge builds.

If the reply is missing or contradictory, inspect the original binding with
both identifiers before retrying. Read `error` alongside any returned state.
`PRE_SEND_FAILED` can represent a proven unsent request or a proven effect-free
bridge rejection. After resolving the reported cause, a same-key call on an
eligible `PLANNED` or `PRE_SEND_FAILED` plan can send a create. If the original
ledger cannot confirm that a retry will only reconcile, stop and preserve the
evidence. Keep the original plan and key for recovery. See
[ledger inspection](MAINTENANCE.md#inspect-an-operation) and
[durable operation semantics](MULTI_AGENT.md#durable-operation-semantics).

A malformed tool request or unknown tool name returns a JSON-RPC error. A
known tool's invalid arguments return a tool result with `isError=true` and
diagnostic text. See the [MCP tools contract](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#error-handling).

Use single quotes to preserve the dollar sign if you export the world resource
in a shell for diagnostics.

```console
export ENFUSION_ALLOWED_WORLD='$myaddon:world.ent'
```

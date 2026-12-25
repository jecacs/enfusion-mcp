# Local and self-hosted MCP client configuration

Use an MCP client with STDIO support to launch the server on the Linux machine
running Workbench through Proton. The MCP host can use any model. The server
requires no model credentials.

Use the absolute path to the executable installed in your checkout. Replace
the example paths and `$myaddon:world.ent` with your own paths and exact world
resource name. The host and engine addon paths must resolve to the same
directory. See [Linux and Proton path mapping](LINUX_PROTON.md#configure-the-prefix-and-addon).

```json
{
  "name": "enfusion-mcp",
  "transport": "stdio",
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
  },
  "approval": {
    "vegetation_plan": "prompt",
    "vegetation_apply": "prompt"
  }
}
```

Adapt `name`, `transport` and `approval` to your client's configuration
format. Pass `command`, `args` and `env` directly to the process launcher.
Keep the original plan ID and UUID available after the client disconnects.

Every client that connects to the same Workbench endpoint must use the same
canonical state directory. Use matching project, world, catalog and bridge
configuration when clients work on the same operation. See
[shared state](MULTI_AGENT.md#coordination-invariant).

Follow the [connection checks](CLIENT_CONFIG_GENERIC.md#check-the-connection)
and [first apply and recovery workflow](CLIENT_CONFIG_GENERIC.md#first-apply-and-recovery).

# Codex STDIO client configuration

Add the server to `~/.codex/config.toml` or the project's `.codex/config.toml`
for local execution. Keep machine-specific paths in your user configuration
or an untracked project configuration. See the
[Codex MCP setup guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli#connect-codex-to-an-mcp-server)
and [configuration reference](https://learn.chatgpt.com/docs/config-file/config-reference).

Use the absolute path to the executable installed in your checkout. Replace
the example paths and `$myaddon:world.ent` with your own paths and exact world
resource name. The host and engine addon paths must resolve to the same
directory. See [Linux and Proton path mapping](LINUX_PROTON.md#configure-the-prefix-and-addon).

```toml
[mcp_servers.enfusion_mcp]
command = "/path/to/enfusion-mcp/.venv/bin/enfusion-mcp"
args = []
cwd = "/path/to/enfusion-mcp"
enabled = true
enabled_tools = [
  "workbench_status",
  "world_context",
  "vegetation_catalog",
  "vegetation_plan",
  "vegetation_apply",
]
default_tools_approval_mode = "writes"

[mcp_servers.enfusion_mcp.tools.vegetation_apply]
approval_mode = "prompt"

[mcp_servers.enfusion_mcp.env]
ENFUSION_PLATFORM_MODE = "native-linux-proton"
ENFUSION_STEAM_TOOLS_APP_ID = "1874910"
ENFUSION_PROTON_PREFIX = "/path/to/proton-prefix"
ENFUSION_WORKBENCH_HOST = "127.0.0.1"
ENFUSION_WORKBENCH_PORT = "5775"
ENFUSION_PROJECT_HOST_PATH = "/path/to/proton-prefix/drive_c/path/to/addon"
ENFUSION_PROJECT_ENGINE_PATH = 'C:\path\to\addon'
ENFUSION_ALLOWED_WORLD = '$myaddon:world.ent'
ENFUSION_SAFE_MODE = "1"
ENFUSION_STATE_DIR = "/path/to/enfusion-mcp/.state"
```

`default_tools_approval_mode = "writes"` uses MCP tool annotations to prompt
for writes, including `vegetation_plan`, which records a plan in the local
ledger. The per-tool rule explicitly prompts for `vegetation_apply`. Approve
only the exact plan you reviewed. The `enabled_tools` list controls the tools
Codex exposes. Creation remains disabled in the checked-in build.

Open `/mcp` in Codex to check that `enfusion_mcp` is listed. Follow the
[connection checks](CLIENT_CONFIG_GENERIC.md#check-the-connection)
and [first apply and recovery workflow](CLIENT_CONFIG_GENERIC.md#first-apply-and-recovery).

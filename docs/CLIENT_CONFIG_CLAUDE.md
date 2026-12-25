# Claude Code STDIO client configuration

Add the server to `.mcp.json` at your Claude Code project's root. Review and
approve the server when prompted in interactive Claude Code. Keep
machine-specific paths out of version control. If the project shares its
`.mcp.json` in version control, register your entry with local scope via
`claude mcp add-json --scope local` using the inner server object. See
[Claude Code MCP setup](https://code.claude.com/docs/en/mcp#project-scope).

Use the absolute path to the executable installed in your checkout. Replace
the example paths and `$myaddon:world.ent` with your own paths and exact world
resource name. The host and engine addon paths must resolve to the same
directory. See [Linux and Proton path mapping](LINUX_PROTON.md#configure-the-prefix-and-addon).

```json
{
  "mcpServers": {
    "enfusion-mcp": {
      "type": "stdio",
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

Use interactive permissions. Merge the `ask` entries below into
`.claude/settings.local.json` so the client prompts for both plan storage and
apply. Approve apply only for the exact plan you reviewed. See
[Claude Code permissions](https://code.claude.com/docs/en/permissions#mcp).

```json
{
  "permissions": {
    "ask": [
      "mcp__enfusion-mcp__vegetation_plan",
      "mcp__enfusion-mcp__vegetation_apply"
    ]
  }
}
```

Open `/mcp` in Claude Code to check that `enfusion-mcp` is connected. Follow the
[connection checks](CLIENT_CONFIG_GENERIC.md#check-the-connection)
and [first apply and recovery workflow](CLIENT_CONFIG_GENERIC.md#first-apply-and-recovery).

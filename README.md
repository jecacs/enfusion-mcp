# Enfusion MCP

[![CI](https://github.com/jecacs/enfusion-mcp/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/jecacs/enfusion-mcp/actions/workflows/ci.yml)
[![Security](https://github.com/jecacs/enfusion-mcp/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/jecacs/enfusion-mcp/actions/workflows/security.yml)

Enfusion MCP connects a local [Model Context Protocol](https://modelcontextprotocol.io/)
client to **Arma Reforger Enfusion Workbench** on Linux through Proton.
It provides tools to inspect World Editor and plan vegetation placements
inside a selected shape. The Python server runs over STDIO and needs no
model API key.

> **Alpha · 0.1.0a0**
>
> The default build cannot place objects or generate a live vegetation plan.
> Its prefab catalog is empty and creation is disabled. You can run the
> [offline checks](#1-install-from-a-source-checkout) without Arma Reforger.
> The Enforce scripts still need compilation and testing in Workbench.

## What it provides

The default `enfusion-mcp` command provides the vegetation tools below.
For read-only exploration without addon scripts, run the separate
[survey profile](docs/SCENE_SURVEY.md) with `.venv/bin/python -m enfusion_mcp.survey`.
It reads loaded projects, available selection records, terrain dimensions,
surface materials and height statistics for one tile. It cannot change the
world. A separate experimental bridge for camera and spline reads still
needs Workbench validation.

| MCP tool | Purpose | Availability in the default build |
| --- | --- | --- |
| `vegetation_catalog` | List approved prefabs and check whether planning and creation are enabled | Local after server configuration. Returns an empty list |
| `workbench_status` | Check whether Workbench and World Editor are running and their scripts compiled | Requires the Workbench NET API. Uses built-in calls |
| `world_context` | Inspect the world, layer lock, terrain bounds and selected shape | Requires the experimental v2 bridge in the configured addon |
| `vegetation_plan` | Generate repeatable placements from a seed, weighted palette, spacing, slope and scale limits | Requires a verified catalog. A successful plan writes only to the local SQLite ledger |
| `vegetation_apply` | Apply a reviewed plan or check an uncertain result with its original key | Creation is disabled. A qualified write build can request up to 100 unsaved entities |

[Linux CI](https://github.com/jecacs/enfusion-mcp/actions/workflows/ci.yml)
tests Python 3.11 through 3.14 with simulated editor responses and source
checks for the staged Enforce handlers.
A separate [live check with stock Tools](docs/NET_API_PROTOCOL.md#reading-workbench-without-the-bridge)
confirmed module status and several terrain queries. The [custom bridge and
Undo](docs/ENFORCE_BRIDGE.md#evidence-level-and-known-risks) still need qualification.

## Requirements

- **Offline development** requires Linux, Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).
- **Editor integration** also requires Arma Reforger Tools, a Steam/Proton
  installation, a local addon and an MCP client that can launch a STDIO process.

The supported configuration is `native-linux-proton`. The server connects
only to `127.0.0.1:5775`. Remote connections and Windows-native operation
are outside this profile.

## Getting started

### 1. Install from a source checkout

```sh
git clone https://github.com/jecacs/enfusion-mcp.git
cd enfusion-mcp
uv sync --frozen
.venv/bin/python -m tools.build_catalog --check
.venv/bin/pytest -q tests/test_stdio_blackbox.py
```

The catalog check exits successfully without output when the generated
metadata matches the staged handlers. The STDIO tests launch the local
server with temporary configuration and exercise both supported MCP
lifecycles. They require no real addon, editor or environment variables.

**For offline evaluation you can stop here.** The remaining steps configure
an MCP client for your own installation.

### 2. Configure your addon and world

Set all ten variables in the client process environment. Replace the paths
and resource name below. The server does not read `.env` files.

```sh
export ENFUSION_PLATFORM_MODE='native-linux-proton'
export ENFUSION_STEAM_TOOLS_APP_ID='1874910'
export ENFUSION_PROTON_PREFIX='/path/to/proton-prefix'
export ENFUSION_WORKBENCH_HOST='127.0.0.1'
export ENFUSION_WORKBENCH_PORT='5775'
export ENFUSION_PROJECT_HOST_PATH='/path/to/proton-prefix/drive_c/path/to/addon'
export ENFUSION_PROJECT_ENGINE_PATH='C:\path\to\addon'
export ENFUSION_ALLOWED_WORLD='$myaddon:world.ent'
export ENFUSION_SAFE_MODE='1'
export ENFUSION_STATE_DIR='/path/to/enfusion-mcp/.state'
```

- Use the existing Proton prefix directory containing `dosdevices`.
  Both project paths must resolve to the same addon directory. The example
  assumes `dosdevices/c:` points to `drive_c`.
- Configure one exact world resource per process. Quote `$myaddon:world.ent`
  in the shell to preserve the dollar sign. A GUID form such as
  `{0123456789ABCDEF}Worlds/Example.ent` is a distinct identifier.
- Use canonical absolute Linux paths. Place the shared state directory
  outside both the addon and prefix. Its parent must exist. Let the server
  create the directory with mode `0700`, or supply a private directory
  owned by the account running the server with no group or other access.
  All clients targeting the same editor must share this local directory.

See [Linux and Proton paths](docs/LINUX_PROTON.md) and
[coordination across clients](docs/MULTI_AGENT.md) for details.

### 3. Connect an MCP client

Use the absolute path to `.venv/bin/enfusion-mcp` in the checkout as the
client's command. Pass the variables above using the configuration format
for your client.

[Generic STDIO](docs/CLIENT_CONFIG_GENERIC.md) ·
[Codex](docs/CLIENT_CONFIG_CODEX.md) ·
[Claude Code](docs/CLIENT_CONFIG_CLAUDE.md) ·
[Other local hosts](docs/CLIENT_CONFIG_LOCAL_HOST.md)

Call `vegetation_catalog` with an empty object to check the connection.
The default result includes these fields even when Workbench is closed.

```json
{
  "ok": true,
  "production_ready": false,
  "create_enabled": false,
  "entries": []
}
```

### 4. Evaluate the editor integration

To check the connection without installing scripts, open the project and
World Editor manually. Select **Workbench → Options → Workbench settings →
Enable net API** and call `workbench_status` with `{}`. This checks the
modules, but leaves the identity of the open world unverified.

For stock terrain reads, use the same environment with the
[survey client settings](docs/SCENE_SURVEY.md#connect-a-client).
Check selection coverage before interpreting the result. In a live test
Workbench returned a generator but omitted its selected parent spline.

For `world_context` and other custom handler tests, use a disposable copy of
the addon. Follow the [bridge installation and validation guide](docs/BRIDGE_INSTALLATION_PLAN.md).
The server never installs scripts or launches the editor.

| Check | How to interpret it |
| --- | --- |
| `workbench_status` | `ok` reports probe success. Check both running flags and both compilation flags. A missing flag appears as `null` |
| `world_context` | Check `bridge_compatible` and `project_verified`. Read `plan_blocker` for selection, mode or layer problems |
| `PROJECT_UNVERIFIED` | Check the open world, owning addon and [Proton drive mappings](docs/LINUX_PROTON.md) |
| `CATALOG_NOT_READY` or `CREATE_DISABLED` | Expected when the installed build lacks the required [catalog or write capability](docs/CATALOG.md) |

## Vegetation workflow

A qualified planning build needs an existing, unlocked root layer named
`MCP_Preview` or `MCP_Vegetation` and a single named, closed polyline.
A map author can then ask a client to plan a small batch using approved
prefabs and inspect the exact placements, count, warnings and expiry.

Plans expire after 30 minutes. Repeating identical input preserves the
original lifetime. Check `review.eligibility_code` and `review.next_action`
before applying. Creation requires a matching write build and explicit
approval of a fresh plan. The author saves the world manually.

Keep the plan ID and UUID. If a reply is missing and the send state is
unclear, [inspect the local ledger](docs/MAINTENANCE.md#inspect-an-operation)
before retrying. An eligible same-key retry can still create entities.
The [workflow guide](docs/VEGETATION_MCP.md) details the recovery rules.

## Safety and current limitations

Each profile exposes a fixed set of tools. Neither can run arbitrary scripts,
forward arbitrary editor requests, create layers or save a world.
The client uses loopback. Workbench can listen on additional interfaces,
and its NET API does not authenticate callers.
Use a trusted local machine and review [safe mode](docs/SECURITY_SAFE_MODE.md). For
private reporting guidance and repository checks, see [SECURITY.md](SECURITY.md).

Before upgrading, resolve outstanding operations with the matching runtime,
stop all cooperating clients and back up shared state. Update the server
and the three handlers together. See [upgrade guidance](docs/ENFORCE_BRIDGE.md#upgrading-an-existing-installation).

## Development

Run from the synchronized checkout. Tests use temporary directories and
fake servers on ephemeral loopback ports.

```sh
.venv/bin/python -I tools/check_dependencies.py
uv lock --check --offline
.venv/bin/ruff format --check .
.venv/bin/ruff check .
.venv/bin/mypy
.venv/bin/python -m tools.build_catalog --check
.venv/bin/pytest -q
out=$(mktemp -d)
uv build --offline --no-build-isolation --python .venv/bin/python --out-dir "$out"
.venv/bin/twine check "$out"/*.whl "$out"/*.tar.gz
```

The wheel contains the Python runtime and license notices. Use the source
distribution or a checkout for the bridges, documentation and development tools.

## Documentation

Browse the [documentation index](docs/README.md) for setup, troubleshooting,
architecture, benchmarks and engineering history. The [roadmap](docs/DEV_PLAN.md)
starts with vegetation. Terrain sculpting, surface painting, buildings and
editable forest and fence generators are [planned capabilities](docs/LEVEL_DESIGN.md).

For contributions, read [AGENTS.md](AGENTS.md) and the [engineering handoff](docs/HANDOFF.md).

## License

[MIT](LICENSE). See [NOTICE.md](NOTICE.md) for upstream attribution.

# Native Linux and Proton boundary

Run the Python server natively on Linux and start Arma Reforger Tools manually
through Steam with Proton. The server connects to the Workbench NET API on the
same machine at `127.0.0.1:5775`.

## Configure the prefix and addon

Set `ENFUSION_PLATFORM_MODE` to `native-linux-proton` and
`ENFUSION_STEAM_TOOLS_APP_ID` to `1874910`. Steam normally keeps Proton
prefixes under `steamapps/compatdata/<app-id>/pfx` in a Steam library. Use
the existing prefix for Tools. See [Valve's Proton FAQ](https://github.com/ValveSoftware/Proton/wiki/Proton-FAQ#how-does-proton-manage-wine-prefixes).

The host and engine addon paths must resolve to the same directory through
the prefix's `dosdevices` mappings. This example assumes that
`/path/to/proton-prefix/dosdevices/c:` points to `../drive_c`. Replace the
paths and resource name with your installation values.

| Setting | Example value |
| --- | --- |
| `ENFUSION_PROTON_PREFIX` | `/path/to/proton-prefix` |
| `ENFUSION_PROJECT_HOST_PATH` | `/path/to/proton-prefix/drive_c/path/to/addon` |
| `ENFUSION_PROJECT_ENGINE_PATH` | `C:\path\to\addon` |
| `ENFUSION_ALLOWED_WORLD` | `$myaddon:world.ent` |
| `ENFUSION_STATE_DIR` | `/path/to/enfusion-mcp/.state` |

Use canonical absolute paths for the prefix, host addon directory and shared
state. The state directory's parent must exist, and the directory must be
outside both the prefix and addon. See the [complete environment settings](../README.md#2-configure-your-addon-and-world).

## Path and resource checks

The server reads drive mappings from symlinks in the prefix's `dosdevices`
directory. It accepts a configured drive path that resolves to the addon
directory. When multiple drives can reach the same addon, it uses the most
specific matching drive root to choose the stored spelling. Equivalent drive
aliases share the same target identity.

Use an absolute drive path with backslashes for the engine addon path. A
disconnected removable drive can leave a symlink with a missing target. For
example, a missing `d:` target does not prevent startup for an addon on `C:`.
The server leaves the prefix intact. A configured addon or reported world
that uses the disconnected drive still fails validation, even when a
different drive can reach the same file.

Duplicate drive letters, symlink loops, permission errors and mappings to
non-directories still fail validation. The server rejects unknown drives,
UNC or device paths, invalid Windows path components, traversal, and paths
that escape the drive root or the configured addon.

Set `ENFUSION_ALLOWED_WORLD` to the exact resource name reported by Workbench.
An Enfusion resource name is `$project:path` or `{16HEX}path`, with a relative
resource path and a total length of up to 512 characters. Keep its exact
prefix and spelling.

During `world_context`, the bridge must resolve the open world to a drive
path. The server maps it to the existing regular file at that resource's
relative path inside the configured addon. It rejects symlink aliases below
the drive root when verifying the observed file. If Workbench cannot report
an unambiguous owning file, the project cannot be verified. See
[first live validation](BRIDGE_INSTALLATION_PLAN.md#first-live-validation).

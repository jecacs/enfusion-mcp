# Native Linux and Proton boundary

The Python process runs natively on Linux. Arma Reforger Tools/Workbench remains
a Windows executable managed manually by Steam with Proton Experimental. V1 has
no launcher code.

Fixed transport/platform values:

```text
Steam game app ID: 1874880
Steam Tools app ID: 1874910
Workbench NET API: 127.0.0.1:5775
platform mode: native-linux-proton
```

The runtime requires explicit environment variables for Proton prefix, active
host project directory, its engine-facing Wine path, allowed world, and shared
state. No default path or world silently selects a project. Set
`ENFUSION_ALLOWED_WORLD` to the exact resource name reported by Workbench, for
example `$myaddon:world.ent`, replacing the example addon ID and resource path.
The project ID and GUID belong to your addon; they are not fixed by this server.

## Four non-interchangeable path kinds

- `HostPath`: an absolute native POSIX path.
- `WinePath`: an absolute drive path resolved through `dosdevices`.
- `EnginePath`: a Windows-shaped value for engine-facing configuration,
  nominally distinct from `WinePath`.
- `ResourceName`: `$project:path` or `{16HEX}path`; never a filesystem path.

Mappings are discovered from symlinks in `<prefix>/dosdevices`. Host-to-Wine
chooses the longest matching canonical root. Wine-to-host strictly parses the
drive, resolves the real symlink, and proves project containment. Unknown or
broken drives, UNC/device paths, NUL, traversal, mixed separators, symlink
escapes, and project-root escapes are rejected.

Example only:

```text
/home/user/My Map/file.c
Z:\home\user\My Map\file.c
```

Additional Steam drive letters are supported; `C:` and `Z:` are not hardcoded
as the only possibilities.

An alternate drive spelling is accepted at startup only if it resolves to
the configured project. The server stores its preferred spelling so that
equivalent aliases share a target digest. Reject trailing dots or spaces,
reserved device components and invalid Windows characters. World resource
names are limited to 512 characters.

For the observed world, the v2 bridge must resolve the qualified resource
to a drive path. Python maps that observation back to an existing regular
file at the exact resource suffix under the canonical project. The observed
path cannot traverse a symlink below the drive root. If a target build does
not expose an unambiguous owning file, keep that project unverified.

## Development boundary

Tests create synthetic prefixes and `dosdevices` symlinks under pytest temporary
directories. They do not read a real Proton prefix or addon, launch Workbench,
or connect to port 5775. Real mapping inspection and Workbench checks are part
of deployment validation.

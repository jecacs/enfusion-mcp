# Workbench NET API protocol

The protocol implementation is independent of MCP. Its primary public source is
Bohemia Interactive's [Workbench NET API reference](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/Page_NetApi.html),
checked on 2026-12-26.

## Reading Workbench without the bridge

The public MCP tool `workbench_status` uses two built-in calls. Enable
[NET API in Workbench](https://community.bistudio.com/wiki/Arma_Reforger%3AEnfusion_Blender_Tools)
and call the tool with `{}`. Neither call needs files in the addon.
`ScriptsCompiled` describes the modules already loaded. A successful result
does not validate the staged bridge or identify the current world.

Workbench also ships [NET API handlers](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceNetApiHandler.html)
used by external tools. The following observations apply to Steam Tools build
`26634956` with game version `1.9.0.42` under Proton. A separate local client
used fixed read requests on 2026-12-26. The [survey profile](SCENE_SURVEY.md)
exposes five typed tools for these reads. Availability and response fields can vary with the installed
Tools version and loaded scripts.

| Request | Observed reply | Interpretation |
| --- | --- | --- |
| `GetLoadedProjects {}` | `"Loaded Projects"` contained a list of project names | The SDK member is called `loadedProjects`. Use the actual wire key. The names alone cannot identify the active addon copy |
| `GetSelectedEntities {}` | Two initial replies were `{}`. Selections of one and five prefabs returned one and five `entities` entries respectively. Each had a nonempty `resourceName` and 12 finite `transform` values | Both counts matched the editor. The Blender client treats a missing `entities` field as an empty list |
| `GetTerrainInfo {"terrainIndex":0}` | `resolutionX`, `resolutionY`, `tilesX`, `tilesY`, `unitScale` | Vertex counts, tile counts and sample spacing for one terrain |
| `GetSurfaceMaterials {"terrainIndex":0}` | `materials` contained a list of surface resources | A palette alone cannot tell which surface is painted at a point |
| `GetTileHeightmap {"terrainIndex":0,"tileX":0,"tileY":0}` | `heightMap` contained finite numbers for one tile. Its length matched the grid calculation below | One request took about 4.6 seconds. This single observation is insufficient to predict throughput |

**Forest generator selection.** The editor hierarchy showed a selected
Forest Generator under a `SplineShapeEntity`. The viewport displayed a
contour with control points. The stock query returned one generator entry
with only `resourceName` and `transform`. It supplied no parent reference,
control points, density settings or generated tree list. A generator
position alone cannot establish the forest boundary.

**Direct parent selection.** With the parent `SplineShapeEntity` highlighted,
the editor showed `Selected: 1` and visible point markers. Two
`GetSelectedEntities` calls returned `Ok` with the two-byte JSON body `{}`.
Neither reply contained an `entities` field or spline geometry. Treat this
as unknown selection coverage. A client cannot infer that the selection
is empty from this reply. The result applies to this handler and build.

**Mixed selection.** With the parent spline and the child Forest Generator
highlighted together, the editor showed `Selected: 2`. Both calls returned
`Ok` with one entry. The decoded replies matched the generator-only reply
exactly, including the resource and all 12 transform values. There was no
total selection count or indication of the omitted spline. The stock reply
alone cannot distinguish these two selections. Report the number of entries
returned and keep the total unknown unless independently verified.

For each axis the expected tile vertex count is
`(resolution - 1) / tiles + 1`. Require positive tile counts, exact division,
in-range indices and a bounded product of the two vertex counts before
requesting a tile. Adjacent tiles share an edge. Verify the returned array
length and finite values before using any sample. A tile lacks a verified
world origin, scene revision, water classification and collision semantics.
Keep planning and placement on the [qualified bridge path](ENFORCE_BRIDGE.md#version-2-integration-contract).

For the installed build, compare the bundled references under the Tools
installation directory. The online SDK index can lag the installed package.

- `Workbench/docs/EnfusionScriptAPI/html/interfaceNetApiHandler.html` lists
  stock handler classes. `Page_NetApi.html` describes the engine entry points.
- Under `Blender/scripts/addons/EnfusionBlenderTools/`,
  `core/resource_info.py` describes selection entries with a `resourceName`
  and a 12-number `transform`. The last three numbers encode position.
  The original prefab retained the same transform in the group. Two distinct
  resources had nearly coincident horizontal origins. Preserve separate
  entries even when their positions are close. No stable instance identifier
  was present in either selection. The Move panel showed offsets, so compare
  absolute positions with Object Properties before relying on coordinates.
  The coordinate frame for parented objects and Shape vertices remains unverified.
  `terrain_tools/operators.py` gives the vertex-count calculation.

Two other stock handlers are candidates for resource lookup. The bundled
client uses `GetResourceInfo` with `path` and `expandResource` for metadata,
and `LoadedProjects` with a supplied `path` to check project membership.
The latter is distinct from `GetLoadedProjects`. Neither lookup was run.
The built-in `ValidateScripts` command runs a compiler diagnostic, a
[separate step](BRIDGE_INSTALLATION_PLAN.md#first-live-validation) from status.

None of these replies supplies a camera pose, viewport pixels, active layer
lock or closed Shape vertices. For a manually shared viewpoint, the
[Coords Tool](https://community.bistudio.com/wiki/Arma_Reforger%3AWorld_Editor%3A_Coords_Tool)
can copy a view link. An image from the desktop captures visible pixels only.
Neither establishes the verified world identity required by `world_context`.
In a separate read-only diagnostic the installed SDK listed `EvaluateScript`,
but the running editor returned `Undefined API func` and an empty JSON object.
The Workbench log confirmed that the function was unavailable. No script
result was produced. Neither MCP profile attempts evaluation, script reloads,
file exports or UI changes. Neither offers generic NET API forwarding.

## Request frame

```text
signed int32 little-endian: protocol version 1
signed int32 byte length + UTF-8 bytes: client ID
signed int32 byte length + UTF-8 bytes: "JsonRPC"
signed int32 byte length + UTF-8 bytes: JSON payload
```

The JSON payload is a canonical object with trusted `APIFunc` inserted by the
client library. Supplying `APIFunc` inside params is rejected before a socket is
opened. Client ID is descriptive and is never treated as authentication.

JSON keys are sorted, separators are compact, Unicode is encoded directly, and
NaN/Infinity are rejected. Pascal lengths count UTF-8 bytes, not code points.

## Response frame

Every response is exactly two Pascal UTF-8 strings:

```text
status/error code
JSON payload
```

Both strings are read regardless of status. A non-success status preserves the
raw payload in `WorkbenchApiError`. Extra bytes after the second string are a
protocol error. Invalid UTF-8, negative or oversized lengths, truncated prefixes
or data, and a missing second string are protocol errors.

On successful frames each JSON object must have unique decoded member names.
This includes nested objects and escaped spellings of the same name. The same
field in separate objects is allowed. Reject unpaired Unicode surrogates
in keys and values, including escaped ones. Valid escaped pairs are accepted.
A repeated key causes a decoding error with a fixed diagnostic.
After mutation transmission this becomes
`UNKNOWN_OUTCOME`. No protocol error is retried.

Both module queries and the five stock reads above returned `Ok` and EOF
after the client half-closed its sending side. Both module responses carried
41 JSON bytes with the two boolean flags set to true. The
[offline transport tests](../tests/test_net_api.py) replay this module frame.
Custom bridge responses still require separate verification.

The client maps an empty second string to `None` only for
`BringModuleWindowToFront`. Other empty responses fail closed.
This server does not expose that built-in as an MCP tool.

## Connections and timeout phases

The official protocol requires a fresh TCP connection for each transaction.
`NetApiClient` therefore never pools or reuses sockets.

Failures identify one of:

- `BEFORE_CONNECT`: local validation/encoding;
- `CONNECT`: TCP connection attempt;
- `PRE_SEND`: connected, no request write attempted;
- `SENDING`: the first request write has begun;
- `RESPONSE`: waiting/reading exact response bytes;
- `DECODING`: UTF-8, JSON, or response-schema interpretation.

Read-only retries are disabled by default and are explicitly bounded to three
attempts for selected connection/time errors. The transport never retries
creation. Malformed responses, invalid UTF-8/JSON, truncation, trailing data,
socket loss and timeouts after the first write boundary produce
`UNKNOWN_OUTCOME`. Reconcile under the same plan and key.

Explicit task cancellation propagates as `asyncio.CancelledError`, including
during response teardown. Cancellation in the transport call after a durable
claim makes the coordinator attempt to record `UNKNOWN`. If storage is
unavailable or the caller is interrupted during the claim, `SENDING` can
remain. Both states block further creates. A background transaction already
persisting a confirmed result may finish before cancellation propagates.
See [inspection and recovery](MULTI_AGENT.md#durable-operation-semantics).

## Limits

- maximum Pascal string: 16 MiB before allocation/read;
- TCP port: 1–65535;
- client/endpoint identifiers: bounded, printable, no NUL/control characters;
- request and response consist of one transaction per connection.

Tests use literal golden byte frames and fake servers bound to
`127.0.0.1:0`. They never address port 5775.

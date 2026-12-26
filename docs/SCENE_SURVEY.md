# Read-only scene survey

Use this profile to inspect a running Workbench session without installing
addon scripts. It exposes five fixed MCP tools through STDIO. It never
launches Workbench, installs scripts, opens the operation ledger, changes
the selection, writes files in the addon or saves the world.

## Connect a client

1. Complete [installation and environment setup](../README.md#getting-started).
   Keep the same ten environment variables as the
   [generic STDIO example](CLIENT_CONFIG_GENERIC.md). The profile validates
   the same project, prefix and state paths. It does not create the state
   directory.
2. In your client, set the command to the absolute path of the Python
   interpreter in the synchronized environment. Set the arguments to
   `["-m", "enfusion_mcp.survey"]`. The equivalent local launch is

   ```sh
   .venv/bin/python -m enfusion_mcp.survey
   ```

3. Open the intended project and World Editor manually. Enable **Workbench →
   Options → Workbench settings → Enable net API**. Keep the listener
   [accessible only to trusted local clients](../SECURITY.md#operating-boundaries).
4. Ask the MCP host to list the tools, then call `projects_get` and
   `terrain_info` with `{}`. Discovery works without a running editor.
   A successful discovery alone does not establish connectivity.

The default `enfusion-mcp` executable continues to expose the
[vegetation profile](../README.md#what-it-provides). Use separate client
entries if you need both profiles. No flag changes the vegetation tools.

## Stock reads

| Tool | Arguments | What a successful read means |
| --- | --- | --- |
| `projects_get` | `{}` | Up to 256 loaded project names. Other projects may share a name |
| `selection_get` | `{}` | Up to 1,024 entries in response order. Each has a nullable resource name, a 12-number transform and the position encoded by its last three values |
| `terrain_info` | `{}` | Terrain 0 grid dimensions, tile counts, sample spacing and vertices per tile |
| `terrain_materials` | `{}` | Up to 1,024 surface resource names for terrain 0. Painting at specific coordinates is unknown |
| `terrain_tile` | `{"tile_x":0,"tile_y":0}` | Statistics for one zero-based tile of terrain 0. Returns dimensions, count, minimum, maximum and four array corners |

All five report `project_verified: false`. These calls read the current
Workbench session. The stock replies do not attest the configured world
or addon copy. Confirm the editor view with the operator and use observations
only for inspection. Each call is independent. A world or selection can
change between calls.

**Interpreting selection.** Use `returned_count` for the entries that arrived.
`selection_count` stays `null` and `coverage` stays `"unknown"`. A single
generator produced the same response as a generator and its selected
parent spline. A selected spline alone produced an empty object. Neither
response proves how many items the operator selected. Preserve overlapping
entries. The response has no stable instance IDs. See the
[stock handler observations](NET_API_PROTOCOL.md#reading-workbench-without-the-bridge).

**Tile reads.** Supply two integers from 0 to 65,535. The tool checks the
current grid and the 65,536-sample limit before requesting heights. Each
axis includes both boundary vertices. The corners follow the received
array order. World origin, north, water depth and collision height are
unverified. Read only the tiles needed for inspection. A single tile can
take several seconds.

A failed read returns a tool error. Check NET API, the active world,
the installed Tools build and the requested indices before retrying.
The profile never switches to another data source after a failed read.

## Scene bridge candidate

**Offline only.** The optional [scene handler](../survey_bridge/Scripts/WorkbenchGame/EnfusionSurvey/EnfusionMCP_ReadScene.c)
and its [Python reader](../src/enfusion_mcp/scene.py) are staged for a
separate live trial. The Enforce code has not been compiled or run in
Workbench. It is independent of the three
[vegetation handlers](ENFORCE_BRIDGE.md). The Python wheel includes
the reader. Use a checkout or source distribution for the Enforce file.

Adding `--bridge` to the survey arguments advertises one more read-only tool,
`scene_snapshot`. The flag only changes tool registration. It never installs
the handler or attempts script evaluation. Without a compatible handler
the call fails. Keep this option off for stock Tools.

`scene_snapshot {}` requests a snapshot using `EnfusionMCP_ReadScene` with
protocol `enfusion-mcp-scene-v1` and the configured world name. The reader
checks the world name and resolves the reported absolute path against
the configured addon and Proton mappings. The raw NET API response contains
the absolute path. The Python reader omits it from MCP output.
A successful path comparison cannot qualify geometry or authorize an edit.

The candidate returns camera position and direction, the current subscene
and up to 64 selected sources. For each source, inspect its class, parent
class, parent index and direct child count. The parent index refers to the
zero-based selection array. A value of `-1` means the parent is absent or
outside this selection. Select the shape itself to request its geometry.
The handler does not follow unselected descendants.

The point budget is 1,024 across the selection. Polyline and spline data
include closed state and points. Splines also include incoming and outgoing
tangents. These are native SDK values. The coordinate frame, tangent
convention and correspondence to the displayed curve need verification.
A snapshot has no viewport image and carries no stable instance identity.
Never feed these points into the vegetation planner as a verified polygon.

### Qualification checklist

Run only on a separately approved, backed-up disposable addon. Keep this
trial separate from [vegetation bridge qualification](DEV_PLAN.md#v08).

1. Record the source revision, Tools build and SHA-256 of the single scene
   handler. Review the destination under `Scripts/WorkbenchGame/EnfusionSurvey/`.
   The operator opens the test copy and validates the WORKBENCH scripts.
   Stop on any script error.
2. Compare the camera and direction with the active editor view. Check
   empty, single and mixed selections, a parent outside the selection,
   and a selected spline with a selected generator child. Compare class,
   count and parent index with Hierarchy.
3. Check a translated, rotated and parented shape against Object Properties
   and Vector Tool. Verify point order, closed state and both tangents.
   Exercise limit errors without accepting partial geometry.
4. Verify rejection of another copy with the same world resource, a wrong
   world, an unavailable handler, and busy or unsupported editor modes.
   Check the editor, saved files and Undo history for unexpected changes.
   Record only sanitized evidence in the handoff.

The candidate uses Bohemia's [WorldEditorAPI](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceWorldEditorAPI.html),
[ShapeEntity](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceShapeEntity.html),
[SplineShapeEntity](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceSplineShapeEntity.html)
and [World Editor camera helper](https://community.bistudio.com/wikidata/external-data/arma-reforger/ArmaReforgerScriptAPIPublic/interfaceSCR__WorldEditorToolHelper.html).

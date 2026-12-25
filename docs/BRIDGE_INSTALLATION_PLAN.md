# Bridge installation and live validation

The experimental v2 bridge ships as three Enforce source files. Start with
the [offline checks](../README.md#1-install-from-a-source-checkout).
For editor testing, use a disposable copy of a known addon. The server
never installs these files or starts Workbench. A successful script build
still leaves vegetation creation disabled in the default profile.

## Destination and file scope

Install under your addon's `Scripts/WorkbenchGame/EnfusionMCP/` directory.
The destination relative to the configured project root is

```text
<ENFUSION_PROJECT_HOST_PATH>/Scripts/WorkbenchGame/EnfusionMCP
```

Use the addon directory whose engine-facing path resolves through your
configured Proton prefix. Copy only the three files listed here.

```text
bridge/Scripts/WorkbenchGame/EnfusionMCP/EnfusionMCP_GetContext.c
  -> <destination>/EnfusionMCP_GetContext.c
bridge/Scripts/WorkbenchGame/EnfusionMCP/EnfusionMCP_TerrainSample.c
  -> <destination>/EnfusionMCP_TerrainSample.c
bridge/Scripts/WorkbenchGame/EnfusionMCP/EnfusionMCP_VegetationApply.c
  -> <destination>/EnfusionMCP_VegetationApply.c
```

`resourceDatabase.rdb`, world `.ent` files, layers, terrain, and all other addon
files are outside the installation scope. Inspect existing destination files
before copying: do not overwrite an unexplained collision or delete unknown
files. Historical hashes in checkpoint reports describe older revisions;
calculate new hashes from the source revision you intend to install.

## Installation procedure

1. Resolve the active addon path and its realpath. Verify its project markers
   and the world resource you intend to configure; do not infer identity from
   a similarly named checkout or backup.
2. Create a timestamped backup of that addon in a separate backup location.
3. Record the exact source revision, source → destination manifest, file sizes,
   and SHA-256 hashes. Review any existing destination files and replacement
   decisions before copying.
4. Copy only the three listed handlers. Record the installation timestamp and
   installed hashes, and verify that every installed hash matches its source.
5. Manually restart Tools through Steam/Proton. In Workbench, open
   **Workbench → Options → Workbench settings** and select **Enable net API**.
   Bohemia's [Workbench setup instructions](https://community.bistudio.com/wiki/Arma_Reforger%3AEnfusion_Blender_Tools)
   show the option. Use a trusted local machine.
6. Configure the Python server with the matching host/engine addon paths,
   Proton prefix, and exact `ENFUSION_ALLOWED_WORLD`. All cooperating MCP clients
   must share one canonical state directory outside the addon and prefix.

## First live validation

Run these checks without editing the world.

1. Open the intended world. In the MCP client, call `workbench_status` with
   `{}`. It uses `IsWorkbenchRunning` and `IsWorldEditorRunning`. Check each
   module's running and script compilation flags. A missing flag is unknown.
2. In [Script Editor](https://community.bistudio.com/wiki/Arma_Reforger%3AScript_Editor),
   use **Build → Validate Scripts**. Validate the `WORKBENCH` configuration.
   A separate integration harness may use the built-in [`ValidateScripts`
   NET API call](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/Page_NetApi.html).
   There is no public MCP tool for script validation. Stop on any error.
3. Call `world_context` with `{}`. It uses `EnfusionMCP_GetContext`.
   Verify `bridge_compatible` and `project_verified`, then compare the world,
   subscene, active layer and selected Shape with the editor. The world
   resource must match `ENFUSION_ALLOWED_WORLD` exactly.

These are initial checks. [V08](DEV_PLAN.md#v08) describes the remaining
integration tests, including decoder precision and two copies of an addon.

## Requirements before live plan/apply

The alpha has an empty production catalog and
`MUTATION_IMPLEMENTATION_VALIDATED=false`. It cannot produce or apply a live
vegetation plan. The [offline catalog builder](CATALOG.md) separates enabling
a candidate for testing from certifying it for release. The stages below
require future Workbench validation. No runtime setting opens the gate.

| Candidate | What may be tested with approval | Required evidence before advancing |
| --- | --- | --- |
| [Read-only build](DEV_PLAN.md#v08) | Script compilation, module status, handler decoding, open addon and world identity, layer and Shape checks and terrain batches | Clean validation, matched observations and no changes to the world |
| [Planning build](DEV_PLAN.md#v09) | A verified resource manifest shared by Python and Enforce, with creation still disabled | A repeatable local plan for 8–12 placements on `MCP_Preview`, checked against the selected area and real terrain |
| [Write candidate](DEV_PLAN.md#v10) | The reviewed implementation with a distinct build ID, tested on a backed-up disposable copy | Exact transforms, reconciliation after a lost reply, verified cleanup and one Undo for a successful vegetation batch |

For **each** changed build, review the Python and bridge versions, manifest,
destination and installation approval. Repeat the installation procedure,
manual restart, `ValidateScripts` and read checks. The planning build's plan
cannot be applied by the write candidate. Generate a fresh plan, review its
actual placements and obtain explicit approval for that unexpired plan before
any mutation. Never test creation by editing a switch in the installed copy.

Hold release until [V11](DEV_PLAN.md#v11) passes for the qualified artifacts.
The proposed [level design profile](DESIGN_MCP.md) requires separate tests for
terrain, materials and generators. This installation sequence covers only the
three staged vegetation handlers.

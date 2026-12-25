# Bridge installation and live validation

The bridge is staged source. The Python server does not install it, start
Workbench, or enable world mutation. Choose the addon you want to use and review
the destination and files before installation. If an assistant performs the
copy, authorize that concrete installation; no special confirmation phrase is
required.

## Destination and file scope

Install under your addon's `Scripts/WorkbenchGame/EnfusionMCP/` directory. For
`ENFUSION_PROJECT_HOST_PATH=/path/to/addon`, the destination is:

```text
/path/to/addon/Scripts/WorkbenchGame/EnfusionMCP
```

`/path/to/addon` is a placeholder. Use the active addon directory whose
engine-facing path resolves through your configured Proton prefix. The source
and destination manifest contains only:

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
5. Manually restart Tools through Steam/Proton and enable NET API. The server
   does not launch or restart these applications.
6. Configure the Python server with the matching host/engine addon paths,
   Proton prefix, and exact `ENFUSION_ALLOWED_WORLD`. All cooperating MCP clients
   must share one canonical state directory outside the addon and prefix.

## First live validation

The first checks are read-only:

1. `IsWorkbenchRunning`;
2. `IsWorldEditorRunning`;
3. `ValidateScripts` with `Configuration=WORKBENCH`;
4. `EnfusionMCP_GetContext`.

These are Workbench NET API checks, not additional public MCP tools. The five
public tools are documented in the [README](../README.md). Perform script
validation in Workbench or through a separately reviewed deployment procedure.
Any script validation error stops the workflow. Check that the reported world
resource exactly matches `ENFUSION_ALLOWED_WORLD`; the setting is required and
has no project-specific default.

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

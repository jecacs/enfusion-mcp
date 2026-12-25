# Level design assistant

**Product target · 2026-12-25** · Proposed behavior for
[stage 2 of the development plan](DEV_PLAN.md#stage-2-agent-assisted-level-design).
The current alpha has a [five-tool vegetation profile](../README.md#what-it-provides).
None of the new editing operations below has been qualified in Workbench.

> Turn this sloping field beside the road into a small military service yard.
> Keep the old trees along the stream. Give the garage a gravel approach,
> fence the yard with an opening onto the road and grow a patchy forest
> behind it. Leave enough room to drive in and turn around.

A map author supplies an area and intent in ordinary language. The agent
chooses the layout, finds usable assets, works out elevation changes, builds
the reviewed design in the editor and checks the result. The author can
subsequently say “move the garage back and widen the gate” or open the
native controls and edit the site by hand. Coordinates, engine resource IDs,
brush strokes and individual fence segments are the agent's work.

## From brief to an editable site

1. **Survey.** Resolve “here” from the selected area or a previously identified
   site. If several sites match, request the missing boundary. Inspect a
   bounded margin beyond it for context. Record existing roads, water, slopes,
   buildings, vegetation, layers, material coverage, generators and protected
   objects. Distinguish observed, inferred and unavailable information. Reading
   the margin grants no right to change it.
2. **Design.** Find the arrival point first. Reserve access, doors, walking
   paths, vehicle turning space and protected areas. Fit building footprints
   and foundations to the land. Compare alternatives for grading, circulation
   and style. Choose one and explain important compromises. Derive the
   hardstanding, surface transitions, fence runs, planting and small props
   from the same layout. If a constraint cannot fit, show the obstruction
   and a concrete revision.
3. **Preview.** Provide a scaled overhead plan with orientation, contours,
   labelled footprints and entrances, protected regions, generator outlines,
   actual gate gaps, material legend and a cut/fill overlay. Include a section
   through the steepest foundation or approach. Show existing, proposed and
   removed features distinctly. Report area, height deltas, counts, resources,
   unresolved assumptions and expected Undo steps. A local preview creates
   no editor entities. Distinguish predicted generator coverage from measured
   output.
4. **Build.** Present one coordinated change set for review. Approval covers
   the precise operations and bounds shown. Execute its verified steps and
   check each result. Stop for a changed target, an unapproved effect, or a
   result that invalidates a later step. Show the difference before seeking
   approval for a revision. The author retains manual save control.
5. **Inspect and revise.** Compare actual heights, contact points, masks,
   generator results and access clearances to the plan. Offer before/after
   overhead views and, where supported, editor views at eye level. Use the
   results to locate clipping, repetition, floating objects and abrupt edges.
   Explicitly mark issues that need visual inspection or a driving test.
   A later request changes only affected parts and their dependencies.

## What the agent decides

The author can specify style, era, protected features and functional needs.
The agent handles asset discovery, dimensions, placement, orientation, terrain
transitions and detailing. Ask for clarification when different interpretations
would change the site boundary, remove existing work or violate a constraint.
Use a reasonable, visible design assumption for routine creative choices.

| Author's direction | Agent's design decision | Evidence to show |
| --- | --- | --- |
| “An older rural house facing the road” | Find compatible houses by use, era and style. Orient the actual front entrance toward the approach. Fit a shed and an informal footpath around it | Shortlist with provenance and missing asset metadata, footprint, door clearance and an eye-level view if available |
| “Make the yard look worn” | Vary the transition from gravel to grass, keep wear concentrated along plausible traffic paths and avoid repetitive prop spacing | Surface masks, retained features and an overhead comparison |
| “Keep the trees by the stream” | Mark the trees and their buffer as protected. Exclude them from brush falloff, generator spread and building effects | The protected area and any overlapping proposed effect, with before/after checks |
| “Move the second hangar 15 m back and widen the gate” | Resolve the named member and direction from the approved layout. Recheck its foundation, access, turning space, paint and adjacent fence runs | Highlight only changed parts, conflicts and dependencies. Keep the first hangar and unrelated manual edits intact |

If “second” or “back” is ambiguous, mark the candidate buildings or directions
on the plan and resolve that choice before editing. A user should never have
to supply a prefab GUID to disambiguate a design request.

### Spatial and visual feedback

Use metres in world space with X/Z on the ground and Y for height. Record
the conversion from each object's local pivot to its footprint. Keep an
ordered line for a fence and a region for a planting area. A bounding box can
identify nearby objects cheaply. Confirm collisions and doorway clearance
with oriented geometry and sampled ground contacts before accepting a fit.
When metadata is missing, show the uncertainty and avoid claiming a verified fit.

Compare the same views before and after each meaningful revision. Use the
overhead plan for spacing, access and protected regions. Use the road approach,
gate and interior views to judge scale, silhouettes, repetition and clipping.
Keep local predictions visibly distinct from images captured in Workbench.
Camera control and viewport capture need separate qualification. If capture
is unavailable, record the missing views and leave visual approval open.
A route drawn on a map does not prove a vehicle can drive it.

See the [proposed MCP tools and worked example](DESIGN_MCP.md) for what the
agent requests and the [architecture](ARCHITECTURE.md#proposed-level-design-architecture)
for how the server tracks sites, revisions, manual edits and recovery.

## Editor operations to qualify

### Objects, houses and compositions

Use verified project assets for individual props, buildings and reusable
groups such as a farmhouse yard or vehicle service area. Record footprint,
pivot, forward axis, doorway locations, approach and clearance space,
allowed scaling, ground contacts and any automatic terrain modifications.
A group has a local origin, orientation, named members and adjustable
spacing. Allow substitutions only while planning. Check the footprint and
each entrance on uneven ground before accepting an orientation.

Use stable references to authored roots and layers. Reject missing assets,
locked parents and accidental edits to prefab definitions. M03 and M04
admit only assets verified to leave the terrain unchanged on placement and
revision. After M05, qualify automatic flattening separately, including
its affected area, movement, removal, readback and Undo. Include those
effects in the approved diff before enabling such assets. Recheck the
foundation and access after placement. Ground props against the verified
final terrain. Keep buildings, props and generator Shapes independently editable.

### Terrain height and surface paint

Bohemia documents separate brush operations in
[WorldEditorAPI](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceWorldEditorAPI.html)
and the [terrain tool types](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/group__WorkbenchAPI__Terrain.html).
Test both families independently. Terrain paint changes the material on the
ground. Entity layers organize objects. They need separate contracts.

| Capability | Candidate API and required proof |
| --- | --- |
| Sculpt | Qualify `ModifyHeightMap` and `ModifyHeightMapUserShape`. Start with a small flat pad with a feathered boundary, then a graded connection to a road. Measure maximum cut, fill, final slope and untouched exterior. Check resolution, tile seams and terrain modifiers |
| Paint | Qualify `ModifyLayers` and `ModifyLayersUserShape` with `SURFACE_PAINT` and [`TerrainToolDesc_LayerAdd`](https://community.bistudio.com/wikidata/external-data/arma-reforger/EnfusionScriptAPIPublic/interfaceTerrainToolDesc__LayerAdd.html). Verify the material against the active terrain palette. Measure mask changes for every affected surface, including neighbouring blocks. Preserve unrelated blends. Reject implicit layer replacement or merging |

A surface height query can include roads and automatic building flattening.
Writing that result into the base height map could bake in those effects.
Prove how to read and restore the original data. For paint, qualify reading
the ordered palette, block capacity and actual blend weights. A material
name at the cursor is insufficient. The [Terrain Creation Tool](https://community.bistudio.com/wiki/Arma_Reforger%3AWorld_Editor%3A_Terrain_Creation_Tool)
describes UI diagnostics and mask exports. Their availability to a bridge
must be tested separately.

Check `BeginTerrainAction` before the first change. Brush calls and
`EndTerrainAction` return no success flag. Read back the affected area
and a surrounding band. Test interrupted multi-stroke edits, missed replies,
Undo, Redo and a separate manual save/reopen. Keep a family preview-only
until reliable observation and recovery are demonstrated.

### Native forest and fence generators

Create a dedicated editable Shape for each new run or area by default.
Attaching a generator to an existing Shape requires explicit review of that
Shape, its flags and descendants. Keep all control geometry in Workbench.

| Design element | Authoring rule | Acceptance |
| --- | --- | --- |
| [Forest Generator](https://community.bistudio.com/wiki/Arma_Reforger%3AWorld_Editor%3A_Forest_Generator) | Place a verified `FG_` preset directly under an area Shape with at least three anchors. The generator treats the area as closed and uses straight edges between spline anchors. Plan irregular edges, density, clusters, clearings and buffers | Inspect the actual generated spread and obstacles. Move one vertex and change a preset setting. Verify regeneration, clean exclusions and persistence after reopen. Use direct placement for specific authored trees |
| [Wall Generator](https://community.bistudio.com/wiki/Arma_Reforger%3AWorld_Editor%3A_Wall_Generator) | Use a verified `WG_` fence preset directly under a polyline or spline with at least two ordered points. Preserve direction, endpoint roles, corner pieces, offsets and snapping. Split runs at gate openings | Reverse a path and check end pieces. Test sloped corners, overshoot, gate width, ground contact and regeneration after manual edits. No unplanned grading |

Do not reuse the vegetation planner's winding-independent polygon hash for
directed fence paths. Discover exact presets and dependencies in the loaded
addon. A prefix alone does not authorize an asset.

Verify native events are enabled. Leave global editor settings unchanged.
[Forest regeneration](https://community.bistudio.com/wikidata/external-data/arma-reforger/ArmaReforgerScriptAPIPublic/interfaceForestGeneratorEntity.html)
and [wall generation](https://community.bistudio.com/wikidata/external-data/arma-reforger/ArmaReforgerScriptAPIPublic/interfaceWallGeneratorEntity.html)
include protected methods. Test supported editor changes and wait for stable
output. [Generator lifecycle behavior](https://community.bistudio.com/wikidata/external-data/arma-reforger/ArmaReforgerScriptAPIPublic/interfaceSCR__GeneratorBaseEntity.html)
can change editor-only flags and remove children when detached. Track parent
flags, siblings, generated descendants, dependencies and unintended terrain
effects. Budget generated output independently of the direct planting limit.
Never treat creation of a generator root alone as successful generation.

#### Generator recovery test

Run for both M07 and M08. Delay regeneration, drop the apply reply after
the editor accepts the change and restart the MCP client and server. While
output is incomplete, block subsequent writes and inspect with the original
key. Never resend creation or trigger regeneration as a retry. Confirm a
single intended hierarchy, stable output and unchanged unrelated content
before marking success. If completion cannot be proven, keep the operation
unresolved. Check Undo and a separate save/reopen cycle for each generator.

## Acceptance scenarios

### House and yard

**M03** · On suitable existing ground, ask for a modest house facing the road
with a shed, a footpath reserved to the entrance and a few yard props. Supply no
prefab names or coordinates. Review the overhead layout and verify all
doors and access paths remain clear after placement.

**M04** · Move the shed manually. Ask the agent to shift the house and
retain the shed. Verify the revised plan accounts for its new position,
leaves it untouched and creates no duplicates. Reopen after a manual save
and resolve the same site again.

### Military service yard

Use the opening brief on a disposable sloped site with a known road, stream,
protected trees and tested vehicle dimensions. These are test fixtures.
Derive the required turning space and gate clearance from the vehicle.
Choose terrain edits based on the layout and existing grade.

1. Reserve access and clearances. Preview the pad, garage, service building,
   parking, props, gravel mask, fence runs, gate and forest boundary together.
2. Apply the approved grading, verify it, place the structures and resample
   the affected ground. If a building changes the expected surface beyond
   the reviewed limits, stop and show the revised downstream plan.
3. Paint the yard and approach, then place props, fence runs and the forest.
   Inspect each step before continuing. Verify the gate connects to the road,
   the garage is accessible, trees stay out of the approach and the protected
   strip is unchanged. Check the composition from the road and inside the yard.
4. Repeat with a lost reply and a process restart after a terrain step.
   Recover from durable evidence. Keep completed parts, block uncertain
   writes and report what remains. Verify actual Undo boundaries separately
   for terrain, paint, buildings and generators. Never promise a single
   Ctrl+Z for the whole site without engine evidence.
5. Ask to widen the gate and move the garage back. Recalculate affected
   approach, foundations, paint and fence runs. Preserve unrelated assets and
   manual edits. After save/reopen, edit the native control Shapes and prove
   that Workbench still regenerates the forest and fence without duplicates.

**Completion** requires a built, inspectable and revisable site. Record actual
editor observations, outstanding visual or playability checks and any
unsupported operation separately. A rendered proposal alone does not pass.

### Evidence for each trial

Keep a record with the tested build and the exact brief. The following
fields form a reusable checklist for both scenarios.

| Record | What to keep |
| --- | --- |
| Target and scope | Tools and addon versions, bridge and catalog IDs, site, protected areas, coverage gaps and starting survey |
| Reviewed design | Revision, plan, assumptions, resource choices, overhead view, critical sections, affected bounds and expected history entries |
| Observed outcome | Per-step results, measured changes, deviations, unchanged surroundings, actual Undo boundaries and pending operations |
| Follow-up | Manual changes made between requests, revision diff, conflicts, remaining visual or driving checks and results after reopen |
| Verdict | Mark each capability as verified, failed or untested on that build. Keep raw paths, project data and editor captures private |

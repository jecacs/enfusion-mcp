# Level design MCP interfaces

**Proposal · 2026-12-25** · The experimental [survey profile](SCENE_SURVEY.md)
already provides bounded reads. Its stock observations do not constitute a
verified site survey. A separately enabled design profile is planned
for [stage 2](DEV_PLAN.md#stage-2-agent-assisted-level-design) after the
vegetation release. The five tools in the [default profile](../README.md#what-it-provides)
are `workbench_status`, `world_context`, `vegetation_catalog`, `vegetation_plan`
and `vegetation_apply`. The names and payloads below are examples for the
proposed profile. Apply eligibility depends on Workbench qualification for the
target build and addon.

The [level design brief](LEVEL_DESIGN.md) describes the user experience.
The [architecture](ARCHITECTURE.md#what-survives-a-conversation) defines the
references shared by the client, server and bridge. The author reviews the
exact plan and controls saving.

## Proposed tools

| Tool | Representative inputs | Effect and returned evidence |
| --- | --- | --- |
| `area_scan` | Current selection, explicit boundary or `site_id`, plus context margin, requested observations and optional page cursor | Reads bounded editor and terrain context. Returns `site_id`, `survey_id`, resolved bounds, selection, terrain samples or profiles, footprints, protected features, layers and observed coverage. Includes coordinate frame, resolution, source, limitations and the operation support matrix |
| `assets_search` | Asset role or text, dimensions, optional reference for details and target context | Reads the compatible asset catalog and terrain palette. Returns stable references, fit dimensions, pivot and entrances where known, dependencies, tested compatibility, placement effects and restrictions |
| `design_plan` | `site_id`, `survey_id`, typed changes, constraints and optional base `revision_id` for a follow-up | Stores a local immutable plan. Returns a proposed `revision_id`, `plan_id`, stable `part_id` values, ordered effects and dependencies, reviewed bounds, preconditions, conflicts and apply eligibility. An infeasible layout reports the blocking constraint |
| `area_preview` | `plan_id`, optional view or section | Renders from the stored plan without editor edits. Returns the scaled map and relevant sections, labelled footprints and access, before/after diff, protected areas, cut/fill or material masks, expected counts, assumptions and expected Undo boundaries |
| `design_apply` | Approved, eligible `plan_id` and `idempotency_key` | Applies only the stored operations after current precondition checks. Returns per-step results with observed effects, affected parts, available readback, and any pending or unresolved steps. Save is manual |
| `design_inspect` | `site_id` with optional `revision_id` or `part_id`, or `plan_id` and `idempotency_key` for an application | Site inspection reports drift, observed effects and open visual checks. Operation inspection can record a verified outcome in SQLite. Neither mode edits Workbench |

Optional `camera_focus` takes a site, part or bounded viewpoint and moves only
the editor camera. It returns the actual view or the reason it is unavailable.
Optional `viewport_capture` takes a capture label and optional view reference
and returns an editor image with its observed view and timestamp. Use the local
scaled preview when editor imagery is unavailable. Advertise both optional
capabilities only when qualified.

## Operation families and milestones

The names in the middle column describe proposed query options or typed plan
operations. World and layer changes go through `design_apply` after review.

| Milestone | Example operation names | Where they fit |
| --- | --- | --- |
| M01 · Survey | `world_inspect`, `selection_get`, `entities_query`, `terrain_sample`, `terrain_profile`, `terrain_analyze`, `layers_list`, `asset_details`, `asset_dimensions`, `materials_list` | `area_scan` resolves editor context, entity and layer inventory, elevations and slope. `assets_search` provides catalog, palette and detail lookups within available coverage |
| M02 · Site design | `composition_plan` | `design_plan` and `area_preview` resolve zoning, access, footprints, constraints and alternatives into a reviewable site |
| M03 · Objects and houses | `object_place`, `objects_batch`, `composition_place` | Plan individual or grouped placements with named members, anchors and target layers. Verify contacts, access and assets qualified to leave terrain unchanged |
| M04 · Revision and layers | `object_move`, `object_rotate`, `objects_batch`, `layer_create`, `layer_activate`, `composition_update` | Plan targeted transform, supported scale, composition and qualified layer changes. Compare with current editor state and preserve unrelated manual edits |
| M05 · Height | `terrain_flatten`, `terrain_raise`, `terrain_smooth`, `terrain_grade` | Plan local elevation edits including lowering and feathering. Review the cut/fill and falloff, then verify changed heights and untouched surroundings |
| M06 · Paint | `surface_paint`, `surface_blend`, `surface_mask` | Preview a qualified palette material, its bounded coverage and blend edges. Verify affected blend weights and preserved neighbouring surfaces. Entity layers organize objects separately |
| M07 · Forest | `shape_create`, `shape_update`, `forest_generator_create`, `generator_update` | Plan editable native area geometry, a qualified preset, density and exclusions. Verify stable descendants, actual coverage and editable controls |
| M08 · Fences | `spline_create`, `shape_update`, `wall_generator_create`, `generator_update` | Plan ordered line or spline geometry, gate gaps and corners. Verify actual runs, clearance and regeneration |
| M09 · Integrated sites | `composition_plan`, `composition_place`, `composition_update` | Use the same interfaces to compose and revise a multi-step site, with readback between dependent steps |
| M10 · Extensions | `spline_create`, `surface_mask`, `terrain_analyze` | Extend the typed options to roads, broader linear placement, masks, density presets and thin-region sampling after separate qualification |

## Review and recovery contract

- `site_id` identifies a bounded area in a particular project and world.
  `survey_id` identifies the observed context and coverage used for planning.
  Paginated queries report partial coverage. A changed context requires a fresh
  survey. Record observed, inferred and unavailable information separately.
  An empty result requires observation of the requested extent. The context
  margin is read-only and grants no permission to edit outside reviewed bounds.
- `revision_id` identifies a design version. `part_id` identifies an authored
  part across revisions where applicable. A revision compares current state
  with the last verified result and flags conflicts involving manual changes.
  Adoption, replacement or removal of existing content requires explicit scope.
- `plan_id` identifies the exact, immutable plan under review. Approval covers
  its target, operations, dependencies, bounds including falloff, resources and
  expected side effects. Keep approval separate from design revisions. If the
  target, relevant observations or downstream effects change, require a fresh
  survey and a new review where applicable. Apply takes only the stored ID and
  key. Planned edits use typed domain inputs and catalog references. Raw engine
  operations stay inside the bridge.
- Report support per operation, Tools build and addon, including unsupported,
  preview-only and eligible for application with required preconditions. For
  unavailable readings, report the reason and the extent affected. A
  preview-only operation can show predicted effects and remains ineligible for
  apply. Identify whether each result is predicted or observed.
- Bind one `plan_id` to one `idempotency_key` atomically before the first
  write. A second key for that plan or the same key for another plan must
  conflict, including after completion, Undo or restart. Record the original
  target and each step's send claim and outcome durably.
- After a lost reply, call `design_inspect` with the original plan and key.
  The coordinator verifies the binding and observes the editor under the
  endpoint lock. It can commit a proven outcome and release that step's
  block on writes in the same transaction. Unknown or partial effects, a
  failed commit or incomplete generator output keep writes blocked across
  both profiles. Inspection never advances to the next editor action.
- Explicit `design_apply` with the same plan and key may continue only
  **provably unsent** steps under a still-valid approval and unexpired plan.
  Recheck the target, previous results and remaining preconditions first.
  Never repeat a completed or uncertain step. A completed plan returns its
  recorded result. Expired work requires a fresh review of remaining changes.

## Example · House and yard

The example uses short labels for site, survey, revision and plan IDs. Actual
clients must pass back the identifiers returned by the server.

1. `area_scan` resolves a selected plot to `site_id: yard-7` and
   `survey_id: survey-1`. The road and existing grade are observed.
   `assets_search` finds a compatible road-facing house and shed.
2. `design_plan` uses that survey and typed building placements with driveway
   and door-clearance constraints. It returns `revision_id: rev-1`,
   `plan_id: plan-1` and a `part_id` for each building. The author reviews the
   exact footprints, approach and ordered edits in `area_preview`.
3. After approval, `design_apply` receives `plan_id: plan-1` and
   `idempotency_key: 8c112653-3fd4-44df-b7c7-466a2b74315d`. If the reply is lost, `design_inspect`
   uses those same identifiers to verify actual placement without replaying it.
4. The author moves the shed by hand and asks to shift the house. Survey the
   same `site_id` again, plan from `rev-1` using the house `part_id`, incorporate
   the shed's observed position and review the new plan before applying it.

## Contract checks before enabling a design client

| Case | Expected behavior |
| --- | --- |
| Client connects to the default profile | Only the five vegetation tools appear. Do not send proposed operations to `vegetation_apply` |
| Site extends beyond available survey data | Report the missing area. Block any dependent edit until its preconditions are observable |
| A material can be previewed but its mask cannot be verified | Return the predicted mask and the unsupported check. The mixed plan cannot apply. A smaller plan requires a separate review |
| Apply includes additional geometry, a prefab override or a new operation | Reject the input before editor I/O. Only a new plan can change the reviewed effects |
| The author moves an affected object after preview | Reject the stale change, show the conflict and preserve the author's edit |
| A generator is still running after a disconnect | Inspect the original execution, report incomplete evidence and keep writes blocked. Do not recreate the generator |
| Two clients race with different keys for one paint plan | One binding wins. Reject the other key without a brush stroke, including after completion and restart |
| A terrain reply is lost before props are placed | Block both design and vegetation writes. Inspection may confirm the grading but cannot place props. Explicit same-key continuation may place them once if still eligible |
| The editor cannot provide imagery | Keep the local plan available and label it as a prediction. Do not claim a visual check |

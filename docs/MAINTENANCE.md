# Local ledger maintenance

Run the examples from the source checkout after `uv sync --frozen`.
For another installation, replace `.venv/bin/python` with the absolute
path to the Python interpreter in that installation.
Use the same installed Python environment and explicit `ENFUSION_*` values
as the server that recorded the operation. In particular, keep the original
state directory, canonical Proton project paths, world and Workbench endpoint.
See the [server configuration](../README.md#2-configure-your-addon-and-world).

The maintenance module operates on an existing schema 3 ledger. All three
commands run without contacting Workbench. Inspection skips initialization,
migrations and orphan recovery. A missing or unsupported ledger produces an
error. Successful commands print JSON to stdout. Refusals report the reason
on stderr and exit with status 2.

## Inspect an operation

Use the original plan ID and idempotency key. You can provide either selector
or both when verifying a binding. These placeholders must be replaced with
values from the operation being investigated.

```bash
.venv/bin/python -m enfusion_mcp.maintenance inspect --plan-id "$PLAN_ID"
.venv/bin/python -m enfusion_mcp.maintenance inspect --idempotency-key "$OPERATION_KEY"
.venv/bin/python -m enfusion_mcp.maintenance blocking
```

`blocking` shows the operation currently preventing a new create at the
configured endpoint, including its plan, event history and endpoint binding.
It returns a null `inspection` when the ledger has no such blocker. Other
checks still govern whether any create can proceed. Endpoint locking and
blocking span all projects served by that endpoint.

`scope_status` describes how the stored plan and binding compare with the
configuration. `verified` means the recorded scope digest and world match,
and any operation has the matching endpoint binding. `different` means the
stored identity conflicts with the configured target. `unverified` means
the ledger lacks the identity needed to establish that match. Inspect old
plans for evidence. A plan created before full target identity was recorded
requires recovery through its matching original runtime and bridge or a
review of the preserved evidence. Back up state and resolve outstanding
operations with the matching runtime before upgrading. Keep the output
private because it contains local plan and incident details.

## Retire one irrecoverable binding

Use retirement only after the outcome cannot be reconciled with the matching
runtime and bridge and the original project state has been restored to a
known state or independently verified. An absent batch alone is insufficient
evidence. The ledger records a disposition on the original operation, keeps
its state and events available, and permanently prevents reuse of the plan
and key. Any other unresolved operations continue to block creates.

1. Stop all cooperating clients that share the state directory and keep them
   stopped through retirement. Establish that the relevant editor session
   has no pending or queued action for the operation. Preserve the evidence
   for that determination. The file lock alone cannot establish editor state.
2. Back up the entire state directory after shutdown, including SQLite
   sidecars if present. Record the backup location and the check that it is
   readable. Retain the original directory as the configured state directory.
3. Use `inspect` with both selectors to capture the original operation, its
   current state, the last `event_id`, and the target identity. Verify the
   original project and world against a known restored or independently
   checked state. Record that verification and have a separate person review
   the findings and approve retirement of this exact binding. A live sender
   or a plan that lacks the matching full target identity is ineligible.
4. Record the review in a private UTF-8 JSON file. The operator and reviewer
   names identify the people accountable for the decision. Each reference
   should identify a retained record of the corresponding check. The file is
   the operator's attestation of the checks and review. The command can check
   the ledger and endpoint lock locally. Evidence about the editor, backup
   and project comes from the operator and reviewer.

The following example uses fabricated IDs and references. For a real review,
copy the exact plan ID, key, endpoint, scope digest, state and most recent
`event_id` from inspection. `target_endpoint` is the canonical string from
`inspection.target_endpoint`. The scope digest must match
`configured_target_scope_digest` and the plan's `context.targetScopeDigest`
in `inspection.plan.canonical_json`.

```json
{
  "plan_id": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "idempotency_key": "11111111-1111-4111-8111-111111111111",
  "target_endpoint": "{\"workbenchHost\":\"127.0.0.1\",\"workbenchPort\":5775}",
  "target_scope_digest": "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210",
  "expected_state": "UNKNOWN",
  "expected_event_id": 27,
  "operator": "Example Operator",
  "reviewed_by": "Example Reviewer",
  "backup_reference": "case-001/complete-state-backup-and-check",
  "clients_quiesced_reference": "case-001/client-shutdown-log",
  "queued_actions_excluded_reference": "case-001/editor-session-inspection",
  "verified_project_state_reference": "case-001/independent-project-diff",
  "decision_reference": "case-001/reviewed-disposition"
}
```

With the reviewed file and the original configuration, run the retirement
once and check the recorded disposition and any remaining endpoint blocker.

```bash
.venv/bin/python -m enfusion_mcp.maintenance retire --evidence "$REVIEWED_DECISION_JSON"
.venv/bin/python -m enfusion_mcp.maintenance inspect --plan-id "$PLAN_ID" --idempotency-key "$OPERATION_KEY"
.venv/bin/python -m enfusion_mcp.maintenance blocking
```

Retirement requires immediate acquisition of the exclusive endpoint lock. It
rechecks the binding, state and last event in the same transaction that
records the disposition. If inspection or retirement reports a conflict,
return to evidence review and keep the original binding and state directory.
See [durable operation semantics](MULTI_AGENT.md#durable-operation-semantics).

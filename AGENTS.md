# Working on Enfusion MCP

Start with [the current handoff](docs/HANDOFF.md). It is the single record
of engineering progress. [DEV_PLAN.md](docs/DEV_PLAN.md) defines scope,
dependencies and acceptance. The audit and checkpoint reports describe
earlier snapshots. A fresh agent should be able to resume without chat history.

Write repository material, code comments, task descriptions and agent
assignments in English. Use the user's preferred language in conversation.

The project owner requested delegated implementation with lead acceptance.
For this workflow use GPT-6.2 Sol (`gpt-6.2-sol`) with `ultra` reasoning
for every subagent, including review and testing. If the requested model
is unavailable, report the limitation instead of substituting a model.
The lead inspects actual changes and runs integrated verification.

## Resume an assignment

1. Work from the Python repository containing `pyproject.toml`,
   `src/enfusion_mcp` and `bridge`. If the workspace contains two projects,
   enter `enfusion-mcp/`. The sibling TypeScript checkout is a reference.
2. Read the handoff's resume point, then the referenced task and its tests.
   The latest user instruction determines your scope. Reading a handoff or
   preparing documentation does not start implementation.
3. Check what actually exists, including work outside the Git index.

   ```sh
   git status --short --branch --untracked-files=all
   git rev-parse HEAD
   git diff --stat
   git diff --cached --stat
   ```

4. Compare the recorded baseline, modified files and test evidence with the
   checkout. Inspect relevant diffs and untracked files. Preserve inherited
   work. If the handoff is stale or a session ended abruptly, reconstruct
   the last verified step from the files and focused checks. Do not restart
   the package solely because the recorded revision changed.
5. For a continuation request, resume unfinished work first. Respect active
   owners and prerequisites. If the previous owner might still be editing,
   check ownership before writing overlapping files. For a blocked task,
   address its blocker or take an independent eligible task within scope.
   Keep the blocked item visible.

## Work and verify

- One lead maintains the handoff. Parallel contributors report file scope,
  decisions, commands, results, open issues and the exact next action to the
  lead. A solo agent is the lead. Use relative paths and stable task IDs.
- For a missing development environment use `uv sync --frozen`. Prefer the
  existing `.venv`. Start with the focused check for the current step. For
  a code change, run the relevant regression, full suite, Ruff and mypy
  before closing the package. See [verification commands](docs/DEV_PLAN.md#v11)
  for packaging. For documentation, check links, examples and the actual diff.
- Review the integrated changes independently, resolve findings and repeat
  affected checks. Record any missing review or unavailable check. Report
  source inspection, simulation, editor validation and release separately.

## Leave a resumable checkpoint

The lead updates [HANDOFF.md](docs/HANDOFF.md#updating-the-handoff) in the
same change as the work. Report progress at meaningful boundaries, before
switching tasks and before yielding, including when a check fails or a
permission is missing.
Leave one concrete action another agent can perform from the recorded state.
If the next agent will use a different checkout, make sure the authorized
transfer includes the handoff, the plan and all work they reference, including
untracked files. A commit hash alone cannot recover local changes.

## Workbench boundary

Offline work uses synthetic projects, temporary ledgers and fake listeners on
ephemeral ports. Keep the default catalog and creation safeguards intact.
Follow the [live procedure](docs/BRIDGE_INSTALLATION_PLAN.md) for authorized
editor work. A task status grants no permission to install handlers, contact
Workbench, alter an addon, run migrations on user state, publish or deploy.
Do not replay an uncertain operation. Preserve the original state and follow
[recovery guidance](docs/MULTI_AGENT.md#durable-operation-semantics).

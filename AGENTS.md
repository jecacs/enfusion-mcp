# Contributor instructions

This repository contains the Python MCP server and its staged Enforce bridge
for Arma Reforger Workbench. Keep code comments, documentation, tests and
task descriptions in English. The server is independent of the client's
model provider.

## Start a contribution

1. Read the [engineering handoff](docs/HANDOFF.md) for the current milestone,
   then the relevant [development plan](docs/DEV_PLAN.md) entry for scope,
   dependencies and acceptance criteria. The [documentation index](docs/README.md)
   separates current guides, proposals and historical reports.
2. Check the branch, revision and existing changes from the repository root.

   ```sh
   git status --short --branch --untracked-files=all
   git rev-parse HEAD
   git diff --stat
   git diff --cached --stat
   ```

3. Inspect the affected code, tests and untracked files. Preserve unrelated
   changes. If a checkpoint is stale, use the actual diff and focused tests
   to recover the last verified step. Coordinate file ownership before
   editing shared files. The handoff describes progress and grants no
   permission to modify a real project or publish changes.

## Verify the change

- Use `uv sync --frozen` to prepare a missing environment. Reproduce the
  issue with a focused test, then run the [local checks](README.md#development).
  Verify documentation links, examples and the final diff. If a check cannot
  run, record the reason and the remaining uncertainty.
- Keep the default catalog empty and creation disabled until the documented
  [qualification process](docs/BRIDGE_INSTALLATION_PLAN.md) has been completed
  for the intended build. Check generated metadata after any handler edit
  with `.venv/bin/python -m tools.build_catalog --check`.
- Obtain independent review of the integrated result. Address findings,
  rerun affected checks and have the reviewer confirm the corrections.
  Distinguish source checks, simulation, live editor evidence and release.
- The person integrating a change maintains [HANDOFF.md](docs/HANDOFF.md#updating-the-handoff).
  When work is shared, contributors report their scope, decisions, checks
  and next step to that person. Keep a single writer for this record.

## Respect editor boundaries

Offline tests use synthetic projects, temporary ledgers and fake listeners
on ephemeral ports. Do not start Workbench, install handlers, contact a real
endpoint, operate on a user's ledger or modify an addon as part of these
checks. Live editor work requires separate approval for its specific target
and operations. A lost response must be investigated using the original
plan and key. Follow the [recovery guide](docs/MULTI_AGENT.md#durable-operation-semantics).

Keep local paths, private project files, credentials, operator evidence
and live operation identifiers out of public commits and issue reports.

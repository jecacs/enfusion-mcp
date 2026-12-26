# Enfusion MCP documentation

Start with the [project overview and offline quickstart](../README.md#getting-started).
The default alpha exposes five tools. Its catalog is empty, creation is
disabled and the Enforce bridge still needs live testing in Workbench.

## Set up a client

| Task | Guide |
| --- | --- |
| Configure the addon, world and shared state | [Environment variables](../README.md#2-configure-your-addon-and-world) and [Linux and Proton paths](LINUX_PROTON.md) |
| Connect a client over STDIO | [Generic example](CLIENT_CONFIG_GENERIC.md), [Codex](CLIENT_CONFIG_CODEX.md), [Claude Code](CLIENT_CONFIG_CLAUDE.md) or [a local host](CLIENT_CONFIG_LOCAL_HOST.md) |
| Read selection and terrain without installing addon scripts | [Survey profile](SCENE_SURVEY.md), [stock Workbench reads and their limits](NET_API_PROTOCOL.md#reading-workbench-without-the-bridge) |
| Qualify camera, hierarchy and spline reads | [Separate scene bridge candidate](SCENE_SURVEY.md#scene-bridge-candidate) |
| Try the experimental bridge on a disposable addon | [Installation and first checks](BRIDGE_INSTALLATION_PLAN.md) and [what remains unverified](ENFORCE_BRIDGE.md#evidence-level-and-known-risks) |

## Use and troubleshoot the server

- [Vegetation workflow](VEGETATION_MCP.md) covers selection, seed, spacing,
  slope, scale, reproducibility, expiry and the meaning of an apply result.
- [Catalog and builds](CATALOG.md) explains why creation is disabled and
  how the read-only, planning and write profiles differ.
- [Multiple clients](MULTI_AGENT.md) describes the shared ledger, endpoint
  lock and when an existing key can still cause an editor change.
- [Local maintenance](MAINTENANCE.md) explains how to inspect a missing
  response or a blocked operation without editing the world.
- [Safe mode](SECURITY_SAFE_MODE.md) and the [threat model](THREAT_MODEL.md)
  cover the server's restrictions and the limits of the loopback connection.
- [Security policy](../SECURITY.md) explains how to report concerns privately
  and which repository checks run in GitHub Actions.

## Develop and verify

| Topic | Reference |
| --- | --- |
| How a tool call reaches Workbench | [Architecture](ARCHITECTURE.md), [MCP SDK](MCP_SDK_BASELINE.md) and [NET API framing](NET_API_PROTOCOL.md) |
| What the Python and Enforce sides exchange | [Bridge contract](ENFORCE_BRIDGE.md) and [handler sources](../bridge/Scripts/WorkbenchGame/EnfusionMCP/) |
| How to reproduce a result | [Test and build commands](../README.md#development), [CI workflow](../.github/workflows/ci.yml) and [performance measurements](PERFORMANCE.md) |
| Where to resume a contribution | [Contributor instructions](../AGENTS.md), [engineering handoff](HANDOFF.md) and [development plan](DEV_PLAN.md) |

## Planned level design features

The [product proposal](LEVEL_DESIGN.md) describes how an agent could
design and revise a site with terrain, materials, buildings and native
generators. The [proposed MCP interfaces](DESIGN_MCP.md) are examples for
[stage 2](DEV_PLAN.md#stage-2-agent-assisted-level-design). They are not
available in the current server.

## Project history

The following reports refer to specific earlier revisions. Use the current
guides above for setup, supported behavior and artifact verification.

- [Integration audit at `12cb93c`](AUDIT_2026-12-24.md) and
  [subsequent verification](HANDOFF.md#offline-evidence)
- [Initial implementation plan](IMPLEMENTATION_PLAN.md) and
  [early design decisions](PROMPT_REVIEW.md)
- [Checkpoint A](CHECKPOINT_A.md), [Checkpoint B](CHECKPOINT_B.md),
  [Checkpoint C](CHECKPOINT_C.md) and [review corrections](REVIEW_FIXES.md)
- [Upstream reference audit](REFERENCE_AUDIT.md) and
  [attribution](../NOTICE.md)

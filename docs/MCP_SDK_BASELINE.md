# MCP SDK baseline

Checked against official release metadata on 2026-09-05:

- official package: `mcp`;
- stable version: `2.1.1`, released 2026-08-25;
- Git tag/commit: `v2.1.1` /
  `0921d94a74db900dccd2d534842aa7b6160542d2`;
- wheel SHA-256:
  `1c6c31c5d6471c58db76af3af8af67f46d11d01f0a59077d0a308cbdb3d3e915`;
- sdist SHA-256:
  `50b7ba1ebbe117008ea7bdd288234043e69c20b403d6851d19661e6d431a75ef`.

Primary sources: [release](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.1.1),
[PyPI metadata](https://pypi.org/project/mcp/2.1.1/), and
[SDK documentation](https://py.sdk.modelcontextprotocol.io/).

Plain `mcp`, not the `mcp[cli]` extra, is used. The extra would add development
CLI dependencies and its Inspector workflow uses `npx`; neither is required by
this server. Direct Pydantic use is declared and pinned separately. The full
transitive graph is fixed in `uv.lock`.

The [STDIO contract tests](../tests/test_stdio_blackbox.py) cover two MCP
lifecycles with the pinned SDK. Protocol revision 2026-07-28 uses
`server/discover` and per-request metadata. The 2025-11-25 compatibility
tests use the legacy `initialize` handshake.

The locked dependency tree includes HTTP and OAuth packages brought in
by the SDK. The [server entry point](../src/enfusion_mcp/cli.py) uses STDIO
only. No HTTP service is started.

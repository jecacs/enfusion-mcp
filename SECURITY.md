# Security policy

Enfusion MCP is an alpha project. Fixes target the current development
line on `main`. There are no separately maintained release branches.

## Reporting a concern

Please use **Security → Report a vulnerability** on
[the repository's Security page](https://github.com/jecacs/enfusion-mcp/security)
if that option is available. If it is unavailable and you have no private
contact with the maintainer, open a public issue requesting a private
reporting channel. Leave the technical details out of the public issue.

In private, include the affected commit or package version, platform,
affected component, expected behavior and observed impact. Describe whether
the issue affected a test fixture or a real editor session. A small synthetic
example is preferable to a copy of a project.

Do not upload credentials, personal paths, real map data, ledger databases,
operation IDs, raw NET API traffic or unredacted logs. Preserve the original
state locally if an editor operation has an uncertain outcome. See
[local inspection and recovery](docs/MAINTENANCE.md).

## Operating boundaries

- Run the server and Workbench on a trusted Linux machine. The MCP server
  connects to Workbench at `127.0.0.1:5775`. This setting does not restrict
  where Workbench listens. A Proton session showed a listener on
  `0.0.0.0:5775`. Keep access local and disable NET API when unused.
  The client identifier is diagnostic metadata and provides no authentication.
- Use matching Python and Enforce builds. Back up shared state before an
  upgrade and keep every cooperating client on the same local state directory.
- Keep the default creation gate closed. A verified catalog and a qualified
  bridge are prerequisites for any live write. Review the exact plan before
  application and save manually.

Read the [safe mode contract](docs/SECURITY_SAFE_MODE.md) and
[threat model](docs/THREAT_MODEL.md) for the controls and their limits.

## Repository checks

The [Security workflow](.github/workflows/security.yml) runs on pushes and
pull requests to `main`, weekly and on manual dispatch. Jobs use a read-only
repository token. The workflow does not contact Workbench or publish a package.

- **Dependency integrity** checks Python dependency sources, version pins
  and artifact SHA-256 metadata, then verifies that `uv.lock` matches
  `pyproject.toml`. Linux CI installs third-party wheels from the committed
  lock without a build cache, then builds this project offline with those
  dependencies.
- **Pull request review** compares the proposed lock to the base revision.
  It summarizes added and removed pins and rejects changed digests for a
  previously recorded artifact at the same package version and URL.
- **OpenSSF Scorecard** runs selected file-based checks on the checkout.
  Binary artifacts, dependency pinning, the security policy and workflow
  token permissions must score 10. License and dependency update automation
  are informational. Results appear in the GitHub Actions job summary.

[Dependabot](.github/dependabot.yml) checks uv dependencies and GitHub
Actions every Monday at 04:00 and 04:30 UTC respectively. Minor and patch
updates are grouped by ecosystem. Major updates are proposed separately.
Review these pull requests manually. No workflow automatically merges them.

Run the dependency policy locally from the repository root with Python 3.11
or newer and uv.

```sh
python3 -I tools/check_dependencies.py
uv lock --check --offline
```

These checks cover dependency provenance, artifact pins and repository
policy. They do not analyze source code for vulnerabilities, match packages
against advisory databases or verify the behavior of a live Workbench build.

# Vegetation catalog and bridge artifacts

Run the offline build tool from the repository root with its development
environment. It reads the three staged handlers and produces a matched Python
source package and Enforce source tree in a separate directory. The checked-in
[default manifest](../tools/vegetation_catalog.json) has no verified resources.

| Profile | Manifest | Create capability |
| --- | --- | --- |
| `read-only` | Empty default, `enfusion-mcp-bridge-v2-read-only` | Closed in Python and Enforce |
| `planning` | Reviewed Workbench resources and their tested compatibility | Closed in Python and Enforce |
| `write` | The same reviewed manifest used for the planning build | Enabled in the generated candidate only |

Candidate build IDs identify the profile, catalog and exact bridge templates.
The ordered entries, labels, provenance and tested Tools/addon compatibility
contribute to the catalog hash. Planning and write builds using the same
manifest share membership and catalog hash and have distinct build IDs. Make a
fresh plan with the write build before seeking approval for a live apply. Follow
the [installation and live approval procedure](BRIDGE_INSTALLATION_PLAN.md#requirements-before-live-planapply).

## Prepare reviewed evidence

For each exact resource in a candidate manifest, verify its entity-prefab type
and exact resource name in the approved Workbench Tools and addon revision.
In `provenance`, identify the resource's source and the retained observation
that establishes the resource name, type and suitability. Provide the tested
Tools build, addon ID, addon version, and a reference to the compatibility
evidence. The generator validates the manifest structure and exact `.et`
resource syntax. Resource loading and compatibility evidence come from the
separately approved Workbench qualification.

The schema example below uses synthetic data. Fixture evidence is accepted by
the private test renderer and rejected by the build command. Keep the actual
reviewed manifest and evidence in the designated review location.

```json
{
  "schema_version": 1,
  "version": "synthetic-example-v1",
  "compatibility": {
    "tools_build": "synthetic-tools",
    "addon_id": "synthetic-addon",
    "addon_version": "1",
    "evidence_reference": "synthetic/tools-addon-check",
    "evidence_source": "fixture"
  },
  "entries": [
    {
      "resource_name": "{0000000000000001}Prefabs/Synthetic/Example.et",
      "resource_type": "entity_prefab",
      "label": "Synthetic shrub",
      "provenance": "synthetic/resource-inspection",
      "provenance_source": "fixture"
    }
  ]
}
```

Real candidate manifests require `evidence_source` and every
`provenance_source` to be `workbench`. Preserve the exact case and full
resource identifier recorded in the evidence. Set the catalog version in the
manifest and use that reviewed file for both candidate profiles.

## Generate and check

Verify the checked-in read-only metadata and handlers or generate a separate
read-only source bundle into a fresh output directory.

```sh
.venv/bin/python -m tools.build_catalog --check
.venv/bin/python -m tools.build_catalog --output build/catalog-read-only
.venv/bin/python -m tools.build_catalog --output build/catalog-read-only --check
```

With a reviewed manifest, build the selected candidate profile into a fresh
directory under `build/` or outside the repository checkout. Run one command
for each candidate needed for its approved qualification stage.

```sh
.venv/bin/python -m tools.build_catalog --profile planning \
  --manifest "$REVIEWED_CATALOG_MANIFEST" --output build/catalog-planning
.venv/bin/python -m tools.build_catalog --profile planning \
  --manifest "$REVIEWED_CATALOG_MANIFEST" --output build/catalog-planning --check

.venv/bin/python -m tools.build_catalog --profile write \
  --manifest "$REVIEWED_CATALOG_MANIFEST" --output build/catalog-write
.venv/bin/python -m tools.build_catalog --profile write \
  --manifest "$REVIEWED_CATALOG_MANIFEST" --output build/catalog-write --check
```

`artifact.json` lists the build ID, protocol, catalog version and hash,
compiled create capability and SHA-256 for each staged file, including the
three handlers and the Python package source. Review that file with the exact
sources. Environment and request payloads have no effect on the compiled
capability. For the selected bundle, package the Python source with the
existing frozen build tools and keep the output directory separate from the
checked source bundle. Use separate package outputs for the different
profiles because they share the project version.

When a reviewed change updates the checked-in bridge templates, regenerate
the read-only bundle and update the checked-in `_catalog_metadata.py` from
that bundle. Run the default `--check` again. It compares all three handler
hashes and the generated metadata, including the closed create capability.

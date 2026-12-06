# Release Artifact Manifest

Loop 113 adds a dependency-free provenance manifest for the distributed
`skill2workflow` wheel. The manifest is a public companion file that lets a
user verify the downloaded archive and inspect its exact member set without
installing the package or trusting a source checkout.

## Generate

The package qualification generates the manifest automatically under its
work directory:

```bash
python3 scripts/package_smoke.py \
  --work-dir /tmp/skill2workflow-package-smoke
```

For an already-built wheel, generate one directly:

```bash
python3 scripts/release_manifest.py \
  --wheel dist/skill2workflow-0.1.1-py3-none-any.whl \
  --output dist/skill2workflow-0.1.1-py3-none-any.manifest.json
```

The writer publishes the JSON file atomically and uses a public `0644` mode.
It never embeds absolute paths, source contents, credentials, workflow
payloads, or environment values.

## Check a downloaded wheel

Use a trusted copy of the verifier and keep the manifest you obtained from
a trusted release channel. Pass that manifest to `--verify`, not `--output`.
Use your actual download and manifest filenames:

```bash
python3 scripts/release_manifest.py \
  --wheel dist/skill2workflow-0.1.1-py3-none-any.whl \
  --verify dist/skill2workflow-0.1.1-py3-none-any.manifest.json
```

Exit 0 with `"status": "verified"` means the wheel matches the entire
receipt, including its original filename, archive hash, distribution metadata,
and every ordered file entry. Verification checks the filename, size and
SHA-256 before inspecting any ZIP members. JSON indentation and object-key order need
not match. A mismatch or invalid receipt exits 1 without writing either
file. Use a regular UTF-8 JSON receipt up to 8 MiB with no duplicate keys.
Generating a new receipt from the same download does not establish trust. Use the trusted verifier from the corresponding release when asset inventories differ.

## Contract

The manifest uses schema
`skill2workflow-release-artifact-manifest-0.1.0` and contains:

- the wheel basename, byte length, and SHA-256 digest;
- the fixed distribution name/version, Python requirement, license expression,
  runtime dependency list, and wheel tags; and
- a lexicographically sorted list of every non-directory wheel member with its
  byte length and SHA-256 digest.

The generator rejects traversal or duplicate member names, symlinks and
private/state-like paths, unexpected top-level trees, mismatched `dist-info`
identity, and runtime dependencies outside the locked dependency contract. Historical dependency-free wheels
retain their original empty dependency inventory.

Historical wheels need their own complete data inventory, not the current
editor assets. For example, a wheel built before the JSON reader may contain
`editor-helper.js` alone; no known layout added `editor-json.js` first.
The retry Skill and its two generated workflow fixtures arrived together.
Only recorded layouts are recognized, not arbitrary subsets. A wheel from
before packaged data existed can still have no data area.

Qualifying a **new build** additionally requires the latest inventory and
compares every declared data asset and Python module with the checkout.
Passing `--verify` against an old receipt is not a current release pass.

## Verification boundary

A user can hash the downloaded wheel with any standard SHA-256 tool and compare
it to `artifact.sha256`, then inspect or independently hash the listed members.
The manifest is integrity evidence, not a digital signature, trusted key
attestation, SBOM, reproducible-build proof, or package-registry publication.
The separately generated SPDX inventory is documented in
[`release-artifact-sbom.md`](release-artifact-sbom.md); signing, provenance,
and registry publication still require their own release process.

The focused repository checks are:

```bash
PYTHONPATH=src python3 -m unittest tests.test_release_manifest -v
python3 scripts/package_smoke.py --work-dir /tmp/skill2workflow-package-smoke
```

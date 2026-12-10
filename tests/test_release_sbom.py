import hashlib
import zipfile
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.wheel_source_fixtures import assert_public_receipt, write_release_test_wheel
from scripts.release_sbom import (
    SBOM_SCHEMA_VERSION,
    SPDX_VERSION,
    build_release_sbom,
    build_runtime_sbom,
    write_release_sbom,
)


write_sbom_wheel = partial(write_release_test_wheel, wheel_record=False, extra={"skill2workflow/cli.py": "def main(): pass\n"})


class ReleaseSbomTests(TestCase):
    def test_sbom_is_spdx_23_and_matches_the_qualified_wheel(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheel = root / "skill2workflow-0.1.0-py3-none-any.whl"
            write_sbom_wheel(wheel)

            sbom = build_release_sbom(wheel)
            self.assertEqual(sbom["spdxVersion"], SPDX_VERSION)
            self.assertEqual(sbom["SPDXID"], "SPDXRef-DOCUMENT")
            self.assertEqual(sbom["dataLicense"], "CC0-1.0")
            self.assertEqual(sbom["name"], "skill2workflow-0.1.0")
            self.assertRegex(
                sbom["creationInfo"]["created"],
                r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$",
            )
            self.assertEqual(
                sbom["creationInfo"]["creators"],
                [f"Tool: {SBOM_SCHEMA_VERSION}"],
            )
            self.assertIn("wheel-sha256=", sbom["documentComment"])
            package = sbom["packages"][0]
            self.assertEqual(package["SPDXID"], "SPDXRef-Package-skill2workflow")
            self.assertEqual(package["licenseDeclared"], "Apache-2.0")
            self.assertEqual(package["externalRefs"][0]["referenceType"], "purl")
            self.assertEqual(len(sbom["files"]), 3)
            self.assertEqual(len(sbom["relationships"]), len(sbom["files"]))

            expected_hashes = {}
            with zipfile.ZipFile(wheel) as archive:
                for name in archive.namelist():
                    if not name.endswith("/"):
                        expected_hashes[name] = hashlib.sha256(
                            archive.read(name)
                        ).hexdigest()
            self.assertEqual(
                {entry["fileName"]: entry["checksums"][0]["checksumValue"] for entry in sbom["files"]},
                expected_hashes,
            )
            self.assertTrue(
                all(entry["SPDXID"].startswith("SPDXRef-File-") for entry in sbom["files"])
            )
            self.assertTrue(all(not Path(entry["fileName"]).is_absolute() for entry in sbom["files"]))
            self.assertTrue(
                all(
                    relationship["spdxElementId"] == package["SPDXID"]
                    for relationship in sbom["relationships"]
                )
            )

    def test_sbom_write_is_atomic_and_publicly_readable(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheel = root / "skill2workflow-0.1.0-py3-none-any.whl"
            output = root / "nested" / "release-artifact-sbom.json"
            write_sbom_wheel(wheel)

            sbom = build_release_sbom(wheel)
            assert_public_receipt(self, output, sbom, write_release_sbom)

    def test_runtime_cyclonedx_covers_exact_installed_default_wheels(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            items = []
            for name in ("skill2workflow", "pydantic_core"):
                wheel = root / f"{name}-1-py3-none-any.whl"
                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr(f"{name}-1.dist-info/METADATA", f"Name: {name}\nLicense-Expression: MIT\n")
                items.append({"metadata": {"name": name, "version": "1", "license_expression": "MIT"},
                              "download_info": {"archive_info": {"hashes": {
                                  "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest()
                              }}}})
            bom = build_runtime_sbom(root, {"install": items})
            self.assertEqual(bom["bomFormat"], "CycloneDX")
            self.assertEqual(bom["metadata"]["component"]["name"], "skill2workflow")
            self.assertEqual(bom["components"][0]["purl"], "pkg:pypi/pydantic-core@1")
            self.assertEqual(build_runtime_sbom(root, {"install": list(reversed(items))}), bom)
            archives = [item["download_info"]["archive_info"] for item in items]
            for item, archive in zip(items, archives, strict=True):
                archive["hash"] = "sha256=" + archive.pop("hashes")["sha256"]
                del item["metadata"]["license_expression"]
            self.assertEqual(build_runtime_sbom(root, {"install": items}), bom)
            digest = archives[0].pop("hash").partition("=")[2]
            for invalid in (None, digest, "sha512=" + digest, "sha256=" + "0" * 64):
                if invalid:
                    archives[0]["hash"] = invalid
                with self.assertRaisesRegex(ValueError, "digest"):
                    build_runtime_sbom(root, {"install": items})
            archives[0]["hash"] = "sha256=" + digest
            with self.assertRaisesRegex(ValueError, "inventory"):
                build_runtime_sbom(root, {"install": items[:1]})
            wheel.write_bytes(b"changed after installation")
            with self.assertRaisesRegex(ValueError, "digest"):
                build_runtime_sbom(root, {"install": items})

    def test_sbom_reuses_manifest_safety_boundary(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            wheel = root / "dependency.whl"
            write_sbom_wheel(wheel, metadata_extra="Requires-Dist: unexpected\n")

            with self.assertRaisesRegex(RuntimeError, "runtime dependencies"):
                build_release_sbom(wheel)

            proprietary = root / "proprietary.whl"
            write_sbom_wheel(proprietary, license_expression="Proprietary")
            with self.assertRaisesRegex(RuntimeError, "license expression"):
                build_release_sbom(proprietary)

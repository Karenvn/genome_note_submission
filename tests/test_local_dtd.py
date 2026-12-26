from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from tests.test_batch_workflow import batch

loader = SourceFileLoader("gn_setup_dtd", str(batch.REPO_ROOT / "bin/gn-setup-dtd"))
setup_tool = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(setup_tool)


@unittest.skipUnless(shutil.which("xmllint"), "Local DTD tests require xmllint")
class LocalDtdTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="local DTD test ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        client = self.root / "client clone"
        self.schema = client / "jats/src/niso-jats/publishing/1.2"
        self.schema.mkdir(parents=True)
        self.config = {"validation": {"jats4r_directory": str(client), "timeout_seconds": 5}}
        # A separate entity file proves that the complete local module chain is
        # loaded. The real published JATS bundle is exercised separately below.
        (self.schema / "JATS-journalpublishing1.dtd").write_text(
            '<!ENTITY % model SYSTEM "article-model.ent">\n%model;\n'
        )
        (self.schema / "article-model.ent").write_text(
            '<!ELEMENT article (front)>\n<!ELEMENT front EMPTY>\n'
        )
        namespace = "urn:oasis:names:tc:entity:xmlns:xml:catalog"
        catalog = ET.Element(f"{{{namespace}}}catalog", prefer="public")
        ET.SubElement(catalog, f"{{{namespace}}}public", publicId=batch.JATS_DTD_PUBLIC_ID,
                      uri="JATS-journalpublishing1.dtd")
        ET.ElementTree(catalog).write(self.schema / "gn-catalog.xml", encoding="utf-8")
        self.write_manifest()
        self.xml = self.root / "article.xml"
        self.report = self.root / "dtd-validation.json"

    def write_manifest(self):
        manifest = {"jats_version": "1.2", "files": {
            path.name: batch.sha256_file(path)
            for path in self.schema.iterdir() if path.name != "gn-dtd-manifest.json"
        }}
        (self.schema / "gn-dtd-manifest.json").write_text(json.dumps(manifest))

    def write_xml(self, body="<article><front/></article>", system=None):
        system = system or sorted(batch.JATS_DTD_SYSTEM_IDS)[0]
        self.xml.write_text(
            f'<?xml version="1.0"?>\n<!DOCTYPE article PUBLIC '
            f'"{batch.JATS_DTD_PUBLIC_ID}" "{system}">\n{body}\n'
        )

    def validate(self):
        return batch.validate_dtd(self.xml, self.config, self.report)

    def test_standalone_setup_installs_reuses_and_repairs_the_bundle(self):
        target = self.root / "standalone schema"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            for name in (batch.JATS_DTD_FILENAME, "article-model.ent"):
                bundle.write(self.schema / name, f"JATS-Publishing-1-2-MathML2-DTD/{name}")
        data = archive.getvalue()
        checksum = setup_tool.digest(data)
        responses = [io.BytesIO(data), io.BytesIO(data)]
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "xmllint").symlink_to(shutil.which("xmllint"))
        with (
            patch.dict(os.environ, {"PATH": str(tools)}),
            patch.object(setup_tool, "DTD_SHA256", checksum),
            patch.object(setup_tool, "urlopen", side_effect=responses) as download,
            redirect_stdout(io.StringIO()),
        ):
            setup_tool.setup(target)
            setup_tool.setup(target)
            download.assert_called_once()
            self.assertEqual(download.call_args.args[0].full_url, setup_tool.DTD_URL)
            (target / "article-model.ent").write_text("damaged")
            (target / "unrelated.txt").write_text("keep")
            setup_tool.setup(target)
            self.assertEqual(download.call_count, 2)
        self.assertEqual((target / "unrelated.txt").read_text(), "keep")
        self.write_xml()
        config = {"validation": {"dtd_directory": str(target)}}
        report = batch.validate_dtd(self.xml, config, self.report)
        self.assertTrue(report["passed"])
        self.assertEqual(report["schema_provenance"]["archive_sha256"], checksum)

    def test_setup_rejects_a_bad_download_before_installing_files(self):
        target = self.root / "new installation"
        with (
            patch.object(setup_tool, "urlopen", return_value=io.BytesIO(b"bad archive")),
            redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "archive checksum"),
        ):
            setup_tool.setup(target)
        self.assertFalse(target.exists())

    def test_upgrade_uses_installed_legacy_schema_until_standalone_setup(self):
        root = self.root.resolve()
        standalone = root / ".deps/jats-publishing-1.2"
        legacy = root / ".deps/jats4r-validator/jats/src/niso-jats/publishing/1.2"
        legacy.parent.mkdir(parents=True)
        self.schema.rename(legacy)
        config = {"validation": {}}
        old_config = {"validation": {"jats4r_directory": ".deps/jats4r-validator"}}
        with patch.object(batch, "REPO_ROOT", root):
            self.assertEqual(batch.local_dtd_resources(config)[0], legacy)
            self.assertEqual(batch.local_dtd_resources(old_config)[0], legacy)
            self.assertEqual(batch.dtd_directory(old_config, for_install=True), standalone)
            standalone.mkdir()
            self.assertEqual(batch.dtd_directory(config), standalone)
            self.assertEqual(batch.dtd_directory(old_config), standalone)
            custom = {"validation": {"dtd_directory": "custom schema", "jats4r_directory": "old"}}
            self.assertEqual(batch.dtd_directory(custom), root / "custom schema")

    def test_valid_article_resolves_local_dtd_and_entities_without_upload(self):
        for system in sorted(batch.JATS_DTD_SYSTEM_IDS):
            with self.subTest(system=system):
                self.write_xml(system=system)
                with patch.object(batch, "post_file", side_effect=AssertionError("No uploads")):
                    report = self.validate()
                self.assertTrue(report["passed"])
                self.assertEqual(report["mode"], "local")
                self.assertEqual(report["exit_code"], 0)
                self.assertEqual(report["errors"], [])
                self.assertEqual(report["diagnostics"], "")
                self.assertEqual(report["xml_sha256"], batch.sha256_file(self.xml))

    def test_invalid_article_is_blocked_with_saved_diagnostics(self):
        self.write_xml("<article><unknown/></article>")
        with self.assertRaisesRegex(batch.WorkflowError, "Local JATS DTD validation failed"):
            self.validate()
        report = json.loads(self.report.read_text())
        self.assertFalse(report["passed"])
        self.assertNotEqual(report["exit_code"], 0)
        self.assertIn("unknown", report["diagnostics"])

    def test_malformed_xml_is_blocked(self):
        self.write_xml("<article><front></article>")
        with self.assertRaisesRegex(batch.WorkflowError, "Local JATS DTD validation failed"):
            self.validate()
        self.assertFalse(json.loads(self.report.read_text())["passed"])

    def test_missing_or_commented_out_doctype_is_blocked(self):
        self.write_xml()
        declaration = self.xml.read_text().splitlines()[1]
        self.xml.write_text(f"<!-- {declaration} -->\n<article><front/></article>")
        with self.assertRaisesRegex(batch.WorkflowError, "requires a DOCTYPE"):
            self.validate()
        self.assertFalse(json.loads(self.report.read_text())["passed"])

    def test_other_versions_and_external_addresses_are_blocked(self):
        self.write_xml()
        original = self.xml.read_text()
        for value in (original.replace("v1.2 20190208", "v1.1 20151215"),
                      original.replace("jats.nlm.nih.gov", "example.invalid")):
            with self.subTest(xml=value):
                self.xml.write_text(value)
                with self.assertRaisesRegex(batch.WorkflowError, "Unsupported DOCTYPE"):
                    self.validate()

    def test_internal_subset_cannot_override_the_schema(self):
        self.write_xml()
        self.xml.write_text(self.xml.read_text().replace(
            '">\n<article>', '" [<!ENTITY local "example">]>\n<article>'
        ))
        with self.assertRaisesRegex(batch.WorkflowError, "Internal DTD subsets"):
            self.validate()

    def test_missing_schema_and_modified_module_require_setup(self):
        (self.schema / "article-model.ent").write_text("changed")
        with self.assertRaisesRegex(batch.WorkflowError, "checksum mismatch.*gn-setup-dtd"):
            batch.local_dtd_resources(self.config)
        (self.schema / "article-model.ent").unlink()
        with self.assertRaisesRegex(batch.WorkflowError, "gn-setup-dtd"):
            batch.local_dtd_resources(self.config)

    def test_missing_xmllint_is_actionable(self):
        with patch.object(batch.shutil, "which", return_value=None):
            with self.assertRaisesRegex(batch.WorkflowError, "requires xmllint"):
                batch.local_dtd_resources(self.config)

    def test_timeout_does_not_pass_validation(self):
        self.write_xml()
        with patch.object(batch.subprocess, "run", side_effect=subprocess.TimeoutExpired("xmllint", 5)):
            with self.assertRaisesRegex(batch.WorkflowError, "Local JATS DTD validation failed"):
                self.validate()
        self.assertFalse(json.loads(self.report.read_text())["passed"])


class PublishedJatsDtdTests(unittest.TestCase):
    def test_published_jats_12_bundle_accepts_existing_genome_note_fixture(self):
        config = batch.load_config(batch.DEFAULT_CONFIG)
        try:
            batch.local_dtd_resources(config)
        except batch.WorkflowError as exc:
            self.skipTest(f"Run bin/gn-setup-dtd for the published JATS integration test: {exc}")
        fixture = batch.REPO_ROOT / "tests/fixtures/wellcome-genome-notes/minimal-valid.xml"
        with tempfile.TemporaryDirectory() as directory:
            report = batch.validate_dtd(fixture, config, Path(directory) / "report.json")
        self.assertTrue(report["passed"])
        self.assertEqual(report["schema_provenance"]["jats_version"], "1.2")


if __name__ == "__main__":
    unittest.main()

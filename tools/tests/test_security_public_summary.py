"""Publication is a separate, strictly bounded observation; never authorize a release from it."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import security_public_summary as public
from tools import security_package_attestation as package


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.rows = [{"scanner": x, "status": "pass", "findings": 0, "private": "PRIVATE-FIXTURE"}
                     for x in sorted(public.SCANNERS["secrets"])]

    def write(self, kind, data):
        path = self.root / "security-reports" / public.REPORTS[kind]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf8")
        return path

    def make(self, kind="secrets", subject="repository", outcome="success"):
        return public.receipt(self.root, kind, subject, outcome, "a"*40, "b"*40, "12", "1")

    def test_success_uses_one_exclusive_file_and_drops_private_fields(self):
        self.write("secrets", {"results": self.rows, "path": "PRIVATE-FIXTURE"})
        doc = self.make()
        public.publish(self.root, doc)
        files = list((self.root / "trip-public-security-summary").iterdir())
        self.assertEqual([p.name for p in files], ["summary.json"])
        self.assertNotIn("PRIVATE-FIXTURE", files[0].read_text())
        self.assertFalse(doc["promotionAllowed"])
        with self.assertRaises(FileExistsError):
            public.publish(self.root, doc)

    def test_success_rejects_missing_incomplete_or_blocked_scan(self):
        with self.assertRaises(ValueError):
            self.make()
        for rows in (self.rows[:1], self.rows[:1]*2, [dict(self.rows[0], status="blocked_findings"), self.rows[1]]):
            self.write("secrets", {"results": rows})
            with self.assertRaises(ValueError):
                self.make()

    def test_failed_unavailable_skipped_cancelled_are_not_success(self):
        self.assertEqual(self.make(outcome="failure")["measurement"], "not-available")
        self.assertEqual(self.make(outcome="skipped")["measurement"], "not-available")
        with self.assertRaises(ValueError):
            self.make(outcome="cancelled")
        self.write("secrets", {"status": "error", "message": "PRIVATE-FIXTURE"})
        failure = self.make(outcome="failure")
        self.assertEqual(failure["measurement"], "gate-error")
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(failure))

    def test_unknown_count_scanner_status_or_envelope_is_not_exportable(self):
        for key, value in (("findings", True), ("findings", -1), ("findings", "PRIVATE-FIXTURE"),
                           ("scanner", "PRIVATE-FIXTURE"), ("status", "PRIVATE-FIXTURE")):
            self.write("secrets", {"results": [dict(self.rows[0], **{key: value}), self.rows[1]]})
            with self.assertRaises(ValueError):
                self.make()
        self.write("secrets", {"results": self.rows})
        doc = self.make()
        for change in ({"raw": "PRIVATE-FIXTURE"}, {"promotionAllowed": True}, {"subject": "other"}, {"runId": -2}):
            with self.assertRaises(ValueError):
                public.validate_public(dict(doc, **change))
        doc["checks"][0]["counts"]["arbitrary"] = "PRIVATE-FIXTURE"
        with self.assertRaises(ValueError):
            public.validate_public(doc)

    def sarif(self, results=None, rules=None):
        return {"version":"2.1.0","runs":[{"tool":{"driver":{"name":"CodeQL","rules":rules or
                [{"id":"demo/a","shortDescription":{"text":"PRIVATE-FIXTURE"}},{"id":"demo/b"}]}},
                "results":[] if results is None else results}]}

    def test_analyzer_collection_is_stable_full_and_does_not_export_content(self):
        a={"ruleId":"demo/a","message":{"text":"PRIVATE-FIXTURE"}}
        b={"ruleId":"demo/b","codeFlows":[{"threadFlows":[{"locations":[{"x":1}]}]}]}
        data=self.sarif([a,b])
        proof=lambda v: public.analyzer_fingerprints(json.dumps(v).encode())
        first=proof(data)
        self.assertEqual((first["resultCount"],first["ruleCount"]),(2,2))
        self.assertNotIn("PRIVATE-FIXTURE",json.dumps(first))
        self.assertNotIn("demo/a",json.dumps(first))
        rules=data["runs"][0]["tool"]["driver"]["rules"]
        self.assertEqual(first,proof(self.sarif([b,a], list(reversed(rules)))))
        self.assertNotEqual(first["resultSetSha256"],proof(self.sarif([a,b,a]))["resultSetSha256"])
        self.assertNotEqual(first["resultSetSha256"],proof(self.sarif([dict(a,message={"text":"different"}),b]))["resultSetSha256"])
        self.assertNotEqual(first["resultSetSha256"],proof(self.sarif([a,dict(b,codeFlows=[])]))["resultSetSha256"])
        indexed=self.sarif([a,b])
        indexed["runs"][0]["artifacts"]=[{"location":{"uri":"PRIVATE-FIXTURE"}}]
        self.assertNotEqual(first["resultSetSha256"],proof(indexed)["resultSetSha256"])
        self.assertNotIn("PRIVATE-FIXTURE",json.dumps(proof(indexed)))
        indexed["runs"][0]["externalPropertyFileReferences"]={"results":[{"location":{"uri":"elsewhere"}}]}
        with self.assertRaises(ValueError):
            proof(indexed)
        changed=[dict(rules[0], shortDescription={"text":"changed"}),rules[1]]
        self.assertNotEqual(first["ruleSetSha256"],proof(self.sarif([a,b],changed))["ruleSetSha256"])
        empty=proof(self.sarif())
        self.assertEqual(empty["resultCount"],0)
        self.assertEqual(empty["resultSetSha256"],public.hex_digest(b"[]"))
        for bad in (dict(empty,resultCount=1),dict(first,resultCount=0),dict(first,raw="PRIVATE-FIXTURE")):
            with self.assertRaises(ValueError):
                public.validate_fingerprints(bad)
        for bad in (self.sarif([dict(a,ruleIndex=1)]),self.sarif([a],rules=[rules[0],rules[0]]),{"runs":[]}):
            with self.assertRaises((ValueError,RuntimeError)):
                proof(bad)

    def test_successful_codeql_cannot_hide_missing_or_mismatched_analyzer_data(self):
        p=self.write("codeql",{"results":[{"scanner":"codeql-policy","status":"pass","all_findings":1}]})
        with self.assertRaises(ValueError):
            self.make("codeql","java-kotlin")
        (p.parent/"java.sarif").write_text(json.dumps(self.sarif()))
        with self.assertRaises(ValueError):
            self.make("codeql","java-kotlin")

    def test_only_sarif_digest_survives(self):
        p = self.write("codeql", {"results": [{"scanner":"codeql-policy", "status":"pass", "all_findings":0}]})
        raw=json.dumps(self.sarif()).encode()
        (p.parent / "java.sarif").write_bytes(raw)
        (p.parent / "extra-rootfs.tar").write_bytes(b"PRIVATE-FIXTURE")
        doc = self.make("codeql", "java-kotlin")
        self.assertEqual(doc["analyzerOutputSha256"], public.hex_digest(raw))
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(doc))

    def test_input_cannot_be_oversized_or_a_link(self):
        p = self.write("secrets", {"results": self.rows})
        with self.assertRaises(ValueError):
            public.checked_file(self.root, p.relative_to(self.root), 3)
        with mock.patch.object(Path, "is_symlink", return_value=True):
            with self.assertRaises(ValueError):
                self.make()

    def test_workflow_never_uploads_raw_report_directory_even_on_cancellation(self):
        workflow = (Path(__file__).resolve().parents[2] / ".github/workflows/security.yml").read_text(encoding="utf8")
        pieces = workflow.split("- uses: actions/upload-artifact@")[1:]
        self.assertEqual(len(pieces), 5)
        for piece in pieces:
            block = piece.split("\n\n", 1)[0]
            self.assertIn("!cancelled() && steps.public_summary.outcome == 'success'", block)
            self.assertIn("path: ${{ runner.temp }}/trip-public-security-summary/summary.json", block)
            self.assertNotIn("security-reports/", block)
            self.assertIn("if-no-files-found: error", block)
        self.assertEqual(workflow.count("id: public_summary"), 5)
        self.assertIn("upload: always", workflow)
        self.assertNotIn("continue-on-error:", workflow)


class DiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.env = {"GITHUB_REPOSITORY":package.REPO, "GITHUB_EVENT_NAME":"pull_request",
                    "GITHUB_REF":"refs/pull/14/merge", "BUILD_OUTCOME":"success", "GATE_OUTCOME":"failure"}
        self.image = "sha256:" + "a"*64

    def test_only_requested_failed_gate_build_pr_and_backend_scope(self):
        self.assertTrue(package.source_matches(self.env, package.BACKEND_TREE))
        for name in self.env:
            self.assertFalse(package.source_matches(dict(self.env, **{name: "other"}), package.BACKEND_TREE))
        self.assertFalse(package.source_matches(self.env, "0"*40))
        with mock.patch.object(package, "command", side_effect=AssertionError):
            self.assertIsNone(package.optional_package_metadata(Path("."), "a"*40, "reported"))

    def test_only_observed_gate_error_requests_diagnostic(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(package.os.environ, self.env, clear=True):
            root = Path(td)
            report = root / "security-reports/image/image-summary.json"
            report.parent.mkdir(parents=True)
            valid = "Distribution source binding changed: backend/tests/runtime/test_openssl_security_backport.py"
            for message in ("OTHER", valid + ".old", "Distribution source binding changed: another-source"):
                report.write_text(json.dumps({"error_type":"RuntimeError","message":message}))
                with mock.patch.object(package, "command", side_effect=[package.BACKEND_TREE]) as command:
                    self.assertIsNone(package.optional_package_metadata(root, "a"*40, "gate-error"))
                    self.assertEqual(command.call_count, 1)
            report.write_text(json.dumps({"error_type":"RuntimeError","message":valid}))
            class ImageProbeReached(Exception):
                pass
            with mock.patch.object(package, "command", side_effect=[package.BACKEND_TREE, ImageProbeReached]) as command:
                with self.assertRaises(ImageProbeReached):
                    package.optional_package_metadata(root, "a"*40, "gate-error")
                self.assertEqual(command.call_args.args[0][:3], ["docker", "image", "inspect"])

    def test_installed_packages_require_complete_file_evidence_and_removed_cli(self):
        files = {k: "b"*64 for k in package.FILES}
        self.assertEqual(package.checked_package({"files":files, "removedCliAbsent":True}), files)
        for change in ({"removedCliAbsent":False}, {"files":{}}, {"files":dict(files, crypto="PRIVATE-FIXTURE")},
                       {"files":dict(files, libcrypto="PRIVATE-FIXTURE")}):
            with self.assertRaises(ValueError):
                package.checked_package(dict({"files":files, "removedCliAbsent":True}, **change))

    def test_count_observation_rejects_partial_wrong_image_or_failed_scans(self):
        row = {"scanner":"grype-image", "image_id":self.image, "severity_scope":"all",
               "status":"blocked_findings", "all_findings":1}
        raw = {"source":{"type":"image", "target":{"userInput":self.image,"architecture":"amd64","os":"linux"}}, "matches":[{"artifact":{"name":"openssl","version":package.VERSION},
               "vulnerability":{"id":"EXAMPLE-ONLY"},"private":"PRIVATE-FIXTURE"}]}
        counts = package.scan_counts({"results":[row]}, raw, self.image)
        self.assertEqual(counts["allRawMatches"], 1)
        self.assertEqual(counts["threePackageRawMatches"]["openssl"], 1)
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(counts))
        for change in ({"all_findings":0}, {"image_id":"bad"}, {"status":"error"}, {"severity_scope":"partial"}):
            with self.assertRaises(ValueError):
                package.scan_counts({"results":[dict(row, **change)]}, raw, self.image)
        for source in ({"type":"other"}, {"type":"image","target":{"userInput":"other","architecture":"amd64","os":"linux"}}):
            with self.assertRaises(ValueError):
                package.scan_counts({"results":[row]}, dict(raw, source=source), self.image)

    def test_output_revalidates_counts_and_keeps_original_gate_failed(self):
        zero = {k:0 for k in package.PACKAGES}
        proof = {"promotionAllowed":False,"originalGate":"failed","scope":"unadjudicated-same-image-observation",
                 "imageId":self.image,"layerCount":12,"orderedLayerChainSha256":"a"*64,"backendTree":package.BACKEND_TREE,
                 "packageVersion":package.VERSION,"architecture":"amd64","removedCliAbsent":True,
                 "installedFileSha256":{k:"b"*64 for k in package.FILES},
                 "counts":{"allRawMatches":0,"threePackageRawMatches":zero,"vendorAdvisoryMatches":zero}}
        package.validate_diagnostic(proof)
        for change in ({"raw":"PRIVATE-FIXTURE"}, {"promotionAllowed":True}, {"originalGate":"passed"},
                       {"counts":dict(proof["counts"],vendorAdvisoryMatches=dict(zero,openssl=1))}):
            with self.assertRaises(ValueError):
                package.validate_diagnostic(dict(proof, **change))

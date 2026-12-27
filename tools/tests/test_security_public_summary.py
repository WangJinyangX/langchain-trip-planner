"""Publication is a separate, strictly bounded observation; never authorize a release from it."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import security_public_summary as public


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

    def test_review_log_is_limited_to_failed_manual_runs(self):
        report = self.write("codeql", {"results": [{"scanner": "codeql-policy", "status": "pass", "all_findings": 1}]})
        result = {"ruleId": "demo/a", "locations": [{"physicalLocation": {
            "artifactLocation": {"uri": "PRIVATE.java"}, "region": {"startLine": 1}}}]}
        (report.parent / "java.sarif").write_text(json.dumps(self.sarif([result])))
        for event, outcome in [("workflow_dispatch", "failure"), ("workflow_dispatch", "success"),
                               ("push", "failure"), ("pull_request", "failure")]:
            with self.subTest(event=event, outcome=outcome), mock.patch.dict(public.os.environ, {"GITHUB_EVENT_NAME": event}), \
                    mock.patch("builtins.print") as output:
                receipt = self.make("codeql", "java-kotlin", outcome)
                self.assertNotIn("PRIVATE", json.dumps(receipt))
                self.assertFalse(receipt["promotionAllowed"])
                if event == "workflow_dispatch" and outcome == "failure":
                    output.assert_called_once()
                    prefix, *values = output.call_args.args
                    self.assertEqual(prefix, "CodeQL review SHA256")
                    self.assertEqual(len(values), 3)
                    for value in values:
                        self.assertRegex(value, r"^[a-f0-9]{64}$")
                else:
                    output.assert_not_called()

    def test_review_hashes_bind_the_native_source_and_flow_without_exporting_content(self):
        location = {"physicalLocation": {"artifactLocation": {"uri": "src/PRIVATE.java"},
                                         "region": {"startLine": 7}}}
        point = {"location": {"message": {"text": "PRIVATE-FIXTURE"}}}
        result = {"ruleId": "demo/a", "locations": [location],
                  "codeFlows": [{"threadFlows": [{"locations": [point]}]}]}
        def measure():
            row, = public.review_fingerprints(json.dumps(self.sarif([result])).encode())
            for value in row:
                self.assertRegex(value, r"^[a-f0-9]{64}$")
            return row
        first = measure()
        point["location"]["message"]["text"] = "changed"
        second = measure()
        self.assertEqual(first[0], second[0])
        self.assertNotEqual(first[1], second[1])
        self.assertNotEqual(first[2], second[2])
        location["physicalLocation"]["region"]["startLine"] += 1
        self.assertNotEqual(second[0], measure()[0])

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


class ImageReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.report = self.root / "security-reports" / public.REPORTS["image"]
        self.report.parent.mkdir(parents=True)
        self.rev, self.tree = "a" * 40, "b" * 40

    def make(self, outcome):
        return public.receipt(self.root, "image", "agent", outcome, self.rev, self.tree, "12", "1")

    def test_failed_scan_preserves_blocking_count_and_excludes_match_details(self):
        row = {"scanner": "grype-image", "status": "blocked_findings", "all_findings": 4,
               "blocking_findings": 2, "matches": [{"detail": "PRIVATE-FIXTURE"}]}
        self.report.write_text(json.dumps({"results": [row]}), encoding="utf8")
        doc = self.make("failure")
        public.publish(self.root, doc)
        saved = json.loads((self.root / "trip-public-security-summary" / "summary.json").read_bytes())
        self.assertEqual(saved["checks"], [{"scanner": "grype-image", "status": "blocked_findings",
                                           "counts": {"all_findings": 4, "blocking_findings": 2}}])
        self.assertEqual(saved["gateOutcome"], "failure")
        self.assertFalse(saved["promotionAllowed"])
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(saved))

    def test_image_error_only_publishes_report_identity_not_internal_message(self):
        raw = b'{"status":"error","message":"PRIVATE-FIXTURE","unexpected":["private/path"]}'
        self.report.write_bytes(raw)
        doc = self.make("failure")
        self.assertEqual((doc["measurement"], doc["checks"], doc["summarySha256"]),
                         ("gate-error", [], public.hex_digest(raw)))
        self.assertNotIn("PRIVATE-FIXTURE", json.dumps(doc))
        self.assertNotIn("private/path", json.dumps(doc))

    def test_publishing_rejects_extra_diagnostic_envelopes_before_writing(self):
        self.report.write_text('{"status":"error","message":"synthetic"}', encoding="utf8")
        doc = self.make("failure")
        class NeverInspect(dict):
            def __iter__(self):
                raise AssertionError("nonpublic fields must be rejected before reading their payload")

        for field in ("packageDiagnostic", "manifestDiagnostic", "rawReport"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                public.publish(self.root, dict(doc, **{field: NeverInspect(private="PRIVATE-FIXTURE")}))
        self.assertFalse((self.root / "trip-public-security-summary").exists())

    def test_failed_agent_cli_only_reads_its_result_and_git_identity(self):
        self.report.write_text('{"status":"error","message":"PRIVATE-FIXTURE"}', encoding="utf8")
        fake_script = self.root / "tools" / "security_public_summary.py"
        git_cmds = [mock.call(["git", "rev-parse", "HEAD"], cwd=self.root, text=True),
                    mock.call(["git", "rev-parse", "HEAD^{tree}"], cwd=self.root, text=True)]
        env = {"GITHUB_SHA": self.rev, "GITHUB_RUN_ID": "12", "GITHUB_RUN_ATTEMPT": "1",
               "GATE_OUTCOME": "failure", "RUNNER_TEMP": str(self.root)}
        with mock.patch.object(public, "__file__", str(fake_script)), \
                mock.patch.object(public.sys, "argv", ["summary", "image", "agent"]), \
                mock.patch.dict(public.os.environ, env, clear=True), \
                mock.patch.object(public.subprocess, "check_output", side_effect=[self.rev, self.tree]) as run, \
                mock.patch.object(public.subprocess, "run", side_effect=AssertionError("unexpected process")) as external, \
                mock.patch.object(public, "checked_file", wraps=public.checked_file) as reads:
            public.main()
        self.assertEqual(run.call_args_list, git_cmds)
        external.assert_not_called()
        self.assertEqual([call.args[1] for call in reads.call_args_list],
                         ["security-reports/" + public.REPORTS["image"]])
        saved = json.loads((self.root / "trip-public-security-summary" / "summary.json").read_bytes())
        self.assertEqual((saved["gateOutcome"], saved["measurement"], saved["promotionAllowed"]),
                         ("failure", "gate-error", False))

    def test_cancelled_scan_neither_reads_reports_nor_writes_receipt(self):
        with mock.patch.object(public, "checked_file", side_effect=AssertionError) as reads:
            with self.assertRaises(ValueError):
                self.make("cancelled")
        reads.assert_not_called()
        self.assertFalse((self.root / "trip-public-security-summary").exists())

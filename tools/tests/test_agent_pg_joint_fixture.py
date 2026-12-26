"""Host-side rejection and verdict handling; the real readback runs only on hosted CI."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools.operations import agent_pg_joint_fixture as fixture


class JointControls(unittest.TestCase):
    def test_only_current_typed_trips_are_sent_to_the_index_probe(self):
        with self.assertRaises(RuntimeError):
            fixture.observe_history(self.fail, "db", [{"user_id": 1, "record_id": False, "version": 1}])
        row = {"user_id": 1, "record_id": 2, "version": 3}
        self.assertFalse(fixture.observe_history(lambda *args: "0", "db", [row]))
        self.assertTrue(fixture.observe_history(lambda *args: "3", "db", [row]))

    def test_readback_preserves_restore_mount_and_rejects_incomplete_verdicts(self):
        for verdict in ("passed", "skipped", "failure", "error", "missing", "interrupted", "pytest_failed"):
            with self.subTest(verdict=verdict), tempfile.TemporaryDirectory() as tmp:
                parent = Path(tmp).resolve()
                work = parent / "trip-joint-private-synthetic"
                for name in ("backup", "restored"):
                    (work / name).mkdir(parents=True)
                    (work / name / "marker").write_bytes(name.encode())
                spec = dict(source_nonce="a" * 12, target_nonce="b" * 12)

                def check(*cmd, env, **kwargs):
                    descriptor = Path(env["AGENT_DB_JOINT_TEST_DESCRIPTOR"])
                    self.assertEqual(json.loads(descriptor.read_bytes()), spec)
                    self.assertEqual((descriptor.parent / "restored/marker").read_bytes(), b"restored")
                    if verdict == "interrupted":
                        raise subprocess.TimeoutExpired("fixture", 1)
                    outcome = "" if verdict == "passed" else f"<{verdict}/>"
                    if verdict == "pytest_failed":
                        outcome = '<failure message="RuntimeError: Joint readback L234 (ValueError) at private"/>'
                    node = f'<testcase name="test_actual_disposable_joint_restore_readback">{outcome}</testcase>'
                    if verdict == "missing":
                        node = ""
                    cmd[cmd.index("--junitxml") + 1].write_text(f"<testsuite>{node}</testsuite>")

                    if verdict == "pytest_failed":
                        raise subprocess.CalledProcessError(1, cmd, output=b"private")

                with patch.object(fixture, "run", side_effect=check):
                    if verdict == "passed":
                        fixture.readback(parent, work, spec, {})
                    elif verdict == "pytest_failed":
                        receipt = {}
                        with self.assertRaises(subprocess.CalledProcessError):
                            fixture.readback(parent, work, spec, receipt)
                        self.assertEqual(receipt, {"readback_exit": 1, "readback_check": "L234_ValueError"})
                    else:
                        with self.assertRaises(subprocess.TimeoutExpired if verdict == "interrupted" else RuntimeError):
                            fixture.readback(parent, work, spec, {})
                for name in ("backup", "restored"):
                    self.assertEqual((work / name / "marker").read_bytes(), name.encode())

    def test_readback_diagnostics_disclose_only_a_known_type_and_source_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "verdict.xml"
            self.assertEqual(fixture.readback_failure(report), "missing_report")
            report.write_text("<broken")
            self.assertEqual(fixture.readback_failure(report), "invalid_report")
            for name, message, expected in (
                ("other", "private", "unexpected_cases"),
                ("test_actual_disposable_joint_restore_readback", "private", "unclassified_failure"),
                ("test_actual_disposable_joint_restore_readback",
                 "RuntimeError: Joint readback L342 (ValueError) at private", "L342_ValueError"),
                ("test_actual_disposable_joint_restore_readback",
                 "RuntimeError: Joint readback L342 (private) at private", "unclassified_failure"),
            ):
                report.write_text(f'<testsuite><testcase name="{name}"><failure message="{message}">'
                                  'private</failure></testcase></testsuite>')
                self.assertEqual(fixture.readback_failure(report), expected)

    def test_peer_requires_one_database_no_other_clients_and_stopped_writers(self):
        for defect in ("external", "port", "unexpected", "writer", "image", "bind", None):
            database = {"Image": "pg", "State": {"Running": True},
                        "HostConfig": {"PortBindings": {"5432/tcp": [{}]} if defect == "port" else {}},
                        "Mounts": [{"Type": "bind" if defect == "bind" else "volume",
                                    "Name": "vol", "Destination": "/var/lib/postgresql/data"}]}
            network = {"Id": "net", "Internal": defect != "external", "Containers": {"db": {}}}
            if defect == "unexpected":
                network["Containers"]["unknown"] = {}
            writer = {"State": {"Running": defect == "writer"}}
            with self.subTest(defect=defect), patch.object(fixture, "inspect", side_effect=[database, network, writer]):
                args = ("db", {"backend": "writer"}, "net", "other" if defect == "image" else "pg")
                if defect:
                    with self.assertRaises(RuntimeError):
                        fixture.peer(*args)
                else:
                    self.assertEqual(fixture.peer(*args)["network_members"], ["db"])


class RestoredChecks(unittest.TestCase):
    def setUp(self):
        self.dates = ["2031-01-03", "2031-01-09", "2031-01-15"]
        self.business = {"retained": {"user_id": 1, "record_id": 10, "version": 3},
                         "other_owner": {"user_id": 2, "record_id": 20, "version": 1},
                         "deleted": {"user_id": 1, "record_id": 30}, "document": {"document_id": 11}}

    def test_rejects_all_or_no_authorization_and_cross_owner(self):
        from tools.operations.joint_restored_agent import check_authority
        for invalid in (lambda rows, uid: rows, lambda rows, uid: [],
                        lambda rows, uid: [rows[0]], lambda rows, uid: [rows[1]]):
            with self.assertRaises(RuntimeError):
                check_authority(invalid, self.business)

    def test_rejects_deletion_leak_wrong_owner_and_unattributed_evidence(self):
        from unittest.mock import Mock
        from tools.operations.joint_restored_agent import check_retrieval
        rag = Mock(enabled=True)
        evidence = dict(chunk_id="submission:11:1:0", page=1, source="联合恢复验证",
                        source_tier="reviewed", content="出发前请核对景区官方公告。")
        a, b, deleted = self.dates
        for first, second, anonymous, citation in (
                ([a, deleted], [b], [], evidence), ([b], [a], [], evidence),
                ([a], [b], [a], evidence), ([], [b], [], evidence),
                ([a], [b], [], dict(evidence, chunk_id="submission:12:1:0")),
                ([a], [b], [], dict(evidence, source_tier="unreviewed")),
                ([a], [b], [], dict(evidence, page=2)), ([a], [b], [], dict(evidence, content="old"))):
            rag.retrieve.side_effect = [first, second, anonymous]
            rag.retrieve_research_evidence.return_value = [citation]
            with self.assertRaises(RuntimeError):
                check_retrieval(rag, self.business, self.dates)
        rag.retrieve.side_effect = [[a], [b], []]
        rag.retrieve_research_evidence.return_value = [evidence]
        check_retrieval(rag, self.business, self.dates)

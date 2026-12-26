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
        for verdict in ("passed", "skipped", "failure", "error", "missing", "interrupted"):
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
                    node = f'<testcase name="test_actual_disposable_joint_restore_readback">{outcome}</testcase>'
                    if verdict == "missing":
                        node = ""
                    cmd[cmd.index("--junitxml") + 1].write_text(f"<testsuite>{node}</testsuite>")

                with patch.object(fixture, "run", side_effect=check):
                    if verdict == "passed":
                        fixture.readback(parent, work, spec)
                    else:
                        with self.assertRaises(subprocess.TimeoutExpired if verdict == "interrupted" else RuntimeError):
                            fixture.readback(parent, work, spec)
                for name in ("backup", "restored"):
                    self.assertEqual((work / name / "marker").read_bytes(), name.encode())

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

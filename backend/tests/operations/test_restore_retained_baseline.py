"""Candidate checks retain every isolated clone; no Docker commands execute."""
import json
from pathlib import Path
import subprocess
import sys
import zlib

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))
import restore_java_backup as restore


def fixture(tmp_path, monkeypatch, failure=None):
    backup = tmp_path / "backup"
    (backup / "runtime").mkdir(parents=True)
    (backup / "database.dump").write_bytes(b"isolated-backup")
    expected = {"users": "1:user-row-hash", "flyway_schema_history": "1:migration-row-hash"}
    (backup / "database-summary.json").write_text(json.dumps(expected), encoding="utf-8")
    (backup / "database-columns.json").write_text(json.dumps({"users": ["id", "username"], "flyway_schema_history": ["installed_rank"]}), encoding="utf-8")
    (backup / "runtime/backend.json").write_text(json.dumps(["JWT_SECRET_KEY=private-test-secret-never-report", "DATASET_ID=isolated-test-dataset"]), encoding="utf-8")
    manifest = {"images": {"postgres": "sha256:baseline-pg", "backend": "sha256:baseline-backend"},
                "mounts": {name: {"archive": name+".tar"} for name in ("knowledge_uploads","chroma","agent-runtime")}}
    calls = []
    candidate_started = False
    monkeypatch.setattr(restore, "validate_manifest", lambda _: manifest)
    monkeypatch.setattr(restore, "extract_safe", lambda _archive, target: target.mkdir())
    monkeypatch.setattr(restore.time, "sleep", lambda _: None)
    monkeypatch.setattr(restore,"enroll_clone_dataset",lambda *_:{"dataset_id":"0123456789abcdef0123456789abcdef","production_guard_required":True,"database_identity_added":False})
    monkeypatch.setattr(restore,"run_clone_identity_guards",lambda *_:{"clone_files_and_markers_unchanged":True})
    def docker(*args, **_kwargs):
        calls.append(tuple(args))
        if args[0] == "rename" and failure == "rename":
            raise RuntimeError("rename failure")
        if args[:2] == ("image", "inspect"):
            return b'[{"Id":"sha256:candidate-pinned"}]'
        if args[:3] == ("network", "ls", "-q"):
            return b"existing-network"
        if args[:2] == ("network", "inspect"):
            return b'[{"IPAM":{"Config":[{"Subnet":"172.24.0.0/16"}]}}]'
        return b"isolated-resource"
    def command(args, **_kwargs):
        nonlocal candidate_started
        calls.append(tuple(args))
        if args[:3] == ["docker", "run", "-d"] and args[-1] == "candidate-image:local":
            assert _kwargs["env"]["APP_ENV"] == "production"
            assert _kwargs["env"]["DATASET_ENROLL_NEW"] == "false"
            assert _kwargs["env"]["DATASET_ID"] == "0123456789abcdef0123456789abcdef"
            candidate_started = True
            if failure == "creation":
                raise subprocess.CalledProcessError(1, args, stderr=b"private diagnostic")
        if candidate_started and "curl" in args and failure == "readiness":
            return subprocess.CompletedProcess(args, 1)
        return subprocess.CompletedProcess(args, 0, stdout=b"isolated-container")
    monkeypatch.setattr(restore, "docker", docker)
    monkeypatch.setattr(restore.subprocess, "run", command)
    def summary(_container, _database, columns=None):
        if columns is None:
            return expected
        return {"users": "1:changed-row" if failure == "rows" else expected["users"]}
    monkeypatch.setattr(restore, "database_summary", summary)
    history = [{"installed_rank": 1, "version": "1", "success": True}]
    def sql(_container, _database, query):
        if query.startswith("SELECT dataset_id"):
            return "0123456789abcdef0123456789abcdef"
        if query.startswith("SELECT version"):
            return "2"
        if "installed_rank<=" in query and failure == "history":
            return json.dumps([{**history[0], "version": "changed"}])
        return json.dumps(history)
    monkeypatch.setattr(restore, "sql", sql)
    return backup, tmp_path / "output", calls


def assert_no_cleanup(calls):
    forbidden = {"rm", "rmi", "prune", "down"}
    for command in calls:
        assert not forbidden.intersection(command)
        assert "--rm" not in command
    assert not any(command[:2] == ("network", "rm") for command in calls)


def test_candidate_upgrade_stops_renames_and_retains_baseline_without_removal(tmp_path, monkeypatch):
    backup, output, calls = fixture(tmp_path, monkeypatch)
    report = restore.restore_v2(backup, output, candidate_image="candidate-image:local")
    baseline = next(resource for resource in report["resources"] if resource["role"] == "baseline_backend")
    candidate = next(resource for resource in report["resources"] if resource["role"] == "candidate_backend")
    assert baseline["name"] != candidate["name"]
    assert baseline["state"] == "stopped" and baseline["created"] is True
    assert candidate["state"] == "running" and candidate["created"] is True
    assert ("stop", "--time", "30", baseline["original_name"]) in calls
    assert ("rename", baseline["original_name"], baseline["name"]) in calls
    assert report["containers"] == [report["resources"][0]["name"], baseline["name"], candidate["name"]]
    assert report["passed"] is True and report["automatic_cleanup"] is False
    assert report["network_created"] is True
    volume = next(resource for resource in report["resources"] if resource["role"] == "isolated_postgres_data")
    assert volume["created"] is True and volume["retained_on_stop"] is True
    assert report["resources"][0]["data_volume"] == volume["name"]
    assert ("volume", "create", "--label", "codex.task=trip-planner-final", volume["name"]) in calls
    assert any(f"type=volume,source={volume['name']},target=/var/lib/postgresql/data" in command for command in calls)
    assert not any("--tmpfs" in command for command in calls)
    assert report["rollback"]["old_image_on_upgraded_schema"] == "not_tested"
    assert report["rollback"]["data_rollback_verified"] is False
    assert report["dataset_identity_guards"]["flyway_history_unchanged"] is True
    assert_no_cleanup(calls)
    text = (output / "restore-report.json").read_text(encoding="utf-8")
    assert "private-test-secret-never-report" not in text
    assert json.loads(text) == report


@pytest.mark.parametrize("failure,stage", [
    ("creation", "start_candidate_backend"), ("readiness", "await_candidate_backend"),
    ("rows", "verify_candidate_original_data_and_migrations"), ("history", "verify_candidate_original_data_and_migrations")])
def test_failed_candidate_preserves_exact_old_new_and_network_report(tmp_path, monkeypatch, failure, stage):
    backup, output, calls = fixture(tmp_path, monkeypatch, failure)
    with pytest.raises(restore.RestoreVerificationFailure) as failed:
        restore.restore_v2(backup, output, candidate_image="candidate-image:local")
    report = failed.value.report
    assert report["stage"] == stage and report["passed"] is False
    assert report["network_created"] is True
    baseline = next(resource for resource in report["resources"] if resource["role"] == "baseline_backend")
    candidate = next(resource for resource in report["resources"] if resource["role"] == "candidate_backend")
    assert baseline["state"] == "stopped" and baseline["renamed"] is True
    assert candidate["creation_attempted"] is True
    assert baseline["name"] in report["containers"]
    assert report["automatic_cleanup"] is False
    assert json.loads((output / "restore-report.json").read_text(encoding="utf-8")) == report
    assert_no_cleanup(calls)


def test_rename_failure_keeps_stopped_original_and_does_not_start_candidate(tmp_path, monkeypatch):
    backup, output, calls = fixture(tmp_path, monkeypatch, "rename")
    with pytest.raises(restore.RestoreVerificationFailure) as failed:
        restore.restore_v2(backup, output, candidate_image="candidate-image:local")
    report = failed.value.report
    baseline = next(resource for resource in report["resources"] if resource["role"] == "baseline_backend")
    assert baseline["name"] == baseline["original_name"] and baseline["state"] == "stopped"
    assert baseline["rename_attempted"] is True
    assert not any(command[-1] == "candidate-image:local" for command in calls)
    assert_no_cleanup(calls)


def test_rejected_identity_startup_cannot_silently_advance_flyway(tmp_path, monkeypatch):
    backup, output, calls = fixture(tmp_path, monkeypatch)
    original_sql=restore.sql
    checks_done=False
    def guards(*_):
        nonlocal checks_done
        checks_done=True
        return {"clone_files_and_markers_unchanged":True}
    def sql(container,database,query):
        result=original_sql(container,database,query)
        if checks_done and query.startswith("SELECT json_agg"):
            return json.dumps(json.loads(result)+[{"installed_rank":2,"version":"2","success":True}])
        return result
    monkeypatch.setattr(restore,"run_clone_identity_guards",guards)
    monkeypatch.setattr(restore,"sql",sql)
    with pytest.raises(restore.RestoreVerificationFailure) as failed:
        restore.restore_v2(backup,output,candidate_image="candidate-image:local")
    assert failed.value.report["stage"]=="verify_production_identity_mismatch_guards"
    assert not any(command[-1]=="candidate-image:local" for command in calls)
    assert_no_cleanup(calls)


def test_overlapping_subnet_is_reported_before_creating_docker_resources(tmp_path, monkeypatch):
    backup, output, calls = fixture(tmp_path, monkeypatch)
    with pytest.raises(restore.RestoreVerificationFailure) as failed:
        restore.restore_v2(backup, output, candidate_image="candidate-image:local", network_subnet="172.24.9.0/24")
    report = failed.value.report
    assert report["stage"] == "validate_network_subnet"
    assert report["containers"] == [] and report["network_created"] is False
    assert not any(command[:2] == ("network", "create") for command in calls)
    assert_no_cleanup(calls)


@pytest.fixture
def v16_watermark():
    history=[{"installed_rank":14,"version":"14","success":True}]
    return {"expected":{"users":"44:original-users","evidence_revision":"1:original-watermark"},
            "actual":{"users":"44:original-users","evidence_revision":"1:migrated-watermark"},
            "columns":{"users":["id","username"],"evidence_revision":["id","revision"]},
            "before_history":history,
            "after_history":[*history,{"version":"16","type":"SQL","script":"V16__object_storage.sql",
                                      "checksum":-2146005944,"success":True,"installed_rank":16}],
            "before_revision":[{"id":1,"revision":161}],"after_revision":[{"id":1,"revision":162}]}


def test_fixed_v16_accepts_exact_single_statement_watermark_effect(v16_watermark):
    changes=restore.verify_candidate_original_rows(**v16_watermark)
    assert changes["evidence_revision"]["before"]=={"id":1,"revision":161}
    assert changes["evidence_revision"]["after"]=={"id":1,"revision":162}
    assert changes["evidence_revision"]["revision_delta"]==1
    assert changes["evidence_revision"]["migration"]["checksum"]==-2146005944
    assert set(changes)=={"evidence_revision"}


@pytest.mark.parametrize("delta",[-1,0,2])
def test_fixed_v16_rejects_any_other_watermark_delta(v16_watermark,delta):
    v16_watermark["after_revision"][0]["revision"]=161+delta
    with pytest.raises(RuntimeError,match="exactly one"):
        restore.verify_candidate_original_rows(**v16_watermark)


def test_fixed_v16_does_not_hide_other_original_row_changes(v16_watermark):
    v16_watermark["actual"]["users"]="44:changed-users"
    with pytest.raises(RuntimeError,match="outside the fixed V16"):
        restore.verify_candidate_original_rows(**v16_watermark)


@pytest.mark.parametrize("rows",[[],[{"id":2,"revision":162}],
                                  [{"id":1,"revision":162},{"id":2,"revision":162}]])
def test_fixed_v16_keeps_watermark_row_identity_and_count(v16_watermark,rows):
    v16_watermark["after_revision"]=rows
    with pytest.raises(RuntimeError,match="exactly one"):
        restore.verify_candidate_original_rows(**v16_watermark)


@pytest.mark.parametrize("field,value",[("version","17"),("type","JDBC"),
    ("script","V16__different.sql"),("checksum",-2146005943),("success",False),("installed_rank",14)])
def test_watermark_effect_requires_the_exact_newly_applied_v16(v16_watermark,field,value):
    v16_watermark["after_history"][-1][field]=value
    with pytest.raises(RuntimeError,match="changed existing business rows"):
        restore.verify_candidate_original_rows(**v16_watermark)


def test_baseline_v16_cannot_receive_another_watermark_exemption(v16_watermark):
    v16_watermark["before_history"]=v16_watermark["after_history"][:]
    with pytest.raises(RuntimeError,match="changed existing business rows"):
        restore.verify_candidate_original_rows(**v16_watermark)
    v16_watermark["actual"]=v16_watermark["expected"].copy()
    v16_watermark["after_revision"]=v16_watermark["before_revision"][:]
    assert restore.verify_candidate_original_rows(**v16_watermark)=={}


def test_known_v16_cannot_hide_other_original_watermark_columns(v16_watermark):
    v16_watermark["columns"]["evidence_revision"].append("other_state")
    with pytest.raises(RuntimeError,match="original evidence revision columns"):
        restore.verify_candidate_original_rows(**v16_watermark)


def test_known_v16_checksum_matches_the_published_sql():
    migration=Path(__file__).resolve().parents[3]/"business-backend/src/main/resources/db/migration/V16__object_storage.sql"
    checksum=0
    for line in migration.read_text(encoding="utf-8-sig").splitlines():
        checksum=zlib.crc32(line.encode("utf-8"),checksum)
    if checksum>=2**31:checksum-=2**32
    assert checksum==restore.V16_WATERMARK_MIGRATION["checksum"]==-2146005944

@pytest.mark.parametrize("defect", [None, "replaced", "failed_login", "missing_file", "wrong_grants", "empty", "wrong_host", "wrong_role", "shared", "runtime_unreadable", "root", "cross_uid", "no_acl"])
def test_role_recovery_is_confined_to_new_pg_namespace(tmp_path, monkeypatch, defect):
    name = "trip-final-restore-pg-" + "a" * 12
    identity = "b" * 64
    image = "sha256:" + "a" * 64
    password = "synthetic-owner"
    from types import SimpleNamespace
    import shutil
    calls = []
    owners = []
    acl = []
    def inspect(*args):
        if args[0] == "run":
            assert "--network=none" in args and args[-1] == "-u"
            return b"1000"
        assert args == ("container", "inspect", "--format", "{{.Id}}", name)
        return ("c" * 64 if defect == "replaced" else identity).encode()
    def execute(command, **kwargs):
        if command[0] == "setfacl":
            assert kwargs == {"check": True} and len(calls) == 1
            acl.append(command[1:])
            return subprocess.CompletedProcess(command, 0)
        calls.append(command)
        if len(calls) == 2:
            assert command[command.index("--network") + 1] == "trip-final-restore-" + "a" * 12
            assert command[command.index("--user") + 1] == "appuser"
            assert command[command.index("--mount") + 1].endswith("agent-restored-runtime.dsn,target=/run/secrets/agent_runtime_dsn,readonly")
            assert kwargs["input"] == b"synthetic-dataset"
            return subprocess.CompletedProcess(command, int(defect == "runtime_unreadable"))
        assert command[command.index("--user") + 1] == ("1001:1002" if defect == "cross_uid" else "appuser")
        assert command[command.index("--network") + 1] == "container:" + identity
        assert command[command.index("--entrypoint") + 2] == image
        assert password not in " ".join(command)
        assert json.loads(kwargs["input"]) == [password, "synthetic-dataset"]
        assert "--log-driver=none" in command and "--read-only" in command
        assert "-p" not in command and "--publish" not in command
        assert command[command.index("--mount") + 1] == f"type=bind,source={tmp_path/'agent-roles'},target=/restore"
        receipt = {"new_roles_created": True, "actual_runtime_and_migration_readonly_verified": True,
                   "runtime_cannot_change_enrollment_receipt": defect != "wrong_grants",
                   "private_clone_credentials_only": True, "agent_service_startup_verified": False}
        if defect != "missing_file":
            for kind in ("runtime", "migration"):
                role = "trip_agent_runtime" if kind == "runtime" else "trip_agent_migrator"
                host = "unexpected" if defect == "wrong_host" else name
                if defect == "wrong_role":
                    role = "trip"
                value = "same" if defect == "shared" else kind
                dsn = f"host={host} port=5432 user={role} password={value} dbname=trip_agent"
                (tmp_path / "agent-roles" / f"agent-restored-{kind}.dsn").write_text("" if defect == "empty" else dsn)
        return subprocess.CompletedProcess(command, int(defect == "failed_login"),
                                           json.dumps(receipt).encode(), password.encode())
    if defect in ("root", "cross_uid", "no_acl"):
        monkeypatch.setattr(restore, "os", SimpleNamespace(
            name="posix", getuid=lambda: 0 if defect == "root" else 1001, getgid=lambda: 1002,
            chown=lambda *args: owners.append(args)))
        monkeypatch.setattr(shutil, "which", lambda name: None if defect == "no_acl" else "/usr/bin/setfacl")
    elif restore.os.name == "posix":
        monkeypatch.setattr(restore.os, "getuid", lambda: 1000)
    monkeypatch.setattr(restore, "docker", inspect)
    monkeypatch.setattr(restore.subprocess, "run", execute)
    args = (tmp_path, name, identity, image, password, "synthetic-dataset")
    success = defect in (None, "root", "cross_uid")
    if not success:
        with pytest.raises(RuntimeError) as failure:
            restore.restore_clone_roles(*args)
        assert password not in str(failure.value)
    else:
        assert restore.restore_clone_roles(*args)["agent_service_startup_verified"] is False
    directory = tmp_path / "agent-roles"
    assert owners == ([(directory, 1000, -1)] if defect == "root" else [])
    assert acl == ([["-m", "u:1000:r--", str(directory / "agent-restored-runtime.dsn")]] if defect == "cross_uid" else [])
    assert len(calls) == (0 if defect in ("replaced", "no_acl") else 2 if success or defect == "runtime_unreadable" else 1)


@pytest.mark.parametrize("uid", [999, 1001, 0])
def test_only_the_restored_upload_tree_is_readable_by_java(tmp_path, monkeypatch, uid):
    import shutil
    from types import SimpleNamespace

    monkeypatch.setattr(restore, "os", SimpleNamespace(name="posix", getuid=lambda: 1001))
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/setfacl")
    monkeypatch.setattr(restore, "docker", lambda *args: str(uid).encode())
    commands = []
    monkeypatch.setattr(restore.subprocess, "run", lambda args, check: commands.append(tuple(args)) if check else None)
    folder = tmp_path / "knowledge_uploads"
    (folder / "nested").mkdir(parents=True)
    (folder / ".dataset-id").write_text("synthetic")
    (folder / "nested" / "photo.png").write_bytes(b"image")
    (tmp_path / "other").write_text("private")
    image = "sha256:" + "a" * 64
    if uid == 0:
        with pytest.raises(RuntimeError, match="non-root"):
            restore.allow_clone_upload_reads(folder, image)
    else:
        restore.allow_clone_upload_reads(folder, image)
    expected = {("setfacl", "-m", "u:999:" + mode, str(path)) for path, mode in (
        (folder, "r-x"), (folder / "nested", "r-x"), (folder / ".dataset-id", "r--"),
        (folder / "nested" / "photo.png", "r--"))}
    assert set(commands) == (expected if uid == 999 else set())

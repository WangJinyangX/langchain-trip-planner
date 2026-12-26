"""Independent synthetic common-point backup/restore acceptance oracle.

The source schema is Java's real authoritative snapshot contract, and the
Agent command routing is the real application implementation over the
existing in-process repository fixture. There is no live Java, PostgreSQL,
Docker, API or model call here; deepcopy and fake bytes are *not* a real
restore. The separate real PG and Java restore suites must be repeated on one
actual isolated pair under a demonstrated common all-writer maintenance
freeze. This test does not claim a distributed transaction.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document

_BACKEND = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_BACKEND / "scripts"))
sys.path.insert(0, str(_BACKEND / "tests"))
import backup_agent_database as agent_backup
import backup_java_deployment as java_backup
import deployment_assets as assets
import joint_backup_point as joint
from app.agent_api import business_client, indexing
from app.storage.contracts import IndexFamily, IndexFilter, canonical_json, fp32_bytes
from app.storage.database import schema_sha256
from app.storage.postgres_index import IndexStateError
from rag_fixtures import rag
from scripts.import_legacy_index import authority_identity


DATASET = "synthetic-joint-backup-point"
CITY = "fixture-city"


def digest(value):
    return sha256(canonical_json(value)).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def java_observation(deleted=False, job_status="succeeded"):
    # Unlike the isolated Agent legacy fixture with repeated record IDs, Java
    # trip_records has one real primary key per record. These synthetic IDs
    # are distinct and do not refer to any user's data.
    records = [
        {"id": 42, "user_id": 7, "version": 2, "city": CITY,
         "plan_json": '{"fixture":"retained-7-42"}', "quality_json": '{"outcome":"accepted"}'},
        {"id": 43, "user_id": 8, "version": 1, "city": CITY,
         "plan_json": '{"fixture":"other-8-43"}', "quality_json": '{"outcome":"accepted"}'},
    ]
    if not deleted:
        records.append({"id": 99, "user_id": 7, "version": 3, "city": CITY,
                        "plan_json": '{"fixture":"retired-7-99"}',
                        "quality_json": '{"outcome":"accepted"}'})
    snapshot = {
        "revision": 21 if deleted else 20,
        "records": records,
        "documents": [{"id": 5, "version": 4, "status": "published",
                       "city": CITY, "title": "fixture-guide", "source_text": "fixture only"}],
    }
    jobs = [
        {"id": 11, "record_id": 42, "user_id": 7, "operation": "upsert", "status": "succeeded"},
        {"id": 12, "record_id": 43, "user_id": 8, "operation": "upsert", "status": "succeeded"},
    ]
    if deleted:
        jobs.append({"id": 17, "record_id": 99, "user_id": 7,
                     "operation": "delete", "status": job_status})
    return {"dataset_id": DATASET, "authority_snapshot": snapshot, "rag_sync_jobs": jobs}


def agent_observation(repo, dataset=DATASET):
    # Independent synthetic acceptance readback. Actual PG observes the 13
    # tables, schema, sequence and binary bytes; do not equate this memory
    # projection to those physical facts.
    refs = [
        {"family": family.value, "generation": ref.generation_id,
         "generation_revision": ref.mutation_revision}
        for family, ref in sorted(repo.active_refs().items(), key=lambda item: item[0].value)
    ]
    generations = []
    for (name, family), docs in sorted(repo.generations.items(), key=lambda item: (item[0][1].value, item[0][0])):
        rows = []
        for doc in sorted(docs.values(), key=lambda row: row.vector_id):
            rows.append({
                "vector_id": doc.vector_id, "content": doc.content,
                "metadata": doc.metadata,
                "metadata_sha256": sha256(doc.metadata_canonical).hexdigest(),
                "embedding_sha256": sha256(fp32_bytes(doc.embedding, 3072)).hexdigest(),
                "scope": list(doc.history_scope) if family is IndexFamily.HISTORY and doc.history_scope else None,
            })
        generations.append({"generation": name, "family": family.value, "rows": rows})
    return {
        "dataset_id": dataset, "mutation_revision": repo.revision,
        "active": refs, "generations": generations,
        "commands": {key: list(value) for key, value in sorted(repo.commands.items())},
        "erasures": dict(sorted(repo.erased.items())),
    }


def capture_completed_fixture_point(java, agent):
    """Test-only independent completed-delete acceptance oracle.

    A coherent general backup may legitimately contain a pending outbox job.
    This oracle is deliberately for the named completed-delete test point,
    not a policy that every ordinary backup must have an empty work queue.
    """
    require(java["dataset_id"] == agent["dataset_id"] == DATASET, "Dataset marker differs")
    authority = authority_identity(java["dataset_id"], java["authority_snapshot"])
    versions = authority["authority_versions"]
    job_rows = [job for job in java["rag_sync_jobs"] if job["operation"] == "delete"]
    require(job_rows == [{"id": 17, "record_id": 99, "user_id": 7,
                          "operation": "delete", "status": "succeeded"}],
            "The synthetic completed delete/outbox point differs")
    # Java's evidence_revision, record.version, and Java outbox job id are
    # intentionally different counters. Agent history erasure version is the
    # outbox job ID, not either of the others.
    deleted_identity = "history:7:99"
    require(deleted_identity not in versions, "Deleted trip is still in Java authority")
    require(agent["commands"].get(deleted_identity) == [17, True]
            and agent["erasures"].get(deleted_identity) == 17,
            "Agent completed command/erasure watermarks differ from Java outbox")
    require(len(agent["active"]) == 2 and {ref["family"] for ref in agent["active"]} == {
        "trip_knowledge", "trip_history"}, "Active generation pair is incomplete")
    active = {(ref["family"], ref["generation"]) for ref in agent["active"]}
    active_scope = set()
    active_public = set()
    for generation in agent["generations"]:
        key = (generation["family"], generation["generation"])
        for row in generation["rows"]:
            # For this completed history deletion, not even retained/building
            # copies may remain. Exact typed identities, not float/string
            # equivalents, determine eligibility for the current user.
            if generation["family"] == "trip_history":
                require(row["scope"] != [7, 99], "Deleted trip remains in a generation")
                if key in active and row["scope"] is not None:
                    user, record = row["scope"]
                    identity = f"history:{user}:{record}"
                    require(versions.get(identity) == row["metadata"]["record_version"],
                            "Current active history version differs from Java authority")
                    active_scope.add((user, record))
            elif key in active and "document_id" in row["metadata"]:
                number = row["metadata"]["document_id"]
                require(versions.get(f"document:{number}") == row["metadata"]["document_version"],
                        "Current public document version differs from Java authority")
                active_public.add(number)
    require(active_scope == {(7, 42), (8, 43)} and active_public == {5},
            "Expected exact retained synthetic business/index links")
    return {
        "format": 1, "purpose": "synthetic_joint_completed_point_not_distributed_transaction",
        "dataset_id": DATASET, "java_revision": authority["java_revision"],
        "java_authority_sha256": authority["java_fingerprint"],
        "java_versions_sha256": authority["authority_versions_sha256"],
        "java_jobs_sha256": digest(java["rag_sync_jobs"]),
        "agent_mutation_revision": agent["mutation_revision"],
        "agent_observation_sha256": digest(agent),
        "deleted_identity": deleted_identity, "delete_job_id": 17,
    }


def verify_completed_fixture_point(frozen, java, agent):
    require(capture_completed_fixture_point(java, agent) == frozen,
            "Both independently valid restored stores must match the same sealed point")


def seed_before_delete(repo):
    repo.seed(IndexFamily.KNOWLEDGE, [
        Document(page_content="fixture public guide", metadata={"city": CITY,
            "document_id": 5, "document_version": 4, "source_type": "multimodal",
            "source": "fixture-guide", "page": 1}),
    ], ids=["guide-5"])
    repo.seed(IndexFamily.HISTORY, [
        Document(page_content="retained owner trip 42", metadata={"city": CITY,
            "user_id": 7, "record_id": 42, "record_version": 2}),
        Document(page_content="normal other-owner trip 43", metadata={"city": CITY,
            "user_id": 8, "record_id": 43, "record_version": 1}),
        Document(page_content="retired owner trip 99", metadata={"city": CITY,
            "user_id": 7, "record_id": 99, "record_version": 3}),
    ], ids=["keep-42", "other-43", "retired-99"])
    ref = repo.active_refs()[IndexFamily.HISTORY]
    original = repo.generations[(ref.generation_id, IndexFamily.HISTORY)]
    for name in ("retained-history", "building-history"):
        repo.generations[(name, IndexFamily.HISTORY)] = deepcopy(original)


def complete_delete(rag, monkeypatch):
    repo = rag.repository
    def no_embedding_or_model(*args, **kwargs):
        pytest.fail("Ordinary deletion may not initialize or call a model")
    with monkeypatch.context() as patch:
        patch.setattr(indexing, "get_rag_service", no_embedding_or_model)
        patch.setattr(rag._embedding, "embed_query", no_embedding_or_model)
        patch.setattr(rag._embedding, "embed_documents", no_embedding_or_model)
        assert indexing.history({"operation": "delete", "record_id": 99, "user_id": 7, "job_id": 17}) == {"success": True}
    return repo


def test_joint_completed_point_ordinary_link_and_deleted_generation_fence(rag, monkeypatch):
    repo = rag.repository
    seed_before_delete(repo)
    before_java = java_observation()
    before_agent = agent_observation(repo)
    repo = complete_delete(rag, monkeypatch)
    after_java = java_observation(deleted=True)
    after_agent = agent_observation(repo)
    sealed = capture_completed_fixture_point(after_java, after_agent)
    assert sealed["java_revision"] == "21" and sealed["delete_job_id"] == 17
    assert sealed["agent_mutation_revision"] != 17
    # Restored readback is deliberately simulated via exact private fixture
    # copying. The real two database, role and Java business path remain a
    # future isolated application acceptance check.
    restored = deepcopy(repo)
    restored_java = deepcopy(after_java)
    verify_completed_fixture_point(sealed, restored_java, agent_observation(restored))
    for java, agent in ((before_java, after_agent), (after_java, before_agent)):
        with pytest.raises(ValueError):
            verify_completed_fixture_point(sealed, java, agent)
    # Two snapshots can each describe perfectly well formed stores yet be the
    # wrong recovery point, e.g. a newer business revision with the old index.
    later = deepcopy(after_java)
    later["authority_snapshot"]["revision"] += 1
    with pytest.raises(ValueError, match="same sealed point"):
        verify_completed_fixture_point(sealed, later, after_agent)
    other_dataset = {**after_agent, "dataset_id": "another-synthetic-dataset"}
    with pytest.raises(ValueError, match="Dataset marker"):
        verify_completed_fixture_point(sealed, after_java, other_dataset)
    pending = java_observation(deleted=True, job_status="pending")
    with pytest.raises(ValueError, match="completed delete"):
        verify_completed_fixture_point(sealed, pending, after_agent)
    # Application contract remains the real Agent path with synthetic Java
    # visibility. No copied vector for the erased trip is eligible again.
    rag._repository = restored
    monkeypatch.setattr(indexing, "get_agent_index_repository", lambda: restored)
    deleted = [row for generation in before_agent["generations"] for row in generation["rows"]
               if row["vector_id"] == "retired-99"]
    assert len(deleted) == 3
    ref = restored.active_refs()[IndexFamily.HISTORY]
    assert not restored.has_scope(ref, IndexFilter(user_id=7, record_id=99))
    assert [hit.vector_id for hit in restored.list_scope(ref, IndexFilter(user_id=7))] == ["keep-42"]
    assert [hit.vector_id for hit in restored.list_scope(ref, IndexFilter(user_id=8))] == ["other-43"]
    old_doc = Document(page_content=deleted[0]["content"], metadata=deleted[0]["metadata"])
    with pytest.raises(IndexStateError):
        restored.seed(IndexFamily.HISTORY, [old_doc], ids=["retired-99"])
    state_before_replay = restored.current_state()
    assert indexing.history({"operation": "delete", "record_id": 99, "user_id": 7, "job_id": 16}) == {
        "success": True, "ignored": True,
    }
    assert restored.current_state() == state_before_replay
    verify_completed_fixture_point(sealed, restored_java, agent_observation(restored))


def test_joint_restore_orchestration_rechecks_current_owner_and_business_version(rag, monkeypatch):
    repo = rag.repository
    seed_before_delete(repo)
    repo = complete_delete(rag, monkeypatch)
    restored = deepcopy(repo)
    rag._repository = restored
    java = java_observation(deleted=True)
    seen = []
    def simulated_current_java(path, body):
        assert path == "/evidence/visible"
        authority = authority_identity(java["dataset_id"], java["authority_snapshot"])["authority_versions"]
        seen.append((body["user_id"], [dict(item) for item in body["candidates"]]))
        visible = []
        for i, item in enumerate(body["candidates"]):
            if "record_id" in item:
                user = item["user_id"]
                if user == body["user_id"] and authority.get(f"history:{user}:{item['record_id']}") == item["record_version"]:
                    visible.append(i)
            elif item.get("source_type") == "multimodal":
                if authority.get(f"document:{item['document_id']}") == item["document_version"]:
                    visible.append(i)
        return {"allowed": visible}
    monkeypatch.setattr(business_client, "post", simulated_current_java)
    user7 = rag.retrieve("fixture", city=CITY, user_id=7, k=3)
    user8 = rag.retrieve("fixture", city=CITY, user_id=8, k=3)
    assert any("retained owner trip 42" in line for line in user7)
    assert any("normal other-owner trip 43" in line for line in user8)
    assert all("normal other-owner trip 43" not in line for line in user7)
    assert all("retained owner trip 42" not in line for line in user8)
    assert all("retired owner trip 99" not in line for line in user7 + user8)
    assert any("fixture public guide" in line for line in user7)
    assert any("fixture public guide" in line for line in user8)
    observed_revision = restored.current_state()
    # Ordinary current Java change after the copied index: re-evaluation of
    # visibility must reject the now stale version, not trust its recovery-era
    # cache. This is simulation of Java authority, not an HTTP/DB invocation.
    java["authority_snapshot"]["records"][0]["version"] = 3
    java["authority_snapshot"]["revision"] += 1
    changed = rag.retrieve("fixture", city=CITY, user_id=7, k=3)
    assert all("retained owner trip 42" not in line for line in changed)
    assert restored.current_state() == observed_revision
    assert any(candidates and all(row["user_id"] == 7 for row in candidates)
               for user, candidates in seen if user == 7)


def fake_joint_backup(tmp_path, monkeypatch, *, drift):
    """Exercise the actual outer backup control flow, but not real archives."""
    out = tmp_path / "synthetic-output"
    out.mkdir()
    private = tmp_path / "synthetic-config"
    private.mkdir()
    (private / "synthetic-not-credentials.txt").write_text("fixture only")
    images = {name: "sha256:" + str(number) * 64 for number, name in
              enumerate(("backend", "agent", "postgres", "frontend"), 1)}
    mounts = {
        "backend": [("/data/uploads", "synthetic-uploads")],
        "agent": [("/app/data/chroma", "synthetic-legacy-marker"), ("/app/runtime", "synthetic-runtime")],
        "postgres": [("/var/lib/postgresql/data", "synthetic-postgres")],
        "frontend": [],
    }
    deployed = {
        name: {"Id": "synthetic-" + name, "Image": images[name],
               "State": {"Running": False}, "Config": {"Env": [], "Labels": {}},
               "Mounts": [{"Destination": destination, "Type": "volume", "Name": volume}
                          for destination, volume in mounts[name]]}
        for name in mounts
    }
    # These are deliberately synthetic digest placeholders, not real PG
    # database_summary results. The tested actual function must sample them
    # in the correct order around the dump and later full maintenance window.
    business_before = {
        "deployment_identity": "1:" + "a" * 32,
        "evidence_revision": "1:" + "b" * 32,
        "trip_records": "2:" + "c" * 32,
        "rag_sync_jobs": "3:" + "d" * 32,
        "knowledge_documents": "1:" + "f" * 32,
        "knowledge_ingest_jobs": "1:" + "9" * 32,
    }
    business_after = {**business_before, "evidence_revision": "1:" + "e" * 32}
    current = deepcopy(business_before)
    columns = {"deployment_identity": ["dataset_id"], "evidence_revision": ["id", "revision"],
               "trip_records": ["id", "user_id", "version"], "rag_sync_jobs": ["id", "operation", "status"],
               "knowledge_documents": ["id", "version"], "knowledge_ingest_jobs": ["id", "status"]}
    if drift == "missing_authority_table":
        columns.pop("knowledge_ingest_jobs")
    events = []
    initial_agent = {
        "format": 1, "postgres": "17.12", "pgvector": "1.0.0",
        "schema_sha256": schema_sha256(), "marker": {"dataset_id": DATASET,
            "schema_version": 1, "mutation_revision": 3, "enrollment_state": "fresh_ready",
            "source_manifest_sha256": None},
        "legacy_receipt_sha256": None, "sequence": {"last_value": 1, "is_called": False},
        "structure_sha256": "a" * 64, "binary_copy_exact": True,
        "fingerprints": {table: {"rows": 1, "bytes": 32, "sha256": digest(table)}
                         for table in agent_backup.ORDERS},
    }
    client = SimpleNamespace(target={"local": True, "database": "trip_fixture", "user": "trip"},
                             image=images["postgres"], container="synthetic-postgres", provenance={"fixture": True})
    def summary(container, database, user):
        assert (container, database, user) == ("synthetic-postgres", "trip_fixture", "trip")
        events.append("read-java")
        return deepcopy(current)
    def run(command, **kwargs):
        assert command[0] == "docker"
        if "pg_dump" in command:
            events.append("dump-java")
            kwargs["stdout"].write(canonical_json(current))
            if drift == "during_java_dump":
                current.update(business_after)
        elif "cp" in command:
            kwargs["stdout"].write(b"synthetic mount archive")
        else:
            raise AssertionError("Unexpected mocked backup operation")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    def agent_record(output, services, db):
        events.append("dump-agent")
        dump = output / "agent-database.dump"
        dump.write_bytes(b"synthetic Agent dump")
        summary_file = output / "agent-database-summary.json"
        observed = deepcopy(initial_agent)
        if drift == "agent_dump_mismatch":
            observed["marker"]["mutation_revision"] += 1
        summary_file.write_bytes(canonical_json(observed))
        if drift == "after_java_observation":
            current.update(business_after)
        return {"profile": "pgvector-agent-v1", "database": "trip_agent", "dump": dump.name,
                "summary": summary_file.name, "dump_sha256": assets.digest(dump),
                "summary_sha256": assets.digest(summary_file), "table_count": 13}
    def observe(*args):
        events.append("read-agent")
        if drift == "agent_after" and events.count("read-agent") > 1:
            return {**initial_agent, "marker": {**initial_agent["marker"], "mutation_revision": 4}}
        return deepcopy(initial_agent)
    monkeypatch.setattr(java_backup, "database_summary", summary)
    monkeypatch.setattr(java_backup, "database_columns", lambda *args: deepcopy(columns))
    monkeypatch.setattr(java_backup.subprocess, "run", run)
    monkeypatch.setattr(agent_backup, "backup", agent_record)
    monkeypatch.setattr(agent_backup, "observe", observe)
    def still_stopped(services):
        assert services is deployed
        events.append("check-paused")
        return not (drift == "writer_restart" and "dump-java" in events)
    def check_agent_clients(container, user):
        assert (container, user) == ("synthetic-postgres", "trip")
        events.append("check-agent-clients")
        if drift == "agent_other_writer":
            raise RuntimeError("Synthetic additional Agent client")
    def authority_sql(container, database, query, user):
        # Only the two declared synthetic local stores are accepted. The real
        # observe_java_authority/observe_agent_cluster/client check run over
        # these ordinary fixed metadata responses; no live SQL is executed.
        assert container == "synthetic-postgres" and user == "trip"
        if "pg_stat_activity" in query:
            assert database == "trip_fixture"
            events.append("check-java-clients")
            return "1" if (drift == "java_other_writer" or
                           (drift == "java_later_writer" and "dump-java" in events)) else "0"
        if "trip_high_water" in query:
            assert database == "trip_fixture"
            events.append("read-java-authority")
            return json.dumps({
                "database": database, "role": user, "server": 170012,
                "cluster": "123456789", "dataset": ("another-synthetic-dataset"
                    if drift == "dataset_mismatch" else DATASET),
                "evidence_revision": 21 if current == business_before else 22,
                "trip_count": 2, "trip_high_water": 43,
                "history_job_high_water": 17, "history_delete_high_water": 17,
                "knowledge_job_high_water": 8, "knowledge_document_high_water": 5,
            })
        if "pg_control_system" in query:
            assert database == "trip_agent"
            events.append("read-agent-cluster")
            return json.dumps({"database": database, "role": user, "server": 170012,
                               "cluster": "987654321" if drift == "cluster_mismatch" else "123456789"})
        pytest.fail("Unexpected synthetic authority observation")
    monkeypatch.setattr(agent_backup, "actual_stopped", still_stopped)
    monkeypatch.setattr(agent_backup, "require_no_other_agent_clients", check_agent_clients)
    monkeypatch.setattr(joint, "sql", authority_sql)
    import storage_objects
    monkeypatch.setattr(storage_objects, "export_snapshot", lambda *_: None)
    def unexpected(*args, **kwargs):
        pytest.fail("No actual Docker, database or external interaction in this test")
    monkeypatch.setattr(java_backup, "docker", unexpected)
    monkeypatch.setattr(agent_backup, "docker", unexpected)
    monkeypatch.setattr(agent_backup, "inspect", unexpected)
    monkeypatch.setattr(assets, "docker", unexpected)
    monkeypatch.setattr(assets, "sql", unexpected)
    return out, private, deployed, client, events


def test_joint_backup_stable_mock_source_seals_both_artifact_hashes(tmp_path, monkeypatch):
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift="none")
    manifest = java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    assert manifest["schema"] == "Java/Flyway-AgentPG-v3"
    assert assets.validate_manifest(out) == manifest
    dump = json.loads((out / "database.dump").read_bytes())
    assert dump == json.loads((out / "database-summary.json").read_bytes())
    assert "dump-java" in events and "dump-agent" in events and "read-agent" in events
    assert manifest["agent_database"]["dump_sha256"] == manifest["sha256"]["agent-database.dump"]
    assert manifest["agent_database"]["summary_sha256"] == manifest["sha256"]["agent-database-summary.json"]
    assert events.index("read-java") < events.index("dump-java")
    assert events.index("read-agent") < events.index("dump-java")
    assert events.index("read-java-authority") < events.index("dump-java")
    assert events.index("read-agent-cluster") < events.index("dump-java")
    assert events.count("read-java") == events.count("read-agent") == 2
    assert events.index("dump-agent") < len(events) - 1 - events[::-1].index("read-java")
    assert events.count("check-java-clients") == events.count("check-agent-clients") == 4
    entry = manifest["joint_recovery"]
    assert entry == {"schema": "trip-java-agent-maintenance-point/v1",
                     "path": "joint-recovery-point.json",
                     "sha256": manifest["sha256"]["joint-recovery-point.json"]}
    receipt_path = out / entry["path"]
    assert entry["sha256"] == assets.digest(receipt_path)
    receipt = joint.validate_receipt(out, manifest)
    assert receipt["cross_database_atomic"] is False
    assert receipt["requires_all_writers_quiescent"] is True
    assert receipt["source_cluster_sha256"] == sha256(b"123456789").hexdigest()
    assert receipt["java_authority"] == {
        "dataset_sha256": sha256(DATASET.encode()).hexdigest(), "evidence_revision": 21,
        "trip_count": 2, "trip_high_water": 43, "history_job_high_water": 17,
        "history_delete_high_water": 17, "knowledge_job_high_water": 8,
        "knowledge_document_high_water": 5,
    }
    assert receipt["agent_mutation_revision"] == 3 != receipt["java_authority"]["history_delete_high_water"]
    assert receipt["agent_enrollment_state"] == "fresh_ready"
    assert receipt["java_summary_sha256"] == manifest["sha256"]["database-summary.json"]
    assert receipt["java_columns_sha256"] == manifest["sha256"]["database-columns.json"]
    assert receipt["agent_summary_sha256"] == manifest["sha256"]["agent-database-summary.json"]


@pytest.mark.parametrize("drift", ["after_java_observation", "agent_after"])
def test_joint_backup_refuses_later_drift_before_complete_manifest(tmp_path, monkeypatch, drift):
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift=drift)
    with pytest.raises(RuntimeError):
        java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    assert "dump-java" in events and "dump-agent" in events
    assert not (out / "manifest.json").exists()


def test_joint_backup_requires_java_point_captured_before_dump(tmp_path, monkeypatch):
    """Ordinary deterministic regression of the first Java summary boundary.

    If the dump is produced before the first Java observation, a normal
    concurrent change between those steps produces a dump of one recovery
    point and a summary of another. A complete manifest must not be sealed.
    This private red/green case belongs with the future coherent-backup fix,
    not the already frozen separate CI candidate; it does not start any DB.
    """
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift="during_java_dump")
    try:
        java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    except RuntimeError:
        assert events.index("read-java") < events.index("dump-java")
        assert not (out / "manifest.json").exists()
    else:
        pytest.fail("Joint backup accepted different synthetic Java dump/summary recovery points")


@pytest.mark.parametrize("drift", ["java_other_writer", "agent_other_writer", "cluster_mismatch",
                                   "dataset_mismatch", "missing_authority_table"])
def test_joint_backup_refuses_before_any_dump_without_initial_identity_and_quiescence(tmp_path, monkeypatch, drift):
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift=drift)
    with pytest.raises(RuntimeError):
        java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    assert "dump-java" not in events and "dump-agent" not in events
    assert not (out / "manifest.json").exists()
    assert not (out / joint.FILENAME).exists()


@pytest.mark.parametrize("drift", ["java_later_writer", "writer_restart", "agent_dump_mismatch"])
def test_joint_backup_refuses_when_final_source_or_dump_binding_differs(tmp_path, monkeypatch, drift):
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift=drift)
    with pytest.raises(RuntimeError):
        java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    assert "dump-java" in events and "dump-agent" in events
    assert not (out / "manifest.json").exists()
    assert not (out / joint.FILENAME).exists()


def test_ordinary_legacy_v2_without_agent_does_not_claim_joint_point(tmp_path, monkeypatch):
    out, private, deployed, client, events = fake_joint_backup(tmp_path, monkeypatch, drift="none")
    monkeypatch.setattr(agent_backup, "backup", lambda *_: None)
    manifest = java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client)
    assert manifest["schema"] == "Java/Flyway-v2"
    assert assets.validate_manifest(out) == manifest
    assert "joint_recovery" not in manifest and "agent_database" not in manifest
    assert not (out / joint.FILENAME).exists()
    assert not any(event.startswith("read-agent") or event == "read-java-authority" for event in events)
    assert events.index("dump-java") < events.index("read-java")


@pytest.mark.parametrize("defect", ["none", "same_source_cluster", "different_agent_cluster",
                                      "java_rows", "java_columns", "java_authority", "agent_rows",
                                      "java_writer", "agent_writer"])
def test_joint_restored_metadata_requires_exact_independent_pair(tmp_path, monkeypatch, defect):
    # Run the production backup orchestration with synthetic source materials,
    # then independently supply the mock observations of a restored target.
    # No physical dump was restored, and real application acceptance remains
    # deliberately unclaimed even on the successful comparison.
    out, private, deployed, client, _ = fake_joint_backup(tmp_path, monkeypatch, drift="none")
    manifest = java_backup._backup_connected(out, "synthetic-project", False, private, deployed, client, agent_dataset=DATASET)
    receipt = joint.validate_receipt(out, manifest)
    java_summary = json.loads((out / "database-summary.json").read_bytes())
    java_columns = json.loads((out / "database-columns.json").read_bytes())
    agent_summary = json.loads((out / "agent-database-summary.json").read_bytes())
    restored_cluster = sha256(b"555888111").hexdigest()
    expected = ("synthetic-restored-db", "trip_restore", "trip")
    checks = []
    def read_summary(*args):
        assert args == expected
        value = deepcopy(java_summary)
        if defect == "java_rows":
            value["trip_records"] = "3:" + "5" * 32
        return value
    def read_columns(*args):
        assert args == expected
        value = deepcopy(java_columns)
        if defect == "java_columns":
            value["trip_records"].append("unexpected_column")
        return value
    def read_authority(*args):
        assert args == (*expected, DATASET)
        authority = deepcopy(receipt["java_authority"])
        if defect == "java_authority":
            authority["history_delete_high_water"] -= 1
        return authority, (receipt["source_cluster_sha256"] if defect == "same_source_cluster" else restored_cluster)
    def read_agent_cluster(container, user):
        assert (container, user) == (expected[0], expected[2])
        return sha256(b"wrong-synthetic-cluster").hexdigest() if defect == "different_agent_cluster" else restored_cluster
    def read_agent(container, user, dataset):
        assert (container, user, dataset) == (expected[0], expected[2], DATASET)
        value = deepcopy(agent_summary)
        if defect == "agent_rows":
            value["fingerprints"]["index_chunk"]["sha256"] = digest("different synthetic vector rows")
        return value
    def java_clients(*args):
        assert args == expected
        checks.append("java")
        if defect == "java_writer":
            raise RuntimeError("Synthetic active writer")
    def agent_clients(container, user):
        assert (container, user) == (expected[0], expected[2])
        checks.append("agent")
        if defect == "agent_writer":
            raise RuntimeError("Synthetic active writer")
    monkeypatch.setattr(joint, "database_summary", read_summary)
    monkeypatch.setattr(joint, "database_columns", read_columns)
    monkeypatch.setattr(joint, "observe_java_authority", read_authority)
    monkeypatch.setattr(joint, "observe_agent_cluster", read_agent_cluster)
    monkeypatch.setattr(joint, "require_no_other_java_clients", java_clients)
    monkeypatch.setattr(agent_backup, "require_no_other_agent_clients", agent_clients)
    monkeypatch.setattr(agent_backup, "observe", read_agent)
    if defect == "none":
        result = joint.verify_restored_point(out, manifest, *expected)
        assert result == {"rows_and_authority_match": True, "same_restored_cluster": True,
                          "source_cluster_distinct": True, "cross_database_atomic": False,
                          "application_retrieval_verified": False}
        assert checks == ["java", "agent", "java", "agent"]
    else:
        with pytest.raises(RuntimeError):
            joint.verify_restored_point(out, manifest, *expected)
    assert assets.validate_manifest(out) == manifest

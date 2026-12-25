"""Joint local Java/Agent logical-backup evidence, not a cross-database transaction.

Only the authorized maintenance window (all writers paused) can establish a
shared recovery point. The two actual databases must have the same local
cluster and dataset identity. Equal observations bound the dump interval and
fail closed on changes. Neither these observations nor separate pg_dump
streams promise cross-database snapshot atomicity.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from deployment_assets import database_columns, database_summary, digest, sql

SCHEMA = "trip-java-agent-maintenance-point/v1"
FILENAME = "joint-recovery-point.json"
AUTHORITY_KEYS = frozenset({"dataset_sha256", "evidence_revision", "trip_count", "trip_high_water",
    "history_job_high_water", "history_delete_high_water", "knowledge_job_high_water", "knowledge_document_high_water"})
AUTHORITY_TABLES = frozenset({"deployment_identity", "evidence_revision", "trip_records", "rag_sync_jobs",
                             "knowledge_documents", "knowledge_ingest_jobs"})


def require(value, message):
    if not value:
        raise RuntimeError(message)


def canonical(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")


def sha_text(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def valid_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate joint recovery point key")
        result[key] = value
    return result


def require_no_other_java_clients(container, database, user):
    require(database not in {"trip_agent", "postgres"}, "Expected explicit Java business database")
    observed = sql(container, database, """SELECT count(*) FROM pg_stat_activity
        WHERE datname=current_database() AND pid<>pg_backend_pid() AND backend_type='client backend'""", user)
    require(observed == "0", "Unexpected additional client connected to the Java backup source")


def observe_java_authority(container, database, user, dataset):
    require(database not in {"trip_agent", "postgres"}, "Expected explicit Java business database")
    raw = json.loads(sql(container, database, """SELECT json_build_object(
      'database', current_database(), 'role', current_user, 'server', current_setting('server_version_num')::int,
      'cluster', (SELECT system_identifier::text FROM pg_control_system()),
      'dataset', (SELECT dataset_id FROM deployment_identity WHERE id=1),
      'evidence_revision', (SELECT revision FROM evidence_revision WHERE id=1),
      'trip_count', (SELECT count(*) FROM trip_records), 'trip_high_water', (SELECT COALESCE(max(id),0) FROM trip_records),
      'history_job_high_water', (SELECT COALESCE(max(id),0) FROM rag_sync_jobs),
      'history_delete_high_water', (SELECT COALESCE(max(id),0) FROM rag_sync_jobs WHERE operation='delete'),
      'knowledge_job_high_water', (SELECT COALESCE(max(id),0) FROM knowledge_ingest_jobs),
      'knowledge_document_high_water', (SELECT COALESCE(max(id),0) FROM knowledge_documents))""", user))
    require(isinstance(raw, dict) and raw.get("database") == database and raw.get("role") == user
            and raw.get("server") == 170012 and raw.get("dataset") == dataset and isinstance(dataset, str)
            and bool(dataset) and isinstance(raw.get("cluster"), str)
            and re.fullmatch(r"[0-9]{1,20}", raw["cluster"]) is not None,
            "Actual Java database/owner/dataset/cluster identity differs")
    authority = {key: raw[key] for key in AUTHORITY_KEYS - {"dataset_sha256"}}
    authority["dataset_sha256"] = sha_text(dataset)
    require(all(type(authority[key]) is int and authority[key] >= 0 for key in AUTHORITY_KEYS - {"dataset_sha256"})
            and authority["history_delete_high_water"] <= authority["history_job_high_water"],
            "Actual Java authority watermarks are invalid")
    return authority, sha_text(raw["cluster"])


def observe_agent_cluster(container, user):
    value = json.loads(sql(container, "trip_agent", """SELECT json_build_object(
      'database', current_database(), 'role', current_user, 'server', current_setting('server_version_num')::int,
      'cluster', (SELECT system_identifier::text FROM pg_control_system()))""", user))
    require(isinstance(value, dict) and value.get("database") == "trip_agent" and value.get("role") == user
            and value.get("server") == 170012 and isinstance(value.get("cluster"), str)
            and re.fullmatch(r"[0-9]{1,20}", value["cluster"]) is not None,
            "Actual Agent database/owner/cluster identity differs")
    return sha_text(value["cluster"])


def capture_source(deployed, client, dataset, *, summary_reader=database_summary, columns_reader=database_columns):
    from backup_agent_database import actual_stopped, require_no_other_agent_clients, observe
    require(client.target["local"] is True and actual_stopped(deployed), "Joint backup requires paused Java and Agent writers on one local server")
    container, database, user = client.container, client.target["database"], client.target["user"]
    require_no_other_java_clients(container, database, user)
    require_no_other_agent_clients(container, user)
    summary = summary_reader(container, database, user)
    columns = columns_reader(container, database, user)
    require(AUTHORITY_TABLES <= summary.keys() and AUTHORITY_TABLES <= columns.keys(), "Java authority tables missing from joint backup")
    authority, cluster = observe_java_authority(container,database,user,dataset)
    agent = observe(container,user,dataset)
    require(agent["marker"]["dataset_id"] == dataset and observe_agent_cluster(container,user) == cluster,
            "Java and Agent are not the same current local cluster/dataset")
    require_no_other_java_clients(container, database, user)
    require_no_other_agent_clients(container, user)
    require(actual_stopped(deployed), "Java or Agent writer restarted during joint recovery-point observation")
    return {"java_summary":summary,"java_columns":columns,"java_authority":authority,"source_cluster_sha256":cluster,"agent":agent}


def receipt_document(folder, point):
    marker = point["agent"]["marker"]
    authority = point["java_authority"]
    require(sha_text(marker["dataset_id"]) == authority["dataset_sha256"], "Joint source dataset differs")
    return {"schema":SCHEMA,"cross_database_atomic":False,"requires_all_writers_quiescent":True,
            "source_cluster_sha256":point["source_cluster_sha256"],"java_authority":authority,
            "java_summary_sha256":digest(folder/"database-summary.json"),
            "java_columns_sha256":digest(folder/"database-columns.json"),
            "agent_summary_sha256":digest(folder/"agent-database-summary.json"),
            "agent_mutation_revision":marker["mutation_revision"],"agent_enrollment_state":marker["enrollment_state"]}


def write_receipt(folder, point):
    folder=Path(folder)
    document=receipt_document(folder,point)
    path=folder/FILENAME
    with path.open("xb") as f:
        f.write(canonical(document))
    return {"schema":SCHEMA,"path":FILENAME,"sha256":digest(path)}


def validate_receipt(folder, manifest):
    folder=Path(folder); entry=manifest.get("joint_recovery"); hashes=manifest["sha256"]
    require(isinstance(entry,dict) and set(entry)=={"schema","path","sha256"} and entry["schema"]==SCHEMA
            and entry["path"]==FILENAME and valid_sha(entry["sha256"])
            and entry["sha256"]==hashes.get(FILENAME),"Missing exact joint recovery point binding")
    file=folder/FILENAME;require(file.is_file() and not file.is_symlink() and 0<file.stat().st_size<=65536
                                 and digest(file)==entry["sha256"],"Joint recovery receipt bytes differ")
    raw=file.read_bytes(); doc=json.loads(raw,object_pairs_hook=unique_json)
    keys={"schema","cross_database_atomic","requires_all_writers_quiescent","source_cluster_sha256","java_authority",
          "java_summary_sha256","java_columns_sha256","agent_summary_sha256","agent_mutation_revision","agent_enrollment_state"}
    require(isinstance(doc,dict) and set(doc)==keys and canonical(doc)==raw and doc["schema"]==SCHEMA
           and doc["cross_database_atomic"] is False and doc["requires_all_writers_quiescent"] is True
           and valid_sha(doc["source_cluster_sha256"]),"Unsupported joint recovery-point evidence")
    for field,name in (("java_summary_sha256","database-summary.json"),("java_columns_sha256","database-columns.json"),
                       ("agent_summary_sha256","agent-database-summary.json")):
        require(valid_sha(doc[field]) and doc[field]==hashes.get(name) and digest(folder/name)==doc[field],
                "Joint recovery point does not bind both database summary materials")
    authority=doc["java_authority"]
    require(isinstance(authority,dict) and set(authority)==AUTHORITY_KEYS and valid_sha(authority["dataset_sha256"])
            and all(type(authority[k]) is int and authority[k]>=0 for k in AUTHORITY_KEYS-{"dataset_sha256"})
            and authority["history_delete_high_water"]<=authority["history_job_high_water"],"Invalid Java authority watermarks")
    marker=json.loads((folder/"agent-database-summary.json").read_text(encoding="utf-8"))["marker"]
    require(type(doc["agent_mutation_revision"]) is int and doc["agent_mutation_revision"]>=0
            and doc["agent_mutation_revision"]==marker["mutation_revision"]
            and doc["agent_enrollment_state"]==marker["enrollment_state"]
            and sha_text(marker["dataset_id"])==authority["dataset_sha256"],"Joint Agent marker differs")
    return doc


def verify_restored_point(folder,manifest,container,database,user):
    from backup_agent_database import require_no_other_agent_clients,observe
    folder=Path(folder);expected=validate_receipt(folder,manifest)
    agent_expected=json.loads((folder/"agent-database-summary.json").read_text(encoding="utf-8"));dataset=agent_expected["marker"]["dataset_id"]
    require_no_other_java_clients(container,database,user);require_no_other_agent_clients(container,user)
    require(database_summary(container,database,user)==json.loads((folder/"database-summary.json").read_text(encoding="utf-8"))
            and database_columns(container,database,user)==json.loads((folder/"database-columns.json").read_text(encoding="utf-8")),"Restored Java rows or columns differ from joint point")
    authority,cluster=observe_java_authority(container,database,user,dataset)
    require(authority==expected["java_authority"] and cluster!=expected["source_cluster_sha256"]
            and observe_agent_cluster(container,user)==cluster and observe(container,user,dataset)==agent_expected,
            "Restored Java/Agent joint point or independent clone identity differs")
    require_no_other_java_clients(container,database,user);require_no_other_agent_clients(container,user)
    return {"rows_and_authority_match":True,"same_restored_cluster":True,"source_cluster_distinct":True,
            "cross_database_atomic":False,"application_retrieval_verified":False}

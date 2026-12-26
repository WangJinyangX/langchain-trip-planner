"""Independent opt-in readback of an already prepared synthetic joint restore.

Ordinary tests are pure. The actual test is deliberately skipped unless a
separate authorized operator has supplied exact disposable hosted fixture
identities and completed the supported backup/restore operations. It creates,
starts, stops, restores or deletes nothing. It cannot authorize its own run.
Actual user/application HTTP, provider calls, and operational writer fencing
remain separate mandatory acceptance items, not implied by database readback.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import traceback

import pytest

SCHEMA = "trip-joint-restore-integration-fixture/v1"
RUN = "AGENT_DB_JOINT_TEST_RUN"
DESCRIPTOR = "AGENT_DB_JOINT_TEST_DESCRIPTOR"
DESCRIPTOR_SHA = "AGENT_DB_JOINT_TEST_DESCRIPTOR_SHA256"
OWNER = "trip"
REPOSITORY = "WangJinyangX/langchain-trip-planner"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def exact_hex(value, size):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value) is not None


def positive_int(value):
    return type(value) is int and 0 < value <= 2**63 - 1


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def exact_keys(value, keys):
    return isinstance(value, dict) and set(value) == set(keys)


def unique_json(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate fixture descriptor key")
        result[key] = value
    return result


def ordinary_relative(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", value):
        return False
    return all(part not in {".", ".."} for part in value.split("/"))


def project_name(nonce):
    return f"trip-joint-src-{nonce}"


def restore_project(nonce):
    return f"trip-final-restore-{nonce}"


def spec_peer(spec, nonce, *, source):
    require(exact_keys(spec, {"container_id", "network_id", "volume", "network", "writers", "network_members"}),
            "Invalid disposable peer descriptor")
    require(exact_hex(spec["container_id"], 64) and exact_hex(spec["network_id"], 64), "Invalid peer identities")
    if source:
        project = project_name(nonce)
        require(isinstance(spec["volume"], str) and re.fullmatch(re.escape(project) + r"_[a-z0-9_-]+", spec["volume"]),
                "Source data volume is not fixture-specific")
        require(isinstance(spec["network"], str) and re.fullmatch(re.escape(project) + r"_[a-z0-9_-]+", spec["network"]),
                "Source network is not fixture-specific")
        roles = {"backend", "agent"}
    else:
        require(spec["volume"] == f"trip-final-restore-data-{nonce}" and spec["network"] == restore_project(nonce),
                "Restore target is not the exact normal isolated clone")
        # At this acceptance checkpoint the normal restore has verified its
        # baseline backend; application Agent startup is a later separate step.
        roles = {"backend"}
    require(exact_keys(spec["writers"], roles) and all(exact_hex(v, 64) for v in spec["writers"].values()),
            "Expected only the known synthetic writer identities")
    owned = {spec["container_id"], *spec["writers"].values()}
    require(len(owned) == len(roles) + 1, "Repeated peer or writer identity")
    members = spec["network_members"]
    require(isinstance(members, list) and all(exact_hex(x, 64) for x in members)
            and len(set(members)) == len(members) and spec["container_id"] in members
            and set(members) <= owned, "Unaccounted peer on maintenance network")
    return owned


def fixture_spec(value, *, commit, run_id):
    require(exact_keys(value, {"schema", "source_commit", "run_id", "source_nonce", "target_nonce", "dataset_id",
                               "postgres_image_id", "source", "target", "business"}), "Invalid fixture descriptor shape")
    require(value["schema"] == SCHEMA and exact_hex(commit, 40) and value["source_commit"] == commit
            and isinstance(run_id, str) and re.fullmatch(r"[0-9]{1,20}", run_id) is not None
            and value["run_id"] == run_id, "Fixture does not bind the exact authorized hosted run")
    src, dst = value["source_nonce"], value["target_nonce"]
    require(exact_hex(src, 12) and exact_hex(dst, 12) and src != dst, "Independent fixture nonces required")
    require(value["dataset_id"] == f"synthetic-trip-joint-{src}", "Expected only the new synthetic dataset")
    image = value["postgres_image_id"]
    require(isinstance(image, str) and image.startswith("sha256:") and exact_hex(image[7:], 64),
            "Expected a verified immutable PostgreSQL candidate image")
    source_ids = spec_peer(value["source"], src, source=True)
    target_ids = spec_peer(value["target"], dst, source=False)
    require(not source_ids & target_ids and value["source"]["network_id"] != value["target"]["network_id"],
            "Source and restore must be independent disposable resources")
    b = value["business"]
    require(exact_keys(b, {"retained", "other_owner", "deleted", "document"}), "Invalid synthetic business scope")
    for key in ("retained", "other_owner"):
        row = b[key]
        require(exact_keys(row, {"user_id", "record_id", "version"}) and all(positive_int(n) for n in row.values()),
                "Expected typed synthetic retained record identity")
    dead, doc = b["deleted"], b["document"]
    require(exact_keys(dead, {"user_id", "record_id", "job_id"}) and all(positive_int(n) for n in dead.values()),
            "Expected typed completed deletion identity")
    require(exact_keys(doc, {"document_id", "version", "upload_member", "upload_sha256"})
            and positive_int(doc["document_id"]) and positive_int(doc["version"])
            and ordinary_relative(doc["upload_member"]) and exact_hex(doc["upload_sha256"], 64),
            "Expected one explicit synthetic published document/upload")
    require(b["retained"]["user_id"] == dead["user_id"] != b["other_owner"]["user_id"]
            and len({b["retained"]["record_id"], b["other_owner"]["record_id"], dead["record_id"]}) == 3,
            "Actual Java trip IDs must be distinct and span two synthetic owners")
    return value


def fixture_from_environment(env=os.environ):
    names = (RUN, DESCRIPTOR, DESCRIPTOR_SHA)
    if not any(env.get(name) for name in names):
        pytest.skip("Actual joint restore integration fixture was not provisioned or authorized")
    require(env.get(RUN) == "1" and all(env.get(name) for name in names), "Incomplete explicit actual-fixture opt-in")
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("GITHUB_REPOSITORY") == REPOSITORY and env.get("GITHUB_RUN_ATTEMPT") == "1",
            "Only an explicitly prepared first-attempt hosted synthetic fixture is supported")
    # The explicit operator opt-in is a prerequisite, not authority conveyed
    # by an untrusted descriptor. No endpoint, password or command is accepted.
    runner_temp = Path(env["RUNNER_TEMP"]).resolve(strict=True)
    path = Path(env[DESCRIPTOR])
    require(path.is_absolute() and path.name == "fixture.json" and not path.is_symlink()
            and path.resolve(strict=True) == path.absolute() and path.is_relative_to(runner_temp)
            and path.is_file() and 0 < path.stat().st_size <= 32 * 1024, "Expected bounded own-run fixture descriptor")
    data = path.read_bytes()
    require(exact_hex(env[DESCRIPTOR_SHA], 64) and sha(data) == env[DESCRIPTOR_SHA], "Fixture descriptor checksum differs")
    value = fixture_spec(json.loads(data, object_pairs_hook=unique_json), commit=env["GITHUB_SHA"], run_id=env["GITHUB_RUN_ID"])
    require(path.parent.name == f"trip-joint-test-{value['source_nonce']}-{value['target_nonce']}"
            and path.parent.parent == runner_temp, "Expected exact isolated dual fixture directory")
    return value, path.parent


def peer_identity(spec, *, source):
    nonce = spec["source_nonce"] if source else spec["target_nonce"]
    peer = spec["source"] if source else spec["target"]
    project = project_name(nonce) if source else "trip-final-restore"
    name = f"{project}-postgres-1" if source else f"trip-final-restore-pg-{nonce}"
    role = "postgres" if source else "restore-postgres"
    return peer, project, name, role


def check_database_container(spec, observation, *, source):
    peer, project, name, role = peer_identity(spec, source=source)
    require(observation["id"] == peer["container_id"] and observation["name"] == "/" + name
            and observation["image"] == spec["postgres_image_id"] and observation["project"] == project
            and observation["service"] == role and observation["running"] is True,
            "Actual database container is not the exact authorized synthetic peer")
    # Both normal Compose and the supported restore must use dedicated data
    # volumes. Reject any bind/extra mounts rather than inspect their contents.
    require(observation["mounts"] == [{"Type": "volume", "Name": peer["volume"],
                                        "Destination": "/var/lib/postgresql/data", "RW": True}],
            "Peer uses unexpected or non-private mounts")
    require(observation["networks"] == [peer["network"]], "Peer has unexpected network membership")
    bindings = observation["ports"] or {}
    require(isinstance(bindings, dict) and set(bindings) <= {"5432/tcp"}, "Unexpected peer published port")
    for item in (bindings.get("5432/tcp") or []):
        require(item.get("HostIp") == "127.0.0.1" and str(item.get("HostPort", "")).isdigit()
                and 1 <= int(item["HostPort"]) <= 65535, "Peer port is not private loopback")


def check_network(spec, observation, *, source):
    peer, project, _, _ = peer_identity(spec, source=source)
    require(observation["id"] == peer["network_id"] and observation["name"] == peer["network"]
            and observation["internal"] is True and set(observation["members"]) == set(peer["network_members"]),
            "Unexpected network identity or additional peer")
    labels = observation["labels"] or {}
    require((labels.get("com.docker.compose.project") == project if source
             else labels.get("codex.task") == "trip-planner-final"), "Network does not belong to the declared isolated fixture")


def check_writer(spec, role, observation, *, source):
    peer, project, _, _ = peer_identity(spec, source=source)
    nonce = spec["target_nonce"]
    name = f"{project}-{role}-1" if source else f"trip-final-restore-backend-{nonce}"
    service = role if source else "restore-backend"
    require(observation["id"] == peer["writers"][role] and observation["name"] == "/" + name
            and observation["project"] == project and observation["service"] == service
            and observation["running"] is False, "Named synthetic write service is not actually stopped")


# Future actual readback uses only the existing owned metadata plane. These
# fixed commands inspect restricted fields; no config Env, credentials, logs,
# network relay, user-selected SQL or arbitrary Docker operation is accepted.
def metadata_run(arguments):
    process = subprocess.run(["docker", *arguments], capture_output=True, check=False, timeout=30)
    require(process.returncode == 0 and len(process.stdout) <= 1024 * 1024, "Owned fixture metadata inspection failed")
    return process.stdout


def inspect_fields(kind, identity, expressions, *, run=metadata_run):
    raw = run(["inspect", "--type", kind, "--format", "\n".join("{{json " + x + "}}" for x in expressions), identity])
    values = [json.loads(line) for line in raw.decode("utf-8").splitlines()]
    require(len(values) == len(expressions), "Unexpected fixture metadata shape")
    return values


def container_fields(identity, *, database, run=metadata_run):
    require(exact_hex(identity, 64), "Expected full synthetic container ID")
    fields = [".Id", ".Name", ".Image", '(index .Config.Labels "com.docker.compose.project")',
              '(index .Config.Labels "com.docker.compose.service")', ".State.Running"]
    keys = ["id", "name", "image", "project", "service", "running"]
    if database:
        fields.extend([".Mounts", ".NetworkSettings.Networks", ".NetworkSettings.Ports"])
        keys.extend(["mounts", "networks", "ports"])
    value = dict(zip(keys, inspect_fields("container", identity, fields, run=run)))
    if database:
        value["mounts"] = [{k: m[k] for k in ("Type", "Name", "Destination", "RW") if k in m}
                           for m in value["mounts"]]
        value["networks"] = sorted(value["networks"])
    return value


def guard_actual_peer(spec, *, source, run=metadata_run):
    peer, _, _, _ = peer_identity(spec, source=source)
    check_database_container(spec, container_fields(peer["container_id"], database=True, run=run), source=source)
    network = dict(zip(["id", "name", "internal", "labels", "members"],
                       inspect_fields("network", peer["network_id"], [".Id", ".Name", ".Internal", ".Labels", ".Containers"], run=run)))
    network["members"] = sorted(network["members"] or {})
    check_network(spec, network, source=source)
    name, driver, labels = inspect_fields("volume", peer["volume"], [".Name", ".Driver", ".Labels"], run=run)
    require(name == peer["volume"] and driver == "local"
            and ((labels or {}).get("com.docker.compose.project") == project_name(spec["source_nonce"]) if source
                 else (labels or {}).get("codex.task") == "trip-planner-final"), "Synthetic own data volume identity differs")
    for role, identity in peer["writers"].items():
        check_writer(spec, role, container_fields(identity, database=False, run=run), source=source)


def read_json_bounded(path, limit=4 * 1024 * 1024):
    require(path.resolve(strict=True) == path.absolute() and path.is_file() and not path.is_symlink()
            and 0 < path.stat().st_size <= limit, "Unexpected synthetic evidence member")
    return json.loads(path.read_bytes(), object_pairs_hook=unique_json)


def check_restore_report(report, spec):
    require(report.get("passed") is True and report.get("stage") == "complete"
            and report.get("checksums_verified") is True and report.get("production_configuration_changed") is False
            and report.get("restored_java_ready") is True, "Supported isolated restore did not finish")
    _, _, target, _ = peer_identity(spec, source=False)
    require(report.get("network") == spec["target"]["network"] and target in report.get("containers", [])
            and report.get("object_restore_network_egress") is False, "Unexpected restore resource ownership or external mode")
    expected = {"rows_and_authority_match": True, "same_restored_cluster": True, "source_cluster_distinct": True,
                "cross_database_atomic": False, "application_retrieval_verified": False}
    require(report.get("joint_recovery") == expected, "Actual pre-start restored point was not independently verified")
    agent = report.get("agent_database") or {}
    roles = agent.get("roles") or {}
    require(agent.get("table_count") == 13 and agent.get("all_binary_table_fingerprints_verified") is True
            and roles.get("new_roles_created") is True and roles.get("actual_runtime_and_migration_readonly_verified") is True
            and roles.get("runtime_cannot_change_enrollment_receipt") is True
            and roles.get("private_clone_credentials_only") is True
            and roles.get("agent_service_startup_verified") is False and report.get("agent_runtime_ready") is False,
            "Restore roles or explicit pre-application boundary differs")


def check_marker_identity(container, database, dataset, *, sql):
    # Query only fixed marker and catalog metadata before any wider read.
    marker_table = "agent_storage.dataset" if database == "trip_agent" else "deployment_identity"
    predicate = "singleton" if database == "trip_agent" else "id=1"
    require(database in {"trip", "trip_restore", "trip_agent"}, "Unexpected database scope")
    raw = json.loads(sql(container, database, f"""SELECT json_build_object(
        'database',current_database(),'role',current_user,'server',current_setting('server_version_num')::int,
        'cluster',(SELECT system_identifier::text FROM pg_control_system()),
        'dataset',(SELECT dataset_id FROM {marker_table} WHERE {predicate}))""", OWNER))
    require(exact_keys(raw, {"database", "role", "server", "cluster", "dataset"}) and raw["database"] == database
            and raw["role"] == OWNER and raw["server"] == 170012 and raw["dataset"] == dataset
            and isinstance(raw["cluster"], str) and re.fullmatch(r"[0-9]{1,20}", raw["cluster"]),
            "Actual local owner/version/dataset marker differs")
    return sha(raw["cluster"].encode())


def readout_clusters(spec, *, sql):
    clusters = []
    for source, database in ((True, "trip"), (False, "trip_restore")):
        peer, _, _, _ = peer_identity(spec, source=source)
        java = check_marker_identity(peer["container_id"], database, spec["dataset_id"], sql=sql)
        agent = check_marker_identity(peer["container_id"], "trip_agent", spec["dataset_id"], sql=sql)
        require(java == agent, "The two business databases are not on the same actual fixture cluster")
        clusters.append(java)
    require(clusters[0] != clusters[1], "Source and target have the same actual PostgreSQL system identity")
    return tuple(clusters)



def restore_predicate(definition):
    # pg_dump/restore on PostgreSQL 17 can move a varchar array's text[]
    # cast to each element. Only recognize the two observed literal forms.
    prefix, separator, body = definition.partition(" = ANY (")
    if not separator:
        return definition
    if re.fullmatch(r"CHECK \([a-z_][a-z_0-9]*::text", prefix):
        start, end, cast = "ARRAY[", "]::text[]))", "{}::text"
    elif re.fullmatch(r"CREATE (?:UNIQUE )?INDEX \w+ ON public\.\w+ USING btree "
                      r"\(\w+(?:, \w+)*\) WHERE \(\(status\)::text", prefix):
        start, end, cast = "(ARRAY[", "])::text[]))", "({})::text"
    else:
        return definition
    if not body.startswith(start) or not body.endswith(end):
        return definition
    values = body[len(start):-len(end)].split(", ")
    if not all(re.fullmatch(r"'[a-z0-9_]+'::character varying", value) for value in values):
        return definition
    return prefix + separator + "ARRAY[" + ", ".join(cast.format(v) for v in values) + "]))"


def java_catalog_snapshot(container,database,*,sql):
    # Compare actual table/column types, defaults, constraints, indexes and
    # sequence positions independently of the legacy Java row-summary digest.
    value=json.loads(sql(container,database,"""SELECT json_build_object(
      'columns',(SELECT json_agg(c ORDER BY table_name,ordinal_position) FROM
          (SELECT table_name,column_name,ordinal_position,data_type,udt_name,is_nullable,column_default,identity_generation
             FROM information_schema.columns WHERE table_schema='public') c),
      'constraints',(SELECT json_agg(c ORDER BY table_name,name) FROM
          (SELECT cl.relname AS table_name,co.conname AS name,pg_get_constraintdef(co.oid,true) AS definition
             FROM pg_constraint co JOIN pg_class cl ON cl.oid=co.conrelid
             JOIN pg_namespace n ON n.oid=cl.relnamespace WHERE n.nspname='public') c),
      'indexes',(SELECT json_agg(i ORDER BY tablename,indexname) FROM
          (SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public') i),
      'sequences',(SELECT json_agg(s ORDER BY sequencename) FROM
          (SELECT sequencename,data_type,start_value,min_value,max_value,increment_by,cycle,cache_size
             FROM pg_sequences WHERE schemaname='public') s))""", OWNER))
    require(exact_keys(value,{"columns","constraints","indexes","sequences"})
            and all(isinstance(value[k],list) and value[k] for k in value), "Expected complete current Java catalog evidence")
    for key, field in (("constraints", "definition"), ("indexes", "indexdef")):
        for item in value[key]:
            item[field] = restore_predicate(item[field])
    sequence_states={}
    for row in value["sequences"]:
        name=row["sequencename"]
        require(isinstance(name,str) and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}",name)
                and name not in sequence_states, "Unexpected Java sequence identifier")
        state=json.loads(sql(container,database,
            f'''SELECT json_build_object('last_value',last_value,'is_called',is_called) FROM public."{name}"''', OWNER))
        require(exact_keys(state,{"last_value","is_called"}) and type(state["last_value"]) is int
                and type(state["is_called"]) is bool, "Unexpected actual sequence state")
        sequence_states[name]=state
    value["sequence_states"]=sequence_states
    return value

def role_readback(container, *, sql):
    result = json.loads(sql(container, "trip_agent", """SELECT json_agg(json_build_object(
      'role',rolname,'login',rolcanlogin,'limited',NOT(rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls),
      'connect',has_database_privilege(rolname,'trip_agent','CONNECT'),
      'chunk_read',has_table_privilege(rolname,'agent_storage.index_chunk','SELECT'),
      'receipt_write',has_table_privilege(rolname,'agent_storage.legacy_migration_receipt','INSERT'),
      'marker_write',has_column_privilege(rolname,'agent_storage.dataset','enrollment_state','UPDATE'),
      'legacy_write',has_table_privilege(rolname,'agent_storage.legacy_import','INSERT')) ORDER BY rolname)
      FROM pg_roles WHERE rolname IN ('trip_agent_runtime','trip_agent_migrator')""", OWNER))
    expected = [{"role":role,"login":True,"limited":True,"connect":True,"chunk_read":True,
                 "receipt_write":False,"marker_write":False,"legacy_write":role=="trip_agent_migrator"}
                for role in ("trip_agent_migrator","trip_agent_runtime")]
    require(result == expected, "Actual dedicated Agent role grants differ")
    # This owner-side catalog readback includes no password material. Real
    # independent login/read-only grant checks remain in supported restore_roles.
    return result


def java_business_snapshot(container, database, spec, *, sql):
    b = spec["business"]
    retained, other, dead, doc = (b[k] for k in ("retained", "other_owner", "deleted", "document"))
    ids = [retained["record_id"], other["record_id"], dead["record_id"]]
    # All interpolated values are previously validated positive integer fixture
    # IDs. No user-provided query, content, secret or network address is used.
    require(all(positive_int(n) for n in (*ids, dead["job_id"], doc["document_id"])), "Invalid readback IDs")
    rows = ",".join(map(str, ids))
    return json.loads(sql(container,database,f"""SELECT json_build_object(
      'trips',(SELECT COALESCE(json_agg(json_build_object('record_id',id,'user_id',user_id,'version',version,
         'current_not_draft',COALESCE((quality_json::jsonb)->>'outcome','') <> 'draft') ORDER BY id),'[]'::json)
         FROM trip_records WHERE id IN ({rows})),
      'delete_job',(SELECT row_to_json(j) FROM (SELECT id AS job_id,record_id,user_id,operation,status
          FROM rag_sync_jobs WHERE id={dead['job_id']}) j),
      'document',(SELECT row_to_json(d) FROM (SELECT id AS document_id,version,status,sha256 AS upload_sha256
          FROM knowledge_documents WHERE id={doc['document_id']}) d))""",OWNER))


def agent_business_snapshot(container, spec, *, sql):
    b = spec["business"]
    retained, other, dead, doc = (b[k] for k in ("retained", "other_owner", "deleted", "document"))
    require(all(positive_int(x) for x in (retained["record_id"], retained["user_id"], retained["version"],
            other["record_id"], other["user_id"], other["version"], dead["record_id"], dead["user_id"],
            doc["document_id"], doc["version"])), "Invalid index observation IDs")
    def history_count(row):
        return f"""(SELECT count(*) FROM agent_storage.index_chunk c JOIN agent_storage.active_index a
            ON a.generation_id=c.generation_id AND a.family=c.family
            WHERE c.family='trip_history' AND c.history_user_id={row['user_id']}
            AND c.history_record_id={row['record_id']} AND c.dimensions=3072
            AND (convert_from(c.metadata_canonical,'UTF8')::json)->>'record_version'='{row['version']}'
            AND json_typeof((convert_from(c.metadata_canonical,'UTF8')::json)->'record_version')='number')"""
    def wrong_owner(row):
        return f"""(SELECT count(*) FROM agent_storage.index_chunk c WHERE c.family='trip_history'
            AND c.history_record_id={row['record_id']} AND c.history_user_id<>{row['user_id']})"""
    return json.loads(sql(container,"trip_agent",f"""SELECT json_build_object(
      'active_families',(SELECT json_agg(family ORDER BY family) FROM agent_storage.active_index),
      'retained_current_rows',{history_count(retained)}, 'other_current_rows',{history_count(other)},
      'retained_wrong_owner_rows',{wrong_owner(retained)}, 'other_wrong_owner_rows',{wrong_owner(other)},
      'deleted_any_generation_rows',(SELECT count(*) FROM agent_storage.index_chunk c WHERE c.family='trip_history'
        AND (c.history_record_id={dead['record_id']} OR c.metadata->>'record_id'='{dead['record_id']}')),
      'command',(SELECT row_to_json(p) FROM (SELECT version,complete FROM agent_storage.index_command
        WHERE identity=format('history:%s:%s',{dead['user_id']},{dead['record_id']})) p),
      'erasure',(SELECT row_to_json(e) FROM (SELECT version,reason FROM agent_storage.index_erasure
        WHERE identity=format('history:%s:%s',{dead['user_id']},{dead['record_id']})) e),
      'published_current_rows',(SELECT count(*) FROM agent_storage.index_chunk c JOIN agent_storage.active_index a
        ON a.generation_id=c.generation_id AND a.family=c.family WHERE c.family='trip_knowledge' AND c.dimensions=3072
        AND (convert_from(c.metadata_canonical,'UTF8')::json)->>'document_id'='{doc['document_id']}'
        AND json_typeof((convert_from(c.metadata_canonical,'UTF8')::json)->'document_id')='number'
        AND (convert_from(c.metadata_canonical,'UTF8')::json)->>'document_version'='{doc['version']}'
        AND json_typeof((convert_from(c.metadata_canonical,'UTF8')::json)->'document_version')='number'))""",OWNER))


def check_business_point(spec, java, agent):
    b = spec["business"]
    retained, other, dead, doc = (b[k] for k in ("retained", "other_owner", "deleted", "document"))
    expected = sorted([{**row,"current_not_draft":True} for row in (retained,other)],key=lambda row:row["record_id"])
    require(java.get("trips") == expected, "Current synthetic trips or authoritative owner/version differ")
    require(java.get("delete_job") == {**dead,"operation":"delete","status":"succeeded"},
            "The expected actual completed Java deletion outbox identity differs")
    require(java.get("document") == {"document_id":doc["document_id"],"version":doc["version"],
                                      "status":"published","upload_sha256":doc["upload_sha256"]},
            "Published document identity or expected upload bytes differ")
    require(agent.get("active_families") == ["trip_history","trip_knowledge"], "Incomplete active generation pair")
    for key in ("retained_current_rows","other_current_rows","published_current_rows"):
        require(positive_int(agent.get(key)), "Expected nonempty typed current-version active index rows")
    for key in ("retained_wrong_owner_rows","other_wrong_owner_rows","deleted_any_generation_rows"):
        require(type(agent.get(key)) is int and agent[key] == 0, "Unexpected owner or retired synthetic index rows")
    require(agent.get("command") == {"version":dead["job_id"],"complete":True}
            and agent.get("erasure") == {"version":dead["job_id"],"reason":"versioned_command"},
            "Actual Agent completed deletion ledger differs from Java outbox job version")


def verify_upload(backup, restored, document):
    name = document["upload_member"]
    expected = document["upload_sha256"]
    require(ordinary_relative(name) and exact_hex(expected,64), "Invalid synthetic upload member")
    found = []
    with tarfile.open(backup/"knowledge_uploads.tar", "r:*") as archive:
        for member in archive:
            if PurePosixPath(member.name).as_posix() != name:
                continue
            require(member.isfile() and 0 < member.size <= 1024 * 1024, "Expected a bounded ordinary synthetic upload")
            with archive.extractfile(member) as stream:
                found.append(sha(stream.read()))
    require(found == [expected], "Backup expected upload not exact")
    path = restored/"knowledge_uploads"/name
    require(path.resolve(strict=True) == path.absolute() and path.is_file() and not path.is_symlink()
            and 0 < path.stat().st_size <= 1024 * 1024 and sha(path.read_bytes()) == expected,
            "Actual restored expected upload bytes differ")


def observe_point(container, database, spec, *, joint, agent_backup, assets):
    joint.require_no_other_java_clients(container,database,OWNER)
    agent_backup.require_no_other_agent_clients(container,OWNER)
    authority,cluster = joint.observe_java_authority(container,database,OWNER,spec["dataset_id"])
    require(joint.observe_agent_cluster(container,OWNER) == cluster, "Current Java and Agent cluster identities differ")
    point = {"java_summary":assets.database_summary(container,database,OWNER),
             "java_columns":assets.database_columns(container,database,OWNER),"java_authority":authority,
             "source_cluster_sha256":cluster,"agent":agent_backup.observe(container,OWNER,spec["dataset_id"])}
    joint.require_no_other_java_clients(container,database,OWNER)
    agent_backup.require_no_other_agent_clients(container,OWNER)
    return point


def check_source_manifest_point(point, backup, manifest, *, joint):
    receipt = joint.validate_receipt(backup,manifest)
    require(point["java_summary"] == read_json_bounded(backup/"database-summary.json")
            and point["java_columns"] == read_json_bounded(backup/"database-columns.json")
            and point["agent"] == read_json_bounded(backup/"agent-database-summary.json")
            and point["java_authority"] == receipt["java_authority"]
            and point["source_cluster_sha256"] == receipt["source_cluster_sha256"], "Source no longer matches sealed common maintenance point")
    require(len(point["agent"]["fingerprints"]) == 13 and point["agent"]["binary_copy_exact"] is True,
            "Incomplete Agent full binary evidence")


def test_actual_disposable_joint_restore_readback():
    phase = {"name": "descriptor"}
    try:
        spec, root = fixture_from_environment()
        phase["name"] = "owned disposable resource validation"
        actual_joint_readback(spec, root, phase)
    except Exception as error:
        # Do not surface raw PostgreSQL/Docker diagnostics, descriptor paths,
        # private archive names, or any unexpected credential material.
        line = 0
        for frame, number in traceback.walk_tb(error.__traceback__):
            if frame.f_code.co_filename == __file__ and frame.f_code is not require.__code__:
                line = number
        raise RuntimeError(f"Joint readback L{line} ({type(error).__name__}) at {phase['name']}") from None


def actual_joint_readback(spec, root, phase):
    # Real execution is a FUTURE separately approved action. Verify both
    # disposable resource identities before reading any database or archive.
    guard_actual_peer(spec,source=True)
    guard_actual_peer(spec,source=False)
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"scripts"))
    import backup_agent_database as agent_backup
    import deployment_assets as assets
    import joint_backup_point as joint
    source = spec["source"]["container_id"]
    target = spec["target"]["container_id"]
    phase["name"] = "verified original backup and normal restore report"
    backup, restored = root/"backup", root/"restored"
    for directory in (backup,restored):
        require(directory.resolve(strict=True) == directory.absolute() and directory.is_dir() and not directory.is_symlink(),
                "Expected own disposable backup and restored directories")
    manifest = assets.validate_manifest(backup)
    require(manifest["schema"] == "Java/Flyway-AgentPG-v3" and manifest["project"] == project_name(spec["source_nonce"])
            and manifest["database"] == "trip" and manifest["database_user"] == OWNER
            and manifest["images"]["postgres"] == spec["postgres_image_id"] and not manifest.get("object_snapshot"),
            "Expected this exact local synthetic project backup, no external object service")
    check_restore_report(read_json_bounded(restored/"restore-report.json"),spec)
    phase["name"] = "read-only paired dataset and cluster identity"
    clusters = readout_clusters(spec,sql=assets.sql)
    phase["name"] = "complete source and separately restored table point"
    source_before = observe_point(source,"trip",spec,joint=joint,agent_backup=agent_backup,assets=assets)
    check_source_manifest_point(source_before,backup,manifest,joint=joint)
    assert source_before["source_cluster_sha256"] == clusters[0]
    target_point = joint.verify_restored_point(backup,manifest,target,"trip_restore",OWNER)
    assert target_point == {"rows_and_authority_match":True,"same_restored_cluster":True,"source_cluster_distinct":True,
                            "cross_database_atomic":False,"application_retrieval_verified":False}
    phase["name"] = "Java catalog, sequence and synthetic trip/index linkage"
    source_catalog = java_catalog_snapshot(source,"trip",sql=assets.sql)
    assert java_catalog_snapshot(target,"trip_restore",sql=assets.sql) == source_catalog
    source_business = (java_business_snapshot(source,"trip",spec,sql=assets.sql),agent_business_snapshot(source,spec,sql=assets.sql))
    target_business = (java_business_snapshot(target,"trip_restore",spec,sql=assets.sql),agent_business_snapshot(target,spec,sql=assets.sql))
    check_business_point(spec,*source_business)
    check_business_point(spec,*target_business)
    require(source_business == target_business,"Synthetic current business/index linkage changed on restore")
    phase["name"] = "dedicated role grants and expected upload"
    assert role_readback(source,sql=assets.sql) == role_readback(target,sql=assets.sql)
    verify_upload(backup,restored,spec["business"]["document"])
    phase["name"] = "unchanged independent source and target readback"
    # Both stores must remain quiescent and exact at the end of this readback.
    guard_actual_peer(spec,source=True)
    guard_actual_peer(spec,source=False)
    assert readout_clusters(spec,sql=assets.sql) == clusters
    assert java_catalog_snapshot(source,"trip",sql=assets.sql) == source_catalog
    assert java_catalog_snapshot(target,"trip_restore",sql=assets.sql) == source_catalog
    assert observe_point(source,"trip",spec,joint=joint,agent_backup=agent_backup,assets=assets) == source_before
    assert joint.verify_restored_point(backup,manifest,target,"trip_restore",OWNER) == target_point
    # No real application request has been issued here. The actual authorized
    # offline-provider business/Agent retrieval, writer-fencing evidence,
    # normal restore negative/cleanup, and upgrade remain separately required.


def sample_spec():
    """Only synthetic identifiers, no real resources or authorization."""
    src,dst="a"*12,"b"*12
    project=project_name(src)
    return {"schema":SCHEMA,"source_commit":"c"*40,"run_id":"1234","source_nonce":src,"target_nonce":dst,
            "dataset_id":f"synthetic-trip-joint-{src}","postgres_image_id":"sha256:"+"d"*64,
            "source":{"container_id":"1"*64,"network_id":"2"*64,"volume":project+"_data","network":project+"_private",
                      "writers":{"backend":"3"*64,"agent":"4"*64},"network_members":["1"*64]},
            "target":{"container_id":"5"*64,"network_id":"6"*64,"volume":f"trip-final-restore-data-{dst}",
                      "network":restore_project(dst),"writers":{"backend":"7"*64},"network_members":["5"*64]},
            "business":{"retained":{"user_id":7,"record_id":42,"version":2},
                        "other_owner":{"user_id":8,"record_id":43,"version":1},
                        "deleted":{"user_id":7,"record_id":99,"job_id":17},
                        "document":{"document_id":5,"version":4,"upload_member":"fixture/image.png",
                                    "upload_sha256":sha(b"synthetic upload")}}}


def test_pure_restored_varchar_array_preserves_predicate_identity():
    check = "CHECK (kind::text = ANY ("
    index = "CREATE UNIQUE INDEX job_live ON public.jobs USING btree (user_id, kind) WHERE ((status)::text = ANY ("
    for before, after in (
        (check + "ARRAY['queued'::character varying, 'running'::character varying]::text[]))",
         check + "ARRAY['queued'::character varying::text, 'running'::character varying::text]))"),
        (index + "(ARRAY['queued'::character varying, 'running'::character varying])::text[]))",
         index + "ARRAY[('queued'::character varying)::text, ('running'::character varying)::text]))"),
    ):
        assert restore_predicate(before) == after == restore_predicate(after)
        for changed in (
            before.replace("queued", "other"), before.replace("queued", "running").replace(", 'running'", ", 'queued'"),
            before.replace(" = ", " <> "), before.replace("character varying", "character"),
            before.replace("text[]", "varchar[]"), before.replace("'queued'", "lower('queued')"),
            before.replace("::text =", "::varchar ="), before + " NOT VALID", before.replace("kind", "owner"),
        ):
            assert restore_predicate(changed) != after


def test_pure_identity_accepts_only_explicit_synthetic_pair():
    spec=sample_spec()
    assert fixture_spec(spec,commit="c"*40,run_id="1234") == spec
    with pytest.raises(pytest.skip.Exception):
        fixture_from_environment({})
    with pytest.raises(ValueError):
        fixture_from_environment({RUN:"1"})
    with pytest.raises(ValueError):
        fixture_from_environment({RUN:"1",DESCRIPTOR:"untrusted",DESCRIPTOR_SHA:"d"*64})


@pytest.mark.parametrize("defect",["same_nonce","daily_dataset","same_container","same_network_id","foreign_volume",
                                   "foreign_network","foreign_member","role_mismatch","source_commit","run_id","repeat_trip",
                                   "string_record_id","upload_escape","unknown_authorization"])
def test_pure_identity_fail_closed(defect):
    spec=sample_spec()
    if defect=="same_nonce":spec["target_nonce"]=spec["source_nonce"]
    elif defect=="daily_dataset":spec["dataset_id"]="unrelated-dataset"
    elif defect=="same_container":spec["target"]["container_id"]=spec["source"]["container_id"]
    elif defect=="same_network_id":spec["target"]["network_id"]=spec["source"]["network_id"]
    elif defect=="foreign_volume":spec["source"]["volume"]="trip-planner-data"
    elif defect=="foreign_network":spec["target"]["network"]="daily-network"
    elif defect=="foreign_member":spec["source"]["network_members"].append("f"*64)
    elif defect=="role_mismatch":spec["source"]["writers"].pop("agent")
    elif defect=="source_commit":spec["source_commit"]="e"*40
    elif defect=="run_id":spec["run_id"]="999"
    elif defect=="repeat_trip":spec["business"]["deleted"]["record_id"]=42
    elif defect=="string_record_id":spec["business"]["retained"]["record_id"]="42"
    elif defect=="upload_escape":spec["business"]["document"]["upload_member"]="../unrelated.dat"
    elif defect=="unknown_authorization":spec["authorization"]=True
    with pytest.raises(ValueError):fixture_spec(spec,commit="c"*40,run_id="1234")


def sample_container(spec,source):
    peer,project,name,service=peer_identity(spec,source=source)
    return {"id":peer["container_id"],"name":"/"+name,"image":spec["postgres_image_id"],"project":project,
            "service":service,"running":True,"mounts":[{"Type":"volume","Name":peer["volume"],
                "Destination":"/var/lib/postgresql/data","RW":True}],"networks":[peer["network"]],"ports":{}}


@pytest.mark.parametrize("source",[True,False])
@pytest.mark.parametrize("defect",["none","wrong_id","wrong_name","wrong_image","foreign_mount","extra_network","public_port","stopped"])
def test_pure_guard_peer_actual_metadata(source,defect):
    spec=sample_spec();actual=sample_container(spec,source)
    if defect=="wrong_id":actual["id"]="e"*64
    elif defect=="wrong_name":actual["name"]="/daily-postgres"
    elif defect=="wrong_image":actual["image"]="sha256:"+"e"*64
    elif defect=="foreign_mount":actual["mounts"][0]["Name"]="unrelated-data"
    elif defect=="extra_network":actual["networks"].append("external-network")
    elif defect=="public_port":actual["ports"]={"5432/tcp":[{"HostIp":"0.0.0.0","HostPort":"5432"}]}
    elif defect=="stopped":actual["running"]=False
    if defect=="none":check_database_container(spec,actual,source=source)
    else:
        with pytest.raises(ValueError):check_database_container(spec,actual,source=source)


def test_pure_network_and_stopped_writer_identity():
    spec=sample_spec();peer,project,_,_=peer_identity(spec,source=True)
    actual={"id":peer["network_id"],"name":peer["network"],"internal":True,
            "members":peer["network_members"],"labels":{"com.docker.compose.project":project}}
    check_network(spec,actual,source=True)
    with pytest.raises(ValueError):check_network(spec,{**actual,"internal":False},source=True)
    with pytest.raises(ValueError):check_network(spec,{**actual,"members":[*actual["members"],"f"*64]},source=True)
    writer={"id":peer["writers"]["agent"],"name":f"/{project}-agent-1","project":project,
            "service":"agent","running":False}
    check_writer(spec,"agent",writer,source=True)
    with pytest.raises(ValueError):check_writer(spec,"agent",{**writer,"running":True},source=True)


def test_pure_inspect_fields_are_fixed_and_parse_without_env():
    captured=[]
    def fake(arguments):
        captured.append(arguments)
        return b'"fixed"\ntrue\n'
    assert inspect_fields("container","1"*64,[".Id",".State.Running"],run=fake)==["fixed",True]
    assert captured==[["inspect","--type","container","--format","{{json .Id}}\n{{json .State.Running}}","1"*64]]


@pytest.mark.parametrize("defect",["none","different_pair_cluster","same_source_cluster","wrong_marker","wrong_role"])
def test_pure_actual_cluster_observation_contract(defect):
    spec=sample_spec()
    def sql(container,database,query,role):
        assert container in {spec["source"]["container_id"],spec["target"]["container_id"]}
        assert database in {"trip","trip_restore","trip_agent"} and role==OWNER and query.lstrip().startswith("SELECT")
        source=container==spec["source"]["container_id"]
        cluster="123" if source or defect=="same_source_cluster" else "456"
        if defect=="different_pair_cluster" and database=="trip_agent":cluster="789"
        return json.dumps({"database":database,"role":"other" if defect=="wrong_role" else OWNER,"server":170012,
                           "cluster":cluster,"dataset":"unrelated" if defect=="wrong_marker" else spec["dataset_id"]})
    if defect=="none":assert readout_clusters(spec,sql=sql)==(sha(b"123"),sha(b"456"))
    else:
        with pytest.raises(ValueError):readout_clusters(spec,sql=sql)


def sample_business(spec):
    b=spec["business"]
    j={"trips":[{**b["retained"],"current_not_draft":True},{**b["other_owner"],"current_not_draft":True}],
       "delete_job":{**b["deleted"],"operation":"delete","status":"succeeded"},
       "document":{"document_id":5,"version":4,"status":"published","upload_sha256":b["document"]["upload_sha256"]}}
    a={"active_families":["trip_history","trip_knowledge"],"retained_current_rows":2,"other_current_rows":1,
       "published_current_rows":3,"retained_wrong_owner_rows":0,"other_wrong_owner_rows":0,"deleted_any_generation_rows":0,
       "command":{"version":17,"complete":True},"erasure":{"version":17,"reason":"versioned_command"}}
    return j,a


@pytest.mark.parametrize("defect",["none","retained_wrong_version","wrong_owner","deleted_still_java","pending_job",
                                   "old_erasure","incomplete_command","deleted_retained_generation","foreign_typed_scope",
                                   "missing_current_index","incomplete_pair","wrong_public_version","wrong_upload"])
def test_pure_business_point_rejects_missing_or_inconsistent_link(defect):
    spec=sample_spec();java,agent=sample_business(spec)
    if defect=="retained_wrong_version":java["trips"][0]["version"]+=1
    elif defect=="wrong_owner":java["trips"][0]["user_id"]=8
    elif defect=="deleted_still_java":java["trips"].append({"record_id":99,"user_id":7,"version":1,"current_not_draft":True})
    elif defect=="pending_job":java["delete_job"]["status"]="pending"
    elif defect=="old_erasure":agent["erasure"]["version"]=16
    elif defect=="incomplete_command":agent["command"]["complete"]=False
    elif defect=="deleted_retained_generation":agent["deleted_any_generation_rows"]=1
    elif defect=="foreign_typed_scope":agent["other_wrong_owner_rows"]=1
    elif defect=="missing_current_index":agent["retained_current_rows"]=0
    elif defect=="incomplete_pair":agent["active_families"]=["trip_history"]
    elif defect=="wrong_public_version":java["document"]["version"]+=1
    elif defect=="wrong_upload":java["document"]["upload_sha256"]="a"*64
    if defect=="none":check_business_point(spec,java,agent)
    else:
        with pytest.raises(ValueError):check_business_point(spec,java,agent)


def test_pure_role_and_catalog_queries_are_ordinary_readonly():
    spec=sample_spec();expected_roles=[{"role":r,"login":True,"limited":True,"connect":True,"chunk_read":True,
        "receipt_write":False,"marker_write":False,"legacy_write":r=="trip_agent_migrator"}
        for r in ("trip_agent_migrator","trip_agent_runtime")]
    catalog={"columns":[{"table_name":"trip_records","column_name":"id"}],
             "constraints":[{"table_name":"trip_records","name":"trip_records_pkey","definition":"PRIMARY KEY (id)"}],
             "indexes":[{"tablename":"trip_records","indexname":"trip_records_pkey",
                     "indexdef":"CREATE UNIQUE INDEX trip_records_pkey ON public.trip_records USING btree (id)"}],
             "sequences":[{"sequencename":"trip_records_id_seq"}]}
    seq={"last_value":44,"is_called":True}
    def sql(container,database,query,role):
        assert container==spec["source"]["container_id"] and role==OWNER
        assert query.lstrip().startswith("SELECT")
        if database=="trip_agent":return json.dumps(expected_roles)
        assert database=="trip"
        if "FROM pg_sequences" in query:return json.dumps(catalog)
        assert 'FROM public."trip_records_id_seq"' in query
        return json.dumps(seq)
    assert role_readback(spec["source"]["container_id"],sql=sql)==expected_roles
    actual=java_catalog_snapshot(spec["source"]["container_id"],"trip",sql=sql)
    assert actual=={**catalog,"sequence_states":{"trip_records_id_seq":seq}}
    expected_roles[1]["receipt_write"]=True
    with pytest.raises(ValueError):role_readback(spec["source"]["container_id"],sql=sql)


def test_pure_restore_report_is_not_claim_of_application_or_atomic_restore():
    spec=sample_spec();peer,_,target,_=peer_identity(spec,source=False)
    point={"rows_and_authority_match":True,"same_restored_cluster":True,"source_cluster_distinct":True,
           "cross_database_atomic":False,"application_retrieval_verified":False}
    roles={"new_roles_created":True,"actual_runtime_and_migration_readonly_verified":True,
           "runtime_cannot_change_enrollment_receipt":True,"private_clone_credentials_only":True,
           "agent_service_startup_verified":False}
    report={"passed":True,"stage":"complete","checksums_verified":True,"production_configuration_changed":False,
            "restored_java_ready":True,"network":peer["network"],"containers":[target],"object_restore_network_egress":False,
            "joint_recovery":point,"agent_database":{"table_count":13,"all_binary_table_fingerprints_verified":True,"roles":roles},
            "agent_runtime_ready":False}
    check_restore_report(report,spec)
    for changed in ({"cross_database_atomic":True},{"application_retrieval_verified":True},{"source_cluster_distinct":False}):
        with pytest.raises(ValueError):check_restore_report({**report,"joint_recovery":{**point,**changed}},spec)
    with pytest.raises(ValueError):check_restore_report({**report,"agent_runtime_ready":True},spec)


def test_pure_exact_named_synthetic_upload(tmp_path):
    import io
    spec=sample_spec();doc=spec["business"]["document"]
    backup=tmp_path/"backup";backup.mkdir()
    restored=tmp_path/"restored";path=restored/"knowledge_uploads"/doc["upload_member"]
    path.parent.mkdir(parents=True);path.write_bytes(b"synthetic upload")
    with tarfile.open(backup/"knowledge_uploads.tar","w") as archive:
        item=tarfile.TarInfo("./"+doc["upload_member"]);item.size=len(b"synthetic upload")
        archive.addfile(item,io.BytesIO(b"synthetic upload"))
    verify_upload(backup,restored,doc)
    path.write_bytes(b"different synthetic bytes")
    with pytest.raises(ValueError):verify_upload(backup,restored,doc)


def test_pure_actual_readback_refuses_unowned_peer_before_data_access(tmp_path,monkeypatch):
    calls=[]
    def guard(spec,*,source):
        calls.append(source)
        if not source:
            raise ValueError("Different synthetic target identity")
    module=sys.modules[__name__]
    monkeypatch.setattr(module,"guard_actual_peer",guard)
    phase={"name":"owned disposable resource validation"}
    with pytest.raises(ValueError,match="Different synthetic target identity"):
        actual_joint_readback(sample_spec(),tmp_path,phase)
    assert calls==[True,False]
    assert phase=={"name":"owned disposable resource validation"}


def test_pure_actual_business_query_contract():
    spec=sample_spec();java,agent=sample_business(spec)
    captured=[]
    def sql(container,database,query,role):
        assert container==spec["source"]["container_id"] and role==OWNER
        assert query.lstrip().startswith("SELECT")
        captured.append((database,query))
        return json.dumps(java if database=="trip" else agent)
    j=java_business_snapshot(spec["source"]["container_id"],"trip",spec,sql=sql)
    a=agent_business_snapshot(spec["source"]["container_id"],spec,sql=sql)
    check_business_point(spec,j,a)
    assert len(captured)==2
    assert "rag_sync_jobs WHERE id=17" in captured[0][1]
    assert "c.history_record_id=99" in captured[1][1]
    assert "index_erasure" in captured[1][1] and "index_command" in captured[1][1]


def test_pure_guard_owned_metadata_reads_only_declared_resources():
    spec=sample_spec();peer,project,name,service=peer_identity(spec,source=True)
    calls=[]
    def fake(args):
        assert args[:2]==["inspect","--type"] and args[3]=="--format"
        kind,identity=args[2],args[-1]
        calls.append((kind,identity))
        if kind=="container" and identity==peer["container_id"]:
            fields=[identity,"/"+name,spec["postgres_image_id"],project,service,True,
                    [{"Type":"volume","Name":peer["volume"],"Destination":"/var/lib/postgresql/data","RW":True}],
                    {peer["network"]:{}},{}]
        elif kind=="network" and identity==peer["network_id"]:
            fields=[identity,peer["network"],True,{"com.docker.compose.project":project},{peer["container_id"]:{"Name":name}}]
        elif kind=="volume" and identity==peer["volume"]:
            fields=[identity,"local",{"com.docker.compose.project":project}]
        elif kind=="container" and identity in peer["writers"].values():
            role=next(k for k,v in peer["writers"].items() if v==identity)
            fields=[identity,f"/{project}-{role}-1","sha256:"+"f"*64,project,role,False]
        else:
            pytest.fail("unexpected fixture resource from metadata guard")
        return ("\n".join(json.dumps(x) for x in fields)+"\n").encode()
    guard_actual_peer(spec,source=True,run=fake)
    assert calls==[("container",peer["container_id"]),("network",peer["network_id"]),("volume",peer["volume"]),
                   ("container",peer["writers"]["backend"]),("container",peer["writers"]["agent"])]


def test_pure_exact_source_manifest_point(tmp_path):
    from types import SimpleNamespace
    spec=sample_spec()
    java={"trip_records":"2:"+"a"*32}
    columns={"trip_records":["id","version"]}
    agent={"fingerprints":{f"synthetic-table-{i}":{"rows":1} for i in range(13)},
           "binary_copy_exact":True}
    authority={"dataset_sha256":sha(spec["dataset_id"].encode()),"evidence_revision":21}
    point={"java_summary":java,"java_columns":columns,"agent":agent,"java_authority":authority,
           "source_cluster_sha256":sha(b"123")}
    for name,value in (("database-summary.json",java),("database-columns.json",columns),("agent-database-summary.json",agent)):
        (tmp_path/name).write_text(json.dumps(value),encoding="utf-8")
    joint=SimpleNamespace(validate_receipt=lambda *_:{"java_authority":authority,"source_cluster_sha256":sha(b"123")})
    check_source_manifest_point(point,tmp_path,{},joint=joint)
    with pytest.raises(ValueError):check_source_manifest_point({**point,"java_summary":{"trip_records":"1:"+"b"*32}},tmp_path,{},joint=joint)
    with pytest.raises(ValueError):check_source_manifest_point({**point,"source_cluster_sha256":sha(b"999")},tmp_path,{},joint=joint)

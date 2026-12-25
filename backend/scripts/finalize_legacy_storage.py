"""Independent legacy index and ledger reconciliation before Agent activation.

Only the operator's dedicated database owner can record the final receipt.
Run from the project source in a private, isolated, write-free upgrade window.
This command does not start services, touch the original stores or send models.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

from app.storage.contracts import IndexFamily,canonical_json,manifest_digest,ordered_manifest_digest
from app.storage.database import PostgresDatabase,reject_ambient_connection_options,schema_sha256
from app.storage.generations import GenerationRepository
from app.storage.legacy_archive import read_private_bundle
from app.storage.legacy_import import verify_java_evidence
from app.storage.ledger import CALL_KINDS,PostgresBudgetLedger,PostgresEvaluationLedger
from scripts.import_legacy_index import current_authority
from scripts.migrate_agent_ledgers import _BoundTransaction,_records_digest,snapshot_from_plan
from scripts.provision_agent_database import _read_admin_secret,fixture_identity


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(raw):
    return sha256(raw).hexdigest()


def sha(value):
    require(isinstance(value,str) and re.fullmatch(r"[a-f0-9]{64}",value) is not None,
            "Expected exact SHA-256")
    return value


def private_path(path):
    require(path.is_absolute() and not path.is_symlink(), "Expected explicit private path")
    resolved=path.resolve(strict=False)
    require(".local" in resolved.parts,"Source and receipt must stay in the private .local directory")
    return resolved


def source_snapshots(args):
    bundle=private_path(args.bundle)
    ledger_root=private_path(args.ledger_root)
    plan=private_path(args.ledger_plan)
    index=read_private_bundle(bundle,sha(args.bundle_sha256))
    accounting=snapshot_from_plan(ledger_root,plan,sha(args.ledger_plan_sha256))
    require(index.dataset_id==accounting.dataset_id==args.dataset_id,"Source dataset does not match explicit target")
    accounting.verify_sources()
    return index,accounting


def exact_rows(connection, sql, fields):
    return [tuple(row[k] for k in fields) for row in connection.execute(sql).fetchall()]


def reconcile_index(connection,snapshot,authority):
    manifest=snapshot.manifest()
    require(authority["dataset_id"]==snapshot.dataset_id and
            authority["java_revision"]==snapshot.java_revision and
            authority["java_fingerprint"]==snapshot.java_fingerprint and
            authority["authority_versions_sha256"]==snapshot.authority_versions_sha256,
            "Authoritative Java source identity changed")
    verify_java_evidence(snapshot,authority["authority_versions"])
    imports=connection.execute(
        """SELECT import_id,dataset_id,manifest_sha256,state,manifest_canonical
           FROM agent_storage.legacy_import ORDER BY import_id"""
    ).fetchall()
    require(len(imports)==1 and imports[0]["import_id"]==snapshot.import_id and
            imports[0]["dataset_id"]==snapshot.dataset_id and imports[0]["state"]=="activated" and
            imports[0]["manifest_sha256"]==digest(manifest) and
            bytes(imports[0]["manifest_canonical"])==manifest,"Target index import identity differs")
    generations=connection.execute(
        """SELECT generation_id,family,collection_name,dataset_id,embedding_identity,embedding_key,
        dimensions,metric,state,source_fingerprint,source_revision,base_dataset_revision,
        expected_count,write_offset,manifest_sha256,ordered_manifest_sha256,mutation_revision
        FROM agent_storage.index_generation ORDER BY family,generation_id"""
    ).fetchall()
    expected={}
    for item in snapshot.generations:
        key=(item.generation.family.value,item.generation.generation_id)
        require(key not in expected,"Duplicate source generation")
        expected[key]=item
    actual={(row["family"],row["generation_id"]):row for row in generations}
    require(len(generations)==len(actual) and set(actual)==set(expected),
            "Target generation inventory differs")
    expected_active=[]
    expected_chunks=0
    scoped=0
    for key,item in expected.items():
        ref=item.generation
        row=actual[key]
        values={"generation_id":ref.generation_id,"family":ref.family.value,
                "collection_name":item.collection_name,"dataset_id":snapshot.dataset_id,
                "embedding_identity":ref.space.identity,"embedding_key":ref.space.key,
                "dimensions":ref.space.dimensions,"metric":ref.space.metric.value,
                "state":item.source_state,"source_fingerprint":snapshot.java_fingerprint,
                "source_revision":snapshot.java_revision,"base_dataset_revision":0,
                "expected_count":item.source_count,"write_offset":item.source_count,
                "manifest_sha256":item.manifest_sha256,"ordered_manifest_sha256":item.ordered_sha256,
                "mutation_revision":0}
        require(row==values and canonical_json(row["embedding_identity"])==canonical_json(ref.space.identity),
                "Target generation metadata, exact identity types or revision differs")
        # Every content byte, original canonical metadata type, real serialized
        # PostgreSQL FP32 vector and ordinal is independently read from target.
        stored=GenerationRepository._read_manifest(connection,ref)
        require(manifest_digest(stored,ref.space)==(item.source_count,item.manifest_sha256) and
                ordered_manifest_digest(stored,ref.space)==(item.source_count,item.ordered_sha256),
                "Target generation contents or order differs")
        # A stored valid tenant scope must not be omitted or reassigned, even
        # if metadata JSONB's values could otherwise compare numerically equal.
        scopes=connection.execute(
            """SELECT vector_id,history_user_id,history_record_id
               FROM agent_storage.index_chunk WHERE family=%s AND generation_id=%s ORDER BY ordinal""",
            (ref.family.value,ref.generation_id)).fetchall()
        expected_scopes=[]
        for document in item.documents:
            scope=document.history_scope if ref.family is IndexFamily.HISTORY else None
            if scope is not None: scoped+=1
            expected_scopes.append((document.vector_id,None if scope is None else scope[0],
                                    None if scope is None else scope[1]))
        require([(r["vector_id"],r["history_user_id"],r["history_record_id"]) for r in scopes]==expected_scopes,
                "Target typed history scope differs")
        expected_chunks+=item.source_count
        if item.source_state=="active":
            expected_active.append((ref.family.value,ref.generation_id))
    active=exact_rows(connection,"SELECT family,generation_id FROM agent_storage.active_index ORDER BY family",
                      ("family","generation_id"))
    require(active==sorted(expected_active),"Target active generation pair differs")
    count=connection.execute("SELECT count(*) AS n FROM agent_storage.index_chunk").fetchone()
    require(count and count["n"]==expected_chunks,"Unexpected target index rows")
    commands=sorted((c.identity,c.version,c.complete) for c in snapshot.commands)
    require(exact_rows(connection,"SELECT identity,version,complete FROM agent_storage.index_command ORDER BY identity",
                       ("identity","version","complete"))==commands,"Target command ledger differs")
    erased=sorted((c.identity,c.version,"legacy_authoritative_absence") for c in snapshot.commands
                  if c.identity not in authority["authority_versions"])
    require(exact_rows(connection,"SELECT identity,version,reason FROM agent_storage.index_erasure ORDER BY identity",
                       ("identity","version","reason"))==erased,"Target erasure marks differ")
    return {"manifest_sha256":digest(manifest),"collections":len(generations),"rows":expected_chunks,
            "scoped_history":scoped,"commands":len(commands),"erasure_marks":len(erased),
            "exact_pg_binary_and_typed_scopes":True,"ordered_and_unordered_manifests":True}


def reconcile_ledgers(connection,accounting):
    budget_rows=exact_rows(connection,"SELECT campaign_id FROM agent_storage.budget_campaign ORDER BY campaign_id",
                          ("campaign_id",))
    evaluation_rows=exact_rows(connection,"SELECT campaign_id FROM agent_storage.eval_campaign ORDER BY campaign_id",
                              ("campaign_id",))
    require(budget_rows==([] if accounting.budget_campaign is None else [(accounting.budget_campaign,)]) and
            evaluation_rows==([] if accounting.eval_campaign is None else [(accounting.eval_campaign,)]),
            "Unexpected target accounting campaign")
    # These existing adapters read real fields, limits, rate identity and
    # ordered usage records through this exact one owner transaction.
    bound=_BoundTransaction(None,connection)
    budget_digest=None; evaluation_digest=None; budget_count=0; evaluation_count=0
    if accounting.budget_campaign is not None:
        ledger=PostgresBudgetLedger(bound,accounting.budget_campaign,accounting.budget_limits)
        counts=ledger.counts()
        require(counts=={kind:accounting.budget_rows.get(kind,0) for kind in CALL_KINDS},
                "Budget target differs from original counts or caps")
        budget_digest=digest(canonical_json(counts))
        budget_count=len(counts)
    if accounting.eval_campaign is not None:
        ledger=PostgresEvaluationLedger(bound,accounting.eval_campaign,accounting.rate_sha256,accounting.rate_date)
        records=ledger.records()
        evaluation_digest=_records_digest(records)
        require(evaluation_digest==_records_digest(accounting.records),
                "Evaluation target original ordered fields differ")
        evaluation_count=len(records)
    for table,expected in (("budget_counter",budget_count),("eval_request",evaluation_count)):
        # Only fixed allowlisted database identifiers, never external SQL.
        statement={"budget_counter":"SELECT count(*) AS n FROM agent_storage.budget_counter",
                   "eval_request":"SELECT count(*) AS n FROM agent_storage.eval_request"}[table]
        require(connection.execute(statement).fetchone()["n"]==expected,"Unexpected target accounting rows")
    accounting.verify_sources()
    return {"manifest_sha256":digest(canonical_json(accounting.source_manifest)),
            "budget_counter_count":budget_count,"budget_counts_sha256":budget_digest,
            "evaluation_record_count":evaluation_count,"evaluation_records_sha256":evaluation_digest,
            "exact_source_counts_rates_and_ordered_usage":True}


def owner_parameters(args):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    dsn=_read_admin_secret(args.owner_dsn_file)
    parsed=conninfo_to_dict(dsn)
    require(re.fullmatch(r"[a-z][a-z0-9_]{0,62}",args.owner_role) and
            not args.owner_role.startswith(("trip_agent_runtime","trip_agent_migrator")),
            "Expected the explicitly authorized dedicated Agent database owner")
    if args.fixture:
        match=re.fullmatch(r"trip_agent_import_test_([a-z0-9][a-z0-9_]{0,31})",args.database)
        require(match is not None,"Explicitly named synthetic legacy fixture required")
        nonce=match.group(1)
        fixture_identity("legacy-fixture",args.database,"trip_agent_runtime_test_"+nonce,
                         "trip_agent_migrator_test_"+nonce,args.dataset_id,args.host)
    else:
        require(args.database=="trip_agent","Only the dedicated real Agent database is accepted")
    require(set(parsed)<={"host","port","dbname","user","password","sslmode"} and
            parsed.get("host")==args.host and int(parsed.get("port","5432"))==args.port and
            parsed.get("dbname")==args.database and parsed.get("user")==args.owner_role and
            bool(parsed.get("password")),"Owner DSN does not match fixed Agent target")
    require(isinstance(args.host,str) and args.host in {"postgres","127.0.0.1","::1"} and 1<=args.port<=65535,
            "Expected private isolated upgrade database origin")
    reject_ambient_connection_options()
    return psycopg,dsn


@contextmanager
def owner_transaction(args,activate):
    psycopg,dsn=owner_parameters(args)
    from psycopg.rows import dict_row
    with psycopg.connect(dsn,row_factory=dict_row,connect_timeout=5,application_name="trip-agent-finalize") as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" if activate else "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL search_path TO pg_catalog, agent_storage, public")
        connection.execute("SELECT set_config('statement_timeout','60000',true)")
        identity=connection.execute(
            """SELECT current_database() AS database_name,current_user AS role_name,
            current_setting('server_version_num')::integer AS server_version,
            (SELECT extversion FROM pg_catalog.pg_extension WHERE extname='vector') AS vector_version,
            (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()) AS database_owner,
            (SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='agent_storage') AS agent_schema_owner"""
        ).fetchone()
        require(identity=={"database_name":args.database,"role_name":args.owner_role,
                           "server_version":170012,"vector_version":"1.0.0","database_owner":args.owner_role,
                           "agent_schema_owner":args.owner_role},
                "Actual dedicated owner/database/version differs")
        stored=connection.execute("SELECT version,source_sha256 FROM agent_storage.schema_migration ORDER BY version").fetchall()
        require(stored==[{"version":1,"source_sha256":schema_sha256()}],"Actual schema migration identity differs")
        yield connection


def reconcile(connection,index,accounting,authority,args,activate):
    query="""SELECT dataset_id,schema_version,enrollment_state,mutation_revision,source_manifest_sha256
             FROM agent_storage.dataset WHERE singleton"""
    marker=connection.execute(query+(" FOR UPDATE" if activate else "")).fetchone()
    require(marker and marker["dataset_id"]==args.dataset_id and marker["schema_version"]==1,
            "Target dataset or schema differs")
    require(marker["enrollment_state"] in {"legacy_pending","legacy_verified"} and marker["mutation_revision"]==1,
            "Target is no longer the exact isolated legacy import revision")
    index_result=reconcile_index(connection,index,authority)
    ledger_result=reconcile_ledgers(connection,accounting)
    record={"format":1,"purpose":"trip-agent-legacy-storage-final-reconciliation-v1",
            "dataset_id":args.dataset_id,"import_id":index.import_id,
            "source_manifest_sha256":index_result["manifest_sha256"],"source_bundle_sha256":args.bundle_sha256,
            "source_tree_sha256":index.source_tree_sha256,"ledger_plan_sha256":args.ledger_plan_sha256,
            "ledger_manifest_sha256":ledger_result["manifest_sha256"],
            "schema_sha256":schema_sha256(),"postgres":"17.12","pgvector":"1.0.0","mutation_revision":1,
            "java_revision":authority["java_revision"],"java_fingerprint":authority["java_fingerprint"],
            "authority_versions_sha256":authority["authority_versions_sha256"],
            "index":index_result,"ledgers":ledger_result,
            "independent_review_required":True,"source_only_read":True,"no_model_requests":True}
    return marker,canonical_json(record)


def run(args):
    require(args.confirm_isolated_write_free_window,"Explicit isolated write-free migration authorization required")
    target=private_path(args.receipt)
    activate=args.mode=="activate"
    require(args.mode in {"inspect","activate"},"Explicit reconciliation or activation mode required")
    reviewed=None
    if activate:
        require(target.is_file() and not target.is_symlink() and target.stat().st_size<=65536,
                "Exact independently reviewed private receipt required")
        reviewed=target.read_bytes()
        require(digest(reviewed)==sha(args.reviewed_receipt_sha256) and canonical_json(json.loads(reviewed))==reviewed,
                "Reviewed receipt bytes differ")
    else:
        require(not target.exists() and args.reviewed_receipt_sha256 is None,
                "Inspection creates a new private receipt only")
    index,accounting=source_snapshots(args)
    authority=current_authority(args.dataset_id)
    with owner_transaction(args,activate) as connection:
        marker,raw=reconcile(connection,index,accounting,authority,args,activate)
        # Reopen/recheck the explicit frozen source files and current authority
        # before commit. No expected values are supplied by a cached Java read.
        second_index,second_accounting=source_snapshots(args)
        require(second_index.manifest()==index.manifest() and
                second_accounting.source_manifest==accounting.source_manifest and
                _records_digest(second_accounting.records)==_records_digest(accounting.records) and
                current_authority(args.dataset_id)==authority,"Source or Java authority changed during verification")
        existing=connection.execute(
            """SELECT import_id,source_manifest_sha256,receipt_sha256,receipt_canonical
               FROM agent_storage.legacy_migration_receipt ORDER BY import_id"""
        ).fetchall()
        if marker["enrollment_state"]=="legacy_verified":
            require(activate and len(existing)==1 and reviewed==raw and
                    existing[0]["import_id"]==index.import_id and
                    marker["source_manifest_sha256"]==digest(index.manifest())==existing[0]["source_manifest_sha256"] and
                    existing[0]["receipt_sha256"]==digest(raw) and bytes(existing[0]["receipt_canonical"])==raw,
                    "Existing activation differs; do not replay or overwrite")
            already=True
        else:
            require(marker["source_manifest_sha256"] is None and not existing,"Unexpected previous migration receipt")
            already=False
            if activate:
                require(reviewed==raw and digest(raw)==args.reviewed_receipt_sha256 and target.read_bytes()==reviewed,
                        "Current independent reconciliation differs from reviewed receipt")
                connection.execute(
                    """INSERT INTO agent_storage.legacy_migration_receipt
                       (import_id,source_manifest_sha256,receipt_sha256,receipt_canonical)
                       VALUES(%s,%s,%s,%s)""",
                    (index.import_id,digest(index.manifest()),digest(raw),raw))
                updated=connection.execute(
                    """UPDATE agent_storage.dataset SET enrollment_state='legacy_verified',source_manifest_sha256=%s
                       WHERE singleton AND enrollment_state='legacy_pending' AND mutation_revision=1
                         AND source_manifest_sha256 IS NULL RETURNING enrollment_state""",
                    (digest(index.manifest()),)).fetchone()
                require(updated=={"enrollment_state":"legacy_verified"},"Dataset activation compare-and-set failed")
                # Both writes commit or neither does. There is no destructive
                # rollback path to the old store after ordinary new writes.
    if not activate:
        # Only after a successful read-only transaction. Never overwrite a prior
        # receipt, and never echo private source names/actual record values.
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as output:
            output.write(raw);output.flush();os.fsync(output.fileno())
    ready=False
    if activate:
        # Java and PostgreSQL are separate transactions. A write-free isolated
        # window is mandatory throughout. If an unexpected post-commit drift
        # occurs, do not launch the new runtime or pretend a rollback occurred.
        # Preserve the committed receipt for explicit operator reconciliation.
        try:
            ready=current_authority(args.dataset_id)==authority
        except Exception:
            ready=False
    return {"review_receipt_sha256":digest(raw),"isolated_target_verified":True,
            "activation_committed":activate,"exact_already_activated":already,
            "ready_for_start":ready,"independent_review_required":not activate,
            "source_stores_modified":False}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=("inspect","activate"),required=True)
    for name in ("owner-dsn-file","bundle","ledger-root","ledger-plan","receipt"):
        parser.add_argument("--"+name,type=Path,required=True)
    for name in ("bundle-sha256","ledger-plan-sha256","dataset-id","database","owner-role","host"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--reviewed-receipt-sha256")
    parser.add_argument("--fixture",action="store_true",help="Explicit disposable legacy fixture only")
    parser.add_argument("--confirm-isolated-write-free-window",action="store_true")
    try:
        args=parser.parse_args(argv)
        result=run(args)
        print(json.dumps(result,sort_keys=True))
        if args.mode=="activate" and not result["ready_for_start"]:
            return 1  # committed marker may exist; operator must not start services
    except Exception as exc:
        print("Legacy Agent storage final reconciliation stopped: "+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

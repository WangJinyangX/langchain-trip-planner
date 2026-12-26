"""Explicit one-time provisioning of a dedicated Agent PostgreSQL database.

No environment-file discovery, no destructive reset, no reuse of an existing
Agent database or role, and no automatic migration of a live legacy store.
The CLI uses three explicit DSNs. Compose reads the existing PostgreSQL
configuration only in its one-time setup service.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from app.storage.contracts import EmbeddingSpace, IndexFamily, manifest_digest, ordered_manifest_digest
from app.storage.database import DatabaseSettings, StorageUnavailable, schema_sha256, validate_conninfo, reject_ambient_connection_options


def _read_admin_secret(path: Path) -> str:
    if not path.is_absolute() or path.is_symlink() or not path.is_file() or path.stat().st_size > 16384:
        raise ValueError("Use an explicit management DSN secret file")
    value=path.read_text(encoding="utf-8").strip()
    if not value or len(value.splitlines())!=1 or chr(0) in value:
        raise ValueError("Management DSN secret is invalid")
    return value


def fixture_identity(mode,database,runtime_role,migration_role,dataset_id,host):
    if mode=="fixture":
        db_prefix="trip_agent_test_"
        id_prefix="synthetic-trip-agent-test:"
    elif mode=="legacy-fixture":
        db_prefix="trip_agent_import_test_"
        id_prefix="synthetic-trip-agent-import-test:"
    else:
        raise ValueError("Not an explicitly synthetic fixture mode")
    match=re.fullmatch(re.escape(db_prefix)+r"([a-z0-9][a-z0-9_]{0,31})",database)
    if (match is None or host not in {"127.0.0.1","::1"} or
        runtime_role!="trip_agent_runtime_test_"+match.group(1) or
        migration_role!="trip_agent_migrator_test_"+match.group(1) or
        dataset_id!=id_prefix+match.group(1)):
        raise ValueError("Disposable fixture target and role names must share a local synthetic nonce")

def _grant_roles(connection,sql,runtime,migrator,database):
    rt=sql.Identifier(runtime); mg=sql.Identifier(migrator); db=sql.Identifier(database)
    connection.execute(sql.SQL("REVOKE CONNECT,TEMPORARY ON DATABASE {} FROM PUBLIC").format(db))
    connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {},{}").format(db,rt,mg))
    connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    connection.execute("REVOKE ALL ON SCHEMA agent_storage FROM PUBLIC")
    connection.execute(sql.SQL("GRANT USAGE ON SCHEMA public,agent_storage TO {},{}").format(rt,mg))
    connection.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA agent_storage TO {},{}").format(rt,mg))
    connection.execute(sql.SQL("GRANT UPDATE (mutation_revision) ON agent_storage.dataset TO {},{}").format(rt,mg))
    connection.execute(sql.SQL("""GRANT INSERT,UPDATE ON agent_storage.index_generation,agent_storage.active_index,
        agent_storage.index_command,agent_storage.index_erasure,agent_storage.budget_campaign,agent_storage.budget_counter,
        agent_storage.eval_campaign,agent_storage.eval_request TO {},{}""").format(rt,mg))
    connection.execute(sql.SQL("GRANT INSERT,UPDATE,DELETE ON agent_storage.index_chunk TO {},{}").format(rt,mg))
    connection.execute(sql.SQL("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA agent_storage TO {},{}").format(rt,mg))
    # The ordinary Agent cannot create migration receipts or write legacy import records.
    connection.execute(sql.SQL("GRANT INSERT,UPDATE ON agent_storage.legacy_import TO {}").format(mg))


def provision(args):
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb

    runtime=DatabaseSettings(args.runtime_dsn,args.dataset_id,args.host,args.port,args.database,args.runtime_role)
    migration=DatabaseSettings(args.migration_dsn,args.dataset_id,args.host,args.port,args.database,args.migration_role,
                               purpose="migration")
    if args.mode in {"fixture","legacy-fixture"}:
        fixture_identity(args.mode,args.database,args.runtime_role,args.migration_role,args.dataset_id,args.host)
    elif args.database!="trip_agent" or args.runtime_role!="trip_agent_runtime" or args.migration_role!="trip_agent_migrator":
        raise ValueError("Production-like provisioning uses only the dedicated fixed Agent names")
    if args.admin_role in {args.runtime_role,args.migration_role} or args.runtime_dsn==args.migration_dsn:
        raise ValueError("Management and Agent role credentials must be distinct")

    role_secrets=[]
    for settings in (runtime,migration):
        params=conninfo_to_dict(settings.read_dsn())
        validate_conninfo(settings,params)
        role_secrets.append((settings.role,params["password"]))
    if role_secrets[0][1]==role_secrets[1][1]:
        raise ValueError("Runtime and migration role passwords must be distinct")
    reject_ambient_connection_options()
    if hasattr(args, "admin_config"):
        if hasattr(args, "admin_dsn") or args.mode not in {"fresh", "legacy"}:
            raise ValueError("Ambiguous or invalid management credential source")
        from scripts.prepare_java_deployment import compose_owner_dsn
        admin_dsn = compose_owner_dsn(args.admin_config)
    else:
        admin_dsn = _read_admin_secret(args.admin_dsn)
    admin=conninfo_to_dict(admin_dsn)
    if (set(admin)-{"host","port","dbname","user","password","sslmode"} or admin.get("host")!=args.host
        or int(admin.get("port","5432"))!=args.port or admin.get("dbname")!="postgres" or
        admin.get("user")!=args.admin_role or not admin.get("password")):
        raise ValueError("Management DSN does not match the separately authorized host, role and postgres database")
    if admin["password"] in [value for _,value in role_secrets]:
        raise ValueError("Management password must be distinct from application credentials")
    schema_path=Path(__file__).resolve().parents[1]/"app/storage/migrations/001_agent_storage.sql"
    source=schema_path.read_text(encoding="utf-8")
    identity=None
    if args.mode=="fresh":
        if args.embedding_identity is None or not args.embedding_identity.is_absolute():
            raise ValueError("Fresh enrollment requires a separate explicit embedding identity file")
        identity=json.loads(args.embedding_identity.read_text(encoding="utf-8"))
        space=EmbeddingSpace.from_identity(identity,"l2")
    elif args.embedding_identity is not None:
        raise ValueError("Only fresh enrollment accepts an explicit new embedding identity")
    with psycopg.connect(admin_dsn,autocommit=True,row_factory=dict_row,connect_timeout=5) as connection:
        observed=connection.execute(
            """SELECT current_database() AS database,current_user AS role,
            current_setting('server_version_num')::integer AS server"""
        ).fetchone()
        if observed!={"database":"postgres","role":args.admin_role,"server":170012}:
            raise StorageUnavailable("Management connection is not the exact expected PostgreSQL 17.12 target")
        existing=connection.execute(
            """SELECT EXISTS(SELECT 1 FROM pg_database WHERE datname=%s) AS database_exists,
                       EXISTS(SELECT 1 FROM pg_roles WHERE rolname=ANY(%s)) AS role_exists""",
            (args.database,[args.runtime_role,args.migration_role]),
        ).fetchone()
        if existing["database_exists"] or existing["role_exists"]:
            raise StorageUnavailable("Target database or role already exists; no reset or reuse is performed")
        for role,password in role_secrets:
            # Use the connected libpq's normal SCRAM password verifier; do not
            # place the raw password in role-creation SQL or command arguments.
            verifier=connection.pgconn.encrypt_password(password.encode("utf-8"),role.encode("utf-8"),b"scram-sha-256")
            if not verifier.startswith(b"SCRAM-SHA-256$"):
                raise StorageUnavailable("Expected a SCRAM password verifier")
            connection.execute(sql.SQL("""CREATE ROLE {} LOGIN PASSWORD {}
                NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS""").format(
                    sql.Identifier(role),sql.Literal(verifier.decode("ascii"))))
        connection.execute(sql.SQL("CREATE DATABASE {} OWNER {} TEMPLATE template0").format(
            sql.Identifier(args.database),sql.Identifier(args.admin_role)))
    # Management connection only into the newly created exact database.
    target=make_conninfo(admin_dsn,dbname=args.database)
    with psycopg.connect(target,row_factory=dict_row,connect_timeout=5) as connection:
        current=connection.execute("SELECT current_database() AS database,current_user AS role").fetchone()
        if current!={"database":args.database,"role":args.admin_role}:
            raise StorageUnavailable("Provisioning target changed")
        connection.execute("CREATE EXTENSION vector WITH SCHEMA public VERSION '1.0.0'")
        connection.execute("CREATE SCHEMA agent_storage")
        connection.execute(source)
        connection.execute("INSERT INTO agent_storage.schema_migration(version,source_sha256) VALUES(1,%s)",
                           (schema_sha256(),))
        state="legacy_pending" if args.mode in {"legacy","legacy-fixture"} else "fresh_ready"
        connection.execute(
            "INSERT INTO agent_storage.dataset(dataset_id,schema_version,enrollment_state) VALUES(%s,1,%s)",
            (args.dataset_id,state))
        if identity is not None:
            generation="fresh-"+uuid4().hex
            for family in IndexFamily:
                connection.execute(
                    """INSERT INTO agent_storage.index_generation
                    (generation_id,family,collection_name,dataset_id,embedding_identity,embedding_key,dimensions,metric,
                     state,base_dataset_revision,expected_count,manifest_sha256,ordered_manifest_sha256)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'active',0,0,%s,%s)""",
                    (generation,family.value,f"{family.value}_{generation}",args.dataset_id,Jsonb(space.identity),
                     space.key,space.dimensions,space.metric.value,manifest_digest([],space)[1],
                     ordered_manifest_digest([],space)[1]))
                connection.execute("INSERT INTO agent_storage.active_index(family,generation_id) VALUES(%s,%s)",
                                   (family.value,generation))
        _grant_roles(connection,sql,args.runtime_role,args.migration_role,args.database)
    return {"schema_version":1,"schema_sha256":schema_sha256(),"postgres":"17.12","pgvector":"1.0.0",
            "enrollment_state":state,"mode":args.mode,"created_new_database":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=("fresh","legacy","fixture","legacy-fixture"),required=True)
    for name in ("admin-dsn","runtime-dsn","migration-dsn","embedding-identity"):
        parser.add_argument("--"+name,type=Path,required=name!="embedding-identity")
    for name in ("host","database","runtime-role","migration-role","admin-role","dataset-id"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--port",type=int,required=True)
    args=parser.parse_args()
    try:
        print(json.dumps(provision(args),sort_keys=True))
    except Exception as exc:
        # Never expose credentials, connection strings, SQL or input records.
        # Partial creation is intentionally not auto-cleaned; the operator must
        # inspect the exact new target and decide how to resume/retire it.
        print("Agent provisioning failed: "+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

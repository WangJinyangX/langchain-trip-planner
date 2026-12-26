"""Private, lossless local Agent PostgreSQL logical backup and isolated restore.

The owner/maintenance connection must already be authorized for the same
stopped-write project's real PostgreSQL server. No runtime role promotion,
destination creation on a daily server, or provider call occurs here.
"""
from __future__ import annotations

import hashlib
import io
import tarfile
import json
from pathlib import Path
import re
import os
import secrets
import subprocess
import sys

from deployment_assets import digest,docker,inspect

# Stable explicit current schema inventory and deterministic primary-key order.
# COPY binary preserves vector_send, bytea, typed JSONB, numeric and REAL bits
# (including signed zero), timestamptz, and NULL without lossy text rendering.
ORDERS={
    "schema_migration":"version","dataset":"singleton",
    "index_generation":'family COLLATE "C",generation_id COLLATE "C"',
    "active_index":'family COLLATE "C"',
    "index_chunk":'family COLLATE "C",generation_id COLLATE "C",vector_id COLLATE "C"',
    "index_command":'identity COLLATE "C"',"index_erasure":'identity COLLATE "C"',
    "legacy_import":'import_id COLLATE "C"',"legacy_migration_receipt":'import_id COLLATE "C"',
    "budget_campaign":'campaign_id COLLATE "C"',
    "budget_counter":'campaign_id COLLATE "C",kind COLLATE "C"',
    "eval_campaign":'campaign_id COLLATE "C"',
    "eval_request":'campaign_id COLLATE "C",request_id COLLATE "C"',
}


def require(condition,message):
    if not condition:
        raise ValueError(message)


def env_dict(container):
    values={}
    for item in container["Config"]["Env"]:
        key,sep,value=item.partition("=")
        if sep:
            require(key not in values,"Ambiguous container environment")
            values[key]=value
    return values


def agent_source(deployed,client):
    """Detect the actual new storage profile; old genuine backups stay v2."""
    env=env_dict(deployed["agent"])
    if not any(env.get(k) for k in ("AGENT_DB_DSN_FILE","AGENT_DB_NAME","AGENT_DB_ROLE","AGENT_DB_DSN")):
        return None
    business=env_dict(deployed["backend"])
    require(not env.get("AGENT_DB_DSN") and env.get("AGENT_DB_DSN_FILE")=="/run/secrets/agent_runtime_dsn" and
            env.get("AGENT_DB_NAME")=="trip_agent" and env.get("AGENT_DB_ROLE")=="trip_agent_runtime" and
            bool(env.get("DATASET_ID")) and env.get("DATASET_ID")==business.get("DATASET_ID"),
            "Agent is not the exact dedicated enrolled database profile")
    require(client.target["local"] and env.get("AGENT_DB_HOST","postgres")==client.target["host"] and
            int(env.get("AGENT_DB_PORT","5432"))==client.target["port"] and
            client.target["database"]!="trip_agent","Agent backup requires the same actual local PostgreSQL owner")
    require(not any(deployed[name]["State"]["Running"] for name in ("backend","agent")),
            "Stop Java and Agent before a consistent two-database backup")
    secret=[m for m in deployed["agent"]["Mounts"] if m["Destination"]==env["AGENT_DB_DSN_FILE"]]
    require(len(secret)==1 and secret[0]["RW"] is False,"Agent runtime secret must belong to the exact read-only mount")
    return env["DATASET_ID"]



def verify_private_config(deployed,client,folder):
    """Bind the selected private credential files to the actual stopped Agent."""
    from psycopg.conninfo import conninfo_to_dict
    from prepare_java_deployment import compose_owner_dsn
    paths={name:Path(folder)/name for name in ("agent-db-runtime.dsn","agent-db-migration.dsn")}
    require(all(p.is_file() and not p.is_symlink() and 0<p.stat().st_size<=16384 for p in paths.values()),
            "Explicit ordinary private Agent credentials required")
    # Existing authorized private file, read solely to verify the matching
    # backup. Docker tar is bounded, never unpacked to disk or printed.
    raw=docker("cp",deployed["agent"]["Id"]+":/run/secrets/agent_runtime_dsn","-")
    require(len(raw)<=128*1024,"Unexpected runtime credential archive size")
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        members=archive.getmembers()
        require(len(members)==1 and members[0].isfile() and 0<members[0].size<=16384,
                "Actual runtime credential is not one ordinary file")
        content=archive.extractfile(members[0]).read()
    require(hashlib.sha256(content).digest()==hashlib.sha256(paths["agent-db-runtime.dsn"].read_bytes()).digest(),
            "Selected private runtime credential differs from actual mounted file")
    parsed={name:conninfo_to_dict(path.read_text(encoding="utf-8").strip()) for name,path in paths.items()}
    parsed["postgres.env"]=conninfo_to_dict(compose_owner_dsn(Path(folder)/"postgres.env"))
    checks={"agent-db-runtime.dsn":("trip_agent","trip_agent_runtime"),
            "agent-db-migration.dsn":("trip_agent","trip_agent_migrator"),
            "postgres.env":("postgres",client.target["user"])}
    for name,value in parsed.items():
        db,role=checks[name]
        require(set(value)<={"host","port","dbname","user","password","sslmode"} and
                value.get("host")==client.target["host"] and int(value.get("port","5432"))==client.target["port"] and
                value.get("dbname")==db and value.get("user")==role and bool(value.get("password")),
                "Selected private credentials target different database or role")
    require(parsed["postgres.env"]["password"]==client.target["password"] and
            len({row["password"] for row in parsed.values()})==3,
            "Actual owner and independent Agent role credentials differ")

def require_no_other_agent_clients(container,user):
    # The authorized maintenance window has paused all application writers.
    # Refuse additional client sessions observed at either backup boundary.
    require(_json(container,"trip_agent",user,
        """SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
           AND pid<>pg_backend_pid() AND backend_type='client backend'""")==0,
        "Unexpected additional client connected to the Agent backup source")

def actual_stopped(deployed):
    for name in ("backend","agent"):
        observed=inspect(deployed[name]["Id"])
        if observed["Id"]!=deployed[name]["Id"] or observed["State"]["Running"]:
            return False
    return True


def _psql(container,database,user,query):
    require(database=="trip_agent" and bool(re.fullmatch(r"[a-z][a-z0-9_]{0,62}",user)),
            "Only an explicit Agent database owner is accepted")
    result=subprocess.run(["docker","exec",container,"psql","-X","-At","-v","ON_ERROR_STOP=1",
                           "-U",user,"-d",database,"-c",query],stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False)
    require(result.returncode==0,"Read-only Agent database observation failed")
    return result.stdout


def _json(container,database,user,query):
    return json.loads(_psql(container,database,user,query))


def _binary_copy_sha(container,database,user,table):
    require(table in ORDERS,"Unknown Agent storage table")
    # All table names and sort keys are fixed local source constants.
    query=f"COPY (SELECT * FROM agent_storage.{table} ORDER BY {ORDERS[table]}) TO STDOUT (FORMAT binary)"
    with subprocess.Popen(["docker","exec",container,"psql","-X","-qAt","-v","ON_ERROR_STOP=1",
                           "-U",user,"-d",database,"-c",query],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as process:
        require(process.stdout is not None,"Missing Agent binary copy stream")
        first=process.stdout.read(19)
        require(len(first)==19 and first[:11]==b"PGCOPY\n\xff\r\n\0","Expected actual PostgreSQL binary copy")
        h=hashlib.sha256(first);size=len(first);tail=first[-2:]
        while block:=process.stdout.read(1024*1024):
            h.update(block);size+=len(block);tail=(tail+block)[-2:]
        require(process.wait()==0 and tail==b"\xff\xff","Incomplete Agent binary copy")
    return {"bytes":size,"sha256":h.hexdigest()}


def observe(container, user, expected_dataset):
    # Explicit same version and schema/role owner before any user data read.
    identity=_json(container,"trip_agent",user,
        """SELECT json_build_object('database',current_database(),'user',current_user,
        'version',current_setting('server_version_num')::int,
        'vector',(SELECT extversion FROM pg_extension WHERE extname='vector'),
        'db_owner',(SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()),
        'schema_owner',(SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='agent_storage'))""")
    require(identity=={"database":"trip_agent","user":user,"version":170012,"vector":"1.0.0",
                       "db_owner":user,"schema_owner":user},"Agent source database or owner/version differs")
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from app.storage.database import schema_sha256,verify_enrollment_receipt
    migrations=_json(container,"trip_agent",user,
        "SELECT json_agg(json_build_object('version',version,'source_sha256',source_sha256) ORDER BY version) FROM agent_storage.schema_migration")
    require(migrations==[{"version":1,"source_sha256":schema_sha256()}],"Actual Agent schema source differs")
    marker=_json(container,"trip_agent",user,
        "SELECT row_to_json(d) FROM (SELECT dataset_id,schema_version,enrollment_state,source_manifest_sha256,mutation_revision FROM agent_storage.dataset WHERE singleton) d")
    require(marker["dataset_id"]==expected_dataset and marker["schema_version"]==1 and
            marker["enrollment_state"] in ("fresh_ready","legacy_verified"),"Agent source is not the exact verified dataset")
    receipt_sha=None
    if marker["enrollment_state"]=="legacy_verified":
        receipts=_json(container,"trip_agent",user,
            """SELECT coalesce(json_agg(json_build_object('import_id',r.import_id,'receipt_sha256',r.receipt_sha256,
            'receipt_hex',encode(r.receipt_canonical,'hex'),'source_manifest_sha256',r.source_manifest_sha256,
            'import_manifest_sha256',i.manifest_sha256,'state',i.state)), '[]'::json)
            FROM agent_storage.legacy_migration_receipt r JOIN agent_storage.legacy_import i USING(import_id)""")
        require(len(receipts)==1 and receipts[0]["state"]=="activated" and
                receipts[0]["source_manifest_sha256"]==receipts[0]["import_manifest_sha256"]==marker["source_manifest_sha256"] and
                verify_enrollment_receipt(bytes.fromhex(receipts[0]["receipt_hex"]),receipts[0]["receipt_sha256"],
                   marker["source_manifest_sha256"],expected_dataset,receipts[0]["import_id"]),
                "Actual legacy enrollment receipt differs")
        receipt_sha=receipts[0]["receipt_sha256"]
    else:
        require(marker["source_manifest_sha256"] is None and
                _json(container,"trip_agent",user,"SELECT count(*) FROM agent_storage.legacy_migration_receipt")==0,
                "Fresh dataset has unexpected legacy receipt")
    tables=_json(container,"trip_agent",user,
        "SELECT json_agg(tablename ORDER BY tablename) FROM pg_tables WHERE schemaname='agent_storage'")
    require(set(tables)==set(ORDERS) and len(tables)==len(ORDERS),"Unknown or absent current Agent table")
    sequence=_json(container,"trip_agent",user,
        "SELECT json_build_object('last_value',last_value,'is_called',is_called) FROM agent_storage.eval_request_ordinal_seq")
    # Actual structure, not merely the claimed migration checksum. Definitions
    # are captured with exact deterministic catalog order in the private report.
    structure=_json(container,"trip_agent",user,
        """SELECT json_build_object(
        'columns',(SELECT json_agg(row_to_json(t) ORDER BY t.table_name,t.ordinal)
          FROM (SELECT c.relname AS table_name,a.attnum AS ordinal,a.attname AS name,
            format_type(a.atttypid,a.atttypmod) AS type,a.attnotnull AS notnull,a.attidentity AS identity,
            pg_get_expr(d.adbin,d.adrelid) AS default_value
          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_attribute a ON a.attrelid=c.oid LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
          WHERE n.nspname='agent_storage' AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped) t),
        'constraints',(SELECT json_agg(row_to_json(t) ORDER BY t.table_name,t.name)
          FROM (SELECT c.relname AS table_name,p.conname AS name,pg_get_constraintdef(p.oid,true) AS definition
          FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='agent_storage') t),
        'indexes',(SELECT json_agg(row_to_json(t) ORDER BY t.tablename,t.indexname)
          FROM (SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='agent_storage') t),
        'sequences',(SELECT json_agg(row_to_json(t) ORDER BY t.sequencename)
          FROM (SELECT sequencename,data_type::text,start_value,min_value,max_value,increment_by,cycle,cache_size
          FROM pg_sequences WHERE schemaname='agent_storage') t))""")
    require(all(structure.get(key) for key in ("columns","constraints","indexes","sequences")) and
            len(structure["sequences"])==1 and structure["sequences"][0]["sequencename"]=="eval_request_ordinal_seq",
            "Agent actual schema structure or sequence inventory differs")
    structural_sha=hashlib.sha256(json.dumps(structure,sort_keys=True,ensure_ascii=True,separators=(",",":")).encode()).hexdigest()
    fingerprints={}
    for table in sorted(ORDERS):
        count=_json(container,"trip_agent",user,f"SELECT count(*) FROM agent_storage.{table}")
        require(type(count) is int and count>=0,"Invalid actual Agent table cardinality")
        fingerprints[table]={"rows":count,**_binary_copy_sha(container,"trip_agent",user,table)}
    return {"format":1,"postgres":"17.12","pgvector":"1.0.0","schema_sha256":schema_sha256(),
            "marker":marker,"legacy_receipt_sha256":receipt_sha,"sequence":sequence,"structure_sha256":structural_sha,
            "fingerprints":fingerprints,
            "binary_copy_exact":True}


def backup(output, deployed, client):
    identity=agent_source(deployed,client)
    if identity is None:return None
    user=client.target["user"]
    require(actual_stopped(deployed),"Daily write services changed during backup")
    require_no_other_agent_clients(client.container,user)
    before=observe(client.container,user,identity)
    target=Path(output)/"agent-database.dump"
    with target.open("xb") as stream:
        result=subprocess.run(["docker","exec",client.container,"pg_dump","-U",user,"-d","trip_agent",
                               "-Fc","--no-owner","--no-acl"],stdout=stream,stderr=subprocess.PIPE,check=False)
    require(result.returncode==0 and target.stat().st_size>0,"Agent logical database dump failed")
    after=observe(client.container,user,identity)
    require_no_other_agent_clients(client.container,user)
    require(before==after and actual_stopped(deployed),"Agent source changed during stopped-write backup")
    report=Path(output)/"agent-database-summary.json"
    report.write_bytes((json.dumps(after,sort_keys=True,indent=2)+"\n").encode("utf-8"))
    return {"profile":"pgvector-agent-v1","database":"trip_agent","dump":target.name,"summary":report.name,
            "dump_sha256":digest(target),"summary_sha256":digest(report),"table_count":len(ORDERS)}


def restore_data(backup,manifest,postgres,user):
    """Private new isolated server only, created and verified by restore_v2."""
    record=manifest.get("agent_database")
    require(isinstance(record,dict) and record.get("profile")=="pgvector-agent-v1" and
            record.get("database")=="trip_agent" and record.get("dump")=="agent-database.dump" and
            record.get("summary")=="agent-database-summary.json" and record.get("table_count")==len(ORDERS),
            "Unknown current Agent backup format")
    dump=backup/record["dump"];summary=backup/record["summary"]
    require(digest(dump)==record["dump_sha256"]==manifest["sha256"].get(dump.name) and
            digest(summary)==record["summary_sha256"]==manifest["sha256"].get(summary.name),
            "Agent backup files differ from the verified complete outer manifest")
    expected=json.loads(summary.read_text(encoding="utf-8"))
    # Caller owns the new isolated Postgres server. Additional protection:
    # refuse any existing Agent DB; never drop, overwrite or reuse it.
    from deployment_assets import sql
    require(sql(postgres,"postgres","SELECT count(*) FROM pg_database WHERE datname='trip_agent'",user)=="0",
            "Isolated target Agent database already exists")
    docker("exec",postgres,"createdb","-U",user,"-T","template0","trip_agent")
    with dump.open("rb") as stream:
        result=subprocess.run(["docker","exec","-i",postgres,"pg_restore","-U",user,"-d","trip_agent",
                               "--no-owner","--no-acl","--exit-on-error","--single-transaction"],
                              stdin=stream,stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=False)
    require(result.returncode==0,"Agent isolated logical restore failed")
    actual=observe(postgres,user,expected["marker"]["dataset_id"])
    require(actual==expected,"Restored Agent table, marker, sequence or embedded vectors differ")
    return {"database":"trip_agent","all_binary_table_fingerprints_verified":True,"table_count":len(ORDERS),
            "rows_verified":sum(v["rows"] for v in actual["fingerprints"].values()),
            "role_grants_and_agent_startup_pending":True,"daily_data_changed":False}


def _write_secret(path,value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"w",encoding="utf-8",newline="\n") as out:
        out.write(value.strip()+"\n")


def restore_roles(output,port,owner_user,owner_password,container_hostname,dataset_id):
    """Provision only fresh roles on the explicitly new, private loopback clone.

    No global role/password restore. New independent credentials never leave
    the private clone directory and cannot be used by the daily environment.
    """
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from app.storage.database import DatabaseSettings,PostgresDatabase,reject_ambient_connection_options
    from scripts.provision_agent_database import _grant_roles
    require(isinstance(container_hostname,str) and re.fullmatch(r"trip-final-restore-pg-[a-f0-9]{12}",container_hostname)
            and type(port) is int and 1<=port<=65535 and owner_user=="trip",
            "Expected the exact fresh isolated restore server")
    reject_ambient_connection_options()
    owner_dsn=make_conninfo(host="127.0.0.1",port=port,dbname="trip_agent",user=owner_user,password=owner_password)
    credentials={"trip_agent_runtime":secrets.token_urlsafe(48),"trip_agent_migrator":secrets.token_urlsafe(48)}
    with psycopg.connect(owner_dsn,row_factory=dict_row,connect_timeout=5) as connection:
        actual=connection.execute("""SELECT current_database() AS db,current_user AS role,
            current_setting('server_version_num')::int AS server,
            (SELECT extversion FROM pg_extension WHERE extname='vector') AS vector,
            (SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()) AS owner""").fetchone()
        require(actual=={"db":"trip_agent","role":owner_user,"server":170012,"vector":"1.0.0","owner":owner_user},
                "Actual isolated Agent owner differs")
        marker=connection.execute("SELECT dataset_id,enrollment_state FROM agent_storage.dataset WHERE singleton").fetchone()
        require(marker and marker["dataset_id"]==dataset_id and marker["enrollment_state"] in ("fresh_ready","legacy_verified"),
                "Restored dataset cannot grant runtime access")
        existing=connection.execute("SELECT count(*) AS n FROM pg_roles WHERE rolname=ANY(%s)",(list(credentials),)).fetchone()
        require(existing=={"n":0},"Target roles already exist; do not reset")
        for role,password in credentials.items():
            verifier=connection.pgconn.encrypt_password(password.encode(),role.encode(),b"scram-sha-256")
            require(verifier.startswith(b"SCRAM-SHA-256$"),"Expected standard private SCRAM verifier")
            connection.execute(sql.SQL("""CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE
                NOREPLICATION NOBYPASSRLS""").format(sql.Identifier(role),sql.Literal(verifier.decode("ascii"))))
        _grant_roles(connection,sql,"trip_agent_runtime","trip_agent_migrator","trip_agent")
    # Separate actual host read-only probes through newly generated scoped
    # credentials; the file intended for the cloned container instead resolves
    # only its unique private Docker network hostname.
    for role,password in credentials.items():
        kind="runtime" if role=="trip_agent_runtime" else "migration"
        local=Path(output)/f"agent-restored-{kind}-loopback.dsn"
        _write_secret(local,make_conninfo(host="127.0.0.1",port=port,dbname="trip_agent",user=role,password=password))
        settings=DatabaseSettings(local,dataset_id,"127.0.0.1",port,"trip_agent",role,purpose=kind)
        with PostgresDatabase(settings).transaction(read_only=True) as connection:
            grants=connection.execute("""SELECT
            has_table_privilege(current_user,'agent_storage.index_chunk','SELECT') AS readable,
            has_table_privilege(current_user,'agent_storage.legacy_migration_receipt','INSERT') AS receipt_write,
            has_column_privilege(current_user,'agent_storage.dataset','enrollment_state','UPDATE') AS marker_write""").fetchone()
            require(grants=={"readable":True,"receipt_write":False,"marker_write":False},"Restored role privilege boundary differs")
        _write_secret(Path(output)/f"agent-restored-{kind}.dsn",make_conninfo(host=container_hostname,port=5432,
                         dbname="trip_agent",user=role,password=password))
    return {"new_roles_created":True,"actual_runtime_and_migration_readonly_verified":True,
            "runtime_cannot_change_enrollment_receipt":True,"private_clone_credentials_only":True,
            "agent_service_startup_verified":False}

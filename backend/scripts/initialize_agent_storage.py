"""Explicit one-time profile service for fresh/legacy Agent storage preparation."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit

from app.storage.database import DatabaseSettings,PostgresDatabase,StorageUnavailable
from scripts.provision_agent_database import provision


def authority(dataset_id):
    import httpx
    base=os.environ["BUSINESS_URL"].rstrip("/")
    url=urlsplit(base)
    if (url.scheme not in {"http","https"} or url.hostname!="backend" or
        url.username is not None or url.password is not None or url.path or url.query or url.fragment):
        raise ValueError("Storage preparation requires the private Compose business origin")
    with httpx.Client(timeout=10,follow_redirects=False) as client:
        response=client.get(base+"/internal/v2/dataset",headers={"X-Service-Key":os.environ["INTERNAL_SERVICE_KEY"]})
        response.raise_for_status()
        observed=response.json()
    if observed.get("dataset_id")!=dataset_id:
        raise ValueError("Java dataset differs")
    return observed


def initialize():
    mode=os.environ["AGENT_DB_INIT_MODE"]
    if mode not in {"fresh","legacy"}:
        raise ValueError("Storage setup mode must be explicit")
    dataset=os.environ["DATASET_ID"]
    java=authority(dataset)
    args=SimpleNamespace(mode=mode,dataset_id=dataset,host="postgres",port=5432,
        database="trip_agent",runtime_role="trip_agent_runtime",migration_role="trip_agent_migrator",
        admin_role=os.environ["AGENT_DB_ADMIN_ROLE"],
        admin_config=Path("/run/secrets/agent_postgres_config"),runtime_dsn=Path("/run/secrets/agent_runtime_dsn"),
        migration_dsn=Path("/run/secrets/agent_migration_dsn"),
        embedding_identity=Path("/run/secrets/agent_embedding_identity") if mode=="fresh" else None)
    runtime=DatabaseSettings(args.runtime_dsn,dataset,args.host,args.port,args.database,args.runtime_role)
    migration=DatabaseSettings(args.migration_dsn,dataset,args.host,args.port,args.database,args.migration_role,purpose="migration")
    try:
        with PostgresDatabase(runtime).transaction(read_only=True) as connection:
            marker=connection.execute("SELECT enrollment_state FROM agent_storage.dataset WHERE singleton").fetchone()
        expected="fresh_ready" if mode=="fresh" else "legacy_verified"
        if not marker or marker["enrollment_state"]!=expected:
            raise ValueError("Existing enrollment mode differs; no reset or promotion")
        return {"created":False,"verified_existing_runtime":True,"enrollment_state":expected}
    except StorageUnavailable:
        # A failed runtime probe never authorizes overwrite: provision() checks
        # exact management identity and refuses any pre-existing target/role.
        pass
    if mode=="legacy":
        try:
            with PostgresDatabase(migration).transaction(read_only=True) as connection:
                marker=connection.execute("SELECT enrollment_state FROM agent_storage.dataset WHERE singleton").fetchone()
            if marker and marker["enrollment_state"]=="legacy_pending":
                return {"created":False,"legacy_pending":True,"runtime_ready":False}
            raise ValueError("Existing legacy Agent storage needs independent review")
        except StorageUnavailable:
            pass
    elif java.get("allow_initialize") is not True or os.environ.get("DATASET_ENROLL_NEW")!="true":
        raise ValueError("New Agent database creation not authorized by Java dataset enrollment")
    result=provision(args)
    # For legacy, runtime remains blocked until the verified migration receipt.
    with PostgresDatabase(runtime if mode=="fresh" else migration).transaction(read_only=True):
        pass
    return result


if __name__=="__main__":
    try:
        print(json.dumps(initialize(),sort_keys=True))
    except Exception as exc:
        print("Agent storage preparation stopped: "+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1) from None

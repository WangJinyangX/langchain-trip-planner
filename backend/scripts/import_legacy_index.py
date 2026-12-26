"""Explicit operator-only legacy index import into a pending Agent database.

The old private bundle is never a release artifact. The Java service must be
in the authorized isolated upgrade window with all business writes stopped.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from app.storage.contracts import canonical_json
from app.storage.database import DatabaseSettings,PostgresDatabase
from app.storage.legacy_archive import read_private_bundle
from app.storage.legacy_import import LegacyImporter
from app.storage.postgres_index import StaleGeneration


def authority_identity(dataset_id,snapshot):
    """Bind the exact current Java evidence and typed business identities."""
    if not isinstance(snapshot,dict) or not {"revision","documents","records"}<=set(snapshot):
        raise ValueError("Java evidence snapshot is incomplete")
    revision=snapshot["revision"]
    if type(revision) not in {int,str} or str(revision)=="":
        raise ValueError("Java evidence revision is invalid")
    versions={}
    def positive(value):
        if type(value) is not int or not 1<=value<=2**63-1:
            raise ValueError("Invalid Java evidence identity or version")
        return value
    for row in snapshot["documents"]:
        identity=f"document:{positive(row['id'])}"
        if identity in versions:raise ValueError("Duplicate Java document identity")
        versions[identity]=positive(row["version"])
    for row in snapshot["records"]:
        identity=f"history:{positive(row['user_id'])}:{positive(row['id'])}"
        if identity in versions:raise ValueError("Duplicate Java history identity")
        versions[identity]=positive(row["version"])
    return {
        "dataset_id":dataset_id,"java_revision":str(revision),
        "java_fingerprint":sha256(canonical_json(snapshot)).hexdigest(),
        "authority_versions_sha256":sha256(canonical_json(versions)).hexdigest(),
        "authority_versions":versions,
    }


def current_authority(dataset_id):
    # Use the already-authorized internal read-only evidence endpoints, not a
    # public or remotely supplied target. The operator starts the isolated
    # Java environment with writes disabled before running this command.
    import httpx
    from app.agent_api.business_client import post
    base=os.environ["BUSINESS_URL"].rstrip("/")
    url=urlsplit(base)
    if (url.scheme not in {"http","https"} or url.hostname not in {"backend","127.0.0.1","::1"}
        or url.username is not None or url.password is not None or url.path or url.query or url.fragment):
        raise ValueError("Expected only the explicitly isolated internal Java origin")
    with httpx.Client(timeout=10,follow_redirects=False) as client:
        response=client.get(base+"/internal/v2/dataset",headers={"X-Service-Key":os.environ["INTERNAL_SERVICE_KEY"]})
        response.raise_for_status()
        marker=response.json()
    if marker.get("dataset_id")!=dataset_id:
        raise ValueError("Current Java dataset differs")
    result=authority_identity(dataset_id,post("/evidence/snapshot",{}))
    if str(post("/evidence/revision",{})["revision"])!=result["java_revision"]:
        raise StaleGeneration("Java evidence changed during read-only capture")
    return result


def run_import(args):
    if not args.confirm_isolated_write_free_window:
        raise ValueError("Explicit authorized isolated write-free upgrade window is required")
    bundle=args.bundle.resolve()
    if not args.bundle.is_absolute() or args.bundle.is_symlink() or ".local" not in bundle.parts:
        raise ValueError("Legacy bundle must be an explicit private .local path")
    snapshot=read_private_bundle(bundle,args.bundle_sha256)
    if snapshot.dataset_id!=args.dataset_id:
        raise ValueError("Imported source dataset differs from explicitly selected target")
    first=current_authority(args.dataset_id)
    settings=DatabaseSettings(args.dsn_file,args.dataset_id,args.host,args.port,args.database,args.role,purpose="migration",
                              statement_timeout_ms=60000)
    imported=LegacyImporter(PostgresDatabase(settings)).import_snapshot(snapshot,
        java_revisions=first["authority_versions"],confirmed_java_revision=first["java_revision"],
        confirmed_java_fingerprint=first["java_fingerprint"])
    # Independent second exact authority observation. If anything changed, the
    # committed index remains in legacy_pending; the serving role cannot use it.
    second=current_authority(args.dataset_id)
    if second!=first:
        raise StaleGeneration("Java evidence changed; imported storage must remain pending")
    return {"format":1,"bundle_sha256":args.bundle_sha256,"source_manifest_sha256":sha256(snapshot.manifest()).hexdigest(),
            "authority_versions_sha256":first["authority_versions_sha256"],"java_fingerprint":first["java_fingerprint"],
            "collections":len(snapshot.generations),"rows":sum(g.source_count for g in snapshot.generations),
            "commands":len(snapshot.commands),"command_ledger_present":snapshot.ledger_present,
            "new_import":imported,"index_transaction_committed_or_exact_replay":True,
            "dataset_remains_pending":True,"runtime_activation":False,"external_embedding_requests":0}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle",type=Path,required=True)
    parser.add_argument("--bundle-sha256",required=True)
    parser.add_argument("--dsn-file",type=Path,required=True)
    for name in ("dataset-id","host","database","role"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--confirm-isolated-write-free-window",action="store_true")
    args=parser.parse_args()
    try:
        print(json.dumps(run_import(args),sort_keys=True))
    except Exception as exc:
        print("Legacy index import stopped: "+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

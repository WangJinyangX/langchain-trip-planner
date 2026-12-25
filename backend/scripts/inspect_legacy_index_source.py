"""Prepare exact evidence from a separate byte-identical frozen legacy clone.

The operator acquires the actual original Java snapshots/historical manifests
independently during the authorized write-free recovery window. This process
does not create a database, open daily files, call Java or a model, or guess the
embedding identity of a retained collection. Its output remains private.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

from app.storage.contracts import (EmbeddingSpace,IndexFamily,canonical_json,manifest_digest,ordered_manifest_digest)
from scripts.export_legacy_index import (private_path,tree_identity,load_exact_json,file_sha,
    observed_metric,contents,command_ledger)
from scripts.import_legacy_index import authority_identity


def identity_from_manifest(document, family, collection_name):
    if not isinstance(document,dict):
        raise ValueError("Historical embedding manifest must be an ordinary object")
    if "names" in document:
        if document.get("status") not in {"building","complete"}:
            raise ValueError("Unrecognized historical rebuild state")
        selected=document["names"]
    else:
        selected=document
    if not isinstance(selected,dict) or selected.get(family.value)!=collection_name:
        raise ValueError("Historical manifest does not identify this collection")
    identity=selected.get("embedding_identity")
    # Validation of the exact provider/endpoint/model/dimensions, not a
    # replacement for the actual metric observed from the collection.
    return EmbeddingSpace.from_identity(identity,"l2").identity


def retained_source(root, entry, family, collection_name):
    if not isinstance(entry,dict) or set(entry)!={"manifest","sha256"}:
        raise ValueError("Expected the independently reviewed historical manifest identity")
    relative=Path(entry["manifest"])
    if not isinstance(entry["manifest"],str) or relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError("Retained manifest path must be private relative source evidence")
    source=private_path(root/relative,root)
    if not source.is_file() or not isinstance(entry["sha256"],str) or re.fullmatch(r"[a-f0-9]{64}",entry["sha256"]) is None:
        raise ValueError("Expected exact historical manifest bytes")
    document=load_exact_json(source,entry["sha256"])
    return identity_from_manifest(document,family,collection_name),entry["sha256"]


def inspect_collections(clone, collections, active, stage, reviewed_retained, root, active_hash, stage_hash):
    names=[item.name for item in collections]
    active_names={family:active[family.value] for family in IndexFamily}
    building=({stage.get("names",{}).get(family.value) for family in IndexFamily}
              if stage.get("status")=="building" else set())
    if (len(names)!=len(set(names)) or any(type(name) is not str or not name for name in names)
        or len(set(active_names.values()))!=len(IndexFamily) or not set(active_names.values())<=set(names)
        or None in building or not building<=set(names) or building.intersection(active_names.values())):
        raise ValueError("Actual legacy active/building collection inventory is incomplete")
    retained=set(names)-set(active_names.values())-building
    if not isinstance(reviewed_retained,dict) or set(reviewed_retained)!=retained:
        raise ValueError("Every actual retained collection needs its own original embedding manifest")
    entries={}
    for collection in sorted(collections,key=lambda item:item.name):
        name=collection.name
        families=[family for family in IndexFamily if name==family.value or name.startswith(family.value+"_")]
        if len(families)!=1:
            raise ValueError("Unrecognized actual collection; no omission or relabeling")
        family=families[0]
        if name==active_names[family]:
            state="active"
            identity,identity_sha=identity_from_manifest(active,family,name),active_hash
        elif name in building:
            state="building"
            identity,identity_sha=identity_from_manifest(stage,family,name),stage_hash
        else:
            state="retained"
            identity,identity_sha=retained_source(root,reviewed_retained[name],family,name)
        metric,metric_sha=observed_metric(collection)
        space=EmbeddingSpace.from_identity(identity,metric)
        records=contents(collection,family,space)
        count,digest=manifest_digest(records,space)
        _,ordered=ordered_manifest_digest(records,space)
        entries[name]={"source_state":state,"embedding_identity":space.identity,"embedding_source_sha256":identity_sha,
                       "metric":metric,"metric_source_sha256":metric_sha,"observed_count":count,
                       "observed_manifest_sha256":digest,"observed_ordered_manifest_sha256":ordered}
    return entries


def inspect_source(args):
    if not args.confirm_isolated_write_free_window:
        raise ValueError("Explicit authorized write-free isolated clone required")
    root=args.private_root
    clone=private_path(args.inspection_clone,root)
    output=private_path(args.output,root,existing=False)
    if output.exists() or output.is_relative_to(clone) or clone.is_relative_to(output):
        raise ValueError("Evidence output must be private and distinct from the source clone")
    before=tree_identity(clone)
    if before!=args.source_tree_sha256:
        raise ValueError("Inspection clone is not byte-identical to the independently frozen source")
    dataset_path=private_path(clone/".dataset-id",root)
    dataset=dataset_path.read_text(encoding="utf-8").strip()
    if not dataset:
        raise ValueError("Original dataset marker is absent")
    marker=load_exact_json(private_path(args.authority_dataset,root),args.authority_dataset_sha256)
    snapshot=load_exact_json(private_path(args.authority_snapshot,root),args.authority_snapshot_sha256)
    if not isinstance(marker,dict) or marker.get("dataset_id")!=dataset:
        raise ValueError("Actual independently captured Java dataset differs from frozen legacy clone")
    authority=authority_identity(dataset,snapshot)
    if authority["java_revision"]!=args.authority_revision:
        raise ValueError("Actual captured Java source revision differs")
    if not args.import_id or len(args.import_id)>128:
        raise ValueError("Expected one explicit private import identifier")
    plan=load_exact_json(private_path(args.historical_plan,root),args.historical_plan_sha256)
    if not isinstance(plan,dict):
        raise ValueError("Expected complete independently reviewed retained collection inventory")
    ledger=private_path(args.command_ledger,root,existing=not args.command_ledger_absent)
    if args.command_ledger_absent==bool(args.command_ledger_sha256):
        raise ValueError("Explicit command ledger SHA or absence is required, not both")
    count=len(command_ledger(ledger,present=not args.command_ledger_absent,expected_sha=args.command_ledger_sha256))
    active_path=private_path(clone/"active-index.json",root)
    active_hash=file_sha(active_path)
    active=load_exact_json(active_path,active_hash)
    stage_path=private_path(clone/"rebuild-state.json",root,existing=False)
    stage_hash=file_sha(stage_path) if stage_path.is_file() else None
    stage=load_exact_json(stage_path,stage_hash) if stage_hash else {}
    import chromadb
    from chromadb.config import Settings
    settings=Settings(chroma_api_impl="chromadb.api.rust.RustBindingsAPI",is_persistent=True,
        persist_directory=str(clone.resolve()),anonymized_telemetry=False,
        chroma_server_host=None,chroma_server_http_port=None,chroma_client_auth_provider=None,
        chroma_server_authn_provider=None,chroma_server_authz_provider=None)
    client=chromadb.PersistentClient(path=str(clone),settings=settings)
    collections=[client.get_collection(name=item.name,embedding_function=None) for item in client.list_collections()]
    records=inspect_collections(clone,collections,active,stage,plan,root,active_hash,stage_hash)
    if ({item.name for item in client.list_collections()}!=set(records)
        or file_sha(active_path)!=active_hash
        or (file_sha(stage_path) if stage_path.is_file() else None)!=stage_hash
        or file_sha(args.authority_dataset)!=args.authority_dataset_sha256
        or file_sha(args.authority_snapshot)!=args.authority_snapshot_sha256
        or file_sha(args.historical_plan)!=args.historical_plan_sha256):
        raise ValueError("Actual inspection source identity changed")
    evidence={"dataset_id":dataset,"source_tree_sha256":before,"import_id":args.import_id,
              **{key:authority[key] for key in ("java_revision","java_fingerprint","authority_versions_sha256","authority_versions")},
              "collections":records,
              "command_ledger":{"present":not args.command_ledger_absent,"sha256":args.command_ledger_sha256}}
    raw=canonical_json(evidence)
    fd=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,"wb") as stream:
        stream.write(raw);stream.flush();os.fsync(stream.fileno())
    return {"format":1,"evidence_sha256":hashlib.sha256(raw).hexdigest(),
            "source_tree_sha256":before,"collections":len(records),
            "observed_rows":sum(item["observed_count"] for item in records.values()),"commands":count,
            "original_source_opened":False,"inspection_clone_may_change":tree_identity(clone)!=before,
            "java_snapshot_independently_supplied":True,"no_provider_calls":True}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("private-root","inspection-clone","authority-dataset","authority-snapshot","historical-plan","command-ledger","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    for name in ("source-tree-sha256","authority-dataset-sha256","authority-snapshot-sha256",
                 "authority-revision","historical-plan-sha256","import-id"):
        parser.add_argument("--"+name,required=True)
    parser.add_argument("--command-ledger-sha256")
    parser.add_argument("--command-ledger-absent",action="store_true")
    parser.add_argument("--confirm-isolated-write-free-window",action="store_true")
    try:
        print(json.dumps(inspect_source(parser.parse_args(argv)),sort_keys=True))
    except Exception as error:
        print("Legacy source inspection stopped: "+type(error).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

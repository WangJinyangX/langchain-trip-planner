"""Export exact legacy Chroma vectors from an explicitly frozen private clone.

Run only using the previous supported Agent environment; the new PostgreSQL
runtime does not install Chroma. Never point this at the daily data directory.
No paid embedding requests, no third-party network, no data on stdout.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from app.storage.contracts import (
    EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily, canonical_json,
    manifest_digest, ordered_manifest_digest,
)
from app.storage.legacy_archive import write_private_bundle
from app.storage.legacy_import import LegacyCommand, LegacyGeneration, LegacySnapshot, verify_java_evidence


def file_sha(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


def private_path(path: Path, root: Path, *, existing=True) -> Path:
    if not path.is_absolute() or not root.is_absolute() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("Legacy migration paths must be within the explicit private migration directory")
    if path.is_symlink() or root.is_symlink() or (existing and not path.exists()):
        raise ValueError("Legacy migration path is absent or linked")
    if root.name!=".local" and ".local" not in root.parts:
        raise ValueError("Migration source and output must remain under a private .local directory")
    # Resolve and refuse all linked intermediate path components.
    current=path
    while current!=root:
        if current.is_symlink() or (current.exists() and getattr(current,"is_junction",lambda:False)()):
            raise ValueError("Legacy migration path traverses a link")
        parent=current.parent
        if parent==current:raise ValueError("Legacy migration path escapes the private root")
        current=parent
    return path


def tree_identity(folder: Path) -> str:
    if not folder.is_dir():
        raise ValueError("Frozen legacy clone is missing")
    files=[]
    for path in sorted(folder.rglob("*")):
        if path.is_symlink() or getattr(path,"is_junction",lambda:False)():
            raise ValueError("Frozen legacy clone contains links")
        if path.is_file():
            files.append([path.relative_to(folder).as_posix(),path.stat().st_size,file_sha(path)])
        elif not path.is_dir():
            raise ValueError("Frozen legacy clone contains unsupported objects")
    if not files:
        raise ValueError("Frozen legacy clone is empty")
    return hashlib.sha256(canonical_json(files)).hexdigest()


def load_exact_json(path: Path, expected_sha: str):
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=expected_sha:
        raise ValueError("Independent private source evidence SHA differs")
    return json.loads(raw)


def observed_metric(collection):
    """Use the actual local collection configuration, not a default guess."""
    metadata=collection.metadata or {}
    config=collection.configuration
    values={}
    if isinstance(config,dict):
        for kind in ("hnsw","spann"):
            section=config.get(kind)
            if isinstance(section,dict) and section.get("space") is not None:
                values[kind]=section["space"]
    if metadata.get("hnsw:space") is not None:
        values["legacy_metadata"]=metadata["hnsw:space"]
    if not values or len(set(values.values()))!=1:
        raise ValueError("Legacy collection metric is missing or inconsistent")
    metric=next(iter(values.values()))
    if metric not in {"l2","cosine","ip"}:
        raise ValueError("Unsupported observed legacy collection metric")
    evidence={"collection":collection.name,"metric":metric,"observed_fields":values}
    return metric,hashlib.sha256(canonical_json(evidence)).hexdigest()


def contents(collection,family,space):
    count=collection.count()
    if type(count) is not int or count<0:
        raise ValueError("Invalid legacy collection count")
    records=[]
    for offset in range(0,count,128):
        values=collection.get(offset=offset,limit=min(128,count-offset),include=["documents","metadatas","embeddings"])
        ids=values["ids"];texts=values["documents"];metadata=values["metadatas"];embeddings=values["embeddings"]
        if any(value is None for value in (ids,texts,metadata,embeddings)):
            raise ValueError("Legacy collection did not return the original complete rows")
        if not (len(ids)==len(texts)==len(metadata)==len(embeddings)==min(128,count-offset)):
            raise ValueError("Legacy paged source changed or is incomplete")
        records.extend(IndexDocument.checked(family,space,identity,text,meta,vector,legacy_import=True)
                       for identity,text,meta,vector in zip(ids,texts,metadata,embeddings,strict=True))
    if collection.count()!=count or len({record.vector_id for record in records})!=count:
        raise ValueError("Legacy collection count or identity changed during export")
    return tuple(records)


def command_ledger(path: Path, *, present: bool, expected_sha: str | None):
    # Absence is explicit source-inventory evidence from the operator.
    if any(path.with_name(path.name+suffix).exists() for suffix in ("-wal","-shm","-journal")):
        raise ValueError("Legacy command ledger requires a separately consistent sidecar-free snapshot")
    if not present:
        if path.exists() or expected_sha is not None:
            raise ValueError("Legacy command ledger absence differs from source inventory")
        return ()
    if not path.is_file() or file_sha(path)!=expected_sha:
        raise ValueError("Frozen command ledger identity differs")
    uri=path.resolve().as_uri()+"?mode=ro&immutable=1"
    with sqlite3.connect(uri,uri=True) as database:
        schema=database.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        if schema!=[("commands",)]:
            raise ValueError("Unexpected legacy command ledger schema")
        if database.execute("PRAGMA quick_check").fetchall()!=[("ok",)]:
            raise ValueError("Legacy command ledger integrity check failed")
        rows=database.execute("SELECT identity,version,complete FROM commands ORDER BY identity").fetchall()
        if any(type(status) is not int or status not in (0,1) for _,_,status in rows):
            raise ValueError("Invalid original command completeness")
        commands=tuple(LegacyCommand(identity,version,bool(status)) for identity,version,status in rows)
    if file_sha(path)!=expected_sha or any(path.with_name(path.name+suffix).exists() for suffix in ("-wal","-shm","-journal")):
        raise ValueError("Legacy command source changed")
    return commands


def export(args):
    private=args.private_root
    clone=private_path(args.frozen_clone,private)
    output=private_path(args.output,private,existing=False)
    if clone==output or output.is_relative_to(clone) or clone.is_relative_to(output):
        raise ValueError("Legacy clone and export output must be distinct")
    evidence=load_exact_json(private_path(args.evidence,private),args.evidence_sha256)
    if set(evidence)!={"dataset_id","source_tree_sha256","import_id","java_revision","java_fingerprint",
                       "authority_versions_sha256","authority_versions","collections","command_ledger"}:
        raise ValueError("Private legacy source evidence fields differ")
    before=tree_identity(clone)
    marker=clone/".dataset-id"
    if before!=evidence["source_tree_sha256"] or not marker.is_file() or marker.read_text(encoding="utf-8").strip()!=evidence["dataset_id"]:
        raise ValueError("Frozen clone bytes or dataset identity do not match the independent source receipt")
    active=json.loads((clone/"active-index.json").read_text(encoding="utf-8"))
    state_file=clone/"rebuild-state.json"
    stage=json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    active_names={family:active[family.value] for family in IndexFamily}
    building=set(stage.get("names",{}).get(family.value) for family in IndexFamily) if stage.get("status")=="building" else set()
    # Imported only in the old support environment. New runtime installation
    # intentionally excludes this external persistence driver.
    import chromadb
    from chromadb.config import Settings
    # Preserve the original old-release embedded boundary in the standalone
    # migration tool. No environment-supplied server, remote loader or telemetry.
    settings=Settings(chroma_api_impl="chromadb.api.rust.RustBindingsAPI",is_persistent=True,
        persist_directory=str(clone.resolve()),anonymized_telemetry=False,
        chroma_server_host=None,chroma_server_http_port=None,chroma_client_auth_provider=None,
        chroma_server_authn_provider=None,chroma_server_authz_provider=None)
    client=chromadb.PersistentClient(path=str(clone),settings=settings)
    collections=client.list_collections()
    names={collection.name for collection in collections}
    if names!=set(evidence["collections"]) or not set(active_names.values())<=names:
        raise ValueError("Legacy collection inventory differs from verified source evidence")
    generations=[]
    for collection_info in sorted(collections,key=lambda collection:collection.name):
        name=collection_info.name
        families=[family for family in IndexFamily if name==family.value or name.startswith(family.value+"_")]
        if len(families)!=1:
            raise ValueError("Unrecognized source collection; no silent omission")
        family=families[0]
        active_state="active" if active_names[family]==name else "building" if name in building else "retained"
        entry=evidence["collections"][name]
        if entry["source_state"]!=active_state:
            raise ValueError("Legacy collection state disagrees with actual source evidence")
        collection=client.get_collection(name=name,embedding_function=None)
        metric,metric_sha=observed_metric(collection)
        if metric!=entry["metric"] or metric_sha!=entry["metric_source_sha256"]:
            raise ValueError("Legacy actual metric differs from independently collected identity")
        identity=entry["embedding_identity"]
        if active_state=="active" and (active.get("embedding_identity")!=identity
            or entry["embedding_source_sha256"]!=file_sha(clone/"active-index.json")):
            raise ValueError("Legacy active embedding identity differs")
        if active_state=="building" and (stage.get("names",{}).get("embedding_identity")!=identity
            or entry["embedding_source_sha256"]!=file_sha(state_file)):
            raise ValueError("Legacy interrupted embedding identity differs")
        space=EmbeddingSpace.from_identity(identity,metric)
        rows=contents(collection,family,space)
        count,digest=manifest_digest(rows,space)
        _,ordered=ordered_manifest_digest(rows,space)
        if (type(entry.get("observed_count")) is not int or entry["observed_count"]!=count
            or entry.get("observed_manifest_sha256")!=digest or entry.get("observed_ordered_manifest_sha256")!=ordered):
            raise ValueError("Independent legacy collection byte/row evidence does not match this export clone")
        generations.append(LegacyGeneration(GenerationRef(name,family,space,0),name,active_state,metric_sha,
                           entry["embedding_source_sha256"],count,digest,ordered,rows))
    ledger=evidence["command_ledger"]
    if type(ledger["present"]) is not bool:
        raise ValueError("Original command ledger existence must be explicit")
    ledger_path=private_path(args.command_ledger,private,existing=ledger["present"])
    commands=command_ledger(ledger_path,present=ledger["present"],expected_sha=ledger.get("sha256"))
    snapshot=LegacySnapshot(evidence["import_id"],evidence["dataset_id"],before,evidence["java_revision"],
        evidence["java_fingerprint"],evidence["authority_versions_sha256"],ledger["present"],ledger.get("sha256"),
        tuple(generations),commands)
    verify_java_evidence(snapshot,evidence["authority_versions"])
    receipt=write_private_bundle(output,snapshot)
    return {"format":1,"private_bundle_sha256":receipt,"original_snapshot_tree_sha256":before,
            "collection_count":len(generations),"total_rows":sum(g.source_count for g in generations),
            "command_count":len(commands),"command_ledger_present":ledger["present"],
            "legacy_clone_modified_by_driver":tree_identity(clone)!=before,"original_source_opened":False}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("private-root","frozen-clone","evidence","command-ledger","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--evidence-sha256",required=True)
    args=parser.parse_args()
    try:
        print(json.dumps(export(args),sort_keys=True))
    except Exception as exc:
        print("Legacy index export stopped: "+type(exc).__name__,file=sys.stderr)
        return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

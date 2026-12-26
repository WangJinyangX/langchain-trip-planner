"""Private migration bundle serialization with exact canonical row identity.

This is not a public release artifact. It contains user-owned text, metadata,
and original embeddings. Only the isolated importer reads the bundle.
"""
from __future__ import annotations
import base64
from hashlib import sha256
import json
from pathlib import Path
import struct
from typing import Iterable

from .contracts import (
    EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily, canonical_json, fp32_bytes,
)
from .legacy_import import LegacyCommand, LegacyGeneration, LegacySnapshot


def _decode_row(line: bytes, family: IndexFamily, space: EmbeddingSpace) -> IndexDocument:
    value=json.loads(line)
    if not isinstance(value,dict) or set(value)!={"id","content","metadata_canonical_b64","vector_fp32_le_b64"}:
        raise ValueError("Unexpected private archive row shape")
    raw=base64.b64decode(value["metadata_canonical_b64"],validate=True)
    values=base64.b64decode(value["vector_fp32_le_b64"],validate=True)
    metadata=json.loads(raw)
    if canonical_json(metadata)!=raw or len(values)!=space.dimensions*4:
        raise ValueError("Private archived metadata or vector shape differs")
    document=IndexDocument.checked(family,space,value["id"],value["content"],metadata,
        struct.unpack("<"+"f"*space.dimensions,values),legacy_import=True)
    if document.metadata_canonical!=raw or fp32_bytes(document.embedding,space.dimensions)!=values:
        raise ValueError("Private archived FP32 or metadata round trip differs")
    return document


def source_row(document: IndexDocument, space: EmbeddingSpace) -> bytes:
    return canonical_json({
        "id":document.vector_id,"content":document.content,
        "metadata_canonical_b64":base64.b64encode(document.metadata_canonical).decode("ascii"),
        "vector_fp32_le_b64":base64.b64encode(fp32_bytes(document.embedding,space.dimensions)).decode("ascii"),
    })+b"\n"


def write_private_bundle(folder: Path, snapshot: LegacySnapshot) -> str:
    """Create a new private directory only; refuse to overwrite any backup."""
    if not folder.is_absolute() or folder.exists() or folder.is_symlink():
        raise ValueError("Private migration bundle output must be a new absolute path")
    manifest=snapshot.manifest()
    folder.mkdir(mode=0o700,parents=False,exist_ok=False)
    files=[]
    for index,generation in enumerate(snapshot.generations):
        filename=f"collection-{index:04d}.jsonl"
        digest=sha256()
        with (folder/filename).open("xb") as output:
            for document in generation.documents:
                line=source_row(document,generation.generation.space)
                output.write(line);digest.update(line)
        files.append({"name":filename,"sha256":digest.hexdigest(),"count":generation.source_count})
    record=canonical_json({"format":1,"manifest":json.loads(manifest),"manifest_sha256":sha256(manifest).hexdigest(),
                           "import_id":snapshot.import_id,"collection_files":files})
    (folder/"migration.json").write_bytes(record+b"\n")
    return sha256(record).hexdigest()


def read_private_bundle(folder: Path, expected_sha256: str) -> LegacySnapshot:
    if not folder.is_absolute() or folder.is_symlink() or not folder.is_dir():
        raise ValueError("Private bundle input must be an explicit existing directory")
    manifest_path=folder/"migration.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ValueError("Private migration manifest is missing")
    record=manifest_path.read_bytes()
    if not record.endswith(b"\n") or sha256(record[:-1]).hexdigest()!=expected_sha256:
        raise ValueError("Private migration bundle receipt differs")
    data=json.loads(record)
    if canonical_json(data)!=record[:-1] or set(data)!={"format","manifest","manifest_sha256","import_id","collection_files"} or data["format"]!=1:
        raise ValueError("Private bundle is not the expected canonical format")
    manifest=canonical_json(data["manifest"])
    if sha256(manifest).hexdigest()!=data["manifest_sha256"]:
        raise ValueError("Private canonical manifest differs")
    metadata=data["manifest"];files=data["collection_files"];generations=[]
    if len(files)!=len(metadata["generations"]):
        raise ValueError("Private bundle file count differs")
    expected_names={"migration.json",*(f"collection-{i:04d}.jsonl" for i in range(len(files)))}
    if {path.name for path in folder.iterdir()}!=expected_names:
        raise ValueError("Unexpected private migration files")
    for index,(entry,file) in enumerate(zip(metadata["generations"],files,strict=True)):
        name=f"collection-{index:04d}.jsonl"
        if file["name"]!=name:
            raise ValueError("Unexpected private collection path")
        location=folder/name
        if location.is_symlink() or not location.is_file():
            raise ValueError("Private collection must be an ordinary file")
        family=IndexFamily(entry["family"])
        space=EmbeddingSpace.from_identity(entry["embedding_identity"],entry["metric"])
        digest=sha256();documents=[]
        with location.open("rb") as source:
            for line in source:
                digest.update(line)
                if not line.endswith(b"\n"):
                    raise ValueError("Private collection row is incomplete")
                documents.append(_decode_row(line,family,space))
        if digest.hexdigest()!=file["sha256"] or len(documents)!=file["count"] or len(documents)!=entry["count"]:
            raise ValueError("Private collection file checksum or count differs")
        generations.append(LegacyGeneration(GenerationRef(entry["generation_id"],family,space,0),entry["collection_name"],
            entry["source_state"],entry["metric_source_sha256"],entry["embedding_source_sha256"],entry["count"],
            entry["manifest_sha256"],entry["ordered_sha256"],tuple(documents)))
    snapshot=LegacySnapshot(data["import_id"],metadata["dataset_id"],metadata["source_tree_sha256"],metadata["java_revision"],
        metadata["java_fingerprint"],metadata["authority_versions_sha256"],metadata["ledger_present"],
        metadata["ledger_source_sha256"],tuple(generations),tuple(LegacyCommand(*entry) for entry in metadata["commands"]))
    if snapshot.manifest()!=manifest:
        raise ValueError("Private source identity changed after canonical decoding")
    return snapshot

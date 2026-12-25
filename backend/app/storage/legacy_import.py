"""Exact, one-time import into a dedicated Agent PostgreSQL dataset.

The offline export supplies immutable source records from a frozen private
copy, not a running Chroma database. This module does not open Chroma or
SQLite; the legacy exporter can run with the old release in isolation.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Mapping, Sequence
import re

from .contracts import (
    GenerationRef, IndexDocument, IndexFamily, canonical_json, manifest_digest,
    ordered_manifest_digest,
)
from .generations import GenerationRepository
from .postgres_index import IndexStateError, StaleGeneration, document_erasure_identity

_SHA = re.compile(r"^[0-9a-f]{64}$")
_COMMAND = re.compile(r"^(history:[1-9][0-9]*:[1-9][0-9]*|document:[1-9][0-9]*)$")


@dataclass(frozen=True, slots=True)
class LegacyCommand:
    identity: str
    version: int
    complete: bool

    def __post_init__(self):
        if not isinstance(self.identity, str) or _COMMAND.fullmatch(self.identity) is None:
            raise ValueError("Unrecognized original command identity")
        if type(self.version) is not int or not 1 <= self.version <= 2**63-1:
            raise ValueError("Invalid original command version")
        if type(self.complete) is not bool:
            raise ValueError("Original command completeness must be boolean")


@dataclass(frozen=True, slots=True)
class LegacyGeneration:
    generation: GenerationRef
    collection_name: str
    source_state: str
    metric_source_sha256: str
    embedding_source_sha256: str
    source_count: int
    manifest_sha256: str
    ordered_sha256: str
    documents: tuple[IndexDocument, ...]

    def verify(self) -> None:
        if self.generation.mutation_revision != 0:
            raise ValueError("Imported PostgreSQL generation must start at revision zero")
        if not isinstance(self.collection_name, str) or not self.collection_name:
            raise ValueError("Real source collection name is required")
        if self.source_state not in ("active", "retained", "building", "abandoned"):
            raise ValueError("Unknown legacy generation state")
        if any(not isinstance(value, str) or _SHA.fullmatch(value) is None for value in (
            self.metric_source_sha256, self.embedding_source_sha256, self.manifest_sha256, self.ordered_sha256
        )):
            raise ValueError("Legacy metric, embedding, and content evidence must be explicit")
        if type(self.source_count) is not int or self.source_count < 0:
            raise ValueError("Invalid legacy collection count")
        documents = [doc.validated(self.generation.family, self.generation.space, legacy_import=True)
                     for doc in self.documents]
        if manifest_digest(documents, self.generation.space) != (self.source_count, self.manifest_sha256):
            raise ValueError("Legacy unordered manifest differs")
        if ordered_manifest_digest(documents, self.generation.space) != (self.source_count, self.ordered_sha256):
            raise ValueError("Legacy source ordering differs")

    def manifest_entry(self) -> dict:
        return {
            "generation_id": self.generation.generation_id,
            "family": self.generation.family.value,
            "collection_name": self.collection_name,
            "source_state": self.source_state,
            "embedding_identity": self.generation.space.identity,
            "metric": self.generation.space.metric.value,
            "metric_source_sha256": self.metric_source_sha256,
            "embedding_source_sha256": self.embedding_source_sha256,
            "count": self.source_count,
            "manifest_sha256": self.manifest_sha256,
            "ordered_sha256": self.ordered_sha256,
        }


@dataclass(frozen=True, slots=True)
class LegacySnapshot:
    import_id: str
    dataset_id: str
    source_tree_sha256: str
    java_revision: str
    java_fingerprint: str
    authority_versions_sha256: str
    # True absence must be established from the frozen actual source filesystem.
    ledger_present: bool
    ledger_source_sha256: str | None
    generations: tuple[LegacyGeneration, ...]
    commands: tuple[LegacyCommand, ...]

    def manifest(self) -> bytes:
        if not isinstance(self.import_id, str) or not self.import_id or len(self.import_id)>256:
            raise ValueError("Explicit import identity is required")
        if not isinstance(self.dataset_id, str) or not self.dataset_id or not self.java_revision:
            raise ValueError("Source dataset and Java revision must be explicit")
        if any(not isinstance(value,str) or _SHA.fullmatch(value) is None for value in (
            self.source_tree_sha256, self.java_fingerprint, self.authority_versions_sha256
        )):
            raise ValueError("Source identity evidence is unavailable")
        if type(self.ledger_present) is not bool:
            raise ValueError("Original ledger presence must be observed")
        if self.ledger_present:
            if not isinstance(self.ledger_source_sha256,str) or _SHA.fullmatch(self.ledger_source_sha256) is None:
                raise ValueError("Original ledger byte identity is missing")
        elif self.commands or self.ledger_source_sha256 is not None:
            raise ValueError("Absent ledger cannot contain invented commands")
        if len({command.identity for command in self.commands}) != len(self.commands):
            raise ValueError("Duplicate command identity in original ledger")
        for generation in self.generations:
            generation.verify()
        if len({(g.generation.family,g.collection_name) for g in self.generations}) != len(self.generations):
            raise ValueError("Duplicate legacy physical collection")
        if len({(g.generation.family,g.generation.generation_id) for g in self.generations}) != len(self.generations):
            raise ValueError("Duplicate legacy generation identity")
        active = [g for g in self.generations if g.source_state=="active"]
        if len(active)!=2 or {g.generation.family for g in active}!=set(IndexFamily):
            raise ValueError("Legacy active manifest must bind both exact collections")
        return canonical_json({
            "format": 1, "dataset_id": self.dataset_id,
            "source_tree_sha256": self.source_tree_sha256,
            "java_revision": self.java_revision, "java_fingerprint": self.java_fingerprint,
            "authority_versions_sha256": self.authority_versions_sha256,
            "ledger_present": self.ledger_present,"ledger_source_sha256": self.ledger_source_sha256,
            "generations":[g.manifest_entry() for g in self.generations],
            "commands":[[c.identity,c.version,c.complete] for c in sorted(self.commands,key=lambda c:c.identity)],
        })


def verify_java_evidence(snapshot: LegacySnapshot, revisions: Mapping[str,int]) -> None:
    """A snapshot must not restore erased or future business identities.

    The legacy command ledger does not distinguish delete from upsert. Never
    invent operation semantics for it: require the actual current authoritative
    Java snapshot, including the typed user/record key for every history row.
    Older retained published versions are preserved but remain subject to Java
    visibility on every retrieval. Unowned legacy rows remain inaccessible.
    """
    if any(not isinstance(key,str) or _COMMAND.fullmatch(key) is None or
           type(value) is not int or value < 1 for key,value in revisions.items()):
        raise ValueError("Invalid authoritative Java evidence revision mapping")
    if sha256(canonical_json(dict(revisions))).hexdigest()!=snapshot.authority_versions_sha256:
        raise StaleGeneration("Authoritative Java version mapping differs")
    for collection in snapshot.generations:
        for row in collection.documents:
            identity = document_erasure_identity(collection.generation.family,row)
            if identity is None:
                # Curated/Amap knowledge and incomplete orphan history have no
                # Java-owned identity. Such history cannot be queried by a user.
                continue
            key, version = identity
            if key not in revisions:
                raise IndexStateError("Legacy source contains no-longer-authoritative evidence")
            if collection.generation.family is IndexFamily.HISTORY:
                version=row.metadata.get("record_version")
            if type(version) is not int or not 1<=version<=revisions[key]:
                raise IndexStateError("Legacy source contains unproven business evidence version")


class LegacyImporter(GenerationRepository):
    def import_snapshot(self, snapshot: LegacySnapshot, *, java_revisions: Mapping[str,int],
                        confirmed_java_revision: str, confirmed_java_fingerprint: str) -> bool:
        """Return False for an exact already-activated import; never replay writes.

        New imports target a virgin dedicated database and commit all generations,
        command versions and active pointers together. Existing application state
        cannot be overwritten by a backup. The caller must freeze Java writes
        during the final isolated upgrade; the explicit confirmed snapshot values
        must come from the same current Java authority as the export.
        """
        manifest=snapshot.manifest()
        digest=sha256(manifest).hexdigest()
        if confirmed_java_revision!=snapshot.java_revision or confirmed_java_fingerprint!=snapshot.java_fingerprint:
            raise StaleGeneration("Authoritative Java evidence snapshot changed")
        verify_java_evidence(snapshot,java_revisions)
        with self.database.transaction() as connection:
            base=self._lock_dataset(connection)
            marker=connection.execute(
                "SELECT dataset_id,enrollment_state FROM agent_storage.dataset WHERE singleton"
            ).fetchone()
            if marker is None or marker["dataset_id"]!=snapshot.dataset_id:
                raise IndexStateError("Import source dataset differs")
            prior=connection.execute(
                """SELECT import_id,manifest_sha256,state,manifest_canonical FROM agent_storage.legacy_import
                WHERE import_id=%s OR (dataset_id=%s AND manifest_sha256=%s)""",
                (snapshot.import_id,snapshot.dataset_id,digest),
            ).fetchall()
            if prior:
                if len(prior)==1 and prior[0]["import_id"]==snapshot.import_id and prior[0]["manifest_sha256"]==digest and bytes(
                    prior[0]["manifest_canonical"]
                )==manifest and prior[0]["state"]=="activated":
                    return False
                raise IndexStateError("Import identity or content conflicts with existing evidence")
            if marker["enrollment_state"]!="legacy_pending":
                raise IndexStateError("Legacy import requires explicitly pending enrollment")
            if base!=0:
                raise IndexStateError("Existing dataset has mutations; refuse backup overwrite")
            used=connection.execute(
                """SELECT EXISTS(SELECT 1 FROM agent_storage.index_generation) OR
                  EXISTS(SELECT 1 FROM agent_storage.index_command) OR
                  EXISTS(SELECT 1 FROM agent_storage.index_erasure) AS occupied"""
            ).fetchone()
            if not used or used["occupied"]:
                raise IndexStateError("Import target is not a virgin index dataset")
            import json
            connection.execute(
                """INSERT INTO agent_storage.legacy_import(import_id,dataset_id,manifest_sha256,state,manifest,manifest_canonical)
                VALUES(%s,%s,%s,'staging',%s,%s)""",
                (snapshot.import_id,snapshot.dataset_id,digest,self.database.jsonb(json.loads(manifest)),manifest),
            )
            for command in snapshot.commands:
                connection.execute(
                    "INSERT INTO agent_storage.index_command(identity,version,complete) VALUES(%s,%s,%s)",
                    (command.identity,command.version,command.complete),
                )
            # The old ledger cannot establish an operation type. Retain its
            # exact command record and separately record observed authoritative
            # absence, rather than claiming a historical delete was performed.
            for command in snapshot.commands:
                if command.identity not in java_revisions:
                    connection.execute(
                        """INSERT INTO agent_storage.index_erasure(identity,version,reason)
                        VALUES(%s,%s,'legacy_authoritative_absence')""",
                        (command.identity,command.version),
                    )
            for item in snapshot.generations:
                ref=item.generation
                connection.execute(
                    """INSERT INTO agent_storage.index_generation
                    (generation_id,family,collection_name,dataset_id,embedding_identity,embedding_key,dimensions,
                    metric,state,source_fingerprint,source_revision,base_dataset_revision,expected_count,write_offset,
                    manifest_sha256,ordered_manifest_sha256)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'building',%s,%s,0,%s,%s,%s,%s)""",
                    (ref.generation_id,ref.family.value,item.collection_name,snapshot.dataset_id,
                     self.database.jsonb(ref.space.identity),ref.space.key,ref.space.dimensions,ref.space.metric.value,
                     snapshot.java_fingerprint,snapshot.java_revision,item.source_count,item.source_count,
                     item.manifest_sha256,item.ordered_sha256),
                )
                self._verify_erasures(connection,ref,item.documents)
                for offset in range(0,len(item.documents),128):
                    self._insert_rows(connection,ref,item.documents[offset:offset+128])
                stored=self._read_manifest(connection,ref)
                if (manifest_digest(stored,ref.space)!=(item.source_count,item.manifest_sha256) or
                    ordered_manifest_digest(stored,ref.space)!=(item.source_count,item.ordered_sha256)):
                    raise IndexStateError("Imported database does not match exact source")
                connection.execute(
                    """UPDATE agent_storage.index_generation SET state=%s WHERE generation_id=%s AND family=%s""",
                    (item.source_state,ref.generation_id,ref.family.value),
                )
                if item.source_state=="active":
                    connection.execute(
                        "INSERT INTO agent_storage.active_index(family,generation_id) VALUES(%s,%s)",
                        (ref.family.value,ref.generation_id),
                    )
            self._bump_dataset(connection)
            connection.execute(
                "UPDATE agent_storage.legacy_import SET state='activated',completed_at=now() WHERE import_id=%s",
                (snapshot.import_id,),
            )
            return True

"""Staged generations and exact migration manifests.

All embedding and snapshot collection happens outside SQL transactions. A
stage keeps the revision observed when the source was read; activation is
a compare-and-swap over both families in one transaction.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import struct
from typing import Sequence

from .contracts import (
    DistanceMetric, GenerationRef, IndexDocument, IndexFamily,
    canonical_json, manifest_digest, ordered_manifest_digest,
    pgvector_binary_fp32_bytes,
)
from .postgres_index import (
    IndexStateError, PostgresIndexRepository, StaleGeneration,
    _metadata_from_row, _row_generation, document_erasure_identity, erased_at_version,
)


@dataclass(frozen=True, slots=True)
class StageSource:
    fingerprint: str
    revision: str
    base_dataset_revision: int
    expected_count: int

    def __post_init__(self):
        if re.fullmatch(r"[0-9a-f]{64}", self.fingerprint) is None:
            raise ValueError("Source fingerprint must be explicit")
        if not isinstance(self.revision, str) or not self.revision or len(self.revision) > 256:
            raise ValueError("Source snapshot revision must be explicit")
        if type(self.base_dataset_revision) is not int or self.base_dataset_revision < 0:
            raise ValueError("Invalid base dataset revision")
        if type(self.expected_count) is not int or self.expected_count < 0:
            raise ValueError("Invalid expected record count")


class GenerationRepository(PostgresIndexRepository):
    def current_state(self):
        """Read both active pointers and the global mutation revision together."""
        refs = {}
        with self.database.transaction(read_only=True) as connection:
            row = connection.execute(
                "SELECT mutation_revision FROM agent_storage.dataset WHERE singleton"
            ).fetchone()
            if row is None or type(row["mutation_revision"]) is not int:
                raise IndexStateError("Dataset revision is unavailable")
            for family in IndexFamily:
                active = self._active_row(connection, family)
                if active and active["state"] != "active":
                    raise IndexStateError("Persisted active pointer is inconsistent")
                refs[family] = None if active is None else _row_generation(active)
            return row["mutation_revision"], refs

    def dynamic_knowledge(self, ref: GenerationRef):
        """Internal rebuild input; only the current public Amap source family."""
        if ref.family is not IndexFamily.KNOWLEDGE:
            raise ValueError("Not a public knowledge generation")
        from .contracts import RetrievalHit
        with self.database.transaction(read_only=True) as connection:
            self._ensure_active(connection, ref)
            rows = connection.execute(
                """SELECT vector_id,content,metadata_canonical FROM agent_storage.index_chunk
                WHERE generation_id=%s AND family=%s AND metadata->>'source' LIKE 'gaode:%%'
                ORDER BY ordinal""",
                (ref.generation_id,ref.family.value),
            ).fetchall()
            return [RetrievalHit(row["vector_id"],row["content"],_metadata_from_row(row)) for row in rows]

    def static_knowledge(self, ref: GenerationRef):
        """Only the curated Markdown corpus, for explicit retrieval evaluation."""
        if ref.family is not IndexFamily.KNOWLEDGE:
            raise ValueError("Not a public knowledge generation")
        from .contracts import RetrievalHit
        with self.database.transaction(read_only=True) as connection:
            self._ensure_active(connection,ref)
            rows=connection.execute(
                """SELECT vector_id,content,metadata_canonical FROM agent_storage.index_chunk
                WHERE generation_id=%s AND family=%s AND metadata->>'source_type'='markdown'
                ORDER BY ordinal""",(ref.generation_id,ref.family.value),
            ).fetchall()
            return [RetrievalHit(row["vector_id"],row["content"],_metadata_from_row(row)) for row in rows]

    def pending_pair(self, source_fingerprint: str, revision: str, base: int, *, restart: bool):
        """Resume only a complete pair of matching new rebuild stages."""
        with self.database.transaction() as connection:
            if self._lock_dataset(connection) != base:
                raise StaleGeneration("Dataset changed before rebuild start")
            rows = connection.execute(
                """SELECT * FROM agent_storage.index_generation WHERE state IN ('building','ready')
                AND base_dataset_revision=%s ORDER BY created_at DESC,generation_id,family""",
                (base,),
            ).fetchall()
            if restart:
                for row in rows:
                    connection.execute(
                        "UPDATE agent_storage.index_generation SET state='abandoned' WHERE generation_id=%s AND family=%s",
                        (row["generation_id"],row["family"]),
                    )
                return None
            if not rows:
                return None
            latest=rows[0]["generation_id"]
            pair=[row for row in rows if row["generation_id"]==latest]
            if (len(pair)!=2 or {row["family"] for row in pair}!={family.value for family in IndexFamily}
                or any(row["source_fingerprint"]!=source_fingerprint or row["source_revision"]!=revision for row in pair)):
                raise StaleGeneration("Existing interrupted source differs; explicitly restart a fresh generation")
            return {_row_generation(row).family:(_row_generation(row),row["write_offset"],row["state"]) for row in pair}

    def create_pair(self, generations: Sequence[tuple[GenerationRef,StageSource,str]]) -> None:
        if len(generations)!=2 or {ref.family for ref,_,_ in generations}!=set(IndexFamily):
            raise ValueError("Both staged families are required")
        if len({ref.generation_id for ref,_,_ in generations})!=1:
            raise ValueError("Staged pair must share one generation identity")
        with self.database.transaction() as connection:
            revision=self._lock_dataset(connection)
            for ref,source,name in generations:
                if ref.mutation_revision!=0 or source.base_dataset_revision!=revision or not name:
                    raise StaleGeneration("Build source changed before paired creation")
                connection.execute(
                    """INSERT INTO agent_storage.index_generation
                    (generation_id,family,collection_name,dataset_id,embedding_identity,embedding_key,
                     dimensions,metric,state,source_fingerprint,source_revision,base_dataset_revision,expected_count)
                    SELECT %s,%s,%s,dataset_id,%s,%s,%s,%s,'building',%s,%s,%s,%s
                    FROM agent_storage.dataset WHERE singleton""",
                    (ref.generation_id,ref.family.value,name,self.database.jsonb(ref.space.identity),ref.space.key,
                     ref.space.dimensions,ref.space.metric.value,source.fingerprint,source.revision,revision,source.expected_count),
                )

    def verify_source_documents(self, generation: GenerationRef, expected, *, ready: bool = False) -> None:
        """Confirm all staged source IDs, text and metadata and exact FP32 write hashes.

        Resuming never re-embeds a committed batch. Stored FP32 bytes must match
        the recorded write checksum and the newly observed authoritative source
        rows must match every original staged row before activation.
        """
        with self.database.transaction() as connection:
            revision=self._lock_dataset(connection)
            row=self._stage_row(connection,generation)
            if ((row["state"] != ("ready" if ready else "building")) or revision!=row["base_dataset_revision"]
                or row["write_offset"]!=row["expected_count"] or len(expected)!=row["expected_count"]):
                raise StaleGeneration("Staged generation or offset differs")
            documents=self._read_manifest(connection,generation)
            if len(documents)!=len(expected):
                raise IndexStateError("Staged source count differs")
            for doc,(identity,content,metadata) in zip(documents,expected,strict=True):
                if doc.vector_id!=identity or doc.content!=content or doc.metadata_canonical!=canonical_json(metadata):
                    raise IndexStateError("Staged source content or order differs")
            self._verify_erasures(connection,generation,documents)
            digest=manifest_digest(documents,generation.space)[1]
            ordered=ordered_manifest_digest(documents,generation.space)[1]
            if ready:
                if digest!=row["manifest_sha256"] or ordered!=row["ordered_manifest_sha256"]:
                    raise IndexStateError("Previously verified source changed")
                return
            connection.execute(
                """UPDATE agent_storage.index_generation SET state='ready',
                manifest_sha256=%s,ordered_manifest_sha256=%s WHERE generation_id=%s AND family=%s""",
                (digest,ordered,generation.generation_id,generation.family.value),
            )

    def dataset_revision(self) -> int:
        with self.database.transaction(read_only=True) as connection:
            row = connection.execute(
                "SELECT mutation_revision FROM agent_storage.dataset WHERE singleton"
            ).fetchone()
            if row is None or type(row["mutation_revision"]) is not int:
                raise IndexStateError("Dataset revision is unavailable")
            return row["mutation_revision"]

    @staticmethod
    def _stage_row(connection, generation: GenerationRef):
        row = connection.execute(
            """SELECT * FROM agent_storage.index_generation
            WHERE generation_id=%s AND family=%s FOR UPDATE""",
            (generation.generation_id, generation.family.value),
        ).fetchone()
        if row is None or _row_generation(row) != generation:
            raise StaleGeneration("Staged generation identity changed")
        return row

    def create(self, generation: GenerationRef, source: StageSource, collection_name: str) -> None:
        """Use an immutable, never-reused physical generation name.
        Legacy imports retain the actual old collection name exactly; the import
        ledger must recognize an identical completed replay before creating rows.
        New rebuilds use unique physical names, never the old active name.
        """
        if generation.mutation_revision != 0:
            raise ValueError("A new generation must start at revision zero")
        if not isinstance(collection_name, str) or not collection_name:
            raise ValueError("Original collection identity is required")
        with self.database.transaction() as connection:
            if self._lock_dataset(connection) != source.base_dataset_revision:
                raise StaleGeneration("Dataset changed after source snapshot")
            connection.execute(
                """INSERT INTO agent_storage.index_generation
                (generation_id,family,collection_name,dataset_id,embedding_identity,embedding_key,
                 dimensions,metric,state,source_fingerprint,source_revision,base_dataset_revision,expected_count)
                SELECT %s,%s,%s,dataset_id,%s,%s,%s,%s,'building',%s,%s,%s,%s
                FROM agent_storage.dataset WHERE singleton""",
                (generation.generation_id, generation.family.value, collection_name,
                 self.database.jsonb(generation.space.identity), generation.space.key,
                 generation.space.dimensions, generation.space.metric.value, source.fingerprint,
                 source.revision, source.base_dataset_revision, source.expected_count),
            )

    def append(self, generation: GenerationRef, offset: int,
               documents: Sequence[IndexDocument], *, legacy_import: bool = False) -> int:
        if type(offset) is not int or offset < 0 or not documents:
            raise ValueError("Invalid stage batch")
        checked = [doc.validated(generation.family, generation.space, legacy_import=legacy_import)
                   for doc in documents]
        if len({doc.vector_id for doc in checked}) != len(checked):
            raise ValueError("Duplicate vector IDs in stage batch")
        if generation.space.metric is DistanceMetric.COSINE and any(not any(doc.embedding) for doc in checked):
            raise ValueError("Zero cosine source vector requires explicit investigation")
        with self.database.transaction() as connection:
            base = self._lock_dataset(connection)
            state = self._stage_row(connection, generation)
            if state["state"] != "building" or base != state["base_dataset_revision"]:
                raise StaleGeneration("Stage is not writable against this dataset revision")
            if offset != state["write_offset"] or offset + len(checked) > state["expected_count"]:
                raise IndexStateError("Stage offset or expected count differs")
            self._verify_erasures(connection, generation, checked)
            existing = connection.execute(
                """SELECT count(*) AS found FROM agent_storage.index_chunk
                WHERE generation_id=%s AND family=%s AND vector_id=ANY(%s)""",
                (generation.generation_id, generation.family.value, [doc.vector_id for doc in checked]),
            ).fetchone()
            if existing["found"]:
                raise IndexStateError("A source ID is already staged; never silently overwrite")
            self._insert_rows(connection, generation, checked)
            connection.execute(
                """UPDATE agent_storage.index_generation SET write_offset=%s
                WHERE generation_id=%s AND family=%s""",
                (offset + len(checked), generation.generation_id, generation.family.value),
            )
            return offset + len(checked)

    @staticmethod
    def _read_manifest(connection, generation: GenerationRef):
        rows = connection.execute(
            """SELECT vector_id,content,metadata_canonical,embedding_fp32_sha256,
            public.vector_send(embedding) AS binary_vector,ordinal
            FROM agent_storage.index_chunk WHERE generation_id=%s AND family=%s
            ORDER BY ordinal""",
            (generation.generation_id, generation.family.value),
        )
        documents = []
        for ordinal, row in enumerate(rows, 1):
            if row["ordinal"] != ordinal:
                raise IndexStateError("Staged source order is not contiguous")
            binary = pgvector_binary_fp32_bytes(bytes(row["binary_vector"]), generation.space.dimensions)
            if hashlib.sha256(binary).hexdigest() != row["embedding_fp32_sha256"]:
                raise IndexStateError("Stored vector differs from source FP32 bytes")
            document = IndexDocument.checked(
                generation.family, generation.space, row["vector_id"], row["content"],
                _metadata_from_row(row), struct.unpack("<" + "f"*generation.space.dimensions, binary),
                legacy_import=True,
            )
            documents.append(document)
        return documents

    def verify(self, generation: GenerationRef, expected: tuple[int, str],
               ordered_expected: tuple[int, str]) -> None:
        with self.database.transaction() as connection:
            base = self._lock_dataset(connection)
            state = self._stage_row(connection, generation)
            if state["state"] != "building" or base != state["base_dataset_revision"]:
                raise StaleGeneration("Staged generation or dataset revision changed")
            if state["write_offset"] != state["expected_count"] or expected[0] != state["expected_count"]:
                raise IndexStateError("Staged source is incomplete")
            documents = self._read_manifest(connection, generation)
            if manifest_digest(documents, generation.space) != expected or ordered_manifest_digest(
                documents, generation.space
            ) != ordered_expected:
                raise IndexStateError("Staged source count, content, metadata, order or vectors differ")
            self._verify_erasures(connection, generation, documents)
            connection.execute(
                """UPDATE agent_storage.index_generation SET state='ready',
                manifest_sha256=%s,ordered_manifest_sha256=%s WHERE generation_id=%s AND family=%s""",
                (expected[1], ordered_expected[1], generation.generation_id, generation.family.value),
            )

    def activate_pair(self, generations: Sequence[GenerationRef], *,
                      source_fingerprint: str, source_revision: str,
                      previous: dict[IndexFamily, GenerationRef | None]) -> None:
        if len(generations) != 2 or {ref.family for ref in generations} != set(IndexFamily):
            raise ValueError("Activation requires both source families")
        if set(previous) != set(IndexFamily):
            raise ValueError("Activation requires both observed prior generations")
        with self.database.transaction() as connection:
            revision = self._lock_dataset(connection)
            for ref in generations:
                state = self._stage_row(connection, ref)
                if (state["state"] != "ready" or state["base_dataset_revision"] != revision
                    or state["source_fingerprint"] != source_fingerprint
                    or state["source_revision"] != source_revision
                    or not state["manifest_sha256"] or not state["ordered_manifest_sha256"]):
                    raise StaleGeneration("Verified generation or authoritative snapshot changed")
                old = self._active_row(connection, ref.family)
                if (None if old is None else _row_generation(old)) != previous[ref.family]:
                    raise StaleGeneration("Prior active index changed")
            for ref in generations:
                connection.execute(
                    "UPDATE agent_storage.index_generation SET state='retained' WHERE family=%s AND state='active'",
                    (ref.family.value,),
                )
                connection.execute(
                    "UPDATE agent_storage.index_generation SET state='active' WHERE generation_id=%s AND family=%s",
                    (ref.generation_id, ref.family.value),
                )
                connection.execute(
                    """INSERT INTO agent_storage.active_index(family,generation_id) VALUES(%s,%s)
                    ON CONFLICT(family) DO UPDATE SET generation_id=excluded.generation_id,activated_at=now()""",
                    (ref.family.value, ref.generation_id),
                )
            self._bump_dataset(connection)

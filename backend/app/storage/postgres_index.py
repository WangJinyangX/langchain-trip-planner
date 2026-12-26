"""PostgreSQL implementation of the Agent index and versioned index commands.

Application reads are scoped, immutable generation references. All live
mutations serialize on the Agent dataset's revision row; command completion and
the persisted index effect are in the same transaction.
"""
from __future__ import annotations

from dataclasses import replace as replace_dataclass
import json
import math
from numbers import Real
from typing import Any, Iterable, Sequence

from .contracts import (
    CommandResult, DistanceMetric, EmbeddingSpace, GenerationRef, IndexCommand,
    IndexDocument, IndexFamily, IndexFilter, MAX_QUERY_LIMIT, RetrievalHit,
    canonical_json, fp32_values,
)
from .database import TransactionDatabase


class IndexStateError(RuntimeError):
    """The persisted index contract is missing or inconsistent."""


class StaleGeneration(IndexStateError):
    """The caller's generation or mutation version no longer matches."""


_DISTANCE_OPERATORS = {
    DistanceMetric.L2: "OPERATOR(public.<->)",
    DistanceMetric.COSINE: "OPERATOR(public.<=>)",
    DistanceMetric.INNER_PRODUCT: "OPERATOR(public.<#>)",
}


def _row_generation(row: dict[str, Any]) -> GenerationRef:
    try:
        space = EmbeddingSpace.from_identity(row["embedding_identity"], row["metric"])
        if row["embedding_key"] != space.key or row["dimensions"] != space.dimensions:
            raise ValueError()
        return GenerationRef(
            row["generation_id"], IndexFamily(row["family"]), space, row["mutation_revision"],
        )
    except (KeyError, TypeError, ValueError):
        raise IndexStateError("Persisted generation embedding identity is inconsistent") from None


def _metadata_from_row(row: dict[str, Any]) -> dict[str, Any]:
    try:
        raw = bytes(row["metadata_canonical"])
        data = json.loads(raw)
        if not isinstance(data, dict) or canonical_json(data) != raw:
            raise ValueError()
        return data
    except (KeyError, TypeError, UnicodeError, ValueError):
        raise IndexStateError("Persisted canonical metadata is inconsistent") from None


def _distance(metric: DistanceMetric, value: Any) -> float:
    # Chroma's l2 metric reports squared L2; pgvector's <-> orders by L2.
    # Chroma's ip distance is 1-dot; pgvector <#> returns negative dot.
    raw = float(value)
    if not math.isfinite(raw):
        raise IndexStateError("Index returned a non-finite distance")
    if metric is DistanceMetric.L2:
        if raw < 0:
            raise IndexStateError("Index returned a negative L2 distance")
        raw = raw * raw
    elif metric is DistanceMetric.INNER_PRODUCT:
        raw += 1.0
    if not math.isfinite(raw):
        raise IndexStateError("Index returned a non-finite converted distance")
    return raw


def document_erasure_identity(family: IndexFamily, document: IndexDocument) -> tuple[str, int | None] | None:
    """Identity of a row eligible for Java visibility, not a guessed owner."""
    if family is IndexFamily.HISTORY:
        scope = document.history_scope
        return None if scope is None else (f"history:{scope[0]}:{scope[1]}", None)
    metadata = document.metadata
    identity = metadata.get("document_id")
    if type(identity) is not int or identity < 1:
        return None
    version = metadata.get("document_version")
    return f"document:{identity}", version if type(version) is int and version >= 1 else None


def erased_at_version(family: IndexFamily, version: int | None, erase_version: int) -> bool:
    # History job identifiers and record version counters are different domains.
    # An erased history ID stays erased; document republishing requires a newer
    # positively proven version. Missing metadata never authorizes resurrection.
    return family is IndexFamily.HISTORY or version is None or version <= erase_version


class PostgresIndexRepository:
    def __init__(self, database: TransactionDatabase):
        self.database = database

    @staticmethod
    def _active_row(connection, family: IndexFamily):
        return connection.execute(
            """
            SELECT g.generation_id, g.family, g.embedding_identity, g.embedding_key,
                   g.dimensions, g.metric, g.mutation_revision, g.state
            FROM agent_storage.active_index a
            JOIN agent_storage.index_generation g
              ON (g.generation_id, g.family) = (a.generation_id, a.family)
            WHERE a.family = %s
            """, (family.value,),
        ).fetchone()

    def active_refs(self) -> dict[IndexFamily, GenerationRef | None]:
        """Read both current immutable generation references in one snapshot."""
        result = {}
        with self.database.transaction(read_only=True) as connection:
            for family in IndexFamily:
                row = self._active_row(connection, family)
                if row is not None and row["state"] != "active":
                    raise IndexStateError("Active pointer does not reference an active generation")
                result[family] = None if row is None else _row_generation(row)
        return result

    def active(self, family: IndexFamily, space: EmbeddingSpace) -> GenerationRef | None:
        with self.database.transaction(read_only=True) as connection:
            row = self._active_row(connection, family)
            if row is None:
                return None
            ref = _row_generation(row)
            if row["state"] != "active" or ref.space != space:
                raise IndexStateError("Active index has a different embedding space or state")
            return ref

    def _ensure_active(self, connection, ref: GenerationRef) -> None:
        row = self._active_row(connection, ref.family)
        if row is None or row["state"] != "active" or _row_generation(row) != ref:
            raise StaleGeneration("Index changed; obtain a new active generation")

    def _criteria(self, family: IndexFamily, criteria: IndexFilter) -> tuple[str, list[Any]]:
        data = criteria.as_json()
        parts: list[str] = []
        values: list[Any] = []
        if family is IndexFamily.HISTORY:
            # JSONB recognizes numerically equal JSON 7 and 7.0, whereas the
            # tenant identity must be a validated original integer. Use typed
            # columns populated only from authoritative canonical metadata.
            for field, column in (("user_id", "history_user_id"), ("record_id", "history_record_id")):
                if field in data:
                    parts.append(f"{column} = %s")
                    values.append(data.pop(field))
        if data:
            parts.append("metadata @> %s")
            values.append(self.database.jsonb(data))
        return " AND ".join(parts), values

    def _read_predicate(self, ref: GenerationRef, criteria: IndexFilter) -> tuple[str, list[Any]]:
        criteria.require_read_scope(ref.family)
        extra, params = self._criteria(ref.family, criteria)
        if not extra:
            raise ValueError("A scoped retrieval predicate is required")
        return "generation_id = %s AND family = %s AND " + extra, [ref.generation_id, ref.family.value, *params]

    def has_scope(self, generation: GenerationRef, criteria: IndexFilter) -> bool:
        predicate, params = self._read_predicate(generation, criteria)
        with self.database.transaction(read_only=True) as connection:
            self._ensure_active(connection, generation)
            row = connection.execute(
                "SELECT 1 AS present FROM agent_storage.index_chunk WHERE " + predicate + " LIMIT 1",
                params,
            ).fetchone()
            return row is not None

    def list_scope(self, generation: GenerationRef, criteria: IndexFilter) -> Sequence[RetrievalHit]:
        predicate, params = self._read_predicate(generation, criteria)
        with self.database.transaction(read_only=True) as connection:
            self._ensure_active(connection, generation)
            rows = connection.execute(
                "SELECT vector_id, content, metadata_canonical FROM agent_storage.index_chunk WHERE "
                + predicate + ' ORDER BY ordinal, vector_id COLLATE "C"',
                params,
            ).fetchall()
            return [RetrievalHit(row["vector_id"], row["content"], _metadata_from_row(row)) for row in rows]

    def nearest(
        self, generation: GenerationRef, query: Iterable[Real], criteria: IndexFilter, *, limit: int,
    ) -> Sequence[RetrievalHit]:
        if type(limit) is not int or not 1 <= limit <= MAX_QUERY_LIMIT:
            raise ValueError("Invalid retrieval result limit")
        predicate, params = self._read_predicate(generation, criteria)
        vector = fp32_values(query, generation.space.dimensions)
        if generation.space.metric is DistanceMetric.COSINE and not any(vector):
            raise ValueError("Zero vector is not a valid cosine query")
        operator = _DISTANCE_OPERATORS[generation.space.metric]
        # The SQL fragments above are fixed identifiers/operators; all supplied
        # metadata, identities, vectors and limits use bound parameters.
        with self.database.transaction(read_only=True) as connection:
            self._ensure_active(connection, generation)
            rows = connection.execute(
                "SELECT vector_id, content, metadata_canonical, embedding " + operator
                + " %b AS raw_distance FROM agent_storage.index_chunk WHERE " + predicate
                + ' ORDER BY raw_distance, ordinal, vector_id COLLATE "C" LIMIT %s',
                [self.database.vector(vector), *params, limit],
            ).fetchall()
            return [
                RetrievalHit(row["vector_id"], row["content"], _metadata_from_row(row),
                             _distance(generation.space.metric, row["raw_distance"]))
                for row in rows
            ]

    @staticmethod
    def _lock_dataset(connection) -> int:
        # Every live mutation and generation activation must acquire this row
        # before command/generation rows to keep lock ordering consistent.
        row = connection.execute(
            "SELECT mutation_revision FROM agent_storage.dataset WHERE singleton FOR UPDATE"
        ).fetchone()
        if row is None or type(row["mutation_revision"]) is not int:
            raise IndexStateError("Agent dataset marker is unavailable")
        return row["mutation_revision"]

    @staticmethod
    def _bump_dataset(connection) -> None:
        updated = connection.execute(
            "UPDATE agent_storage.dataset SET mutation_revision = mutation_revision + 1 WHERE singleton"
        )
        if updated.rowcount != 1:
            raise IndexStateError("Agent dataset mutation revision is unavailable")

    @staticmethod
    def _validated_documents(
        generation: GenerationRef, documents: Sequence[IndexDocument], target: IndexFilter | None,
    ) -> list[IndexDocument]:
        if not documents and target is None:
            raise ValueError("An index write requires documents or an explicit replacement identity")
        checked = [doc.validated(generation.family, generation.space) for doc in documents]
        if len({doc.vector_id for doc in checked}) != len(checked):
            raise ValueError("Duplicate IDs in live index write")
        if target is not None:
            target.require_purge_scope(generation.family)
            expected = target.as_json()
            for doc in checked:
                metadata = doc.metadata
                if any(type(metadata.get(k)) is not type(v) or metadata.get(k) != v for k, v in expected.items()):
                    raise ValueError("Replacement includes a different document or history identity")
        if generation.space.metric is DistanceMetric.COSINE and any(not any(doc.embedding) for doc in checked):
            raise ValueError("Zero vector is not valid in a cosine generation")
        return checked

    def _verify_erasures(self, connection, generation: GenerationRef,
                         documents: Sequence[IndexDocument]) -> None:
        pairs = [pair for doc in documents
                 if (pair := document_erasure_identity(generation.family, doc)) is not None]
        if not pairs:
            return
        rows = connection.execute(
            "SELECT identity,version FROM agent_storage.index_erasure WHERE identity=ANY(%s)",
            ([identity for identity, _ in pairs],),
        ).fetchall()
        tombstones = {row["identity"]: row["version"] for row in rows}
        if any(identity in tombstones and erased_at_version(generation.family, version, tombstones[identity])
               for identity, version in pairs):
            raise IndexStateError("Source contains erased evidence; reject the entire stage")

    def _insert_rows(self, connection, generation: GenerationRef, documents: Sequence[IndexDocument]) -> None:
        if not documents:
            return
        # The dataset lock serializes all writes. Existing vector IDs retain
        # their order on upsert; new rows follow the existing observed order.
        order = connection.execute(
            "SELECT coalesce(max(ordinal),0) AS last_order FROM agent_storage.index_chunk "
            "WHERE generation_id=%s AND family=%s",
            (generation.generation_id, generation.family.value),
        ).fetchone()
        if not order or type(order["last_order"]) is not int or order["last_order"] < 0:
            raise IndexStateError("Index order is unavailable")
        rows = []
        for offset, doc in enumerate(documents, 1):
            scope = doc.history_scope if generation.family is IndexFamily.HISTORY else None
            rows.append((
                generation.generation_id, generation.family.value, generation.space.dimensions,
                doc.vector_id, order["last_order"] + offset, doc.content,
                self.database.jsonb(doc.metadata), doc.metadata_canonical,
                None if scope is None else scope[0], None if scope is None else scope[1],
                self.database.vector(doc.embedding), doc.vector_sha256(generation.space),
            ))
        with connection.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO agent_storage.index_chunk (
                    generation_id, family, dimensions, vector_id, ordinal, content, metadata, metadata_canonical,
                    history_user_id, history_record_id, embedding, embedding_fp32_sha256
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%b,%s)
                ON CONFLICT (generation_id, family, vector_id) DO UPDATE SET
                    content=excluded.content, metadata=excluded.metadata,
                    metadata_canonical=excluded.metadata_canonical,
                    history_user_id=excluded.history_user_id, history_record_id=excluded.history_record_id,
                    embedding=excluded.embedding, embedding_fp32_sha256=excluded.embedding_fp32_sha256
                """, rows,
            )

    def _replace_locked(
        self, connection, generation: GenerationRef,
        documents: Sequence[IndexDocument], target: IndexFilter | None,
    ) -> GenerationRef:
        self._ensure_active(connection, generation)
        self._verify_erasures(connection, generation, documents)
        if target is not None:
            target.require_purge_scope(generation.family)
            extra, params = self._criteria(generation.family, target)
            if not extra:
                raise ValueError("A concrete replacement identity is required")
            connection.execute(
                "DELETE FROM agent_storage.index_chunk WHERE generation_id=%s AND family=%s AND " + extra,
                [generation.generation_id, generation.family.value, *params],
            )
        self._insert_rows(connection, generation, documents)
        row = connection.execute(
            """
            UPDATE agent_storage.index_generation SET mutation_revision=mutation_revision+1
            WHERE generation_id=%s AND family=%s AND mutation_revision=%s
            RETURNING mutation_revision
            """,
            (generation.generation_id, generation.family.value, generation.mutation_revision),
        ).fetchone()
        if row is None:
            raise StaleGeneration("Index generation changed during write")
        self._bump_dataset(connection)
        return replace_dataclass(generation, mutation_revision=row["mutation_revision"])

    def replace(
        self, generation: GenerationRef, documents: Sequence[IndexDocument],
        *, replace: IndexFilter | None = None,
    ) -> GenerationRef:
        checked = self._validated_documents(generation, documents, replace)
        with self.database.transaction() as connection:
            self._lock_dataset(connection)
            return self._replace_locked(connection, generation, checked, replace)

    def _purge_locked(self, connection, family: IndexFamily, target: IndexFilter) -> int:
        target.require_purge_scope(family)
        extra, params = self._criteria(family, target)
        if not extra:
            raise ValueError("A concrete purge identity is required")
        deleted = connection.execute(
            "DELETE FROM agent_storage.index_chunk WHERE family=%s AND " + extra,
            [family.value, *params],
        ).rowcount
        # Retained, building and interrupted generations must be invalidated too;
        # a future activation cannot resurrect an erased document or history.
        connection.execute(
            "UPDATE agent_storage.index_generation SET mutation_revision=mutation_revision+1 WHERE family=%s",
            (family.value,),
        )
        self._bump_dataset(connection)
        return deleted

    def purge_all_generations(self, family: IndexFamily, criteria: IndexFilter) -> int:
        criteria.require_purge_scope(family)
        with self.database.transaction() as connection:
            self._lock_dataset(connection)
            return self._purge_locked(connection, family, criteria)

    def begin_command(self, command: IndexCommand) -> bool:
        with self.database.transaction() as connection:
            row = connection.execute(
                """
                INSERT INTO agent_storage.index_command AS current_command (identity, version, complete)
                VALUES (%s, %s, false)
                ON CONFLICT (identity) DO UPDATE SET
                    version=excluded.version, complete=false, updated_at=now()
                WHERE current_command.version < excluded.version OR
                    (current_command.version = excluded.version AND NOT current_command.complete)
                RETURNING version
                """, (command.identity, command.version),
            ).fetchone()
            return row is not None

    @staticmethod
    def _pending_command(connection, command: IndexCommand) -> bool:
        row = connection.execute(
            "SELECT version, complete FROM agent_storage.index_command WHERE identity=%s FOR UPDATE",
            (command.identity,),
        ).fetchone()
        return bool(row and row["version"] == command.version and not row["complete"])

    @staticmethod
    def _finish_command(connection, command: IndexCommand) -> None:
        result = connection.execute(
            """
            UPDATE agent_storage.index_command SET complete=true, updated_at=now()
            WHERE identity=%s AND version=%s AND NOT complete
            """, (command.identity, command.version),
        )
        if result.rowcount != 1:
            raise IndexStateError("Index command changed before acknowledgement")

    def apply_command_replace(
        self, command: IndexCommand, generation: GenerationRef, documents: Sequence[IndexDocument],
    ) -> CommandResult:
        if generation.family is not command.family:
            raise ValueError("Command and generation families differ")
        checked = self._validated_documents(generation, documents, command.target)
        with self.database.transaction() as connection:
            self._lock_dataset(connection)
            # Remote embedding is completed outside this transaction. A newer
            # command may have arrived in the meantime, so re-check the current
            # pending version before any persisted index mutation.
            if not self._pending_command(connection, command):
                return CommandResult(False)
            result = self._replace_locked(connection, generation, checked, command.target)
            self._finish_command(connection, command)
            return CommandResult(True, result)

    def apply_command_purge(self, command: IndexCommand) -> CommandResult:
        with self.database.transaction() as connection:
            self._lock_dataset(connection)
            if not self._pending_command(connection, command):
                return CommandResult(False)
            self._purge_locked(connection, command.family, command.target)
            connection.execute(
                """INSERT INTO agent_storage.index_erasure AS prior (identity, version)
                VALUES (%s,%s) ON CONFLICT (identity) DO UPDATE SET
                version=excluded.version, reason=excluded.reason, erased_at=now()
                WHERE excluded.version > prior.version""",
                (command.identity, command.version),
            )
            self._finish_command(connection, command)
            return CommandResult(True)

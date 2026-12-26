"""Storage-neutral contracts for the Agent's independently owned index.

No database or embedding calls occur here. The migration and online repository
must use the same validation and FP32 identity functions.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import math
from numbers import Real
import struct
from typing import Any, Iterable, Mapping, Protocol, Sequence
from urllib.parse import urlsplit


MAX_EMBEDDING_DIMENSIONS = 3072
MAX_QUERY_LIMIT = 1000


class IndexFamily(str, Enum):
    KNOWLEDGE = "trip_knowledge"
    HISTORY = "trip_history"


class DistanceMetric(str, Enum):
    L2 = "l2"
    COSINE = "cosine"
    INNER_PRODUCT = "ip"


def _text(value: Any, field: str, *, max_length: int | None = None) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"{field} must be nonempty text without NUL")
    if max_length is not None and len(value) > max_length:
        raise ValueError(f"{field} exceeds its maximum length")
    return value


def _json_value(value: Any) -> None:
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError("Metadata numbers must be finite")
        return
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("Metadata cannot contain NUL")
        return
    if isinstance(value, list):
        for item in value:
            _json_value(item)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _text(key, "metadata key")
            _json_value(item)
        return
    raise ValueError("Unsupported metadata JSON value")


def canonical_json(value: Any) -> bytes:
    """One stable UTF-8 representation for migration manifests, not a wire API."""
    _json_value(value)
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")


def _int_identity(value: Any, field: str) -> int:
    # bool is not an integer identity; record/user identifiers are positive SQL bigint.
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError(f"{field} must be a positive bigint")
    return value


@dataclass(frozen=True, slots=True)
class EmbeddingSpace:
    provider: str
    endpoint: str
    model: str
    dimensions: int
    metric: DistanceMetric

    @classmethod
    def from_identity(cls, identity: Mapping[str, Any], metric: str | DistanceMetric) -> EmbeddingSpace:
        if not isinstance(identity, Mapping) or set(identity) != {"provider", "endpoint", "model", "dimensions"}:
            raise ValueError("Embedding identity must contain provider, endpoint, model and dimensions")
        return cls(
            identity["provider"], identity["endpoint"], identity["model"], identity["dimensions"],
            DistanceMetric(metric),
        )

    def __post_init__(self) -> None:
        if self.provider not in {"openai", "compatible"}:
            raise ValueError("Unknown embedding provider identity")
        _text(self.endpoint, "embedding endpoint", max_length=2048)
        endpoint = urlsplit(self.endpoint)
        if (
            endpoint.scheme not in {"http", "https"} or not endpoint.hostname
            or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
        ):
            raise ValueError("Embedding endpoint must not contain credentials, query or fragment")
        _text(self.model, "embedding model", max_length=512)
        if type(self.dimensions) is not int or not 1 <= self.dimensions <= MAX_EMBEDDING_DIMENSIONS:
            raise ValueError("Embedding dimensions do not match the supported index space")
        if not isinstance(self.metric, DistanceMetric):
            raise ValueError("Explicit, supported distance metric is required")

    @property
    def identity(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "endpoint": self.endpoint,
            "model": self.model,
            "dimensions": self.dimensions,
        }

    @property
    def key(self) -> str:
        # A metric change is a distinct retrieval space even if the model is unchanged.
        return hashlib.sha256(canonical_json({**self.identity, "metric": self.metric.value})).hexdigest()


def fp32_bytes(values: Iterable[Real], dimensions: int) -> bytes:
    """Canonical little-endian FP32 vector bytes, rejecting overflow and non-finite data."""
    if type(dimensions) is not int or not 1 <= dimensions <= MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("Invalid vector dimensions")
    if isinstance(values, (str, bytes, bytearray)):
        raise ValueError("Expected a numeric vector")
    result = bytearray()
    for index, value in enumerate(values):
        if index >= dimensions:
            raise ValueError("Vector dimensions differ from the generation")
        if isinstance(value, bool) or not isinstance(value, Real):
            raise ValueError("Vector elements must be real numbers")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Vector elements must be finite")
        try:
            packed = struct.pack("<f", number)
        except (OverflowError, struct.error) as exc:
            raise ValueError("Vector element cannot be represented as FP32") from exc
        if not math.isfinite(struct.unpack("<f", packed)[0]):
            raise ValueError("Vector element cannot be represented as finite FP32")
        result.extend(packed)
    if len(result) != dimensions * 4:
        raise ValueError("Vector dimensions differ from the generation")
    return bytes(result)


def fp32_values(values: Iterable[Real], dimensions: int) -> tuple[float, ...]:
    return struct.unpack(f"<{dimensions}f", fp32_bytes(values, dimensions))


def pgvector_binary_fp32_bytes(payload: bytes | memoryview, dimensions: int) -> bytes:
    """Decode the official pgvector vector_send format without a float text conversion.

    The uint16 dimension/reserved header is followed by network-order FP32 bits.
    Reversing each four-byte element preserves the actual sign bit of zero.
    """
    raw = bytes(payload)
    if type(dimensions) is not int or not 1 <= dimensions <= MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("Invalid vector dimensions")
    if len(raw) != 4 + dimensions * 4:
        raise ValueError("Unexpected pgvector binary payload length")
    received, reserved = struct.unpack(">HH", raw[:4])
    if received != dimensions or reserved != 0:
        raise ValueError("Unexpected pgvector binary header")
    result = bytearray()
    for offset in range(4, len(raw), 4):
        part = raw[offset:offset + 4]
        if not math.isfinite(struct.unpack(">f", part)[0]):
            raise ValueError("Non-finite persisted vector element")
        result.extend(part[::-1])
    return bytes(result)


@dataclass(frozen=True, slots=True)
class IndexFilter:
    """Typed equality predicates. No user-supplied SQL/field names are accepted."""
    city: str | None = None
    user_id: int | None = None
    record_id: int | None = None
    document_id: int | None = None
    source: str | None = None
    source_type: str | None = None
    poi_id: str | None = None
    entity_name: str | None = None

    def __post_init__(self) -> None:
        for field in ("city", "source", "source_type", "poi_id", "entity_name"):
            value = getattr(self, field)
            if value is not None:
                _text(value, field)
        for field in ("user_id", "record_id", "document_id"):
            value = getattr(self, field)
            if value is not None:
                _int_identity(value, field)

    def as_json(self) -> dict[str, str | int]:
        return {
            field: value for field in (
                "city", "user_id", "record_id", "document_id", "source", "source_type", "poi_id", "entity_name",
            )
            if (value := getattr(self, field)) is not None
        }

    def require_read_scope(self, family: IndexFamily) -> None:
        """Application-facing retrieval must explicitly select a city or current user."""
        if family is IndexFamily.KNOWLEDGE:
            if self.city is None or self.user_id is not None or self.record_id is not None:
                raise ValueError("Public retrieval requires a city and cannot request private history")
        elif family is IndexFamily.HISTORY:
            if self.user_id is None or self.document_id is not None:
                raise ValueError("History retrieval requires the current user")
        else:
            raise ValueError("Unknown index family")

    def require_purge_scope(self, family: IndexFamily) -> None:
        """A persisted command can erase all generations only by a concrete identity."""
        if family is IndexFamily.KNOWLEDGE:
            if set(self.as_json()) != {"document_id"}:
                raise ValueError("Knowledge purge requires a document identity")
        elif family is IndexFamily.HISTORY:
            if set(self.as_json()) != {"user_id", "record_id"}:
                raise ValueError("History purge requires both user and record identities")
        else:
            raise ValueError("Unknown index family")


@dataclass(frozen=True, slots=True)
class GenerationRef:
    generation_id: str
    family: IndexFamily
    space: EmbeddingSpace
    mutation_revision: int

    def __post_init__(self) -> None:
        _text(self.generation_id, "generation id", max_length=256)
        if not isinstance(self.family, IndexFamily) or not isinstance(self.space, EmbeddingSpace):
            raise ValueError("Generation must have an explicit family and embedding space")
        if type(self.mutation_revision) is not int or self.mutation_revision < 0:
            raise ValueError("Invalid generation mutation revision")


@dataclass(frozen=True, slots=True)
class IndexDocument:
    vector_id: str
    content: str
    metadata_canonical: bytes
    embedding: tuple[float, ...]

    @classmethod
    def checked(
        cls, family: IndexFamily, space: EmbeddingSpace, vector_id: str,
        content: str, metadata: Mapping[str, Any], embedding: Iterable[Real],
        *, legacy_import: bool = False,
    ) -> IndexDocument:
        _text(vector_id, "vector id", max_length=1024)
        # Empty legacy documents are data; they must not be silently discarded by a migration.
        if not isinstance(content, str) or "\x00" in content:
            raise ValueError("Index content must be text without NUL")
        if not legacy_import and not content:
            raise ValueError("An indexed document must have content")
        if not isinstance(metadata, Mapping):
            raise ValueError("Metadata must be a JSON object")
        metadata_bytes = canonical_json(dict(metadata))
        normalized = json.loads(metadata_bytes)
        if family is IndexFamily.KNOWLEDGE:
            if "user_id" in normalized or "record_id" in normalized:
                raise ValueError("Private history cannot be imported into public knowledge")
            if not legacy_import:
                _text(normalized.get("city"), "knowledge city")
        elif family is IndexFamily.HISTORY:
            # Old rows without a valid user identity are preserved only as legacy data.
            # The required user-scoped read interface can never select them.
            if not legacy_import:
                _int_identity(normalized.get("user_id"), "history user id")
                _int_identity(normalized.get("record_id"), "history record id")
                _int_identity(normalized.get("record_version"), "history record version")
        else:
            raise ValueError("Unknown index family")
        return cls(vector_id, content, metadata_bytes, fp32_values(embedding, space.dimensions))

    @property
    def metadata(self) -> dict[str, Any]:
        # A caller can mutate its returned dict but never alter the authoritative
        # canonical bytes. JSONB is used for indexing; these bytes are the source
        # identity for migration and preserve numeric types and signed zero.
        if not isinstance(self.metadata_canonical, bytes):
            raise ValueError("Expected immutable canonical metadata bytes")
        value = json.loads(self.metadata_canonical)
        if not isinstance(value, dict) or canonical_json(value) != self.metadata_canonical:
            raise ValueError("Expected canonical JSON metadata")
        return value

    def validated(self, family: IndexFamily, space: EmbeddingSpace, *, legacy_import: bool = False) -> IndexDocument:
        checked = self.checked(
            family, space, self.vector_id, self.content, self.metadata,
            self.embedding, legacy_import=legacy_import,
        )
        if checked.metadata_canonical != self.metadata_canonical:
            raise ValueError("Metadata identity changed")
        return checked

    def vector_sha256(self, space: EmbeddingSpace) -> str:
        return hashlib.sha256(fp32_bytes(self.embedding, space.dimensions)).hexdigest()

    @property
    def history_scope(self) -> tuple[int, int] | None:
        """Separate typed tenant/record identity from legacy JSON metadata.

        PostgreSQL JSONB compares numerically equal floating-point and integer
        JSON values. Never use that equality to assign a missing or non-integer
        legacy user to a tenant.
        """
        try:
            return (
                _int_identity(self.metadata.get("user_id"), "history user id"),
                _int_identity(self.metadata.get("record_id"), "history record id"),
            )
        except ValueError:
            return None

    def digest(self, space: EmbeddingSpace) -> str:
        """Bind original ID, exact text, JSON metadata and FP32 vector identity."""
        # Revalidate canonical bytes even if a caller used the raw constructor.
        metadata = canonical_json(self.metadata)
        content = self.content.encode("utf-8")
        vector_id = self.vector_id.encode("utf-8")
        vector = fp32_bytes(self.embedding, space.dimensions)
        digest = hashlib.sha256()
        for part in (vector_id, content, metadata, vector):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
        return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class IndexCommand:
    family: IndexFamily
    target: IndexFilter
    version: int

    def __post_init__(self) -> None:
        self.target.require_purge_scope(self.family)
        _int_identity(self.version, "index command version")

    @property
    def identity(self) -> str:
        if self.family is IndexFamily.HISTORY:
            return f"history:{self.target.user_id}:{self.target.record_id}"
        return f"document:{self.target.document_id}"


@dataclass(frozen=True, slots=True)
class CommandResult:
    applied: bool
    generation: GenerationRef | None = None


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    vector_id: str
    content: str
    metadata: dict[str, Any]
    # None for metadata-only/lexical listing. L2 uses squared distance to match
    # the originating Chroma contract, while SQL orders by Euclidean distance.
    distance: float | None = None


def manifest_digest(documents: Iterable[IndexDocument], space: EmbeddingSpace) -> tuple[int, str]:
    """A count and deterministic digest; duplicate IDs are never silently merged."""
    rows = sorted((document.vector_id, document.digest(space)) for document in documents)
    if len({key for key, _ in rows}) != len(rows):
        raise ValueError("Duplicate vector IDs in an import generation")
    result = hashlib.sha256()
    for key, digest in rows:
        encoded = key.encode("utf-8")
        result.update(len(encoded).to_bytes(8, "big"))
        result.update(encoded)
        result.update(bytes.fromhex(digest))
    return len(rows), result.hexdigest()


def ordered_manifest_digest(documents: Iterable[IndexDocument], space: EmbeddingSpace) -> tuple[int, str]:
    """Preserve observed source order separately from the unordered identity set.

    Lexical ranking uses a stable input order for equal scores. A migration must
    measure the legacy order instead of recreating it from a newly sorted ID list.
    """
    seen = set()
    result = hashlib.sha256()
    for ordinal, document in enumerate(documents, 1):
        if document.vector_id in seen:
            raise ValueError("Duplicate vector IDs in an ordered import generation")
        seen.add(document.vector_id)
        result.update(ordinal.to_bytes(8, "big"))
        result.update(bytes.fromhex(document.digest(space)))
    return len(seen), result.hexdigest()


class IndexRepository(Protocol):
    """Domain interface separating application retrieval from migration/admin access."""

    def active(self, family: IndexFamily, space: EmbeddingSpace) -> GenerationRef | None: ...
    def has_scope(self, generation: GenerationRef, criteria: IndexFilter) -> bool: ...
    def list_scope(self, generation: GenerationRef, criteria: IndexFilter) -> Sequence[RetrievalHit]: ...
    def nearest(
        self, generation: GenerationRef, query: Iterable[Real], criteria: IndexFilter, *, limit: int,
    ) -> Sequence[RetrievalHit]: ...
    def replace(
        self, generation: GenerationRef, documents: Sequence[IndexDocument],
        *, replace: IndexFilter | None = None,
    ) -> GenerationRef: ...
    def purge_all_generations(self, family: IndexFamily, criteria: IndexFilter) -> int: ...

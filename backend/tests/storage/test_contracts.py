"""Pure contract tests; the PostgreSQL migration/adapter require separate real integration."""
import math
import struct
import unittest

from app.storage.contracts import (
    DistanceMetric,
    EmbeddingSpace,
    GenerationRef,
    IndexDocument,
    IndexFamily,
    IndexFilter,
    canonical_json,
    fp32_bytes,
    fp32_values,
    manifest_digest,
    pgvector_binary_fp32_bytes,
    ordered_manifest_digest,
)


IDENTITY = {
    "provider": "openai",
    "endpoint": "https://api.openai.com/v1",
    "model": "text-embedding-3-large",
    "dimensions": 3,
}
SPACE = EmbeddingSpace.from_identity(IDENTITY, "l2")


def knowledge(vector_id="k", content="fixture", metadata=None, vector=(0.25, -0.5, 1.0)):
    return IndexDocument.checked(
        IndexFamily.KNOWLEDGE, SPACE, vector_id, content,
        {"city": "fixture-a", "source": "fixture-source"} if metadata is None else metadata,
        vector,
    )


class EmbeddingContracts(unittest.TestCase):
    def test_distinct_metric_dimension_provider_or_model_are_distinct_spaces(self):
        self.assertEqual(SPACE.identity, IDENTITY)
        keys = {SPACE.key}
        for identity, metric in (
            (IDENTITY, "cosine"),
            (IDENTITY, "ip"),
            ({**IDENTITY, "dimensions": 3072}, "l2"),
            ({**IDENTITY, "model": "other"}, "l2"),
            ({**IDENTITY, "provider": "compatible", "endpoint": "https://fixture.invalid/v1"}, "l2"),
        ):
            keys.add(EmbeddingSpace.from_identity(identity, metric).key)
        self.assertEqual(len(keys), 6)

    def test_unknown_or_unproven_embedding_identity_rejected(self):
        for identity, metric in (
            ({**IDENTITY, "dimensions": True}, "l2"),
            ({**IDENTITY, "dimensions": 3073}, "l2"),
            ({**IDENTITY, "dimensions": 0}, "l2"),
            ({**IDENTITY, "provider": "unknown"}, "l2"),
            ({**IDENTITY, "endpoint": "https://name:pass@fixture.invalid"}, "l2"),
            ({**IDENTITY, "endpoint": "https://fixture.invalid/?key=x"}, "l2"),
            ({**IDENTITY, "model": ""}, "l2"),
            (IDENTITY, "unknown"),
            ({k: v for k, v in IDENTITY.items() if k != "model"}, "l2"),
        ):
            with self.subTest(identity=identity, metric=metric), self.assertRaises(ValueError):
                EmbeddingSpace.from_identity(identity, metric)

    def test_fp32_round_trip_includes_3072_and_signed_zero(self):
        values = [0.1, -0.0, 3.25] + [0.125] * 3069
        raw = fp32_bytes(values, 3072)
        self.assertEqual(len(raw), 3072 * 4)
        self.assertEqual(raw[:12], struct.pack("<fff", 0.1, -0.0, 3.25))
        decoded = fp32_values(values, 3072)
        self.assertEqual(fp32_bytes(decoded, 3072), raw)
        self.assertLess(math.copysign(1, decoded[1]), 0)

    def test_official_pgvector_binary_header_and_sign_bit(self):
        values = [0.25, -0.0, 3.125]
        wire = struct.pack(">HHfff", 3, 0, *values)
        self.assertEqual(pgvector_binary_fp32_bytes(wire, 3), fp32_bytes(values, 3))
        for invalid in (struct.pack(">HHfff", 2, 0, *values),
                        struct.pack(">HHfff", 3, 1, *values),
                        struct.pack(">HHfff", 3, 0, 0, float("inf"), 1),
                        wire[:-1]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                pgvector_binary_fp32_bytes(invalid, 3)

    def test_fp32_invalid_shape_nonfinite_and_types_fail_closed(self):
        for sample in (
            [1.0, 2.0],
            [1.0, 2.0, 3.0, 4.0],
            [1.0, float("nan"), 3.0],
            [1.0, float("inf"), 3.0],
            [1.0, -1e100, 3.0],
            [True, 2.0, 3.0],
            ["1", 2.0, 3.0],
            "123",
        ):
            with self.subTest(sample=sample), self.assertRaises(ValueError):
                fp32_bytes(sample, 3)

    def test_generation_requires_explicit_valid_space_and_revision(self):
        self.assertEqual(GenerationRef("g", IndexFamily.KNOWLEDGE, SPACE, 0).space.metric, DistanceMetric.L2)
        for revision in (-1, True, "1"):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                GenerationRef("g", IndexFamily.KNOWLEDGE, SPACE, revision)


class FilterContracts(unittest.TestCase):
    def test_exact_old_public_filters_are_typed_and_scoped(self):
        for criteria in (
            IndexFilter(city="fixture-a"),
            IndexFilter(city="fixture-a", source="fixture-source"),
            IndexFilter(city="fixture-a", poi_id="foreign-poi-id"),
            IndexFilter(city="fixture-a", entity_name="fixture"),
        ):
            criteria.require_read_scope(IndexFamily.KNOWLEDGE)
        self.assertEqual(
            IndexFilter(city="fixture-a", poi_id="x").as_json(),
            {"city": "fixture-a", "poi_id": "x"},
        )

    def test_public_reads_never_accept_private_scope_or_missing_city(self):
        for criteria in (IndexFilter(), IndexFilter(source="x"), IndexFilter(city="a", user_id=1),
                         IndexFilter(city="a", record_id=1)):
            with self.subTest(criteria=criteria), self.assertRaises(ValueError):
                criteria.require_read_scope(IndexFamily.KNOWLEDGE)

    def test_history_reads_require_integer_current_user(self):
        IndexFilter(user_id=42).require_read_scope(IndexFamily.HISTORY)
        for criteria in (IndexFilter(), IndexFilter(city="a"), IndexFilter(record_id=1), IndexFilter(user_id=1, document_id=5)):
            with self.subTest(criteria=criteria), self.assertRaises(ValueError):
                criteria.require_read_scope(IndexFamily.HISTORY)
        for value in (True, 0, -1, 1.0, "1", 2**63):
            with self.subTest(value=value), self.assertRaises(ValueError):
                IndexFilter(user_id=value)

    def test_erase_commands_require_exact_identity_and_no_filter_narrowing(self):
        IndexFilter(document_id=7).require_purge_scope(IndexFamily.KNOWLEDGE)
        IndexFilter(user_id=4, record_id=5).require_purge_scope(IndexFamily.HISTORY)
        for family, criteria in (
            (IndexFamily.KNOWLEDGE, IndexFilter()),
            (IndexFamily.KNOWLEDGE, IndexFilter(city="a", document_id=1)),
            (IndexFamily.KNOWLEDGE, IndexFilter(user_id=1, document_id=2)),
            (IndexFamily.HISTORY, IndexFilter(user_id=1)),
            (IndexFamily.HISTORY, IndexFilter(record_id=1)),
            (IndexFamily.HISTORY, IndexFilter(user_id=1, record_id=2, city="a")),
        ):
            with self.subTest(family=family, criteria=criteria), self.assertRaises(ValueError):
                criteria.require_purge_scope(family)


class MigrationIdentityContracts(unittest.TestCase):
    def test_valid_history_has_typed_tenant_and_record(self):
        row = IndexDocument.checked(
            IndexFamily.HISTORY, SPACE, "history-1-2", "fixture history",
            {"user_id": 1, "record_id": 2, "record_version": 3, "city": "fixture-a"},
            (0.0, 0.1, 0.2),
        )
        self.assertEqual(row.history_scope, (1, 2))

    def test_legacy_orphan_rows_stay_preserved_but_never_assign_tenant(self):
        for metadata in (
            {"record_id": 3},
            {"record_id": 3, "user_id": "7"},
            {"record_id": 3, "user_id": 7.0},
            {"record_id": True, "user_id": 7},
        ):
            with self.subTest(metadata=metadata):
                row = IndexDocument.checked(
                    IndexFamily.HISTORY, SPACE, "legacy", "", metadata,
                    (0, 0, 0), legacy_import=True,
                )
                self.assertEqual(row.metadata, metadata)
                self.assertIsNone(row.history_scope)
                with self.assertRaises(ValueError):
                    IndexDocument.checked(IndexFamily.HISTORY, SPACE, "legacy", "fixture", metadata, (0, 0, 0))

    def test_public_generation_cannot_contain_private_metadata(self):
        for metadata in ({"city": "a", "user_id": 42}, {"city": "a", "record_id": 7}):
            with self.subTest(metadata=metadata), self.assertRaises(ValueError):
                IndexDocument.checked(IndexFamily.KNOWLEDGE, SPACE, "bad", "fixture", metadata, (0, 0, 0), legacy_import=True)

    def test_import_does_not_rewrite_original_metadata_or_vector(self):
        metadata = {"city": "fixture-a", "page": 3, "source": "fixture-source", "poi_id": "p-1",
                    "nested": {"values": [1, True, 0.125, None]}}
        row = knowledge(metadata=metadata)
        self.assertEqual(row.metadata, metadata)
        self.assertEqual(fp32_bytes(row.embedding, 3), fp32_bytes((0.25, -0.5, 1.0), 3))
        metadata["nested"]["values"][0] = 99
        self.assertEqual(row.metadata["nested"]["values"][0], 1)

    def test_metadata_canonical_bytes_are_authoritative_and_returned_dict_is_a_copy(self):
        row = knowledge(metadata={"city": "fixture-a", "measurement": -0.0, "numeric_int": 7, "numeric_float": 7.0})
        original = row.digest(SPACE)
        copy = row.metadata
        copy["city"] = "modified"
        self.assertEqual(row.metadata["city"], "fixture-a")
        self.assertEqual(row.digest(SPACE), original)
        self.assertIn(b'"numeric_int":7', row.metadata_canonical)
        self.assertIn(b'"numeric_float":7.0', row.metadata_canonical)
        self.assertIn(b'"measurement":-0.0', row.metadata_canonical)
        bad = IndexDocument("bad", "fixture", b'{"city": "fixture-a"}', (0.0, 0.0, 0.0))
        with self.assertRaises(ValueError):
            bad.validated(IndexFamily.KNOWLEDGE, SPACE)

    def test_manifest_is_order_independent_but_binds_exact_id_text_metadata_and_vectors(self):
        original = knowledge("original")
        second = knowledge("second", content="second")
        self.assertEqual(manifest_digest([original, second], SPACE), manifest_digest([second, original], SPACE))
        digest = original.digest(SPACE)
        for changed in (
            knowledge("new-id"),
            knowledge("original", content="other"),
            knowledge("original", metadata={"city": "fixture-b", "source": "fixture-source"}),
            knowledge("original", vector=(0.25, -0.5, 2.0)),
        ):
            self.assertNotEqual(digest, changed.digest(SPACE))
        with self.assertRaises(ValueError):
            manifest_digest([original, knowledge("original", content="duplicate")], SPACE)

    def test_ordered_manifest_preserves_observed_lexical_tie_order(self):
        first = knowledge("x")
        second = knowledge("a", content="other")
        self.assertEqual(manifest_digest([first, second], SPACE), manifest_digest([second, first], SPACE))
        self.assertNotEqual(ordered_manifest_digest([first, second], SPACE), ordered_manifest_digest([second, first], SPACE))
        with self.assertRaises(ValueError):
            ordered_manifest_digest([first, first], SPACE)

    def test_canonical_metadata_key_order_and_invalid_values(self):
        self.assertEqual(canonical_json({"b": 2, "a": "x"}), canonical_json({"a": "x", "b": 2}))
        for value in ({"invalid": float("nan")}, {1: "not a string"}, {"invalid": object()}, {"": 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                canonical_json(value)

    def test_missing_source_and_empty_new_content_not_silently_indexed(self):
        for content, metadata in (("", {"city": "a"}), ("fixture", {}), ("fixture", {"city": ""})):
            with self.subTest(content=content, metadata=metadata), self.assertRaises(ValueError):
                knowledge(content=content, metadata=metadata)


if __name__ == "__main__":
    unittest.main()

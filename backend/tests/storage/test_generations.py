"""Pure staged generation contracts; no actual DB claims."""
from unittest.mock import Mock, MagicMock
import unittest

from app.storage.contracts import DistanceMetric, EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily
from app.storage.generations import (
    GenerationRepository, StageSource, document_erasure_identity, erased_at_version,
)
from app.storage.postgres_index import IndexStateError


class GenerationContracts(unittest.TestCase):
    def setUp(self):
        self.space = EmbeddingSpace("openai", "https://example.invalid/v1", "synthetic", 3, DistanceMetric.L2)

    def document(self, family, **metadata):
        return IndexDocument.checked(family, self.space, "id", "content", metadata, [1, -0.0, 3],
                                     legacy_import=True)

    def test_stage_requires_concrete_authoritative_revision_and_count(self):
        StageSource("a"*64, "snapshot", 2, 0)
        for arguments in (("bad", "snapshot", 2, 0), ("a"*64, "", 2, 0),
                          ("a"*64, "snapshot", -1, 0), ("a"*64, "snapshot", 2, -1)):
            with self.assertRaises(ValueError):
                StageSource(*arguments)

    def test_cross_user_record_identity_and_legacy_orphan(self):
        first = self.document(IndexFamily.HISTORY, user_id=7, record_id=6)
        second = self.document(IndexFamily.HISTORY, user_id=8, record_id=6)
        orphan = self.document(IndexFamily.HISTORY, user_id=7.0, record_id=6)
        self.assertEqual(document_erasure_identity(IndexFamily.HISTORY,first), ("history:7:6", None))
        self.assertEqual(document_erasure_identity(IndexFamily.HISTORY,second), ("history:8:6", None))
        self.assertIsNone(document_erasure_identity(IndexFamily.HISTORY,orphan))
        self.assertTrue(erased_at_version(IndexFamily.HISTORY, None, 300))
        self.assertTrue(erased_at_version(IndexFamily.HISTORY, 301, 300))

    def test_document_may_only_be_republished_at_strictly_newer_version(self):
        self.assertTrue(erased_at_version(IndexFamily.KNOWLEDGE, None, 5))
        self.assertTrue(erased_at_version(IndexFamily.KNOWLEDGE, 4, 5))
        self.assertTrue(erased_at_version(IndexFamily.KNOWLEDGE, 5, 5))
        self.assertFalse(erased_at_version(IndexFamily.KNOWLEDGE, 6, 5))

    def test_stage_rejects_entire_batch_if_erased_history_is_present(self):
        generation = GenerationRef("stage-test", IndexFamily.HISTORY, self.space, 0)
        one = self.document(IndexFamily.HISTORY, record_id=6, user_id=7)
        two = self.document(IndexFamily.HISTORY, record_id=6, user_id=8)
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = [{"identity": "history:7:6", "version": 12}]
        repository = GenerationRepository(Mock())
        with self.assertRaises(IndexStateError):
            repository._verify_erasures(connection, generation, [one, two])
        repository._verify_erasures(connection, generation, [two])

    def test_create_uses_actual_embedding_identity_property_and_physical_name(self):
        generation = GenerationRef("stage-test", IndexFamily.HISTORY, self.space, 0)
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = {"mutation_revision": 2}
        database = Mock()
        manager = MagicMock()
        manager.__enter__.return_value = connection
        database.transaction.return_value = manager
        database.jsonb.side_effect = lambda value: value
        GenerationRepository(database).create(generation, StageSource("a"*64, "snapshot", 2, 0),
                                               "trip_history_unique_stage")
        expected = self.space.identity
        database.jsonb.assert_called_once_with(expected)
        args = connection.execute.call_args.args
        self.assertIn("INSERT INTO agent_storage.index_generation", args[0])
        self.assertEqual(args[1][2], "trip_history_unique_stage")
        self.assertEqual(args[1][3], expected)

    def test_pair_activation_disallows_partial_family_switch(self):
        repository = GenerationRepository(Mock())
        generation = GenerationRef("stage-test", IndexFamily.HISTORY, self.space, 0)
        with self.assertRaises(ValueError):
            repository.activate_pair([generation], source_fingerprint="a"*64, source_revision="one",
                                     previous={IndexFamily.HISTORY: None})
        repository.database.transaction.assert_not_called()


if __name__ == "__main__":
    unittest.main()

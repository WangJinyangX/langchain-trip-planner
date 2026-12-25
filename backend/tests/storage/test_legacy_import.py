"""Synthetic source manifests; no real user data or PostgreSQL execution."""
from dataclasses import replace
from hashlib import sha256
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.storage.contracts import (
    DistanceMetric, EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily,
    canonical_json, manifest_digest, ordered_manifest_digest,
)
from app.storage.legacy_import import (
    LegacyCommand, LegacyGeneration, LegacySnapshot, verify_java_evidence,
)
from app.storage.postgres_index import IndexStateError, StaleGeneration


class LegacyImportContracts(unittest.TestCase):
    def setUp(self):
        space = EmbeddingSpace("compatible","https://example.invalid/v1","synthetic",3,DistanceMetric.L2)
        docs = {
            IndexFamily.KNOWLEDGE: IndexDocument.checked(IndexFamily.KNOWLEDGE,space,"doc","public",
               {"city":"synthetic", "document_id":5,"document_version":3},[1,-0.0,3]),
            IndexFamily.HISTORY: IndexDocument.checked(IndexFamily.HISTORY,space,"history","private synthetic",
               {"city":"synthetic","user_id":7,"record_id":5,"record_version":2},[1,-0.0,3]),
        }
        items=[]
        for family,doc in docs.items():
            items.append(LegacyGeneration(GenerationRef("g1",family,space,0),family.value,"active",
               "a"*64,"b"*64,1,manifest_digest([doc],space)[1],ordered_manifest_digest([doc],space)[1],(doc,)))
        self.authority={"document:5":3,"history:7:5":2}
        self.snapshot=LegacySnapshot("synthetic-import","synthetic-dataset","c"*64,"java-revision",
            "d"*64,sha256(canonical_json(self.authority)).hexdigest(),True,"e"*64,tuple(items),
            (LegacyCommand("history:7:5",9,True),LegacyCommand("document:5",3,False)))

    def test_exact_manifest_and_java_authority(self):
        self.assertEqual(self.snapshot.manifest(), self.snapshot.manifest())
        verify_java_evidence(self.snapshot,self.authority)

    def test_absent_ledger_has_no_invented_commands(self):
        with self.assertRaises(ValueError):
            replace(self.snapshot,ledger_present=False,ledger_source_sha256=None).manifest()
        replace(self.snapshot,ledger_present=False,ledger_source_sha256=None,commands=()).manifest()

    def test_manifest_rejects_changed_record_bytes_or_order(self):
        g=self.snapshot.generations[0]
        changed=replace(g.documents[0],content="changed")
        with self.assertRaises(ValueError):
            replace(g,documents=(changed,)).verify()
        with self.assertRaises(ValueError):
            replace(g,ordered_sha256="f"*64).verify()

    def test_source_cannot_reintroduce_erased_current_identity(self):
        current={"document:5":3}
        with self.assertRaises(StaleGeneration):
            verify_java_evidence(self.snapshot,current)
        frozen=replace(self.snapshot,authority_versions_sha256=sha256(canonical_json(current)).hexdigest())
        with self.assertRaises(IndexStateError):
            verify_java_evidence(frozen,current)

    def test_future_business_version_fails_and_legacy_history_stays_owner_scoped(self):
        current={**self.authority,"history:7:5":1}
        frozen=replace(self.snapshot,authority_versions_sha256=sha256(canonical_json(current)).hexdigest())
        with self.assertRaises(IndexStateError):
            verify_java_evidence(frozen,current)

    def test_private_bundle_roundtrip_contains_exact_text_metadata_vectors_and_order(self):
        from app.storage.legacy_archive import write_private_bundle,read_private_bundle
        with TemporaryDirectory() as work:
            folder=Path(work)/"new-private-bundle"
            identity=write_private_bundle(folder,self.snapshot)
            recovered=read_private_bundle(folder,identity)
            self.assertEqual(recovered.manifest(),self.snapshot.manifest())
            for before,after in zip(self.snapshot.generations,recovered.generations,strict=True):
                self.assertEqual(before.documents[0].digest(before.generation.space),
                                 after.documents[0].digest(after.generation.space))
            with self.assertRaises(ValueError):
                write_private_bundle(folder,self.snapshot)
            with self.assertRaises(ValueError):
                read_private_bundle(folder,"0"*64)
            target=folder/"collection-0000.jsonl"
            raw=target.read_bytes()
            target.write_bytes(raw.replace(b'"public"',b'"changed"'))
            with self.assertRaises(ValueError):
                read_private_bundle(folder,identity)

    def test_duplicate_sources_and_partial_active_manifest_refused(self):
        with self.assertRaises(ValueError):
            replace(self.snapshot,generations=self.snapshot.generations[:1]).manifest()
        with self.assertRaises(ValueError):
            replace(self.snapshot,generations=self.snapshot.generations+self.snapshot.generations[:1]).manifest()


if __name__=="__main__":
    unittest.main()

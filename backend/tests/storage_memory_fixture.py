"""In-process domain fixture for application orchestration only.

This deliberately does not claim PostgreSQL transactions, SQL behavior,
database permissions, or persistence. Actual integration has a separate
explicit isolated PostgreSQL suite.
"""
from dataclasses import replace
from math import sqrt
from uuid import uuid4
from app.storage.contracts import CommandResult, GenerationRef, IndexFamily, RetrievalHit, IndexDocument
from app.storage.postgres_index import StaleGeneration, IndexStateError, document_erasure_identity, erased_at_version


class MemoryRepository:
    def __init__(self, space):
        self.refs={family:GenerationRef("initial",family,space,0) for family in IndexFamily}
        self.generations={(ref.generation_id,ref.family):{} for ref in self.refs.values()}
        self.stages={}
        self.commands={}
        self.erased={}
        self.revision=0

    def active_refs(self):
        return dict(self.refs)

    def current_state(self):
        return self.revision, dict(self.refs)

    def _rows(self,ref,*,active=True):
        if active and self.refs[ref.family]!=ref:
            raise StaleGeneration("Fixture generation changed")
        return self.generations[(ref.generation_id,ref.family)]

    @staticmethod
    def _match(doc,family,criteria):
        metadata=doc.metadata
        return all(type(metadata.get(key)) is type(value) and metadata.get(key)==value
                   for key,value in criteria.as_json().items())

    def list_scope(self,ref,criteria):
        criteria.require_read_scope(ref.family)
        return [RetrievalHit(doc.vector_id,doc.content,doc.metadata)
                for doc in self._rows(ref).values() if self._match(doc,ref.family,criteria)]

    def has_scope(self,ref,criteria):
        return bool(self.list_scope(ref,criteria))

    def nearest(self,ref,vector,criteria,*,limit):
        criteria.require_read_scope(ref.family)
        docs=[doc for doc in self._rows(ref).values() if self._match(doc,ref.family,criteria)]
        def distance(doc):
            if ref.space.metric.value=="l2":
                return sum((a-b)**2 for a,b in zip(doc.embedding,vector,strict=True))
            product=sum(a*b for a,b in zip(doc.embedding,vector,strict=True))
            if ref.space.metric.value=="ip":
                return 1-product
            return 1-product/(sqrt(sum(a*a for a in doc.embedding))*sqrt(sum(a*a for a in vector)))
        return [RetrievalHit(doc.vector_id,doc.content,doc.metadata,distance(doc))
                for doc in sorted(docs,key=distance)[:limit]]

    def _check(self,ref,docs):
        for doc in docs:
            pair=document_erasure_identity(ref.family,doc)
            if pair and pair[0] in self.erased and erased_at_version(ref.family,pair[1],self.erased[pair[0]]):
                raise IndexStateError("Fixture erased identity")

    def replace(self,ref,documents,*,replace=None):
        rows=self._rows(ref)
        self._check(ref,documents)
        if replace is not None:
            for key in [key for key,doc in rows.items() if self._match(doc,ref.family,replace)]:
                del rows[key]
        rows.update((doc.vector_id,doc) for doc in documents)
        new=GenerationRef(ref.generation_id,ref.family,ref.space,ref.mutation_revision+1)
        self.refs[ref.family]=new
        self.revision+=1
        return new

    def seed(self,family,documents,vectors=None,ids=None):
        ref=self.refs[family]
        vectors=vectors if vectors is not None else [[0.1]*ref.space.dimensions for _ in documents]
        ids=ids if ids is not None else [uuid4().hex for _ in documents]
        rows=[IndexDocument.checked(family,ref.space,identity,d.page_content,d.metadata,v,legacy_import=True)
              for identity,d,v in zip(ids,documents,vectors,strict=True)]
        return self.replace(ref,rows)

    def begin_command(self,command):
        prior=self.commands.get(command.identity)
        if prior and (prior[0]>command.version or prior==(command.version,True)):
            return False
        self.commands[command.identity]=(command.version,False)
        return True

    def apply_command_replace(self,command,ref,documents):
        if self.commands.get(command.identity)!=(command.version,False):
            return CommandResult(False)
        new=self.replace(ref,documents,replace=command.target)
        self.commands[command.identity]=(command.version,True)
        return CommandResult(True,new)

    def apply_command_purge(self,command):
        if self.commands.get(command.identity)!=(command.version,False):
            return CommandResult(False)
        for (_,family),rows in self.generations.items():
            if family==command.family:
                for key in [key for key,doc in rows.items() if self._match(doc,family,command.target)]:
                    del rows[key]
        ref=self.refs[command.family]
        self.refs[command.family]=replace(ref,mutation_revision=ref.mutation_revision+1)
        self.revision+=1
        self.erased[command.identity]=command.version
        self.commands[command.identity]=(command.version,True)
        return CommandResult(True)

    def dynamic_knowledge(self,ref):
        return [RetrievalHit(doc.vector_id,doc.content,doc.metadata) for doc in self._rows(ref).values()
                if doc.metadata.get("source","").startswith("gaode:")]

    def static_knowledge(self,ref):
        return [RetrievalHit(doc.vector_id,doc.content,doc.metadata) for doc in self._rows(ref).values()
                if doc.metadata.get("source_type")=="markdown"]

    def pending_pair(self,fingerprint,revision,base,*,restart):
        if base!=self.revision:
            raise StaleGeneration("Fixture source changed")
        if restart:
            self.stages.clear()
            return None
        if not self.stages:
            return None
        return {family:(data["ref"],len(self._rows(data["ref"],active=False)),data["state"])
                for family,data in self.stages.items()}

    def create_pair(self,items):
        for ref,source,name in items:
            self.generations[(ref.generation_id,ref.family)]={}
            self.stages[ref.family]={"ref":ref,"source":source,"state":"building","name":name}

    def append(self,ref,offset,documents):
        if offset!=len(self._rows(ref,active=False)):
            raise StaleGeneration("Fixture stage offset changed")
        self._check(ref,documents)
        self._rows(ref,active=False).update((doc.vector_id,doc) for doc in documents)
        return offset+len(documents)

    def verify_source_documents(self,ref,expected,*,ready=False):
        docs=self._rows(ref,active=False).values()
        if [(doc.vector_id,doc.content,doc.metadata) for doc in docs]!=list(expected):
            raise IndexStateError("Fixture manifest mismatch")
        self.stages[ref.family]["state"]="ready"

    def activate_pair(self,refs,*,source_fingerprint,source_revision,previous):
        if previous!=self.refs or any(self.stages[ref.family]["source"].base_dataset_revision!=self.revision
                                     or self.stages[ref.family]["state"]!="ready" for ref in refs):
            raise StaleGeneration("Fixture compare-and-swap refused")
        self.refs={ref.family:ref for ref in refs}
        self.stages.clear()
        self.revision+=1

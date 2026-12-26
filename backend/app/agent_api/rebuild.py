"""Rebuild both Agent index families against the Java authority and a dataset CAS."""
import hashlib
import json
import math
from uuid import uuid4

from langchain_core.documents import Document

from ..models.schemas import TripRequest, TripPlan
from ..services.rag_service import get_rag_service
from ..services.retrieval.embeddings import _EMBED_BATCH_SIZE
from ..services.knowledge_chunks import sections
from ..storage.contracts import DistanceMetric, EmbeddingSpace, GenerationRef, IndexDocument, IndexFamily, canonical_json
from ..storage.generations import StageSource
from ..storage.postgres_index import StaleGeneration
from .business_client import post
from .indexing import _lock


def _source(rag, previous):
    snapshot = post("/evidence/snapshot", {})
    documents = rag._load_knowledge_documents()
    public = previous[IndexFamily.KNOWLEDGE]
    if public is not None:
        documents.extend(Document(page_content=hit.content,metadata=hit.metadata)
                         for hit in rag.repository.dynamic_knowledge(public))
    for row in snapshot["documents"]:
        pages=json.loads(row["extracted_pages_json"]) or row["source_text"].split("\n\n## ")
        if not row["source_text"].strip() and not any(pages):
            raise ValueError("Published source text missing")
        for page,text in enumerate(pages,1):
            for index,section in enumerate(sections(text)):
                documents.append(Document(page_content=section["text"],metadata={
                    "city":row["city"],"source":row["title"],"source_type":"multimodal",
                    "source_tier":row["source_tier"],"document_id":row["id"],"document_version":row["version"],
                    "page":page,"chunk_id":f"submission:{row['id']}:{page}:{index}",
                    "heading_path":section["heading_path"],"entity_name":section["entity_name"],
                }))
    history,ids=[],[]
    for row in snapshot["records"]:
        plan=TripPlan.model_validate_json(row["plan_json"])
        request=TripRequest(
            **{key:row[key] for key in ("city","start_date","end_date","travel_days","transportation","accommodation")},
            departure_city=row.get("departure_city",""),traveler_count=row.get("traveler_count",1),
            room_count=row.get("room_count",1),budget_total=row.get("budget_total"),
            preferences=json.loads(row["preferences"]),constraints=plan.constraints,
        )
        history.append(Document(page_content=rag._plan_to_text(request,plan),metadata={
            "record_id":row["id"],"user_id":row["user_id"],"record_version":row["version"],"city":row["city"],
        }))
        ids.append(f"history-{row['user_id']}-{row['id']}")
    rows = {
        IndexFamily.KNOWLEDGE: tuple((f"document-{offset}",doc.page_content,doc.metadata)
                                    for offset,doc in enumerate(documents)),
        IndexFamily.HISTORY: tuple((identity,doc.page_content,doc.metadata)
                                   for identity,doc in zip(ids,history,strict=True)),
    }
    identity=rag._embedding.identity
    # A new rebuild follows each actual existing collection metric; fresh
    # provisioning uses an explicit exact L2 metric, not guessed imported data.
    spaces={family:EmbeddingSpace.from_identity(identity,previous[family].space.metric if previous[family]
             else DistanceMetric.L2) for family in IndexFamily}
    fingerprint=hashlib.sha256(canonical_json({
        "revision":snapshot["revision"],
        "spaces":{family.value:{"identity":space.identity,"metric":space.metric.value}
                  for family,space in spaces.items()},
        "rows":{family.value:[list(row) for row in contents] for family,contents in rows.items()},
    })).hexdigest()
    return str(snapshot["revision"]),fingerprint,rows,spaces


def rebuild(rag=None, *, preview=False, restart=False):
    with _lock:
        rag=rag if rag is not None else get_rag_service()
        if rag._embedding is None:
            return {"success":False,"message":"嵌入服务未配置","chunks":0}
        repository=rag.repository
        mutation,previous=repository.current_state()
        revision,fingerprint,rows,spaces=_source(rag,previous)
        estimate={
            "success":True,"preview":True,"chunks":len(rows[IndexFamily.KNOWLEDGE]),
            "history_records":len(rows[IndexFamily.HISTORY]),"embedding_identity":rag._embedding.identity,
            "source_fingerprint":fingerprint,
            "estimated_embedding_requests":sum(math.ceil(min(16,len(items)-offset)/_EMBED_BATCH_SIZE)
                for items in rows.values() for offset in range(0,len(items),16)),
            "input_utf8_bytes":sum(len(content.encode()) for items in rows.values() for _,content,_ in items),
        }
        if preview:return estimate
        stages=repository.pending_pair(fingerprint,revision,mutation,restart=restart)
        if stages is None:
            generation=uuid4().hex
            repository.create_pair([
                (GenerationRef(generation,family,spaces[family],0),
                 StageSource(fingerprint,revision,mutation,len(rows[family])),
                 f"{family.value}_{generation}") for family in IndexFamily
            ])
            stages={family:(GenerationRef(generation,family,spaces[family],0),0,"building") for family in IndexFamily}
        for family,(ref,offset,state) in stages.items():
            if ref.space!=spaces[family] or not 0<=offset<=len(rows[family]):
                raise StaleGeneration("Interrupted rebuild identity or offset differs")
            contents=rows[family]
            if state=="building":
                for start in range(offset,len(contents),16):
                    batch=contents[start:start+16]
                    vectors=rag._embedding.embed_documents([content for _,content,_ in batch])
                    if len(vectors)!=len(batch):
                        raise ValueError("Embedding response count differs")
                    documents=[IndexDocument.checked(family,ref.space,identity,content,metadata,vector)
                               for (identity,content,metadata),vector in zip(batch,vectors,strict=True)]
                    repository.append(ref,start,documents)
            repository.verify_source_documents(ref,contents,ready=state=="ready")
        # Re-read the current authority and actual source contents independently.
        # No activation on a stale revision, changed publication snapshot, or
        # any intervening local mutation. Java guards visibility on every query.
        current_mutation,current_previous=repository.current_state()
        if current_mutation!=mutation or current_previous!=previous:
            raise StaleGeneration("Agent index changed; previous active index retained")
        new_revision,new_fingerprint,_,_=_source(rag,current_previous)
        if new_revision!=revision or new_fingerprint!=fingerprint:
            raise StaleGeneration("Business evidence changed; previous active index retained")
        if str(post("/evidence/revision",{})["revision"])!=revision:
            raise StaleGeneration("Business evidence revision advanced before activation")
        refs=[stages[family][0] for family in IndexFamily]
        repository.activate_pair(refs,source_fingerprint=fingerprint,source_revision=revision,previous=previous)
        rag._degraded=False
        return {"success":True,"message":"新证据代已原子切换，旧代保留",
                "chunks":estimate["chunks"],"history_records":estimate["history_records"],
                "generation":refs[0].generation_id}

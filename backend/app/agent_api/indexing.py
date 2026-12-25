"""Versioned Agent index commands. Java remains the source of truth."""
import json
import threading

from fastapi import HTTPException

from ..models.schemas import TripRequest, TripPlan
from ..services.rag_service import get_rag_service, get_agent_index_repository
from ..storage.contracts import IndexCommand, IndexFamily, IndexFilter

_lock = threading.RLock()


def _purge(command):
    # Do not construct the RAG service or contact embedding providers to erase.
    repository = get_agent_index_repository()
    if not repository.begin_command(command):
        return {"success": True, "ignored": True}
    result = repository.apply_command_purge(command)
    return {"success": True} if result.applied else {"success": True, "ignored": True}


def history(body):
    with _lock:
        record_id, user_id = int(body["record_id"]), int(body["user_id"])
        command = IndexCommand(IndexFamily.HISTORY, IndexFilter(user_id=user_id,record_id=record_id), int(body["job_id"]))
        if body["operation"] == "delete":
            return _purge(command)
        rag = get_rag_service()
        if not rag.enabled:
            raise HTTPException(503, "RAG unavailable")
        if not rag.repository.begin_command(command):
            return {"success": True, "ignored": True}
        row = body["record"]
        plan = TripPlan.model_validate_json(row["plan_json"])
        request = TripRequest(
            **{key:row[key] for key in ("city","start_date","end_date","travel_days","transportation","accommodation")},
            departure_city=row.get("departure_city",""), traveler_count=row.get("traveler_count",1),
            room_count=row.get("room_count",1), budget_total=row.get("budget_total"),
            preferences=json.loads(row["preferences"]), free_text_input=row.get("free_text_input",""),
            constraints=plan.constraints,
        )
        result = rag.add_history_plan(record_id,user_id,request,plan,record_version=int(row["version"]),command=command)
        if result is None:
            raise HTTPException(503, "Index operation failed")
        return {"success": True} if result.applied else {"success": True, "ignored": True}


def document(body):
    with _lock:
        identity = int(body["document_id"])
        command = IndexCommand(IndexFamily.KNOWLEDGE,IndexFilter(document_id=identity),int(body["document_version"]))
        if body["operation"] == "delete":
            return _purge(command)
        rag = get_rag_service()
        if not rag.enabled:
            raise HTTPException(503, "RAG unavailable")
        if not rag.repository.begin_command(command):
            return {"success": True, "ignored": True}
        row = body["document"]
        result = rag.replace_public_knowledge_document(
            identity,row["city"],row["title"],json.loads(row["extracted_pages_json"]),
            source_tier=row["source_tier"],document_version=int(row["version"]),command=command,
        )
        if result is None:
            raise HTTPException(503, "Index operation failed")
        return {"success": True} if result.applied else {"success": True, "ignored": True}

"""Run inside the restored Agent image, with the actual application lifespan."""
import json
import os
import re
import sys
import time


def check_retrieval(rag, business, dates):
    if not rag.enabled or len(dates) != 3 or len(set(dates)) != 3:
        raise RuntimeError("Expected distinct synthetic trips and a live restored index")
    for i, name in enumerate(("retained", "other_owner")):
        results = rag.retrieve("北京旅行计划", user_id=business[name]["user_id"])
        if len(results) != 1 or dates[i] not in results[0] or any(
                day in results[0] for day in dates if day != dates[i]):
            raise RuntimeError("Expected only the current owner's retained trip")
    if rag.retrieve("北京旅行计划", user_id=None):
        raise RuntimeError("Anonymous history retrieval returned private results")
    # Only the restored published corpus is relevant. Do not refresh it here.
    evidence = rag.retrieve_research_evidence("核对景区官方公告", "北京", local_only=True)
    prefix = "submission:" + str(business["document"]["document_id"]) + ":1:"
    found = [row for row in evidence if row["chunk_id"].startswith(prefix)]
    if not any(row["page"] == 1 and row["source"] == "联合恢复验证" and row["source_tier"] == "reviewed"
               and "核对景区官方公告" in row["content"] for row in found):
        raise RuntimeError("Restored citation lost its source, page, tier or edited text")


def check_authority(visible, business):
    from types import SimpleNamespace
    first = business["retained"]
    second = business["other_owner"]
    deleted = business["deleted"]
    # Mix current and invalid metadata in one call, so an allow-all or deny-all
    # response cannot establish either owner's access.
    candidates = [SimpleNamespace(metadata={"record_id": row["record_id"], "record_version": version})
                  for row, version in ((first, first["version"]), (first, first["version"] + 1),
                                       (second, second["version"]), (deleted, 1))]
    for uid, expected in ((first["user_id"], [candidates[0]]), (second["user_id"], [candidates[2]]), (None, [])):
        if visible(candidates, uid) != expected:
            raise RuntimeError("Restored Java evidence authorization differs")


def main():
    if (os.environ.get("APP_ENV") != "validation" or os.environ.get("DATASET_ENROLL_NEW") != "false"
            or not re.fullmatch("synthetic-trip-joint-[a-f0-9]{12}", os.environ.get("DATASET_ID", ""))
            or not re.fullmatch("trip-final-restore-pg-[a-f0-9]{12}", os.environ.get("AGENT_DB_HOST", ""))
            or os.environ.get("EMBEDDING_BASE_URL") != "http://amap-fixture:9000/v1"):
        raise RuntimeError("Expected a disposable restored dataset")
    import httpx
    from fastapi.testclient import TestClient
    from app.agent_api.main import app
    from app.agent_api.business_client import visible
    from app.services.rag_service import get_rag_service

    request = json.load(sys.stdin)
    # Wait only for the new synthetic HTTP process. Never retry a retrieval.
    deadline = time.monotonic() + 45
    with httpx.Client(timeout=3, trust_env=False) as probe:
        while True:
            try:
                status = probe.get("http://amap-fixture:9000/readyz").raise_for_status().json()
            except (httpx.ConnectError, httpx.TimeoutException):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Synthetic embedding service did not start")
                time.sleep(.5)
                continue
            if status != {"status": "ok", "offline_fixture": True}:
                raise RuntimeError("Unexpected synthetic embedding service")
            break
    with TestClient(app) as client:
        check_authority(visible, request["business"])
        check_retrieval(get_rag_service(), request["business"], request["dates"])
        if client.get("/readyz").raise_for_status().json().get("rag") != "available":
            raise RuntimeError("Restored application did not report live retrieval")
    print("joint-application-readback-ok")


if __name__ == "__main__":
    main()
